"""Pydantic request and response schemas for Conversational Memory REST APIs (PRD §9)."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class CreateConversationRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)


class CreateConversationResponse(BaseModel):
    session_id: str
    title: str
    created_at: str
    updated_at: str


class RenameConversationRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)


class ConversationSummaryItem(BaseModel):
    session_id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int = 0
    has_summary: bool = False


class ListConversationsResponse(BaseModel):
    conversations: List[ConversationSummaryItem] = Field(default_factory=list)
    next_cursor: Optional[str] = None
    has_more: bool = False


class MessageItem(BaseModel):
    message_id: str
    session_id: str
    role: Literal["user", "assistant"]
    content: str
    sequence_number: int
    request_id: Optional[str] = None
    agent: Optional[str] = None
    status: Literal["pending", "completed", "failed"] = "completed"
    created_at: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


class GetConversationResponse(BaseModel):
    session_id: str
    title: str
    created_at: str
    updated_at: str
    summary: str = ""
    summary_through_sequence: int = 0
    message_count: int = 0
    messages: List[MessageItem] = Field(default_factory=list)
    next_cursor: Optional[str] = None
    has_more: bool = False


class DeleteConversationResponse(BaseModel):
    session_id: str
    deleted: bool = True
    status: Literal["deleted"] = "deleted"


class MemoryQueryRequest(BaseModel):
    query: str
    session_id: Optional[str] = None
    request_id: Optional[str] = None
    mode: Optional[str] = "Auto"
    context: Optional[Dict[str, Any]] = None


class MemoryUsageResponse(BaseModel):
    history_messages_used: int = 0
    summary_used: bool = False
    estimated_tokens: int = 0
    trimmed_messages: int = 0
    summary_updated: bool = False


class MemoryQueryResponse(BaseModel):
    session_id: str
    request_id: str
    message_id: str
    final_synthesized_answer: str
    agent: Optional[str] = None
    status: str = "COMPLETED"
    replayed: bool = False
    memory: MemoryUsageResponse = Field(default_factory=MemoryUsageResponse)


class MemoryHealthResponse(BaseModel):
    status: str
    database: Dict[str, Any]
    config: Dict[str, Any]
