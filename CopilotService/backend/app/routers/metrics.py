"""Metrics API endpoints — thin router delegating to MetricsService."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services.metrics_service import (
    MetricsOverview,
    MetricsRange,
    MetricsService,
)

router = APIRouter(prefix="/api/metrics", tags=["metrics"])
_service = MetricsService()


@router.get("/overview", response_model=MetricsOverview)
async def metrics_overview() -> MetricsOverview:
    """Return a current snapshot of all core metric families."""
    try:
        return await _service.overview()
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/range", response_model=MetricsRange)
async def metrics_range(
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
        return await _service.range_query(metric, route, window)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc
