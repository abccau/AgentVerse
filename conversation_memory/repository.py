"""SQLite repository for persistent AgentVerse conversations, messages, and summaries."""

from __future__ import annotations

import base64
import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import DEFAULT_MIGRATION_PATH
from .schemas import (
    ConversationNotFoundError,
    ConversationPage,
    ConversationRecord,
    MessagePage,
    MessageRecord,
    MessageRole,
    MessageStatus,
    PersistenceError,
    RequestReplayState,
    utc_now_iso,
)

MIGRATION_VERSION = "001_conversation_memory"


def _encode_conv_cursor(updated_at: str, session_id: str) -> str:
    raw = json.dumps({"u": updated_at, "id": session_id}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_conv_cursor(cursor: str) -> Tuple[str, str]:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8"))
        updated_at = str(data["u"])
        session_id = str(data["id"])
        if not updated_at or not session_id:
            raise ValueError("Cursor fields cannot be empty.")
        return updated_at, session_id
    except Exception as exc:
        raise ValueError(f"Invalid conversation pagination cursor: {exc}") from exc


def _encode_msg_cursor(sequence_number: int) -> str:
    return base64.urlsafe_b64encode(f"seq:{sequence_number}".encode("utf-8")).decode("ascii")


def _decode_msg_cursor(cursor: str) -> int:
    try:
        decoded = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        if not decoded.startswith("seq:"):
            raise ValueError("Missing sequence prefix.")
        seq = int(decoded[4:])
        if seq < 0:
            raise ValueError("Sequence cursor must be >= 0.")
        return seq
    except Exception as exc:
        raise ValueError(f"Invalid message pagination cursor: {exc}") from exc


def _safe_json_loads(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


class SQLiteConversationRepository:
    """Thread-safe SQLite repository enforcing ordering, foreign-key cascade, and idempotency."""

    def __init__(
        self,
        db_path: str,
        *,
        busy_timeout_ms: int = 30000,
        migration_path: Optional[Path] = None,
    ) -> None:
        self.db_path = db_path
        self.busy_timeout_ms = busy_timeout_ms
        self.migration_path = migration_path or DEFAULT_MIGRATION_PATH
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._closed = False
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        try:
            if self.db_path != ":memory:":
                parent = Path(self.db_path).parent
                parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                self.db_path,
                timeout=max(1.0, self.busy_timeout_ms / 1000.0),
                isolation_level=None,  # Explicit transaction control (BEGIN IMMEDIATE / COMMIT)
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)};")
            if self.db_path != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.execute("PRAGMA synchronous = NORMAL;")
            return conn
        except sqlite3.Error as exc:
            raise PersistenceError(f"Failed to open conversation database '{self.db_path}': {exc}") from exc

    def _initialize(self) -> None:
        with self._lock:
            self._conn = self._connect()
            try:
                ddl = self.migration_path.read_text(encoding="utf-8")
                self._conn.executescript(ddl)
                # Ensure pragmas remain enabled after executescript
                self._conn.execute("PRAGMA foreign_keys = ON;")
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO schema_migrations (version, applied_at)
                    VALUES (?, ?)
                    """,
                    (MIGRATION_VERSION, utc_now_iso()),
                )
            except (OSError, sqlite3.Error) as exc:
                raise PersistenceError(f"Failed to initialize conversation schema: {exc}") from exc

    def _require_conn(self) -> sqlite3.Connection:
        if self._closed or self._conn is None:
            raise PersistenceError("Conversation database connection is closed.")
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None
            self._closed = True

    def __enter__(self) -> "SQLiteConversationRepository":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @staticmethod
    def _row_to_conversation(row: sqlite3.Row) -> ConversationRecord:
        keys = row.keys()
        msg_count = int(row["message_count"]) if "message_count" in keys and row["message_count"] is not None else None
        return ConversationRecord(
            session_id=row["id"],
            title=row["title"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            summary=row["summary"] or "",
            summary_through_sequence=int(row["summary_through_sequence"] or 0),
            next_sequence=int(row["next_sequence"] or 1),
            message_count=msg_count,
        )

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> MessageRecord:
        return MessageRecord(
            message_id=row["id"],
            session_id=row["conversation_id"],
            role=row["role"],
            content=row["content"],
            sequence_number=int(row["sequence_number"]),
            request_id=row["request_id"],
            agent=row["agent"],
            status=row["status"],
            created_at=row["created_at"],
            metadata=_safe_json_loads(row["metadata"]),
        )

    # ------------------------------------------------------------------
    # Conversations CRUD
    # ------------------------------------------------------------------

    def create_conversation(
        self,
        title: Optional[str] = None,
        *,
        session_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ConversationRecord:
        conv_id = (session_id or str(uuid.uuid4())).strip()
        conv_title = (title or "New Chat").strip() or "New Chat"
        now = utc_now_iso()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._lock:
            conn = self._require_conn()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO conversations (
                        id, title, created_at, updated_at,
                        summary, summary_through_sequence, next_sequence, metadata
                    ) VALUES (?, ?, ?, ?, '', 0, 1, ?)
                    """,
                    (conv_id, conv_title, now, now, meta_json),
                )
                conn.execute("COMMIT;")
            except sqlite3.Error as exc:
                self._rollback_safe(conn)
                raise PersistenceError(f"Failed to create conversation: {exc}") from exc

        return ConversationRecord(
            session_id=conv_id,
            title=conv_title,
            created_at=now,
            updated_at=now,
            summary="",
            summary_through_sequence=0,
            next_sequence=1,
            message_count=0,
        )

    def get_conversation(self, session_id: str) -> Optional[ConversationRecord]:
        with self._lock:
            conn = self._require_conn()
            try:
                row = conn.execute(
                    """
                    SELECT c.*,
                           (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
                    FROM conversations c
                    WHERE c.id = ?
                    """,
                    (session_id,),
                ).fetchone()
            except sqlite3.Error as exc:
                raise PersistenceError(f"Failed to fetch conversation '{session_id}': {exc}") from exc
        return self._row_to_conversation(row) if row is not None else None

    def list_conversations(
        self,
        *,
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> ConversationPage:
        page_limit = max(1, min(int(limit), 100))
        with self._lock:
            conn = self._require_conn()
            try:
                if cursor:
                    c_updated, c_id = _decode_conv_cursor(cursor)
                    rows = conn.execute(
                        """
                        SELECT c.*,
                               (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
                        FROM conversations c
                        WHERE (c.updated_at < ?)
                           OR (c.updated_at = ? AND c.id < ?)
                        ORDER BY c.updated_at DESC, c.id DESC
                        LIMIT ?
                        """,
                        (c_updated, c_updated, c_id, page_limit + 1),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT c.*,
                               (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
                        FROM conversations c
                        ORDER BY c.updated_at DESC, c.id DESC
                        LIMIT ?
                        """,
                        (page_limit + 1,),
                    ).fetchall()
            except ValueError:
                raise
            except sqlite3.Error as exc:
                raise PersistenceError(f"Failed to list conversations: {exc}") from exc

        has_more = len(rows) > page_limit
        sliced = rows[:page_limit]
        items = [self._row_to_conversation(r) for r in sliced]
        next_cursor = (
            _encode_conv_cursor(items[-1].updated_at, items[-1].session_id)
            if has_more and items
            else None
        )
        return ConversationPage(conversations=items, next_cursor=next_cursor, has_more=has_more)

    def update_title(self, session_id: str, title: str) -> ConversationRecord:
        cleaned = (title or "").strip()
        if not cleaned:
            raise ValueError("Conversation title cannot be empty.")
        now = utc_now_iso()
        with self._lock:
            conn = self._require_conn()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                cur = conn.execute(
                    "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                    (cleaned, now, session_id),
                )
                if cur.rowcount == 0:
                    conn.execute("ROLLBACK;")
                    raise ConversationNotFoundError(f"Conversation '{session_id}' not found.")
                conn.execute("COMMIT;")
            except ConversationNotFoundError:
                raise
            except sqlite3.Error as exc:
                self._rollback_safe(conn)
                raise PersistenceError(f"Failed to rename conversation '{session_id}': {exc}") from exc

        updated = self.get_conversation(session_id)
        if updated is None:
            raise ConversationNotFoundError(f"Conversation '{session_id}' not found.")
        return updated

    def update_summary(
        self,
        session_id: str,
        summary: str,
        through_sequence: int,
    ) -> ConversationRecord:
        now = utc_now_iso()
        with self._lock:
            conn = self._require_conn()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute(
                    "SELECT summary_through_sequence FROM conversations WHERE id = ?",
                    (session_id,),
                ).fetchone()
                if row is None:
                    conn.execute("ROLLBACK;")
                    raise ConversationNotFoundError(f"Conversation '{session_id}' not found.")
                conn.execute(
                    """
                    UPDATE conversations
                    SET summary = ?, summary_through_sequence = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (summary or "", max(0, int(through_sequence)), now, session_id),
                )
                conn.execute("COMMIT;")
            except ConversationNotFoundError:
                raise
            except sqlite3.Error as exc:
                self._rollback_safe(conn)
                raise PersistenceError(f"Failed to update summary for '{session_id}': {exc}") from exc

        updated = self.get_conversation(session_id)
        if updated is None:
            raise ConversationNotFoundError(f"Conversation '{session_id}' not found.")
        return updated

    def delete_conversation(self, session_id: str) -> bool:
        with self._lock:
            conn = self._require_conn()
            try:
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("BEGIN IMMEDIATE;")
                cur = conn.execute("DELETE FROM conversations WHERE id = ?", (session_id,))
                conn.execute("COMMIT;")
                return cur.rowcount > 0
            except sqlite3.Error as exc:
                self._rollback_safe(conn)
                raise PersistenceError(f"Failed to delete conversation '{session_id}': {exc}") from exc

    # ------------------------------------------------------------------
    # Messages CRUD & Idempotency
    # ------------------------------------------------------------------

    def append_message(
        self,
        session_id: str,
        role: MessageRole,
        content: str,
        *,
        request_id: Optional[str] = None,
        agent: Optional[str] = None,
        status: MessageStatus = "completed",
        metadata: Optional[Dict[str, Any]] = None,
        auto_title: Optional[str] = None,
    ) -> Tuple[MessageRecord, bool]:
        """Atomically append a message and return (message, created_new).

        If a message with the same (session_id, request_id, role) already exists,
        returns the existing record with created_new=False (retry idempotency).
        """
        msg_id = str(uuid.uuid4())
        now = utc_now_iso()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)

        with self._lock:
            conn = self._require_conn()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conv = conn.execute(
                    "SELECT id, title, next_sequence FROM conversations WHERE id = ?",
                    (session_id,),
                ).fetchone()
                if conv is None:
                    conn.execute("ROLLBACK;")
                    raise ConversationNotFoundError(f"Conversation '{session_id}' not found.")

                if request_id:
                    existing = conn.execute(
                        """
                        SELECT * FROM messages
                        WHERE conversation_id = ? AND request_id = ? AND role = ?
                        """,
                        (session_id, request_id, role),
                    ).fetchone()
                    if existing is not None:
                        conn.execute("COMMIT;")
                        return self._row_to_message(existing), False

                seq = int(conv["next_sequence"] or 1)
                conn.execute(
                    """
                    INSERT INTO messages (
                        id, conversation_id, role, content, sequence_number,
                        request_id, agent, status, created_at, metadata
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (msg_id, session_id, role, content, seq, request_id, agent, status, now, meta_json),
                )

                new_title = conv["title"]
                if auto_title and (new_title == "New Chat" or not new_title.strip()) and seq == 1:
                    new_title = auto_title

                conn.execute(
                    """
                    UPDATE conversations
                    SET next_sequence = ?, updated_at = ?, title = ?
                    WHERE id = ?
                    """,
                    (seq + 1, now, new_title, session_id),
                )
                conn.execute("COMMIT;")
            except ConversationNotFoundError:
                raise
            except sqlite3.Error as exc:
                self._rollback_safe(conn)
                raise PersistenceError(f"Failed to append message to '{session_id}': {exc}") from exc

        return (
            MessageRecord(
                message_id=msg_id,
                session_id=session_id,
                role=role,
                content=content,
                sequence_number=seq,
                request_id=request_id,
                agent=agent,
                status=status,
                created_at=now,
                metadata=dict(metadata or {}),
            ),
            True,
        )

    def update_message(
        self,
        message_id: str,
        *,
        content: Optional[str] = None,
        status: Optional[MessageStatus] = None,
        agent: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[MessageRecord]:
        now = utc_now_iso()
        with self._lock:
            conn = self._require_conn()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                existing = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
                if existing is None:
                    conn.execute("ROLLBACK;")
                    return None
                new_content = existing["content"] if content is None else content
                new_status = existing["status"] if status is None else status
                new_agent = existing["agent"] if agent is None else agent
                merged_meta = _safe_json_loads(existing["metadata"])
                if metadata:
                    merged_meta.update(metadata)
                conn.execute(
                    """
                    UPDATE messages
                    SET content = ?, status = ?, agent = ?, metadata = ?
                    WHERE id = ?
                    """,
                    (new_content, new_status, new_agent, json.dumps(merged_meta, ensure_ascii=False), message_id),
                )
                conn.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?",
                    (now, existing["conversation_id"]),
                )
                row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
                conn.execute("COMMIT;")
            except sqlite3.Error as exc:
                self._rollback_safe(conn)
                raise PersistenceError(f"Failed to update message '{message_id}': {exc}") from exc
        return self._row_to_message(row) if row is not None else None

    def get_messages(
        self,
        session_id: str,
        *,
        limit: int = 50,
        cursor: Optional[str] = None,
        include_failed: bool = True,
    ) -> MessagePage:
        page_limit = max(1, min(int(limit), 500))
        with self._lock:
            conn = self._require_conn()
            try:
                conv = conn.execute("SELECT id FROM conversations WHERE id = ?", (session_id,)).fetchone()
                if conv is None:
                    raise ConversationNotFoundError(f"Conversation '{session_id}' not found.")

                params: List[Any] = [session_id]
                where_parts = ["conversation_id = ?"]
                if cursor:
                    after_seq = _decode_msg_cursor(cursor)
                    where_parts.append("sequence_number > ?")
                    params.append(after_seq)
                if not include_failed:
                    where_parts.append("status = 'completed'")
                params.append(page_limit + 1)

                sql = f"""
                    SELECT * FROM messages
                    WHERE {' AND '.join(where_parts)}
                    ORDER BY sequence_number ASC
                    LIMIT ?
                """
                rows = conn.execute(sql, params).fetchall()
            except (ConversationNotFoundError, ValueError):
                raise
            except sqlite3.Error as exc:
                raise PersistenceError(f"Failed to fetch messages for '{session_id}': {exc}") from exc

        has_more = len(rows) > page_limit
        sliced = rows[:page_limit]
        items = [self._row_to_message(r) for r in sliced]
        next_cursor = _encode_msg_cursor(items[-1].sequence_number) if has_more and items else None
        return MessagePage(messages=items, next_cursor=next_cursor, has_more=has_more)

    def get_recent_completed_messages(
        self,
        session_id: str,
        *,
        limit: int = 10,
        exclude_request_id: Optional[str] = None,
        exclude_message_id: Optional[str] = None,
    ) -> List[MessageRecord]:
        """Return the latest completed messages for a session in chronological order."""
        if limit <= 0:
            return []
        with self._lock:
            conn = self._require_conn()
            try:
                conv = conn.execute("SELECT id FROM conversations WHERE id = ?", (session_id,)).fetchone()
                if conv is None:
                    raise ConversationNotFoundError(f"Conversation '{session_id}' not found.")

                where_parts = ["conversation_id = ?", "status = 'completed'"]
                params: List[Any] = [session_id]
                if exclude_request_id:
                    where_parts.append("(request_id IS NULL OR request_id != ?)")
                    params.append(exclude_request_id)
                if exclude_message_id:
                    where_parts.append("id != ?")
                    params.append(exclude_message_id)
                params.append(int(limit))

                sql = f"""
                    SELECT * FROM messages
                    WHERE {' AND '.join(where_parts)}
                    ORDER BY sequence_number DESC
                    LIMIT ?
                """
                rows = conn.execute(sql, params).fetchall()
            except ConversationNotFoundError:
                raise
            except sqlite3.Error as exc:
                raise PersistenceError(f"Failed to load history for '{session_id}': {exc}") from exc

        # Reverse so caller always receives chronological order (oldest -> newest)
        return [self._row_to_message(r) for r in reversed(rows)]

    def get_messages_for_summarization(
        self,
        session_id: str,
        *,
        after_sequence: int,
        before_sequence_exclusive: int,
    ) -> List[MessageRecord]:
        """Return completed messages strictly between the previous summary and the recent window."""
        if before_sequence_exclusive <= after_sequence:
            return []
        with self._lock:
            conn = self._require_conn()
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE conversation_id = ?
                      AND status = 'completed'
                      AND sequence_number > ?
                      AND sequence_number < ?
                    ORDER BY sequence_number ASC
                    """,
                    (session_id, int(after_sequence), int(before_sequence_exclusive)),
                ).fetchall()
            except sqlite3.Error as exc:
                raise PersistenceError(f"Failed to load messages for summary in '{session_id}': {exc}") from exc
        return [self._row_to_message(r) for r in rows]

    def count_completed_messages(
        self,
        session_id: str,
        *,
        after_sequence: int = 0,
    ) -> int:
        with self._lock:
            conn = self._require_conn()
            try:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt FROM messages
                    WHERE conversation_id = ? AND status = 'completed' AND sequence_number > ?
                    """,
                    (session_id, int(after_sequence)),
                ).fetchone()
            except sqlite3.Error as exc:
                raise PersistenceError(f"Failed to count messages in '{session_id}': {exc}") from exc
        return int(row["cnt"]) if row is not None else 0

    def get_replay_state(self, session_id: str, request_id: str) -> Optional[RequestReplayState]:
        """Inspect persisted messages for (session_id, request_id) to handle retries safely."""
        with self._lock:
            conn = self._require_conn()
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE conversation_id = ? AND request_id = ?
                    ORDER BY sequence_number ASC
                    """,
                    (session_id, request_id),
                ).fetchall()
            except sqlite3.Error as exc:
                raise PersistenceError(f"Failed to check request state '{request_id}': {exc}") from exc

        if not rows:
            return None

        user_msg: Optional[MessageRecord] = None
        assistant_msg: Optional[MessageRecord] = None
        for r in rows:
            msg = self._row_to_message(r)
            if msg.role == "user":
                user_msg = msg
            elif msg.role == "assistant":
                assistant_msg = msg

        if assistant_msg is not None:
            if assistant_msg.status == "completed":
                return RequestReplayState(
                    session_id=session_id,
                    request_id=request_id,
                    status="completed",
                    user_message=user_msg,
                    assistant_message=assistant_msg,
                )
            if assistant_msg.status == "failed":
                return RequestReplayState(
                    session_id=session_id,
                    request_id=request_id,
                    status="failed",
                    user_message=user_msg,
                    assistant_message=assistant_msg,
                )
        return RequestReplayState(
            session_id=session_id,
            request_id=request_id,
            status="in_progress",
            user_message=user_msg,
            assistant_message=assistant_msg,
        )

    def health_check(self) -> Dict[str, Any]:
        with self._lock:
            conn = self._require_conn()
            try:
                conn.execute("SELECT 1;").fetchone()
                mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
                fk = bool(conn.execute("PRAGMA foreign_keys;").fetchone()[0])
                conv_count = int(conn.execute("SELECT COUNT(*) FROM conversations;").fetchone()[0])
                msg_count = int(conn.execute("SELECT COUNT(*) FROM messages;").fetchone()[0])
            except sqlite3.Error as exc:
                raise PersistenceError(f"Database health check failed: {exc}") from exc
        return {
            "status": "healthy",
            "database_path": self.db_path,
            "journal_mode": mode,
            "foreign_keys": fk,
            "conversation_count": conv_count,
            "message_count": msg_count,
        }

    @staticmethod
    def _rollback_safe(conn: sqlite3.Connection) -> None:
        try:
            conn.execute("ROLLBACK;")
        except sqlite3.Error:
            pass
