"""Tests for ChatGPT-style research prompt formatting and stable citation numbering."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from common.schemas import QueryRequest
from nodes.research.research_agent import (
    _format_context_block,
    _normalize_numbered_citations,
    build_research_prompt,
    process_research_request,
)


def test_conversation_prompt_structure_guidance():
    prompt = build_research_prompt(
        query="Compare TCP and UDP",
        response_mode="conversation",
        context_block="",
        has_upstream_sources=False,
        web_search_status="not_needed",
    )
    assert "direct answer" in prompt.lower()
    assert "markdown table" in prompt.lower()
    assert "fenced code blocks" in prompt.lower()
    assert "do not emit boilerplate headers" in prompt.lower()


def test_report_prompt_structure_and_docx_preservation():
    async def run():
        exported = {}

        def _fake_exporter(title, report_markdown, sources):
            exported["title"] = title
            exported["markdown"] = report_markdown
            exported["sources"] = sources
            return {"filename": "report.docx", "path": "/tmp/report.docx"}

        resp = await process_research_request(
            QueryRequest(
                request_id="rpt-1",
                query="Write a report on TCP",
                context={"response_mode": "report", "export_docx": True},
            ),
            model="qwen3.5:4b",
            llm_generate=AsyncMock(return_value="# TCP Report\n\n## Summary\nTCP is reliable."),
            docx_exporter=_fake_exporter,
        )
        assert resp.status == "success"
        assert resp.metadata["response_mode"] == "report"
        assert resp.metadata["report_document"]["filename"] == "report.docx"
        assert exported["title"] == "TCP Report"

    asyncio.run(run())


def test_numbered_citations_preserved_and_mapped_in_prompt():
    raw_cits = [
        {"title": "BLS CPI", "url": "https://www.bls.gov/cpi/", "snippet": "CPI rose 2.6%", "rank": 1},
        {"title": "Fed Release", "url": "https://www.federalreserve.gov/", "snippet": "Rates steady", "rank": 2},
    ]
    norm = _normalize_numbered_citations(raw_cits)
    assert [c["source_index"] for c in norm] == [1, 2]

    ctx_block = _format_context_block({}, [], norm, search_results=norm)
    assert "[1] BLS CPI" in ctx_block
    assert "[2] Fed Release" in ctx_block

    prompt = build_research_prompt(
        query="Current inflation rate?",
        response_mode="conversation",
        context_block=ctx_block,
        has_upstream_sources=True,
        web_search_status="completed",
    )
    assert "[1]" in prompt
    assert "do not fabricate urls" in prompt.lower()


def test_search_unavailable_prompt_states_limitation_without_invented_sources():
    prompt = build_research_prompt(
        query="Current inflation rate?",
        response_mode="conversation",
        context_block="",
        has_upstream_sources=False,
        web_search_status="unavailable",
    )
    assert "unavailable/failed" in prompt.lower()
    assert "do not invent citations" in prompt.lower()
