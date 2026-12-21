"""Canonical request mode normalization and deterministic planner intent guards.

Shared across controller entrypoints, planner validation, orchestrator dispatch,
and the research worker so response format, service selection, and web-search
policy remain separate, consistent decisions.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

VALID_REQUESTED_MODES = ("auto", "conversation", "report", "coding")
VALID_RESPONSE_MODES = ("conversation", "report")
VALID_INTENTS = ("conversation", "report", "coding", "mixed")

_MODE_ALIASES = {
    "": "auto",
    "auto": "auto",
    "auto orchestrate": "auto",
    "conversation": "conversation",
    "chat": "conversation",
    "conversational": "conversation",
    "report": "report",
    "code": "coding",
    "coding": "coding",
    "code specialist": "coding",
    # UI "Research Specialist" selects the research domain without implying report format.
    "research": "conversation",
    "research specialist": "conversation",
}

_SOCIAL_IDENTITY_PATTERNS = (
    re.compile(r"^\s*(?:hi|hello|hey|yo|good\s+(?:morning|afternoon|evening))\b[!.?,\s]*(?:how\s+are\s+you.*|there.*|what'?s\s+up.*)?$", re.I),
    re.compile(r"^\s*how\s+are\s+you(?:\s+doing|\s+today)?\s*[?.!]*\s*$", re.I),
    re.compile(r"^\s*(?:what\s+is\s+your\s+name|what'?s\s+your\s+name|who\s+are\s+you|tell\s+me\s+about\s+yourself|what\s+are\s+you)\s*[?.!]*\s*$", re.I),
    re.compile(r"^\s*(?:thanks|thank\s+you|bye|goodbye|see\s+you)\b[!.?,\s]*$", re.I),
)

_EXPLICIT_REPORT_RE = re.compile(
    r"\b(?:"
    r"(?:write|create|generate|prepare|draft|produce|make|give\s+me)\s+(?:a\s+|an\s+|the\s+)?(?:formal\s+|detailed\s+|structured\s+|full\s+|executive\s+)?(?:report|case\s+study|write-?up|white\s*paper|executive\s+summary|word\s+(?:doc|document|file)|docx)"
    r"|formal\s+report"
    r"|case\s+study"
    r"|executive\s+summary"
    r"|downloadable\s+(?:report|document|file)"
    r"|export\s+(?:as|to)\s+(?:word|docx|\.docx)"
    r"|\.docx\b"
    r")\b",
    re.I,
)

_CODING_ACTION_RE = re.compile(
    r"\b(?:"
    r"write|implement|create|build|generate|code|program|script|refactor|optimize|fix|debug|troubleshoot|patch|convert|port|unit\s+test|test\s+case"
    r")\b"
    r".{0,40}\b(?:"
    r"code|function|method|class|script|program|algorithm|api|endpoint|sql|query|regex|component|module|snippet|app|cli|python|javascript|typescript|java|c\+\+|rust|go|bash|powershell|html|css|json|yaml|bug|error|exception|traceback"
    r")\b"
    r"|\b(?:debug|fix|trace|traceback|stack\s*trace|syntax\s*error|type\s*error|value\s*error|key\s*error|attribute\s*error|index\s*error|null\s*pointer|segfault|compile\s*error|runtime\s*error|exception)\b"
    r"|```",
    re.I | re.S,
)

_CONCEPTUAL_ONLY_RE = re.compile(
    r"^\s*(?:what\s+(?:is|are|does|do)|how\s+does|why\s+(?:is|are|do|does)|define|meaning\s+of|difference\s+between|explain\s+(?:what|how|why))\b",
    re.I,
)


def is_social_or_identity_query(query: str) -> bool:
    """True for brief greetings, farewells, and assistant identity questions."""
    text = (query or "").strip()
    if not text or len(text) > 120:
        return False
    return any(pat.search(text) for pat in _SOCIAL_IDENTITY_PATTERNS)


def is_explicit_report_request(query: str) -> bool:
    """
    True only when the user unambiguously asks for a formal deliverable
    (report, case study, executive summary, write-up, or Word/DOCX document).
    Does NOT match 'why', 'explain', 'analyze', 'research', or current events.
    """
    text = (query or "").strip()
    if not text:
        return False
    return bool(_EXPLICIT_REPORT_RE.search(text))


def is_actionable_coding_request(query: str) -> bool:
    """
    True only when the requested action/output itself is programming work
    (writing, modifying, debugging, implementing code, or fixing a traceback).
    Conceptual questions like 'What is a Python list?' return False.
    """
    text = (query or "").strip()
    if not text:
        return False
    if is_social_or_identity_query(text):
        return False
    if _CODING_ACTION_RE.search(text):
        return True
    return False


def is_conceptual_question_only(query: str) -> bool:
    """True for definitional/conceptual questions without an actionable coding request."""
    text = (query or "").strip()
    if not text:
        return False
    return bool(_CONCEPTUAL_ONLY_RE.search(text)) and not is_actionable_coding_request(text)


def normalize_request_modes(
    *,
    mode: Optional[str] = None,
    response_mode: Optional[str] = None,
    export_docx: Optional[bool] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Normalizes UI/API mode parameters once into the canonical contract:
      - requested_mode: 'auto' | 'conversation' | 'report' | 'coding'
      - response_mode: 'conversation' | 'report'
      - response_mode_source: 'explicit' | 'auto'
      - export_docx: bool (True only when response_mode == 'report')
      - raw_requested_mode: original non-empty mode string, if supplied
    Unknown or malformed values safely normalize to 'auto' / 'conversation'.
    """
    ctx = context or {}
    raw_mode_val = mode if mode is not None else ctx.get("requested_mode")
    raw_mode_str = raw_mode_val.strip() if isinstance(raw_mode_val, str) else ""
    mode_key = raw_mode_str.lower()

    requested_mode = _MODE_ALIASES.get(mode_key, "auto")

    # Resolve response_mode and whether it was explicitly chosen.
    # If context was already normalized by the controller, preserve its response_mode_source
    # so an auto-defaulted "conversation" is NOT mistaken for an explicit user override.
    existing_source = ctx.get("response_mode_source")
    if (
        mode is None
        and response_mode is None
        and existing_source in ("auto", "explicit")
        and isinstance(ctx.get("response_mode"), str)
        and ctx.get("response_mode", "").strip().lower() in VALID_RESPONSE_MODES
    ):
        norm_response_mode = ctx["response_mode"].strip().lower()
        response_mode_source = existing_source
    else:
        explicit_resp = response_mode if response_mode is not None else ctx.get("response_mode")
        explicit_resp_str = explicit_resp.strip().lower() if isinstance(explicit_resp, str) else ""

        if explicit_resp_str in VALID_RESPONSE_MODES:
            norm_response_mode = explicit_resp_str
            response_mode_source = "explicit"
        elif requested_mode == "report":
            norm_response_mode = "report"
            response_mode_source = "explicit"
        elif mode_key in ("conversation", "chat", "conversational"):
            norm_response_mode = "conversation"
            response_mode_source = "explicit"
        else:
            norm_response_mode = "conversation"
            response_mode_source = "auto"

    raw_export = export_docx if export_docx is not None else ctx.get("export_docx")
    norm_export = bool(raw_export) and norm_response_mode == "report"

    return {
        "requested_mode": requested_mode,
        "response_mode": norm_response_mode,
        "response_mode_source": response_mode_source,
        "export_docx": norm_export,
        "raw_requested_mode": raw_mode_str or None,
    }
