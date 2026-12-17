"""Loki read-only client backed by httpx.AsyncClient."""

from typing import Any

import httpx

from app.core.config import settings


class LokiClient:
    """Thin wrapper around the Loki HTTP API.

    Exposes:
      * ``/loki/api/v1/query``       — instant LogQL / metric query
      * ``/loki/api/v1/query_range`` — range LogQL query over a time window
      * ``/ready``                   — readiness probe
    """

    def __init__(self, timeout: float = 10.0) -> None:
        self.base_url = settings.loki_url
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._closed: bool = False

    async def _get_client(self) -> httpx.AsyncClient:
        if self._closed:
            raise RuntimeError("LokiClient is closed.")
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
            )
        return self._client

    async def ready(self) -> bool:
        """Return True if Loki responds to /ready with 2xx."""
        try:
            client = await self._get_client()
            resp = await client.get("/ready")
            return resp.is_success
        except httpx.HTTPError:
            return False

    @staticmethod
    def _raise_for_status(resp: httpx.Response) -> None:
        if resp.is_error:
            detail = resp.text.strip()[:300]
            msg = f"Loki HTTP {resp.status_code}: {detail}" if detail else f"Loki HTTP {resp.status_code}"
            raise httpx.HTTPStatusError(msg, request=resp.request, response=resp)

    async def query(self, logql: str, time: str | None = None) -> dict[str, Any]:
        """Execute an instant query against /loki/api/v1/query."""
        client = await self._get_client()
        params: dict[str, str] = {"query": logql}
        if time is not None:
            params["time"] = time
        resp = await client.get("/loki/api/v1/query", params=params)
        self._raise_for_status(resp)
        return resp.json()

    async def query_range(
        self,
        logql: str,
        start: str | int,
        end: str | int,
        limit: int = 100,
        direction: str = "backward",
    ) -> dict[str, Any]:
        """Execute a range query against /loki/api/v1/query_range."""
        client = await self._get_client()
        resp = await client.get(
            "/loki/api/v1/query_range",
            params={
                "query": logql,
                "start": str(start),
                "end": str(end),
                "limit": str(limit),
                "direction": direction,
            },
        )
        self._raise_for_status(resp)
        return resp.json()

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        self._closed = True
        if self._client is not None:
            await self._client.aclose()
            self._client = None
