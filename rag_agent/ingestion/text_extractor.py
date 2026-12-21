"""Text extraction for PDF, DOCX, TXT, MD, and CSV documents."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from typing import List, Optional

from .document_loader import LoadedDocument
from .preprocessing import clean_text


class DocumentExtractionError(ValueError):
    """Raised when text cannot be extracted or the document contains no readable content."""


@dataclass
class ExtractedSegment:
    """Logical unit of extracted text preserving provenance (page or section)."""

    text: str
    page_number: Optional[int] = None
    section: Optional[str] = None


def _decode_bytes(content: bytes) -> str:
    """Decode text bytes using UTF-8 with safe fallback encodings."""
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="replace")


def _extract_pdf(content: bytes, doc_name: str) -> List[ExtractedSegment]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise DocumentExtractionError("pypdf library is required for PDF extraction.") from exc

    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            try:
                decrypt_result = reader.decrypt("")
                if decrypt_result == 0:
                    raise DocumentExtractionError(f"PDF '{doc_name}' is password-protected and cannot be read.")
            except DocumentExtractionError:
                raise
            except Exception as exc:
                raise DocumentExtractionError(f"PDF '{doc_name}' is encrypted and unreadable.") from exc

        segments: List[ExtractedSegment] = []
        for idx, page in enumerate(reader.pages, start=1):
            raw = page.extract_text() or ""
            cleaned = clean_text(raw)
            if cleaned:
                segments.append(ExtractedSegment(text=cleaned, page_number=idx))
        return segments
    except DocumentExtractionError:
        raise
    except Exception as exc:
        raise DocumentExtractionError(f"Failed to read PDF '{doc_name}': {exc}") from exc


def _extract_docx(content: bytes, doc_name: str) -> List[ExtractedSegment]:
    try:
        from docx import Document
    except ImportError as exc:
        raise DocumentExtractionError("python-docx library is required for DOCX extraction.") from exc

    try:
        doc = Document(io.BytesIO(content))
    except Exception as exc:
        raise DocumentExtractionError(f"Failed to read DOCX '{doc_name}': {exc}") from exc

    segments: List[ExtractedSegment] = []
    current_section: Optional[str] = None
    buffer: List[str] = []

    def flush() -> None:
        if buffer:
            cleaned = clean_text("\n".join(buffer))
            if cleaned:
                segments.append(ExtractedSegment(text=cleaned, page_number=None, section=current_section))
            buffer.clear()

    # Iterate paragraphs and tables in document order via XML body
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = (para.text or "").strip()
            if not text:
                continue
            style_name = (para.style.name if para.style and para.style.name else "").lower()
            if style_name.startswith("heading") or style_name == "title":
                flush()
                current_section = text[:160]
                buffer.append(text)
            else:
                buffer.append(text)
        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            rows_text: List[str] = []
            for row in table.rows:
                cells = [clean_text(c.text).replace("\n", " ") for c in row.cells]
                if any(cells):
                    rows_text.append(" | ".join(cells))
            if rows_text:
                buffer.append("\n".join(rows_text))

    flush()
    return segments


def _extract_markdown(content: bytes) -> List[ExtractedSegment]:
    text = _decode_bytes(content)
    lines = text.splitlines()
    segments: List[ExtractedSegment] = []
    current_section: Optional[str] = None
    buffer: List[str] = []
    heading_re = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)$")

    def flush() -> None:
        if buffer:
            cleaned = clean_text("\n".join(buffer))
            if cleaned:
                segments.append(ExtractedSegment(text=cleaned, page_number=None, section=current_section))
            buffer.clear()

    for line in lines:
        match = heading_re.match(line)
        if match:
            flush()
            current_section = match.group(2).strip()[:160]
            buffer.append(match.group(2).strip())
        else:
            buffer.append(line)
    flush()
    return segments


def _extract_txt(content: bytes) -> List[ExtractedSegment]:
    cleaned = clean_text(_decode_bytes(content))
    if not cleaned:
        return []
    return [ExtractedSegment(text=cleaned, page_number=None, section=None)]


def _extract_csv(content: bytes, doc_name: str, rows_per_segment: int = 20) -> List[ExtractedSegment]:
    text = _decode_bytes(content)
    if not text.strip():
        return []
    try:
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(io.StringIO(text), dialect)
        rows = [r for r in reader if any(cell.strip() for cell in r)]
    except Exception as exc:
        raise DocumentExtractionError(f"Failed to parse CSV '{doc_name}': {exc}") from exc

    if not rows:
        return []

    headers = [h.strip() for h in rows[0]]
    data_rows = rows[1:] if len(rows) > 1 else rows
    has_header = len(rows) > 1

    segments: List[ExtractedSegment] = []
    for start in range(0, len(data_rows), rows_per_segment):
        batch = data_rows[start : start + rows_per_segment]
        formatted_lines: List[str] = []
        for offset, row in enumerate(batch, start=start + 1):
            if has_header:
                pairs = [
                    f"{headers[i] if i < len(headers) and headers[i] else f'col_{i+1}'}: {val.strip()}"
                    for i, val in enumerate(row)
                    if val.strip()
                ]
                formatted_lines.append(f"Row {offset}: " + "; ".join(pairs))
            else:
                formatted_lines.append(f"Row {offset}: " + " | ".join(v.strip() for v in row))
        cleaned = clean_text("\n".join(formatted_lines))
        if cleaned:
            end_row = start + len(batch)
            segments.append(
                ExtractedSegment(
                    text=cleaned,
                    page_number=None,
                    section=f"Rows {start + 1}-{end_row}",
                )
            )
    return segments


def extract_segments(document: LoadedDocument) -> List[ExtractedSegment]:
    """Extract cleaned text segments with provenance from a LoadedDocument."""
    ft = document.file_type.lower().lstrip(".")
    if ft == "pdf":
        segments = _extract_pdf(document.content, document.document_name)
    elif ft == "docx":
        segments = _extract_docx(document.content, document.document_name)
    elif ft == "md":
        segments = _extract_markdown(document.content)
    elif ft == "txt":
        segments = _extract_txt(document.content)
    elif ft == "csv":
        segments = _extract_csv(document.content, document.document_name)
    else:
        raise DocumentExtractionError(f"Unsupported file type '{ft}' for extraction.")

    if not segments:
        raise DocumentExtractionError(
            f"No readable text could be extracted from '{document.document_name}'. "
            "The file may be empty, corrupted, or contain scanned images without embedded text."
        )
    return segments
