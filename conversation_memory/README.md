# AgentVerse Conversational Memory

Self-contained, offline-first persistent conversational memory package for AgentVerse (mirroring the `rag_agent/` module layout).

Uses **SQLite (WAL mode + foreign-key cascade)**, bounded **recent-message context budgeting**, **rolling summarization** (local Ollama compatible), **idempotent request handling**, and **per-session concurrency serialization**.

## Directory Structure

```text
conversation_memory/
├── __init__.py                 # Public package exports
├── config.py                   # MemorySettings (env MEMORY_* + optional YAML loader)
├── config.example.yaml         # Default PRD §11 configuration
├── schemas.py                  # Domain models, context contract, exceptions
├── migrations/
│   └── 001_conversation_memory.sql  # SQLite DDL (conversations, messages, indexes)
├── repository.py               # Thread-safe SQLite repository
├── context_builder.py          # Token estimator, priority budgeting, prompt formatting
├── summarizer.py               # Rolling summarizer (Ollama or injected generator)
├── service.py                  # ConversationMemoryService & full turn orchestration
├── integration.py              # Drop-in helpers for router, orchestrator, coding, research, RAG
├── api/
│   ├── __init__.py
│   ├── schemas.py              # FastAPI request/response models (PRD §9)
│   └── routes.py               # APIRouter (/api/v1/conversations/*) + standalone app factory
├── frontend/
│   ├── conversation_memory.css # Chat history sidebar styles
│   └── conversation_memory.js  # Self-contained session sidebar & API client
└── tests/
    ├── conftest.py
    ├── test_repository.py
    ├── test_context_builder.py
    ├── test_summarizer.py
    ├── test_service.py
    ├── test_memory_api.py
    └── test_agent_integration.py
```

## Configuration

Override defaults via environment variables (`MEMORY_*`) or `load_memory_settings("conversation_memory/config.example.yaml")`:

| Env Variable | Default | Description |
|---|---|---|
| `MEMORY_ENABLED` | `true` | Enable/disable context injection |
| `MEMORY_DATABASE_PATH` | `conversation_memory/data/conversations.db` | SQLite path (or `:memory:`) |
| `MEMORY_MAX_RECENT_MESSAGES` | `10` | Max recent completed messages included per turn |
| `MEMORY_MAX_CONTEXT_TOKENS` | `4096` | Total budget for system + query + evidence + memory |
| `MEMORY_SUMMARY_ENABLED` | `true` | Enable rolling summarization |
| `MEMORY_SUMMARY_TRIGGER_MESSAGES` | `20` | Completed messages required before summarizing older turns |
| `MEMORY_SUMMARY_MAX_TOKENS` | `800` | Max token size of stored rolling summary |
| `MEMORY_HISTORY_PAGE_SIZE` | `50` | Default message pagination size |
| `MEMORY_OLLAMA_URL` | `http://localhost:11434` | Local Ollama endpoint for summarization |
| `MEMORY_SUMMARY_MODEL` | `qwen3:8b` | Local Ollama model for summarization |

## REST API Endpoints (PRD §9)

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/conversations` | Create a new chat session (`{ "title": "..." }`) |
| `GET` | `/api/v1/conversations?limit=20&cursor=...` | List sessions (cursor-paginated, newest activity first) |
| `GET` | `/api/v1/conversations/{session_id}?limit=50&cursor=...` | Get session details + paginated messages |
| `PATCH` | `/api/v1/conversations/{session_id}` | Rename a session |
| `DELETE` | `/api/v1/conversations/{session_id}` | Delete session, messages, and summary (cascade) |
| `GET` | `/api/v1/memory/health` | Check SQLite WAL status, counts, and config |
| `POST` | `/api/v1/query` *(standalone app)* | Run a memory-backed turn returning `session_id`, `message_id`, `final_synthesized_answer`, and `memory` stats |

## Context Contract (PRD §8.4)

Passed in `QueryRequest.context`:

```json
{
  "history": [
    { "role": "user", "content": "Write a Python binary search function." },
    { "role": "assistant", "content": "Here is the binary search implementation..." }
  ],
  "conversation_summary": "",
  "memory_enabled": true
}
```

## Wiring into AgentVerse (Minimal Integration)

This feature is isolated in its own folder so existing AgentVerse files remain untouched until you are ready to mount it.

### 1. Mount session APIs in `controller/server.py`

```python
from conversation_memory.api.routes import router as memory_router
app.include_router(memory_router)  # Include BEFORE the SPA catch-all route
```

### 2. Run queries through `ConversationMemoryService.run_turn(...)`

```python
from conversation_memory import ConversationMemoryService

memory_service = ConversationMemoryService()

result = await memory_service.run_turn(
    query=payload.query,
    session_id=payload.session_id,   # None creates a new session
    request_id=payload.request_id,   # Prevents duplicate rows on retry
    base_context=context,
    handler=dispatch_to_planner_and_orchestrator,
)
```

### 3. Forward memory in Orchestrator & Agents

- **Orchestrator:** `step_context = attach_memory_to_step_context(step_context, request.context)`
- **Router / Planner:** `prompt = build_context_aware_router_prompt(query, context, explicit_mode=mode)`
- **Coding Agent:** `prompt = format_coding_prompt_with_memory(query, context, previous_results=previous_results)`
- **Research Agent:** `prompt = format_research_prompt_with_memory(query, context, response_mode=response_mode, context_block=context_block)`
- **RAG Agent:**
  - `retrieval_query = await rewrite_rag_query_with_history(query, context)`
  - `prompt = build_rag_prompt_with_memory(query, retrieved_evidence, context)`

### 4. Mount the Sidebar in Frontend

Include `conversation_memory/frontend/conversation_memory.css` and `conversation_memory/frontend/conversation_memory.js`, then call `window.AgentVerseMemory.mount({ container, onSelectSession, onNewChat, onDeleteActive })`.

## Running Tests

```powershell
python -m pytest conversation_memory/tests -v
```
