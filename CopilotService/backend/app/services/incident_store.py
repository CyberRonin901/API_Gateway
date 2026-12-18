"""PostgreSQL persistence layer for incidents."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal

import psycopg
from pydantic import BaseModel, Field, field_validator

from app.core.config import settings
from app.db.database import open_async_conn

IncidentStatus = Literal["OPEN", "RESOLVED"]
IncidentSeverity = Literal["SEV1", "SEV2"]
RCAStatus = Literal["pending", "running", "done", "failed"]


class TriggeredRule(BaseModel):
    """Structured record for a single breached rule attached to an incident."""

    rule: str
    observed: float | str | None = None
    threshold: float | str | None = None
    detail: str | None = None
    triggered_at: str


class IncidentRecord(BaseModel):
    """Database representation of an incident row."""

    id: int
    route: str
    status: IncidentStatus
    severity: IncidentSeverity
    triggered_rules: list[TriggeredRule] = Field(default_factory=list)
    window_start: datetime | None = None
    window_end: datetime | None = None
    opened_at: datetime
    resolved_at: datetime | None = None
    rca_status: RCAStatus
    rca_json: dict[str, Any] | None = None

    @field_validator("triggered_rules", mode="before")
    @classmethod
    def _coerce_rules(cls, value: Any) -> list[Any]:
        return list(value) if value else []


class IncidentStore:
    """Thin async repository over the ``incidents`` table."""

    def __init__(self, database_url: str | None = None) -> None:
        self._database_url = database_url or settings.database_url

    async def _connect(self) -> psycopg.AsyncConnection[dict[str, Any]]:
        return await open_async_conn(self._database_url)

    async def get_open_incident(self, route: str) -> IncidentRecord | None:
        """Return the active OPEN incident for a route, if any."""
        async with await self._connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM incidents WHERE route = %s AND status = 'OPEN'",
                (route,),
            )
            row = await cur.fetchone()
            return IncidentRecord.model_validate(row) if row else None

    async def list_incidents(
        self, status: IncidentStatus | None = None, limit: int | None = 50
    ) -> list[IncidentRecord]:
        """List incidents, optionally filtered by status and capped by limit."""
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = %s")
            params.append(status.upper())
        where_sql = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        limit_sql = " LIMIT %s" if limit is not None else ""
        if limit is not None:
            params.append(limit)

        sql = f"SELECT * FROM incidents {where_sql}ORDER BY opened_at DESC{limit_sql}"
        async with await self._connect() as conn:
            cur = await conn.execute(sql, tuple(params))
            rows = await cur.fetchall()
            return [IncidentRecord.model_validate(r) for r in rows]

    async def list_open_incidents(self) -> list[IncidentRecord]:
        """Return all OPEN incidents ordered newest first."""
        return await self.list_incidents(status="OPEN", limit=None)

    async def get_incident(self, incident_id: int) -> IncidentRecord | None:
        """Fetch a single incident by ID."""
        async with await self._connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM incidents WHERE id = %s",
                (incident_id,),
            )
            row = await cur.fetchone()
            return IncidentRecord.model_validate(row) if row else None

    async def create_incident(
        self,
        route: str,
        severity: IncidentSeverity,
        triggered_rules: list[TriggeredRule],
        window_start: datetime,
        window_end: datetime,
    ) -> tuple[IncidentRecord, bool]:
        """Insert a new OPEN incident or return the existing OPEN one for the route."""
        rules_json = json.dumps([r.model_dump(mode="json") for r in triggered_rules])
        async with await self._connect() as conn:
            for _ in range(2):
                cur = await conn.execute(
                    """
                    INSERT INTO incidents (
                        route, status, severity, triggered_rules,
                        window_start, window_end, rca_status
                    )
                    VALUES (%s, 'OPEN', %s, %s::jsonb, %s, %s, 'pending')
                    ON CONFLICT (route) WHERE status = 'OPEN' DO NOTHING
                    RETURNING *
                    """,
                    (route, severity, rules_json, window_start, window_end),
                )
                row = await cur.fetchone()
                if row is not None:
                    return IncidentRecord.model_validate(row), True

                existing_cur = await conn.execute(
                    "SELECT * FROM incidents WHERE route = %s AND status = 'OPEN'",
                    (route,),
                )
                existing = await existing_cur.fetchone()
                if existing is not None:
                    return IncidentRecord.model_validate(existing), False

        raise RuntimeError(f"Failed to create or fetch OPEN incident for route '{route}'.")

    async def append_triggered_rules(
        self,
        incident_id: int,
        rule_entries: list[TriggeredRule],
        severity: IncidentSeverity | None = None,
    ) -> tuple[IncidentRecord | None, bool]:
        """Atomically append any new rules to an OPEN incident inside a FOR UPDATE lock."""
        if not rule_entries:
            return await self.get_incident(incident_id), False

        async with await self._connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM incidents WHERE id = %s AND status = 'OPEN' FOR UPDATE",
                (incident_id,),
            )
            row = await cur.fetchone()
            if not row:
                return None, False

            rules: list[dict[str, Any]] = list(row["triggered_rules"] or [])
            existing_names = {r.get("rule") for r in rules}
            added = False
            for entry in rule_entries:
                if entry.rule not in existing_names:
                    rules.append(entry.model_dump(mode="json"))
                    existing_names.add(entry.rule)
                    added = True

            if not added:
                return IncidentRecord.model_validate(row), False

            updated_cur = await conn.execute(
                """
                UPDATE incidents
                SET triggered_rules = %s::jsonb,
                    severity = %s
                WHERE id = %s AND status = 'OPEN'
                RETURNING *
                """,
                (json.dumps(rules), severity or row["severity"], incident_id),
            )
            updated = await updated_cur.fetchone()
            return (IncidentRecord.model_validate(updated), True) if updated else (None, False)

    async def resolve_incident(self, incident_id: int) -> IncidentRecord | None:
        """Mark an OPEN incident as RESOLVED and return the updated row."""
        async with await self._connect() as conn:
            cur = await conn.execute(
                """
                UPDATE incidents
                SET status = 'RESOLVED',
                    resolved_at = NOW()
                WHERE id = %s AND status = 'OPEN'
                RETURNING *
                """,
                (incident_id,),
            )
            row = await cur.fetchone()
            return IncidentRecord.model_validate(row) if row else None

    async def get_pending_or_running_incidents(self) -> list[IncidentRecord]:
        """Return incidents with incomplete RCA tasks ordered oldest first."""
        async with await self._connect() as conn:
            cur = await conn.execute(
                """
                SELECT * FROM incidents
                WHERE rca_status IN ('pending', 'running')
                ORDER BY opened_at ASC
                """
            )
            rows = await cur.fetchall()
            return [IncidentRecord.model_validate(r) for r in rows]

    async def update_rca_status(
        self,
        incident_id: int,
        rca_status: RCAStatus,
        rca_json: dict[str, Any] | None = None,
        *,
        expected_statuses: tuple[RCAStatus, ...] | None = None,
    ) -> IncidentRecord | None:
        """Update an incident's RCA status and optional structured payload."""
        where_sql = "WHERE id = %s"
        params: list[Any] = [
            rca_status,
            json.dumps(rca_json) if rca_json is not None else None,
            incident_id,
        ]
        if expected_statuses is not None:
            where_sql += " AND rca_status = ANY(%s)"
            params.append(list(expected_statuses))

        async with await self._connect() as conn:
            cur = await conn.execute(
                f"""
                UPDATE incidents
                SET rca_status = %s,
                    rca_json = COALESCE(%s::jsonb, rca_json)
                {where_sql}
                RETURNING *
                """,
                tuple(params),
            )
            row = await cur.fetchone()
            return IncidentRecord.model_validate(row) if row else None

    async def reset_running_rca(self) -> set[int]:
        """Reset interrupted 'running' RCA rows back to 'pending' and return their IDs."""
        async with await self._connect() as conn:
            cur = await conn.execute(
                """
                UPDATE incidents
                SET rca_status = 'pending'
                WHERE rca_status = 'running'
                RETURNING id
                """
            )
            rows = await cur.fetchall()
            return {int(row["id"]) for row in rows}

    async def start_rca(
        self,
        incident_id: int,
        fallback_window_start: datetime,
        fallback_window_end: datetime,
    ) -> IncidentRecord | None:
        """Set rca_status='running' and lock window bounds if not already stored."""
        async with await self._connect() as conn:
            cur = await conn.execute(
                """
                UPDATE incidents
                SET rca_status = 'running',
                    window_start = COALESCE(window_start, %s),
                    window_end = COALESCE(window_end, %s)
                WHERE id = %s AND rca_status = 'pending'
                RETURNING *
                """,
                (fallback_window_start, fallback_window_end, incident_id),
            )
            row = await cur.fetchone()
            return IncidentRecord.model_validate(row) if row else None

    async def reset_rca_for_retry(
        self, incident_id: int
    ) -> tuple[IncidentRecord | None, bool]:
        """Reset rca_status='pending' when failed or done; return (record, reset)."""
        async with await self._connect() as conn:
            cur = await conn.execute(
                """
                UPDATE incidents
                SET rca_status = 'pending'
                WHERE id = %s AND rca_status IN ('failed', 'done')
                RETURNING *
                """,
                (incident_id,),
            )
            row = await cur.fetchone()
            if row is not None:
                return IncidentRecord.model_validate(row), True

            existing_cur = await conn.execute(
                "SELECT * FROM incidents WHERE id = %s",
                (incident_id,),
            )
            existing = await existing_cur.fetchone()
            return (IncidentRecord.model_validate(existing), False) if existing else (None, False)
