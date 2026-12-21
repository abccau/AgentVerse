"""Deduplicates retrieved chunks and builds structured, citation-preserving context."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Set

from ..vector_store.base import SearchResult

_WORD_RE = re.compile(r"[a-z0-9]+")


@dataclass
class SourceCitation:
    """Structured citation metadata returned to callers and UI."""

    source_index: int
    document_id: str
    document_name: str
    file_type: str
    page_number: Optional[int]
    section: Optional[str]
    chunk_id: str
    chunk_index: int
    score: float
    snippet: str
    reference_label: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BuiltContext:
    """Structured LLM context plus aligned source citations."""

    formatted_context: str
    citations: List[SourceCitation] = field(default_factory=list)
    used_results: List[SearchResult] = field(default_factory=list)


def _token_set(text: str) -> Set[str]:
    return set(_WORD_RE.findall(text.lower()))


def _jaccard_similarity(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def _is_redundant(candidate_text: str, kept_texts: List[str], kept_tokens: List[Set[str]], threshold: float) -> bool:
    norm_cand = " ".join(candidate_text.lower().split())
    cand_tokens = _token_set(norm_cand)
    if not norm_cand:
        return True

    for existing_norm, existing_tokens in zip(kept_texts, kept_tokens):
        if norm_cand == existing_norm:
            return True
        if len(norm_cand) > 40 and norm_cand in existing_norm:
            return True
        if _jaccard_similarity(cand_tokens, existing_tokens) >= threshold:
            return True
    return False


def deduplicate_results(
    results: List[SearchResult],
    max_results: int = 5,
    similarity_threshold: float = 0.9,
) -> List[SearchResult]:
    """Remove duplicate or heavily overlapping chunks while preserving highest-scoring order."""
    kept: List[SearchResult] = []
    kept_norms: List[str] = []
    kept_tokens: List[Set[str]] = []
    seen_chunk_ids: Set[str] = set()

    for res in results:
        chunk_id = str(res.payload.get("chunk_id") or res.point_id)
        if chunk_id in seen_chunk_ids:
            continue
        text = (res.text or "").strip()
        if not text:
            continue
        if _is_redundant(text, kept_norms, kept_tokens, threshold=similarity_threshold):
            continue
        kept.append(res)
        seen_chunk_ids.add(chunk_id)
        norm = " ".join(text.lower().split())
        kept_norms.append(norm)
        kept_tokens.append(_token_set(norm))
        if len(kept) >= max_results:
            break
    return kept


def _format_reference_label(document_name: str, page_number: Optional[int], section: Optional[str]) -> str:
    parts = [document_name]
    if isinstance(page_number, int) and page_number > 0:
        parts.append(f"Page {page_number}")
    if section:
        parts.append(str(section))
    return ", ".join(parts)


def build_context(
    results: List[SearchResult],
    max_results: int = 5,
    max_context_chars: int = 12000,
    dedup_similarity_threshold: float = 0.9,
) -> BuiltContext:
    """Assemble deduplicated retrieved chunks into a grounded prompt context and citation list."""
    selected = deduplicate_results(
        results,
        max_results=max_results,
        similarity_threshold=dedup_similarity_threshold,
    )
    if not selected:
        return BuiltContext(formatted_context="", citations=[], used_results=[])

    blocks: List[str] = []
    citations: List[SourceCitation] = []
    used: List[SearchResult] = []
    total_chars = 0

    for idx, res in enumerate(selected, start=1):
        p = res.payload or {}
        doc_id = str(p.get("document_id", "unknown"))
        doc_name = str(p.get("document_name", "Unknown Document"))
        file_type = str(p.get("file_type", ""))
        page_raw = p.get("page_number")
        page_num = int(page_raw) if isinstance(page_raw, int) and page_raw > 0 else None
        section = str(p["section"]) if p.get("section") else None
        chunk_id = str(p.get("chunk_id") or res.point_id)
        chunk_index = int(p.get("chunk_index", 0))
        score = round(float(res.score), 4)
        text = res.text.strip()

        ref_label = _format_reference_label(doc_name, page_num, section)
        header = f"[Source {idx}] {ref_label} (score: {score:.3f})"
        block = f"{header}\n{text}"

        if blocks and total_chars + len(block) + 2 > max_context_chars:
            break
        if not blocks and len(block) > max_context_chars:
            allowed_text = max(max_context_chars - len(header) - 2, 100)
            block = f"{header}\n{text[:allowed_text].rstrip()}..."

        blocks.append(block)
        total_chars += len(block) + 2

        snippet = text[:280].rstrip() + ("..." if len(text) > 280 else "")
        citations.append(
            SourceCitation(
                source_index=idx,
                document_id=doc_id,
                document_name=doc_name,
                file_type=file_type,
                page_number=page_num,
                section=section,
                chunk_id=chunk_id,
                chunk_index=chunk_index,
                score=score,
                snippet=snippet,
                reference_label=ref_label,
            )
        )
        used.append(res)

    return BuiltContext(
        formatted_context="\n\n---\n\n".join(blocks),
        citations=citations,
        used_results=used,
    )
