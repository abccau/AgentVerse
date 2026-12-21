import os
from typing import Dict, List, Optional
from .config_loader import load_config
from .schemas import ServiceInfo

DEFAULT_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_base_dir(base_dir: Optional[str]) -> str:
    return base_dir if base_dir is not None else DEFAULT_BASE_DIR


def _handler_file_exists(handler_path: Optional[str], base_dir: str) -> bool:
    if not handler_path or ":" not in handler_path:
        return False
    module_path, func_name = handler_path.rsplit(":", 1)
    if not module_path or not func_name:
        return False
    rel_file = os.path.join(*module_path.split(".")) + ".py"
    return os.path.isfile(os.path.join(base_dir, rel_file))


def _iter_registered_agents(base_dir: str):
    network_path = os.path.join(base_dir, "config", "network.yaml")
    network = load_config(network_path)
    laptops = network.get("laptops", {})
    default_port = network.get("network", {}).get("default_node_port", 8000)

    roles_dir = os.path.join(base_dir, "config", "roles")
    if not os.path.exists(roles_dir):
        return

    for role_file in sorted(os.listdir(roles_dir)):
        if not role_file.endswith(".yaml"):
            continue
        role_config = load_config(os.path.join(roles_dir, role_file))
        laptop = role_config.get("laptop")
        if laptop not in laptops:
            continue
        laptop_cfg = laptops[laptop]
        ip = laptop_cfg.get("ip")
        port = laptop_cfg.get("port", default_port)
        for agent in role_config.get("agents", []):
            if not agent.get("expose"):
                continue
            name = agent.get("name")
            if not name:
                continue
            url = f"http://{ip}:{port}/{name}/process"
            yield {
                "name": name,
                "url": url,
                "ip": ip,
                "port": port,
                "laptop": laptop,
                "role_file": role_file,
                "agent": agent,
            }


def get_registry(base_dir: Optional[str] = None) -> Dict[str, List[str]]:
    """Returns mapping of registered exposed service IDs to their endpoint URLs."""
    resolved = _resolve_base_dir(base_dir)
    registry: Dict[str, List[str]] = {}
    for entry in _iter_registered_agents(resolved):
        name = entry["name"]
        url = entry["url"]
        if name not in registry:
            registry[name] = []
        if url not in registry[name]:
            registry[name].append(url)
    return registry


def get_service_catalog(base_dir: Optional[str] = None) -> List[ServiceInfo]:
    """
    Returns explicit capability metadata for planner-selectable worker services
    that are registered in network.yaml, exposed, have an explicit description,
    and point to an existing handler file.
    """
    resolved = _resolve_base_dir(base_dir)
    catalog_by_id: Dict[str, ServiceInfo] = {}

    for entry in _iter_registered_agents(resolved):
        agent_cfg = entry["agent"]
        if not agent_cfg.get("selectable", False):
            continue
        description = (agent_cfg.get("description") or "").strip()
        if not description:
            continue
        if not _handler_file_exists(agent_cfg.get("handler"), resolved):
            continue

        service_id = entry["name"]
        url = entry["url"]
        if service_id not in catalog_by_id:
            catalog_by_id[service_id] = ServiceInfo(
                id=service_id,
                description=description,
                endpoints=[url],
            )
        elif url not in catalog_by_id[service_id].endpoints:
            catalog_by_id[service_id].endpoints.append(url)

    return list(catalog_by_id.values())


def get_agent_config(service_id: str, base_dir: Optional[str] = None) -> Optional[dict]:
    """Returns the first registered role configuration dict for a given service ID."""
    resolved = _resolve_base_dir(base_dir)
    for entry in _iter_registered_agents(resolved):
        if entry["name"] == service_id:
            return entry
    return None


def get_node_metadata_by_url(base_dir: Optional[str] = None) -> Dict[str, dict]:
    """Maps each registered endpoint URL to its laptop/role metadata."""
    resolved = _resolve_base_dir(base_dir)
    mapping: Dict[str, dict] = {}
    for entry in _iter_registered_agents(resolved):
        mapping[entry["url"]] = {
            "laptop": entry["laptop"],
            "ip": entry["ip"],
            "port": entry["port"],
            "service": entry["name"],
            "model": entry["agent"].get("model"),
            "description": entry["agent"].get("description", ""),
        }
    return mapping
