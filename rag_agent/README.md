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

## Starting Services

1. **Start Qdrant** (`scripts/start_qdrant.ps1` or `docker compose -f docker-compose.rag.yml up -d`) and ensure **Ollama** is running with `nomic-embed-text` and `qwen3:8b`.
2. **Start the Controller & UI** (mounts `/rag/*` before the SPA catch-all route and serves the full-size Knowledge Base view via `frontend/knowledge_base.js`):
   ```powershell
   python -m uvicorn controller.server:app --host 0.0.0.0 --port 8000
   ```
3. *(Optional)* **Start Worker 2** (exposes `/rag/process` with `selectable: false` so general chat planner does not auto-invoke RAG unless intentionally enabled):
   ```powershell
   python run_node.py --role worker_2
   ```

## API Endpoints (Same-Origin on Controller)

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/rag/health` | Check Ollama LLM, embedding model, and Qdrant connectivity (`healthy` / `degraded`) |
| `POST` | `/rag/ingest` | Multipart upload (`files`) with server-side size limit (`413` if exceeded) |
| `POST` | `/rag/query` | Semantic retrieval + grounded answer with structured citations |
| `GET` | `/rag/documents` | List indexed documents within caller scope |
| `DELETE` | `/rag/documents/{document_id}` | Delete a document and its chunks within caller scope |
| `POST` | `/rag/process` | Inter-node handler (`QueryRequest` → `QueryResponse`) on `worker_2` |

## Troubleshooting

- **Qdrant unavailable in `/rag/health`:** Start Docker Desktop / Docker Engine and run `scripts/start_qdrant.ps1`. Confirm `http://127.0.0.1:6333/readyz`.
- **Embedding model missing:** Run `ollama pull nomic-embed-text`.
- **Answer model missing:** Run `ollama pull qwen3:8b` (or set `RAG_LLM_MODEL` in `.env` to an installed model).
- **DOCX upload fails with missing parser:** Run `pip install -r requirements/rag.txt` (includes `python-docx`).
- **Upload rejected with HTTP `413`:** Request body exceeded the Controller's API-boundary limit derived from `RAG_MAX_FILE_SIZE_MB * RAG_MAX_BATCH_FILES + 5 MB`.

## Running Tests

```powershell
python -m pytest rag_agent/tests -v
```
