"""FastAPI router and Pydantic schemas for the RAG Agent."""

from .routes import get_rag_agent, router
from .schemas import (
    DeleteDocumentResponse,
    DocumentListResponse,
    DocumentSummary,
    IngestFileResult,
    IngestResponse,
    RAGHealthResponse,
    RAGQueryRequest,
    RAGQueryResponse,
    SourceReference,
)

__all__ = [
    "DeleteDocumentResponse",
    "DocumentListResponse",
    "DocumentSummary",
    "IngestFileResult",
    "IngestResponse",
    "RAGHealthResponse",
    "RAGQueryRequest",
    "RAGQueryResponse",
    "SourceReference",
    "get_rag_agent",
    "router",
]
