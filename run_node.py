import argparse
import importlib
import inspect
import os
from typing import get_type_hints

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError

from common.config_loader import load_config, merge_configs
from common.env_loader import load_dotenv_if_present
from common.schemas import QueryRequest

load_dotenv_if_present()

app = FastAPI()
agents_registry = {}
_rag_router_mounted = False
_rag_max_upload_request_bytes = 100 * 1024 * 1024  # 100 MB fallback


@app.middleware("http")
async def _enforce_rag_upload_limit(request: Request, call_next):
    if _rag_router_mounted and request.method == "POST" and request.url.path == "/rag/ingest":
        raw_len = request.headers.get("content-length")
        if raw_len is not None:
            try:
                if int(raw_len) > _rag_max_upload_request_bytes:
                    limit_mb = round(_rag_max_upload_request_bytes / (1024 * 1024), 1)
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


@app.get("/health")
async def health():
    return {"status": "ok", "agents": list(agents_registry.keys())}


def _resolve_request_model(handler) -> type[BaseModel]:
    """Determines the Pydantic request model expected by a node handler."""
    try:
        hints = get_type_hints(handler)
        sig = inspect.signature(handler)
        params = list(sig.parameters.values())
        if params:
            first_param = params[0].name
            hint = hints.get(first_param)
            if isinstance(hint, type) and issubclass(hint, BaseModel):
                return hint
    except Exception:
        pass
    return QueryRequest


def mount_agent(name: str, handler_path: str):
    module_path, func_name = handler_path.rsplit(":", 1)
    module = importlib.import_module(module_path)
    handler = getattr(module, func_name)
    request_model = _resolve_request_model(handler)

    async def process_endpoint(request: dict):
        try:
            req = request_model(**request)
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=e.errors())

        try:
            resp = await handler(req)
            return resp.model_dump()
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"{name} handler error: {e}")

    app.post(f"/{name}/process")(process_endpoint)
    agents_registry[name] = {
        "endpoint": f"/{name}/process",
        "request_model": request_model.__name__,
    }


def mount_rag_router():
    """Mounts the full /rag/* management API (including /rag/process) exactly once."""
    global _rag_router_mounted, _rag_max_upload_request_bytes
    if _rag_router_mounted:
        return
    from rag_agent.api.routes import router as rag_router
    from rag_agent.config import get_settings as get_rag_settings

    try:
        rs = get_rag_settings()
        _rag_max_upload_request_bytes = int(
            (rs.max_file_size_mb * rs.max_batch_files + 5.0) * 1024 * 1024
        )
    except Exception:
        pass

    app.include_router(rag_router)
    _rag_router_mounted = True
    agents_registry["rag"] = {
        "endpoint": "/rag/process",
        "request_model": "QueryRequest",
        "routes_prefix": "/rag",
    }


def mount_role_agents(role_cfg: dict) -> None:
    """Mounts all exposed agents defined in a role configuration."""
    for agent in role_cfg.get("agents", []):
        if not agent.get("expose"):
            continue
        name = agent["name"]
        if name == "rag":
            mount_rag_router()
            print("Mounted full RAG API router at /rag/* (includes /rag/process, request=QueryRequest)")
        else:
            handler_path = agent.get("handler")
            mount_agent(name, handler_path)
            info = agents_registry[name]
            print(f"Mounted {name} at {info['endpoint']} (request={info['request_model']})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run an AgentVerse distributed node")
    parser.add_argument("--role", required=True, nargs="+", help="Role name, e.g. brain, worker_1, worker_2")
    args = parser.parse_args()

    # Normalize role argument to handle 'worker_1', 'worker 1', 'worker1', etc.
    raw_role = " ".join(args.role) if isinstance(args.role, list) else str(args.role)
    role = raw_role.strip().replace(" ", "_").lower()
    if role == "worker1":
        role = "worker_1"
    elif role == "worker2":
        role = "worker_2"

    network_config = load_config("config/network.yaml")
    laptops = network_config.get("laptops", {})

    # Fallback: if 'workers' role was requested but network has 'worker_1' or 'worker_2'
    if role == "workers" and "workers" not in laptops:
        if "worker_2" in laptops:
            role = "worker_2"
        elif "worker_1" in laptops:
            role = "worker_1"

    role_file = f"config/roles/{role}.yaml"
    if not os.path.exists(role_file):
        print(f"Error: Role configuration file '{role_file}' not found.")
        roles_dir = "config/roles"
        if os.path.exists(roles_dir):
            print("Available roles:", [f[:-5] for f in os.listdir(roles_dir) if f.endswith(".yaml")])
        exit(1)

    role_config = load_config(role_file)
    local_config = load_config("config/local.yaml")
    config = merge_configs(role_config, local_config)

    laptop_name = config.get("laptop")
    if laptop_name not in laptops:
        print(f"Error: Laptop '{laptop_name}' specified in {role_file} was not found in network.yaml")
        print("Available laptops in network.yaml:", list(laptops.keys()))
        exit(1)

    ip = laptops[laptop_name].get("ip", "0.0.0.0")
    port = laptops[laptop_name].get("port", network_config.get("network", {}).get("default_node_port", 8000))
    bind_host = config.get("bind_host", "0.0.0.0")

    mount_role_agents(config)

    print(f"Starting {role} node on {bind_host}:{port} (Announced IP: {ip})")
    uvicorn.run(app, host=bind_host, port=port)
