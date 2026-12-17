"""Metrics service layer — PromQL queries, parsing, and validation."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.validation import parse_window, to_float, validate_route
from app.services.http_client import UpstreamTelemetryError
from app.services.prometheus import PrometheusClient

logger = logging.getLogger(__name__)


class MetricError(BaseModel):
    """Per-metric query error captured during partial overview failures."""

    metric: str
    error: str


class MetricsOverview(BaseModel):
    """Snapshot of all core gateway metric families."""

    routes: list[str]
    throughput: dict[str, float] = Field(default_factory=dict)
    p95_latency_ms: dict[str, float] = Field(default_factory=dict)
    p99_latency_ms: dict[str, float] = Field(default_factory=dict)
    error_rate: dict[str, float] = Field(default_factory=dict)
    circuit_breaker: dict[str, str] = Field(default_factory=dict)
    rate_limit_rejections: dict[str, float] = Field(default_factory=dict)
    errors: list[MetricError] = Field(default_factory=list)


class MetricPoint(BaseModel):
    """Single timestamped data point in a metric range series."""

    timestamp: str
    value: float


class MetricsRange(BaseModel):
    """Time-series response for a single metric over a look-back window."""

    metric: str
    route: str | None = None
    window: str
    start: str
    end: str
    series: dict[str, list[MetricPoint]] = Field(default_factory=dict)
    errors: list[MetricError] = Field(default_factory=list)


_QUERY_TEMPLATES: dict[str, str] = {
    "request_count": (
        'sum by (routeId) (increase({http_total}{{routeId=~"{route}"}}[{window}]))'
    ),
    "throughput": (
        'sum(rate({http_total}{{routeId=~"{route}"}}[{window}])) by (routeId)'
    ),
    "p50_latency": (
        'histogram_quantile(0.50, sum(rate({http_bucket}{{routeId=~"{route}"}}[{window}])) by (routeId, le))'
    ),
    "p95_latency": (
        'histogram_quantile(0.95, sum(rate({http_bucket}{{routeId=~"{route}"}}[{window}])) by (routeId, le))'
    ),
    "p99_latency": (
        'histogram_quantile(0.99, sum(rate({http_bucket}{{routeId=~"{route}"}}[{window}])) by (routeId, le))'
    ),
    "error_5xx_count": (
        'sum by (routeId) (increase({http_total}{{routeId=~"{route}",httpStatusCode=~"5.."}}[{window}]))'
    ),
    "error_rate": (
        '(sum by (routeId) (rate({http_total}{{routeId=~"{route}",httpStatusCode=~"5.."}}[{window}])) '
        'or sum by (routeId) (rate({http_total}{{routeId=~"{route}"}}[{window}])) * 0) '
        '/ sum by (routeId) (rate({http_total}{{routeId=~"{route}"}}[{window}]))'
    ),
    "circuit_breaker": '{cb_state}{{name=~"{breaker}"}} == 1',
    "circuit_breaker_window": 'max_over_time({cb_state}{{name=~"{breaker}"}}[{window}]) == 1',
    "rate_limit_rejections": (
        'sum by (routeId) (increase({rl_total}{{routeId=~"{route}"}}[{window}]))'
    ),
}

_PUBLIC_METRICS = (
    "throughput",
    "p95_latency",
    "p99_latency",
    "error_rate",
    "circuit_breaker",
    "rate_limit_rejections",
)

_CB_STATE_PRIORITY: dict[str, int] = {
    "OPEN": 4,
    "FORCED_OPEN": 4,
    "HALF_OPEN": 3,
    "DISABLED": 2,
    "METRICS_ONLY": 2,
    "CLOSED": 1,
}


def build_promql(
    metric: str,
    *,
    route: str | None = None,
    window: str = "1m",
) -> str:
    """Build a canonical PromQL query for a named gateway metric."""
    template = _QUERY_TEMPLATES.get(metric)
    if template is None:
        raise ValueError(
            f"Unknown metric '{metric}'. Supported: {', '.join(_QUERY_TEMPLATES)}"
        )
    parse_window(window)
    route_match = validate_route(route) or ".+"
    if metric in ("circuit_breaker", "circuit_breaker_window"):
        breaker = (
            ".+"
            if route_match == ".+"
            else settings.circuit_breaker_route_map.get(route_match, route_match)
        )
        return template.format(
            cb_state=settings.metric_circuit_breaker_state,
            breaker=breaker,
            window=window,
        )
    return template.format(
        http_total=settings.metric_http_requests_total,
        http_bucket=settings.metric_http_requests_seconds_bucket,
        rl_total=settings.metric_rate_limit_rejected_total,
        route=route_match,
        window=window,
    )


def extract_vector(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract the result list from a Prometheus API response."""
    result = payload.get("data", {}).get("result", [])
    return result if isinstance(result, list) else []


def parse_route_values(
    results: list[dict[str, Any]],
    *,
    scale: float = 1.0,
    default_route: str | None = "*",
) -> dict[str, float]:
    """Map routeId/route labels from an instant vector to float values."""
    out: dict[str, float] = {}
    for item in results:
        metric = item.get("metric", {})
        route = metric.get("routeId") or metric.get("route") or default_route
        if not route:
            continue
        pair = item.get("value", [None, None])
        val = to_float(pair[1] if len(pair) > 1 else None)
        if val is not None:
            out[str(route)] = val * scale
    return out


def breaker_to_routes_map() -> dict[str, list[str]]:
    """Invert circuit_breaker_route_map from breaker name to gateway route IDs."""
    mapping: dict[str, list[str]] = {}
    for route_id, breaker_name in settings.circuit_breaker_route_map.items():
        mapping.setdefault(breaker_name, []).append(route_id)
    return mapping


def pick_worse_cb_state(current: str | None, candidate: str) -> str:
    """Return whichever Resilience4j breaker state has higher severity."""
    normalized = candidate.upper()
    if current is None or _CB_STATE_PRIORITY.get(normalized, 2) > _CB_STATE_PRIORITY.get(
        current, 2
    ):
        return normalized
    return current


def parse_cb_by_route(results: list[dict[str, Any]]) -> dict[str, str]:
    """Parse active Resilience4j breaker states by priority and map them to routes."""
    by_breaker: dict[str, str] = {}
    for item in results:
        metric = item.get("metric", {})
        name = metric.get("name")
        state = metric.get("state")
        pair = item.get("value", [None, None])
        val = to_float(pair[1] if len(pair) > 1 else None)
        if not (name and state and val == 1.0):
            continue
        key = str(name)
        by_breaker[key] = pick_worse_cb_state(by_breaker.get(key), str(state))

    breaker_to_routes = breaker_to_routes_map()

    by_route: dict[str, str] = {}
    for breaker_name, state in by_breaker.items():
        mapped_routes = breaker_to_routes.get(breaker_name)
        if mapped_routes:
            for route_id in mapped_routes:
                by_route[route_id] = state
        else:
            by_route[breaker_name] = state
    return by_route


def _range_values(
    results: list[dict[str, Any]],
    *,
    scale: float = 1.0,
) -> dict[str, list[MetricPoint]]:
    series: dict[str, list[MetricPoint]] = {}
    for item in results:
        labels = item.get("metric", {})
        name, state = labels.get("name", ""), labels.get("state", "")
        key = (
            f"{name}:{state}"
            if name and state
            else labels.get("routeId", labels.get("route", "*"))
        )
        points: list[MetricPoint] = []
        for ts, raw_val in item.get("values", []):
            val = to_float(raw_val)
            ts_num = to_float(ts)
            if val is None or ts_num is None:
                continue
            ts_iso = datetime.fromtimestamp(ts_num, tz=UTC).isoformat()
            points.append(MetricPoint(timestamp=ts_iso, value=val * scale))
        if points:
            series.setdefault(key, []).extend(points)
    for points in series.values():
        points.sort(key=lambda p: p.timestamp)
    return series


class MetricsService:
    """Read-only Prometheus metrics service."""

    def __init__(self, client: PrometheusClient | None = None) -> None:
        self.client = client or PrometheusClient()

    async def overview(self) -> MetricsOverview:
        """Return a current snapshot of all core metric families."""
        queries = {metric: build_promql(metric) for metric in _PUBLIC_METRICS}
        keys = list(queries.keys())
        outcomes = await asyncio.gather(
            *(self.client.query(queries[k]) for k in keys),
            return_exceptions=True,
        )

        vectors: dict[str, list[dict[str, Any]]] = {}
        errors: list[MetricError] = []
        for key, outcome in zip(keys, outcomes, strict=True):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            if isinstance(outcome, BaseException):
                msg = f"{type(outcome).__name__}: {outcome}"
                logger.warning("Prometheus overview query '%s' failed: %s", key, msg)
                errors.append(MetricError(metric=key, error=msg))
                vectors[key] = []
            else:
                vectors[key] = extract_vector(outcome)

        if len(errors) == len(keys):
            raise UpstreamTelemetryError(
                "All Prometheus queries failed: "
                + "; ".join(f"{e.metric}: {e.error}" for e in errors)
            )

        throughput = parse_route_values(vectors["throughput"])
        p95_latency = parse_route_values(vectors["p95_latency"], scale=1000.0)
        p99_latency = parse_route_values(vectors["p99_latency"], scale=1000.0)
        error_rate = parse_route_values(vectors["error_rate"])
        cb_by_route = parse_cb_by_route(vectors["circuit_breaker"])
        rate_limit_rejections = parse_route_values(vectors["rate_limit_rejections"])

        all_routes: set[str] = set()
        for data in (
            throughput,
            p95_latency,
            p99_latency,
            error_rate,
            rate_limit_rejections,
            cb_by_route,
        ):
            all_routes.update(data.keys())

        return MetricsOverview(
            routes=sorted(all_routes),
            throughput=throughput,
            p95_latency_ms=p95_latency,
            p99_latency_ms=p99_latency,
            error_rate=error_rate,
            circuit_breaker=cb_by_route,
            rate_limit_rejections=rate_limit_rejections,
            errors=errors,
        )

    async def range_query(
        self,
        metric: str,
        route: str | None,
        window: str,
    ) -> MetricsRange:
        """Return time-series points for a single metric over a time window."""
        if metric not in _PUBLIC_METRICS:
            raise ValueError(
                f"Unknown metric '{metric}'. Supported: {', '.join(_PUBLIC_METRICS)}"
            )

        clean_route = validate_route(route)
        promql = build_promql(metric, route=clean_route)
        window_seconds = parse_window(window)
        end = datetime.now(UTC)
        start = end - timedelta(seconds=window_seconds)

        payload = await self.client.query_range(
            promql,
            start=start.isoformat(),
            end=end.isoformat(),
            step="15s",
        )
        scale = 1000.0 if metric in ("p95_latency", "p99_latency") else 1.0
        series = _range_values(extract_vector(payload), scale=scale)

        return MetricsRange(
            metric=metric,
            route=clean_route,
            window=window,
            start=start.isoformat(),
            end=end.isoformat(),
            series=series,
        )

    async def close(self) -> None:
        """Close the underlying Prometheus HTTP client."""
        await self.client.close()
