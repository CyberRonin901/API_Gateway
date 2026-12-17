"""Chat orchestrator endpoints — SSE streaming chat and session history."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.core.sse import format_sse, sse_response
from app.core.state import get_services
from app.services.chat_service import ChatConfigurationError
from app.services.chat_store import ChatMessageRecord, ChatStorageError

router = APIRouter(prefix="/api", tags=["chat"])


class ChatRequest(BaseModel):
    """Request payload for ``POST /api/chat``."""

    model_config = ConfigDict(str_strip_whitespace=True)

    message: str = Field(min_length=1)
    session_id: str | None = Field(default=None, min_length=1)


class ChatHistoryResponse(BaseModel):
    """Chronological chat history for a single session."""

    session_id: str
    messages: list[ChatMessageRecord]


@router.post("/chat")
async def post_chat(request: Request, body: ChatRequest) -> StreamingResponse:
    """Stream an ops copilot response over Server-Sent Events."""
    services = get_services(request)
    session_id = body.session_id or str(uuid4())
    try:
        recent_records = await services.chat.prepare_turn(session_id)
    except (ChatConfigurationError, ChatStorageError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    async def _generator() -> AsyncIterator[str]:
        async for event, data in services.chat.stream_chat(
            session_id=session_id,
            message=body.message,
            recent_records=recent_records,
            services=services,
            is_disconnected=request.is_disconnected,
        ):
            yield format_sse(event, data)

    return sse_response(_generator())


@router.get("/chat/history", response_model=ChatHistoryResponse)
async def get_chat_history(
    request: Request,
    session_id: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1),
        Query(),
    ],
    limit: int = Query(default=50, ge=1, le=200),
) -> ChatHistoryResponse:
    """Return recent persisted messages for ``session_id``."""
    services = get_services(request)
    try:
        messages = await services.chat.get_history(session_id, limit=limit)
    except ChatStorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return ChatHistoryResponse(session_id=session_id, messages=messages)
