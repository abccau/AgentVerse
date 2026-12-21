> [!NOTE]
> **Updated for DDGS:** Web search and evaluator verification now use the evidence-only DDGS provider (`nodes/web_search/`, `WEB_SEARCH_ENABLED`, `verification_mode="ddgs_snippet_verification"`) per [DDGS_WEB_SEARCH_REPLACEMENT_PLAN.md](DDGS_WEB_SEARCH_REPLACEMENT_PLAN.md). Google Search Suggestions HTML and `nodes/google_research/` have been removed.

# Diagnostics Plan: Uncertainty Policy, Google Search, Research Modes, and Evaluator

## Purpose

Use this plan to determine whether the following four implemented features work individually and together:

1. Model uncertainty and mandatory web-search policy
2. Google Search-grounded research
3. Research agent conversation/report modes
4. Search-based evaluation of formal reports authored by the research agent

This document is a diagnostic checklist and acceptance contract. Do not call the features complete just because their modules import or isolated unit tests pass. Verify the complete Controller → Planner → Orchestrator → service(s) → Evaluator → Controller response path, including truthful statuses, provenance, citations, and failures.

## Required end-to-end contract

```text
User request + policy
  → Controller normalizes web_search and response_mode/export request
  → Planner reads exact model metadata and available service catalog
  → Planner selects local research or Google-grounded evidence as required
  → Orchestrator executes only the plan and passes dependency outputs/metadata
  → Research agent responds conversationally or authors a report
  → Evaluator checks only a completed formal report authored by research
  → Controller returns answer/report, provenance, citations, evaluation, and status
```

The orchestrator must not answer from its own model or use query keywords to override the plan. Evaluator decisions must use structured provenance, not answer text heuristics.

## Initial configuration/code audit

Before running service checks, inspect these settings and confirm their intended values:

- `config/controller.yaml`: `web_search.default_policy`, `external_access_enabled`, `provider_service`, and evaluator settings.
- `config/models.yaml`: exact model IDs, verified cutoff values, metadata source, and unknown-cutoff behavior.
- `config/roles/worker_2.yaml`: research and Google service `expose`/`selectable` flags, handler path, model/provider descriptions.
- Runtime environment: `GOOGLE_RESEARCH_ENABLED`, Google Cloud project/location, ADC credentials, and `google-genai` installation. Verify presence without printing secret values.
- Controller request schema/UI: `web_search`, `response_mode`, and `export_docx` are forwarded without being silently dropped.

### Known integration risks visible in this checkout

Treat these as items to confirm/fix before declaring success:

1. `config/controller.yaml` currently has `external_access_enabled: false`; the `.env.example` has `GOOGLE_RESEARCH_ENABLED=false`. Google research should be unavailable under these defaults, which is correct fail-closed behavior. A live Google test requires intentional enablement, credentials, and network access.
2. `config/roles/worker_2.yaml` currently has `google_research` set to `selectable: false`, while the planner catalog only includes selectable services. The current planner cannot choose it until this is enabled deliberately.
3. The evaluator accepts only `service == "research"` and `metadata.author_service == "research"` with `response_mode == "report"`. The Google research handler can itself create a report. Such a `google_research` report must not accidentally be presented as evaluated by the research-only evaluator.
4. To satisfy “evaluate reports authored only by the research agent” while using Google evidence, the composed path must make Google research return sourced findings/evidence, then have the research agent author the formal report. The research step must depend on the Google step. If the intended architecture instead allows Google/Gemini to author the final report, it is ineligible under the current evaluator rule and must remain unevaluated.
5. Check whether dependency metadata (web search status, provider/model, source citations, retrieval time) is propagated to the downstream research step, not just answer text and citation arrays. The research response and final controller provenance should agree about whether its report was web-grounded.
6. Confirm the deployment role containing `google_research` can import `google-genai` and access Google Cloud ADC. Unit tests using a fake provider do not verify deployment dependencies or credentials.

Do not turn the Google service on for a live test without an approved Google Cloud project, outbound access, and awareness that the search query is sent to Google. Never print credentials in the diagnostic output.

## Stage A — Automated tests by feature

Use deterministic fakes/mocks for the planner LLM, Google provider, local research LLM, HTTP calls, and DOCX exporter. Tests must not require real Google calls or live Ollama.

### A1. Uncertainty policy and planner

- Exact configured model ID loads its exact configured cutoff metadata.
- Unknown model ID/cutoff remains `unknown`; no cutoff is guessed from the model family.
- Explicit `required`/`always` chooses an available web service; if system external access is disabled or no service is registered, planner returns a truthful unavailable/blocked result.
- Explicit `disabled`/`off` never creates a web-search step.
- Under `auto`, a stable conceptual question can plan local research without web.
- Under `auto`, a current/changing fact or factual topic after a verified model cutoff requires web research.
- Unknown cutoff plus time-sensitive/current request requires web research.
- High model self-reported confidence cannot suppress a mandatory-search rule.
- Planner never marks web search complete merely because it planned a web step. `planned` and `completed` must remain distinct.
- When an eligible web service is not in the service catalog, the planner must not hallucinate its ID.

### A2. Google-grounded research provider

- Provider missing project ID, SDK, credentials, or enablement returns unavailable/error, never mock success.
- Provider timeout, quota/rate limit, authentication, and other errors map to truthful statuses and stable error codes.
- Successful response requires non-empty text and usable grounding sources before being called web-grounded.
- Missing grounding sources do not produce `web_search_status=completed`, verified labels, or fabricated citations.
- URLs, titles, provider model, retrieval timestamp, web search queries, and Search Suggestions are extracted from actual provider response metadata.
- The provider receives only the scoped public search task. It must not receive arbitrary request context, uploaded Knowledge Base text, private documents, or unrelated previous results.
- For a composed web-findings → research-report path, validate that the Google step returns concise findings and source metadata rather than becoming the final research-authored report.

### A3. Research conversation/report modes

- Missing mode defaults to `conversation`.
- `conversation` returns direct natural text with no forced report template and no DOCX artifact.
- `report` returns structured long-form text and metadata `author_service=research` plus a stable `report_id`.
- `export_docx=true` only creates a DOCX for `report`; conversation mode never creates one.
- Research LLM errors and mock/empty responses return an error status, not fabricated success.
- With actual upstream web sources, citations are preserved; with only local knowledge, the worker does not invent citations or claim web verification.
- Search disabled/unavailable is not silently converted into a web-grounded answer.

### A4. Evaluator eligibility and claim verification

- Completed report from service `research` with `author_service=research` and `response_mode=report` is eligible.
- Ordinary research conversation is ineligible and performs zero provider calls.
- A report from `coding`, `google_research`, `rag`, or another service is ineligible under the research-only rule and performs zero evaluator provider calls.
- Missing/ambiguous author metadata is ineligible; evaluator does not infer authorship from text.
- Evaluator checks a bounded number of material claims and search calls.
- It sends standalone public claim text to the provider, not private RAG document text or the entire report.
- Supported, contradicted, insufficient-evidence, and not-checked states are represented correctly.
- Provider unavailable/disabled/quota failure yields `unavailable`, never `passed`.
- Evaluator does not mutate the report or merge its own sources into report citations without a clear distinction.
- A malformed provider verdict is treated as insufficient evidence, not supported.

## Stage B — Orchestration wiring checks

Inspect and test the full controller/orchestrator contract:

1. Controller normalizes `web_search` and carries it in planner context.
2. Planner receives the exact configured model metadata and service catalog.
3. Planner response has a valid plan with unique step IDs, correct dependencies, and `response_mode` / `export_docx` in the expected step input.
4. Orchestrator sends each plan step to the service endpoint registered for that service ID. It does not choose services from the original query wording.
5. Independent steps are dispatched concurrently; downstream report writing waits for upstream web evidence when the plan declares that dependency.
6. Orchestrator passes upstream result text, source/citation metadata, and web provenance needed by the research worker. Confirm metadata propagation, not only source labels.
7. A failed search step prevents downstream report generation when the report was required to be source-grounded. No local-only report is mislabeled as verified.
8. Evaluator runs after the report-generating step and only that eligible result is evaluated.
9. Evaluation metadata is preserved in `OrchestratorResponse.evaluations`, step metadata, and the Controller response/UI without replacing report content.
10. Planner unavailable, worker timeout, evaluator unavailable, and partial execution each remain distinguishable in final status and trace.

No orchestration response should claim evaluation passed when evaluator returned `unavailable` or no eligible report was checked.

## Stage C — Integration scenario matrix

Run these with fake providers first. Then run a small number of live smoke cases only after explicit provider setup.

| Case | Request/setup | Expected plan and calls | Expected output |
|---|---|---|---|
| Stable conversation | “Explain what a database index is”; `auto` | Local research conversation; no Google; no evaluator | Conversational answer, local provenance, no report/DOCX/evaluation |
| Formal local report | “Write a report explaining database indexing”; stable topic and no explicit citations | Research step with `response_mode=report`; no Google if policy considers sources unnecessary | Research-authored report; evaluator behavior follows configured rule (if all research reports are eligible, evaluate it; document if source-dependent policy intentionally narrows this) |
| Current fact | Current office holder, current price, latest version, or current law; `auto` | Planner requires web; Google evidence step; research report step depends on Google; evaluator verifies research-authored report | Web sources and fresh retrieval time; report author is research; evaluation present |
| Explicit source request | “Use Google and write a sourced case study”; `required` | Google evidence step → research report step → evaluator | Citations preserved, report authored by research, evaluation status shown |
| Post-cutoff fact | Verified model cutoff set to an earlier date; request explicitly asks about a later event | Mandatory web service selected; no local-only claim of freshness | `web_grounded` or truthful provider unavailable; cutoff/provenance visible |
| Unknown cutoff/current request | Model cutoff unknown; ask for current/changing information | Mandatory web service selected under `auto` | Same as above; system does not fabricate cutoff date |
| Search disabled | `web_search=disabled` for a current/sourced request | No Google call; policy result indicates disabled; evaluator unavailable if its search is also forbidden | No “searched,” “verified,” or `passed` claims |
| Google service unconfigured | Service not selectable, flag off, missing credentials, or provider unavailable | Required search is blocked/unavailable; no fake web result; dependent report does not pretend to be grounded | Clear unavailable response and trace of calls actually made |
| Google report only | Plan selects `google_research` as final report author | Must not be evaluated under strict research-only rule | UI clearly shows not eligible/not evaluated; use this case to catch provenance mismatch |
| Non-research report | A report authored by coding or another service | Evaluator not called | No evaluator record or pass badge |
| Two independent steps | One web evidence step and one unrelated independent task | Both dispatch concurrently; research report waits only on its declared web evidence dependency | Correct dispatch waves; no false serial trace or premature report |
| Search conflict | Search evidence disagrees across sources | Research report and evaluator preserve conflict/uncertainty | No single unsupported conclusion; evaluation has caveat or contradicted claim |

Resolve whether the local formal-report case is always evaluated or only reports requiring sources. The stated feature says every formal report authored by the research agent is evaluated, so default acceptance should evaluate every successful research-authored report unless the product requirement is deliberately revised.

## Stage D — Live smoke checks

Use only after unit/integration tests pass and Google Cloud setup is intentionally enabled.

1. Check `/api/v1/cluster` and confirm planner, orchestrator, research worker, and configured Google service status/configuration.
2. Verify the service catalog includes `google_research` only when system external access, service selection, package, and runtime configuration allow it.
3. Submit one stable local conversation query. Verify no external Google call and no evaluator execution.
4. Submit one explicit current/sourced report query. Verify Google grounding sources, dependency handoff, research author metadata, evaluator call, and final citations/status.
5. Submit the same report with web search disabled. Verify the system does not call Google or mark a local report verified.
6. Simulate/induce provider failure in a non-production test environment and verify truthful unavailable status with no mock citation.
7. If DOCX export is requested, open the generated Word file and confirm title/body/citations and that it matches the returned report text.
8. Inspect sanitized logs and request trace; confirm no secrets, full private document content, or unrelated context were sent to Google.

Do not run live searches in ordinary automated tests; keep quota, billing, credentials, and internet access out of the default test suite.

## UI diagnostics

- Show whether the answer is local, web-grounded, or mixed using returned provenance fields.
- Show Google source links and retrieval time only when those fields exist in a successful provider response.
- Show evaluator status separately from report content: passed, passed with caveats, failed, or unavailable.
- Do not show an evaluator pass badge for conversations, non-research reports, or unavailable checks.
- Show report mode and DOCX download only when the structured request/result indicates a report/document exists.
- Escape external titles, URLs, citations, and Search Suggestions safely; do not inject untrusted provider HTML without the required sanitization/allowlist.
- Ensure frontend source/bundle actually includes the new response fields and that stale compiled assets do not hide them.

## Combined completion criteria

The four features are complete together only when all criteria pass:

1. Model cutoff metadata is exact-model-specific and unknown remains unknown.
2. Mandatory-search conditions are applied by the planner; confidence text cannot override them.
3. The Google service is discoverable only when configured and available; provider errors fail truthfully.
4. The plan correctly distinguishes local conversation, sourced report, and Google evidence tasks.
5. Orchestrator executes only the plan, preserves dependency order/concurrency, and forwards upstream sources plus web provenance.
6. The research agent defaults to conversation and authors formal reports only when structured response mode requests them.
7. Every successful formal report authored by research is evaluated with search, unless search is explicitly disabled/unavailable; such cases show unavailable rather than pass.
8. No conversation answer or non-research-authored report triggers this evaluator.
9. Google-generated output is not falsely attributed to the local research agent. For the research-only evaluation contract, Google must act as the evidence step and research must author the final evaluated report.
10. Report, citations, evaluator findings, provider metadata, and DOCX artifact (when requested) remain distinct structured outputs.
11. Controller and UI preserve actual statuses and provenance, and all error paths avoid mock success, fabricated citations, or false verification claims.
12. Default automated tests run offline using fakes. Live Google calls require explicit configuration and are kept in a separate smoke-test category.

## Required diagnostic report

After running this plan, provide:

- commands and test files run, with pass/fail results
- exact config flags required for local/offline and live Google modes
- planner plans for each scenario in the matrix
- actual service endpoints called and dispatch order/concurrency
- report author provenance and evaluator eligibility decision
- sources/citations returned and whether they were rendered
- provider/model and cutoff metadata observed
- DOCX artifact checks, when requested
- defects found, severity, reproduction, and owner/change needed
- any cases not run because credentials, models, network, or deployment services were unavailable

Do not mark the feature set complete if an unrun live integration is described as verified. Distinguish unit-tested behavior, mocked integration behavior, and live cluster/provider behavior.
