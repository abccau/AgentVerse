"""Vector store integration layer (Qdrant REST API behind a swappable interface)."""

from .base import SearchResult, VectorStore, VectorStoreError
from .collection_manager import CollectionManager
from .qdrant_client import QdrantVectorStore

__all__ = [
    "CollectionManager",
    "QdrantVectorStore",
    "SearchResult",
    "VectorStore",
    "VectorStoreError",
]
