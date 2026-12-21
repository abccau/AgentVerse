"""Environment-driven configuration for the AgentVerse RAG Agent."""

from __future__ import annotations

import ipaddress
import os
from functools import lru_cache
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_default_qdrant_url() -> str:
    """Default to loopback Qdrant matching docker-compose.rag.yml.
    For multi-laptop LAN deployments, set RAG_QDRANT_URL explicitly in .env."""
    return "http://127.0.0.1:6333"


def is_private_or_local_url(url: str, allowed_hosts: Tuple[str, ...] = ()) -> bool:
    """Return True only if URL targets loopback, private LAN, or explicitly allowlisted hosts."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host in {h.strip().lower() for h in allowed_hosts if h.strip()}:
        return True
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local") or host.endswith(".internal"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        # Single-label hostname (e.g., docker service name like "qdrant" or "ollama") is LAN-local
        return "." not in host


class RAGSettings(BaseSettings):
    """Typed configuration for the RAG Agent loaded from environment variables / .env."""

    model_config = SettingsConfigDict(
        env_prefix="RAG_",
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Ollama (local LLM + embeddings)
    ollama_url: str = Field(default="http://localhost:11434")
    llm_model: str = Field(default="qwen3:8b")
    embedding_model: str = Field(default="nomic-embed-text")
    ollama_timeout_s: float = Field(default=120.0, gt=0)
    ollama_embed_timeout_s: float = Field(default=60.0, gt=0)
    llm_temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    llm_max_tokens: int = Field(default=1024, ge=64, le=8192)
    embedding_batch_size: int = Field(default=16, ge=1, le=256)

    # Qdrant Vector DB
    qdrant_url: Optional[str] = Field(default=None)
    qdrant_host: Optional[str] = Field(default=None)
    qdrant_port: int = Field(default=6333, ge=1, le=65535)
    qdrant_api_key: Optional[str] = Field(default=None)
    qdrant_collection: str = Field(default="agentverse_knowledge_base")
    qdrant_distance: str = Field(default="Cosine")
    qdrant_timeout_s: float = Field(default=30.0, gt=0)

    # Ingestion & Chunking
    chunk_size: int = Field(default=900, ge=100, le=8000)
    chunk_overlap: int = Field(default=150, ge=0, le=4000)
    max_file_size_mb: float = Field(default=25.0, gt=0, le=500)
    max_batch_files: int = Field(default=20, ge=1, le=100)
    allowed_extensions_raw: str = Field(default=".pdf,.docx,.txt,.md,.csv")

    # Retrieval & Context Building
    top_k: int = Field(default=5, ge=1, le=50)
    score_threshold: float = Field(default=0.35, ge=0.0, le=1.0)
    max_context_chars: int = Field(default=12000, ge=500, le=100000)
    dedup_similarity_threshold: float = Field(default=0.9, ge=0.5, le=1.0)

    # Security & Privacy
    enforce_private_network: bool = Field(default=True)
    allowed_service_hosts_raw: str = Field(default="")
    require_auth: bool = Field(default=False)
    api_key: Optional[str] = Field(default=None)
    service_token: Optional[str] = Field(default=None)
    default_organization: str = Field(default="default")
    default_access_level: str = Field(default="internal")
    log_level: str = Field(default="INFO")

    @field_validator("qdrant_distance")
    @classmethod
    def validate_distance(cls, v: str) -> str:
        allowed = {"cosine", "dot", "euclid", "manhattan"}
        val = v.strip().lower()
        if val not in allowed:
            raise ValueError(f"Unsupported Qdrant distance metric '{v}'. Allowed: {sorted(allowed)}")
        return val.capitalize()

    @property
    def resolved_qdrant_url(self) -> str:
        if self.qdrant_url and self.qdrant_url.strip():
            return self.qdrant_url.strip().rstrip("/")
        if self.qdrant_host and self.qdrant_host.strip():
            host = self.qdrant_host.strip()
            if host.startswith("http://") or host.startswith("https://"):
                return host.rstrip("/")
            return f"http://{host}:{self.qdrant_port}"
        return _load_default_qdrant_url().rstrip("/")

    @property
    def resolved_ollama_url(self) -> str:
        return self.ollama_url.strip().rstrip("/")

    @property
    def allowed_extensions(self) -> Tuple[str, ...]:
        items = [e.strip().lower() for e in self.allowed_extensions_raw.split(",") if e.strip()]
        return tuple(e if e.startswith(".") else f".{e}" for e in items)

    @property
    def allowed_service_hosts(self) -> Tuple[str, ...]:
        return tuple(h.strip().lower() for h in self.allowed_service_hosts_raw.split(",") if h.strip())

    @property
    def max_file_size_bytes(self) -> int:
        return int(self.max_file_size_mb * 1024 * 1024)

    def validate_network_endpoints(self) -> None:
        """Ensure Ollama and Qdrant endpoints stay within the private LAN when enforced."""
        if not self.enforce_private_network:
            return
        hosts = self.allowed_service_hosts
        for label, url in (
            ("RAG_OLLAMA_URL", self.resolved_ollama_url),
            ("RAG_QDRANT_URL", self.resolved_qdrant_url),
        ):
            if not is_private_or_local_url(url, hosts):
                raise ValueError(
                    f"Privacy policy violation: {label}='{url}' is not a private/LAN endpoint. "
                    "Set RAG_ENFORCE_PRIVATE_NETWORK=false only if explicitly approved."
                )

    def validate_chunking(self) -> None:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError(
                f"RAG_CHUNK_OVERLAP ({self.chunk_overlap}) must be smaller than RAG_CHUNK_SIZE ({self.chunk_size})."
            )

    def safe_public_summary(self) -> dict:
        """Return non-secret config info suitable for health endpoints."""
        return {
            "ollama_url": self.resolved_ollama_url,
            "llm_model": self.llm_model,
            "embedding_model": self.embedding_model,
            "qdrant_url": self.resolved_qdrant_url,
            "qdrant_collection": self.qdrant_collection,
            "qdrant_distance": self.qdrant_distance,
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
            "top_k": self.top_k,
            "score_threshold": self.score_threshold,
            "enforce_private_network": self.enforce_private_network,
            "auth_required": self.require_auth,
        }


def get_settings() -> RAGSettings:
    """Create a validated settings object reflecting current environment variables."""
    settings = RAGSettings()
    settings.validate_chunking()
    settings.validate_network_endpoints()
    return settings


@lru_cache(maxsize=1)
def get_cached_settings() -> RAGSettings:
    return get_settings()
