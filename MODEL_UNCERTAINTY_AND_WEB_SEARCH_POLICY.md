# Model Uncertainty and Mandatory Web Search Policy

## Purpose

Reduce unsupported answers by deciding when AgentVerse must use external evidence, when it may answer from local model knowledge, and when it must state that it cannot verify an answer.

Do not treat an LLM's fluent response, self-reported confidence, or a guessed training cutoff as proof that its answer is correct. The policy combines configured model knowledge dates, request freshness needs, evidence availability, and explicit user preferences.

## Current project context

- The planner creates structured plans from the available service catalog.
- The orchestrator executes planner-selected service calls and should not independently infer whether a model knows something.
- The local research agent currently generates a research-style response using Ollama. It does not retrieve live sources.
- Google web search is not yet integrated. The separate Google Search implementation brief proposes Google Search grounding through Gemini/Vertex AI. The Google Custom Search JSON API is closed to new customers, so do not assume it can be used for a new integration.
- The project has no calibrated confidence system. LLM confidence text must not be used as a reliability score.

## What can and cannot be known

### Training cutoff

For a local model, a training-data cutoff is usable only if it is provided by a trustworthy model card or deployment metadata and recorded for that exact model/version. A name in YAML is not proof of a cutoff. A cutoff is a conservative freshness boundary, not proof that the model knows every fact before it or knows no fact after it.

Track per model:

- exact model ID and tag/version
- verified `knowledge_as_of` date, if one is documented
- metadata source and date checked
- whether the date is unknown

If no trusted cutoff is documented, set it to unknown. Do not invent a date based on model family, release date, or parameter size.

### Confidence

Do not accept “I am 90% sure” or token probabilities as calibrated factual confidence. Models can be confidently wrong. Confidence can be a signal to investigate, but it cannot suppress required search or replace evidence.

## Decision policy

Expose request policy as `web_search: auto | required | disabled` in request context or settings. Default to `auto`.

### Required search

The planner must select an enabled web research/search capability when any of these apply:

1. The user explicitly asks to search the web, use Google, find current sources, or verify claims.
2. The request depends on current or recently changing facts, including current office holders, prices, schedules, laws/regulations, versions, availability, statistics, or active events.
3. The request asks about events/facts dated after the configured, trusted `knowledge_as_of` date for the relevant model.
4. The model cutoff is unknown and the requested fact is time-sensitive or the answer must be current.
5. The user requests a sourced research report, case study, literature/current-state review, or factual verification.
6. The planner identifies the topic as specialized, obscure, or dependent on precise factual details that should be verified. Do not claim this proves the model was not trained on the topic.

`web_search: required` always requests the web capability, unless system policy disables external access. If disabled by policy, return a clear unavailable/blocked result.

`web_search: disabled` forbids external search. The answer must disclose when facts are not current or cannot be verified.

`web_search: auto` applies the rules above. A stable, common conceptual explanation may use local knowledge without search.

### No search capability

If policy requires search but no approved provider is configured, do not silently fall back to local generation as if verified. Return an explicit result such as “I can’t verify this with web sources because web research is unavailable.” The system may offer a clearly labelled general answer only if policy permits and the user can distinguish it from a verified answer.

## Request and evidence flow

1. The planner receives the full request, request date/time, `web_search` policy, and service catalog.
2. The planner selects a web research service when policy requires it and includes the task in its plan.
3. The orchestrator dispatches the plan. It does not make its own keyword/cutoff decision.
4. The web research service returns an answer plus structured sources, publication dates when available, retrieval time, provider/model, and search status.
5. The response generator or report author uses sourced evidence and preserves citations.
6. If search fails or produces no relevant sources, the system reports that limitation instead of presenting an unsupported answer as verified.

For the proposed Gemini Google Search grounding provider, the generated text and grounding metadata come from Gemini. Clearly identify that provider and do not say the local Ollama model performed the search. Preserve and display Google Search Suggestions when returned and required by Google's terms.

## Response labels

Keep answer text separate from verification status. Add structured provenance/status fields such as:

- `knowledge_basis`: `local_model`, `web_grounded`, `mixed`, or `none`
- `web_search_status`: `not_needed`, `completed`, `unavailable`, `failed`, or `disabled`
- `model_id` and verified `knowledge_as_of` value or `unknown`
- `sources`: structured source references with URL/title/date where available
- `retrieved_at`
- `verification_note` for unresolved limitations

Do not display “verified,” “current,” or “Google searched” unless actual evidence supports the label.

## Implementation requirements

1. Add a model metadata configuration source; do not hard-code one global cutoff for all models.
2. Pass the configured metadata and web-search policy to planner context.
3. Add explicit planning instructions for mandatory search conditions.
4. Register web research as a capability only when its provider is configured and usable.
5. Ensure the orchestrator executes the plan without reclassifying query wording.
6. Preserve provider provenance and citations through the worker, orchestrator, controller, and UI.
7. Add bounded timeouts and error handling. Do not invent sources or use mock-success fallback.
8. Keep private Knowledge Base content out of Google requests unless an explicit policy and user-facing disclosure allow it.
9. Make provider failures visible while preserving normal offline/local chat operation.

## Acceptance criteria

- A query asking for a fact after a model's verified cutoff selects web research.
- A current-events or changing-facts request selects web research even if the model reports high confidence.
- Unknown cutoff plus a time-sensitive request selects web research.
- A stable conceptual question can use local knowledge under `auto`.
- `disabled` does not call any external provider.
- A required but unavailable provider produces a truthful unavailable state and no fake citation.
- A model's self-reported confidence never overrides a mandatory-search condition.
- The UI distinguishes local knowledge from source-grounded answers.

## Completion report

Report the model metadata source, exact cutoff values or unknown status, the search decision rules, provider setup, response provenance fields, privacy behavior, and verification results.
