# AgentVerse Project Analysis

This document describes the code and configuration present in this checkout. It follows the request path through the implementation and separates implemented behavior from UI copy, configuration metadata, and older documentation. It does not assume that a named model is installed or that a configured laptop is reachable.

## 1. What the project implements

AgentVerse is a small distributed Python service set with a browser dashboard. A FastAPI controller serves the UI, applies simple routing rules, calls a configured agent over HTTP, and packages its answer with UI workflow metadata. Nodes expose configured handlers through a generic runner. Handlers call a local Ollama-compatible HTTP API through a shared helper; if Ollama fails, that helper returns a mock string. The coding handler has a further canned fallback.

Implemented capabilities:

- Controller HTTP endpoints for cluster status and query dispatch.
- Role-configured node startup and health endpoint.
- An HTTP registry built from role and network YAML files.
- Ollama prompt calls for classification, coding, research, synthesis, and generic answer paths.
- A coding fallback with special canned answers for a few common algorithms.
- Simple string/regex based tool routing and a tools handler that returns placeholder search/calculation messages.
- A compiled browser dashboard, plus custom splash/landing behavior and a workflow trace modal.
- CLI scripts for direct agent calls and node health checks.

Not implemented despite being suggested by documentation or UI wording: a real DAG executor, a real planner, real web search or page extraction, a calculator, a Python execution sandbox, RAG/vector retrieval, persistent server-side sessions, authentication/authorization, and distributed telemetry/trace collection. The user-visible UI includes claims and panels for several of these, but the backend source does not implement them.

## 2. High-level structure

```text
Browser
  | GET /, JS/CSS; POST /api/v1/query; GET /api/v1/cluster
  v
controller.server (FastAPI gateway and static file server)
  | config-driven registry URL; HTTP POST with QueryRequest JSON
  +-------------------------------> selected node endpoint
                                      run_node.py mounted handler
                                      | local HTTP to Ollama :11434
                                      v
                                   QueryResponse JSON
  <---------------------------------+
  | controller wraps answer and builds display metadata
  v
Browser renders answer; workflow_graph.js observes the query response
```

The controller and nodes can run on different machines, but this depends on the IP addresses in `config/network.yaml`, connectivity/firewall rules, and Ollama being available on the node that handles the prompt. The current checked-in defaults contain example/private LAN addresses and should not be treated as proof of a live cluster.

## 3. Request and response flow

### Browser submission

The compiled React application in `frontend/assets/index-DPDxsEit.js` submits a query to `/api/v1/query` and sends a selected mode (the dashboard's mode selector). The controller's `QueryPayload` accepts `query`, optional `mode` (default `Auto`), and optional `context`. The browser adds its own local conversation messages, then uses `final_synthesized_answer` (or `answer`) from the HTTP response as the assistant message. Conversation history shown in the browser is in-memory UI state; the backend does not persist it.

### Controller routing

`controller.server.execute_query` trims and validates the query, then calls `controller.router.get_target_agent`:

1. A non-`Auto` mode is looked up in `config/controller.yaml`'s `mode_map` (`Code` → coding, `Research` → research, `Tools` → tools).
2. Otherwise, regex rules are checked in listed order. The first match wins (coding, tools, then research in the current YAML).
3. If nothing matches, the configured default is `orchestrator`.

Thus most explicit code/research/tool wording can go directly to that worker and bypass the orchestrator. `Auto` does not mean the controller asks an LLM to route; it uses regexes and otherwise targets the orchestrator. The controller loads `config/controller.yaml` using a relative path in `router.py`, so starting the process from the repository root is significant.

The controller calls `common.registry.get_registry`, chooses the first URL listed for the target, creates a UUID request ID, and sends `{request_id, query, context}` using `common.http_client.call_agent`. If the selected target is not registered it falls back to orchestrator if available, otherwise returns HTTP 503. A transport/timeout failure is converted by `call_agent` into a `QueryResponse` with `status="error"` rather than normally being raised back to the controller.

### Agent work

The node endpoint is mounted by `run_node.py` from the role YAML's `agents` entries where `expose: true`. It parses the request as the shared `QueryRequest`, calls the handler, and returns its model dump. The generic node health route returns the names mounted in that process.

- **Coding:** `nodes.coding.coding_agent.handle` sends a coding prompt to Ollama. If the helper returns a mock/error string, it replaces it using `get_coding_solution`. That fallback has specific answers for Two Sum, palindrome, and Fibonacci; other queries receive a generic template, not a generated/verified implementation.
- **Research:** `nodes.research.research_agent.handle` sends a research briefing prompt to Ollama and wraps the text. It does not browse or retrieve sources; its metadata's “Local Multi-Agent Intelligence Engine” is a placeholder label, not a citation.
- **Tools:** `nodes.tools.tool_router.handle` checks for a few substrings and returns canned text. It does not perform a web request or evaluate arithmetic.
- **Orchestrator:** `nodes.orchestrator.orchestrator.handle` asks an LLM to classify into CODING, RESEARCH, BOTH, or GENERAL. It reads the same registry and may call coding and/or research concurrently. If one responds it returns that worker response unchanged. If both respond it asks an LLM to synthesize them. If neither is selected/available it asks the LLM to answer generally. `tools` is not part of this classification. The `context`/history fields are not consumed.
- **Planner:** `nodes.orchestrator.planner.handle` returns a hard-coded JSON-looking string for a simple research step. It does not construct or execute a plan.

### Controller response packaging

After the chosen endpoint responds, the controller sets an “effective agent” from the returned node and some text heuristics. It then constructs `cluster_plan`, `workflow_graph`, `sources`, `worker_info`, and a success-style message. These are presentation metadata assembled after the single controller-to-agent call; the controller does not separately invoke `/planner/process` or an evaluator in this code path. The graph's hops describe a conceptual path and hard-code success/completion labels. They should not be read as measured network events.

`final_synthesized_answer` is normally the returned `agent_response.answer`. If it appears empty or contains `[MOCK LLM]`/`Error:`, the controller only replaces it with `get_coding_solution` when the inferred effective agent is coding. In other cases the mock/error text can be returned. The controller response includes the answer, request UUID as `session_id`, routed/effective agent, worker info, cluster plan, graph, dispatched node, one cluster result, sources, status, and message.

### Browser display and workflow modal

The frontend app stores conversations and request records in React state and renders the returned answer. It also uses the cluster endpoint for node topology/status display. `frontend/workflow_graph.js` wraps `window.fetch`, clones responses for `/api/v1/query`, and stores graph data keyed by session ID/query. It injects a workflow button into the rendered chat and opens a modal. If the server does not provide a graph it invents a fallback graph with fixed IPs and success statuses. This visualization is not a backend trace collector. The compiled UI's admin/telemetry areas also contain explicit design-brief/Phase 3 wording indicating that full backend telemetry is pending.

## 4. Models and how responses are produced

All actual model calls funnel through `common.llm.generate`, which sends `POST {ollama_url}/api/generate` with `stream: false`. Default URL is `http://localhost:11434`; prompts and configured model names are sent to Ollama on the same machine as the handler. Optional Ollama options and JSON format are supported, though current calls do not request JSON mode. A 404 triggers one auto-detection attempt through `/api/tags`, caches the first model name globally, and retries with it. Any other failure (or failed retry) returns a literal `[MOCK LLM] response ...` string; it does not raise to the agent.

| Path | Model explicitly requested by source | Actual role of the call |
|---|---|---|
| Orchestrator classification | `qwen3.5:4b` | Classifies query text; no structured validation of the one-word answer. |
| Orchestrator BOTH synthesis | `qwen3.5:4b` | Combines worker answer strings. |
| Orchestrator general fallback | `qwen3.5:4b` | Answers directly if no worker task was made. |
| Coding handler | `qwen2.5:1.5b` | Generates code; canned fallback replaces mock/error output. |
| Research handler | `qwen3.5:4b` | Generates a briefing; no retrieval/search. |
| Planner | None | Fixed mock plan; configured model is unused. |
| Tools handler | None | Conditional canned responses. |

The `model` values in role YAML and the controller's cluster display are metadata only: `run_node.py` does not pass the YAML model field to the handler. For example, worker YAML says `qwen2.5-coder:7b` or `qwen3:8b`, but the handler source actually requests the models listed above. If the requested Ollama model returns 404, the helper may silently substitute the first model returned by `/api/tags`; metadata still reports the explicitly requested model. Therefore displayed/configured model, requested model, and actual model can differ.

## 5. Configuration and deployment mechanics

- `config/network.yaml`: logical laptop names to IPs/ports and network timeouts. Registry uses each role's laptop name to build `http://IP:port/{agent}/process`. `controller.server` also hard-codes several fallback addresses and labels for its UI graph. This file is currently modified in the working tree; its current values are user-local environment configuration.
- `config/controller.yaml`: controller route map, ordered regex rules, default target. It also contains `laptop: controller` and UI title fields that are not used by the router.
- `config/roles/brain.yaml`: exposes orchestrator and planner handlers on the brain role's machine.
- `config/roles/worker_1.yaml`: exposes coding.
- `config/roles/worker_2.yaml`: exposes research.
- `config/roles/workers.yaml`: intended combined node exposing research, coding, and tools, but the current `network.yaml` has no `workers` laptop entry. `run_node.py` changes a requested `workers` role into worker_2 (or worker_1), so that role file is not loaded in this checkout's current config.
- `config/local.yaml`: `run_node.py` attempts to load this optional overlay, but it is absent. `load_config` returns `{}`, so this is harmless unless local overrides are desired.
- `common/config_loader.py`: safe empty-on-missing YAML load and recursive dict/list merge. `merge_configs` supports list entries keyed by `name`; it is used for role config plus optional local override.
- `common/registry.py`: scans role YAML files and builds endpoint URL lists for exposed agents. It does not probe whether endpoints are alive. For agents defined in multiple role files (e.g. coding in worker_1 and workers), registry may contain multiple URLs; most callers use first, while orchestrator/CLI randomly choose.

Startup described by code: run `python run_node.py --role brain`, `--role worker_1` or `--role worker_2` from the repository root; run `uvicorn controller.server:app --host 0.0.0.0 --port 8000` for controller/UI. `run_node.py` reads network and role YAML using repository-relative paths and uses role-specific port, with `default_node_port` only as fallback. Role `bind_host` defaults to `0.0.0.0`. The configured controller `ui_port` is not automatically used by the server command. There is no Vite source/package setup in this checkout despite the old README's instructions.

## 6. File and folder inventory

### Root

- `README.md`: original deployment-oriented overview and instructions. Some architectural descriptions are stale or aspirational compared with source; use this analysis for implemented behavior.
- `PROJECT_ANALYSIS.md`: this code-level walkthrough.
- `run_node.py`: generic node process, dynamic handler import, endpoint mounting, and Uvicorn startup.
- `requirements.txt`: aggregate Python dependency list. It includes packages not currently imported by tracked code (examples: Streamlit-era/analytics/vector database packages); it is not a precise minimal install manifest.
- `.gitignore`: ignores Python caches, environments, build outputs, frontend dependencies, logs, and local databases/artifacts.

### `common/` — shared backend contracts and helpers

- `schemas.py`: Pydantic request/response contracts and `Plan`/`PlanStep` types. Plan types are currently not used by the planner's implementation.
- `config_loader.py`: YAML read and role/local config merge.
- `registry.py`: endpoint discovery from static YAML; no dynamic service discovery.
- `http_client.py`: asynchronous inter-node HTTP POST and conversion to `QueryResponse`; catches timeout and other errors.
- `llm.py`: Ollama generation, model fallback detection/cache, and mock text fallback.

### `controller/` — user-facing API

- `server.py`: current controller application: CORS, `/api/v1/cluster`, `/api/v1/query`, root HTML and static asset fallback. Contains much display/topology assembly and static network labels.
- `router.py`: mode-map and ordered regex routing.
- `main.py`: older/alternate controller. It exposes similarly named endpoints but returns a different response schema and simulated `execution_path`; it is not the app used by the documented current `uvicorn controller.server:app` command. Treat as legacy unless deployment is deliberately switched to it.

### `nodes/` — agent handlers

- `orchestrator/orchestrator.py`: LLM intent classifier, optional parallel coding/research dispatch, optional LLM synthesis, general LLM fallback.
- `orchestrator/planner.py`: static mock plan response.
- `coding/coding_agent.py`: code prompt, model call, canned fallback functions/templates.
- `research/research_agent.py`: research prompt and response wrapper; no real external research.
- `tools/tool_router.py`: keyword-based placeholder tool answers.

### `config/` — runtime role and network settings

- `network.yaml`, `controller.yaml`, and four role YAMLs as described above. These YAMLs are operational inputs; model entries under agents currently do not drive model selection.

### `frontend/` — served browser app

- `index.html`: mounts React at `#root`, loads the checked-in compiled JS/CSS bundles and custom workflow/splash assets. It references fonts from Google Fonts, so those fonts require network access unless cached.
- `assets/index-DPDxsEit.js`: compiled/minified React dashboard. This is the actual application source available in the checkout; the original React source and package manifest are not present.
- `assets/index-CGppP7ZF.css`: compiled/minified dashboard styles.
- `workflow_graph.js`: fetch observer, response-to-graph store, DOM injection, workflow modal and response formatting helpers.
- `workflow_graph.css`: styles for workflow HUD/modal and formatted responses; includes selectors that hide some interface cards.
- `hero_splash.js`: injects the landing experience, splash animation, role/workspace navigation hooks, node badge fetch, and DOM cleanup/hiding of admin items.
- `hero_splash.css`: styles for the injected splash/landing interface.

The source tree called `Frontend/` in the original README is absent. The bundle cannot be cleanly maintained as source without recovering that project; changing the custom JS/CSS files is possible directly.

### `scripts/` — manual diagnostics

- `network_check.py`: derives unique node base URLs from the static registry and GETs `/health` with a short timeout.
- `mock_query.py`: direct CLI request to a named registered agent, prints status, node, answer, metadata. Despite “mock” in the filename it makes a real HTTP call; any mock answer comes from the LLM helper fallback.

### `requirements/` — role dependency fragments

- `common.txt`: basic FastAPI/Uvicorn/httpx/Pydantic/YAML/requests dependencies.
- `controller.txt`: includes `common.txt` and Streamlit, although current controller uses FastAPI, not Streamlit.
- `brain.txt`, `workers.txt`: include common dependencies.
- Root `requirements.txt` is broader than the role fragments. Optional-looking packages such as `duckduckgo-search`, `ddgs`, `pypdf`, `pandas`, `qdrant-client`, and pytest do not correspond to active imports in tracked runtime code.

### `backend/`

This folder contains only `__pycache__` bytecode files in the checkout and no tracked `.py` source. It cannot be treated as an active backend implementation or reliably reconstructed from the cache. The tracked `common/`, `controller/`, and `nodes/` Python sources are the authoritative backend here.

### Generated or local files

`__pycache__/` trees are Python bytecode caches, ignored by `.gitignore`, not required source. They may be stale and can be regenerated. The current inventory also has an untracked-by-design/ignored backend cache with no corresponding tracked source. No package lockfile, frontend source project, tests directory, or tracked model files appear in this repository inventory.

## 7. Is each part useful?

| Part | Assessment |
|---|---|
| `common/`, `controller/server.py`, `controller/router.py`, `nodes/`, role/network config, `run_node.py` | Active and necessary for the current distributed API path (with the limitations above). |
| `frontend/index.html`, compiled assets, custom JS/CSS | Active for the browser UI. The compiled bundle is required unless the UI is replaced; custom scripts are explicitly loaded by the HTML. |
| `controller/main.py` | Not used by the current documented startup path; likely legacy/alternate implementation. Keep only if needed for that alternate API. |
| `nodes/orchestrator/planner.py`, planner route | Reachable as an endpoint but currently only returns a fixed mock payload; useful as a placeholder, not as a working planner. |
| `nodes/tools/tool_router.py` | Reachable only when selected/configured; placeholder responses, not actual search or arithmetic. |
| `config/roles/workers.yaml` | Intended combined-worker setup, but incompatible with current network role map/fallback without adding a `workers` laptop configuration and adjusting startup behavior. |
| `scripts/*` | Useful manual diagnostics; neither is called automatically by the runtime. |
| Role YAML `model` fields and topology model labels | Useful as documentation/display intent only; they do not configure calls made by handlers. |
| `requirements.txt` and per-role requirements | Useful install starting points, but contain dependencies that current tracked runtime does not need. |
| `backend/__pycache__` and Python `__pycache__` | Not useful as maintained project source; safe to omit from source control and regenerate. |
| Original `README.md` | Useful high-level intent/deployment reference, but several claims should be corrected as implementation evolves. |

## 8. Important implementation caveats

1. **Planner/evaluator are not in the query execution chain.** The controller's returned three-step plan is constructed metadata; `/planner/process` is not called from `execute_query`.
2. **Orchestrator is not always called.** Regex and mode routing can dispatch directly to workers.
3. **“Research” and “tools” are prompt/placeholder implementations.** No search APIs, extraction, or calculator code is called by these handlers.
4. **Displayed trace is not telemetry.** Success statuses/hops are hard-coded after a response, and the browser has a synthetic fallback trace.
5. **Model labels can be misleading.** Handler literals drive Ollama requests; model YAML and topology strings do not. 404 fallback may substitute an installed model without updating metadata.
6. **Health topology has assumptions.** `/api/v1/cluster` constructs four conceptual PCs, marks controller ONLINE by default without pinging it, and probes brain/workers sequentially. In the current code it labels `worker_1` as research and `worker_2` as coding, opposite the role YAMLs; it also builds research/coding URLs differently from the registry. Treat display labels as potentially wrong.
7. **Combined worker deployment is currently mismatched.** There is no `laptops.workers` entry, and `run_node.py` falls back to a single split worker role.
8. **Optional context is mostly unused.** The contract permits context, but handlers do not use chat history or prior results.
9. **Mock fallback reports success at handler level.** The coding/research handlers generally return `status="success"` even when the answer is a mock/error-derived result.
10. **Potential path sensitivity.** Some YAML loads use paths relative to process working directory (`router.py`, `run_node.py`), while the controller explicitly computes its base directory for registry and network config.
11. **No auth or restrictive CORS.** Controller CORS allows every origin and credentials; no authentication is present in these sources.

## 9. Bottom-line capability summary

A query can travel from a browser or CLI to a FastAPI controller, be routed by mode/regex/default, reach a node over HTTP, invoke a local Ollama model (or return a mock/canned fallback), and return text to the browser. The project has a useful skeleton for a LAN multi-agent prototype. The planner, live research tools, analytics/RAG, verification, robust telemetry, and several UI claims remain placeholders or display-only behavior in this checkout.
