"""Shared async HTTP JSON client for upstream telemetry stores."""

from __future__ import annotations

from typing import Any

import httpx


class UpstreamTelemetryError(RuntimeError):
    """Raised when Prometheus or Loki fails, returns HTTP >= 400, or returns an error payload."""


class TelemetryHttpClient:
    """Base async HTTP client enforcing status-envelope validation."""

    def __init__(self, base_url: str, name: str, timeout: float = 10.0) -> None:
        self.base_url = base_url
        self.name = name
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._closed = False

    async def _get_client(self) -> httpx.AsyncClient:
        if self._closed:
            raise RuntimeError(f"{self.name} client is closed.")
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
            )
        return self._client

    async def _get_json(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        client = await self._get_client()
        try:
            resp = await client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise UpstreamTelemetryError(f"{self.name} request failed: {exc}") from exc

        if resp.is_error:
            detail = resp.text.strip()[:300]
            msg = (
                f"{self.name} HTTP {resp.status_code}: {detail}"
                if detail
                else f"{self.name} HTTP {resp.status_code}"
            )
            raise UpstreamTelemetryError(msg)

        try:
            payload = resp.json()
        except ValueError as exc:
            raise UpstreamTelemetryError(f"{self.name} returned invalid JSON: {exc}") from exc

        if not isinstance(payload, dict) or (
            "status" in payload and payload["status"] != "success"
        ):
            err = payload.get("error", "unknown") if isinstance(payload, dict) else "unexpected payload"
            raise UpstreamTelemetryError(f"{self.name} error: {err}")

        return payload

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        self._closed = True
        if self._client is not None:
            await self._client.aclose()
            self._client = None
