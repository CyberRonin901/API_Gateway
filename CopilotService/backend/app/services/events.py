"""In-memory pub/sub event bus for Server-Sent Events (GET /api/events)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass(slots=True)
class ServerEvent:
    """Single SSE payload emitted by the copilot backend."""

    event: str
    data: dict[str, Any]
    timestamp: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat()
    )


class EventBus:
    """Broadcasts events to all connected SSE subscribers without blocking."""

    def __init__(self, max_queue_size: int = 100) -> None:
        self._subscribers: set[asyncio.Queue[ServerEvent | None]] = set()
        self._max_queue_size = max_queue_size

    def subscribe(self) -> asyncio.Queue[ServerEvent | None]:
        """Register a new subscriber queue."""
        queue: asyncio.Queue[ServerEvent | None] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[ServerEvent | None]) -> None:
        """Remove a subscriber queue."""
        self._subscribers.discard(queue)

    def _enqueue(
        self, queue: asyncio.Queue[ServerEvent | None], item: ServerEvent | None
    ) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def publish(self, event: str, data: dict[str, Any]) -> ServerEvent:
        """Publish an event to all subscribers without awaiting."""
        payload = ServerEvent(event=event, data=data)
        for queue in list(self._subscribers):
            self._enqueue(queue, payload)
        return payload

    def close(self) -> None:
        """Notify all active SSE subscribers to close promptly on shutdown."""
        for queue in list(self._subscribers):
            self._enqueue(queue, None)


event_bus = EventBus()
