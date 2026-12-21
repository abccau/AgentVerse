> [!NOTE]
> **Updated for DDGS:** This evaluator now uses `DDGSWebSearchProvider` plus local Ollama snippet comparison (`verification_mode="ddgs_snippet_verification"`) per [DDGS_WEB_SEARCH_REPLACEMENT_PLAN.md](DDGS_WEB_SEARCH_REPLACEMENT_PLAN.md), replacing Gemini/Google Search grounding.

# Search-Based Evaluator for Research-Agent Reports

## Objective

Evaluate formal reports authored by the research agent using an independent web-search verification step. Apply this evaluator **only** to reports whose authoring service is `research`. Do not evaluate ordinary research-agent conversation, and do not evaluate reports authored only by another service.

The evaluator checks evidence support and citations. It does not replace the research agent as report author and does not turn a search result into unquestioned truth.

## Current project context

- The research agent currently returns briefing-style text for every request; response modes are being separated in `RESEARCH_AGENT_CONVERSATIONAL_AND_REPORT_MODES.md`.
- The orchestrator executes planner-created steps and currently has no evaluator stage.
- No live Google search capability is currently registered.
- The existing Google implementation plan uses Gemini with Google Search grounding. Google's Custom Search JSON API is closed to new customers; see `GOOGLE_SEARCH_RESEARCH_IMPLEMENTATION.md` for provider setup and constraints.

## Eligibility rule

Run evaluation only when all are true:

1. The result is a formal report (`response_mode == "report"` or equivalent artifact type).
2. The report author provenance identifies `research` as the report-authoring service.
3. The report has completed generation and has content to evaluate.

Do not trigger evaluation merely because the plan used research for a conversation answer. Do not trigger it for a coding, local-RAG, or other agent's report unless the research agent is explicitly recorded as the report author. If provenance is missing or ambiguous, do not guess; mark evaluation as unavailable and log the contract issue.

## Pipeline

```text
Planner → Orchestrator → Research Agent creates report
                         → Eligibility check
                         → Search tool checks claims and sources
                         → Evaluator returns structured assessment
                         → Controller returns report + assessment
```

The evaluator is a distinct post-generation stage. It runs only after the research report is available. It uses the configured search capability to look for independent evidence supporting or contradicting material claims.

## Inputs

Pass the evaluator:

- request ID and report ID
- original user request
- report content or extracted claim list
- report-author service and response mode
- citations/source metadata already attached to the report
- configured search capability/provider and evaluation limits

Do not pass private Knowledge Base document contents to Google Search. If a report combines private RAG evidence and web evidence, preserve their source types and send only public claims/search queries to Google.

## Evaluation behavior

1. Extract a bounded set of material, checkable factual claims from the report. Prioritize claims that affect the conclusion, recommendations, quantities, dates, named entities, and causal assertions.
2. Check each existing citation: URL/title/source metadata must exist and the citation must be associated with the claim it is meant to support.
3. Use the search tool to seek independent supporting and contradicting evidence for material claims. Do not use the report's own cited snippet as the only verification evidence.
4. Compare dates and source context. A source can be real but stale or irrelevant.
5. Record the result per claim: supported, contradicted, insufficient evidence, or not checked.
6. Produce an overall assessment: passed, passed_with_caveats, failed, or unavailable.
7. Return clear issues and source references. Do not silently rewrite the report or fabricate a score that implies certainty.

For Google Search grounding, retain the provider's actual grounding references and required Search Suggestions. If the provider returns a grounded generated response rather than raw search results, label it as a Google-grounded verification result; do not pretend it was a raw independent result list. Follow Google's current display terms.

## Scope and bounds

- Evaluate only the eligible research-agent reports above.
- Use a configured maximum number of claims and search calls.
- Apply provider timeouts and bounded retries.
- If search is disabled, credentials are unavailable, quota is exhausted, or the network fails, return `unavailable`; do not label the report passed.
- If evidence is mixed or insufficient, preserve that uncertainty.
- Do not treat search-result rank as truth or use a single source as decisive for high-impact claims.
- Do not evaluate style, grammar, or completeness as if those were factual verification.
- Do not change the original report during evaluation. A later repair can be a separate explicit step with bounded attempts.

## Structured result

Return an evaluation object alongside the report:

- `report_id`, `request_id`
- `eligible` and eligibility reason
- `status`: passed, passed_with_caveats, failed, or unavailable
- `claims_checked`, `claims_supported`, `claims_contradicted`, `claims_unverified`
- claim-level assessments with concise rationale
- evaluator search provider/model and timestamp
- source references used for evaluation
- limitations or unavailable reason
- optional repair recommendation

Keep report text and evaluation metadata separate. Preserve the report's original source citations and do not merge evaluator sources into the report without clear labels.

## Orchestrator integration

1. Add a report eligibility/provenance contract to the research response.
2. After a plan step returns, inspect structured response metadata—not answer wording—to determine report author and response mode.
3. Invoke the evaluator only for eligible research-authored reports.
4. Make evaluation a distinct stage in actual execution records.
5. Preserve the original report and return the evaluator result with it.
6. If evaluator search fails, return the report with an explicit unavailable evaluation state, unless product policy requires withholding unevaluated reports.
7. Do not run this stage for ordinary research conversation or reports authored by other services.

The orchestrator should dispatch the evaluator based on structured provenance and response mode. It must not use keywords such as “report” found in answer text as the eligibility test.

## Setup and privacy

Reuse the approved search provider configured for web research. Keep credentials server-side. Disclose that report claims and search queries may be sent to Google Cloud when Google Search grounding is used. Do not send uploaded private document text as search context.

The current project has no evaluator service or Google search service yet. Register both only when their handlers and credentials are configured. A missing search provider must make evaluation unavailable rather than produce a mock pass.

## Acceptance criteria

- A formal report authored by the research agent invokes the evaluator once after generation.
- A research-agent conversational answer does not invoke the evaluator.
- A report authored only by coding or another service does not invoke this evaluator.
- Eligibility uses structured author/mode metadata, never text heuristics.
- Evaluator output includes claim-level evidence status and actual search sources.
- Contradictory or insufficient evidence is visible to the user.
- Search failure, missing credentials, or disabled search yields `unavailable`, never `passed`.
- The evaluator does not silently rewrite the report or invent citations.
- The original report and its citations remain distinguishable from evaluator findings.
- No private RAG document content is sent to the external search provider.

## Completion report

Report the eligibility contract, evaluator endpoint/service, search provider, claim selection limits, structured result shape, privacy behavior, UI display, and verification for eligible and ineligible cases.
