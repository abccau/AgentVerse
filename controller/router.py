import os
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

from common.config_loader import load_config
from common.registry import get_registry


def get_rag_worker_origin(base_dir: Optional[str] = None) -> str:
    """
    Returns the origin (e.g. 'http://10.34.9.48:8004') of the worker hosting the RAG service,
    resolved from the cluster registry (config/network.yaml + config/roles/*.yaml).
    Raises RuntimeError if no exposed 'rag' service is registered.
    """
    registry = get_registry(base_dir=base_dir)
    rag_urls = registry.get("rag") or []
    if not rag_urls:
        raise RuntimeError(
            "RAG service 'rag' is not registered in the cluster registry. "
            f"Active services: {sorted(registry.keys())}"
        )
    parsed = urlparse(rag_urls[0])
    if not parsed.scheme or not parsed.netloc:
        raise RuntimeError(f"Invalid registered RAG endpoint URL: '{rag_urls[0]}'.")
    return f"{parsed.scheme}://{parsed.netloc}"


def get_brain_endpoints(base_dir: Optional[str] = None) -> Tuple[str, str]:
    """
    Returns (planner_url, orchestrator_url) from the registered cluster configuration.
    Raises RuntimeError if either control-plane service is missing.
    """
    cfg_path = (
        os.path.join(base_dir, "config", "controller.yaml")
        if base_dir is not None
        else "config/controller.yaml"
    )
    config = load_config(cfg_path)
    routing = config.get("routing", {})
    planner_service = routing.get("planner_service", "planner")
    orchestrator_service = routing.get("orchestrator_service", "orchestrator")

    registry = get_registry(base_dir=base_dir)
    planner_urls = registry.get(planner_service) or []
    orchestrator_urls = registry.get(orchestrator_service) or []

    if not planner_urls:
        raise RuntimeError(
            f"Planner service '{planner_service}' is not registered. "
            f"Active services: {sorted(registry.keys())}"
        )
    if not orchestrator_urls:
        raise RuntimeError(
            f"Orchestrator service '{orchestrator_service}' is not registered. "
            f"Active services: {sorted(registry.keys())}"
        )

    return planner_urls[0], orchestrator_urls[0]


def get_target_agent(query: str, mode: str = "Auto", base_dir: Optional[str] = None) -> str:
    """
    Deprecated compatibility helper: direct regex/mode worker routing has been removed.
    All requests enter through the planner before orchestrator execution.
    """
    cfg_path = (
        os.path.join(base_dir, "config", "controller.yaml")
        if base_dir is not None
        else "config/controller.yaml"
    )
    config = load_config(cfg_path)
    return config.get("routing", {}).get("planner_service", "planner")
