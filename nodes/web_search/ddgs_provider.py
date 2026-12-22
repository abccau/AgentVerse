"""DDGS metasearch adapter using the maintained `ddgs` package (evidence only)."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable, List, Optional
from urllib.parse import urlparse, urlunparse

from .provider import SearchHit, SearchRequest, SearchResult, WebSearchConfig, WebSearchProvider

logger = logging.getLogger("agentverse.web_search.ddgs")

PROVIDER_NAME = "ddgs"
MAX_ALLOWED_RESULTS = 15
ALLOWED_FRESHNESS = {"d", "w", "m", "y"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _canonicalize_url(raw_url: str) -> Optional[str]:
    """Validates HTTP(S) URL and returns canonical form for deduplication."""
    if not raw_url or not isinstance(raw_url, str):
        return None
    url = raw_url.strip()
    try:
        parsed = urlparse(url)
    except Exception:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((scheme, netloc, path, parsed.params, parsed.query, ""))


def _extract_domain(url: str) -> Optional[str]:
    try:
        return urlparse(url).hostname or None
    except Exception:
        return None


def _normalize_raw_results(raw_items: Any, max_results: int) -> List[SearchHit]:
    hits: List[SearchHit] = []
    seen_canonical: set[str] = set()
    if not isinstance(raw_items, list):
        return hits

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_url = str(item.get("href") or item.get("url") or "").strip()
        canonical = _canonicalize_url(raw_url)
        if not canonical or canonical in seen_canonical:
            continue
        seen_canonical.add(canonical)

        domain = _extract_domain(raw_url)
        title = str(item.get("title") or domain or raw_url).strip()
        snippet = str(item.get("body") or item.get("snippet") or "").strip()
        # DDGS text results generally omit reliable publication dates; never fabricate one
        raw_pub = item.get("published_at") or item.get("date")
        published_at = str(raw_pub).strip() if isinstance(raw_pub, str) and raw_pub.strip() else None

        hits.append(
            SearchHit(
                title=title,
                url=raw_url,
                snippet=snippet,
                domain=domain,
                published_at=published_at,
                rank=len(hits) + 1,
            )
        )
        if len(hits) >= max_results:
            break
    return hits


def _classify_error(exc: Exception) -> tuple[str, str]:
    msg = str(exc) or exc.__class__.__name__
    lower = msg.lower()
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or "timeout" in lower or "timed out" in lower:
        return "TIMEOUT", "DDGS search timed out."
    if "429" in lower or "ratelimit" in lower or "rate limit" in lower or "too many requests" in lower:
        return "RATE_LIMITED", "DDGS search was throttled by an upstream engine."
    if "no results" in lower:
        return "NO_RESULTS", "DDGS returned no results."
    return "PROVIDER_ERROR", f"DDGS search error: {exc.__class__.__name__}"


class DDGSWebSearchProvider(WebSearchProvider):
    """Async wrapper around synchronous `ddgs.DDGS.text` returning normalized evidence."""

    def __init__(
        self,
        config: Optional[WebSearchConfig] = None,
        search_fn: Optional[Callable[..., List[dict]]] = None,
    ):
        self.config = config or WebSearchConfig.from_env()
        self._search_fn = search_fn

    def _package_installed(self) -> bool:
        return importlib.util.find_spec("ddgs") is not None

    def is_available(self) -> bool:
        if not self.config.enabled:
            return False
        if self._search_fn is None and not self._package_installed():
            return False
        return True

    def _run_sync_search(
        self,
        query: str,
        max_results: int,
        freshness: Optional[str],
    ) -> List[dict]:
        if self._search_fn is not None:
            return self._search_fn(
                query=query,
                max_results=max_results,
                backend=self.config.backend,
                timelimit=freshness,
                region=self.config.region,
            )
        from ddgs import DDGS

        kwargs: dict[str, Any] = {
            "region": self.config.region,
            "safesearch": "moderate",
            "max_results": max_results,
            "backend": self.config.backend,
        }
        if freshness in ALLOWED_FRESHNESS:
            kwargs["timelimit"] = freshness

        with DDGS(timeout=max(1, int(self.config.timeout_s))) as client:
            try:
                text_results = list(client.text(query, **kwargs) or [])
                if text_results:
                    return text_results
            except Exception as exc:
                code, _ = _classify_error(exc)
                if code != "NO_RESULTS":
                    raise
            news_kwargs = dict(kwargs)
            news_kwargs["backend"] = "auto"
            return list(client.news(query, **news_kwargs) or [])

    async def search(self, request: SearchRequest) -> SearchResult:
        query = (request.query or "").strip()
        retrieved_at = _utc_now_iso()
        backend_label = self.config.backend or "auto"

        if not self.config.enabled:
            return SearchResult(
                status="unavailable",
                provider=PROVIDER_NAME,
                backend=backend_label,
                retrieved_at=retrieved_at,
                query=query,
                results=[],
                error_code="NOT_CONFIGURED",
                error_detail="DDGS web search is disabled (set WEB_SEARCH_ENABLED=true).",
            )

        if self._search_fn is None and not self._package_installed():
            return SearchResult(
                status="unavailable",
                provider=PROVIDER_NAME,
                backend=backend_label,
                retrieved_at=retrieved_at,
                query=query,
                results=[],
                error_code="PACKAGE_MISSING",
                error_detail="The 'ddgs' package is not installed. Run: pip install ddgs",
            )

        if not query:
            return SearchResult(
                status="failed",
                provider=PROVIDER_NAME,
                backend=backend_label,
                retrieved_at=retrieved_at,
                query="",
                results=[],
                error_code="EMPTY_QUERY",
                error_detail="Search query cannot be empty.",
            )

        bounded_max = max(1, min(MAX_ALLOWED_RESULTS, int(request.max_results or self.config.max_results)))
        bounded_max = min(bounded_max, self.config.max_results)
        freshness = request.freshness.strip().lower() if isinstance(request.freshness, str) else None
        if freshness not in ALLOWED_FRESHNESS:
            freshness = None

        attempts = 1 + self.config.max_retries
        last_code = "PROVIDER_ERROR"
        last_detail = "DDGS search failed."
        t0 = time.perf_counter()

        for attempt in range(attempts):
            try:
                raw_items = await asyncio.wait_for(
                    asyncio.to_thread(self._run_sync_search, query, bounded_max, freshness),
                    timeout=self.config.timeout_s,
                )
                hits = _normalize_raw_results(raw_items, bounded_max)
                latency_ms = round((time.perf_counter() - t0) * 1000, 1)

                if not hits:
                    last_code = "NO_RESULTS"
                    last_detail = "DDGS returned no usable HTTP(S) results."
                    if attempt + 1 < attempts:
                        logger.info(
                            "DDGS search attempt %d/%d yielded no usable HTTP(S) results; retrying (backend=%s, latency=%.1fms)",
                            attempt + 1,
                            attempts,
                            backend_label,
                            latency_ms,
                        )
                        continue
                    logger.info(
                        "DDGS search completed with no usable results (backend=%s, latency=%.1fms)",
                        backend_label,
                        latency_ms,
                    )
                    return SearchResult(
                        status="partial",
                        provider=PROVIDER_NAME,
                        backend=backend_label,
                        retrieved_at=_utc_now_iso(),
                        query=query,
                        results=[],
                        error_code="NO_RESULTS",
                        error_detail=last_detail,
                    )

                logger.info(
                    "DDGS search succeeded (backend=%s, results=%d, latency=%.1fms)",
                    backend_label,
                    len(hits),
                    latency_ms,
                )
                return SearchResult(
                    status="success",
                    provider=PROVIDER_NAME,
                    backend=backend_label,
                    retrieved_at=_utc_now_iso(),
                    query=query,
                    results=hits,
                )
            except Exception as exc:
                last_code, last_detail = _classify_error(exc)
                latency_ms = round((time.perf_counter() - t0) * 1000, 1)
                logger.warning(
                    "DDGS search attempt %d/%d failed (code=%s, latency=%.1fms)",
                    attempt + 1,
                    attempts,
                    last_code,
                    latency_ms,
                )
                if last_code == "RATE_LIMITED":
                    break

        if last_code == "NO_RESULTS":
            return SearchResult(
                status="partial",
                provider=PROVIDER_NAME,
                backend=backend_label,
                retrieved_at=_utc_now_iso(),
                query=query,
                results=[],
                error_code="NO_RESULTS",
                error_detail=last_detail,
            )

        return SearchResult(
            status="failed",
            provider=PROVIDER_NAME,
            backend=backend_label,
            retrieved_at=_utc_now_iso(),
            query=query,
            results=[],
            error_code=last_code,
            error_detail=last_detail,
        )
