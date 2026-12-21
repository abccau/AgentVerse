import os
from typing import Dict, Optional, Tuple

from common.config_loader import load_config
from common.registry import get_registry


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
