"""Loki read-only client backed by TelemetryHttpClient."""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.services.http_client import TelemetryHttpClient


class LokiClient(TelemetryHttpClient):
    """Thin wrapper around the Loki HTTP API."""

    def __init__(self, timeout: float = 10.0) -> None:
        super().__init__(base_url=settings.loki_url, name="Loki", timeout=timeout)

    async def query(self, logql: str, time: str | None = None) -> dict[str, Any]:
        """Execute an instant query against /loki/api/v1/query."""
        params: dict[str, str] = {"query": logql}
        if time is not None:
            params["time"] = time
        return await self._get_json("/loki/api/v1/query", params)

    async def query_range(
        self,
        logql: str,
        start: str | int,
        end: str | int,
        limit: int = 100,
        direction: str = "backward",
    ) -> dict[str, Any]:
        """Execute a range query against /loki/api/v1/query_range."""
        return await self._get_json(
            "/loki/api/v1/query_range",
            {
                "query": logql,
                "start": str(start),
                "end": str(end),
                "limit": str(limit),
                "direction": direction,
            },
        )
