"""Drop-in integration helpers connecting ConversationMemoryService to AgentVerse agents.

All agents consume the same `QueryRequest.context` memory contract:
    {
        "history": [{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}],
        "conversation_summary": "...",
        "memory_enabled": true
    }

Distributed worker nodes stay stateless: the controller owns persistence and supplies
bounded history with each request.
"""

from __future__ import annotations

import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from .context_builder import format_history_lines, format_memory_block, format_prompt_with_memory
from .schemas import BuiltMemoryContext

RewriteGenerateFn = Callable[[str], Awaitable[str]]

_FOLLOWUP_REFERENCE_RE = re.compile(
    r"\b(it|its|that|this|those|these|they|them|their|he|she|previous|earlier|above|"
    r"same|continue|elaborate|expand|more|second|first|last|option|approach|function|"
    r"method|code|algorithm|policy|rule|one|example|why|how about|what about)\b",
    re.IGNORECASE,
)

_EXPLICIT_TOPIC_SHIFT_RE = re.compile(
    r"^(now\s+(tell|explain|talk|switch|ask)|unrelated|new topic|different question|forget that|changing topic)",
    re.IGNORECASE,
)


def extract_memory_fields(
    context: Optional[Dict[str, Any]],
) -> Tuple[List[Dict[str, str]], str, bool]:
    """Safely extract (history, conversation_summary, memory_enabled) from request context."""
    ctx = context if isinstance(context, dict) else {}
    enabled = bool(ctx.get("memory_enabled", True))
    if not enabled:
        return [], "", False

    raw_history = ctx.get("history")
    history: List[Dict[str, str]] = []
    if isinstance(raw_history, list):
        for item in raw_history:
            if isinstance(item, dict):
                role = item.get("role")
                content = item.get("content")
                if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                    history.append({"role": role, "content": content})

    raw_summary = ctx.get("conversation_summary")
    summary = raw_summary.strip() if isinstance(raw_summary, str) else ""
    return history, summary, True


def merge_memory_into_context(
    existing_context: Optional[Dict[str, Any]],
    built_context: BuiltMemoryContext,
) -> Dict[str, Any]:
    """Merge authoritative memory fields into request context without dropping agent keys."""
    merged = dict(existing_context or {})
    merged.update(built_context.to_context_dict())
    return merged


def attach_memory_to_step_context(
    step_context: Dict[str, Any],
    request_context: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Forward the controller-supplied memory fields into an orchestrator worker step context."""
    history, summary, enabled = extract_memory_fields(request_context)
    updated = dict(step_context)
    updated["memory_enabled"] = enabled
    updated["history"] = history
    updated["conversation_summary"] = summary
    return updated


def format_history_for_router(context: Optional[Dict[str, Any]]) -> str:
    """Render compact conversation context suitable for the planner/router prompt."""
    history, summary, enabled = extract_memory_fields(context)
    if not enabled:
        return ""
    return format_memory_block(history=history, conversation_summary=summary)


def build_context_aware_router_prompt(
    query: str,
    context: Optional[Dict[str, Any]],
    *,
    explicit_mode: Optional[str] = None,
) -> str:
    """Augment routing instructions with prior turns while honoring explicit mode and topic shifts."""
    history, summary, enabled = extract_memory_fields(context)
    mode_note = (
        f"Explicit user mode selected: {explicit_mode}. Respect it unless impossible."
        if explicit_mode and explicit_mode != "Auto"
        else "No explicit mode selected (Auto). Infer the best agent using both the query and relevant prior turns."
    )
    guidance = (
        f"{mode_note} "
        "For follow-up questions (e.g., asking about complexity of code written in the previous turn), "
        "retain the relevant prior agent context. If the user clearly changes topics, route for the new topic."
    )
    if not enabled:
        history, summary = [], ""
    return format_prompt_with_memory(
        query=query,
        history=history,
        conversation_summary=summary,
        system_instructions=guidance,
        include_reference_guidance=False,
    )


def format_coding_prompt_with_memory(
    query: str,
    context: Optional[Dict[str, Any]],
    *,
    previous_results: Optional[Dict[str, Any]] = None,
) -> str:
    """Build a Coding Agent prompt incorporating conversation history and prerequisite outputs."""
    history, summary, _ = extract_memory_fields(context)
    system = (
        "You are the specialized Coding Agent on a distributed multi-agent system. "
        "Implement clean, well-documented, working code or answer technical follow-ups accurately."
    )
    prereq = ""
    if previous_results:
        parts = [f"--- Output from prerequisite step {k} ---\n{v}" for k, v in previous_results.items() if v]
        if parts:
            prereq = "\n\n".join(parts)

    prompt = format_prompt_with_memory(
        query=query,
        history=history,
        conversation_summary=summary,
        system_instructions=system,
        evidence=prereq,
    )
    return f"{prompt}\n\nProvide clear code/explanations referencing prior context when relevant."


def format_research_prompt_with_memory(
    query: str,
    context: Optional[Dict[str, Any]],
    *,
    response_mode: str = "conversation",
    context_block: str = "",
) -> str:
    """Build a Research Agent prompt incorporating conversation history cleanly."""
    history, summary, _ = extract_memory_fields(context)
    if response_mode == "report":
        system = (
            "You are a Research Assistant writing a formal, well-structured report. "
            "Do not invent citations or claim external sources were searched unless supplied."
        )
    else:
        system = (
            "You are a helpful Research Assistant responding in normal conversation. "
            "Answer directly and naturally without forcing report headings into ordinary chat."
        )
    return format_prompt_with_memory(
        query=query,
        history=history,
        conversation_summary=summary,
        system_instructions=system,
        evidence=context_block.strip(),
    )


def needs_rag_query_rewrite(query: str, history: List[Dict[str, str]]) -> bool:
    """Heuristic check deciding whether a query likely depends on prior turns for retrieval."""
    cleaned = (query or "").strip()
    if not cleaned or not history:
        return False
    if _EXPLICIT_TOPIC_SHIFT_RE.search(cleaned):
        return False
    word_count = len(cleaned.split())
    if _FOLLOWUP_REFERENCE_RE.search(cleaned):
        return True
    # Very short elliptical follow-ups (e.g., "And for interns?", "What about cost?")
    return word_count <= 5


def _heuristic_rewrite_rag_query(query: str, history: List[Dict[str, str]]) -> str:
    """Offline fallback rewriting a follow-up query with the subject of the previous user turn."""
    last_user = ""
    for msg in reversed(history):
        if msg.get("role") == "user" and msg.get("content", "").strip():
            last_user = msg["content"].strip()
            break
    if not last_user:
        return query
    return f"{query.strip()} (Context from previous question: {last_user})"


async def rewrite_rag_query_with_history(
    query: str,
    context: Optional[Dict[str, Any]],
    *,
    llm_generate: Optional[RewriteGenerateFn] = None,
) -> str:
    """Contextualize a follow-up RAG retrieval query using recent conversation history.

    Preserves standalone queries and explicit topic changes untouched.
    """
    cleaned = (query or "").strip()
    history, summary, enabled = extract_memory_fields(context)
    if not enabled or not needs_rag_query_rewrite(cleaned, history):
        return cleaned

    if llm_generate is not None:
        memory_block = format_memory_block(history=history[-6:], conversation_summary=summary)
        prompt = (
            "Rewrite the user's latest question into a single standalone search query for document retrieval.\n"
            "Resolve pronouns and references using the conversation history.\n"
            "If the question introduces an unrelated new topic, return it unchanged.\n"
            "Return ONLY the rewritten search query with no quotes or explanation.\n\n"
            f"{memory_block}\n\n"
            f"Latest question: {cleaned}\n\n"
            "Standalone search query:"
        )
        try:
            rewritten = (await llm_generate(prompt)).strip().strip('"').strip("'")
            if rewritten and not rewritten.startswith("[MOCK LLM]"):
                return rewritten
        except Exception:
            pass

    return _heuristic_rewrite_rag_query(cleaned, history)


def build_rag_prompt_with_memory(
    query: str,
    retrieved_evidence: str,
    context: Optional[Dict[str, Any]],
) -> str:
    """Build a grounded RAG prompt combining document evidence and conversation history.

    Explicitly separates disambiguation context (conversation history) from authoritative
    policy/document evidence (retrieved documents) and instructs citation preservation.
    """
    history, summary, _ = extract_memory_fields(context)
    system = (
        "You are AgentVerse's grounded Knowledge Base (RAG) assistant.\n"
        "Strict grounding rules:\n"
        "1. Answer factual and policy claims STRICTLY from the Retrieved evidence section.\n"
        "2. Conversation history may ONLY be used to understand what the user is referring to "
        "(e.g., pronouns or follow-ups). Conversation history is NOT authoritative evidence for "
        "organizational policies or document facts.\n"
        "3. Preserve exact source citations from the retrieved evidence.\n"
        "4. If the retrieved evidence does not contain enough information to answer, clearly state "
        "that there is insufficient information in the indexed documents."
    )
    return format_prompt_with_memory(
        query=query,
        history=history,
        conversation_summary=summary,
        system_instructions=system,
        evidence=retrieved_evidence,
    )
