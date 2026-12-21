"""High-level ConversationMemoryService coordinating storage, context, locking, and summaries."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from .config import MemorySettings, load_memory_settings
from .context_builder import ContextBuilder, TokenCounter
from .repository import SQLiteConversationRepository
from .schemas import (
    BuiltMemoryContext,
    ConversationNotFoundError,
    ConversationPage,
    ConversationRecord,
    DuplicateRequestError,
    EmptyQueryError,
    MessagePage,
    MessageRecord,
    MessageRole,
    MessageStatus,
    RequestReplayState,
    generate_default_title,
)
from .summarizer import ConversationSummarizer, SummaryGenerateFn

logger = logging.getLogger("agentverse.memory.service")

TurnHandler = Callable[[str, str, Dict[str, Any], str], Awaitable[Tuple[str, Optional[str], Dict[str, Any]]]]
# Signature: async def handler(session_id, query, context, request_id) -> (answer, agent_name, metadata)


class ConversationMemoryService:
    """Coordinates persistent chat sessions, ordered turns, context budgeting, and rolling summaries."""

    def __init__(
        self,
        settings: Optional[MemorySettings] = None,
        *,
        repository: Optional[SQLiteConversationRepository] = None,
        context_builder: Optional[ContextBuilder] = None,
        summarizer: Optional[ConversationSummarizer] = None,
        token_counter: Optional[TokenCounter] = None,
        summary_llm_generate: Optional[SummaryGenerateFn] = None,
    ) -> None:
        self.settings = settings or load_memory_settings()
        self.repository = repository or SQLiteConversationRepository(
            db_path=self.settings.resolved_database_path,
            busy_timeout_ms=self.settings.sqlite_busy_timeout_ms,
        )
        self.context_builder = context_builder or ContextBuilder(
            max_context_tokens=self.settings.max_context_tokens,
            max_recent_messages=self.settings.max_recent_messages,
            token_counter=token_counter,
        )
        self.summarizer = summarizer or ConversationSummarizer(
            summary_max_tokens=self.settings.summary_max_tokens,
            ollama_url=self.settings.ollama_url,
            model=self.settings.summary_model,
            timeout_s=self.settings.summary_timeout_s,
            llm_generate=summary_llm_generate,
        )
        # Per-session asyncio locks serialize concurrent turns within the same session
        self._session_locks: Dict[str, asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()

    async def _get_session_lock(self, session_id: str) -> asyncio.Lock:
        async with self._locks_guard:
            lock = self._session_locks.get(session_id)
            if lock is None:
                lock = asyncio.Lock()
                self._session_locks[session_id] = lock
            return lock

    def close(self) -> None:
        self.repository.close()

    # ------------------------------------------------------------------
    # Session Lifecycle (PRD §8.5)
    # ------------------------------------------------------------------

    async def create_session(
        self,
        title: Optional[str] = None,
        *,
        session_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ConversationRecord:
        return await asyncio.to_thread(
            self.repository.create_conversation,
            title,
            session_id=session_id,
            metadata=metadata,
        )

    async def get_session(self, session_id: str) -> ConversationRecord:
        record = await asyncio.to_thread(self.repository.get_conversation, session_id)
        if record is None:
            raise ConversationNotFoundError(f"Conversation session '{session_id}' was not found.")
        return record

    async def list_sessions(
        self,
        *,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> ConversationPage:
        effective_limit = limit if limit is not None else self.settings.default_list_limit
        return await asyncio.to_thread(
            self.repository.list_conversations,
            limit=effective_limit,
            cursor=cursor,
        )

    async def get_session_with_messages(
        self,
        session_id: str,
        *,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
        include_failed: bool = True,
    ) -> Tuple[ConversationRecord, MessagePage]:
        session = await self.get_session(session_id)
        page_limit = limit if limit is not None else self.settings.history_page_size
        page = await asyncio.to_thread(
            self.repository.get_messages,
            session_id,
            limit=page_limit,
            cursor=cursor,
            include_failed=include_failed,
        )
        return session, page

    async def rename_session(self, session_id: str, title: str) -> ConversationRecord:
        cleaned = (title or "").strip()
        if not cleaned:
            raise EmptyQueryError("Conversation title cannot be empty.")
        return await asyncio.to_thread(self.repository.update_title, session_id, cleaned)

    async def delete_session(self, session_id: str) -> bool:
        lock = await self._get_session_lock(session_id)
        async with lock:
            deleted = await asyncio.to_thread(self.repository.delete_conversation, session_id)
        async with self._locks_guard:
            self._session_locks.pop(session_id, None)
        if not deleted:
            raise ConversationNotFoundError(f"Conversation session '{session_id}' was not found.")
        return True

    async def ensure_session(
        self,
        session_id: Optional[str] = None,
        *,
        title: Optional[str] = None,
    ) -> ConversationRecord:
        """Validate an existing session_id (404 if unknown) or create a new session when omitted."""
        if session_id is None or not str(session_id).strip():
            return await self.create_session(title=title)
        return await self.get_session(str(session_id).strip())

    # ------------------------------------------------------------------
    # Messages & History
    # ------------------------------------------------------------------

    async def append_message(
        self,
        session_id: str,
        role: MessageRole,
        content: str,
        *,
        request_id: Optional[str] = None,
        agent: Optional[str] = None,
        status: MessageStatus = "completed",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> MessageRecord:
        auto_title = None
        if role == "user":
            auto_title = generate_default_title(content, max_chars=self.settings.auto_title_max_chars)
        msg, _ = await asyncio.to_thread(
            self.repository.append_message,
            session_id,
            role,
            content,
            request_id=request_id,
            agent=agent,
            status=status,
            metadata=metadata,
            auto_title=auto_title,
        )
        return msg

    async def get_history(
        self,
        session_id: str,
        limit: Optional[int] = None,
        *,
        exclude_request_id: Optional[str] = None,
        exclude_message_id: Optional[str] = None,
    ) -> List[MessageRecord]:
        effective_limit = limit if limit is not None else self.settings.max_recent_messages
        return await asyncio.to_thread(
            self.repository.get_recent_completed_messages,
            session_id,
            limit=effective_limit,
            exclude_request_id=exclude_request_id,
            exclude_message_id=exclude_message_id,
        )

    async def build_context(
        self,
        session_id: str,
        query: str,
        *,
        system_instructions: str = "",
        retrieved_evidence: str = "",
        exclude_request_id: Optional[str] = None,
        exclude_message_id: Optional[str] = None,
        memory_enabled: Optional[bool] = None,
    ) -> BuiltMemoryContext:
        session = await self.get_session(session_id)
        enabled = self.settings.enabled if memory_enabled is None else bool(memory_enabled)
        if not enabled:
            return self.context_builder.build(
                session_id=session_id,
                query=query,
                recent_messages=[],
                conversation_summary="",
                memory_enabled=False,
            )

        recent = await self.get_history(
            session_id,
            limit=self.settings.max_recent_messages,
            exclude_request_id=exclude_request_id,
            exclude_message_id=exclude_message_id,
        )
        return self.context_builder.build(
            session_id=session_id,
            query=query,
            recent_messages=recent,
            conversation_summary=session.summary,
            summary_through_sequence=session.summary_through_sequence,
            system_instructions=system_instructions,
            retrieved_evidence=retrieved_evidence,
            exclude_request_id=exclude_request_id,
            exclude_message_id=exclude_message_id,
            memory_enabled=True,
        )

    # ------------------------------------------------------------------
    # Summarization
    # ------------------------------------------------------------------

    async def update_summary(
        self,
        session_id: str,
        summary: str,
        through_sequence: int,
    ) -> ConversationRecord:
        return await asyncio.to_thread(
            self.repository.update_summary,
            session_id,
            summary,
            through_sequence,
        )

    async def maybe_summarize(self, session_id: str) -> Optional[ConversationRecord]:
        """Trigger rolling summarization when older messages exceed the configured threshold.

        Returns the updated ConversationRecord if a summary was written, else None.
        Errors are swallowed so chat responses always succeed.
        """
        if not self.settings.summary_enabled or not self.settings.enabled:
            return None

        session = await self.get_session(session_id)
        total_completed = await asyncio.to_thread(
            self.repository.count_completed_messages,
            session_id,
            after_sequence=0,
        )
        if total_completed < self.settings.summary_trigger_messages:
            return None

        # Keep the newest `max_recent_messages` out of the summary window
        recent_window = await asyncio.to_thread(
            self.repository.get_recent_completed_messages,
            session_id,
            limit=self.settings.max_recent_messages,
        )
        if not recent_window:
            return None

        cutoff_sequence = recent_window[0].sequence_number
        to_summarize = await asyncio.to_thread(
            self.repository.get_messages_for_summarization,
            session_id,
            after_sequence=session.summary_through_sequence,
            before_sequence_exclusive=cutoff_sequence,
        )
        if not to_summarize:
            return None

        new_summary = await self.summarizer.summarize(
            existing_summary=session.summary,
            messages=to_summarize,
        )
        if not new_summary:
            return None

        through_seq = to_summarize[-1].sequence_number
        try:
            return await self.update_summary(session_id, new_summary, through_seq)
        except Exception as exc:
            logger.warning("Failed to persist summary for session '%s': %s", session_id, exc)
            return None

    async def get_replay_state(
        self,
        session_id: str,
        request_id: str,
    ) -> Optional[RequestReplayState]:
        return await asyncio.to_thread(self.repository.get_replay_state, session_id, request_id)

    # ------------------------------------------------------------------
    # Full PRD §10 Query Processing Flow
    # ------------------------------------------------------------------

    async def run_turn(
        self,
        query: str,
        *,
        session_id: Optional[str] = None,
        request_id: Optional[str] = None,
        base_context: Optional[Dict[str, Any]] = None,
        handler: TurnHandler,
        system_instructions: str = "",
        retrieved_evidence: str = "",
        memory_enabled: Optional[bool] = None,
        summarize_after: bool = True,
    ) -> Dict[str, Any]:
        """Execute a complete serialized, idempotent conversational turn.

        Steps (PRD §10):
          1. Validate or create the session.
          2. Check request_id for duplicate retries.
          3. Retrieve existing messages and summary (excluding current request_id).
          4. Persist the user message (auto-title on first turn).
          5. Build bounded conversation context and merge into request context.
          6. Call handler (router/orchestrator/agent).
          7. Persist final user-visible assistant response (`completed` or `failed`).
          8. Optionally run rolling summarization (non-fatal on error).
          9. Return response dict with session_id, message_id, answer, memory stats.
        """
        cleaned_query = (query or "").strip()
        if not cleaned_query:
            raise EmptyQueryError("Query cannot be empty.")

        req_id = (request_id or str(uuid.uuid4())).strip()
        session = await self.ensure_session(session_id)
        lock = await self._get_session_lock(session.session_id)

        async with lock:
            # Idempotency check on retries with the same request_id
            replay = await self.get_replay_state(session.session_id, req_id)
            if replay is not None:
                if replay.status == "completed" and replay.assistant_message is not None:
                    meta = replay.assistant_message.metadata or {}
                    return {
                        "session_id": session.session_id,
                        "request_id": req_id,
                        "message_id": replay.assistant_message.message_id,
                        "final_synthesized_answer": replay.assistant_message.content,
                        "agent": replay.assistant_message.agent,
                        "status": "COMPLETED",
                        "replayed": True,
                        "memory": meta.get(
                            "memory",
                            {"history_messages_used": 0, "summary_used": False},
                        ),
                    }
                if replay.status == "in_progress":
                    raise DuplicateRequestError(
                        f"Request '{req_id}' is already being processed for session '{session.session_id}'."
                    )

            # Build context strictly from prior completed messages (excluding this request_id)
            built_ctx = await self.build_context(
                session.session_id,
                cleaned_query,
                system_instructions=system_instructions,
                retrieved_evidence=retrieved_evidence,
                exclude_request_id=req_id,
                memory_enabled=memory_enabled,
            )

            # Persist user message (idempotent on retry after prior failure)
            await self.append_message(
                session.session_id,
                "user",
                cleaned_query,
                request_id=req_id,
                status="completed",
            )

            # Merge authoritative memory fields into caller context (preserving rag_context, etc.)
            merged_context: Dict[str, Any] = dict(base_context or {})
            merged_context.update(built_ctx.to_context_dict())

            try:
                answer, agent_name, handler_meta = await handler(
                    session.session_id,
                    cleaned_query,
                    merged_context,
                    req_id,
                )
            except Exception as exc:
                # Preserve the user message and record the failed turn without pretending it succeeded
                failed_meta = {"error": str(exc), "memory": built_ctx.to_usage_meta().model_dump()}
                if replay is not None and replay.assistant_message is not None and replay.assistant_message.status == "failed":
                    await asyncio.to_thread(
                        self.repository.update_message,
                        replay.assistant_message.message_id,
                        content=f"Request failed: {exc}",
                        status="failed",
                        metadata=failed_meta,
                    )
                else:
                    await self.append_message(
                        session.session_id,
                        "assistant",
                        f"Request failed: {exc}",
                        request_id=req_id,
                        status="failed",
                        metadata=failed_meta,
                    )
                raise

            usage_meta = built_ctx.to_usage_meta().model_dump()
            stored_meta = dict(handler_meta or {})
            stored_meta["memory"] = usage_meta

            if replay is not None and replay.assistant_message is not None and replay.assistant_message.status == "failed":
                assistant_msg = await asyncio.to_thread(
                    self.repository.update_message,
                    replay.assistant_message.message_id,
                    content=answer,
                    status="completed",
                    agent=agent_name,
                    metadata=stored_meta,
                )
                assert assistant_msg is not None
            else:
                assistant_msg = await self.append_message(
                    session.session_id,
                    "assistant",
                    answer,
                    request_id=req_id,
                    agent=agent_name,
                    status="completed",
                    metadata=stored_meta,
                )

            summary_updated = False
            if summarize_after:
                updated = await self.maybe_summarize(session.session_id)
                summary_updated = updated is not None

            return {
                "session_id": session.session_id,
                "request_id": req_id,
                "message_id": assistant_msg.message_id,
                "final_synthesized_answer": answer,
                "agent": agent_name,
                "status": "COMPLETED",
                "replayed": False,
                "memory": {
                    **usage_meta,
                    "summary_updated": summary_updated,
                },
            }

    async def health(self) -> Dict[str, Any]:
        db_health = await asyncio.to_thread(self.repository.health_check)
        return {
            "status": "healthy" if self.settings.enabled else "disabled",
            "database": db_health,
            "config": self.settings.safe_public_summary(),
        }
