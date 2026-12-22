# Research and Web Search Planner Classification

## Objective

Make the Planner reliably decide when an answer can use general knowledge and when it needs public web evidence. Research writes the answer in either case. Web search supplies evidence when needed.

## Current behavior

In `nodes/orchestrator/planner.py`, the prompt describes the distinction and the model returns `web_search_required`. The validator can append research after a search-only plan. Simulated tests showed that a plan can still succeed without a search step when the model marks search required or the policy is `required`.

## Implementation instructions

### 1. Define classification clearly

Update `_build_planner_prompt` with examples and these rules.

- Use research alone for stable explanations, definitions, general knowledge, and evergreen reports.
- Use web search followed by research for current facts, recent events, changing prices or schedules, latest versions, explicit web searches, or requests for external citations.
- Treat report versus conversation as a separate decision. A report can use either route.
- A topic name or the word “research” alone does not require public search.
- Respect conversation context for follow-ups. Search when the follow-up needs fresh public evidence.
- Keep indexed-document questions on the RAG route when available. For mixed requests, search only public terms and keep private document content out of search queries.

### 2. Enforce the plan

In `create_plan`, after parsing and before constructing the final Plan, check the effective policy and selected steps.

- With `disabled`, prohibit web search. Surface a limitation if the question needs current verification.
- With `required`, require a configured search service and a search step even if the model returns false.
- With `auto`, require a search step when the model returns true. Add a validated search step or retry planning once when it is missing. If recovery fails, return a clear error.
- When research needs search evidence, ensure its dependency list includes the search step. Preserve DAG validation.
- Keep search evidence-only. Allow a search-only plan when the user explicitly requests raw links and the service supports that output.
- Preserve diagnostics showing the decision, reason, selected services, and any validation overrides. Do not claim verification when search fails.

### 3. Test

Add deterministic tests using a stubbed LLM for these cases.

| Request | Policy | Expected plan |
| --- | --- | --- |
| Explain photosynthesis | auto | research |
| Write a report on photosynthesis | auto | research, report mode |
| What is the current inflation rate? | auto | web_search then research |
| Write a report on recent inflation | auto | web_search then research, report mode |
| Find current sources on a topic | auto | web_search and research, unless raw links only |
| Explain a stable concept | required | web_search then research |
| Current facts, search unavailable | required | clear error |
| General explanation | disabled | research only |

Also test a model returning search required without a search step, a missing dependency, and a model selecting an unavailable service. Verify the orchestrator forwards search evidence and citations to research. Add a separate live-model evaluation set with paraphrases and follow-ups, record classification results, and inspect failures before claiming routing accuracy.

## Scope

Keep existing coding and RAG routing behavior intact. Preserve the current API contracts and unrelated changes. Update relevant documentation with the final behavior.
