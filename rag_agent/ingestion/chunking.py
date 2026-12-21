"""Configurable, boundary-aware text chunking with overlap and rich metadata."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .document_loader import LoadedDocument
from .text_extractor import ExtractedSegment

# Namespace UUID for deterministic Qdrant point IDs per chunk
_CHUNK_UUID_NAMESPACE = uuid.UUID("7f3d0b5e-6a8f-4f92-92d4-3c1a2e8b4d10")


@dataclass
class DocumentChunk:
    """A single chunk ready for embedding and vector-store insertion."""

    chunk_id: str
    point_id: str
    document_id: str
    document_name: str
    file_type: str
    text: str
    chunk_index: int
    page_number: Optional[int]
    section: Optional[str]
    source: str
    uploaded_at: str
    organization: str
    department: str
    access_level: str
    content_hash: str
    extra_metadata: Dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> Dict[str, Any]:
        """Serialize chunk text and metadata into a Qdrant point payload."""
        payload: Dict[str, Any] = {
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "document_name": self.document_name,
            "file_type": self.file_type,
            "text": self.text,
            "chunk_index": self.chunk_index,
            "page_number": self.page_number,
            "section": self.section,
            "source": self.source,
            "uploaded_at": self.uploaded_at,
            "organization": self.organization,
            "department": self.department,
            "access_level": self.access_level,
            "content_hash": self.content_hash,
        }
        if self.extra_metadata:
            payload["extra_metadata"] = self.extra_metadata
        return payload


def _split_text_with_overlap(text: str, chunk_size: int, chunk_overlap: int) -> List[str]:
    """Split text preferring paragraph, line, and sentence boundaries while preserving overlap."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    separators = ("\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " ")
    chunks: List[str] = []
    start = 0
    total = len(text)

    while start < total:
        end = min(start + chunk_size, total)
        if end < total:
            # Look backward from end for the cleanest boundary (not too close to start)
            min_cut = start + max(int(chunk_size * 0.4), 1)
            cut = -1
            for sep in separators:
                pos = text.rfind(sep, min_cut, end)
                if pos != -1:
                    cut = pos + len(sep)
                    break
            if cut > start:
                end = cut

        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)

        if end >= total:
            break

        next_start = max(end - chunk_overlap, start + 1)
        # Advance next_start to avoid cutting in the middle of a word if possible
        if next_start > 0 and next_start < total and not text[next_start - 1].isspace():
            ws_pos = text.find(" ", next_start, min(next_start + 40, end))
            if ws_pos != -1:
                next_start = ws_pos + 1
        start = next_start

    return chunks


def chunk_document(
    document: LoadedDocument,
    segments: List[ExtractedSegment],
    chunk_size: int = 900,
    chunk_overlap: int = 150,
) -> List[DocumentChunk]:
    """Convert extracted segments into overlapping DocumentChunk instances with metadata."""
    if chunk_size < 50:
        raise ValueError("chunk_size must be at least 50 characters.")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be >= 0 and strictly less than chunk_size.")

    chunks: List[DocumentChunk] = []
    chunk_index = 0

    for seg in segments:
        pieces = _split_text_with_overlap(seg.text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        for piece in pieces:
            chunk_id = f"{document.document_id}_c{chunk_index:04d}"
            point_id = str(uuid.uuid5(_CHUNK_UUID_NAMESPACE, chunk_id))
            chunks.append(
                DocumentChunk(
                    chunk_id=chunk_id,
                    point_id=point_id,
                    document_id=document.document_id,
                    document_name=document.document_name,
                    file_type=document.file_type,
                    text=piece,
                    chunk_index=chunk_index,
                    page_number=seg.page_number,
                    section=seg.section,
                    source=document.source,
                    uploaded_at=document.uploaded_at,
                    organization=document.organization,
                    department=document.department,
                    access_level=document.access_level,
                    content_hash=document.content_hash,
                    extra_metadata=dict(document.extra_metadata),
                )
            )
            chunk_index += 1

    return chunks
