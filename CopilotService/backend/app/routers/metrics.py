"""Metrics API endpoints — thin router delegating to MetricsService."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from app.core.state import get_services
from app.services.http_client import UpstreamTelemetryError
from app.services.metrics_service import MetricsOverview, MetricsRange

router = APIRouter(prefix="/api/metrics", tags=["metrics"])


@router.get("/overview", response_model=MetricsOverview)
async def metrics_overview(request: Request) -> MetricsOverview:
    """Return a current snapshot of all core metric families."""
    try:
        return await get_services(request).metrics.overview()
    except UpstreamTelemetryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/range", response_model=MetricsRange)
async def metrics_range(
    request: Request,
    metric: str = Query(
        ...,
        description="Metric name: throughput, p95_latency, p99_latency, error_rate, circuit_breaker, rate_limit_rejections",
    ),
    route: str | None = Query(
        None, description="Route filter (letters, digits, '-', '_' only)"
    ),
    window: str = Query(
        "5m", description="Look-back window (positive integer with s/m/h, max 24h)"
    ),
) -> MetricsRange:
    """Return time-series points for a single metric over a time window."""
    try:
        return await get_services(request).metrics.range_query(metric, route, window)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UpstreamTelemetryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
