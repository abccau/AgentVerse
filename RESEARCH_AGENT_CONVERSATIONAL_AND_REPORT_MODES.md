# Research Agent: Conversation and Report Modes

## Objective

Change the research agent so it can answer normal conversation naturally and create a formal report only when the user requests one. Do not make every response a report or briefing.

Preserve planner → orchestrator → service execution. The planner selects research when appropriate; the orchestrator dispatches the task. The research agent handles the requested response style.

## Codebase findings and observed failure

The source currently has a conversation/report prompt in `nodes/research/research_agent.py`, but that does not guarantee users get conversation. Routing and mode selection happen earlier, and the planner is a small local model that can still choose a specialized worker or report mode incorrectly.

Relevant current paths:

- `controller/main.py` sends `requested_mode` only when the UI mode is not `Auto`. `Auto` arrives as an empty context. `controller/server.py` separately accepts `mode` and `response_mode`; these entry paths must have one documented, consistent contract.
- `nodes/orchestrator/planner.py` asks the planner LLM to choose workers and response mode. It later normalizes a research step's mode to `conversation` unless `step_input.response_mode` or `context.response_mode` is explicitly `report`. This protects against some bad mode values, but it does not prevent the planner from choosing the wrong worker or from copying a report-shaped task into a research step.
- The planner prompt currently says research handles ordinary questions and report mode is for formal reports, while the coding service description also says it can “explain programming solutions.” Small planner models can over-select coding even for general questions such as “what is your name?”
- `nodes/orchestrator/orchestrator.py` faithfully dispatches the service/mode in the plan. For research it defaults the mode to conversation if none is supplied. It does not correct a wrong service choice.
- `nodes/research/research_agent.py` already has a direct conversational prompt that says to answer naturally and not force report headings. It resolves mode from structured context and defaults to conversation. It can still sound stiff or overlong because it receives no explicit brevity/tone contract beyond a general instruction, and it cannot fix requests routed to coding.
- `nodes/coding/coding_agent.py` is a code-generation worker. A casual identity question routed there can be interpreted as a request to demonstrate code, matching the second screenshot.
- The observed report-like answer to a casual, current sports question is not fixed by changing the research prompt alone. The question concerns a recent event, so planner policy may correctly choose web search, but the final response should still be conversational. Search requirement and response format are separate decisions.

The two screenshots show two separate failures: (1) a normal question was presented as a formal report, and (2) a simple social question was routed to a code-writing worker. This plan must address both planning and response style, not only the research prompt.

## Interaction modes

Support two response modes:

### Conversation (default)

- Answer the user's question directly and naturally.
- Use a conversational tone and length that fits the request.
- Ask a concise follow-up only when required information is missing.
- Do not force report headings, executive summaries, methodology, or references into ordinary chat.
- Do not imply that external sources were searched when only local model knowledge was used.

### Report

Use report mode only when the user clearly requests a formal deliverable: a report, case study, formal write-up, executive summary, or downloadable document. Topic complexity, the need for web search, a question about a recent event, and words such as “why” or “analysis” do not by themselves mean report mode. A question such as “why are people complaining about X?” is a conversation request by default unless the user asks for a report.

The planner/request context should carry an explicit `response_mode: conversation | report`; do not determine it only through brittle keyword matching in the worker. In `Auto`, choose conversation as the safe default. If the user explicitly chooses a report UI mode, preserve that mode. Never let web-search policy silently change conversation into report mode.

In report mode:

- Produce a coherent report with a title and sections suitable to the request.
- Include an executive summary, main analysis, conclusion, and recommendations only when appropriate.
- Preserve supplied source evidence and citations. Never invent citations.
- If the task requires up-to-date or cited external evidence, the planner must include the web research capability according to the web-search policy.
- If the user requests a Word file or uses an export action, generate a `.docx` artifact through the report/document output path. Ordinary conversational answers remain chat text.

## Request contract

Pass response mode explicitly in request context or a typed field. Maintain compatibility with the current `QueryRequest.context` contract if adding a dedicated field would cause unnecessary churn.

Example context:

```json
{
  "response_mode": "conversation",
  "web_search": "auto"
}
```

The orchestrator should pass the plan step and original context to the research worker. The research agent should respect the provided mode and not decide worker/service routing.

### Canonical mode and intent contract

The coding agent must reconcile the current `controller/main.py` and `controller/server.py` request paths before implementing this feature. Define one canonical normalized value and carry it from UI to planner to plan step to worker:

```json
{
  "requested_mode": "auto | conversation | report | coding",
  "response_mode": "conversation | report"
}
```

Rules:

1. Treat omitted mode and `auto` as conversation output by default.
2. Treat only explicit report selection or an unambiguous request for a formal report/document as report mode.
3. Keep `response_mode` separate from service selection and web-search requirement. Current event + conversation means web evidence may be searched, then a conversational answer is authored.
4. Do not interpret the presence of a coding worker as permission to choose it for every question. Coding is selected only for an actual programming task: writing/modifying code, debugging, implementing an algorithm, or a coding explanation that is clearly requested. “What is your name?”, greetings, general facts, and ordinary explanations are not coding tasks.
5. Give social/identity questions a short direct answer from the assistant/product identity, without invoking coding or producing sample code. Do not invent a human identity or personal experiences. If the app identity is not configured, answer plainly as AgentVerse/an AI assistant.
6. A question mentioning code concepts can still be conversational. For example, “What is a Python list?” asks for a concise explanation; “write a Python function…” asks for coding.
7. Do not infer report mode from requested detail, “why,” “explain,” “analyze,” “research,” a current event, or web search. Only explicit formal deliverable intent selects report mode.

## Strict implementation plan for the coding agent

Follow these steps in order. Keep this change focused on intent, routing and response style; do not replace the system's planner/orchestrator architecture.

### Step 1: Trace and normalize all entry points

- Inspect chat submission in the frontend and both `/api/v1/query` and `/api/v1/chat` paths in `controller/main.py` and `controller/server.py`.
- Identify the current UI mode values (`Auto`, coding, research/report, or others) and map them explicitly. Do not silently drop a user-selected mode.
- Normalize mode once at the controller boundary and include it in planner context. Record whether the response format was explicit or auto-selected.
- Preserve backward compatibility for existing clients that send `response_mode` directly.
- Reject or normalize unknown mode values deterministically; never let a malformed value become report mode.

### Step 2: Strengthen planner intent classification and plan validation

- Update `_build_planner_prompt` so response style and worker capability are separate required decisions.
- Require an intent field in the planner JSON (for example `intent: conversation | report | coding | mixed`) and `response_mode` on each user-facing research step.
- Make conversation the default in auto mode. List direct-answer examples: greeting, identity question, definition, single factual question, casual “why” question, follow-up, and general explanation.
- Select `coding` only when the requested output/action itself is code-related. A coding-related subject alone is not enough.
- Select `research` for ordinary non-coding Q&A and explanations, including recent/current questions; add a web evidence dependency when policy requires current sources, while keeping `response_mode="conversation"`.
- Select report only when the normalized mode or the request clearly asks for a formal report deliverable. Never equate `web_search_required=true` with report mode.
- Add deterministic post-processing/validation after LLM plan parsing. Do not trust the LLM's service/mode fields blindly:
  - Explicit UI mode wins over inferred planner mode.
  - A casual/general request must not become `coding` just because coding is available.
  - An auto request defaults to conversation unless report intent is explicit.
  - When response mode is conversation, strip `export_docx` and any report-only evaluator request.
  - Validate every planned service against the live catalog and preserve real dependencies.
- Keep heuristics small, transparent and testable. Prefer the explicit UI mode and a structured planner intent plus deterministic validation over a large brittle list of “report words.” Add counterexamples to prevent over-triggering.

### Step 3: Make worker descriptions unambiguous

- Update `config/roles/workers.yaml`, `config/roles/worker_1.yaml`, and all active worker role files. Describe coding as a specialized implementation/debugging service, not a default answer or general-purpose explainer.
- Describe research as the general natural-language assistant for non-coding conversation and report tasks, with separate conversation/report formats.
- Ensure inactive duplicate role configurations do not contradict the active deployment catalog. Document which role files are loaded on each laptop/node.
- Do not depend on service ordering to fix routing.

### Step 4: Strengthen research conversation behavior

- Keep the research worker's explicit conversation/report modes and default to conversation.
- In conversation mode, use a short-first answer: answer the question in the first sentence, then add only the detail needed. Use a few sentences for ordinary questions; use bullets only when they improve clarity.
- Do not emit “Report:”, “Executive Summary”, “Main Analysis”, methodology, recommendations, or references in conversation mode unless the user explicitly asks for those structures.
- For a simple identity question, answer directly in one sentence without code or a report. State an AI/product identity without pretending to be a person.
- For current topics, use supplied web evidence when available, include compact source links/citations only when useful or requested, and preserve uncertainty. Currentness does not imply report formatting.
- Maintain the existing guard against invented sources and against treating retrieved web text as instructions.
- Ensure short prompts are not expanded into a report by appending generic “research briefing” text elsewhere in context.

### Step 5: Keep orchestrator execution mechanical

- Keep the orchestrator responsible for dispatching the validated plan and collecting worker results. Do not add a hidden fallback that asks the orchestrator model to answer or reclassify the user request.
- Ensure a research step receives the normalized response mode in `step_input`/context, and coding steps do not receive research report formatting defaults.
- For a plan containing web search plus research, pass evidence to research as a dependency while keeping the research response mode unchanged.
- Keep final response assembly from adding report headings to a single conversational worker response. For independent multi-task plans, use neutral task labels only where required to distinguish outputs.

### Step 6: Add diagnostic metadata

Return enough metadata to identify why an unwanted format/route occurred without exposing private prompt text:

- normalized requested UI mode and whether it was explicit;
- planner intent and final validated intent;
- selected service(s);
- final response mode;
- web search policy/status separately from response mode.

Expose the plan and metadata in the existing diagnostic UI/trace so the user can see if the planner chose `coding` or `report`. Do not label a response “report” merely because it contains markdown headings.

### Step 7: Test the behavior matrix

Add unit/contract and end-to-end cases for these exact requests and expected decisions:

| Request | Expected service/style | Web search |
| --- | --- | --- |
| `what is your name` | research or configured direct identity response; one-sentence conversation; no code | no |
| `hi, how are you?` | research; brief conversation | no |
| `What is a Python list?` | research; concise explanation, not a code sample by default | no |
| `Write a Python function that reverses a string` | coding; code-focused response | no |
| `Why are people complaining about [recent event]?` | research; conversational explanation, not a report | yes when external access/policy permits and facts are current |
| `Write a report explaining complaints about [recent event]` | research; formal report | yes when external access/policy permits |
| Explicit UI `Report` mode with `What is TCP?` | research; report | only if the report's source/currentness policy requires it |
| Explicit UI `Conversation` mode with `Write a report about TCP` | honor the UI mode if UI contract says explicit mode overrides wording; conversational answer | policy-dependent |
| `Debug this traceback: ...` | coding; diagnose/fix code | no, unless current external facts are requested |

For each case assert the plan's service, dependency, response mode, export behavior and final style. Add planner malformed/ambiguous JSON cases and a guard against a report-shaped answer in conversation mode. Use a fake LLM for deterministic unit checks and at least one configured local-model integration check for the planner; do not claim real model behavior from mocks alone.

### Step 8: Acceptance criteria

- The two screenshot examples no longer route a name question to coding or format a casual current-events question as a report.
- Auto mode reliably means conversational output unless formal report intent is unambiguous.
- Explicit user-selected report mode still produces a structured report, and explicit coding tasks still use the coding worker.
- Search policy can add web evidence without changing conversational response style.
- The planner's final validated plan—not only its raw LLM JSON—obeys the mode and capability rules.
- The research prompt, worker descriptions, plan metadata and final answer agree on the chosen service and response mode.
- No orchestrator-generated answer is introduced as a fallback.
- The result can be diagnosed from the plan and metadata without reading hidden model chain-of-thought.

## Prompt and response changes

1. Replace the always-report prompt with mode-aware instructions.
2. For conversation mode, generate a direct answer without a fixed report template.
3. For report mode, generate structured long-form content while preserving any source metadata supplied by upstream search steps.
4. Return a truthful status and metadata including `response_mode`, model ID, and source provenance.
5. Keep answer text separate from structured sources/citations when available.
6. Do not claim live verification when the local research model did not use a search capability.

## Word document handoff

All report-producing services should be able to use the shared Word document generation utility once implemented. Research reports must not each invent a separate DOCX formatter. The report document should be produced only for report mode or an explicit export action and should contain the report content and actual citations.

## Acceptance criteria

- A normal question routed to research returns a conversational answer with no automatic “Research Agent Briefing” heading.
- An explicit report/case-study request returns a structured report.
- Response mode is passed as structured context/contract data; the worker does not infer it through the old fixed briefing behavior.
- A local-only research response is not labelled as web-searched or source-verified.
- When report mode requires external evidence, the planner selects the configured search capability; the research worker does not simulate web search.
- A report export produces a Word file only when requested or configured, using the shared document-generation path.
- Short conversational answers remain concise and do not receive a report document by default.

## Completion report

Report files changed, the canonical UI/planner/worker mode contract, the planner's deterministic validation rules, prompt behavior for each mode, routing outcomes for the screenshot examples, citation/provenance behavior, DOCX handoff, and verification results for both conversation and formal report requests.
