"""Abstract vector store interface so Qdrant can be swapped without redesigning AgentVerse."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


class VectorStoreError(RuntimeError):
    """Raised when vector database operations fail or the DB is unreachable."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class SearchResult:
    """Single semantic search hit returned by a VectorStore."""

    point_id: str
    score: float
    text: str
    payload: Dict[str, Any] = field(default_factory=dict)


class VectorStore(ABC):
    """Minimal contract for a pluggable vector database."""

    @abstractmethod
    async def check_health(self) -> Dict[str, Any]:
        """Return connectivity and collection health status."""

    @abstractmethod
    async def collection_exists(self) -> bool:
        """Return True if the target collection exists."""

    @abstractmethod
    async def get_collection_info(self) -> Optional[Dict[str, Any]]:
        """Return metadata for the target collection, or None if missing."""

    @abstractmethod
    async def create_collection(self, vector_size: int, distance: str = "Cosine") -> None:
        """Create the collection configured for vector_size and distance metric."""

    @abstractmethod
    async def ensure_payload_indexes(self, fields: List[str]) -> None:
        """Create keyword payload indexes for efficient filtering."""

    @abstractmethod
    async def upsert_points(self, points: List[Dict[str, Any]]) -> None:
        """Insert or update vectors with payloads."""

    @abstractmethod
    async def search(
        self,
        query_vector: List[float],
        top_k: int = 5,
        score_threshold: Optional[float] = None,
        filter_dict: Optional[Dict[str, Any]] = None,
    ) -> List[SearchResult]:
        """Perform semantic similarity search."""

    @abstractmethod
    async def document_exists(self, document_id: str, content_hash: Optional[str] = None) -> bool:
        """Return True if a document with the given ID (and optional hash) is already indexed."""

    @abstractmethod
    async def list_documents(self, filter_dict: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Return aggregated document summaries stored in the collection."""

    @abstractmethod
    async def delete_by_document_id(
        self,
        document_id: str,
        organization: Optional[str] = None,
        filter_dict: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Delete all chunks belonging to document_id within caller scope and return count removed."""
