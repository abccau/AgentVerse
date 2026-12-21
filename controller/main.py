import os
import sys
import uuid
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Add parent dir to path so we can import common
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(BASE_DIR)

from typing import Optional
from common.http_client import call_orchestrator, call_planner
from common.mode_contract import normalize_request_modes
from common.registry import get_registry, get_service_catalog
from common.schemas import OrchestratorRequest, PlannerRequest
from controller.router import get_brain_endpoints
from conversation_memory.api.routes import get_memory_service, router as memory_router
from conversation_memory.schemas import ConversationNotFoundError, DuplicateRequestError

app = FastAPI()
app.include_router(memory_router)

# Mount frontend directory for static files
frontend_dir = os.path.join(BASE_DIR, "frontend")
app.mount("/static", StaticFiles(directory=frontend_dir), name="static")


class ChatRequest(BaseModel):
    query: str
    mode: Optional[str] = "Auto"
    response_mode: Optional[str] = None
    export_docx: Optional[bool] = None
    web_search: Optional[str] = None
    session_id: Optional[str] = None
    request_id: Optional[str] = None
    context: Optional[dict] = None


@app.get("/", response_class=HTMLResponse)
async def serve_ui():
    index_path = os.path.join(frontend_dir, "index.html")
    with open(index_path, "r", encoding="utf-8") as f:
        return f.read()


@app.get("/api/v1/cluster")
async def get_cluster_status():
    registry = get_registry(base_dir=BASE_DIR)
    nodes = {}
    for agent, urls in registry.items():
        for url in urls:
            base = "/".join(url.split("/")[:-2])
            if base not in nodes:
                nodes[base] = {"url": base, "agents": []}
            if agent not in nodes[base]["agents"]:
                nodes[base]["agents"].append(agent)

    return {
        "status": "ok",
        "nodes": list(nodes.values()),
        "connected_count": len(nodes),
        "available_services": [s.model_dump() for s in get_service_catalog(base_dir=BASE_DIR)],
    }


@app.post("/api/v1/query")
async def chat_endpoint(req: ChatRequest):
    req_id = (req.request_id or str(uuid.uuid4())).strip()
    context = dict(req.context or {})
    mode_norm = normalize_request_modes(
        mode=req.mode,
        response_mode=req.response_mode,
        export_docx=req.export_docx,
        context=context,
    )
    context["requested_mode"] = mode_norm["requested_mode"]
    context["response_mode"] = mode_norm["response_mode"]
    context["response_mode_source"] = mode_norm["response_mode_source"]
    if mode_norm["export_docx"]:
        context["export_docx"] = True
    else:
        context.pop("export_docx", None)
    if req.web_search:
        context["web_search"] = req.web_search

    try:
        planner_url, orchestrator_url = get_brain_endpoints(base_dir=BASE_DIR)
    except RuntimeError as e:
        return {
            "status": "error",
            "node": "controller",
            "final_synthesized_answer": str(e),
            "execution_path": [{"agent": "controller", "status": "error"}],
        }

    captured: dict = {}
    memory_service = get_memory_service()

    async def _run_pipeline(active_session_id: str, active_query: str, merged_context: dict, active_req_id: str):
        planner_resp = await call_planner(
            planner_url,
            PlannerRequest(request_id=active_req_id, query=active_query, session_id=active_session_id, context=merged_context).model_dump(),
        )
        if planner_resp.status != "success" or planner_resp.plan is None:
            err_msg = planner_resp.error or "Planning failed."
            captured["data"] = {
                "status": "error",
                "node": "planner",
                "session_id": active_session_id,
                "request_id": active_req_id,
                "final_synthesized_answer": err_msg,
                "execution_path": [{"agent": "planner", "status": "error"}],
            }
            raise RuntimeError(err_msg)

        orch_resp = await call_orchestrator(
            orchestrator_url,
            OrchestratorRequest(
                request_id=active_req_id,
                query=active_query,
                plan=planner_resp.plan,
                session_id=active_session_id,
                context=merged_context,
            ).model_dump(),
        )

        execution_path = [{"agent": "planner", "status": "completed"}]
        for res in orch_resp.step_results:
            execution_path.append({"agent": res.service, "step_id": res.step_id, "status": res.status})

        p_meta = planner_resp.metadata or {}
        captured["data"] = {
            "status": orch_resp.status,
            "node": orch_resp.node,
            "session_id": active_session_id,
            "request_id": active_req_id,
            "plan": planner_resp.plan.model_dump(),
            "step_results": [r.model_dump() for r in orch_resp.step_results],
            "final_synthesized_answer": orch_resp.answer,
            "diagnostics": {
                "requested_mode": p_meta.get("requested_mode", mode_norm["requested_mode"]),
                "response_mode_source": p_meta.get("response_mode_source", mode_norm["response_mode_source"]),
                "planner_intent": p_meta.get("planner_intent"),
                "validated_intent": p_meta.get("validated_intent"),
                "selected_services": [s.service for s in planner_resp.plan.steps],
                "response_mode": p_meta.get("response_mode", mode_norm["response_mode"]),
                "web_search_policy": p_meta.get("web_search_policy"),
                "web_search_status": p_meta.get("web_search_status"),
                "overrides": p_meta.get("validation_overrides") or [],
            },
            "metadata": orch_resp.metadata,
            "execution_path": execution_path,
        }
        return orch_resp.answer, orch_resp.node, {"status": orch_resp.status}

    try:
        turn_result = await memory_service.run_turn(
            query=req.query,
            session_id=req.session_id,
            request_id=req_id,
            base_context=context,
            handler=_run_pipeline,
            memory_enabled=context.get("memory_enabled"),
        )
    except RuntimeError:
        if "data" in captured:
            return captured["data"]
        raise
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DuplicateRequestError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if turn_result.get("replayed") or "data" not in captured:
        return {
            "status": "COMPLETED",
            "session_id": turn_result["session_id"],
            "request_id": turn_result["request_id"],
            "message_id": turn_result["message_id"],
            "final_synthesized_answer": turn_result["final_synthesized_answer"],
            "replayed": bool(turn_result.get("replayed", False)),
            "memory": turn_result.get("memory", {}),
        }

    resp = captured["data"]
    resp["message_id"] = turn_result["message_id"]
    resp["replayed"] = bool(turn_result.get("replayed", False))
    resp["memory"] = turn_result.get("memory", {})
    return resp
