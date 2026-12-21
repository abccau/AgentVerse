"""Shared pytest fixtures for AgentVerse Conversational Memory tests."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from conversation_memory.api.routes import create_standalone_app
from conversation_memory.config import MemorySettings
from conversation_memory.repository import SQLiteConversationRepository
from conversation_memory.service import ConversationMemoryService


@pytest.fixture
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "test_conversations.db")


@pytest.fixture
def settings(db_path: str) -> MemorySettings:
    return MemorySettings(
        database_path=db_path,
        max_recent_messages=10,
        max_context_tokens=4096,
        summary_enabled=True,
        summary_trigger_messages=20,
        summary_max_tokens=800,
        history_page_size=50,
    )


@pytest.fixture
def repo(db_path: str):
    repository = SQLiteConversationRepository(db_path)
    try:
        yield repository
    finally:
        repository.close()


@pytest.fixture
def service(settings: MemorySettings):
    svc = ConversationMemoryService(settings=settings)
    try:
        yield svc
    finally:
        svc.close()


@pytest.fixture
def run_async():
    def _runner(coro):
        return asyncio.run(coro)

    return _runner


@pytest.fixture
def test_client(service: ConversationMemoryService):
    async def echo_handler(
        session_id: str,
        query: str,
        context: Dict[str, Any],
        request_id: str,
    ) -> Tuple[str, Optional[str], Dict[str, Any]]:
        history = context.get("history") or []
        summary = context.get("conversation_summary") or ""
        return (
            f"Reply to '{query}' (history={len(history)}, summary={bool(summary)})",
            "general",
            {"history_seen": history, "summary_seen": summary},
        )

    app = create_standalone_app(service=service, query_handler=echo_handler)
    with TestClient(app) as client:
        yield client
