"""Text cleaning and normalization utilities for ingested documents."""

from __future__ import annotations

import re
import unicodedata

# Remove ASCII control characters except newline, carriage return, and tab
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Collapse multiple horizontal whitespace characters
_MULTI_SPACE_RE = re.compile(r"[ \t\f\v]+")
# Collapse 3+ consecutive newlines down to 2 (preserve paragraph breaks)
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
# Fix hyphenated line-breaks commonly introduced by PDF extractors (e.g., "infor-\nmation")
_HYPHEN_BREAK_RE = re.compile(r"([A-Za-z])-\n([A-Za-z])")
# Remove zero-width / BOM artifacts
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")


def clean_text(text: str) -> str:
    """Normalize extracted document text while keeping structural paragraph boundaries."""
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text)
    value = _ZERO_WIDTH_RE.sub("", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = _CONTROL_CHARS_RE.sub("", value)
    value = _HYPHEN_BREAK_RE.sub(r"\1\2", value)

    lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in value.split("\n")]
    value = "\n".join(lines)
    value = _MULTI_NEWLINE_RE.sub("\n\n", value)
    return value.strip()


def clean_query(query: str) -> str:
    """Normalize a user query without altering semantic meaning."""
    if not query:
        return ""
    value = unicodedata.normalize("NFKC", query)
    value = _ZERO_WIDTH_RE.sub("", value)
    value = _CONTROL_CHARS_RE.sub(" ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()
