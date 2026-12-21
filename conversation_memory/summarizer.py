"""Rolling conversation summarization using a local Ollama LLM or injected generator."""

from __future__ import annotations

import logging
import re
from typing import Awaitable, Callable, Optional, Sequence

import httpx

from .context_builder import estimate_tokens, format_history_lines, truncate_to_tokens
from .schemas import MessageRecord

logger = logging.getLogger("agentverse.memory.summarizer")

SummaryGenerateFn = Callable[[str], Awaitable[str]]


def _strip_think_blocks(text: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL | re.IGNORECASE)
    return cleaned.strip()


def build_summary_prompt(
    *,
    existing_summary: str,
    messages: Sequence[MessageRecord],
    max_tokens: int = 800,
) -> str:
    """Build a concise rolling-summary prompt preserving facts, decisions, constraints, and open questions."""
    transcript = format_history_lines([m.to_history_item() for m in messages])
    prior = (existing_summary or "").strip() or "(None yet)"
    return (
        "You maintain a concise rolling memory summary for an ongoing multi-turn conversation.\n"
        "Update the existing summary to incorporate the newly archived messages.\n\n"
        "Rules:\n"
        "- Preserve concrete facts (names, project details, languages, file paths, versions).\n"
        "- Preserve key decisions, technical choices, constraints, and user preferences.\n"
        "- Preserve unresolved questions or pending tasks.\n"
        "- Drop filler, greetings, and repetitive wording.\n"
        "- Never invent facts that were not stated in the summary or messages.\n"
        f"- Keep the summary concise and well under {max_tokens} tokens.\n\n"
        f"Existing summary:\n{prior}\n\n"
        f"Messages to incorporate:\n{transcript}\n\n"
        "Updated summary:"
    )


async def default_ollama_generate(
    prompt: str,
    *,
    ollama_url: str = "http://localhost:11434",
    model: str = "qwen3:8b",
    timeout_s: float = 60.0,
) -> str:
    """Call local Ollama /api/generate directly (offline-first, no proxy forwarding)."""
    url = f"{ollama_url.rstrip('/')}/api/generate"
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0.1},
    }
    if model.lower().startswith("qwen3"):
        payload["think"] = False

    async with httpx.AsyncClient(timeout=timeout_s, trust_env=False) as client:
        resp = await client.post(url, json=payload)
        if resp.status_code == 400 and "think" in payload:
            payload.pop("think", None)
            resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
        return str(data.get("response", "")).strip()


class ConversationSummarizer:
    """Generates and updates bounded rolling summaries with graceful failure handling."""

    def __init__(
        self,
        *,
        summary_max_tokens: int = 800,
        ollama_url: str = "http://localhost:11434",
        model: str = "qwen3:8b",
        timeout_s: float = 60.0,
        llm_generate: Optional[SummaryGenerateFn] = None,
    ) -> None:
        self.summary_max_tokens = max(64, int(summary_max_tokens))
        self.ollama_url = ollama_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self._llm_generate = llm_generate

    async def summarize(
        self,
        *,
        existing_summary: str,
        messages: Sequence[MessageRecord],
    ) -> Optional[str]:
        """Return updated summary text, or None if summarization is skipped or fails."""
        completed = [m for m in messages if m.status == "completed" and m.content.strip()]
        if not completed:
            return None

        prompt = build_summary_prompt(
            existing_summary=existing_summary,
            messages=completed,
            max_tokens=self.summary_max_tokens,
        )

        try:
            if self._llm_generate is not None:
                raw = await self._llm_generate(prompt)
            else:
                raw = await default_ollama_generate(
                    prompt,
                    ollama_url=self.ollama_url,
                    model=self.model,
                    timeout_s=self.timeout_s,
                )
        except Exception as exc:
            logger.warning("Conversation summarization failed; keeping recent bounded history: %s", exc)
            return None

        cleaned = _strip_think_blocks(raw)
        if not cleaned or cleaned.startswith("[MOCK LLM]"):
            logger.warning("Conversation summarizer returned empty/mock output; skipping summary update.")
            return None

        if estimate_tokens(cleaned) > self.summary_max_tokens:
            cleaned = truncate_to_tokens(cleaned, self.summary_max_tokens)
        return cleaned or None
