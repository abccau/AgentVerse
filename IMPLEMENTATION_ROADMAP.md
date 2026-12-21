# AgentVerse Implementation Roadmap

## Purpose

This document is the engineering handoff for evolving AgentVerse from its current prototype into the proposed enterprise-controlled multi-agent platform. It is written for Codex or another engineer to use as a staged implementation plan. It does not claim that the target capabilities already exist.

The product goal is to let an organization run open-source language models and domain-specific agents on infrastructure it controls, decide which data can move between machines or leave its network, add machines and agents under its own policies, and inspect how each answer was produced. Healthcare and military are examples of environments where data residency and controllable egress matter. Do not promise that the system is compliant or secure merely because an open-source model or local Ollama server is used.

For a source inventory and current behavior, read [`PROJECT_ANALYSIS.md`](PROJECT_ANALYSIS.md). The architecture image supplied with the request is the proposed destination; it is a design reference, not a specification that overrides the product goals in this document.

## 1. Proposed architecture compared with this checkout

| Proposed block | What exists now | Gap to close |
|---|---|---|
| User interface: chat/query and file upload | Compiled React dashboard supports chat and displays a workflow, but there is no checked-in React source project. The request endpoint accepts text/context only. | Recover or replace frontend source; implement real upload flow, session identity, progress/error states, and citations. |
| Orchestrator / supervisor | `nodes/orchestrator/orchestrator.py` classifies with an LLM and can dispatch coding/research, or synthesize both. Controller regex rules often bypass it. | Make the orchestrator the owner of a consistent execution lifecycle: plan, execute, recover, evaluate, respond. Keep routing policy explicit and auditable. |
| Planner | `nodes/orchestrator/planner.py` returns a fixed plan string. `Plan`/`PlanStep` types exist but are not used. The controller's displayed plan is constructed metadata, not execution. | Build a validated, typed plan, dependency graph, deterministic executor, task state, and actual progress events. |
| RAG | No retrieval implementation, document ingestion, embedding pipeline, or vector store use in tracked source. UI copy claims RAG. | Add an optional tenant-controlled ingestion/retrieval subsystem with access filtering, citations, lifecycle/deletion controls, and local-first storage. |
| Tools / APIs | `nodes/tools/tool_router.py` returns canned search/calculation text. It does not call real tools. | Implement a governed tool registry and adapters; validate inputs, authorize each invocation, bound resources, retain provenance, and default to no external egress. |
| Specialized agents | Coding and research handlers exist. They call an LLM; research does not browse. Agents are selected through static role YAML and a static network registry. | Define an agent capability contract and registration/discovery mechanism. Allow an enterprise to add its own handlers and nodes without editing core routing logic. |
| Evaluator | No evaluator implementation. Controller adds a completed “Evaluator” step after the call. | Evaluate actual task outputs against plan requirements and evidence; flag missing work/conflicts/uncertainty and trigger bounded repair or partial response. |
| Response generator | Workers/orchestrator produce answer text. Controller returns it and packages UI fields. | Build a final response from evaluated results with citations, completion state, uncertainty, and a truthful execution record. |
| Knowledge and memory | Request schema allows context/history, but it is not consumed or persisted server-side. | Treat document knowledge and conversational memory as different stores with tenant/user scope, retention, access policy, and explicit opt-in. |
| Distributed machines | YAML maps roles to IP/port; node runner mounts configured endpoints. No discovery, identity, authentication, or transport protection is implemented. | Add authenticated node registration/health, TLS or a deployment network boundary, capability discovery, and policy-aware scheduling. |
| Explainability/telemetry | Workflow graph is hard-coded after response; browser can synthesize a fallback trace. | Emit execution events from real planner/executor/tool calls and render those events. Do not label simulated events as real telemetry. |

## 2. Design principles and non-negotiable constraints

1. **Local-first data path.** User content, uploaded documents, prompts, retrieved chunks, tool results, and model outputs stay within organization-controlled infrastructure by default. Model inference must be configurable to local endpoints. No remote model provider should be called unless an administrator deliberately enables and configures it.
2. **Egress is a policy decision.** “External tools” means adapters can exist for external services; it does not mean arbitrary internet access. Default tool policy is deny. Require an allowlisted tool, a declared destination, scoped credentials, and (where configured) user/administrator approval before egress. An air-gapped deployment must be able to disable all egress and still run local agents/tools.
3. **Least privilege.** Agents request capabilities; the policy layer decides whether to grant them. Do not give every agent arbitrary shell, filesystem, database, or network access. Never put secrets into prompts, logs, browser payloads, or model-visible tool catalogs.
4. **Tenant and source boundaries.** If multi-tenancy is added, each request, file, memory item, retrieval result, event, and tool credential must carry an enforceable tenant/security scope. Enforce access before retrieval and before tool execution, not only in the UI.
5. **Plans are untrusted proposals.** LLM-generated plans and tool arguments are data to validate, never executable instructions by themselves. Validate schema, capabilities, dependency references, limits, and policy before running anything.
6. **Truthful provenance.** Store real execution states and outputs. A planned step is not a completed step; a tool name is not evidence it was called; a generated citation must resolve to a retrieved source.
7. **Bounded execution.** Every plan has limits for steps, concurrency, retries, wall time, token budget, output size, and tool resource use. Fail safely with `partial`/`error` states and explain what did not run.
8. **Open-source model flexibility.** Model name/provider/endpoint are configuration, not hard-coded handler literals. Support local inference backends behind a common adapter. Record requested model and resolved model honestly. Do not silently switch models in high-control deployments; make fallback behavior configurable and visible.

## 3. Target request lifecycle

1. UI creates or selects a session, submits a query and optional files, and receives a request ID. Files are stored in a controlled ingestion area and represented to the workflow by authorized document IDs, not arbitrary paths.
2. Gateway authenticates the caller, enforces request size/rate limits, derives tenant and policy context, creates an auditable run record, and routes to the supervisor.
3. Orchestrator analyzes the request and asks the planner to produce a structured plan. The planner can use registered agent/tool/RAG capabilities, but only capability metadata allowed by policy.
4. Plan validator checks schema, graph structure, dependencies, permissions, budgets, and required approvals. Invalid plans are rejected or regenerated within a small configured limit.
5. Executor runs ready DAG steps. Each step receives only its declared inputs and permitted context. It records `pending`, `running`, `succeeded`, `failed`, `skipped`, or `needs_approval`, with timestamps, node/model/tool identity, and bounded output references.
6. Tool calls pass through a policy gateway that validates schemas and egress rules. RAG calls enforce document ACLs and return source IDs/locations with retrieved passages.
7. Evaluator checks whether required plan steps completed, whether claims are supported by worker/tool/retrieval evidence, and whether outputs conflict or remain uncertain. It may request a bounded repair step or mark the run partial; it cannot invent evidence.
8. Response generator creates the user answer from evaluated results, includes citations/provenance and limitations, then returns the answer and truthful status.
9. UI renders the answer and execution events from the run record. Users with authorization can inspect details; the normal answer does not expose secrets, hidden prompts, or other tenants' data.

Suggested flow:

```text
UI -> Gateway/Auth/Policy -> Orchestrator -> Planner -> Plan Validator
                                                   |
                                                   v
UI <- Response + Run Events <- Evaluator <- DAG Executor
                                             |       |       |
                                             v       v       v
                                            RAG    Tools   Agents
                                                   |
                                      Egress/policy gateway
```

## 4. Implementation sequence for Codex

Implement one phase at a time. Before editing a phase, inspect the current files and any applicable `AGENTS.md`; preserve user changes. Keep the existing API compatible where practical, document deliberate breaking changes, and add focused tests for the behavior introduced. Do not claim a phase is complete unless its acceptance checks pass.

### Phase 0 — Make the current baseline explicit

**Work**

- Treat `PROJECT_ANALYSIS.md` as the current code inventory; update it when behavior changes materially.
- Add a source-level test layout and a repeatable local development command only after identifying the project's supported Python/runtime versions.
- Resolve the split between UI claims and backend behavior: mark unimplemented panels/features as planned or remove misleading “real telemetry/RAG” claims until those features exist.
- Keep deployment-local IPs out of generic defaults where feasible; provide a clearly named example configuration and a local sample, without overwriting an operator's active network config.

**Acceptance**

- A fresh developer can identify the active controller, node roles, config files, and actual supported features without relying on stale architecture prose.
- Existing configured split-worker deployment can start and report health; failures are surfaced rather than represented as successful execution.

### Phase 1 — Shared contracts, run state, and real execution events

**Work**

- Replace loose dictionaries/string plans with versioned Pydantic contracts for run request, plan, step input/output, tool invocation, error, citation, and run event.
- Extend the plan step contract with stable IDs, capability/agent/tool target, dependency IDs, typed input references, output schema, policy/approval requirements, retry policy, and optionality.
- Add structural validation: unique IDs, valid dependency references, acyclic graph, supported capability names, and configured step/budget limits.
- Create an execution service that schedules only dependency-ready steps, bounds concurrency/timeouts/retries, propagates cancellation, and records actual transitions.
- Make node/agent responses preserve structured status and metadata. Do not convert failures to fake success payloads.
- Keep run persistence behind a repository interface; start with a local controlled backend (for example SQLite) only if it meets deployment needs, and make retention/deletion explicit.

**Acceptance**

- A valid two-step dependent plan executes in dependency order; independent steps can run concurrently within a configured limit.
- Cyclic, malformed, unauthorized, over-budget, or unknown-target plans never execute.
- Failed and skipped steps appear accurately in the run result; no synthetic `COMPLETED` statuses are emitted.
- Run/event records contain no raw secrets and are scoped to the authenticated owner/tenant.

### Phase 2 — Real planner and orchestrator lifecycle

**Work**

- Replace `nodes/orchestrator/planner.py`'s constant string with a planner service that receives request plus a policy-filtered catalog of available agents, tools, and retrieval capabilities.
- Use a structured-output model call where supported, parse into the versioned plan schema, validate deterministically, and reject/retry malformed output with a strict bound. Provide a deterministic fallback for simple workflows or return a clear planning error; never execute malformed text.
- Make planner model/provider/endpoint configurable. Record the model actually used, including local fallback or planner failures.
- Update `nodes/orchestrator/orchestrator.py` to call planner, plan validator, and executor in sequence; remove the unrelated independent classification/dispatch path once the new path is active.
- Support simple single-agent plans first, then multi-step and parallel DAGs. A query should not run both agents just because a model emitted ambiguous text.
- Add checkpoint and recovery semantics: retry only eligible transient failures, do not repeat non-idempotent tools without policy, allow partial completion, and request approval when the plan requires it.
- Retain explicit user-selected modes as constraints/intent, not as a bypass around policy and evaluation.

**Acceptance**

- “Code”, “research”, “both”, and general queries produce inspectable plans based on available capabilities and execute only validated targets.
- A missing/offline worker yields a failed/partial step and truthful user response, never a false successful trace.
- Planner output can be tested using deterministic fixture responses without requiring a live LLM.

### Phase 3 — Governed tool system (priority area)

**Work**

- Replace keyword placeholders in `nodes/tools/tool_router.py` with a tool registry and adapter interface. Each tool declares stable name/version, description, JSON input/output schemas, required permissions, network destinations, data classification, timeout/resource limits, and whether it is local-only or egress-capable.
- Implement initial safe local tools first: deterministic calculator; document text extraction for approved file types in a restricted workspace; optionally a sandboxed code runner only after OS/container isolation, resource limits, and filesystem/network denial are defined.
- Add external adapters only as separate opt-in tools, for example search APIs. Route all network calls through an egress policy gateway or controlled proxy. Enforce destination allowlists, TLS validation, response size/time limits, and credential storage outside model prompts.
- Require the planner to reference registered tool IDs and schemas. Validate every model-proposed argument; the model cannot construct a URL or choose arbitrary filesystem paths unless a narrowly defined tool allows it.
- Add approval policies: auto-allow configured low-risk local tools, require confirmation for sensitive data egress or impactful actions, deny tools not enabled by the administrator. Return `needs_approval` without executing.
- Persist tool invocation metadata: tool/version, redacted arguments, policy decision, destination class, start/end, outcome, and evidence/result reference. Do not log sensitive document contents or credentials.
- Make the no-external-network profile a first-class deployment configuration and prove that disabled egress cannot be bypassed by agents.

**Acceptance**

- Unknown tools, invalid arguments, forbidden destinations, disabled egress, missing approval, and oversized/time-out responses are denied safely.
- Local calculator and approved document extraction return actual results with reproducible metadata.
- A search adapter is never called in default/offline mode; when explicitly enabled, its destination and result source are shown to the user and recorded.
- A tool failure is represented as a failed step, not a fabricated search or calculation result.

### Phase 4 — Dynamic agents and multi-machine control

**Work**

- Define an agent capability manifest: ID/version, description, input/output schema, model/runtime requirements, data classification, supported actions, health, and owning node.
- Move from implicit filesystem scanning/static IP assumptions to an authenticated registry or administrator-managed catalog. Begin with static manifests if necessary, but share the same schema and validation path.
- Add node identity, mutual trust, protected transport (TLS/mTLS or documented equivalent network control), registration/heartbeat, health, and capability versioning.
- Let an organization add agents and machines by registering manifests and policy, not by modifying core orchestrator code. Preserve explicit local-only deployment operation.
- Schedule according to capability, policy, availability, data locality, model availability, and load—not hard-coded worker numbering.
- Expose admin-controlled enable/disable and scope policies. Do not allow a node to claim arbitrary capabilities or tenant access without authorization.

**Acceptance**

- Adding a test agent/node through the supported registration path makes it available to plans without editing router source.
- An unavailable/untrusted node is not scheduled; health state and reason are visible.
- Sensitive data is routed only to nodes whose declared/trusted policy permits its classification.

### Phase 5 — Evaluator, final response, and explainability

**Work**

- Implement an evaluator as a separate stage consuming the original request, validated plan, step results, citations/evidence, and configured completion criteria.
- Start with deterministic checks: required steps completed, expected output schemas satisfied, citations resolve to stored retrieval/tool evidence, and conflicts are surfaced. Add an evaluator LLM only as an assistant to these checks, not the sole authority.
- Return structured evaluation: complete/partial/failed, unmet requirements, conflicting evidence, uncertainty, and repair recommendation. Bound repair attempts and require approval for sensitive actions.
- Build final answer from evaluated results with source references and clear caveats. If no evidence exists, do not imply verification. Preserve answer/status separation in API contracts.
- Replace controller's synthetic `cluster_plan` and `workflow_graph` with actual executor events. The UI must label plans as planned and steps as running/completed/failed based on real events.

**Acceptance**

- Missing required output or unsupported citations causes partial/failure or a bounded repair, not “verified” success.
- User can inspect which agents/tools/documents contributed to an answer without seeing data they are not authorized to access.
- Workflow graph matches recorded events and is absent or marked unavailable if no trace was recorded.

### Phase 6 — Private knowledge, files, and memory (after access model)

**Work**

- Design file upload limits, MIME/type validation, malware scanning integration point, encrypted storage, document ownership/classification, deletion, and retention before enabling ingestion.
- Implement parsing/chunking/embeddings and vector or hybrid indexing behind replaceable interfaces. Keep embeddings, source files, and index storage inside the organization's chosen boundary by default.
- Enforce document ACLs during retrieval, return stable source IDs and page/section references, and bind every citation to retrieved text actually used.
- Keep long-term knowledge base separate from session memory. Make conversation memory opt-in, scoped, inspectable, editable/deletable, and retention-limited.
- Treat uploaded documents and retrieved content as untrusted input; guard against prompt injection and instructions embedded in documents. Retrieved text cannot authorize tools.

**Acceptance**

- A user without document permission cannot retrieve its chunks through direct API calls or through an agent.
- Deleting a document removes or invalidates its source/index entries according to documented retention guarantees.
- Every generated citation resolves to the correct authorized source location; the system can operate with RAG/memory disabled.

### Phase 7 — Hardened enterprise deployment

**Work**

- Threat model identity, network, tools, model endpoints, uploaded files, logs, storage, and administrative actions before production use.
- Add authentication, role/tenant authorization, secure secret management, TLS, audit-log access controls, rate limits, and operational policies appropriate to deployment.
- Define data retention, deletion, backup encryption, disaster recovery, model update/offline package process, and patching procedures.
- Provide installation/configuration profiles for single-machine development, LAN cluster, and isolated/no-egress environments.
- Validate actual dependency necessity and pin/review dependencies through the organization's supply-chain process. Avoid pulling models/packages from the internet at runtime in isolated deployments.
- Document that deployment in regulated or classified environments requires organization-specific security review and controls; local inference alone is not a compliance certification.

**Acceptance**

- Deployment can be configured to run with no outbound network path and a locally available model/toolset.
- Secrets do not appear in logs, prompts, API responses, or browser storage.
- Security properties are demonstrated by integration tests/configuration review, not UI labels or architectural claims.

## 5. Concrete first implementation slice

The first engineering slice should establish a truthful end-to-end plan-and-execute path before adding internet search or RAG:

1. Introduce typed `Plan`, `PlanStep`, `RunEvent`, and structured `AgentResult` contracts in `common/schemas.py` (or a small dedicated contracts module).
2. Implement deterministic DAG validation and a bounded executor in a new orchestration service module; retain dependency order and actual state transitions.
3. Change planner handler to return a validated plan object through the contract; make model configuration injectable and test malformed output handling.
4. Wire the orchestrator to planner → validator → executor. Start with coding/research agents already present; do not use the current fake planner display data.
5. Add a local calculator as the first real tool behind a registry, with strict expression parsing (no `eval`) and typed arguments/results. Keep external search disabled.
6. Change controller response to return the real run status, answer, citations/evidence, and run events. Remove fabricated completion labels and correct the cluster role/model mismatches.
7. Add focused tests for DAG validation, dependency scheduling, tool argument policy, worker failure/partial response, and controller serialization.
8. Update UI only to render real status events and clearly show when a capability is unavailable. The React source project is absent, so first determine whether the bundle can be recovered; do not pretend a compiled bundle is maintainable source.

This slice gives the project a real planner mechanism and a safe tool extension point without prematurely exposing private enterprise data to external services.

## 6. Codex execution instructions

When asked to implement this roadmap:

- Start by reading this file, [`PROJECT_ANALYSIS.md`](PROJECT_ANALYSIS.md), current source, and any `AGENTS.md` instructions. Re-check the working tree and do not overwrite local operator configuration or unrelated user edits.
- Implement only the requested phase/slice, but complete that slice end to end. Identify file changes, API impacts, security/policy assumptions, and exact commands to run.
- Prefer small typed interfaces and explicit policy checks over prompt-only constraints. Treat all model plans, model tool arguments, and retrieved documents as untrusted.
- Never enable outbound search, remote model calls, arbitrary code execution, or broad filesystem access by default. Ask for required configuration/approval only when the requested implementation genuinely depends on it; otherwise build the offline-safe path.
- Do not add mock success paths to conceal missing infrastructure. If a dependency/service is unavailable, report a truthful unavailable/error/partial state.
- Add or update focused tests when implementing behavior, then run the relevant tests and report results. Keep documentation aligned with tested behavior.
- Keep the enterprise privacy proposition measurable: state where prompts, documents, embeddings, tool data, logs, and model inference run; what may leave the network; and who controls retention and egress.

## 7. Success definition

AgentVerse meets the proposed direction when an administrator can define trusted local models, agents, nodes, data boundaries, enabled tools, and egress rules; the planner creates validated workflows from those available capabilities; an executor runs and records them truthfully; an evaluator checks results against evidence; and the UI returns an explainable answer without transferring data outside the organization's approved boundary.
