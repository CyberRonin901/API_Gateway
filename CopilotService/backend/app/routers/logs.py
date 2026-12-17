"""Logs API endpoints — search/history and real-time SSE tailing."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.core.config import settings
from app.core.sse import format_sse, sse_response
from app.core.state import get_services
from app.services.http_client import UpstreamTelemetryError
from app.services.logs_service import LogFilter, LogsResponse

router = APIRouter(prefix="/api", tags=["logs"])


@router.get("/logs", response_model=LogsResponse)
async def get_logs(
    request: Request,
    route: str | None = Query(default=None),
    level: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=settings.logs_default_limit, ge=1, le=settings.logs_max_limit),
    window: str | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    direction: Literal["backward", "forward"] = Query(default="backward"),
) -> LogsResponse:
    """Query gateway logs from Loki with optional route, level, and status filters."""
    service = get_services(request).logs
    try:
        return await service.search_logs(
            route=route,
            level=level,
            status=status,
            limit=limit,
            window=window,
            start=start,
            end=end,
            direction=direction,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UpstreamTelemetryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/logs/stream")
async def stream_logs(
    request: Request,
    route: str | None = Query(default=None),
    level: str | None = Query(default=None),
    status: str | None = Query(default=None),
    since: str | None = Query(
        default=None,
        description="Optional start cursor (nanosecond epoch or ISO-8601 timestamp)",
    ),
) -> StreamingResponse:
    """Stream live gateway logs over SSE by polling Loki."""
    service = get_services(request).logs
    try:
        log_filter = LogFilter.from_raw(route=route, level=level, status=status)
        cursor_ns = service.resolve_stream_cursor(
            since=since,
            last_event_id=request.headers.get("last-event-id"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def _generator() -> AsyncIterator[str]:
        async for frame in service.tail_logs(
            log_filter,
            cursor_ns=cursor_ns,
            is_disconnected=request.is_disconnected,
        ):
            if frame is None:
                yield ": keepalive\n\n"
            else:
                event, data, event_id = frame
                yield format_sse(event, data, event_id=event_id)

    return sse_response(_generator())
