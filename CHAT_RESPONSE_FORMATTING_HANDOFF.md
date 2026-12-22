# ChatGPT-style Research Response Formatting

## Objective

Make AgentVerse chat responses readable and well structured like ChatGPT. Research writes the final response. Web Search supplies structured evidence. The dashboard renders the final response as formatted Markdown.

## Current findings

- `nodes/research/research_agent.py` has conversation and report prompts, but limited guidance for Markdown structure.
- `nodes/web_search/agent.py` returns evidence and citation metadata with an empty answer by design.
- The compiled chat bundle appears to render message content as text with preserved whitespace. Confirm this in the running dashboard.
- Knowledge Base answers are also displayed as text in `frontend/knowledge_base.js`, with separate citation cards.

## Implementation

### 1. Research output

Update `build_research_prompt` in `nodes/research/research_agent.py`.

- Lead with a direct answer.
- Use short paragraphs, descriptive headings and lists when helpful.
- Use Markdown tables for comparisons and fenced code blocks for code examples.
- Keep simple answers brief. Avoid mandatory headings or repeated source sections.
- Preserve formal report structure and existing DOCX export behavior.
- When web evidence is supplied, cite only actual supplied sources. Express uncertainty where evidence is incomplete.

### 2. Web Search output

Keep the web search agent evidence-only. Preserve titles, URLs, snippets, retrieval timestamps and citation identifiers through orchestration. Research should author the final answer using that evidence. Show a clear limitation when search fails.

### 3. Dashboard rendering

Inspect the chat message component represented by `frontend/assets/index-DPDxsEit.js`. Locate the original frontend source or build workflow if available. Implement a Markdown renderer supporting paragraphs, headings, ordered and unordered lists, emphasis, tables, fenced code blocks and links. Render model text using a maintained Markdown component with raw HTML disabled.

Provide readable typography, responsive tables, horizontally scrollable code blocks, language labels and copy buttons. Keep user messages and execution traces distinct from assistant content. Avoid editing generated bundles by hand when source and a build pipeline are available. If source is unavailable, document the chosen integration approach.

### 4. Citations

Use stable numbered references mapped to the actual structured citations. Render inline references as links to their corresponding sources and show source titles in a compact list. Handle missing citations gracefully and never fabricate URLs. Keep document citations distinguishable from public web links.

### 5. Knowledge Base

Apply consistent Markdown rendering to the Knowledge Base answer where practical. Preserve document citation cards, page and section labels, and the insufficient-context message.

## Verification

Test the rendered dashboard with these cases.

| Case | Expected result |
| --- | --- |
| Simple definition | Short readable paragraph |
| Detailed explanation | Headings and lists where useful |
| Comparison | Responsive Markdown table |
| Code example | Fenced code block with copy action |
| Current information | Research answer with linked retrieved citations |
| Search unavailable | Clear limitation without invented sources |
| Formal report | Structured report and working DOCX export |
| Knowledge Base query | Formatted answer and document citation cards |

Add automated rendering tests using representative Markdown and citation fixtures. Check desktop and narrow layouts in the browser. Verify conversation history still renders correctly after reload.

## Scope

Preserve existing API contracts, planning behavior and unrelated changes. Record any limitations of the available frontend source or build process.
