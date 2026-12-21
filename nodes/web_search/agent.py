"""Evidence-only DDGS web search AgentVerse handler (`nodes.web_search.agent:handle`)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from common.schemas import QueryRequest, QueryResponse

from .ddgs_provider import DDGSWebSearchProvider
from .provider import SearchRequest, SearchResult, WebSearchProvider


def _is_web_search_disabled(context: Optional[Dict[str, Any]]) -> bool:
    ctx = context or {}
    step_input = ctx.get("step_input") if isinstance(ctx.get("step_input"), dict) else {}
    req_context = ctx.get("request_context") if isinstance(ctx.get("request_context"), dict) else {}
    for val in (
        ctx.get("web_search"),
        step_input.get("web_search"),
        req_context.get("web_search"),
    ):
        if isinstance(val, str) and val.strip().lower() in ("disabled", "off"):
            return True
    return False


def _resolve_search_controls(context: Optional[Dict[str, Any]]) -> tuple[int, Optional[str]]:
    ctx = context or {}
    step_input = ctx.get("step_input") if isinstance(ctx.get("step_input"), dict) else {}
    raw_max = step_input.get("max_results") or ctx.get("max_results") or 5
    try:
        max_results = max(1, min(15, int(raw_max)))
    except (TypeError, ValueError):
        max_results = 5
    raw_fresh = step_input.get("freshness") or ctx.get("freshness")
    freshness = str(raw_fresh).strip().lower() if isinstance(raw_fresh, str) and raw_fresh.strip() else None
    return max_results, freshness


async def process_web_search(
    request: QueryRequest,
    *,
    provider: Optional[WebSearchProvider] = None,
) -> QueryResponse:
    """
    Executes an evidence-only DDGS search using ONLY request.query.
    Never calls an LLM, never writes reports/answers/DOCX files, and never
    forwards private Knowledge Base documents or arbitrary previous context.
    """
    ctx = request.context or {}
    if _is_web_search_disabled(ctx):
        return QueryResponse(
            request_id=request.request_id,
            node="web_search",
            status="error",
            answer="",
            metadata={
                "author_service": "web_search",
                "provider": "ddgs",
                "backend": None,
                "knowledge_basis": "none",
                "web_search_status": "disabled",
                "web_searched": False,
                "results": [],
                "sources": [],
                "citations": [],
                "error_code": "WEB_SEARCH_DISABLED",
                "verification_note": "External web search was explicitly disabled for this request.",
            },
        )

    clean_query = (request.query or "").strip()
    max_results, freshness = _resolve_search_controls(ctx)
    active_provider = provider or DDGSWebSearchProvider()

    result: SearchResult = await active_provider.search(
        SearchRequest(query=clean_query, max_results=max_results, freshness=freshness)
    )

    citations: List[Dict[str, Any]] = [hit.to_dict() for hit in result.results]
    source_labels = [c["reference_label"] for c in citations]

    if result.status == "success" and citations:
        node_status = "success"
        ws_status = "completed"
        kb_basis = "web_evidence"
        note = (
            f"Retrieved {len(citations)} candidate web result(s) via DDGS "
            f"(backend: {result.backend or 'auto'}). Results are candidate evidence, not verified facts."
        )
    elif result.status == "partial":
        node_status = "partial"
        ws_status = "failed"
        kb_basis = "none"
        note = result.error_detail or "DDGS returned no usable results."
    elif result.status == "unavailable":
        node_status = "error"
        ws_status = "unavailable"
        kb_basis = "none"
        note = result.error_detail or "DDGS web search is unavailable."
    else:
        node_status = "error"
        ws_status = "failed"
        kb_basis = "none"
        note = result.error_detail or "DDGS web search failed."

    meta: Dict[str, Any] = {
        "author_service": "web_search",
        "provider": result.provider,
        "backend": result.backend,
        "retrieved_at": result.retrieved_at,
        "query": result.query,
        "knowledge_basis": kb_basis,
        "web_search_status": ws_status,
        "web_searched": ws_status == "completed",
        "results": citations,
        "sources": source_labels,
        "citations": citations,
        "verification_note": note,
    }
    if result.error_code:
        meta["error_code"] = result.error_code

    return QueryResponse(
        request_id=request.request_id,
        node="web_search",
        status=node_status,
        answer="",  # Strictly evidence-only: never authors prose answers or reports
        metadata=meta,
    )


async def handle(request: QueryRequest) -> QueryResponse:
    """AgentVerse node handler interface (`nodes.web_search.agent:handle`)."""
    return await process_web_search(request)
