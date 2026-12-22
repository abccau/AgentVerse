"""Live-model evaluation script for Research vs. Web Search planner classification.

Usage:
    python scripts/eval_planner_classification.py --model qwen3.5:4b
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common.schemas import PlannerRequest, ServiceInfo
from nodes.orchestrator.planner import create_plan

EVAL_CATALOG = [
    ServiceInfo(
        id="research",
        description=(
            "General natural-language assistant for conversation, greetings, identity questions, "
            "conceptual explanations, current-event answers, and formal reports."
        ),
        endpoints=["http://10.0.0.2:8004/research/process"],
    ),
    ServiceInfo(
        id="web_search",
        description=(
            "Retrieves public web evidence (titles, URLs, snippets, retrieval timestamp) using DDGS metasearch. "
            "Evidence only — does not author prose answers or reports."
        ),
        endpoints=["http://10.0.0.2:8004/web_search/process"],
    ),
    ServiceInfo(
        id="rag",
        description=(
            "Answers questions grounded in private/internal documents uploaded to the Knowledge Base (Qdrant) "
            "with citations. Select ONLY for uploaded/indexed internal documents."
        ),
        endpoints=["http://10.0.0.2:8004/rag/process"],
    ),
]

EVAL_CASES = [
    {
        "id": "evergreen_explain",
        "query": "Explain photosynthesis",
        "policy": "auto",
        "expected_services": ["research"],
        "expected_mode": "conversation",
        "history": [],
    },
    {
        "id": "evergreen_paraphrase",
        "query": "How does TCP's three-way handshake establish a connection?",
        "policy": "auto",
        "expected_services": ["research"],
        "expected_mode": "conversation",
        "history": [],
    },
    {
        "id": "evergreen_report",
        "query": "Write a report on photosynthesis",
        "policy": "auto",
        "expected_services": ["research"],
        "expected_mode": "report",
        "history": [],
    },
    {
        "id": "research_word_only",
        "query": "Help me research the history of the Roman Empire",
        "policy": "auto",
        "expected_services": ["research"],
        "expected_mode": "conversation",
        "history": [],
    },
    {
        "id": "current_inflation",
        "query": "What is the current inflation rate?",
        "policy": "auto",
        "expected_services": ["web_search", "research"],
        "expected_mode": "conversation",
        "history": [],
    },
    {
        "id": "current_paraphrase_price",
        "query": "What's the latest price of Bitcoin right now?",
        "policy": "auto",
        "expected_services": ["web_search", "research"],
        "expected_mode": "conversation",
        "history": [],
    },
    {
        "id": "current_report",
        "query": "Write a report on recent inflation",
        "policy": "auto",
        "expected_services": ["web_search", "research"],
        "expected_mode": "report",
        "history": [],
    },
    {
        "id": "find_sources",
        "query": "Find current sources on quantum computing breakthroughs",
        "policy": "auto",
        "expected_services": ["web_search", "research"],
        "expected_mode": "conversation",
        "history": [],
    },
    {
        "id": "required_on_stable",
        "query": "Explain how binary search works",
        "policy": "required",
        "expected_services": ["web_search", "research"],
        "expected_mode": "conversation",
        "history": [],
    },
    {
        "id": "disabled_on_general",
        "query": "What is Newton's second law?",
        "policy": "disabled",
        "expected_services": ["research"],
        "expected_mode": "conversation",
        "history": [],
    },
    {
        "id": "rag_document_question",
        "query": "What does our uploaded Employee_Policy.pdf say about annual leave?",
        "policy": "auto",
        "expected_services": ["rag"],
        "expected_mode": "conversation",
        "history": [],
    },
    {
        "id": "followup_needs_fresh_web",
        "query": "And what about today's rate?",
        "policy": "auto",
        "expected_services": ["web_search", "research"],
        "expected_mode": "conversation",
        "history": [
            {"role": "user", "content": "What is inflation?"},
            {"role": "assistant", "content": "Inflation is the rate at which general prices rise over time."},
        ],
    },
    {
        "id": "followup_no_web_needed",
        "query": "Summarize that definition in one simple sentence",
        "policy": "auto",
        "expected_services": ["research"],
        "expected_mode": "conversation",
        "history": [
            {"role": "user", "content": "What is inflation?"},
            {"role": "assistant", "content": "Inflation is the rate at which general prices rise over time."},
        ],
    },
]


async def run_eval(model: str, output_path: str | None) -> int:
    results = []
    passed = 0
    for case in EVAL_CASES:
        ctx = {"web_search": case["policy"]}
        if case["history"]:
            ctx["history"] = case["history"]
        resp = await create_plan(
            PlannerRequest(
                request_id=f"eval-{case['id']}",
                query=case["query"],
                context=ctx,
            ),
            catalog=EVAL_CATALOG,
            model=model,
            web_search_policy=case["policy"],
            external_access_enabled=True,
        )
        services = [s.service for s in resp.plan.steps] if resp.plan else []
        mode = (resp.metadata or {}).get("response_mode")
        overrides = (resp.metadata or {}).get("validation_overrides") or []
        ok = (
            resp.status == "success"
            and services == case["expected_services"]
            and mode == case["expected_mode"]
        )
        if ok:
            passed += 1
        row = {
            "id": case["id"],
            "query": case["query"],
            "policy": case["policy"],
            "expected_services": case["expected_services"],
            "actual_services": services,
            "expected_mode": case["expected_mode"],
            "actual_mode": mode,
            "web_search_required": (resp.metadata or {}).get("web_search_required"),
            "overrides": overrides,
            "status": resp.status,
            "error": resp.error,
            "pass": ok,
        }
        results.append(row)
        tag = "PASS" if ok else "FAIL"
        print(f"[{tag}] {case['id']:26s} | policy={case['policy']:8s} | {services} ({mode}) | overrides={overrides}")

    summary = {"model": model, "passed": passed, "total": len(EVAL_CASES), "results": results}
    print(f"\nSummary: {passed}/{len(EVAL_CASES)} passed (model={model})")
    if output_path:
        Path(output_path).write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"Saved results to {output_path}")
    return 0 if passed == len(EVAL_CASES) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Live-model evaluation for planner classification")
    parser.add_argument("--model", default="qwen3.5:4b", help="Local Ollama model name")
    parser.add_argument("--output", default=None, help="Optional JSON output file path")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_eval(args.model, args.output)))


if __name__ == "__main__":
    main()
