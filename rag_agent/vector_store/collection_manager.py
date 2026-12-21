"""Collection initialization and consistency checks for the vector store."""

from __future__ import annotations

import logging
from typing import Dict, Any

from .base import VectorStore, VectorStoreError

logger = logging.getLogger("agentverse.rag.collection")

INDEXED_PAYLOAD_FIELDS = [
    "document_id",
    "document_name",
    "file_type",
    "organization",
    "department",
    "access_level",
    "content_hash",
]


class CollectionManager:
    """Ensures the configured vector collection exists with matching vector dimensions."""

    def __init__(self, store: VectorStore, distance: str = "Cosine"):
        self.store = store
        self.distance = distance

    async def ensure_collection(self, embedding_dim: int) -> Dict[str, Any]:
        """Create collection with exact embedding_dim if missing; validate dimension if it exists."""
        if embedding_dim <= 0:
            raise VectorStoreError(f"Cannot initialize collection with invalid dimension {embedding_dim}.", 400)

        info = await self.store.get_collection_info()
        if info is None:
            await self.store.create_collection(vector_size=embedding_dim, distance=self.distance)
            await self.store.ensure_payload_indexes(INDEXED_PAYLOAD_FIELDS)
            return {"created": True, "vector_size": embedding_dim, "distance": self.distance}

        existing_dim = info.get("vector_size")
        if existing_dim is not None and int(existing_dim) != int(embedding_dim):
            raise VectorStoreError(
                f"Vector dimension mismatch in collection: existing collection uses {existing_dim}, "
                f"but embedding model returned {embedding_dim}. Use a different collection name "
                f"or recreate the collection to maintain consistency.",
                status_code=409,
            )

        return {
            "created": False,
            "vector_size": existing_dim or embedding_dim,
            "distance": info.get("distance") or self.distance,
            "points_count": info.get("points_count", 0),
        }
