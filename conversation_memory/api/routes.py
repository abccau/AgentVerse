"""FastAPI REST endpoints for AgentVerse Conversational Memory (PRD §9)."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware

from ..config import load_memory_settings
from ..context_builder import format_prompt_with_memory
from ..schemas import (
    ConversationNotFoundError,
    DuplicateRequestError,
    EmptyQueryError,
    PersistenceError,
)
from ..service import ConversationMemoryService, TurnHandler
from .schemas import (
    ConversationSummaryItem,
    CreateConversationRequest,
    CreateConversationResponse,
    DeleteConversationResponse,
    GetConversationResponse,
    ListConversationsResponse,
    MemoryHealthResponse,
    MemoryQueryRequest,
    MemoryQueryResponse,
    MemoryUsageResponse,
    MessageItem,
    RenameConversationRequest,
)

logger = logging.getLogger("agentverse.memory.api")

_default_service: Optional[ConversationMemoryService] = None


def get_memory_service() -> ConversationMemoryService:
    """Return a lazily initialized shared ConversationMemoryService instance."""
    global _default_service
    if _default_service is None:
        _default_service = ConversationMemoryService(settings=load_memory_settings())
    return _default_service


def _handle_memory_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ConversationNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, (EmptyQueryError, ValueError)):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if isinstance(exc, DuplicateRequestError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, PersistenceError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    logger.exception("Unhandled conversational memory API error")
    return HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


def create_memory_router(
    service_provider: Callable[[], ConversationMemoryService] = get_memory_service,
) -> APIRouter:
    """Build an APIRouter exposing all PRD §9 conversation management endpoints."""
    api_router = APIRouter(prefix="/api/v1", tags=["Conversational Memory"])

    @api_router.get("/memory/health", response_model=MemoryHealthResponse)
    async def memory_health(
        service: ConversationMemoryService = Depends(service_provider),
    ) -> MemoryHealthResponse:
        try:
            report = await service.health()
            return MemoryHealthResponse(**report)
        except Exception as exc:
            raise _handle_memory_error(exc) from exc

    @api_router.post(
        "/conversations",
        response_model=CreateConversationResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_conversation(
        payload: CreateConversationRequest = CreateConversationRequest(),
        service: ConversationMemoryService = Depends(service_provider),
    ) -> CreateConversationResponse:
        try:
            conv = await service.create_session(title=payload.title)
            return CreateConversationResponse(
                session_id=conv.session_id,
                title=conv.title,
                created_at=conv.created_at,
                updated_at=conv.updated_at,
            )
        except Exception as exc:
            raise _handle_memory_error(exc) from exc

    @api_router.get("/conversations", response_model=ListConversationsResponse)
    async def list_conversations(
        limit: int = Query(default=20, ge=1, le=100),
        cursor: Optional[str] = Query(default=None),
        service: ConversationMemoryService = Depends(service_provider),
    ) -> ListConversationsResponse:
        try:
            page = await service.list_sessions(limit=limit, cursor=cursor)
            items = [
                ConversationSummaryItem(
                    session_id=c.session_id,
                    title=c.title,
                    created_at=c.created_at,
                    updated_at=c.updated_at,
                    message_count=c.message_count or 0,
                    has_summary=bool(c.summary.strip()),
                )
                for c in page.conversations
            ]
            return ListConversationsResponse(
                conversations=items,
                next_cursor=page.next_cursor,
                has_more=page.has_more,
            )
        except Exception as exc:
            raise _handle_memory_error(exc) from exc

    @api_router.get("/conversations/{session_id}", response_model=GetConversationResponse)
    async def get_conversation(
        session_id: str,
        limit: int = Query(default=50, ge=1, le=500),
        cursor: Optional[str] = Query(default=None),
        include_failed: bool = Query(default=True),
        service: ConversationMemoryService = Depends(service_provider),
    ) -> GetConversationResponse:
        try:
            conv, msg_page = await service.get_session_with_messages(
                session_id,
                limit=limit,
                cursor=cursor,
                include_failed=include_failed,
            )
            return GetConversationResponse(
                session_id=conv.session_id,
                title=conv.title,
                created_at=conv.created_at,
                updated_at=conv.updated_at,
                summary=conv.summary,
                summary_through_sequence=conv.summary_through_sequence,
                message_count=conv.message_count or 0,
                messages=[MessageItem(**m.model_dump()) for m in msg_page.messages],
                next_cursor=msg_page.next_cursor,
                has_more=msg_page.has_more,
            )
        except Exception as exc:
            raise _handle_memory_error(exc) from exc

    @api_router.patch("/conversations/{session_id}", response_model=CreateConversationResponse)
    async def rename_conversation(
        session_id: str,
        payload: RenameConversationRequest,
        service: ConversationMemoryService = Depends(service_provider),
    ) -> CreateConversationResponse:
        try:
            updated = await service.rename_session(session_id, payload.title)
            return CreateConversationResponse(
                session_id=updated.session_id,
                title=updated.title,
                created_at=updated.created_at,
                updated_at=updated.updated_at,
            )
        except Exception as exc:
            raise _handle_memory_error(exc) from exc

    @api_router.delete("/conversations/{session_id}", response_model=DeleteConversationResponse)
    async def delete_conversation(
        session_id: str,
        service: ConversationMemoryService = Depends(service_provider),
    ) -> DeleteConversationResponse:
        try:
            await service.delete_session(session_id)
            return DeleteConversationResponse(session_id=session_id, deleted=True, status="deleted")
        except Exception as exc:
            raise _handle_memory_error(exc) from exc

    return api_router


router = create_memory_router()


def create_standalone_app(
    service: Optional[ConversationMemoryService] = None,
    *,
    query_handler: Optional[TurnHandler] = None,
) -> FastAPI:
    """Create a standalone FastAPI app exposing session APIs and POST /api/v1/query.

    Useful for isolated development, verification, and acceptance tests without modifying
    the main AgentVerse controller.
    """
    active_service = service or ConversationMemoryService(settings=load_memory_settings())

    async def _default_handler(
        session_id: str,
        query: str,
        context: Dict[str, Any],
        request_id: str,
    ) -> Tuple[str, Optional[str], Dict[str, Any]]:
        prompt = format_prompt_with_memory(
            query=query,
            history=context.get("history") or [],
            conversation_summary=context.get("conversation_summary") or "",
        )
        return f"Echo response for query in session {session_id}:\n{prompt}", "general", {}

    handler = query_handler or _default_handler

    app = FastAPI(title="AgentVerse Conversational Memory API")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(create_memory_router(lambda: active_service))

    @app.post("/api/v1/query", response_model=MemoryQueryResponse)
    async def memory_query(payload: MemoryQueryRequest) -> MemoryQueryResponse:
        if not payload.query or not payload.query.strip():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Query cannot be empty.")
        base_ctx = dict(payload.context or {})
        if payload.mode and payload.mode != "Auto":
            base_ctx["requested_mode"] = payload.mode
        try:
            result = await active_service.run_turn(
                query=payload.query,
                session_id=payload.session_id,
                request_id=payload.request_id,
                base_context=base_ctx,
                handler=handler,
            )
            return MemoryQueryResponse(
                session_id=result["session_id"],
                request_id=result["request_id"],
                message_id=result["message_id"],
                final_synthesized_answer=result["final_synthesized_answer"],
                agent=result.get("agent"),
                status=result.get("status", "COMPLETED"),
                replayed=bool(result.get("replayed", False)),
                memory=MemoryUsageResponse(**(result.get("memory") or {})),
            )
        except Exception as exc:
            raise _handle_memory_error(exc) from exc

    return app
