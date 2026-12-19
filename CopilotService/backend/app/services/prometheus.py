from typing import Any

from app.core.config import settings
from app.services.http_client import TelemetryHttpClient


class PrometheusClient(TelemetryHttpClient):
    def __init__(self, timeout: float = 10.0) -> None:
        super().__init__(base_url=settings.prometheus_url, name="Prometheus", timeout=timeout)

    async def query(self, promql: str, time: str | None = None) -> dict[str, Any]:
        params = {"query": promql}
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
        return await self._get_json(
            "/api/v1/query_range",
            {"query": promql, "start": start, "end": end, "step": step},
        )

    async def label_values(
        self,
        label: str,
        *,
        match: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if match is not None:
            params["match[]"] = match
        if start is not None:
            params["start"] = start
        if end is not None:
            params["end"] = end
        return await self._get_json(f"/api/v1/label/{label}/values", params or None)
