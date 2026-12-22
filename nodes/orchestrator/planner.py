import json
import re
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from common.llm import generate
from common.model_metadata import (
    find_web_search_service,
    load_model_metadata,
    load_web_search_config,
    resolve_web_search_policy,
)
from common.mode_contract import (
    VALID_INTENTS,
    is_actionable_coding_request,
    is_conceptual_question_only,
    is_explicit_report_request,
    is_social_or_identity_query,
    normalize_request_modes,
)
from common.registry import get_agent_config, get_service_catalog
from common.schemas import Plan, PlannerRequest, PlannerResponse, PlanStep, ServiceInfo
from conversation_memory.integration import extract_memory_fields, format_history_for_router, needs_rag_query_rewrite

GenerateFn = Callable[..., Awaitable[str]]


def _extract_json_object(raw_text: str) -> dict:
    """Extracts a single JSON object from raw LLM output (stripping think tags / code fences)."""
    if not raw_text or not raw_text.strip():
        raise ValueError("Planner model returned an empty response.")

    cleaned = raw_text.strip()
    # Strip <think>...</think> blocks produced by reasoning models (e.g. qwen3)
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL | re.IGNORECASE).strip()

    # Strip ```json ... ``` or ``` ... ``` fences if present
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    # Direct parse first
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        # Fallback: locate outermost JSON object braces
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ValueError(f"Planner response did not contain valid JSON: {raw_text[:200]}")
        parsed = json.loads(cleaned[start : end + 1])

    if not isinstance(parsed, dict):
        raise ValueError("Planner JSON output must be an object.")
    return parsed


def _build_service_metadata_summary(catalog: List[ServiceInfo]) -> str:
    lines: List[str] = []
    for svc in catalog:
        agent_entry = get_agent_config(svc.id)
        model_id = (agent_entry or {}).get("agent", {}).get("model")
        meta = load_model_metadata(model_id)
        lines.append(
            f"- id: \"{svc.id}\"\n"
            f"  model_id: \"{meta['model_id']}\"\n"
            f"  knowledge_as_of: \"{meta['knowledge_as_of']}\"\n"
            f"  description: {svc.description}"
        )
    return "\n".join(lines)


def _build_planner_prompt(
    request: PlannerRequest,
    catalog: List[ServiceInfo],
    *,
    web_search_policy: str = "auto",
    web_search_service: Optional[str] = None,
    requested_mode: str = "auto",
    response_mode: str = "conversation",
    response_mode_source: str = "auto",
    request_date: Optional[str] = None,
) -> str:
    catalog_text = _build_service_metadata_summary(catalog)
    # Strip bulky memory arrays from USER CONTEXT JSON and render them as a compact block instead
    raw_ctx = dict(request.context or {})
    raw_ctx.pop("history", None)
    raw_ctx.pop("conversation_summary", None)
    context_json = json.dumps(raw_ctx, ensure_ascii=False)
    memory_block = format_history_for_router(request.context)
    memory_section = f"\n\n{memory_block}" if memory_block else ""
    now_iso = request_date or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    ws_available_text = (
        f"YES (service id: \"{web_search_service}\")"
        if web_search_service
        else "NO (no approved web search provider is configured)"
    )

    return (
        "You are the Planner for a distributed multi-agent system.\n"
        "Your ONLY job is to understand the user's request and produce a structured execution plan "
        "using ONLY the available services listed below.\n\n"
        f"CURRENT REQUEST DATE (UTC): {now_iso}\n"
        f"REQUESTED MODE: {requested_mode}\n"
        f"NORMALIZED RESPONSE MODE: {response_mode} (source: {response_mode_source})\n"
        f"WEB SEARCH POLICY: {web_search_policy}\n"
        f"WEB SEARCH SERVICE AVAILABLE: {ws_available_text}\n\n"
        "AVAILABLE SERVICES:\n"
        f"{catalog_text}\n\n"
        "THREE SEPARATE DECISIONS (do NOT conflate them):\n"
        "A. INTENT & SERVICE SELECTION:\n"
        "   - \"conversation\": greetings ('hi, how are you?'), identity ('what is your name?'), "
        "definitions, single factual questions, casual 'why' questions, follow-ups, and conceptual "
        "explanations (including 'What is a Python list?'). Route to \"research\".\n"
        "   - \"coding\": ONLY actual programming tasks — writing, modifying, implementing, or debugging "
        "code, algorithms, scripts, or tracebacks (e.g., 'Write a Python function...', 'Debug this traceback...'). "
        "A coding-related topic word alone is NOT enough. Route to \"coding\".\n"
        "   - \"report\": ONLY when the user explicitly requests a formal report, case study, "
        "executive summary, formal write-up, or downloadable document (OR when RESPONSE MODE source is 'explicit' and 'report'). "
        "Route to \"research\".\n"
        "   - \"mixed\": when distinct tasks require multiple specialist services (e.g., coding + research).\n"
        "B. RESPONSE MODE (for \"research\" steps ONLY):\n"
        "   - Default is \"conversation\" in auto mode.\n"
        "   - Use \"report\" ONLY for explicit formal report/case-study/document deliverables or explicit UI Report mode.\n"
        "   - NEVER infer \"report\" from 'why', 'explain', 'analyze', 'research', topic complexity, "
        "recent events, or \"web_search_required\": true.\n"
        "   - If RESPONSE MODE source is 'explicit', ALWAYS obey the normalized response mode above.\n"
        "C. WEB SEARCH POLICY (separate from response_mode!):\n"
        "   Research writes the answer in either case; web_search supplies public evidence when needed.\n"
        "   - Use research alone (\"web_search_required\": false) for stable explanations, definitions, "
        "general knowledge, evergreen reports, greetings, identity questions, and pure coding tasks.\n"
        "   - Use web_search followed by research (\"web_search_required\": true) under policy 'auto' or 'required' when:\n"
        "     a) User explicitly asks to search the web, find current sources, or verify claims.\n"
        "     b) Request depends on current/recent facts, changing prices or schedules, office holders, laws, "
        "latest versions, or recent events.\n"
        "     c) Request asks about events dated after the service model's verified knowledge_as_of date, "
        "or model knowledge_as_of is \"unknown\" AND the fact is time-sensitive.\n"
        "     d) User explicitly asks for external citations/sources or a current-state/recent-data report.\n"
        "   - A topic name or the word \"research\" alone does NOT require public search.\n"
        "   - Treat report vs conversation as a separate decision: a report can use either route.\n"
        "   - For follow-ups, use conversation context: search when the follow-up needs fresh public evidence, "
        "and include resolved entities in the web_search task.\n"
        "   - Keep indexed-document questions on \"rag\" when available. For mixed requests (rag + web_search), "
        "put ONLY minimal public search terms in the web_search task — never private document content.\n"
        "   - Examples:\n"
        "     * \"Explain photosynthesis\" (auto) -> web_search_required=false, [research (conversation)]\n"
        "     * \"Write a report on photosynthesis\" (auto) -> web_search_required=false, [research (report)]\n"
        "     * \"What is the current inflation rate?\" (auto) -> web_search_required=true, [web_search -> research (conversation)]\n"
        "     * \"Write a report on recent inflation\" (auto) -> web_search_required=true, [web_search -> research (report)]\n"
        "     * \"Find current sources on quantum computing\" (auto) -> web_search_required=true, [web_search -> research (conversation)]\n"
        "     * \"What does our uploaded leave policy PDF say?\" (auto, rag available) -> web_search_required=false, [rag]\n"
        "     * Follow-up \"What about today's rate?\" (auto) -> web_search_required=true, [web_search -> research (conversation)]\n"
        "     * Follow-up \"Summarize that definition simply\" (auto) -> web_search_required=false, [research (conversation)]\n\n"
        "PLANNING RULES:\n"
        "1. Select services strictly from AVAILABLE SERVICES based on their declared descriptions.\n"
        "2. Never invent a service ID or assume capabilities not stated in a service's description.\n"
        "3. Do not add tasks the user did not ask for. Leave depends_on as [] for independent tasks.\n"
        "4. Every step MUST have a UNIQUE sequential \"id\" such as \"s1\", \"s2\", \"s3\". NEVER use the service name as step id.\n"
        "5. On every \"research\" step, set \"input.response_mode\" to \"conversation\" or \"report\". "
        "Set \"input.export_docx\": true ONLY when explicitly asked for Word/.docx AND response_mode is \"report\".\n"
        "   Do NOT put \"response_mode\" on \"coding\" steps.\n"
        "6. If WEB SEARCH POLICY is \"disabled\", NEVER select a web search service.\n"
        "7. If web_search_required is true AND WEB SEARCH SERVICE AVAILABLE is YES:\n"
        "   - \"web_search\" returns evidence ONLY (no prose answer or report).\n"
        "   - Plan \"web_search\" first, then \"research\" with depends_on pointing to that search step, "
        "keeping research's response_mode=\"conversation\" unless a formal report was requested.\n"
        "   - Only omit \"research\" when the user explicitly requests raw search links/URLs only.\n"
        "8. If web_search_required is true AND WEB SEARCH SERVICE AVAILABLE is NO, still return "
        "\"web_search_required\": true and a clear \"web_search_reason\".\n"
        "9. If a non-search capability is unavailable, return {\"error\": \"<clear explanation>\"}.\n"
        "10. Do NOT execute tasks or write the final answer.\n\n"
        "OUTPUT FORMAT (strict JSON object, no prose):\n"
        "{\n"
        '  "objective": "<short description of the requested outcome>",\n'
        '  "intent": "conversation | report | coding | mixed",\n'
        '  "web_search_required": false,\n'
        '  "web_search_reason": "<brief reason if true, else empty string>",\n'
        '  "steps": [\n'
        "    {\n"
        '      "id": "s1",\n'
        '      "service": "<exact service id from AVAILABLE SERVICES>",\n'
        '      "task": "<instruction scoped to that service>",\n'
        '      "depends_on": [],\n'
        '      "input": {"query": "<relevant request context>", "response_mode": "conversation or report"}\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        f"REQUEST ID: {request.request_id}\n"
        f"USER CONTEXT: {context_json}{memory_section}\n"
        f"USER REQUEST: {request.query}\n\n"
        "JSON PLAN:"
    )


_RAW_LINKS_ONLY_RE = re.compile(
    r"\b(?:"
    r"(?:just|only|raw)\s+(?:give\s+(?:me\s+)?|return\s+|show\s+|list\s+)?(?:the\s+)?(?:raw\s+)?(?:web\s+|search\s+)?(?:links|urls)"
    r"|(?:links|urls)\s+only"
    r"|no\s+(?:summary|answer|prose|explanation)\s*,?\s*(?:just\s+|only\s+)?(?:links|urls)"
    r")\b",
    re.I,
)


def _is_raw_links_only_request(query: str) -> bool:
    """True only when the user explicitly asks for raw search links/URLs without prose."""
    return bool(_RAW_LINKS_ONLY_RE.search(query or ""))


def _next_step_id(existing_ids: set[str]) -> str:
    n = len(existing_ids) + 1
    while f"s{n}" in existing_ids:
        n += 1
    return f"s{n}"


def _build_search_step(
    *,
    existing_ids: set[str],
    ws_service: str,
    query: str,
    effective_policy: str,
) -> PlanStep:
    """Creates a minimal, evidence-only search step."""
    clean_q = (query or "").strip()
    return PlanStep(
        id=_next_step_id(existing_ids),
        service=ws_service,
        task=clean_q,
        depends_on=[],
        input={"query": clean_q, "web_search": effective_policy},
    )


def _ensure_research_depends_on_search(
    steps: List[PlanStep],
    ws_step_ids: List[str],
) -> tuple[List[PlanStep], bool]:
    """Ensures every research step depends on the plan's web search step(s)."""
    if not ws_step_ids:
        return steps, False
    ws_id_set = set(ws_step_ids)
    updated: List[PlanStep] = []
    changed = False
    for step in steps:
        if step.service == "research":
            missing = [wid for wid in ws_step_ids if wid not in step.depends_on and wid != step.id]
            # Avoid introducing a direct self-loop or reversing a ws_step that depends on this research step
            if missing and not any(ws_s.id in ws_id_set and step.id in ws_s.depends_on for ws_s in steps):
                updated.append(step.model_copy(update={"depends_on": list(step.depends_on) + missing}))
                changed = True
                continue
        updated.append(step)
    return updated, changed


def _normalize_unreferenced_duplicate_ids(steps: List[PlanStep]) -> List[PlanStep]:
    """
    Small local models (e.g. qwen3:1.7b) sometimes copy the service name into step.id
    for multiple independent steps (e.g. two steps both named "research").
    When duplicate or blank IDs are NOT referenced by any step's depends_on, assign
    deterministic sequential IDs ("s1", "s2", ...). If any duplicate ID IS referenced
    in depends_on, leave it untouched so Plan validation rejects the ambiguity.
    """
    counts: dict[str, int] = {}
    for s in steps:
        counts[s.id] = counts.get(s.id, 0) + 1

    has_issue = any(c > 1 or not sid for sid, c in counts.items())
    if not has_issue:
        return steps

    referenced = {dep for s in steps for dep in s.depends_on}
    for sid, c in counts.items():
        if c > 1 and sid in referenced:
            return steps  # Ambiguous dependency target — fail strictly in Plan.validate_dag()

    used: set[str] = set()
    id_map: dict[str, str] = {}
    normalized: List[PlanStep] = []

    for idx, step in enumerate(steps, start=1):
        old_id = step.id
        if old_id and counts[old_id] == 1 and old_id not in used:
            new_id = old_id
        else:
            candidate_num = idx
            while f"s{candidate_num}" in used or counts.get(f"s{candidate_num}", 0) == 1:
                candidate_num += 1
            new_id = f"s{candidate_num}"
        used.add(new_id)
        if old_id and counts[old_id] == 1:
            id_map[old_id] = new_id
        normalized.append(step.model_copy(update={"id": new_id}))

    return [
        s.model_copy(update={"depends_on": [id_map.get(dep, dep) for dep in s.depends_on]})
        for s in normalized
    ]


async def create_plan(
    request: PlannerRequest,
    catalog: Optional[List[ServiceInfo]] = None,
    llm_generate: Optional[GenerateFn] = None,
    model: Optional[str] = None,
    web_search_policy: Optional[str] = None,
    external_access_enabled: Optional[bool] = None,
) -> PlannerResponse:
    """Produces a validated structured execution plan obeying web-search policy."""
    available_services = catalog if catalog is not None else get_service_catalog()
    if not available_services:
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error="No selectable services are registered in the service catalog.",
            available_services=[],
        )

    if not request.query or not request.query.strip():
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error="Request query cannot be empty.",
            available_services=available_services,
        )

    ws_cfg = load_web_search_config()
    mode_norm = normalize_request_modes(context=request.context)
    effective_policy = resolve_web_search_policy(
        web_search_policy or (request.context or {}).get("web_search")
    )
    ext_enabled = (
        ws_cfg["external_access_enabled"]
        if external_access_enabled is None
        else bool(external_access_enabled)
    )
    ws_service = (
        find_web_search_service(available_services, ws_cfg["provider_service"])
        if ext_enabled
        else None
    )

    if effective_policy == "required":
        if not ext_enabled:
            return PlannerResponse(
                request_id=request.request_id,
                node="planner",
                status="error",
                error="External web search is disabled by system policy; this request cannot be verified with web sources.",
                available_services=available_services,
                metadata={
                    "knowledge_basis": "none",
                    "web_search_status": "disabled",
                    "web_search_policy": effective_policy,
                    "verification_note": "System configuration has web_search.external_access_enabled=false.",
                },
            )
        if not ws_service:
            return PlannerResponse(
                request_id=request.request_id,
                node="planner",
                status="error",
                error="I can't verify this with web sources because web research is unavailable.",
                available_services=available_services,
                metadata={
                    "knowledge_basis": "none",
                    "web_search_status": "unavailable",
                    "web_search_policy": effective_policy,
                    "verification_note": "No approved web search provider is registered in the service catalog.",
                },
            )

    if model is None:
        planner_cfg = get_agent_config("planner")
        model = (planner_cfg or {}).get("agent", {}).get("model", "qwen3:8b")

    gen_fn = llm_generate if llm_generate is not None else generate
    prompt = _build_planner_prompt(
        request,
        available_services,
        web_search_policy=effective_policy,
        web_search_service=ws_service if effective_policy != "disabled" else None,
        requested_mode=mode_norm["requested_mode"],
        response_mode=mode_norm["response_mode"],
        response_mode_source=mode_norm["response_mode_source"],
    )

    try:
        raw_output = await gen_fn(
            prompt,
            model=model,
            json_mode=True,
            raise_on_error=True,
        )
    except Exception as e:
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error=f"Planner LLM call failed: {e}",
            available_services=available_services,
            metadata={"model": model},
        )

    if raw_output.strip().startswith("[MOCK LLM]"):
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error="Planner LLM is unavailable (mock response received).",
            available_services=available_services,
            metadata={"model": model},
        )

    try:
        parsed = _extract_json_object(raw_output)
    except Exception as e:
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error=f"Failed to parse planner output as JSON: {e}",
            available_services=available_services,
            metadata={"model": model},
        )

    raw_intent = str(parsed.get("intent") or "").strip().lower()
    planner_intent = raw_intent if raw_intent in VALID_INTENTS else None
    ws_required = bool(parsed.get("web_search_required", False))
    ws_reason = str(parsed.get("web_search_reason") or "").strip()
    social_query = is_social_or_identity_query(request.query)
    explicit_report_in_query = is_explicit_report_request(request.query)
    actionable_coding = is_actionable_coding_request(request.query)
    conceptual_only = is_conceptual_question_only(request.query)
    mem_history, _, _ = extract_memory_fields(request.context)
    is_followup_turn = bool(mem_history) and needs_rag_query_rewrite(request.query, mem_history)
    validation_overrides: List[str] = []

    if effective_policy == "required":
        if not ws_required:
            ws_required = True
            ws_reason = ws_reason or "External web search is required by request policy."
            validation_overrides.append("forced_web_search_required_by_policy")

    if social_query and ws_required and effective_policy == "auto":
        ws_required = False
        ws_reason = ""
        validation_overrides.append("social_identity_no_web_search")

    web_search_limitation: Optional[str] = None
    if effective_policy == "disabled" and ws_required:
        web_search_limitation = (
            "External web search is disabled by policy; this request may need current external verification "
            "that cannot be performed."
        )
        validation_overrides.append("web_search_blocked_by_disabled_policy")

    if effective_policy == "auto" and ws_required and not ws_service:
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error="I can't verify this with web sources because web research is unavailable.",
            available_services=available_services,
            metadata={
                "model": model,
                "requested_mode": mode_norm["requested_mode"],
                "response_mode_source": mode_norm["response_mode_source"],
                "response_mode": mode_norm["response_mode"],
                "planner_intent": planner_intent,
                "validated_intent": planner_intent,
                "knowledge_basis": "none",
                "web_search_status": "unavailable",
                "web_search_policy": effective_policy,
                "web_search_required": True,
                "web_search_reason": ws_reason or "Request requires current or externally verified facts.",
                "validation_overrides": validation_overrides,
                "verification_note": (
                    "No approved web search provider is configured. "
                    "Retry with web_search='disabled' to allow an unverified local-model answer."
                ),
            },
        )

    if parsed.get("error"):
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error=str(parsed["error"]),
            available_services=available_services,
            metadata={"model": model},
        )

    raw_steps = parsed.get("steps")
    objective = parsed.get("objective")
    if not isinstance(objective, str) or not objective.strip():
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error="Planner output is missing a non-empty 'objective'.",
            available_services=available_services,
            metadata={"model": model},
        )

    if not isinstance(raw_steps, list) or len(raw_steps) == 0:
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error="Planner output must contain at least one step.",
            available_services=available_services,
            metadata={"model": model},
        )

    allowed_services = {svc.id for svc in available_services}
    raw_any_report_step = any(
        isinstance(it, dict)
        and str((it.get("input") or {}).get("response_mode") or "").strip().lower() == "report"
        for it in raw_steps
        if isinstance(it, dict)
    )
    steps: List[PlanStep] = []
    for idx, item in enumerate(raw_steps, start=1):
        if not isinstance(item, dict):
            return PlannerResponse(
                request_id=request.request_id,
                node="planner",
                status="error",
                error=f"Plan step #{idx} must be a JSON object.",
                available_services=available_services,
                metadata={"model": model},
            )
        service_id = str(item.get("service", "")).strip()
        web_service_ids = {s for s in (ws_cfg["provider_service"], "web_search") if s}
        if effective_policy == "disabled" and service_id in web_service_ids:
            return PlannerResponse(
                request_id=request.request_id,
                node="planner",
                status="error",
                error=f"External search service '{service_id}' cannot be selected when web_search='disabled'.",
                available_services=available_services,
                metadata={
                    "model": model,
                    "knowledge_basis": "none",
                    "web_search_status": "disabled",
                    "web_search_policy": effective_policy,
                },
            )
        if service_id not in allowed_services:
            return PlannerResponse(
                request_id=request.request_id,
                node="planner",
                status="error",
                error=(
                    f"Planner selected unregistered or unavailable service '{service_id}'. "
                    f"Allowed services: {sorted(allowed_services)}."
                ),
                available_services=available_services,
                metadata={"model": model},
            )
        step_input = item.get("input")
        if step_input is None:
            step_input = {}
        elif not isinstance(step_input, dict):
            step_input = {"value": step_input}
        else:
            step_input = dict(step_input)

        # Deterministic guard: never route social/identity or standalone conceptual questions to coding
        # when the user did not explicitly choose coding mode (preserve coding follow-ups in active chats).
        if (
            service_id == "coding"
            and "research" in allowed_services
            and mode_norm["requested_mode"] != "coding"
            and (social_query or (conceptual_only and not actionable_coding and not is_followup_turn))
        ):
            service_id = "research"
            validation_overrides.append(
                f"rerouted_coding_to_research:{'social_identity' if social_query else 'conceptual_non_coding'}"
            )

        # Deterministic guard: skip unnecessary web_search on pure social/identity queries in auto mode
        if ws_service and service_id == ws_service and social_query and effective_policy == "auto":
            if len(raw_steps) > 1:
                validation_overrides.append("dropped_web_search_for_social_identity")
                continue
            if "research" in allowed_services:
                service_id = "research"
                validation_overrides.append("rerouted_web_search_to_research:social_identity")

        if service_id == "research":
            raw_step_mode = str(step_input.get("response_mode") or "").strip().lower()
            if mode_norm["response_mode_source"] == "explicit":
                # Explicit UI/API response_mode always wins over LLM output or query wording.
                final_mode = mode_norm["response_mode"]
                if raw_step_mode and raw_step_mode != final_mode:
                    validation_overrides.append(f"explicit_response_mode_override:{raw_step_mode}->{final_mode}")
            else:
                # Auto mode defaults to conversation unless formal report intent is unambiguous.
                if raw_step_mode == "report" and explicit_report_in_query:
                    final_mode = "report"
                elif explicit_report_in_query and not raw_any_report_step:
                    final_mode = "report"
                    validation_overrides.append("explicit_report_deliverable_detected")
                else:
                    if raw_step_mode == "report":
                        validation_overrides.append("auto_downgraded_report_to_conversation")
                    final_mode = "conversation"

            step_input["response_mode"] = final_mode
            if final_mode != "report":
                if step_input.pop("export_docx", None):
                    validation_overrides.append("stripped_export_docx_in_conversation")
            elif mode_norm["export_docx"] or step_input.get("export_docx"):
                step_input["export_docx"] = bool(mode_norm["export_docx"] or step_input.get("export_docx"))
            else:
                step_input.pop("export_docx", None)
            step_input["web_search"] = effective_policy
            step_input["web_search_status"] = (
                "disabled" if effective_policy == "disabled" else "not_needed"
            )
        else:
            # Non-research steps (e.g., coding, web_search) never inherit research report formatting flags
            step_input.pop("response_mode", None)
            step_input.pop("export_docx", None)

        depends_on = item.get("depends_on") or []
        if not isinstance(depends_on, list):
            return PlannerResponse(
                request_id=request.request_id,
                node="planner",
                status="error",
                error=f"Plan step '{item.get('id', idx)}' has non-list 'depends_on'.",
                available_services=available_services,
                metadata={"model": model},
            )

        try:
            steps.append(
                PlanStep(
                    id=str(item.get("id", "")).strip(),
                    service=service_id,
                    task=str(item.get("task", "")).strip(),
                    depends_on=[str(d).strip() for d in depends_on],
                    input=step_input,
                )
            )
        except Exception as e:
            return PlannerResponse(
                request_id=request.request_id,
                node="planner",
                status="error",
                error=f"Invalid plan step #{idx}: {e}",
                available_services=available_services,
                metadata={"model": model},
            )

    steps = _normalize_unreferenced_duplicate_ids(steps)

    # Enforce web_search step presence under 'required' or 'auto' when ws_required=True
    web_service_ids = {s for s in (ws_cfg["provider_service"], "web_search") if s}
    has_ws_step = any(s.service in web_service_ids for s in steps)
    if effective_policy in ("required", "auto") and ws_required and not has_ws_step:
        if not ws_service:
            return PlannerResponse(
                request_id=request.request_id,
                node="planner",
                status="error",
                error="I can't verify this with web sources because web research is unavailable.",
                available_services=available_services,
                metadata={
                    "model": model,
                    "requested_mode": mode_norm["requested_mode"],
                    "response_mode_source": mode_norm["response_mode_source"],
                    "response_mode": mode_norm["response_mode"],
                    "planner_intent": planner_intent,
                    "validated_intent": planner_intent,
                    "knowledge_basis": "none",
                    "web_search_status": "unavailable",
                    "web_search_policy": effective_policy,
                    "web_search_required": True,
                    "web_search_reason": ws_reason or "Request requires current or externally verified facts.",
                    "validation_overrides": validation_overrides,
                    "verification_note": "No approved web search provider is configured.",
                },
            )
        existing_ids = {s.id for s in steps}
        ws_step = _build_search_step(
            existing_ids=existing_ids,
            ws_service=ws_service,
            query=request.query,
            effective_policy=effective_policy,
        )
        steps.insert(0, ws_step)
        has_ws_step = True
        validation_overrides.append(
            "enforced_required_web_search_step"
            if effective_policy == "required"
            else "injected_missing_web_search_step"
        )

    # Ensure every research step depends on the plan's web_search step(s)
    ws_step_ids = [s.id for s in steps if s.service in web_service_ids]
    if ws_step_ids and any(s.service == "research" for s in steps):
        steps, dep_added = _ensure_research_depends_on_search(steps, ws_step_ids)
        if dep_added:
            validation_overrides.append("attached_web_search_dependency")

    # Guard: web_search is strictly evidence-only (answer=""). Never leave a web_search step
    # as the sole deliverable unless the user explicitly requested raw search links/URLs only.
    raw_links_only = _is_raw_links_only_request(request.query)
    if (
        ws_step_ids
        and "research" in allowed_services
        and not any(s.service in ("research", "coding", "rag") for s in steps)
    ):
        if raw_links_only:
            validation_overrides.append("allowed_raw_links_only_web_search")
        else:
            follow_mode = (
                mode_norm["response_mode"]
                if mode_norm["response_mode_source"] == "explicit"
                else ("report" if explicit_report_in_query else "conversation")
            )
            follow_input: Dict[str, Any] = {
                "query": request.query,
                "response_mode": follow_mode,
                "web_search": effective_policy,
                "web_search_status": "not_needed",
            }
            if follow_mode == "report" and mode_norm["export_docx"]:
                follow_input["export_docx"] = True
            existing_ids = {s.id for s in steps}
            steps.append(
                PlanStep(
                    id=_next_step_id(existing_ids),
                    service="research",
                    task=(
                        f"Author a formal report answering: {request.query}"
                        if follow_mode == "report"
                        else f"Answer conversationally using the retrieved web evidence: {request.query}"
                    ),
                    depends_on=list(ws_step_ids),
                    input=follow_input,
                )
            )
            validation_overrides.append("appended_research_after_evidence_only_web_search")

    # Remove dangling dependencies if a web_search step was deterministically dropped for social/identity
    kept_ids = {s.id for s in steps}
    if not steps:
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error="Planner produced no executable steps after validation.",
            available_services=available_services,
            metadata={"model": model},
        )
    steps = [
        s.model_copy(update={"depends_on": [d for d in s.depends_on if d in kept_ids]})
        for s in steps
    ]

    try:
        plan = Plan(
            request_id=request.request_id,
            objective=objective.strip(),
            steps=steps,
        )
    except Exception as e:
        return PlannerResponse(
            request_id=request.request_id,
            node="planner",
            status="error",
            error=f"Invalid execution plan: {e}",
            available_services=available_services,
            metadata={"model": model},
        )

    plan_ws_status = (
        "disabled"
        if effective_policy == "disabled"
        else ("planned" if any(s.service in web_service_ids for s in plan.steps) else "not_needed")
    )
    research_steps = [s for s in plan.steps if s.service == "research"]
    has_coding = any(s.service == "coding" for s in plan.steps)
    has_research = bool(research_steps)
    final_response_mode = (
        "report"
        if any(s.input.get("response_mode") == "report" for s in research_steps)
        else mode_norm["response_mode"]
        if (mode_norm["response_mode_source"] == "explicit" and not has_research)
        else "conversation"
    )
    if has_coding and has_research:
        validated_intent = "mixed"
    elif has_coding:
        validated_intent = "coding"
    elif final_response_mode == "report":
        validated_intent = "report"
    else:
        validated_intent = "conversation"

    response_meta: Dict[str, Any] = {
        "model": model,
        "requested_mode": mode_norm["requested_mode"],
        "response_mode_source": mode_norm["response_mode_source"],
        "response_mode": final_response_mode,
        "planner_intent": planner_intent,
        "validated_intent": validated_intent,
        "selected_services": [s.service for s in plan.steps],
        "validation_overrides": validation_overrides,
        "web_search_policy": effective_policy,
        "web_search_required": ws_required,
        "web_search_reason": ws_reason,
        "web_search_status": plan_ws_status,
    }
    if web_search_limitation:
        response_meta["web_search_limitation"] = web_search_limitation
        response_meta["verification_note"] = web_search_limitation

    return PlannerResponse(
        request_id=request.request_id,
        node="planner",
        status="success",
        plan=plan,
        available_services=available_services,
        metadata=response_meta,
    )


async def handle(request: PlannerRequest) -> PlannerResponse:
    """FastAPI node entrypoint for POST /planner/process."""
    return await create_plan(request)
