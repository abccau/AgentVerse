import asyncio
import inspect
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set
from urllib.parse import urlparse

from common.http_client import call_agent
from common.registry import get_agent_config, get_registry
from conversation_memory.integration import attach_memory_to_step_context
from common.schemas import (
    OrchestratorRequest,
    OrchestratorResponse,
    PlanStep,
    QueryResponse,
    StepExecutionResult,
    TraceEvent,
)
from nodes.evaluator.report_evaluator import evaluate_research_report

AgentCallFn = Callable[..., Awaitable[QueryResponse]]


def _endpoint_origin(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url


def _select_endpoint(service_id: str, registry: Dict[str, List[str]]) -> Optional[str]:
    """Deterministically resolves a registered service ID to an endpoint URL."""
    endpoints = registry.get(service_id)
    if not endpoints:
        return None
    if isinstance(endpoints, list):
        return endpoints[0]
    return endpoints


def _is_nonfatal_no_results(step_result: StepExecutionResult, request: OrchestratorRequest) -> bool:
    """
    Allows dependent `research` steps to proceed with an explicit `web_search_status='failed'`
    caveat when DDGS simply returned zero hits (NO_RESULTS) under non-required policy.
    Hard failures (TIMEOUT, RATE_LIMITED, NOT_CONFIGURED, PROVIDER_ERROR) still fail closed.
    """
    if step_result.service != "web_search":
        return False
    meta = step_result.metadata if isinstance(step_result.metadata, dict) else {}
    if meta.get("error_code") != "NO_RESULTS":
        return False
    req_policy = str((request.context or {}).get("web_search") or "").strip().lower()
    if req_policy == "required":
        return False
    return True


def _combine_step_answers(steps: List[PlanStep], results_by_id: Dict[str, StepExecutionResult]) -> str:
    """Formats step outputs deterministically without extra LLM reclassification or synthesis."""
    ordered = [results_by_id[s.id] for s in steps if s.id in results_by_id]
    if not ordered:
        return "No plan steps were executed."

    if len(ordered) == 1:
        single = ordered[0]
        if single.status == "success":
            return single.answer
        return single.error or single.answer or f"Step '{single.step_id}' ({single.service}) failed."

    non_empty_success = [r for r in ordered if r.status == "success" and (r.answer or "").strip()]
    failed_or_skipped = [r for r in ordered if r.status != "success"]
    if len(non_empty_success) == 1 and not failed_or_skipped:
        return non_empty_success[0].answer

    sections: List[str] = []
    for res in ordered:
        if res.status == "success" and not (res.answer or "").strip():
            # Evidence-only steps (e.g. web_search) contribute citations/metadata rather than prose
            continue
        header = f"### Step {res.step_id} — {res.service} ({res.status.upper()})"
        if res.status == "success":
            sections.append(f"{header}\n\n{res.answer}")
        else:
            detail = res.error or res.answer or "Step did not complete."
            sections.append(f"{header}\n\n{detail}")
    return "\n\n".join(sections)


async def _dispatch_step(
    step: PlanStep,
    request: OrchestratorRequest,
    endpoint: str,
    previous_results: Dict[str, str],
    previous_sources: List[Any],
    previous_citations: List[Dict[str, Any]],
    previous_search_results: List[Dict[str, Any]],
    upstream_web_meta: Dict[str, Any],
    agent_call_fn: AgentCallFn,
    trace_events: List[TraceEvent],
    orchestrator_endpoint: str,
) -> StepExecutionResult:
    """Dispatches a single plan step to its selected service endpoint."""
    step_input = step.input or {}
    req_context = request.context or {}

    if step.service == "research":
        raw_mode = step_input.get("response_mode") or req_context.get("response_mode")
        response_mode = str(raw_mode).strip().lower() if raw_mode else "conversation"
        if response_mode not in ("conversation", "report"):
            response_mode = "conversation"
        export_docx = bool(
            (step_input.get("export_docx") or req_context.get("export_docx"))
            and response_mode == "report"
        )
    else:
        response_mode = None
        export_docx = False

    step_context: Dict[str, Any] = {
        "step_id": step.id,
        "service": step.service,
        "original_query": request.query,
        "step_input": step_input,
        "request_context": req_context,
        "previous_results": previous_results,
    }
    step_context = attach_memory_to_step_context(step_context, req_context)
    if response_mode is not None:
        step_context["response_mode"] = response_mode
    if export_docx:
        step_context["export_docx"] = True
    for ws_key in ("web_search", "web_search_status"):
        ws_val = step_input.get(ws_key) or req_context.get(ws_key)
        if ws_val is not None:
            step_context[ws_key] = ws_val
    if previous_sources:
        step_context["previous_sources"] = previous_sources
    if previous_citations:
        step_context["previous_citations"] = previous_citations
    if previous_search_results:
        step_context["previous_search_results"] = previous_search_results
    if upstream_web_meta:
        step_context["upstream_web_meta"] = upstream_web_meta
        if upstream_web_meta.get("web_search_status") == "completed":
            step_context["web_search_status"] = "completed"
        elif upstream_web_meta.get("web_search_status") in ("failed", "unavailable"):
            step_context["web_search_status"] = upstream_web_meta["web_search_status"]

    payload = {
        "request_id": request.request_id,
        "session_id": request.session_id,
        "query": step.task,
        "context": step_context,
    }

    started = time.perf_counter()
    try:
        if agent_call_fn is call_agent:
            response = await agent_call_fn(
                endpoint,
                payload,
                trace_events=trace_events,
                from_service="orchestrator",
                from_endpoint=orchestrator_endpoint,
                to_service=step.service,
                step_id=step.id,
            )
        else:
            # Support custom test doubles accepting either (url, payload) or trace kwargs
            sig = inspect.signature(agent_call_fn)
            if "trace_events" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                response = await agent_call_fn(
                    endpoint,
                    payload,
                    trace_events=trace_events,
                    from_service="orchestrator",
                    from_endpoint=orchestrator_endpoint,
                    to_service=step.service,
                    step_id=step.id,
                )
            else:
                response = await agent_call_fn(endpoint, payload)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    except Exception as e:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        return StepExecutionResult(
            step_id=step.id,
            service=step.service,
            task=step.task,
            depends_on=list(step.depends_on),
            endpoint=endpoint,
            status="error",
            error=f"Error dispatching step '{step.id}' to {endpoint}: {e}",
            latency_ms=elapsed_ms,
        )

    if response.status != "success":
        meta = response.metadata if isinstance(response.metadata, dict) else {}
        meta_note = meta.get("verification_note") or meta.get("error_detail") or meta.get("error")
        err_code = meta.get("error_code")
        fallback_err = (
            f"{meta_note} ({err_code})"
            if meta_note and err_code
            else (str(meta_note) if meta_note else f"Service '{step.service}' returned status '{response.status}'.")
        )
        return StepExecutionResult(
            step_id=step.id,
            service=step.service,
            task=step.task,
            depends_on=list(step.depends_on),
            endpoint=endpoint,
            status="error",
            answer=response.answer,
            error=response.answer or fallback_err,
            latency_ms=elapsed_ms,
            metadata=response.metadata,
        )

    return StepExecutionResult(
        step_id=step.id,
        service=step.service,
        task=step.task,
        depends_on=list(step.depends_on),
        endpoint=endpoint,
        status="success",
        answer=response.answer,
        latency_ms=elapsed_ms,
        metadata=response.metadata,
    )


async def execute_plan(
    request: OrchestratorRequest,
    registry: Optional[Dict[str, List[str]]] = None,
    agent_call_fn: Optional[AgentCallFn] = None,
    evaluator_fn: Optional[Callable[..., Awaitable[Any]]] = None,
) -> OrchestratorResponse:
    """
    Executes the planner's structured plan mechanically:
    - Never reclassifies the query or overrides service selections.
    - Dispatches every dependency-ready step concurrently.
    - Waits for declared prerequisite steps before dispatching dependent steps.
    - Dispatches each step at most once.
    """
    plan = request.plan

    if plan.request_id != request.request_id:
        return OrchestratorResponse(
            request_id=request.request_id,
            node="orchestrator",
            status="error",
            plan=plan,
            answer=(
                f"Request ID mismatch: orchestrator received '{request.request_id}', "
                f"but plan belongs to '{plan.request_id}'."
            ),
            metadata={"error_code": "REQUEST_ID_MISMATCH"},
        )

    active_registry = registry if registry is not None else get_registry()
    call_fn = agent_call_fn if agent_call_fn is not None else call_agent
    trace_events: List[TraceEvent] = []
    orch_cfg = get_agent_config("orchestrator")
    orchestrator_endpoint = (
        _endpoint_origin(orch_cfg["url"]) if orch_cfg and orch_cfg.get("url") else "unavailable"
    )

    steps_by_id: Dict[str, PlanStep] = {s.id: s for s in plan.steps}
    pending_ids: Set[str] = set(steps_by_id.keys())
    dispatched_ids: Set[str] = set()
    completed_ids: Set[str] = set()
    failed_or_skipped_ids: Set[str] = set()
    results_by_id: Dict[str, StepExecutionResult] = {}
    running_tasks: Dict[asyncio.Task, str] = {}
    dispatch_waves: List[List[str]] = []

    def schedule_ready_steps() -> None:
        nonlocal pending_ids
        wave: List[str] = []

        made_progress = True
        while made_progress:
            made_progress = False

            # Mark steps whose prerequisites failed/skipped as skipped
            for sid in list(pending_ids):
                step = steps_by_id[sid]
                blocked_by = [dep for dep in step.depends_on if dep in failed_or_skipped_ids]
                if blocked_by:
                    pending_ids.remove(sid)
                    failed_or_skipped_ids.add(sid)
                    results_by_id[sid] = StepExecutionResult(
                        step_id=sid,
                        service=step.service,
                        task=step.task,
                        depends_on=list(step.depends_on),
                        status="skipped",
                        error=f"Skipped because prerequisite step(s) did not succeed: {blocked_by}",
                    )
                    made_progress = True

            # Find all steps ready right now (all prerequisites completed)
            ready_steps = [
                step
                for step in plan.steps
                if step.id in pending_ids
                and step.id not in dispatched_ids
                and all(dep in completed_ids for dep in step.depends_on)
            ]

            for step in ready_steps:
                pending_ids.remove(step.id)
                dispatched_ids.add(step.id)

                endpoint = _select_endpoint(step.service, active_registry)
                if not endpoint:
                    failed_or_skipped_ids.add(step.id)
                    results_by_id[step.id] = StepExecutionResult(
                        step_id=step.id,
                        service=step.service,
                        task=step.task,
                        depends_on=list(step.depends_on),
                        status="error",
                        error=f"Service '{step.service}' is not registered in the cluster registry.",
                    )
                    made_progress = True
                    continue

                previous_results = {
                    dep_id: results_by_id[dep_id].answer
                    for dep_id in step.depends_on
                    if dep_id in results_by_id
                }
                previous_sources: List[Any] = []
                previous_citations: List[Dict[str, Any]] = []
                previous_search_results: List[Dict[str, Any]] = []
                upstream_web_meta: Dict[str, Any] = {}
                for dep_id in step.depends_on:
                    dep_res = results_by_id.get(dep_id)
                    if not dep_res or not isinstance(dep_res.metadata, dict):
                        continue
                    dep_meta = dep_res.metadata
                    for src in dep_meta.get("sources") or []:
                        if src and src not in previous_sources:
                            previous_sources.append(src)
                    for cit in dep_meta.get("citations") or []:
                        if isinstance(cit, dict):
                            previous_citations.append(cit)
                    for hit in dep_meta.get("results") or []:
                        if isinstance(hit, dict) and hit.get("url"):
                            previous_search_results.append(hit)
                    # Propagate DDGS/web evidence metadata (never Google-specific suggestion HTML)
                    if (
                        dep_meta.get("web_search_status") == "completed"
                        and dep_meta.get("knowledge_basis") in ("web_evidence", "web_grounded")
                    ):
                        upstream_web_meta["web_search_status"] = "completed"
                        upstream_web_meta["knowledge_basis"] = dep_meta.get("knowledge_basis")
                        if dep_meta.get("provider"):
                            upstream_web_meta["provider"] = dep_meta["provider"]
                        if dep_meta.get("backend") is not None:
                            upstream_web_meta["backend"] = dep_meta["backend"]
                        if dep_meta.get("retrieved_at"):
                            upstream_web_meta["retrieved_at"] = dep_meta["retrieved_at"]
                        if dep_meta.get("query"):
                            existing_q = upstream_web_meta.setdefault("web_search_queries", [])
                            if dep_meta["query"] not in existing_q:
                                existing_q.append(dep_meta["query"])
                    elif dep_meta.get("error_code") == "NO_RESULTS" and not upstream_web_meta.get("web_search_status"):
                        # Truthfully inform downstream research that search returned no live hits
                        upstream_web_meta["web_search_status"] = "failed"
                        upstream_web_meta["knowledge_basis"] = "none"
                        if dep_meta.get("provider"):
                            upstream_web_meta["provider"] = dep_meta["provider"]
                        if dep_meta.get("query"):
                            existing_q = upstream_web_meta.setdefault("web_search_queries", [])
                            if dep_meta["query"] not in existing_q:
                                existing_q.append(dep_meta["query"])

                task = asyncio.create_task(
                    _dispatch_step(
                        step=step,
                        request=request,
                        endpoint=endpoint,
                        previous_results=previous_results,
                        previous_sources=previous_sources,
                        previous_citations=previous_citations,
                        previous_search_results=previous_search_results,
                        upstream_web_meta=upstream_web_meta,
                        agent_call_fn=call_fn,
                        trace_events=trace_events,
                        orchestrator_endpoint=orchestrator_endpoint,
                    )
                )
                running_tasks[task] = step.id
                wave.append(step.id)

        if wave:
            dispatch_waves.append(wave)

    # Initial schedule: launches all dependency-free steps concurrently
    schedule_ready_steps()

    # Wait as tasks finish and immediately schedule newly unblocked dependent steps
    while running_tasks:
        done, _ = await asyncio.wait(
            running_tasks.keys(),
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in done:
            sid = running_tasks.pop(task)
            step_result = task.result()
            results_by_id[sid] = step_result
            if step_result.status == "success" or _is_nonfatal_no_results(step_result, request):
                completed_ids.add(sid)
            else:
                failed_or_skipped_ids.add(sid)

        # Schedule any steps unblocked (or skipped due to failure) by finished tasks
        schedule_ready_steps()

    # Safety check: if anything remained pending (e.g. unexpected state), mark error
    for sid in list(pending_ids):
        step = steps_by_id[sid]
        pending_ids.remove(sid)
        failed_or_skipped_ids.add(sid)
        results_by_id[sid] = StepExecutionResult(
            step_id=sid,
            service=step.service,
            task=step.task,
            depends_on=list(step.depends_on),
            status="error",
            error="Step could not be scheduled due to unresolved dependencies.",
        )

    ordered_results = [results_by_id[s.id] for s in plan.steps]

    # Distinct post-generation stage: evaluate ONLY eligible formal reports authored by `research`.
    # Eligibility uses structured author_service/response_mode metadata — never answer wording.
    evaluations: List[Dict[str, Any]] = []
    eval_callable = evaluator_fn if evaluator_fn is not None else evaluate_research_report
    for step_res in ordered_results:
        ev = await eval_callable(
            request_id=request.request_id,
            original_query=request.query,
            service=step_res.service,
            response_status=step_res.status,
            report_text=step_res.answer,
            report_metadata=step_res.metadata,
            request_context=request.context,
        )
        if ev is not None:
            ev_dict = ev.model_dump() if hasattr(ev, "model_dump") else dict(ev)
            ev_dict.setdefault("step_id", step_res.step_id)
            evaluations.append(ev_dict)
            if isinstance(step_res.metadata, dict):
                step_res.metadata["evaluation_status"] = ev_dict.get("status")

    succeeded_count = sum(1 for r in ordered_results if r.status == "success")
    if succeeded_count == len(ordered_results):
        overall_status = "success"
    elif succeeded_count == 0:
        overall_status = "error"
    else:
        overall_status = "partial"

    return OrchestratorResponse(
        request_id=request.request_id,
        node="orchestrator",
        status=overall_status,
        plan=plan,
        step_results=ordered_results,
        answer=_combine_step_answers(plan.steps, results_by_id),
        trace_events=trace_events,
        evaluations=evaluations,
        metadata={
            "step_count": len(ordered_results),
            "succeeded_steps": succeeded_count,
            "services_used": [r.service for r in ordered_results],
            "dispatch_waves": dispatch_waves,
            "evaluations_count": len(evaluations),
        },
    )


async def handle(request: OrchestratorRequest) -> OrchestratorResponse:
    """FastAPI node entrypoint for POST /orchestrator/process."""
    return await execute_plan(request)
