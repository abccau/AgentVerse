"""Document validation, sanitization, and metadata loading."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional, Tuple


class DocumentValidationError(ValueError):
    """Raised when an uploaded document fails format, size, or integrity checks."""


@dataclass
class LoadedDocument:
    """Validated raw document ready for text extraction."""

    document_id: str
    document_name: str
    file_type: str
    content: bytes
    content_hash: str
    size_bytes: int
    source: str
    uploaded_at: str
    organization: str = "default"
    department: str = "general"
    access_level: str = "internal"
    extra_metadata: Dict[str, str] = field(default_factory=dict)


def sanitize_filename(filename: str) -> str:
    """Strip directory traversal components and unsafe characters from filenames."""
    base = os.path.basename((filename or "").replace("\\", "/")).strip()
    if not base or base in (".", ".."):
        raise DocumentValidationError("Invalid or empty filename.")
    # Preserve readable alphanumeric, dots, dashes, underscores, spaces
    cleaned = re.sub(r"[^\w.\- ()]", "_", base).strip()
    if not cleaned:
        raise DocumentValidationError("Filename contains no valid characters.")
    return cleaned[:255]


def compute_content_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def generate_document_id(content_hash: str, organization: str = "default") -> str:
    """Deterministic ID per (organization, content hash) to prevent duplicate ingestion."""
    raw = f"{organization.strip().lower()}:{content_hash}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"doc_{digest[:24]}"


def load_document_bytes(
    filename: str,
    content: bytes,
    allowed_extensions: Tuple[str, ...] = (".pdf", ".docx", ".txt", ".md", ".csv"),
    max_file_size_bytes: int = 25 * 1024 * 1024,
    source: str = "upload",
    organization: str = "default",
    department: str = "general",
    access_level: str = "internal",
    extra_metadata: Optional[Dict[str, str]] = None,
) -> LoadedDocument:
    """Validate uploaded bytes and construct a LoadedDocument."""
    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()

    normalized_allowed = tuple(e.lower() if e.startswith(".") else f".{e.lower()}" for e in allowed_extensions)
    if ext not in normalized_allowed:
        raise DocumentValidationError(
            f"Unsupported file format '{ext or 'unknown'}' for '{safe_name}'. "
            f"Allowed formats: {', '.join(normalized_allowed)}"
        )

    if not content:
        raise DocumentValidationError(f"Document '{safe_name}' is empty (0 bytes).")

    size_bytes = len(content)
    if size_bytes > max_file_size_bytes:
        limit_mb = round(max_file_size_bytes / (1024 * 1024), 2)
        raise DocumentValidationError(
            f"Document '{safe_name}' exceeds maximum allowed size of {limit_mb} MB."
        )

    content_hash = compute_content_hash(content)
    org = (organization or "default").strip()
    dept = (department or "general").strip().lower()
    lvl = (access_level or "internal").strip().lower()
    if lvl not in ("public", "internal", "confidential", "restricted"):
        raise DocumentValidationError(
            f"Invalid access_level '{access_level}'. Must be public, internal, confidential, or restricted."
        )

    doc_id = generate_document_id(content_hash, organization=org)
    uploaded_at = datetime.now(timezone.utc).isoformat()

    return LoadedDocument(
        document_id=doc_id,
        document_name=safe_name,
        file_type=ext.lstrip("."),
        content=content,
        content_hash=content_hash,
        size_bytes=size_bytes,
        source=source or safe_name,
        uploaded_at=uploaded_at,
        organization=org,
        department=dept,
        access_level=lvl,
        extra_metadata=dict(extra_metadata or {}),
    )


def load_document_path(
    file_path: str | Path,
    allowed_extensions: Tuple[str, ...] = (".pdf", ".docx", ".txt", ".md", ".csv"),
    max_file_size_bytes: int = 25 * 1024 * 1024,
    organization: str = "default",
    department: str = "general",
    access_level: str = "internal",
    extra_metadata: Optional[Dict[str, str]] = None,
) -> LoadedDocument:
    """Load and validate a document from the local filesystem."""
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        raise DocumentValidationError(f"Document file not found: {path.name}")
    content = path.read_bytes()
    return load_document_bytes(
        filename=path.name,
        content=content,
        allowed_extensions=allowed_extensions,
        max_file_size_bytes=max_file_size_bytes,
        source=str(path.name),
        organization=organization,
        department=department,
        access_level=access_level,
        extra_metadata=extra_metadata,
    )
