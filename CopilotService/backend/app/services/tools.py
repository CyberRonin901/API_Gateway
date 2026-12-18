"""Read-only pydantic-ai tools for the AI Operations Copilot (Phase 8.1)."""

from __future__ import annotations

import asyncio
import functools
import math
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from pydantic import BaseModel, Field
from pydantic_ai import ModelRetry, RunContext

from app.core.config import settings
from app.core.state import AppServices
from app.core.validation import to_float, validate_route
from app.services.http_client import UpstreamTelemetryError
from app.services.logs_service import parse_iso_utc, validate_level
from app.services.metrics_service import (
    breaker_to_routes_map,
    build_promql,
    extract_vector,
    parse_cb_by_route,
    parse_route_values,
    pick_worse_cb_state,
)
from app.services.rag_service import (
    RagConfigurationError,
    RagEmbeddingError,
    RunbookSearchResult,
)

_MAX_WINDOW_SECONDS = 24 * 3600
_MAX_LOG_LIMIT = 100
_MAX_LOG_MESSAGE_CHARS = 500
_TRUNCATION_SUFFIX = "... [truncated]"
_TARGET_METRIC_BUCKETS = 20
_MIN_STEP_SECONDS = 15
_CB_TARGET_SAMPLES = 120


class ToolResult(BaseModel):
    """Shared envelope fields returned by every copilot tool."""

    has_data: bool
    error: str | None = None


class RouteOverview(BaseModel):
    """Aggregated gateway metrics for one route over [start, end]."""

    route: str
    request_count: float | None = None
    rps: float | None = None
    error_rate: float | None = None
    p95_latency_ms: float | None = None
    p99_latency_ms: float | None = None
    rate_limit_rejections: float | None = None
    circuit_breaker_state: str | None = None


class GatewayOverviewResult(ToolResult):
    """All-route summary returned by get_gateway_overview."""

    start: str
    end: str
    routes: list[RouteOverview] = Field(default_factory=list)


class LatencyBucket(BaseModel):
    """Single downsampled latency percentile bucket."""

    timestamp: str
    p50_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None


class LatencyPercentilesResult(ToolResult):
    """Summary and bucketed latency percentiles for a single route."""

    route: str
    start: str
    end: str
    p50_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None
    step_seconds: int
    bucket_window_seconds: int
    buckets: list[LatencyBucket] = Field(default_factory=list)


class ErrorRateBucket(BaseModel):
    """Single downsampled 5xx error-rate bucket."""

    timestamp: str
    error_rate: float | None = None
    error_5xx_count: float | None = None
    total_requests: float | None = None


class ErrorRateResult(ToolResult):
    """Summary and bucketed 5xx error rate for a single route."""

    route: str
    start: str
    end: str
    error_rate: float | None = None
    error_5xx_count: float | None = None
    total_requests: float | None = None
    step_seconds: int
    bucket_window_seconds: int
    buckets: list[ErrorRateBucket] = Field(default_factory=list)


class CircuitBreakerInterval(BaseModel):
    """Contiguous time interval spent in a single circuit-breaker state."""

    state: str
    start: str
    end: str


class CircuitBreakerHistory(BaseModel):
    """Compressed state history for one breaker mapped to a route."""

    route: str
    breaker: str
    current_state: str
    had_open: bool
    intervals: list[CircuitBreakerInterval] = Field(default_factory=list)


class CircuitBreakerStatesResult(ToolResult):
    """Circuit-breaker state history over [start, end]."""

    start: str
    end: str
    breakers: list[CircuitBreakerHistory] = Field(default_factory=list)


class ToolLogEntry(BaseModel):
    """Compact log entry returned to the LLM (omits raw JSON and nanosecond cursor)."""

    timestamp: str
    level: str | None = None
    route: str | None = None
    method: str | None = None
    path: str | None = None
    status: int | None = None
    latency_ms: float | None = None
    request_id: str | None = None
    event: str | None = None
    logger: str | None = None
    message: str = ""


class LogSearchResult(ToolResult):
    """Bounded log search response returned by search_logs."""

    start: str
    end: str
    route: str | None = None
    level: str | None = None
    limit: int
    capped: bool
    count: int
    logs: list[ToolLogEntry] = Field(default_factory=list)


class RunbookSearchToolResult(ToolResult):
    """Runbook chunks returned by search_runbooks."""

    query: str
    chunks: list[RunbookSearchResult] = Field(default_factory=list)


@dataclass(frozen=True)
class _TimeWindow:
    start_dt: datetime
    end_dt: datetime
    start_iso: str
    end_iso: str
    duration_seconds: int

    @property
    def summary_window(self) -> str:
        return f"{self.duration_seconds}s"


class ToolInputError(ValueError):
    """Raised when caller-provided tool arguments fail validation."""


def _parse_utc_window(start: str, end: str) -> _TimeWindow:
    """Validate explicit UTC ISO-8601 [start, end] bounds (max 24h), raising ToolInputError."""
    try:
        start_dt = parse_iso_utc(start)
        end_dt = parse_iso_utc(end)
    except ValueError as exc:
        raise ToolInputError(
            f"{exc} Provide valid UTC ISO-8601 timestamps such as '2026-01-01T00:00:00Z'."
        ) from exc

    if start_dt.timestamp() <= 0:
        raise ToolInputError("start must be after 1970-01-01T00:00:00Z.")
    if start_dt >= end_dt:
        raise ToolInputError("start must be strictly earlier than end.")

    total_seconds = (end_dt - start_dt).total_seconds()
    if total_seconds > _MAX_WINDOW_SECONDS:
        raise ToolInputError("Time range cannot exceed 24 hours.")

    return _TimeWindow(
        start_dt=start_dt,
        end_dt=end_dt,
        start_iso=start_dt.isoformat(),
        end_iso=end_dt.isoformat(),
        duration_seconds=max(1, math.ceil(total_seconds)),
    )


def _validate_required_route(route: str) -> str:
    """Validate a required route argument, raising ToolInputError on invalid input."""
    try:
        clean = validate_route(route)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from exc
    if not clean:
        raise ToolInputError("route is required and must not be empty.")
    return clean


def _retry_on_input_error[**P, R](
    fn: Callable[P, Awaitable[R]],
) -> Callable[P, Awaitable[R]]:
    """Translate caller ToolInputErrors from shared fetch_* helpers into ModelRetry."""

    @functools.wraps(fn)
    async def _wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await fn(*args, **kwargs)
        except ToolInputError as exc:
            raise ModelRetry(str(exc)) from exc

    return _wrapper


def _bucket_step_and_window(duration_seconds: int) -> tuple[int, int]:
    """Pick a ~20-bucket step (s) and PromQL rate window (s) covering at least 60s."""
    step = max(_MIN_STEP_SECONDS, math.ceil(duration_seconds / _TARGET_METRIC_BUCKETS))
    return step, max(60, step)


def _round_opt(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def _clamp_rate(value: float | None) -> float | None:
    return None if value is None else round(max(0.0, min(1.0, value)), 4)


def _ts_to_iso(ts_num: float) -> str:
    return datetime.fromtimestamp(ts_num, tz=UTC).isoformat()


def _extract_single_series(
    payload: dict[str, Any],
    *,
    scale: float = 1.0,
) -> dict[float, float]:
    """Extract {unix_ts: value * scale} from a single-route range query payload."""
    out: dict[float, float] = {}
    for item in extract_vector(payload):
        for ts, raw_val in item.get("values", []):
            ts_num = to_float(ts)
            val = to_float(raw_val)
            if ts_num is not None and val is not None:
                out[ts_num] = val * scale
        if out:
            break
    return out


def _compute_error_rate_values(
    total_requests: float | None,
    err_5xx: float | None,
) -> tuple[float | None, float | None, float | None]:
    """Return rounded (error_rate, error_5xx_count, total_requests)."""
    if total_requests is None:
        return None, _round_opt(err_5xx, 2), None
    if err_5xx is None:
        return None, None, _round_opt(total_requests, 2)
    if total_requests <= 0:
        return None, 0.0, 0.0
    err = max(0.0, err_5xx)
    return _clamp_rate(err / total_requests), _round_opt(err, 2), _round_opt(total_requests, 2)


def _truncate_message(message: str) -> str:
    if len(message) <= _MAX_LOG_MESSAGE_CHARS:
        return message
    return message[: _MAX_LOG_MESSAGE_CHARS - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX


def _compress_cb_history(
    range_results: list[dict[str, Any]],
    step_seconds: int,
    *,
    bucket_span: int = 0,
    window_start_ts: float = 0.0,
    end_results: list[dict[str, Any]] | None = None,
    end_ts: float | None = None,
) -> list[CircuitBreakerHistory]:
    """Collapse Resilience4j breaker samples into contiguous state intervals."""
    by_breaker_ts: dict[str, dict[float, str]] = {}
    for item in range_results:
        labels = item.get("metric", {})
        name, state = labels.get("name"), labels.get("state")
        if not (name and state):
            continue
        ts_map = by_breaker_ts.setdefault(str(name), {})
        for ts, raw_val in item.get("values", []):
            ts_num = to_float(ts)
            if ts_num is not None and to_float(raw_val) == 1.0:
                ts_map[ts_num] = pick_worse_cb_state(ts_map.get(ts_num), str(state))

    end_states: dict[str, str] = {}
    for item in end_results or ():
        labels = item.get("metric", {})
        name, state = labels.get("name"), labels.get("state")
        pair = item.get("value", [None, None])
        val = to_float(pair[1] if len(pair) > 1 else None)
        if name and state and val == 1.0:
            key = str(name)
            end_states[key] = pick_worse_cb_state(end_states.get(key), str(state))

    breaker_routes = breaker_to_routes_map()
    max_gap = step_seconds * 2
    histories: list[CircuitBreakerHistory] = []

    for breaker in sorted(set(by_breaker_ts) | set(end_states)):
        ts_map = by_breaker_ts.get(breaker, {})
        end_state = end_states.get(breaker)
        if not ts_map and end_state is None:
            continue

        raw_intervals: list[tuple[str, float, float]] = []
        for ts_num in sorted(ts_map):
            state = ts_map[ts_num]
            if (
                raw_intervals
                and raw_intervals[-1][0] == state
                and (ts_num - raw_intervals[-1][2]) <= max_gap
            ):
                prev_state, start_ts, _ = raw_intervals[-1]
                raw_intervals[-1] = (prev_state, start_ts, ts_num)
            else:
                raw_intervals.append((state, ts_num, ts_num))

        intervals = [
            CircuitBreakerInterval(
                state=state,
                start=_ts_to_iso(
                    max(window_start_ts, start_ts - bucket_span) if bucket_span > 0 else start_ts
                ),
                end=_ts_to_iso(end_ts_iv),
            )
            for state, start_ts, end_ts_iv in raw_intervals
        ]

        if end_state is not None:
            if not intervals and end_ts is not None:
                end_iso = _ts_to_iso(end_ts)
                intervals = [CircuitBreakerInterval(state=end_state, start=end_iso, end=end_iso)]
            elif (
                raw_intervals
                and end_ts is not None
                and end_ts > raw_intervals[-1][2]
                and end_state != intervals[-1].state
            ):
                end_iso = _ts_to_iso(end_ts)
                intervals.append(
                    CircuitBreakerInterval(state=end_state, start=end_iso, end=end_iso)
                )
            current_state = end_state
        else:
            current_state = intervals[-1].state

        had_open = any(iv.state in ("OPEN", "FORCED_OPEN") for iv in intervals) or (
            current_state in ("OPEN", "FORCED_OPEN")
        )
        for route in breaker_routes.get(breaker) or [breaker]:
            histories.append(
                CircuitBreakerHistory(
                    route=route,
                    breaker=breaker,
                    current_state=current_state,
                    had_open=had_open,
                    intervals=list(intervals),
                )
            )

    histories.sort(key=lambda item: (item.route, item.breaker))
    return histories


async def _gather_prom_queries(
    queries: dict[str, Coroutine[Any, Any, dict[str, Any]]],
) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Run named Prometheus queries concurrently, capturing upstream telemetry errors."""
    keys = list(queries)
    outcomes = await asyncio.gather(*queries.values(), return_exceptions=True)

    payloads: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for name, outcome in zip(keys, outcomes, strict=True):
        if isinstance(outcome, UpstreamTelemetryError):
            errors.append(f"{name}: {outcome}")
        elif isinstance(outcome, BaseException):
            raise outcome
        else:
            payloads[name] = outcome
    return payloads, "; ".join(errors) if errors else None


async def fetch_gateway_overview(
    services: AppServices,
    start: str,
    end: str,
) -> GatewayOverviewResult:
    """Fetch per-route gateway traffic, latency, errors, and breakers over [start, end]."""
    win = _parse_utc_window(start, end)
    promql_by_name = {
        name: build_promql(name, window=win.summary_window)
        for name in (
            "request_count",
            "throughput",
            "error_rate",
            "p95_latency",
            "p99_latency",
            "rate_limit_rejections",
            "circuit_breaker_window",
        )
    }
    payloads, error = await _gather_prom_queries(
        {name: services.prom.query(q, time=win.end_iso) for name, q in promql_by_name.items()}
    )

    req_counts = parse_route_values(extract_vector(payloads.get("request_count", {})))
    throughput = parse_route_values(extract_vector(payloads.get("throughput", {})))
    error_rates = parse_route_values(extract_vector(payloads.get("error_rate", {})))
    p95 = parse_route_values(extract_vector(payloads.get("p95_latency", {})), scale=1000.0)
    p99 = parse_route_values(extract_vector(payloads.get("p99_latency", {})), scale=1000.0)
    rl_rejections = parse_route_values(extract_vector(payloads.get("rate_limit_rejections", {})))
    cb_states = parse_cb_by_route(extract_vector(payloads.get("circuit_breaker_window", {})))

    all_routes: set[str] = set()
    for mapping in (req_counts, throughput, error_rates, p95, p99, rl_rejections, cb_states):
        all_routes.update(mapping.keys())

    routes = [
        RouteOverview(
            route=route,
            request_count=_round_opt(req_counts.get(route), 2),
            rps=_round_opt(throughput.get(route), 4),
            error_rate=_clamp_rate(error_rates.get(route)),
            p95_latency_ms=_round_opt(p95.get(route), 2),
            p99_latency_ms=_round_opt(p99.get(route), 2),
            rate_limit_rejections=_round_opt(rl_rejections.get(route), 2),
            circuit_breaker_state=cb_states.get(route),
        )
        for route in sorted(all_routes)
    ]

    return GatewayOverviewResult(
        start=win.start_iso,
        end=win.end_iso,
        routes=routes,
        has_data=bool(routes),
        error=error,
    )


@_retry_on_input_error
async def get_gateway_overview(
    ctx: RunContext[AppServices],
    start: str,
    end: str,
) -> GatewayOverviewResult:
    """Get a per-route overview of gateway traffic, latency, errors, and breakers over [start, end].

    Args:
        start: Inclusive UTC ISO-8601 start timestamp (e.g. '2026-01-01T12:00:00Z').
        end: Exclusive/evaluation UTC ISO-8601 end timestamp (max 24h after start).
    """
    return await fetch_gateway_overview(ctx.deps, start, end)


async def fetch_latency_percentiles(
    services: AppServices,
    route: str,
    start: str,
    end: str,
) -> LatencyPercentilesResult:
    """Fetch P50, P95, and P99 latency (ms) summary and time buckets for a route."""
    clean_route = _validate_required_route(route)
    win = _parse_utc_window(start, end)
    step, bucket_window_sec = _bucket_step_and_window(win.duration_seconds)
    bucket_window = f"{bucket_window_sec}s"
    step_str = f"{step}s"

    percentiles = ("p50_latency", "p95_latency", "p99_latency")
    summary_promql = {
        m: build_promql(m, route=clean_route, window=win.summary_window) for m in percentiles
    }
    range_promql = {
        m: build_promql(m, route=clean_route, window=bucket_window) for m in percentiles
    }

    queries: dict[str, Coroutine[Any, Any, dict[str, Any]]] = {
        f"summary_{m}": services.prom.query(q, time=win.end_iso) for m, q in summary_promql.items()
    }
    queries.update(
        {
            f"range_{m}": services.prom.query_range(
                q, start=win.start_iso, end=win.end_iso, step=step_str
            )
            for m, q in range_promql.items()
        }
    )

    payloads, error = await _gather_prom_queries(queries)

    summary_vals = {
        m: _round_opt(
            parse_route_values(
                extract_vector(payloads.get(f"summary_{m}", {})), scale=1000.0
            ).get(clean_route),
            2,
        )
        for m in percentiles
    }
    p50_series = _extract_single_series(payloads.get("range_p50_latency", {}), scale=1000.0)
    p95_series = _extract_single_series(payloads.get("range_p95_latency", {}), scale=1000.0)
    p99_series = _extract_single_series(payloads.get("range_p99_latency", {}), scale=1000.0)

    buckets = [
        LatencyBucket(
            timestamp=_ts_to_iso(ts),
            p50_ms=_round_opt(p50_series.get(ts), 2),
            p95_ms=_round_opt(p95_series.get(ts), 2),
            p99_ms=_round_opt(p99_series.get(ts), 2),
        )
        for ts in sorted(set(p50_series) | set(p95_series) | set(p99_series))
    ]

    has_data = any(v is not None for v in summary_vals.values()) or bool(buckets)
    return LatencyPercentilesResult(
        route=clean_route,
        start=win.start_iso,
        end=win.end_iso,
        p50_ms=summary_vals["p50_latency"],
        p95_ms=summary_vals["p95_latency"],
        p99_ms=summary_vals["p99_latency"],
        step_seconds=step,
        bucket_window_seconds=bucket_window_sec,
        buckets=buckets,
        has_data=has_data,
        error=error,
    )


@_retry_on_input_error
async def get_latency_percentiles(
    ctx: RunContext[AppServices],
    route: str,
    start: str,
    end: str,
) -> LatencyPercentilesResult:
    """Get P50, P95, and P99 latency (ms) summary and time buckets for a route over [start, end].

    Args:
        route: Gateway route ID (e.g. 'SERVICE-A').
        start: Inclusive UTC ISO-8601 start timestamp.
        end: UTC ISO-8601 end timestamp (max 24h after start).
    """
    return await fetch_latency_percentiles(ctx.deps, route, start, end)


async def fetch_error_rate(
    services: AppServices,
    route: str,
    start: str,
    end: str,
) -> ErrorRateResult:
    """Fetch 5xx error rate, 5xx count, and total requests for a route."""
    clean_route = _validate_required_route(route)
    win = _parse_utc_window(start, end)
    step, bucket_window_sec = _bucket_step_and_window(win.duration_seconds)
    bucket_window = f"{bucket_window_sec}s"
    step_str = f"{step}s"

    q_sum_tot = build_promql("request_count", route=clean_route, window=win.summary_window)
    q_sum_5xx = build_promql("error_5xx_count", route=clean_route, window=win.summary_window)
    q_rng_tot = build_promql("request_count", route=clean_route, window=bucket_window)
    q_rng_5xx = build_promql("error_5xx_count", route=clean_route, window=bucket_window)

    payloads, error = await _gather_prom_queries(
        {
            "summary_total": services.prom.query(q_sum_tot, time=win.end_iso),
            "summary_5xx": services.prom.query(q_sum_5xx, time=win.end_iso),
            "range_total": services.prom.query_range(
                q_rng_tot, start=win.start_iso, end=win.end_iso, step=step_str
            ),
            "range_5xx": services.prom.query_range(
                q_rng_5xx, start=win.start_iso, end=win.end_iso, step=step_str
            ),
        }
    )

    has_summary_5xx = "summary_5xx" in payloads
    has_range_5xx = "range_5xx" in payloads

    raw_total = parse_route_values(extract_vector(payloads.get("summary_total", {}))).get(
        clean_route
    )
    raw_5xx = parse_route_values(extract_vector(payloads.get("summary_5xx", {}))).get(clean_route)
    if raw_total is not None and raw_5xx is None and has_summary_5xx:
        raw_5xx = 0.0
    summary_rate, summary_5xx, summary_total = _compute_error_rate_values(raw_total, raw_5xx)

    total_series = _extract_single_series(payloads.get("range_total", {}))
    err_series = _extract_single_series(payloads.get("range_5xx", {}))

    buckets: list[ErrorRateBucket] = []
    for ts in sorted(set(total_series) | set(err_series)):
        tot = total_series.get(ts)
        err = err_series.get(ts)
        if tot is not None and err is None and has_range_5xx:
            err = 0.0
        rate, err_cnt, tot_cnt = _compute_error_rate_values(tot, err)
        buckets.append(
            ErrorRateBucket(
                timestamp=_ts_to_iso(ts),
                error_rate=rate,
                error_5xx_count=err_cnt,
                total_requests=tot_cnt,
            )
        )

    has_data = summary_total is not None or summary_5xx is not None or bool(buckets)
    return ErrorRateResult(
        route=clean_route,
        start=win.start_iso,
        end=win.end_iso,
        error_rate=summary_rate,
        error_5xx_count=summary_5xx,
        total_requests=summary_total,
        step_seconds=step,
        bucket_window_seconds=bucket_window_sec,
        buckets=buckets,
        has_data=has_data,
        error=error,
    )


@_retry_on_input_error
async def get_error_rate(
    ctx: RunContext[AppServices],
    route: str,
    start: str,
    end: str,
) -> ErrorRateResult:
    """Get 5xx error rate, 5xx count, and total requests (summary + time buckets) for a route.

    Args:
        route: Gateway route ID (e.g. 'SERVICE-A').
        start: Inclusive UTC ISO-8601 start timestamp.
        end: UTC ISO-8601 end timestamp (max 24h after start).
    """
    return await fetch_error_rate(ctx.deps, route, start, end)


async def fetch_circuit_breaker_states(
    services: AppServices,
    start: str,
    end: str,
) -> CircuitBreakerStatesResult:
    """Fetch Resilience4j circuit-breaker state history over [start, end]."""
    win = _parse_utc_window(start, end)
    step = max(_MIN_STEP_SECONDS, math.ceil(win.duration_seconds / _CB_TARGET_SAMPLES))
    step_str = f"{step}s"

    if step <= _MIN_STEP_SECONDS:
        q_instant = build_promql("circuit_breaker")
        payloads, error = await _gather_prom_queries(
            {
                "range": services.prom.query_range(
                    q_instant, start=win.start_iso, end=win.end_iso, step=step_str
                )
            }
        )
        breakers = _compress_cb_history(extract_vector(payloads.get("range", {})), step)
    else:
        range_start_iso = (win.start_dt + timedelta(seconds=step)).isoformat()
        q_win = build_promql("circuit_breaker_window", window=step_str)
        q_end = build_promql("circuit_breaker")
        payloads, error = await _gather_prom_queries(
            {
                "range": services.prom.query_range(
                    q_win, start=range_start_iso, end=win.end_iso, step=step_str
                ),
                "end": services.prom.query(q_end, time=win.end_iso),
            }
        )
        breakers = _compress_cb_history(
            extract_vector(payloads.get("range", {})),
            step,
            bucket_span=step,
            window_start_ts=win.start_dt.timestamp(),
            end_results=extract_vector(payloads.get("end", {})),
            end_ts=win.end_dt.timestamp(),
        )

    return CircuitBreakerStatesResult(
        start=win.start_iso,
        end=win.end_iso,
        breakers=breakers,
        has_data=bool(breakers),
        error=error,
    )


@_retry_on_input_error
async def get_circuit_breaker_states(
    ctx: RunContext[AppServices],
    start: str,
    end: str,
) -> CircuitBreakerStatesResult:
    """Get Resilience4j circuit-breaker state history (compressed intervals) over [start, end].

    Args:
        start: Inclusive UTC ISO-8601 start timestamp.
        end: UTC ISO-8601 end timestamp (max 24h after start).
    """
    return await fetch_circuit_breaker_states(ctx.deps, start, end)


async def fetch_logs(
    services: AppServices,
    start: str,
    end: str,
    route: str | None = None,
    level: str | None = None,
    limit: int = 50,
) -> LogSearchResult:
    """Search gateway logs in Loki over [start, end], hard-capped at 100 lines."""
    win = _parse_utc_window(start, end)
    try:
        clean_route = validate_route(route)
        clean_level = validate_level(level)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from exc

    max_limit = max(1, min(_MAX_LOG_LIMIT, settings.logs_max_limit))
    applied_limit = max(1, min(limit, max_limit))
    capped = limit > max_limit

    try:
        resp = await services.logs.search_logs(
            start=win.start_iso,
            end=win.end_iso,
            route=clean_route,
            level=clean_level,
            limit=applied_limit,
        )
    except UpstreamTelemetryError as exc:
        return LogSearchResult(
            start=win.start_iso,
            end=win.end_iso,
            route=clean_route,
            level=clean_level,
            limit=applied_limit,
            capped=capped,
            count=0,
            logs=[],
            has_data=False,
            error=str(exc),
        )

    entries = [
        ToolLogEntry(
            timestamp=entry.timestamp,
            level=entry.level,
            route=entry.route,
            method=entry.method,
            path=entry.path,
            status=entry.status,
            latency_ms=entry.latency_ms,
            request_id=entry.request_id,
            event=entry.event,
            logger=entry.logger,
            message=_truncate_message(entry.message),
        )
        for entry in resp.logs
    ]

    return LogSearchResult(
        start=resp.start,
        end=resp.end,
        route=resp.route,
        level=resp.level,
        limit=applied_limit,
        capped=capped,
        count=len(entries),
        logs=entries,
        has_data=bool(entries),
    )


@_retry_on_input_error
async def search_logs(
    ctx: RunContext[AppServices],
    start: str,
    end: str,
    route: str | None = None,
    level: str | None = None,
    limit: int = 50,
) -> LogSearchResult:
    """Search gateway logs in Loki over [start, end], hard-capped at 100 lines.

    Args:
        start: Inclusive UTC ISO-8601 start timestamp.
        end: UTC ISO-8601 end timestamp (max 24h after start).
        route: Optional gateway route ID filter.
        level: Optional log level filter (TRACE, DEBUG, INFO, WARN, ERROR, FATAL).
        limit: Max log lines to return (default 50, clamped to 1..100).
    """
    return await fetch_logs(
        ctx.deps,
        start,
        end,
        route=route,
        level=level,
        limit=limit,
    )


async def fetch_runbooks(
    services: AppServices,
    query: str,
) -> RunbookSearchToolResult:
    """Search troubleshooting runbooks using semantic similarity in pgvector."""
    cleaned = query.strip()
    if not cleaned:
        raise ToolInputError("query must not be empty.")

    try:
        chunks = await services.rag.search_runbooks(cleaned)
    except (RagConfigurationError, RagEmbeddingError, psycopg.Error, OSError) as exc:
        return RunbookSearchToolResult(
            query=cleaned,
            chunks=[],
            has_data=False,
            error=str(exc),
        )

    return RunbookSearchToolResult(
        query=cleaned,
        chunks=chunks,
        has_data=bool(chunks),
    )


@_retry_on_input_error
async def search_runbooks(
    ctx: RunContext[AppServices],
    query: str,
) -> RunbookSearchToolResult:
    """Search troubleshooting runbooks using semantic similarity in pgvector.

    Args:
        query: Natural-language description of the symptom, error, or route issue.
    """
    return await fetch_runbooks(ctx.deps, query)


COPILOT_TOOLS = (
    get_gateway_overview,
    get_latency_percentiles,
    get_error_rate,
    get_circuit_breaker_states,
    search_logs,
    search_runbooks,
)
