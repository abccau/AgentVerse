"""Semantic similarity retriever backed by EmbeddingService and VectorStore."""

from __future__ import annotations

import logging
from typing import List, Optional

from ..embeddings.embedding_service import EmbeddingService
from ..ingestion.preprocessing import clean_query
from ..security.access_control import AccessContext, fingerprint_text
from ..vector_store.base import SearchResult, VectorStore

logger = logging.getLogger("agentverse.rag.retrieval")


class SemanticRetriever:
    """Embeds a natural-language query and retrieves relevant, authorized chunks."""

    def __init__(
        self,
        embedding_service: EmbeddingService,
        vector_store: VectorStore,
        default_top_k: int = 5,
        default_score_threshold: float = 0.35,
    ):
        self.embedding_service = embedding_service
        self.vector_store = vector_store
        self.default_top_k = default_top_k
        self.default_score_threshold = default_score_threshold

    async def retrieve(
        self,
        query: str,
        top_k: Optional[int] = None,
        score_threshold: Optional[float] = None,
        document_ids: Optional[List[str]] = None,
        access_context: Optional[AccessContext] = None,
    ) -> List[SearchResult]:
        cleaned = clean_query(query)
        if not cleaned:
            raise ValueError("Query cannot be empty.")

        k = top_k if top_k is not None else self.default_top_k
        threshold = score_threshold if score_threshold is not None else self.default_score_threshold

        # Privacy-safe log (hash instead of raw query text)
        logger.info(
            "Semantic retrieval started (query_hash=%s, top_k=%d, threshold=%.2f, doc_filter_count=%d)",
            fingerprint_text(cleaned),
            k,
            threshold,
            len(document_ids or []),
        )

        query_vector = await self.embedding_service.embed_query(cleaned)

        filter_dict = None
        if access_context is not None:
            filter_dict = access_context.to_qdrant_filter(document_ids=document_ids)
        elif document_ids:
            clean_ids = [d.strip() for d in document_ids if d.strip()]
            if clean_ids:
                filter_dict = {"must": [{"key": "document_id", "match": {"any": clean_ids}}]}

        # Fetch slightly more than k when deduplicating downstream
        fetch_limit = min(max(k * 2, k), 50)
        results = await self.vector_store.search(
            query_vector=query_vector,
            top_k=fetch_limit,
            score_threshold=threshold if threshold > 0 else None,
            filter_dict=filter_dict,
        )

        # Secondary defensive threshold filter & descending sort
        filtered = [r for r in results if r.score >= threshold and (r.text or "").strip()]
        filtered.sort(key=lambda r: r.score, reverse=True)
        logger.info(
            "Semantic retrieval finished (query_hash=%s, candidates=%d, kept=%d)",
            fingerprint_text(cleaned),
            len(results),
            len(filtered),
        )
        return filtered
