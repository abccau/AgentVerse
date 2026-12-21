"""Async Qdrant REST client targeting a private-LAN Qdrant server."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import httpx

from .base import SearchResult, VectorStore, VectorStoreError

logger = logging.getLogger("agentverse.rag.qdrant")


class QdrantVectorStore(VectorStore):
    """Qdrant vector store implementation using Qdrant's HTTP REST API."""

    def __init__(
        self,
        url: str,
        collection_name: str,
        api_key: Optional[str] = None,
        timeout_s: float = 30.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.url = url.rstrip("/")
        self.collection_name = collection_name.strip()
        self.api_key = api_key.strip() if api_key else None
        self.timeout_s = timeout_s
        self._transport = transport

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["api-key"] = self.api_key
        return headers

    def _client(self, timeout: Optional[float] = None) -> httpx.AsyncClient:
        total = timeout or self.timeout_s
        return httpx.AsyncClient(
            timeout=httpx.Timeout(timeout=total, connect=min(5.0, total)),
            headers=self._headers(),
            transport=self._transport,
            trust_env=False,  # Keep LAN traffic strictly off external proxies
        )

    def _col_url(self, suffix: str = "") -> str:
        return f"{self.url}/collections/{self.collection_name}{suffix}"

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        json_body: Optional[Dict[str, Any]] = None,
        allow_404: bool = False,
    ) -> httpx.Response:
        try:
            resp = await client.request(method, url, json=json_body)
        except httpx.TimeoutException as exc:
            raise VectorStoreError(
                f"Timed out communicating with Qdrant at {self.url}.", status_code=504
            ) from exc
        except httpx.ConnectError as exc:
            raise VectorStoreError(
                f"Unable to connect to Qdrant at {self.url}. Ensure Qdrant is running on the private LAN.",
                status_code=503,
            ) from exc
        except Exception as exc:
            raise VectorStoreError(f"Qdrant transport error: {exc}", status_code=502) from exc

        if allow_404 and resp.status_code == 404:
            return resp
        if resp.status_code >= 400:
            raise VectorStoreError(
                f"Qdrant API error ({method} HTTP {resp.status_code}): {resp.text[:300]}",
                status_code=502 if resp.status_code >= 500 else 400,
            )
        return resp

    async def check_health(self) -> Dict[str, Any]:
        """Check Qdrant server reachability and collection status."""
        try:
            async with self._client(timeout=5.0) as client:
                resp = await self._request(client, "GET", f"{self.url}/collections")
                collections = [c.get("name") for c in resp.json().get("result", {}).get("collections", [])]
                exists = self.collection_name in collections
                info = await self.get_collection_info() if exists else None
                return {
                    "reachable": True,
                    "url": self.url,
                    "collection": self.collection_name,
                    "collection_exists": exists,
                    "points_count": info.get("points_count", 0) if info else 0,
                    "vector_size": info.get("vector_size") if info else None,
                    "distance": info.get("distance") if info else None,
                }
        except VectorStoreError as exc:
            return {
                "reachable": False,
                "url": self.url,
                "collection": self.collection_name,
                "collection_exists": False,
                "error": str(exc),
            }

    async def collection_exists(self) -> bool:
        async with self._client() as client:
            resp = await self._request(client, "GET", self._col_url(), allow_404=True)
            return resp.status_code == 200

    async def get_collection_info(self) -> Optional[Dict[str, Any]]:
        async with self._client() as client:
            resp = await self._request(client, "GET", self._col_url(), allow_404=True)
            if resp.status_code == 404:
                return None
            result = resp.json().get("result", {})
            vectors_cfg = result.get("config", {}).get("params", {}).get("vectors", {})
            vector_size = vectors_cfg.get("size") if isinstance(vectors_cfg, dict) else None
            distance = vectors_cfg.get("distance") if isinstance(vectors_cfg, dict) else None
            return {
                "status": result.get("status", "unknown"),
                "points_count": result.get("points_count") or result.get("vectors_count") or 0,
                "indexed_vectors_count": result.get("indexed_vectors_count") or 0,
                "vector_size": vector_size,
                "distance": distance,
            }

    async def create_collection(self, vector_size: int, distance: str = "Cosine") -> None:
        if vector_size <= 0:
            raise VectorStoreError(f"Invalid vector_size={vector_size}.", status_code=400)
        body = {
            "vectors": {
                "size": vector_size,
                "distance": distance,
            }
        }
        async with self._client() as client:
            await self._request(client, "PUT", self._col_url(), json_body=body)
        logger.info(
            "Created Qdrant collection '%s' (dim=%d, distance=%s)",
            self.collection_name,
            vector_size,
            distance,
        )

    async def ensure_payload_indexes(self, fields: List[str]) -> None:
        async with self._client() as client:
            for field in fields:
                try:
                    await self._request(
                        client,
                        "PUT",
                        self._col_url("/index?wait=true"),
                        json_body={"field_name": field, "field_schema": "keyword"},
                    )
                except VectorStoreError as exc:
                    # Non-fatal if index already exists or backend omits index support
                    logger.debug("Skipping index creation for field '%s': %s", field, exc)

    async def upsert_points(self, points: List[Dict[str, Any]], batch_size: int = 100) -> None:
        if not points:
            return
        async with self._client() as client:
            for start in range(0, len(points), batch_size):
                batch = points[start : start + batch_size]
                await self._request(
                    client,
                    "PUT",
                    self._col_url("/points?wait=true"),
                    json_body={"points": batch},
                )

    async def search(
        self,
        query_vector: List[float],
        top_k: int = 5,
        score_threshold: Optional[float] = None,
        filter_dict: Optional[Dict[str, Any]] = None,
    ) -> List[SearchResult]:
        if not await self.collection_exists():
            return []

        body: Dict[str, Any] = {
            "vector": query_vector,
            "limit": top_k,
            "with_payload": True,
            "with_vector": False,
        }
        if score_threshold is not None:
            body["score_threshold"] = score_threshold
        if filter_dict:
            body["filter"] = filter_dict

        async with self._client() as client:
            resp = await self._request(
                client,
                "POST",
                self._col_url("/points/search"),
                json_body=body,
            )

        hits = resp.json().get("result", [])
        results: List[SearchResult] = []
        for hit in hits:
            payload = hit.get("payload") or {}
            text = payload.get("text", "")
            results.append(
                SearchResult(
                    point_id=str(hit.get("id", "")),
                    score=float(hit.get("score", 0.0)),
                    text=text,
                    payload=payload,
                )
            )
        return results

    async def _scroll_all(
        self,
        filter_dict: Optional[Dict[str, Any]] = None,
        limit_per_page: int = 250,
    ) -> List[Dict[str, Any]]:
        if not await self.collection_exists():
            return []

        all_points: List[Dict[str, Any]] = []
        offset: Any = None
        async with self._client() as client:
            while True:
                body: Dict[str, Any] = {
                    "limit": limit_per_page,
                    "with_payload": True,
                    "with_vector": False,
                }
                if filter_dict:
                    body["filter"] = filter_dict
                if offset is not None:
                    body["offset"] = offset
                resp = await self._request(client, "POST", self._col_url("/points/scroll"), json_body=body)
                result = resp.json().get("result", {})
                points = result.get("points", [])
                all_points.extend(points)
                offset = result.get("next_page_offset")
                if offset is None or not points:
                    break
        return all_points

    async def count_points(self, filter_dict: Optional[Dict[str, Any]] = None) -> int:
        if not await self.collection_exists():
            return 0
        body: Dict[str, Any] = {"exact": True}
        if filter_dict:
            body["filter"] = filter_dict
        async with self._client() as client:
            resp = await self._request(client, "POST", self._col_url("/points/count"), json_body=body)
        return int(resp.json().get("result", {}).get("count", 0))

    async def document_exists(
        self,
        document_id: str,
        content_hash: Optional[str] = None,
        organization: Optional[str] = None,
    ) -> bool:
        must: List[Dict[str, Any]] = [{"key": "document_id", "match": {"value": document_id}}]
        if content_hash:
            must.append({"key": "content_hash", "match": {"value": content_hash}})
        if organization:
            must.append({"key": "organization", "match": {"value": organization}})
        return (await self.count_points({"must": must})) > 0

    async def list_documents(self, filter_dict: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        points = await self._scroll_all(filter_dict=filter_dict)
        grouped: Dict[str, Dict[str, Any]] = {}

        for pt in points:
            payload = pt.get("payload") or {}
            doc_id = payload.get("document_id")
            if not doc_id:
                continue
            entry = grouped.get(doc_id)
            if entry is None:
                entry = {
                    "document_id": doc_id,
                    "document_name": payload.get("document_name", "unknown"),
                    "file_type": payload.get("file_type", ""),
                    "source": payload.get("source", ""),
                    "uploaded_at": payload.get("uploaded_at", ""),
                    "organization": payload.get("organization", "default"),
                    "department": payload.get("department", "general"),
                    "access_level": payload.get("access_level", "internal"),
                    "content_hash": payload.get("content_hash", ""),
                    "chunk_count": 0,
                    "pages": set(),
                }
                grouped[doc_id] = entry
            entry["chunk_count"] += 1
            page = payload.get("page_number")
            if isinstance(page, int):
                entry["pages"].add(page)

        documents: List[Dict[str, Any]] = []
        for entry in grouped.values():
            pages = sorted(entry.pop("pages"))
            entry["page_count"] = len(pages) if pages else None
            entry["pages"] = pages
            documents.append(entry)

        documents.sort(key=lambda d: d.get("uploaded_at", ""), reverse=True)
        return documents

    async def delete_by_document_id(
        self,
        document_id: str,
        organization: Optional[str] = None,
        filter_dict: Optional[Dict[str, Any]] = None,
    ) -> int:
        if not await self.collection_exists():
            return 0
        if filter_dict is not None:
            filt = filter_dict
        else:
            must: List[Dict[str, Any]] = [{"key": "document_id", "match": {"value": document_id}}]
            if organization:
                must.append({"key": "organization", "match": {"value": organization}})
            filt = {"must": must}

        existing = await self.count_points(filt)
        if existing == 0:
            return 0

        async with self._client() as client:
            await self._request(
                client,
                "POST",
                self._col_url("/points/delete?wait=true"),
                json_body={"filter": filt},
            )
        logger.info("Deleted %d chunk(s) for document_id='%s'", existing, document_id)
        return existing
