"""Background RCA task scheduler (detached from the detector loop)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.services.incident_store import IncidentStore

logger = logging.getLogger(__name__)

RCARunner = Callable[[int], Awaitable[None]]


async def _default_rca_runner(incident_id: int) -> None:
    """Placeholder RCA runner until Phase 7 LLM RCA is wired in."""
    logger.info("RCA task queued for incident %s (LLM RCA not yet wired)", incident_id)


class RCAScheduler:
    """Schedules non-blocking RCA tasks and re-queues incomplete ones on startup."""

    def __init__(
        self,
        store: IncidentStore | None = None,
        runner: RCARunner | None = None,
    ) -> None:
        self._store = store or IncidentStore()
        self._runner = runner or _default_rca_runner
        self._tasks: dict[int, asyncio.Task[None]] = {}

    def schedule(self, incident_id: int) -> asyncio.Task[None] | None:
        """Schedule RCA for an incident without blocking the caller."""
        existing = self._tasks.get(incident_id)
        if existing is not None and not existing.done():
            return None

        async def _run() -> None:
            try:
                await self._runner(incident_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("RCA task failed for incident %s", incident_id)
            finally:
                self._tasks.pop(incident_id, None)

        task = asyncio.create_task(_run(), name=f"rca-{incident_id}")
        self._tasks[incident_id] = task
        return task

    async def requeue_incomplete(self) -> list[int]:
        """Re-queue any incidents left in 'pending' or 'running' on startup."""
        incidents = await self._store.get_pending_or_running_incidents()
        requeued: list[int] = []
        for inc in incidents:
            if inc.rca_status == "running":
                await self._store.update_rca_status(inc.id, "pending")
            self.schedule(inc.id)
            requeued.append(inc.id)
        if requeued:
            logger.info("Re-queued %d incomplete RCA incidents: %s", len(requeued), requeued)
        return requeued

    async def shutdown(self) -> None:
        """Cancel any active RCA tasks on application shutdown."""
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
