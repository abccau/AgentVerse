"""Domain models, context contracts, and exceptions for Conversational Memory."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

MessageRole = Literal["user", "assistant"]
MessageStatus = Literal["pending", "completed", "failed"]


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with millisecond precision."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def generate_default_title(first_query: str, max_chars: int = 60) -> str:
    """Generate a concise conversation title from the first user message."""
    cleaned = " ".join((first_query or "").strip().split())
    if not cleaned:
        return "New Chat"
    if len(cleaned) <= max_chars:
        return cleaned
    cutoff = cleaned[: max_chars - 1].rstrip()
    if " " in cutoff:
        word_boundary = cutoff.rsplit(" ", 1)[0]
        if len(word_boundary) >= max_chars // 2:
            cutoff = word_boundary
    return f"{cutoff}…"


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class MemoryError(Exception):
    """Base error for conversational memory operations."""

    status_code: int = 500


class ConversationNotFoundError(MemoryError):
    """Raised when a supplied session_id does not exist."""

    status_code = 404


class EmptyQueryError(MemoryError):
    """Raised when a query or required text field is empty."""

    status_code = 400


class PersistenceError(MemoryError):
    """Raised when the underlying SQLite store fails or is unavailable."""

    status_code = 503


class DuplicateRequestError(MemoryError):
    """Raised when a duplicate request_id cannot be safely replayed."""

    status_code = 409


# ---------------------------------------------------------------------------
# Domain Models
# ---------------------------------------------------------------------------


class ConversationRecord(BaseModel):
    """Persisted chat session metadata and summary state."""

    session_id: str
    title: str
    created_at: str
    updated_at: str
    summary: str = ""
    summary_through_sequence: int = 0
    next_sequence: int = 1
    message_count: Optional[int] = None


class MessageRecord(BaseModel):
    """Persisted chat message belonging to a conversation."""

    message_id: str
    session_id: str
    role: MessageRole
    content: str
    sequence_number: int
    request_id: Optional[str] = None
    agent: Optional[str] = None
    status: MessageStatus = "completed"
    created_at: str
    metadata: Dict[str, Any] = Field(default_factory=dict)

    def to_history_item(self) -> Dict[str, str]:
        """Convert to the compact role/content dict passed inside QueryRequest.context."""
        return {"role": self.role, "content": self.content}


class HistoryMessage(BaseModel):
    """Compact message representation shared across agents in request context."""

    role: MessageRole
    content: str


class MemoryUsageMeta(BaseModel):
    """Summary of memory usage attached to query responses."""

    history_messages_used: int = 0
    summary_used: bool = False
    estimated_tokens: int = 0
    trimmed_messages: int = 0
    summary_through_sequence: int = 0


class BuiltMemoryContext(BaseModel):
    """Bounded conversation context ready for injection into QueryRequest.context."""

    session_id: str
    query: str
    history: List[HistoryMessage] = Field(default_factory=list)
    conversation_summary: str = ""
    summary_through_sequence: int = 0
    memory_enabled: bool = True
    estimated_tokens: int = 0
    trimmed_messages: int = 0
    summary_truncated: bool = False

    def to_context_dict(self) -> Dict[str, Any]:
        """Return the PRD §8.4 context contract fields."""
        return {
            "history": [m.model_dump() for m in self.history],
            "conversation_summary": self.conversation_summary,
            "memory_enabled": self.memory_enabled,
        }

    def to_usage_meta(self) -> MemoryUsageMeta:
        return MemoryUsageMeta(
            history_messages_used=len(self.history),
            summary_used=bool(self.conversation_summary.strip()),
            estimated_tokens=self.estimated_tokens,
            trimmed_messages=self.trimmed_messages,
            summary_through_sequence=self.summary_through_sequence,
        )


class ConversationPage(BaseModel):
    """Cursor-paginated list of conversations."""

    conversations: List[ConversationRecord] = Field(default_factory=list)
    next_cursor: Optional[str] = None
    has_more: bool = False


class MessagePage(BaseModel):
    """Cursor-paginated list of messages within a conversation."""

    messages: List[MessageRecord] = Field(default_factory=list)
    next_cursor: Optional[str] = None
    has_more: bool = False


class RequestReplayState(BaseModel):
    """Represents the persisted state of a previously seen (session_id, request_id)."""

    session_id: str
    request_id: str
    status: Literal["completed", "in_progress", "failed"]
    user_message: Optional[MessageRecord] = None
    assistant_message: Optional[MessageRecord] = None
