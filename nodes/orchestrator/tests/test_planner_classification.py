"""Deterministic tests for Research vs. Web Search planner classification & enforcement."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

from common.schemas import (
    OrchestratorRequest,
    Plan,
    PlannerRequest,
    PlanStep,
    QueryResponse,
    ServiceInfo,
)
from nodes.orchestrator.orchestrator import execute_plan
from nodes.orchestrator.planner import _build_planner_prompt, create_plan
from nodes.research.research_agent import process_research_request


def _catalog(*, include_web_search: bool = True, include_rag: bool = True, include_coding: bool = True):
    services = [
        ServiceInfo(
            id="research",
            description="General assistant for conversation, explanations, current-event answers, and reports.",
            endpoints=["http://10.0.0.2:8004/research/process"],
        )
    ]
    if include_web_search:
        services.append(
            ServiceInfo(
                id="web_search",
                description="Evidence-only public web search returning titles, URLs, and snippets.",
                endpoints=["http://10.0.0.2:8004/web_search/process"],
            )
        )
    if include_rag:
        services.append(
            ServiceInfo(
                id="rag",
                description="Retrieves grounded context and citations from private uploaded Knowledge Base documents.",
                endpoints=["http://10.0.0.2:8004/rag/process"],
            )
        )
    if include_coding:
        services.append(
            ServiceInfo(
                id="coding",
                description="Writes and debugs source code and tracebacks.",
                endpoints=["http://10.0.0.3:8003/coding/process"],
            )
        )
    return services


def _stub_llm(payload: dict):
    async def _gen(prompt: str, **kwargs) -> str:
        return json.dumps(payload)

    return _gen


def test_prompt_includes_classification_rules_and_examples():
    req = PlannerRequest(request_id="r-prompt", query="Explain photosynthesis")
    prompt = _build_planner_prompt(req, _catalog(), web_search_policy="auto", web_search_service="web_search")
    assert "Explain photosynthesis" in prompt
    assert "Write a report on photosynthesis" in prompt
    assert "What is the current inflation rate?" in prompt
    assert "Write a report on recent inflation" in prompt
    assert "raw search links/URLs only" in prompt
    assert "private document content" in prompt
    assert "rag" in prompt


def test_table_case_1_explain_photosynthesis_auto():
    async def run():
        resp = await create_plan(
            PlannerRequest(request_id="c1", query="Explain photosynthesis"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Explain photosynthesis",
                    "intent": "conversation",
                    "web_search_required": False,
                    "web_search_reason": "",
                    "steps": [
                        {
                            "id": "s1",
                            "service": "research",
                            "task": "Explain photosynthesis",
                            "depends_on": [],
                            "input": {"query": "Explain photosynthesis", "response_mode": "conversation"},
                        }
                    ],
                }
            ),
        )
        assert resp.status == "success"
        assert [s.service for s in resp.plan.steps] == ["research"]
        assert resp.plan.steps[0].input["response_mode"] == "conversation"
        assert resp.metadata["web_search_status"] == "not_needed"
        assert resp.metadata["web_search_required"] is False

    asyncio.run(run())


def test_table_case_2_report_on_photosynthesis_auto():
    async def run():
        resp = await create_plan(
            PlannerRequest(request_id="c2", query="Write a report on photosynthesis"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Write report on photosynthesis",
                    "intent": "report",
                    "web_search_required": False,
                    "web_search_reason": "",
                    "steps": [
                        {
                            "id": "s1",
                            "service": "research",
                            "task": "Write a report on photosynthesis",
                            "depends_on": [],
                            "input": {"query": "Write a report on photosynthesis", "response_mode": "report"},
                        }
                    ],
                }
            ),
        )
        assert resp.status == "success"
        assert [s.service for s in resp.plan.steps] == ["research"]
        assert resp.plan.steps[0].input["response_mode"] == "report"
        assert resp.metadata["response_mode"] == "report"
        assert resp.metadata["web_search_status"] == "not_needed"

    asyncio.run(run())


def test_table_case_3_current_inflation_rate_auto():
    async def run():
        resp = await create_plan(
            PlannerRequest(request_id="c3", query="What is the current inflation rate?"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Look up current inflation rate",
                    "intent": "conversation",
                    "web_search_required": True,
                    "web_search_reason": "Current inflation data changes over time.",
                    "steps": [
                        {"id": "s1", "service": "web_search", "task": "current inflation rate", "depends_on": []},
                        {
                            "id": "s2",
                            "service": "research",
                            "task": "Answer using web evidence",
                            "depends_on": ["s1"],
                            "input": {"response_mode": "conversation"},
                        },
                    ],
                }
            ),
        )
        assert resp.status == "success"
        assert [s.service for s in resp.plan.steps] == ["web_search", "research"]
        assert resp.plan.steps[1].depends_on == ["s1"]
        assert resp.plan.steps[1].input["response_mode"] == "conversation"
        assert resp.metadata["web_search_status"] == "planned"
        assert resp.metadata["web_search_required"] is True

    asyncio.run(run())


def test_table_case_4_report_on_recent_inflation_auto():
    async def run():
        resp = await create_plan(
            PlannerRequest(request_id="c4", query="Write a report on recent inflation"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Write report on recent inflation",
                    "intent": "report",
                    "web_search_required": True,
                    "web_search_reason": "Recent inflation figures require current web evidence.",
                    "steps": [
                        {"id": "s1", "service": "web_search", "task": "recent inflation rate 2026", "depends_on": []},
                        {
                            "id": "s2",
                            "service": "research",
                            "task": "Write report using web evidence",
                            "depends_on": ["s1"],
                            "input": {"response_mode": "report"},
                        },
                    ],
                }
            ),
        )
        assert resp.status == "success"
        assert [s.service for s in resp.plan.steps] == ["web_search", "research"]
        assert resp.plan.steps[1].depends_on == ["s1"]
        assert resp.plan.steps[1].input["response_mode"] == "report"
        assert resp.metadata["response_mode"] == "report"

    asyncio.run(run())


def test_table_case_5_find_current_sources_and_raw_links_only():
    async def run():
        # Default: search-only plan gets research appended
        resp_default = await create_plan(
            PlannerRequest(request_id="c5a", query="Find current sources on quantum computing"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Find current sources",
                    "intent": "conversation",
                    "web_search_required": True,
                    "web_search_reason": "User asked for current sources.",
                    "steps": [
                        {"id": "s1", "service": "web_search", "task": "quantum computing 2026", "depends_on": []}
                    ],
                }
            ),
        )
        assert resp_default.status == "success"
        assert [s.service for s in resp_default.plan.steps] == ["web_search", "research"]
        assert resp_default.plan.steps[1].depends_on == ["s1"]
        assert "appended_research_after_evidence_only_web_search" in resp_default.metadata["validation_overrides"]

        # Explicit raw links only: keep search-only plan
        resp_links = await create_plan(
            PlannerRequest(request_id="c5b", query="Find current sources on quantum computing, raw links only"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Return raw links",
                    "intent": "conversation",
                    "web_search_required": True,
                    "web_search_reason": "User asked for raw links only.",
                    "steps": [
                        {"id": "s1", "service": "web_search", "task": "quantum computing 2026", "depends_on": []}
                    ],
                }
            ),
        )
        assert resp_links.status == "success"
        assert [s.service for s in resp_links.plan.steps] == ["web_search"]
        assert "allowed_raw_links_only_web_search" in resp_links.metadata["validation_overrides"]

    asyncio.run(run())


def test_table_case_6_stable_concept_with_required_policy_forces_search():
    async def run():
        # Model wrongly returns web_search_required=False and research-only
        resp = await create_plan(
            PlannerRequest(request_id="c6", query="Explain how TCP works"),
            catalog=_catalog(),
            web_search_policy="required",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Explain TCP",
                    "intent": "conversation",
                    "web_search_required": False,
                    "web_search_reason": "",
                    "steps": [
                        {
                            "id": "s1",
                            "service": "research",
                            "task": "Explain TCP",
                            "depends_on": [],
                            "input": {"response_mode": "conversation"},
                        }
                    ],
                }
            ),
        )
        assert resp.status == "success"
        assert [s.service for s in resp.plan.steps] == ["web_search", "research"]
        ws_id = resp.plan.steps[0].id
        assert ws_id in resp.plan.steps[1].depends_on
        assert resp.metadata["web_search_required"] is True
        assert resp.metadata["web_search_status"] == "planned"
        assert "forced_web_search_required_by_policy" in resp.metadata["validation_overrides"]
        assert "enforced_required_web_search_step" in resp.metadata["validation_overrides"]

    asyncio.run(run())


def test_table_case_7_required_policy_search_unavailable_errors():
    async def run():
        resp = await create_plan(
            PlannerRequest(request_id="c7", query="What is the current inflation rate?"),
            catalog=_catalog(include_web_search=False),
            web_search_policy="required",
            external_access_enabled=True,
            llm_generate=_stub_llm({}),
        )
        assert resp.status == "error"
        assert "unavailable" in resp.error.lower()
        assert resp.metadata["web_search_status"] == "unavailable"

    asyncio.run(run())


def test_table_case_8_disabled_policy_research_only_and_surfaces_limitation():
    async def run():
        resp_general = await create_plan(
            PlannerRequest(request_id="c8a", query="Explain photosynthesis"),
            catalog=_catalog(),
            web_search_policy="disabled",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Explain photosynthesis",
                    "intent": "conversation",
                    "web_search_required": False,
                    "web_search_reason": "",
                    "steps": [
                        {
                            "id": "s1",
                            "service": "research",
                            "task": "Explain photosynthesis",
                            "depends_on": [],
                            "input": {"response_mode": "conversation"},
                        }
                    ],
                }
            ),
        )
        assert resp_general.status == "success"
        assert [s.service for s in resp_general.plan.steps] == ["research"]
        assert resp_general.metadata["web_search_status"] == "disabled"
        assert "web_search_limitation" not in resp_general.metadata

        # Current fact under disabled policy surfaces limitation metadata
        resp_current = await create_plan(
            PlannerRequest(request_id="c8b", query="What is the current inflation rate?"),
            catalog=_catalog(),
            web_search_policy="disabled",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Answer inflation question",
                    "intent": "conversation",
                    "web_search_required": True,
                    "web_search_reason": "Current inflation changes over time.",
                    "steps": [
                        {
                            "id": "s1",
                            "service": "research",
                            "task": "Answer from local knowledge with caveat",
                            "depends_on": [],
                            "input": {"response_mode": "conversation"},
                        }
                    ],
                }
            ),
        )
        assert resp_current.status == "success"
        assert [s.service for s in resp_current.plan.steps] == ["research"]
        assert resp_current.metadata["web_search_status"] == "disabled"
        assert resp_current.metadata["web_search_required"] is True
        assert "web_search_blocked_by_disabled_policy" in resp_current.metadata["validation_overrides"]
        assert "disabled" in resp_current.metadata["web_search_limitation"].lower()

        # Disabled policy rejects a web_search step
        resp_bad = await create_plan(
            PlannerRequest(request_id="c8c", query="Current inflation rate"),
            catalog=_catalog(),
            web_search_policy="disabled",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Search web",
                    "intent": "conversation",
                    "web_search_required": True,
                    "web_search_reason": "",
                    "steps": [{"id": "s1", "service": "web_search", "task": "inflation", "depends_on": []}],
                }
            ),
        )
        assert resp_bad.status == "error"
        assert "disabled" in resp_bad.error.lower()

    asyncio.run(run())


def test_auto_search_required_without_search_step_injects_and_links():
    async def run():
        resp = await create_plan(
            PlannerRequest(request_id="inject-1", query="What is the latest Python release?"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Find latest Python release",
                    "intent": "conversation",
                    "web_search_required": True,
                    "web_search_reason": "Latest release version changes over time.",
                    "steps": [
                        {
                            "id": "s1",
                            "service": "research",
                            "task": "Answer latest Python release",
                            "depends_on": [],
                            "input": {"response_mode": "conversation"},
                        }
                    ],
                }
            ),
        )
        assert resp.status == "success"
        assert [s.service for s in resp.plan.steps] == ["web_search", "research"]
        ws_id = resp.plan.steps[0].id
        assert ws_id in resp.plan.steps[1].depends_on
        assert "injected_missing_web_search_step" in resp.metadata["validation_overrides"]
        assert "attached_web_search_dependency" in resp.metadata["validation_overrides"]

    asyncio.run(run())


def test_missing_dependency_between_search_and_research_is_repaired():
    async def run():
        resp = await create_plan(
            PlannerRequest(request_id="dep-1", query="What is today's USD to INR rate?"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Check USD to INR rate",
                    "intent": "conversation",
                    "web_search_required": True,
                    "web_search_reason": "Live exchange rate.",
                    "steps": [
                        {"id": "s1", "service": "web_search", "task": "USD to INR rate today", "depends_on": []},
                        {
                            "id": "s2",
                            "service": "research",
                            "task": "Explain the exchange rate",
                            "depends_on": [],
                            "input": {"response_mode": "conversation"},
                        },
                    ],
                }
            ),
        )
        assert resp.status == "success"
        assert resp.plan.steps[1].depends_on == ["s1"]
        assert "attached_web_search_dependency" in resp.metadata["validation_overrides"]

    asyncio.run(run())


def test_unavailable_service_returns_error():
    async def run():
        resp = await create_plan(
            PlannerRequest(request_id="bad-svc", query="Check flights"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Check flights",
                    "intent": "conversation",
                    "web_search_required": False,
                    "web_search_reason": "",
                    "steps": [{"id": "s1", "service": "flight_booking", "task": "check flights", "depends_on": []}],
                }
            ),
        )
        assert resp.status == "error"
        assert "flight_booking" in resp.error

    asyncio.run(run())


def test_coding_and_rag_routing_preserved():
    async def run():
        r_code = await create_plan(
            PlannerRequest(request_id="code-1", query="Write a Python function to reverse a list"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Write reverse function",
                    "intent": "coding",
                    "web_search_required": False,
                    "web_search_reason": "",
                    "steps": [{"id": "s1", "service": "coding", "task": "Write reverse function", "depends_on": []}],
                }
            ),
        )
        assert r_code.status == "success"
        assert [s.service for s in r_code.plan.steps] == ["coding"]

        r_rag = await create_plan(
            PlannerRequest(request_id="rag-1", query="What does our uploaded Employee_Policy.pdf say about leave?"),
            catalog=_catalog(),
            web_search_policy="auto",
            external_access_enabled=True,
            llm_generate=_stub_llm(
                {
                    "objective": "Answer from uploaded policy",
                    "intent": "conversation",
                    "web_search_required": False,
                    "web_search_reason": "",
                    "steps": [
                        {
                            "id": "s1",
                            "service": "rag",
                            "task": "What does Employee_Policy.pdf say about leave?",
                            "depends_on": [],
                        }
                    ],
                }
            ),
        )
        assert r_rag.status == "success"
        assert [s.service for s in r_rag.plan.steps] == ["rag"]

    asyncio.run(run())


def test_orchestrator_forwards_search_evidence_and_never_claims_verified_on_failure():
    async def run():
        plan = Plan(
            request_id="orch-1",
            objective="Current inflation rate",
            steps=[
                PlanStep(id="s1", service="web_search", task="current inflation rate", depends_on=[]),
                PlanStep(
                    id="s2",
                    service="research",
                    task="Answer inflation rate",
                    depends_on=["s1"],
                    input={"response_mode": "conversation"},
                ),
            ],
        )
        captured_research_payload = {}
        hit = {
            "title": "BLS CPI Summary",
            "url": "https://www.bls.gov/cpi/",
            "snippet": "Consumer prices rose 2.6% over the last 12 months.",
            "reference_label": "BLS CPI Summary (https://www.bls.gov/cpi/)",
        }

        async def _fake_call(url, payload, **kwargs):
            if url.endswith("/web_search/process"):
                return QueryResponse(
                    request_id="orch-1",
                    node="web_search",
                    status="success",
                    answer="",
                    metadata={
                        "provider": "ddgs",
                        "backend": "auto",
                        "retrieved_at": "2026-12-22T07:00:00Z",
                        "query": "current inflation rate",
                        "knowledge_basis": "web_evidence",
                        "web_search_status": "completed",
                        "results": [hit],
                        "citations": [hit],
                        "sources": [hit["reference_label"]],
                    },
                )
            captured_research_payload.update(payload)
            return await process_research_request(
                payload_to_query(payload),
                model="qwen3.5:4b",
                llm_generate=AsyncMock(return_value="Prices rose 2.6% per BLS."),
            )

        def payload_to_query(p):
            from common.schemas import QueryRequest
            return QueryRequest(**p)

        resp = await execute_plan(
            OrchestratorRequest(request_id="orch-1", query="Current inflation rate?", plan=plan),
            registry={
                "web_search": ["http://10.0.0.2:8004/web_search/process"],
                "research": ["http://10.0.0.2:8004/research/process"],
            },
            agent_call_fn=_fake_call,
            evaluator_fn=AsyncMock(return_value=None),
        )
        assert resp.status == "success"
        r_ctx = captured_research_payload["context"]
        assert r_ctx["previous_search_results"] == [hit]
        assert r_ctx["previous_citations"] == [hit]
        assert r_ctx["previous_sources"] == [hit["reference_label"]]
        assert r_ctx["upstream_web_meta"]["web_search_status"] == "completed"
        assert resp.step_results[1].metadata["knowledge_basis"] == "web_grounded"
        assert resp.step_results[1].metadata["web_searched"] is True

        # When web_search fails, dependent research is skipped and no step claims verification
        async def _failing_ws_call(url, payload, **kwargs):
            return QueryResponse(
                request_id="orch-2",
                node="web_search",
                status="error",
                answer="",
                metadata={
                    "provider": "ddgs",
                    "knowledge_basis": "none",
                    "web_search_status": "failed",
                    "error_code": "TIMEOUT",
                    "verification_note": "DDGS search timed out.",
                },
            )

        plan_fail = plan.model_copy(update={"request_id": "orch-2"})
        resp_fail = await execute_plan(
            OrchestratorRequest(request_id="orch-2", query="Current inflation rate?", plan=plan_fail),
            registry={
                "web_search": ["http://10.0.0.2:8004/web_search/process"],
                "research": ["http://10.0.0.2:8004/research/process"],
            },
            agent_call_fn=_failing_ws_call,
            evaluator_fn=AsyncMock(return_value=None),
        )
        assert resp_fail.status == "error"
        assert resp_fail.step_results[0].status == "error"
        assert resp_fail.step_results[1].status == "skipped"
        assert not any(
            (r.metadata or {}).get("web_searched") or (r.metadata or {}).get("knowledge_basis") == "web_grounded"
            for r in resp_fail.step_results
        )

    asyncio.run(run())
