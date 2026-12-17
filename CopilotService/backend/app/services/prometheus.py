"""Prometheus read-only client backed by httpx.AsyncClient."""

from typing import Any

import httpx

from app.core.config import settings


class PrometheusClient:
    """Thin wrapper around the Prometheus HTTP API.

    Only exposes the two read-only endpoints the copilot needs:
      * ``/api/v1/query``        — instant query
      * ``/api/v1/query_range``  — range query over a time window
    """

    def __init__(self, timeout: float = 10.0) -> None:
        self.base_url = settings.prometheus_url
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None


    async def _getClient(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
            )
        return self._client


    async def query(self, promql: str) -> dict[str, Any]:
        """Execute an instant query against /api/v1/query."""
        client = await self._getClient()
        resp = await client.get("/api/v1/query", params={"query": promql})
        resp.raise_for_status()
        return resp.json()


    async def query_range(
        self,
        promql: str,
        start: str,
        end: str,
        step: str = "15s",
    ) -> dict[str, Any]:
        
        """Execute a range query against /api/v1/query_range."""
        client = await self._getClient()
        resp = await client.get(
            "/api/v1/query_range",
            params={
                "query": promql,
                "start": start,
                "end": end,
                "step": step,
            },
        )
        resp.raise_for_status()
        return resp.json()


    async def close(self) -> None:
        """Close the underlying HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None