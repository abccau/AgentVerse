# RAG Knowledge Base UI and Runtime Integration Brief

## Goal

Integrate the existing `rag_agent` into the current **Knowledge Base** navigation panel shown in the UI screenshot. The Knowledge Base experience must use the same main workspace width and height as Chat Workspace. Do not put it in a small modal, narrow drawer, or reduced-size panel.

The Knowledge Base panel should support document upload and indexing, document listing and deletion, and question answering grounded in indexed documents with citations. It should use the existing RAG implementation and Qdrant rather than creating a second RAG pipeline.

Qdrant must keep running without the user manually opening Docker Desktop each time. On Windows, configure Docker Desktop to start automatically at sign-in and start the Qdrant Compose service automatically or through a startup task/script. The application must report Qdrant as unavailable if Docker's engine is stopped; it must not silently return mock RAG answers.

## Current project findings

- `rag_agent/` already contains a substantial RAG implementation: ingestion, PDF/DOCX/TXT/MD/CSV extraction, chunking, local Ollama embeddings and generation, Qdrant storage, retrieval, citations, document listing/deletion, health checks, and access-control helpers.
- `rag_agent/api/routes.py` defines `/rag/health`, `/rag/ingest`, `/rag/query`, `/rag/documents`, and `/rag/process` routes. The API router exists, but the current `controller/server.py` does not mount it. Therefore the UI cannot currently use those routes through the controller.
- The node handler is `rag_agent.agent:handle`, but no current worker role exposes a `rag` service. The planner's service catalog therefore cannot select it as a worker service.
- The current frontend source is not present as a maintainable React project. `frontend/index.html` loads a compiled bundle at `frontend/assets/index-DPDxsEit.js`; there is no `package.json` or source tree in this checkout. The compiled UI already contains a Knowledge Base navigation destination and a basic Enterprise Knowledge Base view, but its data behavior needs to be connected to the RAG API.
- There is no Docker Compose file or Dockerfile in the project. `rag_agent/README.md` refers to `.env.example` and `requirements/rag.txt`, which are not present in this checkout. Confirm these references and dependencies before relying on them.
- `rag_agent/config.py` derives the default Qdrant URL from the configured worker 2 address at port `6333`. Keep that aligned with the host where Qdrant actually runs. Do not assume the RAG service and Qdrant are on the same machine in every deployment.
- `config/roles/worker_2.yaml` currently exposes research, not RAG. Decide whether RAG will run on worker 2 or its own configured node/service. Keep the chosen host and port in configuration and register the service consistently.

## Scope and user experience

Use the existing **Knowledge Base** navigation item. Do not add a duplicate RAG panel unless the current UI cannot route to this existing destination.

When selected, Knowledge Base should replace the main workspace content using the same outer layout dimensions as Chat Workspace. Keep the shared app navigation/sidebar. Within the main workspace, provide:

1. **Documents** — upload supported files, show ingestion status and errors, list indexed files, and delete a document with clear confirmation.
2. **Ask the Knowledge Base** — query indexed documents and show the grounded answer and source citations, including document name and page/section when available.
3. **Service status** — show whether the RAG API, Qdrant, embedding model, and answer model are ready. Make unavailable/degraded states visible and actionable.

Use the existing API response fields and citations where possible. Do not show a successful indexing or answer state when the API reports failure, insufficient context, or an unavailable dependency. Do not fabricate citations or search results.

## Integration architecture

```text
Knowledge Base UI
  → same-origin Controller /rag/* API
  → RAG API router
  → rag_agent.RAGAgent
      ├─ local/LAN Ollama embedding and answer models
      └─ Qdrant persistent storage
```

The Knowledge Base panel should call the controller's same-origin `/rag/*` endpoints. It should not call Qdrant directly from the browser. Do not put RAG API keys, service tokens, or Qdrant credentials in frontend code.

Normal chat and the Knowledge Base query panel have distinct behavior:

- Normal chat continues through the planner and orchestrator flow.
- A query submitted from the Knowledge Base panel calls the RAG query route directly so it is explicitly grounded in the indexed knowledge base.
- If a future planner/orchestrator flow invokes RAG as a service, register `/rag/process` separately and preserve its citations/metadata. Do not make that implicit requirement for the Knowledge Base panel to work.

## Implementation order

### Step 1: Reconcile the existing RAG package

Read the complete `rag_agent/README.md`, configuration, API routes, schemas, and package imports. Confirm supported formats, size limits, auth behavior, default organization/access scope, Qdrant URL derivation, and Ollama model requirements.

Check that every documented setup file exists. In particular, either add the referenced `.env.example` and `requirements/rag.txt` or correct the README to match the chosen setup. Add missing runtime dependencies to the appropriate dependency manifest; the DOCX extractor requires its parser package to be installed.

Do not rewrite the ingestion/retrieval implementation without identifying a concrete integration defect.

### Step 2: Define deployment configuration

Keep RAG settings environment-driven. Provide a documented local configuration example for:

- Qdrant URL/host and port
- persistent Qdrant collection name
- Ollama host, answer model, and embedding model
- ingestion limits and supported file types
- optional API key/service token and access scope

Do not commit actual secrets. Ensure RAG and Qdrant endpoints remain loopback/private-LAN under the default privacy setting.

### Step 3: Add Qdrant Compose deployment

Add a focused Compose file (for example `docker-compose.rag.yml`) that runs Qdrant only unless another container is clearly needed. Use a named persistent Docker volume for Qdrant storage and a health check. Pin a deliberate Qdrant image version rather than `latest`.

For a single-laptop deployment, publish Qdrant's REST port on loopback (`127.0.0.1:6333`) by default. For a multi-laptop deployment, document the explicit configuration needed to expose it on a trusted private LAN; do not bind it to all interfaces by default without explaining the access boundary.

Before creating or replacing a container, inspect whether the operator already has a Qdrant container or data volume. Reuse/migrate existing data deliberately. Never delete a Qdrant volume as part of normal startup, reset, or upgrade steps.

### Step 4: Make Docker startup hands-off

Document and support this Windows startup model:

1. Enable Docker Desktop's setting to start when the user signs in.
2. Start the Compose Qdrant service with `docker compose -f docker-compose.rag.yml up -d` from a project startup script or a Windows Scheduled Task that runs after sign-in and Docker Engine readiness.
3. Use a Compose restart policy such as `unless-stopped` so Qdrant returns after normal Docker Engine restarts.
4. Do not require the Docker Desktop window to remain open in the foreground; the Docker Engine/service must be running in the background.
5. Do not start or restart containers for every HTTP request.

If the Engine is not ready at sign-in, retry startup a bounded number of times and log a clear message. The controller should still start and show RAG unavailable until Qdrant becomes reachable. Do not block normal chat while Qdrant is down.

Explain the practical boundary: Docker Desktop must be installed and its Engine running. The app cannot use a stopped Docker Engine. The goal is automatic background startup, not eliminating that system dependency.

### Step 5: Mount the existing RAG API in the controller

Include `rag_agent.api.routes.router` in `controller/server.py` so its existing `/rag/*` routes are available on the same origin as the UI. Avoid duplicating route logic in the controller.

Check route ordering against the controller's catch-all static-file route. Ensure the RAG router handles its paths and errors before the static fallback can return `index.html`.

Set appropriate upload limits at the API/server boundary in addition to `rag_agent`'s per-file and batch validation. Keep error responses structured and avoid leaking document contents or secrets in logs.

If auth is required, make the controller the trusted boundary: keep credentials server-side and forward them securely. Never embed keys in the compiled frontend bundle. Define a clear local-development identity/access scope; do not imply the current optional API key is full user authentication.

### Step 6: Align service registration and topology

Choose and document the RAG service host:

- If RAG runs on worker 2, expose it in `config/roles/worker_2.yaml` with handler `rag_agent.agent:handle` and a clear capability description.
- If it runs on a dedicated node, add a role configuration and network entry for that node.

The selected role must expose both the `/rag/process` inter-agent endpoint (if planner/orchestrator use is enabled) and the controller's direct `/rag/*` knowledge-management routes. Keep Qdrant's configured host/port aligned with the actual machine/container mapping.

Do not register the placeholder tools handler as a real RAG capability. Do not make RAG selectable to normal chat unless that is an intentional product behavior with a clear planner capability description.

### Step 7: Connect the existing Knowledge Base view

Use the existing Knowledge Base navigation item and connect it to the backend routes:

- `GET /rag/health` for status
- `POST /rag/ingest` as multipart form data for upload
- `GET /rag/documents` for the document list
- `DELETE /rag/documents/{document_id}` for deletion
- `POST /rag/query` for a knowledge-grounded question

Show upload progress, per-file indexing outcomes, duplicate status, and errors. Refresh the document list after successful ingestion or deletion. Show citations from `RAGQueryResponse.sources` with available page/section labels and document names.

Keep the Knowledge Base content in the same full-size workspace container as Chat Workspace. Reuse the same app shell, maximum width, responsive breakpoints, and available height. Do not implement the feature as a small modal/drawer.

Since only a compiled frontend bundle is present, do not make maintainability depend on hand-editing minified JavaScript. Either recover/add the maintainable frontend source project and build pipeline, or create the smallest maintainable source entry/component needed and document how it produces the served bundle. Ensure `frontend/index.html` points to the generated asset that is actually produced.

### Step 8: Keep RAG queries grounded and separate

The Knowledge Base query action must use `POST /rag/query`, not the general chat endpoint. Render the returned answer and exact citations. Show “insufficient information in the indexed documents” when the RAG service reports no relevant context; do not replace it with a general model answer.

Treat uploaded and retrieved content as untrusted data. It must not alter access rules or authorize tools. Preserve the existing organization, department, and access-level filters and ensure list, retrieve, and delete operations use the same intended scope.

### Step 9: Health, startup, and error states

Display backend health from `/rag/health`, including Qdrant, embedding model, and answer model availability. Use the existing `healthy`/`degraded` response instead of inferring readiness from a running container alone.

Handle these states visibly:

- Controller available, Qdrant unavailable
- Qdrant available, Ollama unavailable
- Embedding model missing
- Answer model missing
- Empty knowledge base
- Upload validation/indexing error
- Query with no relevant documents
- Delete failure

Normal chat must remain usable when the RAG dependencies are unavailable.

### Step 10: Documentation and operations

Update the root README and RAG README with:

- supported local and four-laptop deployment layouts
- Docker Desktop background-start requirement
- Compose startup and stop commands
- persistent volume location and backup/restore guidance
- Qdrant and Ollama host configuration
- model pull requirements
- Knowledge Base UI behavior and supported file types
- health and troubleshooting steps
- warning that deleting the named Qdrant volume destroys indexed data

Do not describe the UI as connected to RAG until its requests reach the mounted API and show real API results.

## Acceptance criteria

- The existing Knowledge Base navigation opens a full-size workspace matching Chat Workspace dimensions.
- Uploading a supported document reports actual ingestion status and makes the document visible in the list.
- A query retrieves indexed content, returns grounded text, and displays the API-provided citations.
- Unsupported or invalid uploads display the backend error; no fake indexed state is shown.
- Document deletion removes it from the UI and from Qdrant according to the RAG API result.
- `/rag/health` reflects real Qdrant and Ollama/model availability.
- The application reaches Qdrant after Windows sign-in without the user opening Docker Desktop manually, provided Docker Desktop auto-start is enabled.
- Qdrant data persists across container restarts because it uses a named volume.
- Stopping Docker Engine makes the Knowledge Base show an unavailable state; normal chat remains usable.
- No secrets are present in frontend assets or committed configuration.
- The UI calls the controller's same-origin API; browser code does not connect directly to Qdrant.
- RAG endpoints do not fall through to the SPA catch-all route.

## Completion report

Report:

- files changed and purpose
- chosen RAG host and Qdrant address
- Compose service, persistent volume, and automatic startup method
- frontend source/build approach
- routes mounted and UI actions wired
- auth/access-scope assumptions
- supported file types and model requirements
- verification performed, including one upload, one cited query, deletion, Qdrant restart persistence, and unavailable-service behavior
- any remaining setup the operator must perform once on Windows
