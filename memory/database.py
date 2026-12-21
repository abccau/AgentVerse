"""SQLite connection management and schema initialization for AgentVerse chat memory.

All database engine details and DDL are isolated inside this module so SQLite can
later be replaced with PostgreSQL (for example, Neon) without changing the
controller or frontend layers.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional, Union

ENV_DB_PATH = "AGENTVERSE_MEMORY_DB"
_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = _REPO_ROOT / "data" / "agentverse_memory.db"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    request_id TEXT,
    metadata_json TEXT,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_conversations_updated_at
    ON conversations(updated_at DESC, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_messages_conversation_created_at
    ON messages(conversation_id, created_at ASC);
"""


class MemoryDatabaseError(RuntimeError):
    """Raised when persistent chat memory storage cannot be accessed."""


class ConversationNotFoundError(LookupError):
    """Raised when a requested conversation ID does not exist."""


class InvalidConversationError(ValueError):
    """Raised when a conversation ID, title, or message payload is invalid."""


def utc_now_iso() -> str:
    """Return the current UTC timestamp formatted as ISO-8601 with millisecond precision."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def get_memory_db_path(db_path: Optional[Union[str, Path]] = None) -> Path:
    """Resolve the configured SQLite database path.

    Priority:
    1. Explicit ``db_path`` argument (useful for tests or CLI tools).
    2. ``AGENTVERSE_MEMORY_DB`` environment variable.
    3. Default ``<repo_root>/data/agentverse_memory.db``.
    """
    raw = str(db_path).strip() if db_path is not None else os.getenv(ENV_DB_PATH, "").strip()
    if not raw:
        return DEFAULT_DB_PATH

    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = _REPO_ROOT / candidate
    return candidate.resolve()


def _ensure_parent_dir(path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MemoryDatabaseError(
            f"Unable to create chat memory directory '{path.parent}': {exc}"
        ) from exc


@contextmanager
def get_connection(db_path: Optional[Union[str, Path]] = None) -> Iterator[sqlite3.Connection]:
    """Open a configured SQLite connection inside a transaction context.

    - Creates the parent directory if needed.
    - Enables ``PRAGMA foreign_keys = ON`` so cascading deletes work reliably.
    - Uses WAL journal mode and a busy timeout for concurrent local requests.
    - Commits on normal exit, rolls back on exception, and always closes the connection.
    """
    resolved = get_memory_db_path(db_path)
    _ensure_parent_dir(resolved)

    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(str(resolved), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA journal_mode = WAL;")
    except sqlite3.Error as exc:
        if conn is not None:
            conn.close()
        raise MemoryDatabaseError(
            f"Unable to open chat memory database '{resolved}': {exc}"
        ) from exc

    try:
        yield conn
        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        raise MemoryDatabaseError(f"Chat memory database error: {exc}") from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Optional[Union[str, Path]] = None) -> Path:
    """Create the chat memory tables and indexes if they do not already exist."""
    resolved = get_memory_db_path(db_path)
    with get_connection(resolved) as conn:
        conn.executescript(_SCHEMA_SQL)
    return resolved
