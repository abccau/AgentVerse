# AgentVerse RAG Agent (Knowledge Management)

Modular, privacy-preserving Retrieval-Augmented Generation (RAG) agent built on **FastAPI + Uvicorn + Ollama (`nomic-embed-text` + `qwen3:8b`) + Qdrant** over loopback or a private LAN.

## Features

- **Multi-format ingestion:** PDF (`pypdf` with page numbers), DOCX (`python-docx` with headings & tables), TXT, MD (with heading sections), and CSV (with row-range sections).
- **Configurable chunking & overlap:** Boundary-aware splitting with deterministic IDs, SHA-256 duplicate detection, and rich metadata (`document_id`, `document_name`, `file_type`, `page_number`, `section`, `chunk_id`, `chunk_index`, `source`, `uploaded_at`, `organization`, `department`, `access_level`).
- **Validated local embeddings:** Ollama `/api/embed` (with legacy `/api/embeddings` fallback), NaN/Inf/zero/dimension checks, and automatic Qdrant collection creation using the **actual** vector dimension returned by the model.
- **Grounded generation & traceability:** Low-temperature local LLM system prompt enforcing strict grounding, explicit insufficient-context response (`"insufficient information in the indexed documents"`), and structured JSON source citations. Disables extended thinking by default on `qwen3*` models for faster local response.
- **Access scope & privacy:** Enforces loopback/private-LAN endpoints, disables HTTP proxy forwarding (`trust_env=False`), enforces `organization`, `access_level`, and `department` filters consistently across list, retrieve, and delete operations, and uses hash-based privacy-safe logging. **No mock or cloud fallbacks.**

## Installation

```powershell
pip install -r requirements.txt
# Or only RAG dependencies:
pip install -r requirements/rag.txt
```

Pull the required local Ollama models on the machine running Ollama:

```powershell
ollama pull nomic-embed-text
ollama pull qwen3:8b
```

## Configuration

Copy `.env.example` to `.env` and adjust endpoints for your setup (do not commit `.env`):

```powershell
Copy-Item .env.example .env
```

Key variables:
- `RAG_OLLAMA_URL` — Local/LAN Ollama URL (default: `http://localhost:11434`)
- `RAG_LLM_MODEL` — Answer generation model (default: `qwen3:8b`)
- `RAG_EMBEDDING_MODEL` — Embedding model (default: `nomic-embed-text`)
- `RAG_QDRANT_URL` or `RAG_QDRANT_HOST` + `RAG_QDRANT_PORT` — Qdrant REST URL (default: `http://127.0.0.1:6333` matching `docker-compose.rag.yml` loopback bind; set `http://<QDRANT_LAN_IP>:6333` in `.env` for multi-laptop deployments)
- `RAG_QDRANT_COLLECTION` — Collection name (default: `agentverse_knowledge_base`)
- `RAG_MAX_FILE_SIZE_MB` / `RAG_MAX_BATCH_FILES` — Upload limits (defaults: `25` MB per file, `20` files per batch)
- `RAG_ENFORCE_PRIVATE_NETWORK` — Restricts Qdrant/Ollama URLs to loopback/private LAN (`true` by default)
- `RAG_REQUIRE_AUTH` / `RAG_API_KEY` / `RAG_SERVICE_TOKEN` — Optional local API key / inter-agent token (**not** full multi-user authentication; keep credentials server-side only, never in frontend files)

## Qdrant Deployment (Docker Compose)

`docker-compose.rag.yml` runs Qdrant (`qdrant/qdrant:v1.13.6`) with `restart: unless-stopped`, a health check, and a **named persistent volume** (`agentverse_qdrant_data`).

- **Single-laptop default:** binds to `127.0.0.1:6333` (loopback only).
- **Multi-laptop LAN:** set `QDRANT_BIND_ADDR=<PRIVATE_LAN_IP>` before starting (avoid `0.0.0.0` unless restricted by firewall).

```powershell
# Start Qdrant
docker compose -f docker-compose.rag.yml up -d
# Or use the bounded-retry startup helper:
powershell -ExecutionPolicy Bypass -File scripts/start_qdrant.ps1

# Stop Qdrant (preserves data)
docker compose -f docker-compose.rag.yml stop
```

> **WARNING:** Never run `docker compose -f docker-compose.rag.yml down -v` unless you intentionally want to **permanently destroy** all indexed documents and vectors in `agentverse_qdrant_data`.

### Windows Hands-Off Background Startup

1. Open **Docker Desktop → Settings → General** and enable **Start Docker Desktop when you sign in to your computer**.
2. Create a Windows Scheduled Task running at sign-in to execute:
   `powershell.exe -ExecutionPolicy Bypass -File "<REPO_PATH>\scripts\start_qdrant.ps1"`
3. The script waits a bounded number of retries for Docker Engine readiness and runs `docker compose -f docker-compose.rag.yml up -d`.
4. The Docker Desktop window does not need to stay open, **but Docker Engine must be running in the background**. If Docker Engine is stopped, `/rag/health` reports `degraded` / Qdrant unavailable while normal chat remains usable.

### Volume Backup & Restore

```powershell
# Backup named volume to ./qdrant-backup.tar.gz
docker run --rm -v agentverse_qdrant_data:/storage:ro -v "${PWD}:/backup" alpine tar czf /backup/qdrant-backup.tar.gz -C /storage .

# Restore into agentverse_qdrant_data (stop Qdrant first!)
docker compose -f docker-compose.rag.yml stop
docker run --rm -v agentverse_qdrant_data:/storage -v "${PWD}:/backup" alpine sh -c "rm -rf /storage/* && tar xzf /backup/qdrant-backup.tar.gz -C /storage"
docker compose -f docker-compose.rag.yml start
```

## Starting Services (Remote RAG Worker Architecture)

RAG ingestion, retrieval, and generation run on **Worker 2** (`run_node.py --role worker_2`), using Worker 2's local Ollama and Qdrant settings. The **Controller** serves the dashboard and forwards browser-facing `/rag/*` requests to Worker 2 using the address/port registered in `config/network.yaml` + `config/roles/worker_2.yaml`.

1. **On Worker 2 — configure `.env` and start dependencies:**
   - Pull installed models (e.g., `ollama pull nomic-embed-text` and `ollama pull qwen3.5:4b` or `qwen3:8b`).
   - Set `RAG_OLLAMA_URL`, `RAG_QDRANT_URL`, `RAG_EMBEDDING_MODEL`, and `RAG_LLM_MODEL` in Worker 2's `.env` to match the models and endpoints actually running there (keep `QDRANT_BIND_ADDR` aligned with `RAG_QDRANT_URL` if binding Qdrant to a LAN IP).
   - Start Qdrant (`scripts/start_qdrant.ps1` or `docker compose -f docker-compose.rag.yml up -d`) — preserving the existing `agentverse_qdrant_data` volume.
   - Start Worker 2 (mounts the full `/rag/*` API router including `/rag/process` once, alongside `/research/process` and `/web_search/process`):
     ```powershell
     python run_node.py --role worker_2
     ```
2. **On the Controller — start the gateway & UI** (no local RAG dependencies, Qdrant, or Ollama required on the Controller):
   ```powershell
   python -m uvicorn controller.server:app --host 0.0.0.0 --port 8501
   ```
   - The **Knowledge Base UI** (`frontend/knowledge_base.js`) calls same-origin `/rag/*` on the Controller, which forwards to Worker 2 with bounded timeouts and returns `503` if Worker 2 is offline (normal chat stays usable).
   - **Chat orchestration** uses the existing Planner → Orchestrator flow. With `selectable: true` on `rag` in `config/roles/worker_2.yaml`, document-grounded questions are planned to `rag` and dispatched to `/rag/process` with citations preserved, while greetings, general knowledge, coding, and public web searches stay on their existing paths.

## API Endpoints (Browser → Controller → Worker 2)

| Method | Controller Path | Worker 2 Path | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/rag/health` | `/rag/health` | Check Worker 2 Ollama LLM, embedding model, and Qdrant connectivity (`healthy` / `degraded`) |
| `POST` | `/rag/ingest` | `/rag/ingest` | Multipart upload (`files`) forwarded with server-side size limit (`413` if exceeded) |
| `POST` | `/rag/query` | `/rag/query` | Semantic retrieval + grounded answer with structured citations |
| `GET` | `/rag/documents` | `/rag/documents` | List indexed documents within caller scope (preserves query parameters) |
| `DELETE` | `/rag/documents/{document_id}` | `/rag/documents/{document_id}` | Delete a document and its chunks within caller scope |
| `POST` | *(internal only)* | `/rag/process` | Inter-node handler (`QueryRequest` → `QueryResponse`) invoked by the Orchestrator |

*(If `RAG_API_KEY` or `RAG_SERVICE_TOKEN` is set on Worker 2, set the matching server-side env var on the Controller so it injects credentials when forwarding; never place keys in frontend files.)*

## Troubleshooting

- **Knowledge Base shows `RAG worker unavailable` (`503`):** Ensure `python run_node.py --role worker_2` is running and reachable at the IP/port configured in `config/network.yaml`, and check Windows Firewall allows inbound TCP on Worker 2's port.
- **Qdrant unavailable in `/rag/health`:** On Worker 2, start Docker Desktop / Docker Engine and run `scripts/start_qdrant.ps1`. Confirm `<RAG_QDRANT_URL>/readyz`.
- **Embedding model missing:** On Worker 2, run `ollama pull nomic-embed-text` (or match `RAG_EMBEDDING_MODEL` in Worker 2's `.env`).
- **Answer model missing:** On Worker 2, run `ollama pull qwen3:8b` or set `RAG_LLM_MODEL` in Worker 2's `.env` to an installed model (e.g., `qwen3.5:4b`).
- **DOCX upload fails with missing parser:** On Worker 2, run `pip install -r requirements/rag.txt` (includes `python-docx`).
- **Upload rejected with HTTP `413`:** Request body exceeded the Controller/Worker API-boundary limit derived from `RAG_MAX_FILE_SIZE_MB * RAG_MAX_BATCH_FILES + 5 MB`.
- **Request times out (`504`):** Large PDF ingestion or cold LLM generation exceeded the bounded proxy timeout on the Controller.

## Running Tests

```powershell
python -m pytest rag_agent/tests -v
```
