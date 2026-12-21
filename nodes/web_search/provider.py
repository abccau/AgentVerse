"""Provider-neutral configuration and evidence-only contracts for web search."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional


@dataclass(frozen=True)
class WebSearchConfig:
    """Environment-driven DDGS web search configuration (no credentials required)."""

    enabled: bool = False
    backend: str = "auto"
    max_results: int = 5
    timeout_s: float = 15.0
    max_retries: int = 1
    region: str = "us-en"

    @classmethod
    def from_env(cls) -> "WebSearchConfig":
        raw_enabled = os.getenv("WEB_SEARCH_ENABLED", "false").strip().lower()
        enabled = raw_enabled in ("1", "true", "yes", "on")
        backend = (os.getenv("DDGS_BACKEND") or "auto").strip() or "auto"
        region = (os.getenv("DDGS_REGION") or "us-en").strip() or "us-en"
        try:
            max_results = max(1, min(15, int(os.getenv("DDGS_MAX_RESULTS", "5"))))
        except ValueError:
            max_results = 5
        try:
            timeout_s = max(2.0, min(60.0, float(os.getenv("DDGS_TIMEOUT_S", "15"))))
        except ValueError:
            timeout_s = 15.0
        try:
            max_retries = max(0, min(2, int(os.getenv("DDGS_MAX_RETRIES", "1"))))
        except ValueError:
            max_retries = 1
        return cls(
            enabled=enabled,
            backend=backend,
            max_results=max_results,
            timeout_s=timeout_s,
            max_retries=max_retries,
            region=region,
        )


@dataclass(frozen=True)
class SearchRequest:
    """Minimal public search input — never carries private KB docs or arbitrary context."""

    query: str
    max_results: int = 5
    freshness: Optional[str] = None  # optional DDGS timelimit: 'd', 'w', 'm', 'y'


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str
    domain: Optional[str] = None
    published_at: Optional[str] = None
    rank: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
            "domain": self.domain,
            "published_at": self.published_at,
            "rank": self.rank,
            "reference_label": f"{self.title} ({self.url})" if self.title else self.url,
        }


@dataclass
class SearchResult:
    """Evidence-only result (no generated prose answer, model_id, or fake dates)."""

    status: Literal["success", "partial", "unavailable", "failed"]
    provider: str
    backend: Optional[str]
    retrieved_at: str
    query: str
    results: List[SearchHit] = field(default_factory=list)
    error_code: Optional[str] = None
    error_detail: Optional[str] = None


class WebSearchProvider(ABC):
    """Provider-neutral web search interface."""

    @abstractmethod
    def is_available(self) -> bool:
        """Return True only when enabled and required package is installed."""

    @abstractmethod
    async def search(self, request: SearchRequest) -> SearchResult:
        """Execute a bounded public web search returning normalized evidence only."""
