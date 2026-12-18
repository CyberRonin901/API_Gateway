"""Typed application service container stored on FastAPI app.state."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import Request

if TYPE_CHECKING:
    from app.services.chat_service import ChatService
    from app.services.detector import IncidentDetector
    from app.services.events import EventBus
    from app.services.incident_store import IncidentStore
    from app.services.logs_service import LogsService
    from app.services.loki import LokiClient
    from app.services.metrics_service import MetricsService
    from app.services.prometheus import PrometheusClient
    from app.services.rag_service import RagService
    from app.services.rca_service import RCAScheduler


@dataclass
class AppServices:
    """Shared long-lived service instances wired in FastAPI lifespan."""

    prom: PrometheusClient
    loki: LokiClient
    store: IncidentStore
    events: EventBus
    metrics: MetricsService
    logs: LogsService
    detector: IncidentDetector
    rag: RagService
    chat: ChatService
    rca: RCAScheduler
    detector_task: asyncio.Task[None] | None = None


def get_services(request: Request) -> AppServices:
    """Return the AppServices container attached to the active FastAPI app."""
    return request.app.state.services
