"""Semantic retrieval and context assembly modules."""

from .context_builder import BuiltContext, SourceCitation, build_context, deduplicate_results
from .retriever import SemanticRetriever

__all__ = [
    "BuiltContext",
    "SemanticRetriever",
    "SourceCitation",
    "build_context",
    "deduplicate_results",
]
