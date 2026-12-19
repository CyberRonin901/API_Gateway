import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.db.database import open_async_conn

IncidentStatus = Literal["OPEN", "RESOLVED"]
IncidentSeverity = Literal["SEV1", "SEV2"]
RCAStatus = Literal["pending", "running", "done", "failed"]


class TriggeredRule(BaseModel):
    rule: str
    observed: float | str | None = None
    threshold: float | str | None = None
    detail: str | None = None
    triggered_at: str


class IncidentRecord(BaseModel):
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


class IncidentStore:
    def __init__(self, database_url: str | None = None) -> None:
        self._database_url = database_url or settings.database_url

    async def list_incidents(
        self, status: IncidentStatus | None = None, limit: int | None = 50
    ) -> list[IncidentRecord]:
        sql = "SELECT * FROM incidents"
        params: list[Any] = []
        if status is not None:
            sql += " WHERE status = %s"
            params.append(status.upper())
        sql += " ORDER BY opened_at DESC"
        if limit is not None:
            sql += " LIMIT %s"
            params.append(limit)

        async with await open_async_conn(self._database_url) as conn:
            cur = await conn.execute(sql, tuple(params))
            rows = await cur.fetchall()
            return [IncidentRecord.model_validate(r) for r in rows]

    async def get_incident(self, incident_id: int) -> IncidentRecord | None:
        async with await open_async_conn(self._database_url) as conn:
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
        rules_json = json.dumps([r.model_dump(mode="json") for r in triggered_rules])
        async with await open_async_conn(self._database_url) as conn:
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
        if not rule_entries:
            return await self.get_incident(incident_id), False

        async with await open_async_conn(self._database_url) as conn:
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
        async with await open_async_conn(self._database_url) as conn:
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

    async def get_incomplete_rca(self) -> tuple[list[IncidentRecord], set[int]]:
        """Reset interrupted 'running' RCA rows to 'pending' and return all pending rows."""
        async with await open_async_conn(self._database_url) as conn:
            cur = await conn.execute(
                """
                UPDATE incidents
                SET rca_status = 'pending'
                WHERE rca_status = 'running'
                RETURNING id
                """
            )
            was_running = {int(row["id"]) for row in await cur.fetchall()}

            cur = await conn.execute(
                """
                SELECT * FROM incidents
                WHERE rca_status = 'pending'
                ORDER BY opened_at ASC
                """
            )
            rows = await cur.fetchall()
            return [IncidentRecord.model_validate(r) for r in rows], was_running

    async def update_rca_status(
        self,
        incident_id: int,
        rca_status: RCAStatus,
        rca_json: dict[str, Any] | None = None,
        *,
        expected_statuses: tuple[RCAStatus, ...] | None = None,
    ) -> IncidentRecord | None:
        where_sql = "WHERE id = %s"
        params: list[Any] = [
            rca_status,
            json.dumps(rca_json) if rca_json is not None else None,
            incident_id,
        ]
        if expected_statuses is not None:
            where_sql += " AND rca_status = ANY(%s)"
            params.append(list(expected_statuses))

        async with await open_async_conn(self._database_url) as conn:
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

    async def start_rca(
        self,
        incident_id: int,
        fallback_window_start: datetime,
        fallback_window_end: datetime,
    ) -> IncidentRecord | None:
        async with await open_async_conn(self._database_url) as conn:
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
        async with await open_async_conn(self._database_url) as conn:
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
