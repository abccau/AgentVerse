# AgentVerse Chat Memory (`memory/`)

Persistent, local-first conversation and message storage for AgentVerse using SQLite.

## Architecture

| File | Responsibility |
| --- | --- |
| `__init__.py` | Package marker and public exports |
| `database.py` | Resolves `AGENTVERSE_MEMORY_DB`, creates parent directory, opens SQLite connections (`PRAGMA foreign_keys = ON`, WAL mode), and initializes schema |
| `repository.py` | Parameterized SQL queries and atomic transaction handling |
| `service.py` | Controller-friendly API with validation, title generation, and metadata sanitization |

`controller/server.py` calls only `memory.service` and never executes SQL directly.

## Configuration

Set `AGENTVERSE_MEMORY_DB` to override the default SQLite file location:

```bash
AGENTVERSE_MEMORY_DB=data/agentverse_memory.db
```

- Relative paths resolve against the repository root.
- The parent directory is created automatically.
- The schema is initialized automatically on controller startup.
- All database files and SQLite journal files (`data/`, `*.db`, `*.db-wal`, `*.db-shm`, `*.db-journal`) are excluded by `.gitignore`.

## Data Model

### `conversations`

| Column | Type | Purpose |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | Stable UUID conversation ID across turns |
| `title` | `TEXT NOT NULL` | Sidebar label, initialized from the first user prompt |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 creation timestamp |
| `updated_at` | `TEXT NOT NULL` | UTC ISO-8601 timestamp of the latest saved message |

### `messages`

| Column | Type | Purpose |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | Unique message UUID |
| `conversation_id` | `TEXT NOT NULL` | Foreign key to `conversations(id)` with `ON DELETE CASCADE` |
| `role` | `TEXT NOT NULL` | `'user'` or `'assistant'` |
| `content` | `TEXT NOT NULL` | Message text |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 message timestamp |
| `request_id` | `TEXT` | Optional per-turn ID correlating with the execution trace |
| `metadata_json` | `TEXT` | Sanitized, compact response metadata (no credentials/secrets) |

## Privacy & Deployment Notes

- AgentVerse currently has no user authentication. Anyone with network access to the controller can read or delete stored conversations unless access controls are added.
- `service.py` allowlists response metadata and strips secret-like keys before persisting `metadata_json`.
- Back up `data/agentverse_memory.db` (and prefer SQLite's online backup API or stopping the controller first when using WAL mode):
  ```bash
  python -c "import sqlite3; src=sqlite3.connect('data/agentverse_memory.db'); dst=sqlite3.connect('data/agentverse_memory.backup.db'); src.backup(dst); dst.close(); src.close()"
  ```

## Migration Path to PostgreSQL / Neon

Because database connections, DDL, and SQL are isolated in `memory/` with portable column types, stable UUIDs, and UTC ISO-8601 timestamps:

1. Add a PostgreSQL driver (and optionally SQLAlchemy + Alembic) and configure a database URL env var (e.g. `AGENTVERSE_MEMORY_DATABASE_URL`).
2. Implement the PostgreSQL schema via migrations.
3. Copy rows from SQLite `conversations` and `messages` into PostgreSQL while preserving `id`, `conversation_id`, `created_at`, `updated_at`, and `request_id`.
4. Verify row counts, message ordering, and foreign-key integrity.
5. Back up the SQLite file before switching the deployment.

## UI Integration: ChatGPT-Style Inline Sidebar History

Implemented using the existing SQLite-backed `/api/v1/conversations*` endpoints as the single source of truth, without hand-editing the compiled React bundle (`frontend/assets/index-DPDxsEit.js`):

| Component | Path | Responsibility |
| --- | --- | --- |
| Styles | `frontend/chat_memory.css` | Inline sidebar `Chats` list styles, inline workspace thread bubbles, dark/light theme support, focus-visible rings, and dismissible error banner. No floating toggle or drawer styles. |
| Controller Bridge | `frontend/chat_memory.js` | Mounts the persistent `Chats` section directly inside `<aside>` (replacing React's mock `Recent Chats` header/list), hides the sidebar footer `v2.4` label, hooks `New Chat Session`, renders selected sessions inline inside the normal Chat Workspace scroller using safe `textContent` DOM APIs, handles loading/empty/retryable errors, prevents stale responses via `detailRequestSeq`, and attaches `conversation_id` + per-turn `request_id` to `POST /api/v1/query`. |
| Entry | `frontend/index.html` | Single initialization path loading `/static/chat_memory.css` and `/static/chat_memory.js`. |
| Backend API | `controller/server.py` + `memory/` | `GET/POST /api/v1/conversations`, `GET/PATCH/DELETE /api/v1/conversations/{id}`, `GET /api/v1/memory/health`, and `POST /api/v1/query` persistence (`conversation_id`, `conversation_title`, `history_saved`, `history_error`). |

### Behavior summary
- **Single persistent sidebar list**: All saved conversations appear in one scrollable `Chats` section beneath navigation in `<aside>`, ordered by `updated_at` descending with relative timestamps, message counts, active `aria-current="true"` highlight, and explicit rename/delete buttons (`stopPropagation`, `aria-label`).
- **Removed duplicate UI**: No floating/bottom **Recent Chats** button, no separate slide-over drawer, no floating thread overlay, and no `v2.4` footer badge.
- **Session isolation**: Clicking a session loads its complete ordered message history inline inside the normal Chat Workspace; `New Chat Session` clears the active ID (deferring DB creation until the first message) while leaving all older sessions intact in the sidebar.
- **Safe failure handling**: If session detail fails to load, the active session ID and visible thread are preserved and a dismissible error banner is displayed. If saving fails (`history_saved === false`), a warning banner appears while preserving the assistant reply.
