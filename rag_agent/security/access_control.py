"""Access control, authentication, and privacy-safe logging helpers for RAG."""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import APIKeyHeader

from ..config import RAGSettings, get_settings

logger = logging.getLogger("agentverse.rag.security")

_api_key_header = APIKeyHeader(name="X-RAG-API-Key", auto_error=False)
_auth_header = APIKeyHeader(name="Authorization", auto_error=False)

# Ordered access tiers: higher tier can read lower/equal tiers
ACCESS_LEVEL_RANK = {
    "public": 0,
    "internal": 1,
    "confidential": 2,
    "restricted": 3,
}


@dataclass(frozen=True)
class AccessContext:
    """Identity and authorization scope attached to a RAG request."""

    principal: str = "anonymous"
    organization: str = "default"
    departments: List[str] = field(default_factory=list)
    access_level: str = "internal"
    is_service: bool = False

    def allowed_access_levels(self) -> List[str]:
        rank = ACCESS_LEVEL_RANK.get(self.access_level.lower(), ACCESS_LEVEL_RANK["internal"])
        return [lvl for lvl, r in ACCESS_LEVEL_RANK.items() if r <= rank]

    def to_qdrant_filter(self, document_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        """Build a Qdrant filter dict enforcing organization, access level, department, and doc IDs."""
        must: List[Dict[str, Any]] = []

        if self.organization:
            must.append({"key": "organization", "match": {"value": self.organization}})

        must.append({"key": "access_level", "match": {"any": self.allowed_access_levels()}})

        if self.departments:
            allowed_depts = list({d.strip().lower() for d in self.departments if d.strip()}) + ["all", "general", ""]
            must.append({"key": "department", "match": {"any": allowed_depts}})

        if document_ids:
            clean_ids = [d.strip() for d in document_ids if d.strip()]
            if clean_ids:
                must.append({"key": "document_id", "match": {"any": clean_ids}})

        return {"must": must}


def _constant_time_eq(provided: str, expected: str) -> bool:
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _extract_bearer(auth_value: Optional[str]) -> Optional[str]:
    if not auth_value:
        return None
    parts = auth_value.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def verify_api_key(
    request: Request,
    x_api_key: Optional[str] = Security(_api_key_header),
    authorization: Optional[str] = Security(_auth_header),
    settings: RAGSettings = Depends(get_settings),
) -> AccessContext:
    """Validate optional/required API key or inter-agent service token and build AccessContext."""
    token = x_api_key or _extract_bearer(authorization)

    org = (request.headers.get("X-RAG-Organization") or settings.default_organization).strip()
    dept_header = request.headers.get("X-RAG-Department") or ""
    departments = [d.strip().lower() for d in dept_header.split(",") if d.strip()]
    access_level = (request.headers.get("X-RAG-Access-Level") or settings.default_access_level).strip().lower()
    if access_level not in ACCESS_LEVEL_RANK:
        access_level = settings.default_access_level.lower()

    configured_api_key = (settings.api_key or "").strip()
    configured_service_token = (settings.service_token or "").strip()

    if settings.require_auth:
        if not configured_api_key and not configured_service_token:
            logger.error("RAG_REQUIRE_AUTH is enabled but neither RAG_API_KEY nor RAG_SERVICE_TOKEN is set.")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="RAG authentication is required but server credentials are not configured.",
            )
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing credentials. Provide X-RAG-API-Key or Bearer token.",
            )
        is_user_ok = bool(configured_api_key) and _constant_time_eq(token, configured_api_key)
        is_service_ok = bool(configured_service_token) and _constant_time_eq(token, configured_service_token)
        if not (is_user_ok or is_service_ok):
            logger.warning("Rejected unauthorized RAG request.")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid RAG credentials.",
            )
        return AccessContext(
            principal="service" if is_service_ok else "authorized_user",
            organization=org,
            departments=departments,
            access_level="restricted" if is_service_ok else access_level,
            is_service=is_service_ok,
        )

    # Auth not strictly required, but still distinguish service token if provided
    is_service = bool(token and configured_service_token and _constant_time_eq(token, configured_service_token))
    if token and configured_api_key and not _constant_time_eq(token, configured_api_key) and not is_service:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid RAG credentials.",
        )

    return AccessContext(
        principal="service" if is_service else "local_user",
        organization=org,
        departments=departments,
        access_level="restricted" if is_service else access_level,
        is_service=is_service,
    )


def fingerprint_text(text: str) -> str:
    """Return a short non-reversible SHA-256 prefix for logging without exposing document contents."""
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:12]
