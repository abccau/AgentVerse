"""Parameterized SQLite queries and transaction logic for AgentVerse chat memory."""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from memory.database import (
    ConversationNotFoundError,
    get_connection,
    init_db,
    utc_now_iso,
)


def _deserialize_metadata(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except (TypeError, ValueError):
        return None


def _serialize_metadata(metadata: Optional[Dict[str, Any]]) -> Optional[str]:
    if not metadata:
        return None
    return json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))


def _row_to_conversation(row: sqlite3.Row, message_count: Optional[int] = None) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "id": row["id"],
        "title": row["title"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if message_count is not None:
        item["message_count"] = int(message_count)
    elif "message_count" in row.keys():
        item["message_count"] = int(row["message_count"])
    return item


def _row_to_message(row: sqlite3.Row) -> Dict[str, Any]:
    metadata = _deserialize_metadata(row["metadata_json"])
    return {
        "id": row["id"],
        "conversation_id": row["conversation_id"],
        "role": row["role"],
        "content": row["content"],
        "created_at": row["created_at"],
        "request_id": row["request_id"],
        "metadata_json": row["metadata_json"],
        "metadata": metadata,
    }


class ChatMemoryRepository:
    """Data-access layer encapsulating all SQL and transaction handling."""

    def __init__(self, db_path: Optional[Union[str, Path]] = None) -> None:
        self.db_path = db_path

    def initialize(self) -> Path:
        return init_db(self.db_path)

    def list_conversations(self, limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 500))
        safe_offset = max(0, int(offset))

        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT
                    c.id,
                    c.title,
                    c.created_at,
                    c.updated_at,
                    COUNT(m.id) AS message_count
                FROM conversations c
                LEFT JOIN messages m ON m.conversation_id = c.id
                GROUP BY c.id
                ORDER BY c.updated_at DESC, c.created_at DESC, c.rowid DESC
                LIMIT ? OFFSET ?
                """,
                (safe_limit, safe_offset),
            ).fetchall()

        return [_row_to_conversation(row) for row in rows]

    def create_conversation(
        self,
        title: str,
        *,
        conversation_id: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> Dict[str, Any]:
        cid = conversation_id or str(uuid.uuid4())
        ts = now_iso or utc_now_iso()

        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO conversations (id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (cid, title, ts, ts),
            )
            row = conn.execute(
                "SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?",
                (cid,),
            ).fetchone()

        conv = _row_to_conversation(row, message_count=0)
        conv["messages"] = []
        return conv

    def get_conversation(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conv_row = conn.execute(
                "SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            if conv_row is None:
                return None

            msg_rows = conn.execute(
                """
                SELECT id, conversation_id, role, content, created_at, request_id, metadata_json
                FROM messages
                WHERE conversation_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (conversation_id,),
            ).fetchall()

        messages = [_row_to_message(row) for row in msg_rows]
        conv = _row_to_conversation(conv_row, message_count=len(messages))
        conv["messages"] = messages
        return conv

    def update_conversation_title(
        self,
        conversation_id: str,
        title: str,
        *,
        now_iso: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        ts = now_iso or utc_now_iso()
        with get_connection(self.db_path) as conn:
            cur = conn.execute(
                """
                UPDATE conversations
                SET title = ?, updated_at = ?
                WHERE id = ?
                """,
                (title, ts, conversation_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                """
                SELECT c.id, c.title, c.created_at, c.updated_at, COUNT(m.id) AS message_count
                FROM conversations c
                LEFT JOIN messages m ON m.conversation_id = c.id
                WHERE c.id = ?
                GROUP BY c.id
                """,
                (conversation_id,),
            ).fetchone()

        return _row_to_conversation(row) if row is not None else None

    def delete_conversation(self, conversation_id: str) -> bool:
        with get_connection(self.db_path) as conn:
            cur = conn.execute(
                "DELETE FROM conversations WHERE id = ?",
                (conversation_id,),
            )
            return cur.rowcount > 0

    def save_exchange(
        self,
        *,
        conversation_id: Optional[str],
        user_content: str,
        assistant_content: str,
        request_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        generated_title: str = "New Chat Session",
        default_titles: Sequence[str] = (),
        auto_create: bool = True,
        user_created_at: Optional[str] = None,
        assistant_created_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Atomically save a completed user/assistant turn and update conversation metadata."""
        cid = conversation_id or str(uuid.uuid4())
        user_ts = user_created_at or utc_now_iso()
        assistant_ts = assistant_created_at or utc_now_iso()
        if assistant_ts < user_ts:
            assistant_ts = user_ts

        user_msg_id = str(uuid.uuid4())
        assistant_msg_id = str(uuid.uuid4())
        metadata_json = _serialize_metadata(metadata)
        normalized_defaults = {t.strip().lower() for t in default_titles if t and t.strip()}

        with get_connection(self.db_path) as conn:
            conv_row = conn.execute(
                "SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?",
                (cid,),
            ).fetchone()

            if conv_row is None:
                if not auto_create:
                    raise ConversationNotFoundError(f"Conversation '{cid}' not found.")
                conn.execute(
                    """
                    INSERT INTO conversations (id, title, created_at, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (cid, generated_title, user_ts, assistant_ts),
                )
            else:
                count_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM messages WHERE conversation_id = ?",
                    (cid,),
                ).fetchone()
                existing_count = int(count_row["cnt"]) if count_row is not None else 0
                current_title = (conv_row["title"] or "").strip()
                should_update_title = existing_count == 0 and (
                    not current_title or current_title.lower() in normalized_defaults
                )
                if should_update_title:
                    conn.execute(
                        """
                        UPDATE conversations
                        SET title = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (generated_title, assistant_ts, cid),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE conversations
                        SET updated_at = ?
                        WHERE id = ?
                        """,
                        (assistant_ts, cid),
                    )

            conn.execute(
                """
                INSERT INTO messages (id, conversation_id, role, content, created_at, request_id, metadata_json)
                VALUES (?, ?, 'user', ?, ?, ?, NULL)
                """,
                (user_msg_id, cid, user_content, user_ts, request_id),
            )
            conn.execute(
                """
                INSERT INTO messages (id, conversation_id, role, content, created_at, request_id, metadata_json)
                VALUES (?, ?, 'assistant', ?, ?, ?, ?)
                """,
                (assistant_msg_id, cid, assistant_content, assistant_ts, request_id, metadata_json),
            )

            updated_conv_row = conn.execute(
                """
                SELECT c.id, c.title, c.created_at, c.updated_at, COUNT(m.id) AS message_count
                FROM conversations c
                LEFT JOIN messages m ON m.conversation_id = c.id
                WHERE c.id = ?
                GROUP BY c.id
                """,
                (cid,),
            ).fetchone()
            user_row = conn.execute(
                "SELECT id, conversation_id, role, content, created_at, request_id, metadata_json FROM messages WHERE id = ?",
                (user_msg_id,),
            ).fetchone()
            assistant_row = conn.execute(
                "SELECT id, conversation_id, role, content, created_at, request_id, metadata_json FROM messages WHERE id = ?",
                (assistant_msg_id,),
            ).fetchone()

        return {
            "conversation": _row_to_conversation(updated_conv_row),
            "user_message": _row_to_message(user_row),
            "assistant_message": _row_to_message(assistant_row),
        }

    def append_message(
        self,
        *,
        conversation_id: str,
        role: str,
        content: str,
        request_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        created_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Append a single validated message to an existing conversation."""
        ts = created_at or utc_now_iso()
        msg_id = str(uuid.uuid4())
        metadata_json = _serialize_metadata(metadata)

        with get_connection(self.db_path) as conn:
            exists = conn.execute(
                "SELECT 1 FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            if exists is None:
                raise ConversationNotFoundError(f"Conversation '{conversation_id}' not found.")

            conn.execute(
                """
                INSERT INTO messages (id, conversation_id, role, content, created_at, request_id, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (msg_id, conversation_id, role, content, ts, request_id, metadata_json),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (ts, conversation_id),
            )
            row = conn.execute(
                "SELECT id, conversation_id, role, content, created_at, request_id, metadata_json FROM messages WHERE id = ?",
                (msg_id,),
            ).fetchone()

        return _row_to_message(row)
