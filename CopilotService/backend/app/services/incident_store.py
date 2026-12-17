"""PostgreSQL persistence layer for incidents."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.core.config import settings


class IncidentRecord(BaseModel):
    """Database representation of an incident row."""

    id: int
    route: str
    status: str
    severity: str
    triggered_rules: list[dict[str, Any]]
    window_start: datetime | None = None
    window_end: datetime | None = None
    opened_at: datetime
    resolved_at: datetime | None = None
    rca_status: str
    rca_json: dict[str, Any] | None = None


def _row_to_incident(row: dict[str, Any]) -> IncidentRecord:
    return IncidentRecord(
        id=row["id"],
        route=row["route"],
        status=row["status"],
        severity=row["severity"],
        triggered_rules=list(row["triggered_rules"] or []),
        window_start=row["window_start"],
        window_end=row["window_end"],
        opened_at=row["opened_at"],
        resolved_at=row["resolved_at"],
        rca_status=row["rca_status"],
        rca_json=row["rca_json"],
    )


class IncidentStore:
    """Thin repository over the ``incidents`` table."""

    def __init__(self, database_url: str | None = None) -> None:
        self._database_url = database_url or settings.database_url

    def _connect(self) -> psycopg.Connection[dict[str, Any]]:
        return psycopg.connect(
            self._database_url,
            connect_timeout=5,
            row_factory=dict_row,
        )

    def _get_open_sync(self, route: str) -> IncidentRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM incidents WHERE route = %s AND status = 'OPEN'",
                (route,),
            ).fetchone()
            return _row_to_incident(row) if row else None

    def _list_open_sync(self) -> list[IncidentRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM incidents WHERE status = 'OPEN' ORDER BY opened_at DESC"
            ).fetchall()
            return [_row_to_incident(r) for r in rows]

    def _list_sync(
        self, status: str | None = None, limit: int = 50
    ) -> list[IncidentRecord]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM incidents WHERE status = %s "
                    "ORDER BY opened_at DESC LIMIT %s",
                    (status.upper(), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM incidents ORDER BY opened_at DESC LIMIT %s",
                    (limit,),
                ).fetchall()
            return [_row_to_incident(r) for r in rows]

    def _get_sync(self, incident_id: int) -> IncidentRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM incidents WHERE id = %s",
                (incident_id,),
            ).fetchone()
            return _row_to_incident(row) if row else None

    def _create_sync(
        self,
        route: str,
        severity: str,
        triggered_rules: list[dict[str, Any]],
        window_start: datetime,
        window_end: datetime,
    ) -> tuple[IncidentRecord, bool]:
        try:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    INSERT INTO incidents (
                        route, status, severity, triggered_rules,
                        window_start, window_end, rca_status
                    )
                    VALUES (%s, 'OPEN', %s, %s::jsonb, %s, %s, 'pending')
                    RETURNING *
                    """,
                    (
                        route,
                        severity,
                        json.dumps(triggered_rules),
                        window_start,
                        window_end,
                    ),
                ).fetchone()
                assert row is not None
                return _row_to_incident(row), True
        except psycopg.errors.UniqueViolation:
            existing = self._get_open_sync(route)
            if existing is not None:
                return existing, False
            raise

    def _append_rule_sync(
        self,
        incident_id: int,
        rule_entry: dict[str, Any],
        severity: str | None = None,
    ) -> tuple[IncidentRecord | None, bool]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM incidents WHERE id = %s AND status = 'OPEN' FOR UPDATE",
                (incident_id,),
            ).fetchone()
            if not row:
                return None, False

            rules: list[dict[str, Any]] = list(row["triggered_rules"] or [])
            rule_name = rule_entry.get("rule")
            if any(r.get("rule") == rule_name for r in rules):
                return _row_to_incident(row), False

            rules.append(rule_entry)
            new_severity = severity or row["severity"]
            updated = conn.execute(
                """
                UPDATE incidents
                SET triggered_rules = %s::jsonb,
                    severity = %s
                WHERE id = %s AND status = 'OPEN'
                RETURNING *
                """,
                (json.dumps(rules), new_severity, incident_id),
            ).fetchone()
            return (_row_to_incident(updated), True) if updated else (None, False)

    def _resolve_sync(self, incident_id: int) -> IncidentRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                UPDATE incidents
                SET status = 'RESOLVED',
                    resolved_at = NOW()
                WHERE id = %s AND status = 'OPEN'
                RETURNING *
                """,
                (incident_id,),
            ).fetchone()
            return _row_to_incident(row) if row else None

    def _get_incomplete_rca_sync(self) -> list[IncidentRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM incidents
                WHERE rca_status IN ('pending', 'running')
                ORDER BY opened_at ASC
                """
            ).fetchall()
            return [_row_to_incident(r) for r in rows]

    def _update_rca_sync(
        self,
        incident_id: int,
        rca_status: str,
        rca_json: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE incidents
                SET rca_status = %s,
                    rca_json = COALESCE(%s::jsonb, rca_json)
                WHERE id = %s
                """,
                (
                    rca_status,
                    json.dumps(rca_json) if rca_json is not None else None,
                    incident_id,
                ),
            )

    async def get_open_incident(self, route: str) -> IncidentRecord | None:
        return await asyncio.to_thread(self._get_open_sync, route)

    async def list_open_incidents(self) -> list[IncidentRecord]:
        return await asyncio.to_thread(self._list_open_sync)

    async def list_incidents(
        self, status: str | None = None, limit: int = 50
    ) -> list[IncidentRecord]:
        return await asyncio.to_thread(self._list_sync, status, limit)

    async def get_incident(self, incident_id: int) -> IncidentRecord | None:
        return await asyncio.to_thread(self._get_sync, incident_id)

    async def create_incident(
        self,
        route: str,
        severity: str,
        triggered_rules: list[dict[str, Any]],
        window_start: datetime,
        window_end: datetime,
    ) -> tuple[IncidentRecord, bool]:
        return await asyncio.to_thread(
            self._create_sync,
            route,
            severity,
            triggered_rules,
            window_start,
            window_end,
        )

    async def append_triggered_rule(
        self,
        incident_id: int,
        rule_entry: dict[str, Any],
        severity: str | None = None,
    ) -> tuple[IncidentRecord | None, bool]:
        return await asyncio.to_thread(
            self._append_rule_sync, incident_id, rule_entry, severity
        )

    async def resolve_incident(self, incident_id: int) -> IncidentRecord | None:
        return await asyncio.to_thread(self._resolve_sync, incident_id)

    async def get_pending_or_running_incidents(self) -> list[IncidentRecord]:
        return await asyncio.to_thread(self._get_incomplete_rca_sync)

    async def update_rca_status(
        self,
        incident_id: int,
        rca_status: str,
        rca_json: dict[str, Any] | None = None,
    ) -> None:
        await asyncio.to_thread(
            self._update_rca_sync, incident_id, rca_status, rca_json
        )
