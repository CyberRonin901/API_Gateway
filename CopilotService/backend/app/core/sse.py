"""Shared Server-Sent Events formatting and response helpers."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from fastapi.responses import StreamingResponse

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def format_sse(
    event: str,
    data: dict[str, object],
    event_id: str | None = None,
) -> str:
    """Format a single SSE event frame."""
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(data)}\n\n"


def sse_response(stream: AsyncIterator[str]) -> StreamingResponse:
    """Wrap an async SSE text iterator in a StreamingResponse with standard headers."""
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )
