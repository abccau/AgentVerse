"""Loaders for per-model knowledge-cutoff metadata and web-search policy."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from .config_loader import load_config
from .schemas import ServiceInfo

DEFAULT_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VALID_WEB_SEARCH_POLICIES = ("auto", "required", "disabled")


def _resolve_base_dir(base_dir: Optional[str]) -> str:
    return base_dir if base_dir is not None else DEFAULT_BASE_DIR


def load_model_metadata(model_id: Optional[str], base_dir: Optional[str] = None) -> Dict[str, Any]:
    """
    Returns verified cutoff metadata for the exact model_id from config/models.yaml.
    Never invents or guesses a cutoff date: unknown models return knowledge_as_of='unknown'.
    """
    resolved = _resolve_base_dir(base_dir)
    target = (model_id or "").strip()
    if not target:
        return {
            "model_id": "unknown",
            "knowledge_as_of": "unknown",
            "cutoff_known": False,
            "metadata_source": "Model ID not specified",
            "date_checked": None,
        }

    cfg = load_config(os.path.join(resolved, "config", "models.yaml"))
    models = cfg.get("models") if isinstance(cfg.get("models"), dict) else {}
    entry = models.get(target)
    if not isinstance(entry, dict):
        return {
            "model_id": target,
            "knowledge_as_of": "unknown",
            "cutoff_known": False,
            "metadata_source": "No verified metadata entry in config/models.yaml",
            "date_checked": None,
        }

    raw_cutoff = str(entry.get("knowledge_as_of") or "unknown").strip()
    cutoff_known = bool(entry.get("cutoff_known")) and raw_cutoff.lower() != "unknown"
    return {
        "model_id": target,
        "knowledge_as_of": raw_cutoff if cutoff_known else "unknown",
        "cutoff_known": cutoff_known,
        "metadata_source": str(entry.get("metadata_source") or "config/models.yaml"),
        "date_checked": entry.get("date_checked"),
    }


def load_web_search_config(base_dir: Optional[str] = None) -> Dict[str, Any]:
    """Loads system-level web_search policy defaults from config/controller.yaml."""
    resolved = _resolve_base_dir(base_dir)
    cfg = load_config(os.path.join(resolved, "config", "controller.yaml"))
    ws = cfg.get("web_search") if isinstance(cfg.get("web_search"), dict) else {}
    default_policy = str(ws.get("default_policy") or "auto").strip().lower()
    if default_policy not in VALID_WEB_SEARCH_POLICIES:
        default_policy = "auto"
    return {
        "default_policy": default_policy,
        "external_access_enabled": bool(ws.get("external_access_enabled", False)),
        "provider_service": str(ws.get("provider_service") or "web_search").strip(),
        "allow_kb_content_in_external_search": bool(
            ws.get("allow_kb_content_in_external_search", False)
        ),
    }


def resolve_web_search_policy(
    requested: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> str:
    """
    Validates and normalizes web_search policy to 'auto' | 'required' | 'disabled'.
    Accepts aliases 'always' -> 'required' and 'off' -> 'disabled'.
    """
    if isinstance(requested, str):
        val = requested.strip().lower()
        aliases = {"always": "required", "off": "disabled"}
        val = aliases.get(val, val)
        if val in VALID_WEB_SEARCH_POLICIES:
            return val
    return load_web_search_config(base_dir=base_dir)["default_policy"]


def find_web_search_service(
    catalog: List[ServiceInfo],
    provider_service: str = "web_search",
) -> Optional[str]:
    """Returns the registered selectable web search service ID only if actually available."""
    for svc in catalog:
        if svc.id == provider_service and svc.endpoints:
            return svc.id
    return None
