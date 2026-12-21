"""Unit tests for SQLiteConversationRepository."""

from __future__ import annotations

import threading
import time

import pytest

from conversation_memory.repository import SQLiteConversationRepository
from conversation_memory.schemas import ConversationNotFoundError


def test_create_get_rename_delete_conversation(repo: SQLiteConversationRepository):
    conv = repo.create_conversation("AgentVerse Dev")
    assert conv.title == "AgentVerse Dev"
    assert conv.next_sequence == 1
    assert conv.message_count == 0

    fetched = repo.get_conversation(conv.session_id)
    assert fetched is not None
    assert fetched.session_id == conv.session_id
    assert fetched.title == "AgentVerse Dev"

    renamed = repo.update_title(conv.session_id, "RAG Implementation")
    assert renamed.title == "RAG Implementation"

    repo.append_message(conv.session_id, "user", "Hello")
    repo.append_message(conv.session_id, "assistant", "Hi there!")
    assert repo.get_conversation(conv.session_id).message_count == 2

    deleted = repo.delete_conversation(conv.session_id)
    assert deleted is True
    assert repo.get_conversation(conv.session_id) is None
    # Cascade check: fetching messages for deleted conversation raises 404
    with pytest.raises(ConversationNotFoundError):
        repo.get_messages(conv.session_id)
    # Deleting again returns False
    assert repo.delete_conversation(conv.session_id) is False


def test_message_ordering_and_chronological_history(repo: SQLiteConversationRepository):
    conv = repo.create_conversation("Ordering Test")
    for i in range(1, 16):
        role = "user" if i % 2 == 1 else "assistant"
        repo.append_message(conv.session_id, role, f"Message {i}")

    recent = repo.get_recent_completed_messages(conv.session_id, limit=10)
    assert len(recent) == 10
    assert [m.sequence_number for m in recent] == list(range(6, 16))
    assert [m.content for m in recent] == [f"Message {i}" for i in range(6, 16)]


def test_failed_messages_excluded_from_history(repo: SQLiteConversationRepository):
    conv = repo.create_conversation("Failure Filtering")
    repo.append_message(conv.session_id, "user", "Q1", request_id="r1", status="completed")
    repo.append_message(conv.session_id, "assistant", "A1", request_id="r1", status="completed")
    repo.append_message(conv.session_id, "user", "Q2", request_id="r2", status="completed")
    repo.append_message(conv.session_id, "assistant", "boom", request_id="r2", status="failed")

    history = repo.get_recent_completed_messages(conv.session_id, limit=10)
    assert [m.content for m in history] == ["Q1", "A1", "Q2"]

    all_msgs = repo.get_messages(conv.session_id, include_failed=True)
    assert len(all_msgs.messages) == 4
    completed_only = repo.get_messages(conv.session_id, include_failed=False)
    assert len(completed_only.messages) == 3


def test_idempotency_prevents_duplicate_rows(repo: SQLiteConversationRepository):
    conv = repo.create_conversation("Idempotency")
    msg1, created1 = repo.append_message(conv.session_id, "user", "Hello", request_id="req-42")
    msg2, created2 = repo.append_message(conv.session_id, "user", "Hello", request_id="req-42")

    assert created1 is True
    assert created2 is False
    assert msg1.message_id == msg2.message_id
    assert msg1.sequence_number == msg2.sequence_number
    assert repo.get_conversation(conv.session_id).message_count == 1


def test_session_isolation(repo: SQLiteConversationRepository):
    a = repo.create_conversation("Session A")
    b = repo.create_conversation("Session B")
    repo.append_message(a.session_id, "user", "My name is Sanket.")
    repo.append_message(b.session_id, "user", "What is my name?")

    hist_b = repo.get_recent_completed_messages(b.session_id, limit=10)
    assert [m.content for m in hist_b] == ["What is my name?"]
    assert all("Sanket" not in m.content for m in hist_b)


def test_restart_persistence_and_summary(db_path: str):
    repo1 = SQLiteConversationRepository(db_path)
    conv = repo1.create_conversation("Persist Me")
    repo1.append_message(conv.session_id, "user", "AgentVerse uses Python.")
    repo1.append_message(conv.session_id, "assistant", "Got it!")
    repo1.update_summary(conv.session_id, "Project is AgentVerse (Python).", through_sequence=2)
    repo1.close()

    repo2 = SQLiteConversationRepository(db_path)
    try:
        reloaded = repo2.get_conversation(conv.session_id)
        assert reloaded is not None
        assert reloaded.title == "Persist Me"
        assert reloaded.summary == "Project is AgentVerse (Python)."
        assert reloaded.summary_through_sequence == 2
        msgs = repo2.get_messages(conv.session_id)
        assert [m.content for m in msgs.messages] == ["AgentVerse uses Python.", "Got it!"]
    finally:
        repo2.close()


def test_conversation_and_message_pagination(repo: SQLiteConversationRepository):
    created_ids = []
    for i in range(5):
        c = repo.create_conversation(f"Chat {i}")
        created_ids.append(c.session_id)
        time.sleep(0.005)

    p1 = repo.list_conversations(limit=2)
    assert len(p1.conversations) == 2
    assert p1.has_more is True
    assert p1.next_cursor is not None

    p2 = repo.list_conversations(limit=2, cursor=p1.next_cursor)
    assert len(p2.conversations) == 2
    assert p2.has_more is True

    p3 = repo.list_conversations(limit=2, cursor=p2.next_cursor)
    assert len(p3.conversations) == 1
    assert p3.has_more is False

    seen = [c.session_id for c in p1.conversations + p2.conversations + p3.conversations]
    assert seen == list(reversed(created_ids))

    # Message pagination
    target = created_ids[0]
    for i in range(1, 8):
        repo.append_message(target, "user" if i % 2 else "assistant", f"m{i}")

    mp1 = repo.get_messages(target, limit=3)
    mp2 = repo.get_messages(target, limit=3, cursor=mp1.next_cursor)
    mp3 = repo.get_messages(target, limit=3, cursor=mp2.next_cursor)
    assert mp1.has_more is True and mp2.has_more is True and mp3.has_more is False
    assert [m.sequence_number for m in mp1.messages + mp2.messages + mp3.messages] == [1, 2, 3, 4, 5, 6, 7]


def test_concurrent_thread_appends_have_unique_sequences(repo: SQLiteConversationRepository):
    conv = repo.create_conversation("Threaded")
    errors = []

    def worker(idx: int):
        try:
            repo.append_message(conv.session_id, "user", f"msg-{idx}")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    msgs = repo.get_messages(conv.session_id, limit=50).messages
    assert len(msgs) == 20
    assert sorted(m.sequence_number for m in msgs) == list(range(1, 21))
