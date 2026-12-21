"""Controller-facing service layer for persistent AgentVerse chat memory."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from memory.database import (
    ConversationNotFoundError,
    InvalidConversationError,
    get_memory_db_path,
)
from memory.repository import ChatMemoryRepository

DEFAULT_CONVERSATION_TITLE = "New Chat Session"
_DEFAULT_TITLE_PLACEHOLDERS = (
    DEFAULT_CONVERSATION_TITLE,
    "New Chat",
    "New Distributed Session",
    "Untitled Session",
)

_MAX_ID_LENGTH = 128
_MAX_TITLE_LENGTH = 120
_MAX_METADATA_BYTES = 16384
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

_ALLOWED_METADATA_KEYS = frozenset(
    {
        "status",
        "target_agent",
        "routed_agent",
        "provenance",
        "sources",
        "trace_status",
        "total_duration_ms",
        "dispatched_nodes",
    }
)
_ALLOWED_PROVENANCE_KEYS = frozenset(
    {
        "knowledge_basis",
        "web_search_status",
        "model_id",
        "knowledge_as_of",
        "sources",
        "retrieved_at",
        "verification_note",
        "provider",
        "backend",
        "citations",
        "web_search_queries",
    }
)
_SECRET_KEY_FRAGMENTS = (
    "api_key",
    "apikey",
    "token",
    "secret",
    "password",
    "passwd",
    "authorization",
    "cookie",
    "credential",
    "private_key",
)


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(frag in lowered for frag in _SECRET_KEY_FRAGMENTS)


def _strip_secret_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): _strip_secret_fields(v)
            for k, v in value.items()
            if not _is_secret_key(str(k))
        }
    if isinstance(value, list):
        return [_strip_secret_fields(item) for item in value]
    return value


def sanitize_metadata(metadata: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Keep only compact, non-sensitive response metadata for storage."""
    if not isinstance(metadata, dict):
        return None

    filtered: Dict[str, Any] = {}
    for key in _ALLOWED_METADATA_KEYS:
        if key not in metadata or metadata[key] is None:
            continue
        if key == "provenance" and isinstance(metadata[key], dict):
            prov = {
                pk: _strip_secret_fields(pv)
                for pk, pv in metadata[key].items()
                if pk in _ALLOWED_PROVENANCE_KEYS and not _is_secret_key(str(pk))
            }
            if prov:
                filtered["provenance"] = prov
        else:
            filtered[key] = _strip_secret_fields(metadata[key])

    if not filtered:
        return None

    encoded = json.dumps(filtered, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) <= _MAX_METADATA_BYTES:
        return filtered

    # Drop larger list fields before falling back to minimal summary.
    for bulky_key in ("sources", "dispatched_nodes"):
        filtered.pop(bulky_key, None)
    if isinstance(filtered.get("provenance"), dict):
        filtered["provenance"].pop("citations", None)
        filtered["provenance"].pop("sources", None)
    encoded = json.dumps(filtered, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) <= _MAX_METADATA_BYTES:
        return filtered

    minimal = {
        k: filtered[k]
        for k in ("status", "target_agent", "routed_agent", "trace_status", "total_duration_ms")
        if k in filtered
    }
    return minimal or None


def sanitize_conversation_id(conversation_id: Optional[str]) -> Optional[str]:
    """Validate and normalize an optional conversation ID."""
    if conversation_id is None:
        return None
    if not isinstance(conversation_id, str):
        raise InvalidConversationError("conversation_id must be a string.")
    cleaned = conversation_id.strip()
    if not cleaned:
        return None
    if len(cleaned) > _MAX_ID_LENGTH or _CONTROL_CHAR_RE.search(cleaned):
        raise InvalidConversationError("conversation_id contains invalid characters or length.")
    return cleaned


def normalize_title(title: Optional[str], default: str = DEFAULT_CONVERSATION_TITLE) -> str:
    """Normalize a user-supplied conversation title."""
    if not isinstance(title, str):
        return default
    collapsed = " ".join(_CONTROL_CHAR_RE.sub(" ", title).split())
    if not collapsed:
        return default
    if len(collapsed) > _MAX_TITLE_LENGTH:
        return collapsed[: _MAX_TITLE_LENGTH - 3].rstrip() + "..."
    return collapsed


def derive_conversation_title(prompt: str, max_length: int = 60) -> str:
    """Build a concise sidebar label from the first user prompt."""
    collapsed = " ".join(_CONTROL_CHAR_RE.sub(" ", prompt or "").split())
    if not collapsed:
        return DEFAULT_CONVERSATION_TITLE
    if len(collapsed) <= max_length:
        return collapsed
    return collapsed[: max_length - 3].rstrip() + "..."


class ChatMemoryService:
    """High-level chat memory operations called by the controller."""

    def __init__(self, repository: Optional[ChatMemoryRepository] = None) -> None:
        self.repository = repository or ChatMemoryRepository()

    def initialize(self) -> Path:
        return self.repository.initialize()

    def list_conversations(self, limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
        return self.repository.list_conversations(limit=limit, offset=offset)

    def create_conversation(self, title: Optional[str] = None) -> Dict[str, Any]:
        safe_title = normalize_title(title, default=DEFAULT_CONVERSATION_TITLE)
        return self.repository.create_conversation(title=safe_title)

    def get_conversation(self, conversation_id: str) -> Dict[str, Any]:
        cid = sanitize_conversation_id(conversation_id)
        if not cid:
            raise InvalidConversationError("conversation_id is required.")
        conv = self.repository.get_conversation(cid)
        if conv is None:
            raise ConversationNotFoundError(f"Conversation '{cid}' not found.")
        return conv

    def update_conversation_title(self, conversation_id: str, title: str) -> Dict[str, Any]:
        cid = sanitize_conversation_id(conversation_id)
        if not cid:
            raise InvalidConversationError("conversation_id is required.")
        cleaned_title = normalize_title(title, default="")
        if not cleaned_title:
            raise InvalidConversationError("Conversation title cannot be empty.")
        updated = self.repository.update_conversation_title(cid, cleaned_title)
        if updated is None:
            raise ConversationNotFoundError(f"Conversation '{cid}' not found.")
        return updated

    def delete_conversation(self, conversation_id: str) -> bool:
        cid = sanitize_conversation_id(conversation_id)
        if not cid:
            raise InvalidConversationError("conversation_id is required.")
        deleted = self.repository.delete_conversation(cid)
        if not deleted:
            raise ConversationNotFoundError(f"Conversation '{cid}' not found.")
        return True

    def save_exchange(
        self,
        *,
        conversation_id: Optional[str],
        user_prompt: str,
        assistant_reply: str,
        request_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        auto_create: bool = True,
    ) -> Dict[str, Any]:
        cid = sanitize_conversation_id(conversation_id)
        prompt_text = (user_prompt or "").strip()
        if not prompt_text:
            raise InvalidConversationError("User prompt cannot be empty.")
        reply_text = assistant_reply if isinstance(assistant_reply, str) else str(assistant_reply or "")
        safe_metadata = sanitize_metadata(metadata)
        generated_title = derive_conversation_title(prompt_text)

        return self.repository.save_exchange(
            conversation_id=cid,
            user_content=prompt_text,
            assistant_content=reply_text,
            request_id=request_id,
            metadata=safe_metadata,
            generated_title=generated_title,
            default_titles=_DEFAULT_TITLE_PLACEHOLDERS,
            auto_create=auto_create,
        )

    def append_message(
        self,
        *,
        conversation_id: str,
        role: str,
        content: str,
        request_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cid = sanitize_conversation_id(conversation_id)
        if not cid:
            raise InvalidConversationError("conversation_id is required.")
        if role not in ("user", "assistant"):
            raise InvalidConversationError("Message role must be 'user' or 'assistant'.")
        safe_metadata = sanitize_metadata(metadata) if role == "assistant" else None
        return self.repository.append_message(
            conversation_id=cid,
            role=role,
            content=content,
            request_id=request_id,
            metadata=safe_metadata,
        )


_SERVICE_CACHE: Dict[Path, ChatMemoryService] = {}


def get_memory_service(db_path: Optional[Union[str, Path]] = None) -> ChatMemoryService:
    """Return a ``ChatMemoryService`` bound to the resolved database path."""
    resolved = get_memory_db_path(db_path)
    service = _SERVICE_CACHE.get(resolved)
    if service is None:
        service = ChatMemoryService(repository=ChatMemoryRepository(db_path=resolved))
        _SERVICE_CACHE[resolved] = service
    return service


def init_memory_db(db_path: Optional[Union[str, Path]] = None) -> Path:
    """Initialize the configured chat memory database schema."""
    return get_memory_service(db_path).initialize()
