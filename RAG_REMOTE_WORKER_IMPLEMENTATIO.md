# Remote RAG Worker Implementation

## Objective

Update AgentVerse so the Controller hosts the dashboard and forwards Knowledge Base requests to the RAG service on Worker 2. RAG ingestion, retrieval, and generation must execute on Worker 2, using that machine's Ollama and Qdrant settings. Preserve the existing Planner → Orchestrator → worker flow for chat.

## Current behavior

- `controller/server.py` imports and mounts `rag_agent.api.routes.router` directly. The Controller therefore creates RAG dependencies using its own environment and localhost defaults.
- `frontend/knowledge_base.js` calls same-origin `/rag/*` endpoints.
- `config/roles/worker_2.yaml` already exposes `rag` with handler `rag_agent.agent:handle`. The registry resolves `/rag/process` using the laptop address and port in `config/network.yaml`.
- RAG is currently excluded from automatic planner selection because its role entry lacks `selectable: true`.
- `run_node.py` mounts exposed handlers. The worker's `/rag/process` is a query endpoint, not the full Knowledge Base management API.

## Implementation tasks

### 1. Host the full RAG API on Worker 2

Update the worker startup path so Worker 2 serves the router from `rag_agent/api/routes.py` as well as the existing node endpoints. Ensure `/rag/process` is registered once, with the intended request handling. Keep research and web search endpoints working. The RAG router owns health, ingestion, query, document listing and deletion.

### 2. Forward Knowledge Base requests from the Controller

Replace the Controller's direct RAG router mounting with forwarding to the configured Worker 2 RAG endpoint. Resolve the worker origin from the existing registry/network configuration rather than hard-coding an address. Keep these browser-facing paths unchanged.

| Method | Controller path | Worker path |
| --- | --- | --- |
| GET | `/rag/health` | `/rag/health` |
| POST | `/rag/ingest` | `/rag/ingest` |
| POST | `/rag/query` | `/rag/query` |
| GET | `/rag/documents` | `/rag/documents` |
| DELETE | `/rag/documents/{document_id}` | `/rag/documents/{document_id}` |

Preserve query parameters, JSON bodies, multipart file uploads, relevant response content types, status codes and existing upload limits. Use bounded timeouts appropriate for ingestion and generation. Return a clear unavailable response when the worker cannot be reached. Normal chat must remain usable while RAG is offline. Preserve the existing API contract and server-side credential handling where applicable.

### 3. Enable intentional chat orchestration

Set `selectable: true` on the RAG entry in `config/roles/worker_2.yaml` if automatic selection for indexed-document questions is desired. Update its description to distinguish indexed private documents from general research and public web search. Verify that the service appears in `get_service_catalog()` and that the planner can select it for document-grounded questions. Keep normal greetings and general questions on their existing paths. The orchestrator should dispatch the selected step to `/rag/process` and preserve citation metadata.

### 4. Configure the RAG host

On Worker 2, configure its local `.env` with the intended model names and service locations, for example

```env
RAG_OLLAMA_URL=http://localhost:11434
RAG_QDRANT_URL=http://127.0.0.1:6333
RAG_EMBEDDING_MODEL=nomic-embed-text
RAG_LLM_MODEL=qwen3:8b
```

Use models actually installed on Worker 2. Start Qdrant with `docker compose -f docker-compose.rag.yml up -d`, ensure Ollama is running, then start `python run_node.py --role worker_2`. Keep existing Qdrant data volumes intact. The Controller needs the configured worker address and port, and should not need local RAG dependencies running.

### 5. Verify and document

- Test that Worker 2 serves the full RAG API and existing worker routes.
- Test Controller forwarding with JSON, multipart uploads, query parameters, error responses and worker unavailability.
- Verify upload, document listing, query with citations and deletion through the dashboard.
- Verify a document-grounded chat can execute a RAG plan and display citations when automatic selection is enabled.
- Verify general chat still works with Worker 2 offline.
- Update `rag_agent/README.md` and relevant setup documentation to describe the new deployment and distinguish the Knowledge Base UI from chat orchestration.

## Scope notes

Preserve existing uncommitted changes. Do not change unrelated worker behavior or replace stored document data. Validate actual behavior against the current source, since older project documentation may describe earlier routing.

## Planner changes for document questions

Update `nodes/orchestrator/planner.py` explicitly. Adding RAG to the service catalog alone does not establish reliable routing.

### Selection and planning

- Extend `_build_planner_prompt` to select `rag` for questions about uploaded or indexed documents, including follow-ups with established document context.
- Route general explanations and formal reports to `research`. Use `web_search` followed by `research` for public current facts when the existing web-search policy permits or requires it.
- For document-only questions, plan a `rag` step with `generate_answer: true`.
- For questions requiring both indexed documents and public facts, plan independent `rag` and `web_search` steps followed by a `research` step depending on both. Prefer `generate_answer: false` for the RAG evidence step. Restrict the public search query to public terms and exclude private document content.
- Keep report versus conversation mode independent of retrieval. Preserve the existing response mode contract on research steps.

### Validation and execution

- Enable `selectable: true` for RAG when automatic selection is intended. In `create_plan`, retain catalog validation, web-search policy enforcement and DAG validation.
- Check that combined plans make research depend on the required evidence steps. Surface unavailable document retrieval instead of silently substituting model knowledge.
- In `nodes/orchestrator/orchestrator.py`, verify RAG context and citations reach downstream research and survive final response packaging. Extend propagation if needed. The orchestrator executes the validated plan without reclassifying the request.

### Tests

Add stubbed planner tests for general, document-only, public web and combined requests. Test dependency ordering and citation propagation in the orchestrator. Separately evaluate routing with the actual local model, since prompt instructions alone do not guarantee correct selection.
