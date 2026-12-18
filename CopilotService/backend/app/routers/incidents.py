"""Incidents and detector status endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status

from app.core.state import get_services
from app.services.incident_store import IncidentRecord, IncidentStatus
from app.services.rca_service import RCAConflictError

router = APIRouter(prefix="/api", tags=["incidents"])


@router.get("/incidents", response_model=list[IncidentRecord])
async def list_incidents(
    request: Request,
    incident_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[IncidentRecord]:
    """List incidents, optionally filtered by OPEN or RESOLVED."""
    normalized: IncidentStatus | None = None
    if incident_status is not None:
        upper = incident_status.upper()
        if upper == "OPEN":
            normalized = "OPEN"
        elif upper == "RESOLVED":
            normalized = "RESOLVED"
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="status must be OPEN or RESOLVED",
            )
    return await get_services(request).store.list_incidents(
        status=normalized, limit=limit
    )


@router.get("/incidents/{incident_id}", response_model=IncidentRecord)
async def get_incident(incident_id: int, request: Request) -> IncidentRecord:
    """Fetch a single incident by ID."""
    incident = await get_services(request).store.get_incident(incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident {incident_id} not found",
        )
    return incident


@router.post("/incidents/{incident_id}/resolve", response_model=IncidentRecord)
async def resolve_incident(incident_id: int, request: Request) -> IncidentRecord:
    """Manually resolve an OPEN incident (e.g., when route traffic has stopped)."""
    incident = await get_services(request).detector.resolve_incident(incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident {incident_id} not found",
        )
    return incident


@router.post("/incidents/{incident_id}/rca/retry", response_model=IncidentRecord)
async def retry_incident_rca(incident_id: int, request: Request) -> IncidentRecord:
    """Re-run background RCA for a failed or completed incident, reusing its stored window."""
    try:
        incident = await get_services(request).rca.retry(incident_id)
    except RCAConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident {incident_id} not found",
        )
    return incident


@router.get("/detector/status")
async def detector_status(request: Request) -> dict[str, Any]:
    """Return current detector health, telemetry-missing alert state, and rule states."""
    services = get_services(request)
    detector = services.detector
    task = services.detector_task
    return {
        "running": task is not None and not task.done(),
        "telemetry_missing": detector.telemetry_missing,
        "telemetry_missing_reasons": detector.telemetry_missing_reasons,
        "last_check_at": (
            detector.last_check_at.isoformat() if detector.last_check_at else None
        ),
        "routes": detector.last_routes,
    }
