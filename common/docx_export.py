"""Shared Word (.docx) report export utility for AgentVerse report-producing services."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXPORT_DIR = PROJECT_ROOT / "exports" / "reports"


def _slugify(text: str, max_len: int = 48) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", (text or "report").strip().lower()).strip("_")
    return (cleaned or "report")[:max_len]


def _format_source_line(source: Any) -> str:
    if isinstance(source, dict):
        label = source.get("reference_label") or source.get("title") or source.get("document_name") or ""
        url = source.get("url") or source.get("link") or ""
        if label and url:
            return f"{label} — {url}"
        return str(label or url or source)
    return str(source)


def generate_report_docx(
    *,
    title: str,
    report_markdown: str,
    sources: Optional[Sequence[Any]] = None,
    output_dir: Optional[str] = None,
    filename: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Renders a formal report (simple markdown headings, bullets, paragraphs) and
    any actual supplied citations into a .docx file.
    Never invents citations. Requires python-docx.
    """
    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError(
            "python-docx is required for DOCX report export. Install with: pip install python-docx"
        ) from exc

    target_dir = Path(output_dir) if output_dir else DEFAULT_EXPORT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    if filename:
        safe_name = os.path.basename(filename)
        if not safe_name.lower().endswith(".docx"):
            safe_name = f"{safe_name}.docx"
    else:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        safe_name = f"{_slugify(title)}_{stamp}.docx"

    out_path = target_dir / safe_name
    doc = Document()

    doc.add_heading(title.strip() or "Report", level=0)

    # Render markdown-like content cleanly into Word paragraphs/headings/bullets
    in_code_block = False
    for raw_line in (report_markdown or "").splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()

        if stripped.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block:
            doc.add_paragraph(line)
            continue
        if not stripped:
            continue

        heading_match = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading_match:
            level = min(4, len(heading_match.group(1)))
            doc.add_heading(heading_match.group(2).strip(), level=level)
            continue

        bullet_match = re.match(r"^[-*•]\s+(.*)$", stripped)
        if bullet_match:
            doc.add_paragraph(bullet_match.group(1).strip(), style="List Bullet")
            continue

        numbered_match = re.match(r"^\d+\.\s+(.*)$", stripped)
        if numbered_match:
            doc.add_paragraph(numbered_match.group(1).strip(), style="List Number")
            continue

        doc.add_paragraph(stripped)

    actual_sources: List[str] = []
    for s in sources or []:
        formatted = _format_source_line(s).strip()
        if formatted and formatted not in actual_sources:
            actual_sources.append(formatted)

    if actual_sources:
        doc.add_heading("Sources & Citations", level=1)
        for src in actual_sources:
            doc.add_paragraph(src, style="List Bullet")

    doc.save(str(out_path))
    size_bytes = out_path.stat().st_size

    return {
        "file_path": str(out_path),
        "filename": safe_name,
        "size_bytes": size_bytes,
        "sources_count": len(actual_sources),
    }
