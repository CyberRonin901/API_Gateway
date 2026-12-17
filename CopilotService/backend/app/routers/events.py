"""Server-Sent Events router for real-time incident and telemetry alerts."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.services.events import event_bus

router = APIRouter(prefix="/api", tags=["events"])


def _format_sse(event: str, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/events")
async def stream_events(request: Request) -> StreamingResponse:
    """Stream real-time incident and telemetry alert events over SSE."""
    detector = getattr(request.app.state, "detector", None)
    bus = detector.events if detector is not None else event_bus
    queue = bus.subscribe()

    async def _generator() -> AsyncIterator[str]:
        try:
            yield _format_sse(
                "connected",
                {
                    "telemetry_missing": (
                        detector.telemetry_missing if detector is not None else False
                    ),
                    "reasons": (
                        detector.telemetry_missing_reasons
                        if detector is not None
                        else []
                    ),
                },
            )
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                    if item is None:
                        break
                    yield _format_sse(
                        item.event,
                        {"timestamp": item.timestamp, **item.data},
                    )
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            bus.unsubscribe(queue)

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
