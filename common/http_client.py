import time
import uuid
from datetime import datetime, timezone
from typing import Any, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from .schemas import OrchestratorResponse, PlannerResponse, QueryResponse, TraceEvent


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _extract_path(url: str) -> str:
    parsed = urlparse(url)
    return parsed.path or "/"


def _extract_endpoint(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url


def _brief_error(exc: Exception) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    return text[:200]


async def _traced_post(
    url: str,
    payload: dict,
    timeout: int,
    *,
    trace_events: Optional[List[TraceEvent]] = None,
    from_service: str = "unknown",
    from_endpoint: str = "unavailable",
    to_service: str = "unknown",
    step_id: Optional[str] = None,
) -> Tuple[Optional[dict], Optional[int], str, Optional[str], Optional[str]]:
    """
    Executes an HTTP POST and records separate directed request and response
    TraceEvents (including timeouts, HTTP errors, connection errors, and
    application-level status='error' responses) when trace_events is supplied.

    Returns: (parsed_json, http_status, outcome, error_code, error_detail)
    """
    req_id = str(payload.get("request_id", ""))
    call_id = str(uuid.uuid4())
    path = _extract_path(url)
    to_endpoint = _extract_endpoint(url)
    started_at = _utc_now_iso()
    t0 = time.perf_counter()

    if trace_events is not None:
        trace_events.append(
            TraceEvent(
                request_id=req_id,
                event_id=str(uuid.uuid4()),
                call_id=call_id,
                event_type="request",
                from_service=from_service,
                from_endpoint=from_endpoint,
                to_service=to_service,
                to_endpoint=to_endpoint,
                http_method="POST",
                path=path,
                step_id=step_id,
                started_at=started_at,
                outcome="sent",
            )
        )

    parsed_json: Optional[dict] = None
    http_status: Optional[int] = None
    outcome = "error"
    error_code: Optional[str] = None
    error_detail: Optional[str] = None

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, json=payload)
            http_status = resp.status_code
            resp.raise_for_status()
            parsed_json = resp.json()
            if isinstance(parsed_json, dict) and parsed_json.get("status") == "error":
                outcome = "error"
                error_code = "REMOTE_ERROR"
                msg = parsed_json.get("error") or parsed_json.get("answer") or "Remote service returned error."
                error_detail = str(msg).strip()[:200]
            else:
                outcome = "success"
    except httpx.TimeoutException:
        outcome = "timeout"
        error_code = "TIMEOUT"
        error_detail = f"Request timed out after {timeout}s"
    except httpx.HTTPStatusError as e:
        outcome = "error"
        error_code = f"HTTP_{e.response.status_code}"
        http_status = e.response.status_code
        error_detail = f"HTTP {e.response.status_code}"
    except Exception as e:
        outcome = "error"
        error_code = "INTERNAL"
        error_detail = _brief_error(e)

    completed_at = _utc_now_iso()
    duration_ms = round((time.perf_counter() - t0) * 1000, 1)

    if trace_events is not None:
        trace_events.append(
            TraceEvent(
                request_id=req_id,
                event_id=str(uuid.uuid4()),
                call_id=call_id,
                event_type="response",
                from_service=to_service,
                from_endpoint=to_endpoint,
                to_service=from_service,
                to_endpoint=from_endpoint,
                http_method="POST",
                path=path,
                step_id=step_id,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                http_status=http_status,
                outcome=outcome,
                error=error_detail,
            )
        )

    return parsed_json, http_status, outcome, error_code, error_detail


async def call_agent(
    url: str,
    payload: dict,
    timeout: int = 300,
    *,
    trace_events: Optional[List[TraceEvent]] = None,
    from_service: str = "orchestrator",
    from_endpoint: str = "unavailable",
    to_service: str = "unknown",
    step_id: Optional[str] = None,
) -> QueryResponse:
    parsed, _, outcome, error_code, error_detail = await _traced_post(
        url,
        payload,
        timeout,
        trace_events=trace_events,
        from_service=from_service,
        from_endpoint=from_endpoint,
        to_service=to_service,
        step_id=step_id,
    )
    if parsed is not None:
        try:
            return QueryResponse(**parsed)
        except Exception as e:
            return QueryResponse(
                request_id=payload.get("request_id", ""),
                node=to_service,
                status="error",
                answer=f"Invalid response schema from agent: {_brief_error(e)}",
                metadata={"error_code": "INVALID_RESPONSE"},
            )
    return QueryResponse(
        request_id=payload.get("request_id", ""),
        node=to_service,
        status="error",
        answer=(
            "Timeout calling agent."
            if outcome == "timeout"
            else f"Error calling agent: {error_detail or 'unknown error'}"
        ),
        metadata={"error_code": error_code or "INTERNAL"},
    )


async def call_planner(
    url: str,
    payload: dict,
    timeout: int = 180,
    *,
    trace_events: Optional[List[TraceEvent]] = None,
    from_service: str = "controller",
    from_endpoint: str = "unavailable",
    to_service: str = "planner",
) -> PlannerResponse:
    req_id = payload.get("request_id", "")
    parsed, _, outcome, error_code, error_detail = await _traced_post(
        url,
        payload,
        timeout,
        trace_events=trace_events,
        from_service=from_service,
        from_endpoint=from_endpoint,
        to_service=to_service,
    )
    if parsed is not None:
        try:
            return PlannerResponse(**parsed)
        except Exception as e:
            return PlannerResponse(
                request_id=req_id,
                node="planner",
                status="error",
                error=f"Invalid response schema from planner: {_brief_error(e)}",
                metadata={"error_code": "INVALID_RESPONSE"},
            )
    return PlannerResponse(
        request_id=req_id,
        node="planner",
        status="error",
        error=(
            f"Timeout calling planner at {url}."
            if outcome == "timeout"
            else f"Error calling planner at {url}: {error_detail or 'unknown error'}"
        ),
        metadata={"error_code": error_code or "INTERNAL"},
    )


async def call_orchestrator(
    url: str,
    payload: dict,
    timeout: int = 360,
    *,
    trace_events: Optional[List[TraceEvent]] = None,
    from_service: str = "controller",
    from_endpoint: str = "unavailable",
    to_service: str = "orchestrator",
) -> OrchestratorResponse:
    req_id = payload.get("request_id", "")
    plan_data = payload.get("plan")
    parsed, _, outcome, error_code, error_detail = await _traced_post(
        url,
        payload,
        timeout,
        trace_events=trace_events,
        from_service=from_service,
        from_endpoint=from_endpoint,
        to_service=to_service,
    )
    if parsed is not None:
        try:
            return OrchestratorResponse(**parsed)
        except Exception as e:
            return OrchestratorResponse(
                request_id=req_id,
                node="orchestrator",
                status="error",
                plan=plan_data,
                answer=f"Invalid response schema from orchestrator: {_brief_error(e)}",
                metadata={"error_code": "INVALID_RESPONSE"},
            )
    return OrchestratorResponse(
        request_id=req_id,
        node="orchestrator",
        status="error",
        plan=plan_data,
        answer=(
            f"Timeout calling orchestrator at {url}."
            if outcome == "timeout"
            else f"Error calling orchestrator at {url}: {error_detail or 'unknown error'}"
        ),
        metadata={"error_code": error_code or "INTERNAL"},
    )
