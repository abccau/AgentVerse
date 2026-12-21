"""Context window budgeting and prompt formatting for Conversational Memory."""

from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional, Sequence

from .schemas import BuiltMemoryContext, HistoryMessage, MessageRecord

TokenCounter = Callable[[str], int]

REFERENCE_RESOLUTION_GUIDANCE = (
    "Use the conversation summary and recent conversation to resolve follow-up references "
    'such as "it", "that function", "the previous approach", "the second option", and "continue". '
    "If the user switches to an unrelated topic, follow the new topic directly without forcing old context. "
    "If a reference remains ambiguous, ask a concise clarifying question."
)


def estimate_tokens(text: str) -> int:
    """Conservative token estimate (~4 chars/token) usable offline without tokenizer deps."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def estimate_message_tokens(role: str, content: str, token_counter: TokenCounter = estimate_tokens) -> int:
    """Estimate tokens for one formatted message line including framing overhead."""
    return token_counter(f"{role.capitalize()}: {content}") + 4


def truncate_to_tokens(
    text: str,
    max_tokens: int,
    token_counter: TokenCounter = estimate_tokens,
) -> str:
    """Truncate text conservatively so its estimated token count fits within max_tokens."""
    cleaned = (text or "").strip()
    if max_tokens <= 0 or not cleaned:
        return ""
    if token_counter(cleaned) <= max_tokens:
        return cleaned

    # Binary search character boundary preserving word breaks when practical
    lo, hi = 0, len(cleaned)
    best = ""
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = cleaned[:mid].rstrip()
        if candidate:
            candidate = f"{candidate}…"
        if token_counter(candidate) <= max_tokens:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best


class ContextBuilder:
    """Builds bounded conversation context obeying PRD §11 priority rules.

    Budgeting priority (highest -> lowest):
      1. System instructions and current user query
      2. Required retrieved evidence (e.g., RAG context)
      3. Most recent completed messages (dropping oldest first)
      4. Conversation summary within remaining budget
    """

    def __init__(
        self,
        *,
        max_context_tokens: int = 4096,
        max_recent_messages: int = 10,
        token_counter: Optional[TokenCounter] = None,
    ) -> None:
        self.max_context_tokens = max(128, int(max_context_tokens))
        self.max_recent_messages = max(1, int(max_recent_messages))
        self.token_counter: TokenCounter = token_counter or estimate_tokens

    def build(
        self,
        *,
        session_id: str,
        query: str,
        recent_messages: Sequence[MessageRecord | HistoryMessage | Dict[str, str]],
        conversation_summary: str = "",
        summary_through_sequence: int = 0,
        system_instructions: str = "",
        retrieved_evidence: str = "",
        exclude_request_id: Optional[str] = None,
        exclude_message_id: Optional[str] = None,
        memory_enabled: bool = True,
    ) -> BuiltMemoryContext:
        if not memory_enabled:
            return BuiltMemoryContext(
                session_id=session_id,
                query=query,
                history=[],
                conversation_summary="",
                summary_through_sequence=summary_through_sequence,
                memory_enabled=False,
                estimated_tokens=0,
                trimmed_messages=0,
            )

        # Normalize and exclude the current turn to guarantee no double inclusion
        normalized: List[HistoryMessage] = []
        for item in recent_messages:
            if isinstance(item, MessageRecord):
                if item.status != "completed":
                    continue
                if exclude_request_id and item.request_id == exclude_request_id:
                    continue
                if exclude_message_id and item.message_id == exclude_message_id:
                    continue
                normalized.append(HistoryMessage(role=item.role, content=item.content))
            elif isinstance(item, HistoryMessage):
                normalized.append(item)
            elif isinstance(item, dict):
                role = item.get("role")
                content = item.get("content")
                if role in ("user", "assistant") and isinstance(content, str):
                    normalized.append(HistoryMessage(role=role, content=content))

        # Apply recent-message window cap (keep latest N in chronological order)
        trimmed_by_window = 0
        if len(normalized) > self.max_recent_messages:
            trimmed_by_window = len(normalized) - self.max_recent_messages
            normalized = normalized[-self.max_recent_messages :]

        # Priority 1 & 2: reserve tokens for system instructions, current query, and retrieved evidence
        reserved_tokens = self.token_counter(system_instructions) if system_instructions else 0
        reserved_tokens += self.token_counter(query) + 12  # framing for "Current user query:"
        if retrieved_evidence:
            reserved_tokens += self.token_counter(retrieved_evidence) + 12

        remaining_budget = max(0, self.max_context_tokens - reserved_tokens)

        # Priority 3: include most recent messages walking newest -> oldest
        selected_reversed: List[HistoryMessage] = []
        used_history_tokens = 0
        header_overhead = 8  # "Recent conversation:\n"
        for msg in reversed(normalized):
            msg_tokens = estimate_message_tokens(msg.role, msg.content, self.token_counter)
            extra = header_overhead if not selected_reversed else 0
            if used_history_tokens + msg_tokens + extra <= remaining_budget:
                selected_reversed.append(msg)
                used_history_tokens += msg_tokens + extra
            else:
                # Stop at the first message that breaks chronology from the newest tail
                break

        selected_history = list(reversed(selected_reversed))
        trimmed_by_budget = len(normalized) - len(selected_history)
        remaining_budget = max(0, remaining_budget - used_history_tokens)

        # Priority 4: include conversation summary in remaining budget
        final_summary = ""
        summary_tokens = 0
        summary_truncated = False
        cleaned_summary = (conversation_summary or "").strip()
        if cleaned_summary and remaining_budget > 12:
            summary_header_tokens = 8  # "Conversation summary:\n"
            usable_for_summary = remaining_budget - summary_header_tokens
            full_tokens = self.token_counter(cleaned_summary)
            if full_tokens <= usable_for_summary:
                final_summary = cleaned_summary
                summary_tokens = full_tokens + summary_header_tokens
            else:
                final_summary = truncate_to_tokens(
                    cleaned_summary, usable_for_summary, token_counter=self.token_counter
                )
                if final_summary:
                    summary_tokens = self.token_counter(final_summary) + summary_header_tokens
                    summary_truncated = True

        return BuiltMemoryContext(
            session_id=session_id,
            query=query,
            history=selected_history,
            conversation_summary=final_summary,
            summary_through_sequence=summary_through_sequence if final_summary else 0,
            memory_enabled=True,
            estimated_tokens=used_history_tokens + summary_tokens,
            trimmed_messages=trimmed_by_window + trimmed_by_budget,
            summary_truncated=summary_truncated,
        )


def format_history_lines(history: Sequence[HistoryMessage | Dict[str, str]]) -> str:
    """Format history messages as 'User: ... / Assistant: ...' lines."""
    lines: List[str] = []
    for msg in history:
        if isinstance(msg, HistoryMessage):
            role, content = msg.role, msg.content
        else:
            role, content = msg.get("role", ""), msg.get("content", "")
        if role not in ("user", "assistant") or not str(content).strip():
            continue
        label = "User" if role == "user" else "Assistant"
        lines.append(f"{label}: {str(content).strip()}")
    return "\n".join(lines)


def format_memory_block(
    *,
    history: Sequence[HistoryMessage | Dict[str, str]],
    conversation_summary: str = "",
) -> str:
    """Render summary + recent conversation block matching PRD §6 FR-04 format."""
    sections: List[str] = []
    if conversation_summary and conversation_summary.strip():
        sections.append(f"Conversation summary:\n{conversation_summary.strip()}")
    history_text = format_history_lines(history)
    if history_text:
        sections.append(f"Recent conversation:\n{history_text}")
    return "\n\n".join(sections)


def format_prompt_with_memory(
    *,
    query: str,
    history: Sequence[HistoryMessage | Dict[str, str]],
    conversation_summary: str = "",
    system_instructions: str = "",
    evidence: str = "",
    include_reference_guidance: bool = True,
) -> str:
    """Assemble a complete context-aware prompt matching PRD §6 FR-04."""
    parts: List[str] = []
    if system_instructions and system_instructions.strip():
        parts.append(system_instructions.strip())
    if include_reference_guidance and (history or (conversation_summary and conversation_summary.strip())):
        parts.append(REFERENCE_RESOLUTION_GUIDANCE)

    memory_block = format_memory_block(history=history, conversation_summary=conversation_summary)
    if memory_block:
        parts.append(memory_block)

    if evidence and evidence.strip():
        parts.append(f"Retrieved evidence:\n{evidence.strip()}")

    parts.append(f"Current user query:\n{query.strip()}")
    return "\n\n".join(parts)
