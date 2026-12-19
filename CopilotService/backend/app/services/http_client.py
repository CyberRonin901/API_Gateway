from typing import Any

import httpx


class UpstreamTelemetryError(RuntimeError):
    pass


class TelemetryHttpClient:
    def __init__(self, base_url: str, name: str, timeout: float = 10.0) -> None:
        self.base_url = base_url
        self.name = name
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout)

    async def _get_json(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            resp = await self._client.get(path, params=params)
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

        if not isinstance(payload, dict):
            raise UpstreamTelemetryError(f"{self.name} error: unexpected payload")
        if payload.get("status", "success") != "success":
            raise UpstreamTelemetryError(
                f"{self.name} error: {payload.get('error', 'unknown')}"
            )

        return payload

    async def close(self) -> None:
        await self._client.aclose()
