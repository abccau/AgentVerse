"""Shared test fixtures for AgentVerse RAG Agent tests."""

from __future__ import annotations

import io
import json
import math
import re
from typing import Any, Dict, List, Optional

import httpx
import pytest
from docx import Document

from rag_agent.config import RAGSettings


def make_pdf_bytes(pages: List[str]) -> bytes:
    """Create a real, minimal, multi-page PDF with extractable Helvetica text (no extra deps)."""
    objects: List[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"")  # placeholder 1
    pages_id = add_obj(b"")  # placeholder 2
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_ids: List[int] = []

    for text in pages:
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        lines = safe.splitlines()
        stream_parts = ["BT", "/F1 11 Tf", "50 750 Td", "14 TL"]
        for i, line in enumerate(lines):
            if i == 0:
                stream_parts.append(f"({line}) Tj")
            else:
                stream_parts.append(f"T* ({line}) Tj")
        stream_parts.append("ET")
        stream_data = "\n".join(stream_parts).encode("latin-1", errors="replace")
        content_id = add_obj(
            b"<< /Length " + str(len(stream_data)).encode() + b" >>\nstream\n" + stream_data + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode()
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode()

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{idx} 0 obj\n".encode() + body + b"\nendobj\n")

    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return out.getvalue()


def make_docx_bytes(sections: List[tuple[str, str]], table_rows: Optional[List[List[str]]] = None) -> bytes:
    """Create a real DOCX document with headings, paragraphs, and an optional table."""
    doc = Document()
    for heading, body in sections:
        doc.add_heading(heading, level=1)
        doc.add_paragraph(body)
    if table_rows:
        tbl = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_idx, row in enumerate(table_rows):
            for c_idx, val in enumerate(row):
                tbl.rows[r_idx].cells[c_idx].text = val
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# Concept-based deterministic embedding table so differently worded queries test semantic search
_SEMANTIC_DIMS = [
    ("access", "confidential", "permission", "clearance", "rbac", "restricted", "secret", "classify", "security", "protect", "authorization"),
    ("leave", "vacation", "pto", "holiday", "absence", "time", "days", "annual", "sick"),
    ("remote", "wfh", "telecommute", "home", "hybrid", "office", "flexible"),
    ("backup", "recovery", "disaster", "restore", "retention", "archive", "encryption", "encrypted"),
    ("expense", "reimburse", "travel", "receipt", "budget", "approval", "finance"),
    ("onboarding", "orientation", "laptop", "setup", "badge", "new", "hire"),
    ("quantum", "physics", "superposition", "qubit", "entanglement"),
    ("password", "mfa", "authentication", "login", "2fa", "credential", "rotate", "rotation"),
]


def semantic_embed(text: str, dim: int = 16) -> List[float]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    vec = [0.0] * dim
    for tok in tokens:
        matched = False
        for idx, group in enumerate(_SEMANTIC_DIMS):
            if tok in group:
                vec[idx] += 2.0
                matched = True
        if not matched:
            slot = 8 + (sum(ord(c) for c in tok) % (dim - 8))
            vec[slot] += 0.25
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        return [1.0 / math.sqrt(dim)] * dim
    return [v / norm for v in vec]


def _cosine(a: List[float], b: List[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _matches_filter(payload: Dict[str, Any], flt: Optional[Dict[str, Any]]) -> bool:
    if not flt:
        return True
    for cond in flt.get("must", []):
        key = cond.get("key")
        match = cond.get("match", {})
        val = payload.get(key)
        if "value" in match and val != match["value"]:
            return False
        if "any" in match and val not in match["any"]:
            return False
    return True


class FakeQdrantServer:
    """In-memory Qdrant HTTP API simulator backed by httpx.MockTransport."""

    def __init__(self) -> None:
        self.collections: Dict[str, Dict[str, Any]] = {}
        self.fail_mode: Optional[str] = None
        self.transport = httpx.MockTransport(self._handle)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.fail_mode == "connect":
            raise httpx.ConnectError("Connection refused", request=request)
        if self.fail_mode == "timeout":
            raise httpx.ReadTimeout("Timed out", request=request)

        path = request.url.path
        method = request.method

        if path == "/collections" and method == "GET":
            return httpx.Response(
                200,
                json={"result": {"collections": [{"name": k} for k in self.collections]}},
            )

        m = re.match(r"^/collections/([^/]+)(.*)$", path)
        if not m:
            return httpx.Response(404, json={"status": {"error": "Not found"}})

        col_name, suffix = m.group(1), m.group(2)

        if suffix == "" and method == "GET":
            if col_name not in self.collections:
                return httpx.Response(404, json={"status": {"error": "Collection not found"}})
            col = self.collections[col_name]
            return httpx.Response(
                200,
                json={
                    "result": {
                        "status": "green",
                        "points_count": len(col["points"]),
                        "indexed_vectors_count": len(col["points"]),
                        "config": {"params": {"vectors": col["vectors"]}},
                    }
                },
            )

        if suffix == "" and method == "PUT":
            body = json.loads(request.content.decode())
            self.collections[col_name] = {
                "vectors": body["vectors"],
                "points": {},
                "indexes": [],
            }
            return httpx.Response(200, json={"result": True})

        if col_name not in self.collections:
            return httpx.Response(404, json={"status": {"error": "Collection not found"}})
        col = self.collections[col_name]

        if suffix == "/index" and method == "PUT":
            body = json.loads(request.content.decode())
            col["indexes"].append(body.get("field_name"))
            return httpx.Response(200, json={"result": {"status": "completed"}})

        if suffix == "/points" and method == "PUT":
            body = json.loads(request.content.decode())
            for pt in body.get("points", []):
                col["points"][str(pt["id"])] = pt
            return httpx.Response(200, json={"result": {"status": "completed"}})

        if suffix == "/points/count" and method == "POST":
            body = json.loads(request.content.decode())
            flt = body.get("filter")
            count = sum(1 for pt in col["points"].values() if _matches_filter(pt.get("payload", {}), flt))
            return httpx.Response(200, json={"result": {"count": count}})

        if suffix == "/points/scroll" and method == "POST":
            body = json.loads(request.content.decode())
            flt = body.get("filter")
            pts = [pt for pt in col["points"].values() if _matches_filter(pt.get("payload", {}), flt)]
            out_pts = [{"id": p["id"], "payload": p.get("payload", {})} for p in pts]
            return httpx.Response(200, json={"result": {"points": out_pts, "next_page_offset": None}})

        if suffix == "/points/search" and method == "POST":
            body = json.loads(request.content.decode())
            qvec = body["vector"]
            limit = int(body.get("limit", 5))
            threshold = body.get("score_threshold")
            flt = body.get("filter")
            scored = []
            for pt in col["points"].values():
                payload = pt.get("payload", {})
                if not _matches_filter(payload, flt):
                    continue
                score = _cosine(qvec, pt["vector"])
                if threshold is not None and score < threshold:
                    continue
                scored.append({"id": pt["id"], "score": score, "payload": payload})
            scored.sort(key=lambda r: r["score"], reverse=True)
            return httpx.Response(200, json={"result": scored[:limit]})

        if suffix == "/points/delete" and method == "POST":
            body = json.loads(request.content.decode())
            flt = body.get("filter")
            to_del = [pid for pid, pt in col["points"].items() if _matches_filter(pt.get("payload", {}), flt)]
            for pid in to_del:
                del col["points"][pid]
            return httpx.Response(200, json={"result": {"status": "completed"}})

        return httpx.Response(404, json={"status": {"error": f"Unhandled {method} {path}"}})


class FakeOllamaServer:
    """In-memory Ollama HTTP API simulator backed by httpx.MockTransport."""

    def __init__(self, models: Optional[List[str]] = None, dim: int = 16) -> None:
        self.models = models if models is not None else ["nomic-embed-text", "qwen2.5:1.5b"]
        self.dim = dim
        self.fail_mode: Optional[str] = None
        self.captured_chat_requests: List[Dict[str, Any]] = []
        self.legacy_embed_only: bool = False
        self.transport = httpx.MockTransport(self._handle)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.fail_mode == "connect":
            raise httpx.ConnectError("Connection refused", request=request)
        if self.fail_mode == "timeout":
            raise httpx.ReadTimeout("Timed out", request=request)

        path = request.url.path
        if path == "/api/tags" and request.method == "GET":
            return httpx.Response(200, json={"models": [{"name": m} for m in self.models]})

        if path == "/api/embed" and request.method == "POST":
            if self.legacy_embed_only:
                return httpx.Response(404, json={"error": "Not Found"})
            body = json.loads(request.content.decode())
            model = body.get("model", "")
            if model not in self.models:
                return httpx.Response(404, json={"error": f"model '{model}' not found"})
            if self.fail_mode == "bad_vector":
                return httpx.Response(200, json={"embeddings": [[0.0, float("nan")]]})
            if self.fail_mode == "empty_vector":
                return httpx.Response(200, json={"embeddings": [[]]})
            inputs = body.get("input", [])
            return httpx.Response(
                200,
                json={"embeddings": [semantic_embed(t, dim=self.dim) for t in inputs]},
            )

        if path == "/api/embeddings" and request.method == "POST":
            body = json.loads(request.content.decode())
            model = body.get("model", "")
            if model not in self.models:
                return httpx.Response(404, json={"error": f"model '{model}' not found"})
            return httpx.Response(200, json={"embedding": semantic_embed(body.get("prompt", ""), dim=self.dim)})

        if path == "/api/chat" and request.method == "POST":
            body = json.loads(request.content.decode())
            self.captured_chat_requests.append(body)
            model = body.get("model", "")
            if model not in self.models:
                return httpx.Response(404, json={"error": f"model '{model}' not found"})
            if self.fail_mode == "empty_llm":
                return httpx.Response(200, json={"message": {"content": "   "}})
            user_msg = body["messages"][-1]["content"]
            # Echo concise grounded summary listing the exact [Source N] labels present
            src_labels = re.findall(r"\[Source \d+\] ([^\n(]+)", user_msg)
            cites = ", ".join(lbl.strip() for lbl in src_labels)
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": f"Based on the retrieved organizational context ({cites}), the documented policy applies as specified.",
                    }
                },
            )

        return httpx.Response(404, json={"error": "Not found"})


@pytest.fixture
def fake_qdrant() -> FakeQdrantServer:
    return FakeQdrantServer()


@pytest.fixture
def fake_ollama() -> FakeOllamaServer:
    return FakeOllamaServer()


@pytest.fixture
def rag_settings() -> RAGSettings:
    return RAGSettings(
        ollama_url="http://127.0.0.1:11434",
        llm_model="qwen2.5:1.5b",
        embedding_model="nomic-embed-text",
        qdrant_url="http://127.0.0.1:6333",
        qdrant_collection="test_kb",
        chunk_size=300,
        chunk_overlap=50,
        top_k=5,
        score_threshold=0.25,
        enforce_private_network=True,
    )
