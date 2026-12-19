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
    "configured_routes": '{route_info}{{routeId=~"{route}"}} == 1',
    "configured_routes_window": 'max_over_time({route_info}{{routeId=~"{route}"}}[{window}]) == 1',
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
        route_info=settings.metric_route_info,
        route=route_match,
        window=window,
    )


def extract_vector(payload: dict[str, Any]) -> list[dict[str, Any]]:
    result = payload.get("data", {}).get("result", [])
    return result if isinstance(result, list) else []


def sample_value(item: dict[str, Any]) -> float | None:
    pair = item.get("value")
    return to_float(pair[1]) if isinstance(pair, list) and len(pair) > 1 else None


def parse_route_values(
    results: list[dict[str, Any]],
    *,
    scale: float = 1.0,
    default_route: str | None = "*",
) -> dict[str, float]:
    out: dict[str, float] = {}
    for item in results:
        metric = item.get("metric", {})
        route = metric.get("routeId") or metric.get("route") or default_route
        val = sample_value(item)
        if route and val is not None:
            out[str(route)] = val * scale
    return out


def breaker_to_routes_map() -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for route_id, breaker_name in settings.circuit_breaker_route_map.items():
        mapping.setdefault(breaker_name, []).append(route_id)
    return mapping


def pick_worse_cb_state(current: str | None, candidate: str) -> str:
    normalized = candidate.upper()
    if current is None or _CB_STATE_PRIORITY.get(normalized, 2) > _CB_STATE_PRIORITY.get(
        current, 2
    ):
        return normalized
    return current


def parse_active_breakers(results: list[dict[str, Any]]) -> dict[str, str]:
    by_breaker: dict[str, str] = {}
    for item in results:
        metric = item.get("metric", {})
        name = metric.get("name")
        state = metric.get("state")
        if name and state and sample_value(item) == 1.0:
            key = str(name)
            by_breaker[key] = pick_worse_cb_state(by_breaker.get(key), str(state))
    return by_breaker


def parse_cb_by_route(results: list[dict[str, Any]]) -> dict[str, str]:
    breaker_to_routes = breaker_to_routes_map()
    by_route: dict[str, str] = {}
    for breaker_name, state in parse_active_breakers(results).items():
        for route_id in breaker_to_routes.get(breaker_name) or [breaker_name]:
            by_route[route_id] = state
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


async def fetch_configured_routes(
    client: PrometheusClient,
    *,
    lookback_hours: int = 24,
) -> set[str]:
    try:
        payload = await client.query(build_promql("configured_routes"))
        routes = set(parse_route_values(extract_vector(payload), default_route=None))
        if routes:
            return routes
    except UpstreamTelemetryError as exc:
        logger.warning("Prometheus configured_routes query failed: %s", exc)
        return set()

    try:
        end = datetime.now(UTC)
        start = end - timedelta(hours=lookback_hours)
        payload = await client.label_values(
            "routeId",
            match=settings.metric_http_requests_total,
            start=start.isoformat(),
            end=end.isoformat(),
        )
        raw = payload.get("data", [])
        if isinstance(raw, list):
            return {str(r).strip() for r in raw if r and str(r).strip() != "*"}
    except UpstreamTelemetryError as exc:
        logger.warning("Prometheus routeId label discovery failed: %s", exc)
    return set()


class MetricsService:
    def __init__(self, client: PrometheusClient | None = None) -> None:
        self.client = client or PrometheusClient()

    async def overview(self) -> MetricsOverview:
        outcomes_and_routes = await asyncio.gather(
            *(self.client.query(build_promql(m)) for m in _PUBLIC_METRICS),
            fetch_configured_routes(self.client),
            return_exceptions=True,
        )
        outcomes = outcomes_and_routes[:-1]
        configured_outcome = outcomes_and_routes[-1]
        if isinstance(configured_outcome, BaseException) and not isinstance(
            configured_outcome, Exception
        ):
            raise configured_outcome
        configured_routes: set[str] = (
            configured_outcome if isinstance(configured_outcome, set) else set()
        )

        vectors: dict[str, list[dict[str, Any]]] = {}
        errors: list[MetricError] = []
        for key, outcome in zip(_PUBLIC_METRICS, outcomes, strict=True):
            if isinstance(outcome, Exception):
                msg = f"{type(outcome).__name__}: {outcome}"
                logger.warning("Prometheus overview query '%s' failed: %s", key, msg)
                errors.append(MetricError(metric=key, error=msg))
                vectors[key] = []
            elif isinstance(outcome, BaseException):
                raise outcome
            else:
                vectors[key] = extract_vector(outcome)

        if len(errors) == len(_PUBLIC_METRICS):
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

        all_routes = sorted(
            set().union(
                throughput,
                p95_latency,
                p99_latency,
                error_rate,
                rate_limit_rejections,
                cb_by_route,
                configured_routes,
            )
        )

        return MetricsOverview(
            routes=all_routes,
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
