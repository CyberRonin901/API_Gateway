import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass(slots=True)
class ServerEvent:
    event: str
    data: dict[str, Any]
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


class EventBus:
    def __init__(self, max_queue_size: int = 100) -> None:
        self._subscribers: set[asyncio.Queue[ServerEvent | None]] = set()
        self._max_queue_size = max_queue_size

    def subscribe(self) -> asyncio.Queue[ServerEvent | None]:
        queue: asyncio.Queue[ServerEvent | None] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[ServerEvent | None]) -> None:
        self._subscribers.discard(queue)

    def _enqueue(
        self, queue: asyncio.Queue[ServerEvent | None], item: ServerEvent | None
    ) -> None:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(item)

    def publish(self, event: str, data: dict[str, Any]) -> ServerEvent:
        payload = ServerEvent(event=event, data=data)
        for queue in self._subscribers:
            self._enqueue(queue, payload)
        return payload

    def close(self) -> None:
        for queue in self._subscribers:
            self._enqueue(queue, None)
