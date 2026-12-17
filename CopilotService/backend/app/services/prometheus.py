"""Prometheus read-only client backed by TelemetryHttpClient."""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.services.http_client import TelemetryHttpClient


class PrometheusClient(TelemetryHttpClient):
    """Thin wrapper around the Prometheus HTTP API."""

    def __init__(self, timeout: float = 10.0) -> None:
        super().__init__(base_url=settings.prometheus_url, name="Prometheus", timeout=timeout)

    async def query(self, promql: str, time: str | None = None) -> dict[str, Any]:
        """Execute an instant query against /api/v1/query."""
        params: dict[str, str] = {"query": promql}
        if time is not None:
            params["time"] = time
        return await self._get_json("/api/v1/query", params)

    async def query_range(
        self,
        promql: str,
        start: str,
        end: str,
        step: str = "15s",
    ) -> dict[str, Any]:
        """Execute a range query against /api/v1/query_range."""
        return await self._get_json(
            "/api/v1/query_range",
            {"query": promql, "start": start, "end": end, "step": step},
        )
