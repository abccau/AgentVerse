# AgentVerse — Distributed Multi-Agent AI Platform

AgentVerse is an enterprise-grade distributed multi-agent intelligence platform designed to operate across multiple physical laptops/workstations over a Local Area Network (LAN), fully capable of running offline in air-gapped environments using local LLMs (via Ollama).

---

## 1. System Architecture & Concept

AgentVerse delegates complex queries across specialized physical machines rather than relying on a monolithic agent:

```
[ User Browser / UI Client ]
           |
           v
+--------------------------------------------------------+
|  Laptop 1: Controller Gateway (Port 8000 / 8501)       |
|  - Web Dashboard & REST API (/api/v1/query)            |
|  - Forwards every query to Planner -> Orchestrator     |
+--------------------------------------------------------+
           | 1. HTTP POST (/planner/process)
           v
+--------------------------------------------------------+
|  Laptop 2: Brain Node (Port 8001)                      |
|  - Planner: produces a structured Plan (DAG of steps)  |
|    from the explicit service catalog                   |
|  - Orchestrator: executes the Plan concurrently across |
|    dependency-ready steps (no keyword reclassification)|
+--------------------------------------------------------+
           | 2. HTTP POST (/orchestrator/process with Plan)
           | 3. Dispatches step requests concurrently:
           v
+---------------------------------------+---------------------------------------+
| Laptop 3: Worker 1 (Port 8003)        | Laptop 4: Worker 2 (Port 8003)        |
| coding (/coding/process)              | research (/research/process)          |
| - Code generation & explanations      | - Structured research briefings &     |
|   via local LLM (no sandbox)          |   analysis via local LLM (no web/RAG) |
+---------------------------------------+---------------------------------------+
```

### Roles & Responsibilities

| Machine | Role Name | Default Port | Exposed Service(s) | Planner Selectable | Actual Capabilities | Default Local Model |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Laptop 1** | `controller` | `8000` / `8501` | Gateway API (`/api/v1/query`), Cluster Health (`/api/v1/cluster`), Static UI | No | Sends every query to Planner, hands structured `Plan` to Orchestrator, reports actual hops | None |
| **Laptop 2** | `brain` | `8001` | `planner`, `orchestrator` | No (control plane) | `planner`: returns typed `Plan` DAG from registered service catalog; `orchestrator`: dispatches ready steps concurrently and enforces dependencies | `qwen3:8b` |
| **Laptop 3** | `worker_1` | `8003` | `coding` | Yes | Generates source code, algorithms, debugging help, and explanations via local LLM (no code execution sandbox) | `qwen2.5:1.5b` |
| **Laptop 4** | `worker_2` | `8003` | `research` | Yes | Produces research briefings, explanations, comparisons, and analysis via local LLM (no live web search, no RAG/vector store) | `qwen3:8b` |
| *Optional* | `workers` | `8003` | `research`, `coding`, `tools` | `research`/`coding`: Yes; `tools`: No | `workers` is not registered in the default `config/network.yaml`; `tools` is an unimplemented mock stub and is excluded from planner selection | Multi-model |

### Request Flow, Plan Contract & Canonical Modes

Every user request follows:

`User → Controller → Planner → Orchestrator → Selected Service Node(s) → Orchestrator → Controller → User`

- **Active role files**:
  - `brain` loads `config/roles/brain.yaml` (`planner`, `orchestrator`).
  - `worker_1` loads `config/roles/worker_1.yaml` (`coding` — specialized implementation/debugging only).
  - `worker_2` loads `config/roles/worker_2.yaml` (`research` — default conversational Q&A + explicit reports; `web_search` — DDGS evidence only; `rag` — Qdrant KB).
  - `config/roles/workers.yaml` is inactive unless a `workers` entry is added to `config/network.yaml`; its descriptions are kept aligned with the active role files.
- **Canonical mode contract (`common/mode_contract.py`)**:
  - Both `controller/server.py` and `controller/main.py` normalize incoming `mode`, `response_mode`, and `export_docx` once into `requested_mode` (`auto | conversation | report | coding`), `response_mode` (`conversation | report`), and `response_mode_source` (`explicit | auto`).
  - `Auto` and omitted mode default to `conversation`. Only explicit UI/API report mode or an unambiguous formal deliverable request (report, case study, executive summary, write-up, `.docx`) selects `report`. Web search requirement is a separate decision and never turns conversation into report mode.
  - Responses include `diagnostics` (`requested_mode`, `response_mode_source`, `planner_intent`, `validated_intent`, `selected_services`, `response_mode`, `web_search_policy`, `web_search_status`, `overrides`) displayed in the Completed Execution Trace HUD.
- **Service catalog (`common/registry.py`)**: `get_service_catalog()` exposes only services that are registered in `config/network.yaml`, marked `expose: true` and `selectable: true` in `config/roles/*.yaml`, have an explicit `description`, and point to an existing handler file.
- **Structured plan (`common/schemas.py`)**:
  - `PlannerResponse` returns a typed `Plan` containing `request_id`, `objective`, and `steps` (each with `id`, `service`, `task`, `depends_on`, `input`).
  - `Plan` validates unique step IDs, valid dependency references, no self-dependencies, and acyclicity.
  - `OrchestratorRequest` accepts `{request_id, query, plan, session_id, context}` directly.
- **No bypass / no reclassification**:
  - `controller/server.py` and `controller/main.py` never route queries directly to workers via regex or mode rules. Selected mode is normalized into context and passed to the planner.
  - `nodes/orchestrator/orchestrator.py` executes the planner's steps mechanically, launching all dependency-ready steps concurrently and waiting for prerequisites before dependent steps.
  - Workflow traces reflect only the HTTP calls actually executed.

### Completed Execution Trace

- **Where trace events are recorded**: `common/http_client.py` (`_traced_post`) records separate directed `request` and reverse-direction `response` `TraceEvent` objects (`common/schemas.py`) right where `call_planner()`, `call_orchestrator()`, and `call_agent()` send HTTP requests and receive responses, HTTP errors, timeouts, or connection failures. Each query uses a fresh request-scoped list (no global mutable state).
- **How node addresses are mapped**:
  - `planner`, `orchestrator`, and worker nodes resolve from `config/network.yaml` and `config/roles/*.yaml` via `common/registry.py`.
  - The controller's own advertised address uses `laptops.controller.ip` paired with the **actual ASGI/Uvicorn listener port** from the incoming request scope (never assuming `ui_port` when started with a different `--port`). If the listener port cannot be determined, it is reported as unavailable.
  - `GET /api/v1/cluster` exposes `configured_ui_port`, `actual_port`, and `port_mismatch` when they differ.
- **When and how the graph renders**: `frontend/workflow_graph.js` renders the trace **after** the query response completes (labeled **Completed Execution Trace**, with no live-tracking claims). If no trace events exist, it displays **Trace unavailable**. It contains zero hard-coded IP addresses or ports and escapes all trace-derived text before inserting it into HTML.
- **Parallel calls, errors, and undispatched steps**:
  - Independent concurrent worker calls share overlapping `[started_at, completed_at]` intervals; the UI renders them as parallel branches in the topology view and overlapping horizontal bars in the execution timeline.
  - Timeouts, connection errors, non-2xx HTTP statuses, and `status="error"` responses appear as explicit failed/timeout reverse-direction response events.
  - Planned steps that were never dispatched (e.g., skipped after a prerequisite failure or unregistered service) appear in the **Planned Steps Not Dispatched** table and never as network hops.
- **Limitations**:
  - Displayed node addresses are the **configured endpoints** the system intended to contact, not verified remote peer identities.
  - HTTP `200`/success trace outcomes reflect **transport status only**, not proof that a worker model produced a non-fallback answer.

### Knowledge Base & RAG Integration (Remote Worker 2)

- **Worker 2 hosts the full RAG API**: `run_node.py --role worker_2` mounts `rag_agent.api.routes.router` (`/rag/health`, `/rag/ingest`, `/rag/query`, `/rag/documents`, `/rag/documents/{document_id}`, and `/rag/process` once) alongside `/research/process` and `/web_search/process`. Ingestion, retrieval, and generation execute on Worker 2 using its local `.env`, Ollama, and Qdrant settings.
- **Controller forwards `/rag/*` routes**: `controller/server.py` does **not** import `rag_agent` locally; it resolves Worker 2's origin via `get_rag_worker_origin()` (`config/network.yaml` + `config/roles/worker_2.yaml`) and forwards `GET /rag/health`, `POST /rag/ingest`, `POST /rag/query`, `GET /rag/documents`, and `DELETE /rag/documents/{document_id}` **before** the SPA catch-all route, preserving query params, multipart uploads, status codes, content types, upload limits (`413`), and returning `503`/`504` when Worker 2 is unavailable. Normal chat continues working when Worker 2/Qdrant/Ollama are offline.
- **Role registration & chat orchestration**: `config/roles/worker_2.yaml` exposes `rag` (`rag_agent.agent:handle`) with `selectable: true` and a capability description scoped to private/indexed Knowledge Base documents so the planner selects `rag` (dispatching `/rag/process` with citations) for document-grounded questions while leaving greetings, general chat, coding, and public web searches on their existing paths.
- **UI integration**: `frontend/knowledge_base.js` + `frontend/knowledge_base.css` (linked from `frontend/index.html`) connect the existing **Knowledge Base** navigation item to the Controller's same-origin `/rag/*` routes inside the full-size workspace container without modifying the minified React bundle. Supported file types: `.pdf`, `.docx`, `.txt`, `.md`, `.csv`. Knowledge Base queries use `POST /rag/query` directly (separate from normal chat) and display exact citations or `"insufficient information in the indexed documents"`.
- **ChatGPT-style Markdown & citation rendering**: Because this offline LAN checkout contains only the compiled React bundle (`frontend/assets/index-DPDxsEit.js`, no `package.json`/source tree), `frontend/markdown_renderer.js` + `frontend/markdown_renderer.css` provide a zero-dependency, offline-safe renderer with raw HTML disabled and strict URL allowlisting (`http://`, `https://`, single-slash relative). It renders headings, lists, emphasis, responsive tables, scrollable fenced code blocks with language labels and copy buttons, and numbered inline citations (`[1]`, `[2]`, linking web URLs separately from document badges) across live assistant bubbles (non-destructive sibling overlay), reloaded SQLite history (`frontend/chat_memory.js`), and Knowledge Base answers (`frontend/knowledge_base.js`). Automated tests live in `frontend/tests/test_markdown_renderer.cjs` and `nodes/research/tests/test_research_formatting.py`.
- **Qdrant & Docker Desktop setup**: See [rag_agent/README.md](rag_agent/README.md), [docker-compose.rag.yml](docker-compose.rag.yml), [.env.example](.env.example), and [scripts/start_qdrant.ps1](scripts/start_qdrant.ps1).
  - Pull required Ollama models: `ollama pull nomic-embed-text` and `ollama pull qwen3:8b`.
  - Single-laptop Compose binds Qdrant to `127.0.0.1:6333` with named volume `agentverse_qdrant_data` and `restart: unless-stopped`. Enable **Start Docker Desktop when you sign in** and schedule `scripts/start_qdrant.ps1` at sign-in for background startup.
  - **WARNING:** Never run `docker compose -f docker-compose.rag.yml down -v` — deleting the named volume permanently destroys indexed data.
- **Auth scope note**: Optional `RAG_API_KEY` / `RAG_SERVICE_TOKEN` are local-development/service credentials only, not full multi-user authentication. Never place keys in frontend assets.

### Persistent Chat Memory (SQLite)

- **Authoritative store (`memory/`)**: SQLite WAL database configured via `AGENTVERSE_MEMORY_DB` (default `data/agentverse_memory.db`, parent dir created automatically, schema initialized during FastAPI lifespan startup in `controller/server.py`). All database files (`data/`, `*.db`, `*.db-wal`, `*.db-shm`, `*.db-journal`, `*.sqlite`) are gitignored.
- **Controller endpoints** (zero direct SQL in `controller/server.py`):
  - `GET /api/v1/conversations` (newest activity first; returns `{conversations, count}`)
  - `POST /api/v1/conversations` (`201`)
  - `GET /api/v1/conversations/{conversation_id}` (`400`/`404`/`503`)
  - `PATCH /api/v1/conversations/{conversation_id}` (rename title)
  - `DELETE /api/v1/conversations/{conversation_id}` (`200`/`400`/`404`/`503`, cascades to child messages)
  - `GET /api/v1/memory/health` (SQLite WAL health and conversation count)
- **Atomic turn persistence & non-fatal errors**: `POST /api/v1/query` accepts optional `conversation_id` (or `session_id` alias), keeps a separate per-turn `request_id`, atomically saves user + assistant exchanges (including `UNAVAILABLE`/`BLOCKED` policy replies), strips secret-like metadata keys (capped at 16 KB), and returns `conversation_id`, `conversation_title`, `history_saved`, and `history_error`. On storage failure, the query still returns its answer with `history_saved: false`.
- **Multi-turn LLM context forwarding**: Before calling the planner/orchestrator, `controller/server.py` reads prior messages from `memory/` and bounds them using `conversation_memory.context_builder.ContextBuilder` (`MEMORY_MAX_RECENT_MESSAGES`, `MEMORY_MAX_CONTEXT_TOKENS`). Distributed workers stay stateless; `nodes/web_search/agent.py` ignores history/summaries so private chat turns are never sent to DDGS.
- **Frontend**: [chat_memory.js](frontend/chat_memory.js) & [chat_memory.css](frontend/chat_memory.css) (linked in [index.html](frontend/index.html)) provide the **Recent Chats** sidebar, **New Chat** button, rename/delete controls, thread overlay (positioned above the composer via `ResizeObserver`), dismissible error banners (including `history_saved === false`), dark/light theme support, and HTML escaping — without editing the compiled React bundle.
- **WAL-safe backup**:
  ```bash
  python -c "import sqlite3; src=sqlite3.connect('data/agentverse_memory.db'); dst=sqlite3.connect('data/agentverse_memory.backup.db'); src.backup(dst); dst.close(); src.close()"
  ```
- **Privacy note**: AgentVerse currently has no user authentication; anyone with network access to the controller can read or delete stored conversations.
- **Directory structure addition**: `memory/` (`__init__.py`, `database.py`, `repository.py`, `service.py`, `README.md`, `tests/test_chat_memory.py`).

### Optional Web Evidence Search (DDGS)

- **Chosen provider**: Provider-neutral **DDGS** (`ddgs` package, `nodes/web_search/`, service ID `web_search`). No API key or cloud account is required. Replaces the former Vertex AI Gemini / Google Search grounding integration.
- **Evidence-only separation & planner enforcement**: `web_search` returns normalized candidate search hits (`title`, `url`, `snippet`, `domain`, `published_at`, `rank`, `retrieved_at`, `backend`) and **never** writes prose answers, reports, or DOCX files. In `nodes/orchestrator/planner.py`, the planner enforces classification rules across policies:
  - `auto`: `research` alone for stable explanations, definitions, general knowledge, and evergreen reports; `web_search` → `research` for current facts, recent events, latest versions, changing prices/schedules, explicit searches, or external citations. If the model marks `web_search_required: true` without a search step, the validator deterministically injects one and attaches it to `research.depends_on`. Search-only plans are allowed only when the user explicitly requests raw links/URLs only; otherwise `research` is appended.
  - `required`: requires an available search service (errors clearly if unavailable) and forces a `web_search` → `research` plan even if the model returns `web_search_required: false`.
  - `disabled`: rejects any `web_search` step and surfaces `web_search_limitation` in metadata if a query needs current verification.
  - Report vs. conversation mode remains independent of web search, and indexed-document questions stay on `rag` without sending private document content to external search.
  - Deterministic tests live in `nodes/orchestrator/tests/test_planner_classification.py`; live-model evaluation runs via `scripts/eval_planner_classification.py`.
- **Report evaluator**: `nodes/evaluator/report_evaluator.py` checks eligible formal reports authored by `research` using `DDGSWebSearchProvider` and local Ollama snippet comparison (`verification_mode = "ddgs_snippet_verification"`).
- **Privacy boundary**: Only the minimal public search query (or standalone claim text in the evaluator) is sent to DDGS. Uploaded Knowledge Base / RAG documents, private context, and credentials are **never** forwarded externally.
- **Known limitation**: DDGS is an unofficial metasearch library whose upstream engines can throttle, return empty results, or change layout. Failures surface truthfully as `NO_RESULTS`, `TIMEOUT`, `RATE_LIMITED`, or `PROVIDER_ERROR` with zero mock results.
- **Default state**: Disabled (`WEB_SEARCH_ENABLED=false`, `external_access_enabled: false` in `config/controller.yaml`, `selectable: false` in `config/roles/worker_2.yaml`). Local chat and local research continue working without external search.
- **To enable (one-time setup)**:
  1. Ensure `ddgs>=9.0.0` is installed (`pip install -r requirements.txt`).
  2. Set `WEB_SEARCH_ENABLED=true` (and optional `DDGS_BACKEND`, `DDGS_MAX_RESULTS`, `DDGS_TIMEOUT_S`, `DDGS_MAX_RETRIES`, `DDGS_REGION`) in your environment / `.env`.
  3. Set `web_search.external_access_enabled: true` in `config/controller.yaml` and `selectable: true` on `web_search` in `config/roles/worker_2.yaml`.
  4. Restart `controller`, `brain`, and `worker_2`.

---

## 2. Network Configuration

Before launching nodes on physical laptops, edit `config/network.yaml` with each laptop's actual LAN IP address:

```yaml
network:
  wifi_name: "YOUR_WIFI_SSID"
  internet_access: false
  default_node_port: 8000
  request_timeout_s: 120
  health_timeout_s: 3

laptops:
  controller:
    ip: "10.111.219.162"   # Replace with Laptop 1 LAN IP
    ui_port: 8501
  brain:
    ip: "10.111.219.143"   # Replace with Laptop 2 LAN IP
    port: 8001
  worker_1:
    ip: "10.111.219.14"    # Replace with Laptop 3 LAN IP
    port: 8003
  worker_2:
    ip: "10.111.219.48"    # Replace with Laptop 4 LAN IP
    port: 8003
```

*(Find your IP: `ipconfig` on Windows or `ip a` on Linux/macOS).*

---

## 3. Installation & Prerequisites

1. **Python**: Python 3.10+ installed on all machines.
2. **Ollama**: Installed and running on nodes hosting models (`ollama serve`). Pull the required models:
   ```bash
   ollama pull qwen3:8b
   ollama pull qwen2.5-coder:7b
   ollama pull qwen2.5:1.5b
   ```
3. **Python Dependencies**:
   ```bash
   pip install -r requirements.txt
   ```
   *(Or per-role requirements: `pip install -r requirements/common.txt`, etc.)*

---

## 4. Execution Commands

### A. Starting the Brain Node (Laptop 2)
On the machine designated as the Brain node:
```bash
python run_node.py --role brain
```
*Listens on `0.0.0.0:8001`. Exposes `/orchestrator/process` and `/planner/process`.*

---

### B. Starting the Worker Nodes

#### Option 1: Two Separate Worker Laptops (4-Laptop Deployment)
- **On Laptop 3 (Worker 1 - Coding Agent):**
  ```bash
  python run_node.py --role worker_1
  ```
  *Listens on `0.0.0.0:8003`. Exposes `/coding/process`.*

- **On Laptop 4 (Worker 2 - Research Agent):**
  ```bash
  python run_node.py --role worker_2
  ```
  *Listens on `0.0.0.0:8003`. Exposes `/research/process`.*

#### Option 2: Single Combined Worker Node
If you add a `workers` entry to `config/network.yaml` to run both coding and research on one laptop:
```bash
python run_node.py --role workers
```
*Listens on `0.0.0.0:8003`. Mounts `/research/process`, `/coding/process`, and `/tools/process` (only `research` and `coding` are planner-selectable; `tools` is an unimplemented stub).*

---

### C. Starting the Controller Node & UI (Laptop 1)
On the machine designated as the Controller:
```bash
uvicorn controller.server:app --host 0.0.0.0 --port 8000
```
*(Or specify `--port 8501` to match your network config).*

This launches:
- **Unified REST API Gateway** at `http://<CONTROLLER_IP>:8000/api/v1/query`
- **Cluster Diagnostics API** at `http://<CONTROLLER_IP>:8000/api/v1/cluster`
- **Mission Control Web Dashboard** at `http://<CONTROLLER_IP>:8000/`

---

### D. Running Frontend in Live Development Mode (Optional)
If modifying the React frontend source code with Vite hot-reloading:
```bash
cd Frontend
npm install
npm run dev -- --host
```
- Access live UI at: `http://localhost:5173/static/`
- Vite automatically proxies `/api` calls to the Controller backend on port `8501`.

To compile changes into the production bundle served by the Controller:
```bash
cd Frontend
npm run build
Copy-Item -Path "dist\assets\*" -Destination "..\AgentVerse\frontend\assets\" -Force
```

---

## 5. Verification & Testing

### 1. Network Connectivity Check
Run the automated cluster probe script to test all node endpoints:
```bash
python scripts/network_check.py
```

### 2. Direct CLI Query Testing
Test individual agents directly over the LAN without opening the browser:
```bash
# Test Coding Agent
python scripts/mock_query.py --agent coding --query "Write a binary search in Python"

# Test Research Agent
python scripts/mock_query.py --agent research --query "Summarize quantum computing principles"
```

### 3. Cluster Health Status
Query the Controller's health probe:
```bash
curl http://localhost:8000/api/v1/cluster
```

---

## 6. Directory Structure

```
AgentVerse/
├── config/
│   ├── network.yaml           # Physical LAN IPs and cluster ports
│   ├── controller.yaml        # Controller planner/orchestrator entry configuration
│   └── roles/                 # Node role definitions & explicit service capabilities
│       ├── brain.yaml         # Orchestrator & Planner handlers (control plane)
│       ├── worker_1.yaml      # Worker 1 (Coding) handler & capability description
│       ├── worker_2.yaml      # Worker 2 (Research) handler & capability description
│       └── workers.yaml       # Optional combined worker handlers (tools stub excluded)
├── controller/
│   ├── server.py              # Unified FastAPI Gateway & Static UI server
│   ├── router.py              # Brain planner & orchestrator endpoint lookup
│   └── main.py                # Legacy controller server (also planner -> orchestrator)
├── nodes/
│   ├── orchestrator/          # Structured Planner & concurrent plan-executing Orchestrator
│   ├── research/              # Local LLM research briefing agent (no live web/RAG)
│   ├── coding/                # Local LLM code generation agent (no sandbox)
│   └── tools/                 # Placeholder stub (not registered / not selectable)
├── common/
│   ├── schemas.py             # Plan, PlanStep, Planner*, Orchestrator*, Query* schemas
│   ├── llm.py                 # Async Ollama client (raise_on_error support for planner)
│   ├── http_client.py         # Typed inter-node HTTP clients (planner/orchestrator/agent)
│   ├── config_loader.py       # YAML configuration loader
│   └── registry.py            # Node registry & explicit service capability catalog
├── frontend/                  # Compiled React production bundle
│   ├── index.html             # Entry point
│   └── assets/                # Minified JS & CSS bundles
├── Frontend/                  # Vite + React + Tailwind TypeScript source code
├── scripts/
│   ├── network_check.py       # Ping & health verification script
│   └── mock_query.py          # Command-line query dispatcher
├── run_node.py                # Generic node runner entrypoint (--role <name>)
├── requirements.txt           # Unified Python requirements
└── README.md                  # Project documentation
```

---

## 7. Troubleshooting

- **Error: `[winerror 10048] only one usage of each socket address`**:
  A previous instance of Uvicorn or another service is already using the port (e.g., `8003`). Terminate the process using:
  ```powershell
  # Find PID:
  Get-NetTCPConnection -LocalPort 8003 | Select-Object OwningProcess
  # Stop Process:
  Stop-Process -Id <PID> -Force
  ```
- **Connection Refused (`curl` / UI errors)**:
  1. Confirm that Windows Firewall allows Python/Uvicorn on the configured ports (`8000`, `8001`, `8003`).
  2. Verify all laptops are on the exact same Wi-Fi subnet.
  3. Ensure IP addresses in `config/network.yaml` match the current LAN IPs.