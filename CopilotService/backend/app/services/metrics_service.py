"""Metrics service layer — PromQL queries, parsing, and validation.

Used by both the metrics API router and the detector / LLM tools.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.prometheus import PrometheusClient

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

_ROUTE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_WINDOW_RE = re.compile(r"^(\d+)(s|m|h)$")
_MAX_WINDOW_SECONDS = 24 * 3600


def validate_route(route: str | None) -> str:
    """Validate and normalise a route filter.

    Returns ``".+"`` when no route is given (match everything).
    Raises ValueError for unsafe or empty values.
    """
    if route is None or route == "":
        return ".+"
    if not _ROUTE_RE.fullmatch(route):
        raise ValueError(
            f"Invalid route '{route}'. Use only letters, digits, '-' and '_'."
        )
    return route


def parse_window(window: str) -> int:
    """Parse a Prometheus duration string into seconds.

    Accepts positive integers only, capped at 24h.
    Rejects negatives, floats, 'd'/'w' units, and anything > 24h.
    """
    m = _WINDOW_RE.match(window.strip())
    if not m:
        raise ValueError(
            f"Invalid window '{window}'. Use a positive integer with s/m/h, "
            f"max 24h (e.g. 5m, 1h, 24h)."
        )
    value = int(m.group(1))
    unit = m.group(2)
    if value <= 0:
        raise ValueError("window must be positive")
    seconds = value * {"s": 1, "m": 60, "h": 3600}[unit]
    if seconds > _MAX_WINDOW_SECONDS:
        raise ValueError(f"window {window} exceeds 24h maximum")
    return seconds


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class MetricError(BaseModel):
    metric: str
    error: str


class MetricsOverview(BaseModel):
    routes: list[str]
    throughput: dict[str, float] = Field(default_factory=dict)
    p95_latency_ms: dict[str, float] = Field(default_factory=dict)
    p99_latency_ms: dict[str, float] = Field(default_factory=dict)
    error_rate: dict[str, float] = Field(default_factory=dict)
    circuit_breaker: dict[str, str] = Field(default_factory=dict)
    rate_limit_rejections: dict[str, float] = Field(default_factory=dict)
    errors: list[MetricError] = Field(default_factory=list)


class MetricPoint(BaseModel):
    timestamp: str
    value: float


class MetricsRange(BaseModel):
    metric: str
    route: str | None = None
    window: str
    start: str
    end: str
    series: dict[str, list[MetricPoint]] = Field(default_factory=dict)
    errors: list[MetricError] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# PromQL query templates
# ---------------------------------------------------------------------------
# Micrometer tags: routeId, httpStatusCode, status (OK, ERROR, etc.)
# Resilience4j: resilience4jcircuitbreakerstate{name=...,state=...} == 1
_QUERY_TEMPLATES: dict[str, str] = {
    "throughput": (
        'sum(rate({http_total}{{routeId=~"{route}"}}[1m])) by (routeId)'
    ),
    "p95_latency": (
        'histogram_quantile(0.95, sum(rate({http_bucket}{{routeId=~"{route}"}}[1m])) by (routeId, le))'
    ),
    "p99_latency": (
        'histogram_quantile(0.99, sum(rate({http_bucket}{{routeId=~"{route}"}}[1m])) by (routeId, le))'
    ),
    # Error rate with `or ... * 0` so healthy routes return 0 instead of nothing.
    "error_rate": (
        '(sum by (routeId) (rate({http_total}{{routeId=~"{route}",httpStatusCode=~"5.."}}[1m])) '
        'or sum by (routeId) (rate({http_total}{{routeId=~"{route}"}}[1m])) * 0) '
        '/ sum by (routeId) (rate({http_total}{{routeId=~"{route}"}}[1m]))'
    ),
    # Circuit breaker: one series per state label, value==1 for active.
    "circuit_breaker": (
        '{cb_state}{{name=~"{breaker}"}} == 1'
    ),
    # 429s: cumulative counter → increase over window.
    "rate_limit_rejections": (
        'sum by (routeId) (increase({rl_total}{{routeId=~"{route}"}}[1m]))'
    ),
}


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def _extract_vector(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data", {})
    result = data.get("result", [])
    return result if isinstance(result, list) else []


def _finite(value_raw: Any) -> float | None:
    """Convert to float, skipping None, NaN, and ±inf."""
    if value_raw is None:
        return None
    try:
        v = float(value_raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v


def _route_values(results: list[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for item in results:
        metric = item.get("metric", {})
        route = metric.get("routeId", metric.get("route", "*"))
        v = _finite(item.get("value", [None, None])[1])
        if v is not None:
            out[route] = v
    return out


def _latency_values_ms(results: list[dict[str, Any]]) -> dict[str, float]:
    """Parse histogram_quantile output — value is seconds, convert to ms."""
    out: dict[str, float] = {}
    for item in results:
        metric = item.get("metric", {})
        route = metric.get("routeId", metric.get("route", "*"))
        v = _finite(item.get("value", [None, None])[1])
        if v is not None:
            out[route] = v * 1000.0
    return out


def _cb_state_values(results: list[dict[str, Any]]) -> dict[str, str]:
    """Read the active circuit-breaker state from the `state` label.

    Only series with value==1 are considered active (Resilience4j emits
    one series per state label with value 1 for active, 0 for inactive).
    """
    out: dict[str, str] = {}
    for item in results:
        metric = item.get("metric", {})
        name = metric.get("name", "*")
        state = metric.get("state", "")
        v = _finite(item.get("value", [None, None])[1])
        if not state or v is None or v != 1.0:
            continue
        out[name] = state.upper()
    return out


def _range_values(results: list[dict[str, Any]]) -> dict[str, list[MetricPoint]]:
    series: dict[str, list[MetricPoint]] = {}
    for item in results:
        metric_labels = item.get("metric", {})
        name = metric_labels.get("name", "")
        state = metric_labels.get("state", "")
        if name and state:
            key = f"{name}:{state}"
        else:
            key = metric_labels.get("routeId", metric_labels.get("route", "*"))
        points: list[MetricPoint] = []
        for ts, val in item.get("values", []):
            v = _finite(val)
            if v is None:
                continue
            try:
                ts_str = datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()
            except (TypeError, ValueError):
                continue
            points.append(MetricPoint(timestamp=ts_str, value=v))
        if points:
            series.setdefault(key, []).extend(points)
    for key in series:
        series[key].sort(key=lambda p: p.timestamp)
    return series


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class MetricsService:
    """Read-only Prometheus metrics service."""

    def __init__(self, client: PrometheusClient | None = None) -> None:
        self.client = client or PrometheusClient()

    async def overview(self) -> MetricsOverview:
        """Return a current snapshot of all core metric families."""
        route = validate_route(None)

        http_total = settings.metric_http_requests_total
        http_bucket = settings.metric_http_requests_seconds_bucket
        cb_state = settings.metric_circuit_breaker_state
        rl_total = settings.metric_rate_limit_rejected_total

        queries = {
            "throughput": _QUERY_TEMPLATES["throughput"].format(
                http_total=http_total, route=route
            ),
            "p95_latency": _QUERY_TEMPLATES["p95_latency"].format(
                http_bucket=http_bucket, route=route
            ),
            "p99_latency": _QUERY_TEMPLATES["p99_latency"].format(
                http_bucket=http_bucket, route=route
            ),
            "error_rate": _QUERY_TEMPLATES["error_rate"].format(
                http_total=http_total, route=route
            ),
            "circuit_breaker": _QUERY_TEMPLATES["circuit_breaker"].format(
                cb_state=cb_state, breaker=".+"
            ),
            "rate_limit_rejections": _QUERY_TEMPLATES["rate_limit_rejections"].format(
                rl_total=rl_total, route=route
            ),
        }

        # Run all queries in parallel; failures are captured per-metric.
        results: dict[str, tuple[list[dict[str, Any]] | None, str | None]] = {}
        async def _run(key: str, promql: str) -> None:
            try:
                payload = await self.client.query(promql)
                results[key] = (_extract_vector(payload), None)
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
                logger.error("Prometheus query '%s' failed: %s", key, error)
                results[key] = (None, error)

        await asyncio.gather(*(_run(k, v) for k, v in queries.items()))

        errors = [
            MetricError(metric=key, error=err)
            for key, (_, err) in results.items()
            if err is not None
        ]

        # Fail the request only if nothing worked
        if len(errors) == len(queries):
            raise RuntimeError(
                "All Prometheus queries failed: "
                + "; ".join(f"{e.metric}: {e.error}" for e in errors)
            )

        throughput = _route_values(results["throughput"][0] or [])
        p95_latency = _latency_values_ms(results["p95_latency"][0] or [])
        p99_latency = _latency_values_ms(results["p99_latency"][0] or [])
        error_rate = _route_values(results["error_rate"][0] or [])
        circuit_breaker_raw = _cb_state_values(results["circuit_breaker"][0] or [])
        rate_limit_rejections = _route_values(results["rate_limit_rejections"][0] or [])

        # Map breaker names to routes via config.
        cb_by_route: dict[str, str] = {}
        breaker_name_to_route = {
            v: k for k, v in settings.circuit_breaker_route_map.items()
        }
        for breaker_name, state in circuit_breaker_raw.items():
            route_id = breaker_name_to_route.get(breaker_name, breaker_name)
            cb_by_route[route_id] = state

        all_routes = set()
        for d in (throughput, p95_latency, p99_latency, error_rate, rate_limit_rejections):
            all_routes.update(d.keys())
        all_routes.update(cb_by_route.keys())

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
        if metric not in _QUERY_TEMPLATES:
            raise ValueError(
                f"Unknown metric '{metric}'. Supported: {', '.join(_QUERY_TEMPLATES)}"
            )
        
        route_match = validate_route(route)

        if metric == "circuit_breaker":
            # Breakers are labelled by name, so map the route to its breaker
            breaker = (
                ".+" if route_match == ".+"
                else settings.circuit_breaker_route_map.get(route_match, route_match)
            )
            promql = _QUERY_TEMPLATES[metric].format(
                cb_state=settings.metric_circuit_breaker_state, breaker=breaker
            )
        else:
            promql = _QUERY_TEMPLATES[metric].format(
                http_total=settings.metric_http_requests_total,
                http_bucket=settings.metric_http_requests_seconds_bucket,
                rl_total=settings.metric_rate_limit_rejected_total,
                route=route_match,
            )

        window_seconds = parse_window(window)
        end = datetime.now(timezone.utc)
        start = end - timedelta(seconds=window_seconds)

        try:
            payload = await self.client.query_range(
                promql,
                start=start.isoformat(),
                end=end.isoformat(),
                step="15s",
            )
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                f"Prometheus range query failed: {type(exc).__name__}: {exc}"
            ) from exc

        errors: list[MetricError] = []
        data = payload.get("data", {})
        result = data.get("result", [])
        if not isinstance(result, list):
            result = []

        series = _range_values(result)

        return MetricsRange(
            metric=metric,
            route=route,
            window=window,
            start=start.isoformat(),
            end=end.isoformat(),
            series=series,
            errors=errors,
        )
