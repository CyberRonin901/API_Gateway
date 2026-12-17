"""Incidents and detector status endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status

from app.services.events import event_bus
from app.services.incident_store import IncidentRecord, IncidentStore

router = APIRouter(prefix="/api", tags=["incidents"])

_default_store = IncidentStore()


def _get_store(request: Request) -> IncidentStore:
    detector = getattr(request.app.state, "detector", None)
    return detector.store if detector is not None else _default_store


@router.get("/incidents", response_model=list[IncidentRecord])
async def list_incidents(
    request: Request,
    incident_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[IncidentRecord]:
    """List incidents, optionally filtered by OPEN or RESOLVED."""
    if incident_status is not None and incident_status.upper() not in {
        "OPEN",
        "RESOLVED",
    }:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="status must be OPEN or RESOLVED",
        )
    return await _get_store(request).list_incidents(status=incident_status, limit=limit)


@router.get("/incidents/{incident_id}", response_model=IncidentRecord)
async def get_incident(incident_id: int, request: Request) -> IncidentRecord:
    """Fetch a single incident by ID."""
    incident = await _get_store(request).get_incident(incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident {incident_id} not found",
        )
    return incident


@router.post("/incidents/{incident_id}/resolve", response_model=IncidentRecord)
async def resolve_incident(incident_id: int, request: Request) -> IncidentRecord:
    """Manually resolve an OPEN incident (e.g., when route traffic has stopped)."""
    store = _get_store(request)
    resolved = await store.resolve_incident(incident_id)
    if resolved is None:
        existing = await store.get_incident(incident_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Incident {incident_id} not found",
            )
        return existing
    detector = getattr(request.app.state, "detector", None)
    if detector is not None:
        detector.reset_route_streaks(resolved.route)
    bus = detector.events if detector is not None else event_bus
    bus.publish("incident.resolved", resolved.model_dump(mode="json"))
    return resolved


@router.get("/detector/status")
async def detector_status(request: Request) -> dict[str, Any]:
    """Return current detector health, telemetry-missing alert state, and rule states."""
    detector = getattr(request.app.state, "detector", None)
    if detector is None:
        return {
            "running": False,
            "telemetry_missing": False,
            "telemetry_missing_reasons": [],
            "last_check_at": None,
            "routes": {},
        }
    task = getattr(request.app.state, "detector_task", None)
    return {
        "running": task is not None and not task.done(),
        "telemetry_missing": detector.telemetry_missing,
        "telemetry_missing_reasons": detector.telemetry_missing_reasons,
        "last_check_at": (
            detector.last_check_at.isoformat() if detector.last_check_at else None
        ),
        "routes": detector.last_routes,
    }
