import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.core.sse import SSE_KEEPALIVE, format_sse, sse_response
from app.core.state import get_services

router = APIRouter(prefix="/api", tags=["events"])


@router.get("/events")
async def stream_events(request: Request) -> StreamingResponse:
    services = get_services(request)
    detector = services.detector
    bus = services.events
    queue = bus.subscribe()

    async def _generator() -> AsyncIterator[str]:
        try:
            yield format_sse(
                "connected",
                {
                    "telemetry_missing": detector.telemetry_missing,
                    "reasons": detector.telemetry_missing_reasons,
                },
            )
            while not await request.is_disconnected():
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except TimeoutError:
                    yield SSE_KEEPALIVE
                    continue
                if item is None:
                    break
                yield format_sse(item.event, {"timestamp": item.timestamp, **item.data})
        finally:
            bus.unsubscribe(queue)

    return sse_response(_generator())
