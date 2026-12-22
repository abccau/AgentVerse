import logging
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

# Add project root to sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)

from common.config_loader import load_config
from common.env_loader import load_dotenv_if_present
from common.http_client import call_orchestrator, call_planner

load_dotenv_if_present(BASE_DIR)
from common.model_metadata import resolve_web_search_policy
from common.mode_contract import normalize_request_modes
from common.registry import get_agent_config, get_node_metadata_by_url, get_service_catalog
from common.schemas import (
    ExecutionTrace,
    OrchestratorRequest,
    PlannerRequest,
    ProvenanceMetadata,
    TraceEvent,
    TraceNode,
)
from controller.router import get_brain_endpoints, get_rag_worker_origin
from conversation_memory.context_builder import ContextBuilder
from memory import (
    ConversationNotFoundError,
    InvalidConversationError,
    MemoryDatabaseError,
    get_memory_db_path,
    get_memory_service,
    init_memory_db,
)

logger = logging.getLogger("agentverse.controller")


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    try:
        db_path = init_memory_db()
        logger.info("Initialized persistent chat memory SQLite DB at %s", db_path)
    except Exception as exc:
        logger.warning("Chat memory database initialization failed (chat remains usable): %s", exc)
    yield


app = FastAPI(title="AgentVerse Unified Controller & Gateway", lifespan=_lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Forward browser-facing /rag/* routes to the configured remote RAG worker (e.g., worker_2).
# The Controller does NOT import rag_agent or require local Qdrant/Ollama dependencies.
# Normal chat stays usable even when the RAG worker, Qdrant, or Ollama are unavailable.
def _compute_rag_max_upload_bytes() -> int:
    try:
        max_file_mb = float(os.getenv("RAG_MAX_FILE_SIZE_MB", "25"))
        max_batch = int(os.getenv("RAG_MAX_BATCH_FILES", "20"))
        if max_file_mb > 0 and max_batch > 0:
            return int((max_file_mb * max_batch + 5.0) * 1024 * 1024)
    except ValueError:
        pass
    return 100 * 1024 * 1024  # 100 MB fallback


_RAG_MAX_UPLOAD_REQUEST_BYTES = _compute_rag_max_upload_bytes()
_RAG_FORWARD_HEADERS = (
    "accept",
    "content-type",
    "authorization",
    "x-rag-api-key",
    "x-rag-organization",
    "x-rag-department",
    "x-rag-access-level",
)


def _get_rag_timeouts() -> Dict[str, float]:
    base_timeout = 120.0
    try:
        net_cfg = load_config(os.path.join(BASE_DIR, "config", "network.yaml"))
        raw = (net_cfg.get("network") or {}).get("request_timeout_s")
        if raw is not None and float(raw) > 0:
            base_timeout = float(raw)
    except Exception:
        pass
    return {
        "health": 15.0,
        "list": 30.0,
        "delete": 30.0,
        "query": max(120.0, base_timeout),
        "ingest": max(180.0, base_timeout),
    }


def _build_rag_forward_headers(request: Request) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    for name in _RAG_FORWARD_HEADERS:
        val = request.headers.get(name)
        if val is not None:
            headers[name] = val

    # Server-side credential injection when the browser did not provide credentials
    if "x-rag-api-key" not in headers and "authorization" not in headers:
        api_key = (os.getenv("RAG_API_KEY") or "").strip()
        service_token = (os.getenv("RAG_SERVICE_TOKEN") or "").strip()
        if api_key:
            headers["x-rag-api-key"] = api_key
        elif service_token:
            headers["authorization"] = f"Bearer {service_token}"

    return headers


async def _read_bounded_body(request: Request, max_bytes: int) -> Optional[bytes]:
    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        buf.extend(chunk)
        if len(buf) > max_bytes:
            return None
    return bytes(buf)


async def _forward_rag_request(
    request: Request,
    worker_path: str,
    *,
    timeout_key: str,
    body: Optional[bytes] = None,
) -> Response:
    try:
        origin = get_rag_worker_origin(base_dir=BASE_DIR)
    except RuntimeError as exc:
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc), "status": "unavailable"},
        )

    target_url = f"{origin}{worker_path}"
    timeout_s = _get_rag_timeouts()[timeout_key]
    headers = _build_rag_forward_headers(request)
    params = list(request.query_params.multi_items()) or None

    try:
        async with httpx.AsyncClient(timeout=timeout_s, trust_env=False) as client:
            upstream = await client.request(
                method=request.method,
                url=target_url,
                params=params,
                headers=headers,
                content=body,
            )
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.NetworkError) as exc:
        logger.warning("RAG worker unavailable at %s (%s)", origin, exc.__class__.__name__)
        return JSONResponse(
            status_code=503,
            content={
                "detail": f"RAG worker unavailable at {origin}. Ensure worker_2 is running.",
                "status": "unavailable",
            },
        )
    except httpx.TimeoutException:
        logger.warning("RAG worker request timed out (%s %s, %.1fs)", request.method, worker_path, timeout_s)
        return JSONResponse(
            status_code=504,
            content={
                "detail": f"RAG worker request timed out after {timeout_s:g}s.",
                "status": "unavailable",
            },
        )
    except httpx.HTTPError as exc:
        logger.warning("Error forwarding RAG request to %s: %s", origin, exc.__class__.__name__)
        return JSONResponse(
            status_code=502,
            content={
                "detail": f"Failed to reach RAG worker at {origin}.",
                "status": "unavailable",
            },
        )

    resp_headers: Dict[str, str] = {}
    content_type = upstream.headers.get("content-type")
    if content_type:
        resp_headers["content-type"] = content_type
    cache_control = upstream.headers.get("cache-control")
    if cache_control:
        resp_headers["cache-control"] = cache_control

    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=resp_headers,
    )


@app.middleware("http")
async def _rag_upload_limit_and_guard(request: Request, call_next):
    path = request.url.path
    if request.method == "POST" and path == "/rag/ingest":
        raw_len = request.headers.get("content-length")
        if raw_len is not None:
            try:
                if int(raw_len) > _RAG_MAX_UPLOAD_REQUEST_BYTES:
                    limit_mb = round(_RAG_MAX_UPLOAD_REQUEST_BYTES / (1024 * 1024), 1)
                    return JSONResponse(
                        status_code=413,
                        content={
                            "detail": f"Upload request exceeds server limit ({limit_mb} MB).",
                            "status": "error",
                        },
                    )
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid Content-Length header.", "status": "error"},
                )
    return await call_next(request)


@app.get("/rag/health")
async def proxy_rag_health(request: Request):
    return await _forward_rag_request(request, "/rag/health", timeout_key="health")


@app.post("/rag/ingest")
async def proxy_rag_ingest(request: Request):
    body = await _read_bounded_body(request, _RAG_MAX_UPLOAD_REQUEST_BYTES)
    if body is None:
        limit_mb = round(_RAG_MAX_UPLOAD_REQUEST_BYTES / (1024 * 1024), 1)
        return JSONResponse(
            status_code=413,
            content={
                "detail": f"Upload request exceeds server limit ({limit_mb} MB).",
                "status": "error",
            },
        )
    return await _forward_rag_request(request, "/rag/ingest", timeout_key="ingest", body=body)


@app.post("/rag/query")
async def proxy_rag_query(request: Request):
    body = await request.body()
    return await _forward_rag_request(request, "/rag/query", timeout_key="query", body=body)


@app.get("/rag/documents")
async def proxy_rag_list_documents(request: Request):
    return await _forward_rag_request(request, "/rag/documents", timeout_key="list")


@app.delete("/rag/documents/{document_id}")
async def proxy_rag_delete_document(document_id: str, request: Request):
    encoded_id = quote(document_id, safe="")
    return await _forward_rag_request(request, f"/rag/documents/{encoded_id}", timeout_key="delete")

frontend_dir = os.path.join(BASE_DIR, "frontend")


class CreateConversationPayload(BaseModel):
    title: Optional[str] = None


class RenameConversationPayload(BaseModel):
    title: str


class QueryPayload(BaseModel):
    query: str
    mode: Optional[str] = "Auto"
    web_search: Optional[str] = None
    response_mode: Optional[str] = None
    export_docx: Optional[bool] = None
    conversation_id: Optional[str] = None
    session_id: Optional[str] = None
    request_id: Optional[str] = None
    context: Optional[dict] = None


def _memory_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, InvalidConversationError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, ConversationNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, MemoryDatabaseError):
        return HTTPException(status_code=503, detail=str(exc))
    return HTTPException(status_code=500, detail=f"Chat memory error: {exc}")


def _build_bounded_history_from_memory(
    conversation_id: Optional[str],
    query: str,
    context: Dict[str, Any],
) -> None:
    """Populate bounded LLM history from memory/ SQLite when conversation_id exists."""
    if not conversation_id or context.get("memory_enabled") is False:
        return
    if isinstance(context.get("history"), list) and context["history"]:
        return
    raw_enabled = os.getenv("MEMORY_ENABLED", "true").strip().lower()
    if raw_enabled in ("0", "false", "no", "off"):
        context["memory_enabled"] = False
        return
    try:
        conv = get_memory_service().get_conversation(conversation_id)
        msgs = conv.get("messages") or []
        if not msgs:
            return
        max_recent = max(1, int(os.getenv("MEMORY_MAX_RECENT_MESSAGES", "10")))
        max_tokens = max(128, int(os.getenv("MEMORY_MAX_CONTEXT_TOKENS", "4096")))
        builder = ContextBuilder(max_context_tokens=max_tokens, max_recent_messages=max_recent)
        built = builder.build(
            session_id=conversation_id,
            query=query,
            recent_messages=[
                {"role": m["role"], "content": m["content"]}
                for m in msgs
                if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)
            ],
            memory_enabled=True,
        )
        context.update(built.to_context_dict())
    except (ConversationNotFoundError, InvalidConversationError):
        # Allow save_exchange to handle or create lazily; do not fail chat query.
        pass
    except Exception as exc:
        logger.warning("Unable to load prior messages for conversation '%s': %s", conversation_id, exc)


def _persist_exchange_safely(
    *,
    conversation_id: Optional[str],
    user_prompt: str,
    assistant_reply: str,
    request_id: str,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Persist a completed turn via memory.service without failing the user response."""
    try:
        saved = get_memory_service().save_exchange(
            conversation_id=conversation_id,
            user_prompt=user_prompt,
            assistant_reply=assistant_reply,
            request_id=request_id,
            metadata=metadata,
            auto_create=True,
        )
        conv = saved["conversation"]
        return {
            "conversation_id": conv["id"],
            "conversation_title": conv["title"],
            "history_saved": True,
            "history_error": None,
        }
    except Exception as exc:
        logger.warning("Failed to persist chat exchange (request_id=%s): %s", request_id, exc)
        return {
            "conversation_id": conversation_id,
            "conversation_title": None,
            "history_saved": False,
            "history_error": str(exc),
        }


@app.get("/api/v1/memory/health")
async def memory_health():
    try:
        db_path = get_memory_db_path()
        convs = get_memory_service().list_conversations(limit=500)
        return {
            "status": "healthy",
            "database": {
                "engine": "sqlite",
                "journal_mode": "wal",
                "path": str(db_path),
                "exists": db_path.exists(),
                "conversation_count": len(convs),
            },
        }
    except Exception as exc:
        raise _memory_http_error(exc) from exc


@app.get("/api/v1/conversations")
async def list_conversations(limit: int = 100, offset: int = 0):
    try:
        conversations = get_memory_service().list_conversations(limit=limit, offset=offset)
        return {"conversations": conversations, "count": len(conversations)}
    except Exception as exc:
        raise _memory_http_error(exc) from exc


@app.post("/api/v1/conversations", status_code=201)
async def create_conversation(payload: Optional[CreateConversationPayload] = None):
    try:
        title = payload.title if payload is not None else None
        return get_memory_service().create_conversation(title=title)
    except Exception as exc:
        raise _memory_http_error(exc) from exc


@app.get("/api/v1/conversations/{conversation_id}")
async def get_conversation(conversation_id: str):
    try:
        return get_memory_service().get_conversation(conversation_id)
    except Exception as exc:
        raise _memory_http_error(exc) from exc


@app.patch("/api/v1/conversations/{conversation_id}")
async def rename_conversation(conversation_id: str, payload: RenameConversationPayload):
    try:
        return get_memory_service().update_conversation_title(conversation_id, payload.title)
    except Exception as exc:
        raise _memory_http_error(exc) from exc


@app.delete("/api/v1/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str):
    try:
        get_memory_service().delete_conversation(conversation_id)
        return {"id": conversation_id, "deleted": True, "status": "deleted"}
    except Exception as exc:
        raise _memory_http_error(exc) from exc


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _endpoint_origin(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url


def _resolve_controller_endpoint(
    request: Optional[Request], network_cfg: dict
) -> Tuple[str, Optional[int], str]:
    """
    Resolves the controller's advertised endpoint using configured host/IP and the
    actual ASGI listening port (never blindly substituting ui_port or a guessed port).

    Returns: (endpoint_str, actual_port_or_none, address_source)
    """
    ctrl_cfg = network_cfg.get("laptops", {}).get("controller", {})
    configured_ip = ctrl_cfg.get("ip")

    server_host: Optional[str] = None
    actual_port: Optional[int] = None
    scheme = "http"

    if request is not None:
        scheme = request.url.scheme or "http"
        scope_server = request.scope.get("server")
        if isinstance(scope_server, (tuple, list)) and len(scope_server) == 2:
            raw_host, raw_port = scope_server
            if isinstance(raw_host, str) and raw_host not in ("", "0.0.0.0", "::", "testserver"):
                server_host = raw_host
            if isinstance(raw_port, int) and raw_port > 0 and raw_host != "testserver":
                actual_port = raw_port
        if actual_port is None and request.url.port:
            actual_port = request.url.port

    host = configured_ip or server_host
    if host and actual_port is not None:
        return f"{scheme}://{host}:{actual_port}", actual_port, "controller_listener"
    if host and actual_port is None:
        return f"{scheme}://{host} (port unavailable)", None, "unavailable"
    return "unavailable", None, "unavailable"


def _build_node_lookup_by_origin(base_dir: str) -> Dict[str, dict]:
    """Maps configured endpoint origin (scheme://host:port) to registry metadata."""
    by_url = get_node_metadata_by_url(base_dir=base_dir)
    by_origin: Dict[str, dict] = {}
    for url, meta in by_url.items():
        origin = _endpoint_origin(url)
        key = f"{meta.get('service')}|{origin}"
        by_origin[key] = meta
    return by_origin


def _display_label_for_node(service_id: str, meta: Optional[dict]) -> Tuple[str, Optional[str]]:
    if service_id == "controller":
        return "Controller Gateway", "gateway"
    if meta:
        laptop = meta.get("laptop")
        role_desc = (
            "control plane"
            if service_id in ("planner", "orchestrator")
            else "worker service"
        )
        prefix = f"{laptop} · " if laptop else ""
        return f"{prefix}{service_id}", role_desc
    return service_id, None


def _build_trace_nodes(
    events: List[TraceEvent],
    controller_endpoint: str,
    controller_source: str,
    meta_lookup: Dict[str, dict],
) -> List[TraceNode]:
    """Builds TraceNode list strictly from services/endpoints that appeared in events."""
    seen: set = set()
    nodes: List[TraceNode] = []

    def add_node(service_id: str, endpoint: str) -> None:
        key = (service_id, endpoint)
        if key in seen:
            return
        seen.add(key)
        if service_id == "controller":
            addr_src = (
                "controller_listener"
                if controller_source == "controller_listener"
                else "unavailable"
            )
            label, role = _display_label_for_node("controller", None)
        else:
            meta = meta_lookup.get(f"{service_id}|{endpoint}")
            addr_src = "configured_registry" if meta else "unavailable"
            label, role = _display_label_for_node(service_id, meta)
        nodes.append(
            TraceNode(
                service_id=service_id,
                endpoint=endpoint,
                label=label,
                role=role,
                address_source=addr_src,
            )
        )

    for ev in events:
        add_node(ev.from_service, ev.from_endpoint)
        add_node(ev.to_service, ev.to_endpoint)

    return nodes


def _build_execution_trace(
    *,
    request_id: str,
    status: str,
    controller_endpoint: str,
    controller_source: str,
    started_at: str,
    t_start: float,
    events: List[TraceEvent],
    undispatched_steps: List[dict],
) -> ExecutionTrace:
    meta_lookup = _build_node_lookup_by_origin(BASE_DIR)
    completed_at = _utc_now_iso()
    total_duration_ms = round((time.perf_counter() - t_start) * 1000, 1)
    nodes = _build_trace_nodes(events, controller_endpoint, controller_source, meta_lookup)
    return ExecutionTrace(
        request_id=request_id,
        status=status,
        controller_endpoint=controller_endpoint,
        started_at=started_at,
        completed_at=completed_at,
        total_duration_ms=total_duration_ms,
        nodes=nodes,
        events=events,
        undispatched_steps=undispatched_steps,
    )


@app.get("/api/v1/cluster")
async def get_cluster_status(request: Request):
    """Returns cluster health and registered services from config/network.yaml and config/roles/*.yaml."""
    network = load_config(os.path.join(BASE_DIR, "config", "network.yaml"))
    laptops = network.get("laptops", {})

    controller_cfg = laptops.get("controller", {})
    brain_cfg = laptops.get("brain", {})
    worker_1_cfg = laptops.get("worker_1", {})
    worker_2_cfg = laptops.get("worker_2", {})

    ctrl_endpoint, actual_port, _ = _resolve_controller_endpoint(request, network)
    configured_ui_port = controller_cfg.get("ui_port")
    port_mismatch = (
        actual_port is not None
        and configured_ui_port is not None
        and actual_port != configured_ui_port
    )

    planner_model = (get_agent_config("planner", base_dir=BASE_DIR) or {}).get("agent", {}).get("model", "qwen3:8b")
    coding_model = (get_agent_config("coding", base_dir=BASE_DIR) or {}).get("agent", {}).get("model", "qwen3:8b")
    research_model = (get_agent_config("research", base_dir=BASE_DIR) or {}).get("agent", {}).get("model", "qwen3:8b")

    node_definitions: Dict[str, dict] = {
        "laptop_d": {
            "name": "Controller Gateway",
            "role": "Gateway API & Static UI (routes to Planner -> Orchestrator)",
            "model": "none",
            "url": ctrl_endpoint,
            "configured_ui_port": configured_ui_port,
            "actual_port": actual_port,
            "port_mismatch": port_mismatch,
            "tools": ["PlannerDispatch", "OrchestratorDispatch", "ClusterHealth"],
            "default_status": "ONLINE",
        },
        "laptop_a": {
            "name": "Brain Node",
            "role": "Planner & Orchestrator",
            "model": planner_model,
            "url": f"http://{brain_cfg.get('ip', 'unavailable')}:{brain_cfg.get('port', 'unavailable')}",
            "tools": ["Planner", "Orchestrator"],
            "ping_url": (
                f"http://{brain_cfg['ip']}:{brain_cfg['port']}/health"
                if brain_cfg.get("ip") and brain_cfg.get("port")
                else None
            ),
        },
    }

    if worker_1_cfg:
        node_definitions["laptop_b"] = {
            "name": "Worker 1 (coding)",
            "role": "Code Generation (local LLM)",
            "model": coding_model,
            "url": f"http://{worker_1_cfg.get('ip', 'unavailable')}:{worker_1_cfg.get('port', 'unavailable')}",
            "tools": ["CodingService"],
            "ping_url": (
                f"http://{worker_1_cfg['ip']}:{worker_1_cfg['port']}/health"
                if worker_1_cfg.get("ip") and worker_1_cfg.get("port")
                else None
            ),
        }

    if worker_2_cfg:
        node_definitions["laptop_c"] = {
            "name": "Worker 2 (research)",
            "role": "Research Briefings (local LLM)",
            "model": research_model,
            "url": f"http://{worker_2_cfg.get('ip', 'unavailable')}:{worker_2_cfg.get('port', 'unavailable')}",
            "tools": ["ResearchService"],
            "ping_url": (
                f"http://{worker_2_cfg['ip']}:{worker_2_cfg['port']}/health"
                if worker_2_cfg.get("ip") and worker_2_cfg.get("port")
                else None
            ),
        }

    online_count = 0
    total_count = len(node_definitions)
    results_nodes = {}

    async with httpx.AsyncClient(timeout=2.0) as client:
        for node_key, meta in node_definitions.items():
            status = meta.get("default_status", "OFFLINE")
            latency_str = "local"
            ping_url = meta.get("ping_url")

            if ping_url:
                t0 = time.perf_counter()
                try:
                    r = await client.get(ping_url)
                    if r.status_code == 200:
                        status = "ONLINE"
                        latency_ms = max(1.0, round((time.perf_counter() - t0) * 1000, 1))
                        latency_str = f"{latency_ms}ms"
                    else:
                        status = "DEGRADED"
                        latency_str = f"HTTP {r.status_code}"
                except Exception:
                    status = "OFFLINE"
                    latency_str = "timeout"

            if status == "ONLINE":
                online_count += 1

            entry = {
                "id": node_key,
                "name": meta["name"],
                "role": meta["role"],
                "model": meta["model"],
                "url": meta["url"],
                "status": status,
                "tools": meta["tools"],
                "latency": latency_str,
            }
            if "port_mismatch" in meta:
                entry["configured_ui_port"] = meta["configured_ui_port"]
                entry["actual_port"] = meta["actual_port"]
                entry["port_mismatch"] = meta["port_mismatch"]
            results_nodes[node_key] = entry

    catalog = [svc.model_dump() for svc in get_service_catalog(base_dir=BASE_DIR)]
    return {
        "status": "ok",
        "online_nodes": online_count,
        "total_nodes": total_count,
        "controller_endpoint": ctrl_endpoint,
        "configured_ui_port": configured_ui_port,
        "actual_port": actual_port,
        "port_mismatch": port_mismatch,
        "nodes": results_nodes,
        "available_services": catalog,
    }


@app.post("/api/v1/query")
async def execute_query(payload: QueryPayload, request: Request):
    """
    Processes every user query through:
    User -> Controller -> Planner -> Orchestrator -> Selected Service Node(s) -> Orchestrator -> Controller -> User.
    Returns a completed ExecutionTrace built strictly from recorded HTTP request/response events.
    """
    query = payload.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    req_id = (payload.request_id or str(uuid.uuid4())).strip()
    incoming_conv_id = payload.conversation_id if payload.conversation_id is not None else payload.session_id
    started_at = _utc_now_iso()
    t_start = time.perf_counter()

    context: Dict[str, Any] = dict(payload.context or {})
    mode_norm = normalize_request_modes(
        mode=payload.mode,
        response_mode=payload.response_mode,
        export_docx=payload.export_docx,
        context=context,
    )
    context["requested_mode"] = mode_norm["requested_mode"]
    context["response_mode"] = mode_norm["response_mode"]
    context["response_mode_source"] = mode_norm["response_mode_source"]
    if mode_norm["export_docx"]:
        context["export_docx"] = True
    else:
        context.pop("export_docx", None)
    effective_ws_policy = resolve_web_search_policy(
        payload.web_search or context.get("web_search"),
        base_dir=BASE_DIR,
    )
    context["web_search"] = effective_ws_policy

    _build_bounded_history_from_memory(incoming_conv_id, query, context)

    network_cfg = load_config(os.path.join(BASE_DIR, "config", "network.yaml"))
    ctrl_endpoint, _, ctrl_source = _resolve_controller_endpoint(request, network_cfg)

    try:
        planner_url, orchestrator_url = get_brain_endpoints(base_dir=BASE_DIR)
    except RuntimeError as e:
        trace = _build_execution_trace(
            request_id=req_id,
            status="error",
            controller_endpoint=ctrl_endpoint,
            controller_source=ctrl_source,
            started_at=started_at,
            t_start=t_start,
            events=[],
            undispatched_steps=[],
        )
        return JSONResponse(
            status_code=503,
            content={
                "session_id": incoming_conv_id or req_id,
                "conversation_id": incoming_conv_id,
                "request_id": req_id,
                "query": query,
                "status": "ERROR",
                "error": str(e),
                "trace": trace.model_dump(),
            },
        )

    # Request-scoped trace collector (no global mutable state)
    planner_events: List[TraceEvent] = []

    # Step 1: Call Brain Planner
    planner_req = PlannerRequest(
        request_id=req_id,
        query=query,
        session_id=incoming_conv_id or req_id,
        context=context,
    )
    planner_resp = await call_planner(
        planner_url,
        planner_req.model_dump(),
        trace_events=planner_events,
        from_service="controller",
        from_endpoint=ctrl_endpoint,
        to_service="planner",
    )

    if planner_resp.status != "success" or planner_resp.plan is None:
        p_meta = planner_resp.metadata or {}
        err_code = p_meta.get("error_code")
        ws_status = p_meta.get("web_search_status")

        # Policy refusal (web search required/needed but unavailable or disabled by policy):
        # return structured HTTP 200 with truthful UNAVAILABLE/BLOCKED status AND persist it.
        if ws_status in ("unavailable", "disabled"):
            trace = _build_execution_trace(
                request_id=req_id,
                status="error",
                controller_endpoint=ctrl_endpoint,
                controller_source=ctrl_source,
                started_at=started_at,
                t_start=t_start,
                events=planner_events,
                undispatched_steps=[],
            )
            prov = ProvenanceMetadata(
                knowledge_basis="none",
                web_search_status=ws_status,
                model_id=p_meta.get("model"),
                knowledge_as_of="unknown",
                sources=[],
                retrieved_at=None,
                verification_note=p_meta.get("verification_note") or p_meta.get("web_search_reason"),
            )
            reason = p_meta.get("web_search_reason")
            answer_msg = planner_resp.error or "I can't verify this with web sources because web research is unavailable."
            if reason:
                answer_msg = f"{answer_msg}\n\nReason: {reason}"
            if prov.verification_note:
                answer_msg = f"{answer_msg}\n\n{prov.verification_note}"
            status_label = "UNAVAILABLE" if ws_status == "unavailable" else "BLOCKED"
            saved_info = _persist_exchange_safely(
                conversation_id=incoming_conv_id,
                user_prompt=query,
                assistant_reply=answer_msg,
                request_id=req_id,
                metadata={
                    "status": status_label,
                    "target_agent": "planner",
                    "routed_agent": "planner",
                    "provenance": prov.model_dump(),
                    "sources": [],
                    "trace_status": trace.status,
                    "total_duration_ms": trace.total_duration_ms,
                },
            )
            return {
                "session_id": saved_info["conversation_id"] or req_id,
                "conversation_id": saved_info["conversation_id"],
                "conversation_title": saved_info["conversation_title"],
                "history_saved": saved_info["history_saved"],
                "history_error": saved_info["history_error"],
                "request_id": req_id,
                "query": query,
                "target_agent": "planner",
                "routed_agent": "planner",
                "final_synthesized_answer": answer_msg,
                "provenance": prov.model_dump(),
                "diagnostics": {
                    "requested_mode": mode_norm["requested_mode"],
                    "response_mode_source": mode_norm["response_mode_source"],
                    "planner_intent": p_meta.get("planner_intent"),
                    "validated_intent": p_meta.get("validated_intent"),
                    "selected_services": [],
                    "response_mode": mode_norm["response_mode"],
                    "web_search_policy": effective_ws_policy,
                    "web_search_status": ws_status,
                },
                "trace": trace.model_dump(),
                "sources": [],
                "status": status_label,
                "message": answer_msg,
            }

        http_status = 502 if err_code in ("TIMEOUT", "INTERNAL", "INVALID_RESPONSE") else 422
        trace = _build_execution_trace(
            request_id=req_id,
            status="error",
            controller_endpoint=ctrl_endpoint,
            controller_source=ctrl_source,
            started_at=started_at,
            t_start=t_start,
            events=planner_events,
            undispatched_steps=[],
        )
        return JSONResponse(
            status_code=http_status,
            content={
                "session_id": incoming_conv_id or req_id,
                "conversation_id": incoming_conv_id,
                "request_id": req_id,
                "query": query,
                "status": "ERROR",
                "error": planner_resp.error or "Planner failed to produce a valid plan.",
                "trace": trace.model_dump(),
            },
        )

    plan = planner_resp.plan

    # Step 2: Hand the planner's structured plan directly to the Brain Orchestrator
    orch_events: List[TraceEvent] = []
    orch_req = OrchestratorRequest(
        request_id=req_id,
        query=query,
        plan=plan,
        session_id=incoming_conv_id or req_id,
        context=context,
    )
    orch_resp = await call_orchestrator(
        orchestrator_url,
        orch_req.model_dump(),
        trace_events=orch_events,
        from_service="controller",
        from_endpoint=ctrl_endpoint,
        to_service="orchestrator",
    )

    combined_events: List[TraceEvent] = list(planner_events)
    if len(orch_events) >= 2:
        combined_events.append(orch_events[0])
        combined_events.extend(orch_resp.trace_events)
        combined_events.extend(orch_events[1:])
    else:
        combined_events.extend(orch_events)
        combined_events.extend(orch_resp.trace_events)

    undispatched_steps: List[dict] = []
    cluster_plan: List[dict] = []
    cluster_results: Dict[str, Any] = {}
    dispatched_nodes: List[str] = []
    sources: List[str] = [f"Planner ({planner_url})", f"Orchestrator ({orchestrator_url})"]

    meta_lookup = _build_node_lookup_by_origin(BASE_DIR)

    for step_idx, res in enumerate(orch_resp.step_results, start=1):
        origin = _endpoint_origin(res.endpoint) if res.endpoint else None
        meta = meta_lookup.get(f"{res.service}|{origin}") if origin else None
        label, _ = _display_label_for_node(res.service, meta)

        cluster_plan.append(
            {
                "step": step_idx,
                "id": res.step_id,
                "agent": res.service,
                "target_agent": res.service,
                "task": res.task,
                "depends_on": res.depends_on,
                "assigned_pc": f"{label} - {res.endpoint or 'not dispatched'}",
                "node_url": res.endpoint,
                "status": res.status.upper() if res.endpoint else "NOT_DISPATCHED",
                "latency_ms": res.latency_ms,
                "error": res.error,
            }
        )

        cluster_results[res.step_id] = {
            "service": res.service,
            "answer": res.answer,
            "error": res.error,
            "status": res.status,
            "endpoint": res.endpoint,
            "latency_ms": res.latency_ms,
            "metadata": res.metadata,
        }

        if res.endpoint:
            dispatched_nodes.append(f"{label} ({origin})")
            sources.append(f"{res.service} ({res.endpoint})")
        else:
            undispatched_steps.append(
                {
                    "step_id": res.step_id,
                    "service": res.service,
                    "task": res.task,
                    "depends_on": res.depends_on,
                    "status": "not_dispatched",
                    "reason": res.error or f"Step status: {res.status}",
                }
            )

    trace_status = (
        "completed"
        if orch_resp.status == "success"
        else ("partial" if orch_resp.status == "partial" else "error")
    )
    trace = _build_execution_trace(
        request_id=req_id,
        status=trace_status,
        controller_endpoint=ctrl_endpoint,
        controller_source=ctrl_source,
        started_at=started_at,
        t_start=t_start,
        events=combined_events,
        undispatched_steps=undispatched_steps,
    )

    if orch_resp.status == "error" and not orch_resp.step_results:
        return JSONResponse(
            status_code=502,
            content={
                "session_id": incoming_conv_id or req_id,
                "conversation_id": incoming_conv_id,
                "request_id": req_id,
                "query": query,
                "status": "ERROR",
                "error": orch_resp.answer or "Orchestrator execution failed.",
                "plan": plan.model_dump(),
                "trace": trace.model_dump(),
            },
        )

    services_used = list(dict.fromkeys(r.service for r in orch_resp.step_results if r.endpoint))
    primary_service = (
        services_used[0]
        if len(services_used) == 1
        else ("multi-step" if len(services_used) > 1 else "none")
    )

    overall_status = (
        "COMPLETED"
        if orch_resp.status == "success"
        else ("PARTIAL" if orch_resp.status == "partial" else "ERROR")
    )

    step_metas = [r.metadata for r in orch_resp.step_results if isinstance(r.metadata, dict)]
    any_web_grounded = any(
        m.get("knowledge_basis") == "web_grounded" and m.get("web_search_status") == "completed"
        for m in step_metas
    )
    any_web_evidence = any(
        m.get("knowledge_basis") == "web_evidence" and m.get("web_search_status") == "completed"
        for m in step_metas
    )
    any_mixed = any(m.get("knowledge_basis") == "mixed" for m in step_metas)
    all_ws_statuses = [m.get("web_search_status") for m in step_metas if m.get("web_search_status")]
    if any_web_grounded:
        agg_basis = "web_grounded"
        agg_ws = "completed"
    elif any_web_evidence:
        agg_basis = "web_evidence"
        agg_ws = "completed"
    elif any_mixed:
        agg_basis = "mixed"
        agg_ws = all_ws_statuses[0] if all_ws_statuses else "not_needed"
    elif "disabled" in all_ws_statuses or effective_ws_policy == "disabled":
        agg_basis = "local_model"
        agg_ws = "disabled"
    elif orch_resp.step_results:
        agg_basis = "local_model"
        agg_ws = all_ws_statuses[0] if all_ws_statuses else "not_needed"
    else:
        agg_basis = "none"
        agg_ws = "failed"

    first_with_meta = next((m for m in step_metas if m.get("model_id") or m.get("model")), {})
    actual_citations: List[Any] = []
    structured_citations: List[Dict[str, Any]] = []
    seen_citation_keys: set[str] = set()
    web_search_queries: List[str] = []
    provider_name: Optional[str] = None
    backend_name: Optional[str] = None

    for m in step_metas:
        if not provider_name and m.get("provider"):
            provider_name = m["provider"]
        if not backend_name and m.get("backend"):
            backend_name = m["backend"]
        for q in m.get("web_search_queries") or []:
            if q and q not in web_search_queries:
                web_search_queries.append(q)
        for cit in m.get("citations") or []:
            if isinstance(cit, dict):
                cit_key = str(cit.get("url") or cit.get("reference_label") or cit.get("title") or "").strip().lower()
                if cit_key and cit_key in seen_citation_keys:
                    continue
                if cit_key:
                    seen_citation_keys.add(cit_key)
                structured_citations.append(cit)
        for c in m.get("sources") or []:
            if c and c not in actual_citations:
                actual_citations.append(c)

    provenance = ProvenanceMetadata(
        knowledge_basis=agg_basis,
        web_search_status=agg_ws,
        model_id=first_with_meta.get("model_id") or first_with_meta.get("model"),
        knowledge_as_of=first_with_meta.get("knowledge_as_of", "unknown"),
        sources=actual_citations,
        retrieved_at=next((m.get("retrieved_at") for m in step_metas if m.get("retrieved_at")), None),
        verification_note=next((m.get("verification_note") for m in step_metas if m.get("verification_note")), None),
    )

    provenance_dict = provenance.model_dump()
    if provider_name:
        provenance_dict["provider"] = provider_name
    if backend_name:
        provenance_dict["backend"] = backend_name
    if structured_citations:
        provenance_dict["citations"] = structured_citations
    if web_search_queries:
        provenance_dict["web_search_queries"] = web_search_queries

    p_meta = planner_resp.metadata or {}
    research_step_modes = [
        m.get("response_mode")
        for m in step_metas
        if m.get("author_service") == "research" and m.get("response_mode") in ("conversation", "report")
    ]
    final_response_mode = (
        research_step_modes[0]
        if research_step_modes
        else p_meta.get("response_mode", mode_norm["response_mode"])
    )
    diagnostics = {
        "requested_mode": p_meta.get("requested_mode", mode_norm["requested_mode"]),
        "response_mode_source": p_meta.get("response_mode_source", mode_norm["response_mode_source"]),
        "planner_intent": p_meta.get("planner_intent"),
        "validated_intent": p_meta.get("validated_intent"),
        "selected_services": [s.service for s in plan.steps],
        "response_mode": final_response_mode,
        "web_search_policy": p_meta.get("web_search_policy", effective_ws_policy),
        "web_search_status": agg_ws,
        "overrides": p_meta.get("validation_overrides") or [],
    }

    saved_info = _persist_exchange_safely(
        conversation_id=incoming_conv_id,
        user_prompt=query,
        assistant_reply=orch_resp.answer,
        request_id=req_id,
        metadata={
            "status": overall_status,
            "target_agent": primary_service,
            "routed_agent": "planner -> orchestrator",
            "provenance": provenance_dict,
            "sources": sources,
            "trace_status": trace.status,
            "total_duration_ms": trace.total_duration_ms,
            "dispatched_nodes": dispatched_nodes,
        },
    )

    return {
        "session_id": saved_info["conversation_id"] or req_id,
        "conversation_id": saved_info["conversation_id"],
        "conversation_title": saved_info["conversation_title"],
        "history_saved": saved_info["history_saved"],
        "history_error": saved_info["history_error"],
        "request_id": req_id,
        "query": query,
        "target_agent": primary_service,
        "routed_agent": "planner -> orchestrator",
        "plan": plan.model_dump(),
        "step_results": [r.model_dump() for r in orch_resp.step_results],
        "final_synthesized_answer": orch_resp.answer,
        "provenance": provenance_dict,
        "diagnostics": diagnostics,
        "evaluations": orch_resp.evaluations,
        "cluster_plan": cluster_plan,
        "trace": trace.model_dump(),
        "dispatched_nodes": dispatched_nodes,
        "cluster_results": cluster_results,
        "sources": sources,
        "status": overall_status,
        "message": f"Planned ({len(plan.steps)} step(s)) and executed via orchestrator ({orch_resp.status}).",
    }


@app.get("/")
async def serve_index():
    index_file = os.path.join(frontend_dir, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file, media_type="text/html")
    return {"message": "Frontend index.html not found"}


@app.get("/{filename:path}")
async def serve_static_files(filename: str):
    # Safety net: never serve SPA index.html for API or RAG paths
    if filename == "rag" or filename.startswith("rag/") or filename.startswith("api/"):
        raise HTTPException(status_code=404, detail=f"API endpoint '/{filename}' not found")

    clean_name = filename
    if clean_name.startswith("static/"):
        clean_name = clean_name[7:]

    file_path = os.path.join(frontend_dir, clean_name)
    if os.path.exists(file_path) and os.path.isfile(file_path):
        media_type = None
        if clean_name.endswith(".css"):
            media_type = "text/css"
        elif clean_name.endswith(".js"):
            media_type = "application/javascript"
        elif clean_name.endswith(".svg"):
            media_type = "image/svg+xml"
        elif clean_name.endswith(".png"):
            media_type = "image/png"
        elif clean_name.endswith(".html"):
            media_type = "text/html"
        return FileResponse(file_path, media_type=media_type)

    if any(
        clean_name.endswith(ext)
        for ext in [".css", ".js", ".png", ".jpg", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".map"]
    ):
        raise HTTPException(status_code=404, detail=f"Static file '{clean_name}' not found")

    index_file = os.path.join(frontend_dir, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file, media_type="text/html")
    raise HTTPException(status_code=404, detail="File not found")


if __name__ == "__main__":
    _network = load_config(os.path.join(BASE_DIR, "config", "network.yaml"))
    _ui_port = _network.get("laptops", {}).get("controller", {}).get("ui_port", 8000)
    uvicorn.run("controller.server:app", host="0.0.0.0", port=int(_ui_port), reload=False)
