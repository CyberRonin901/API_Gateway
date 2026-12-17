"""Background incident detector loop.

Evaluates Prometheus and Loki telemetry every ~15s, applies minimum-traffic
and anti-flapping guards, manages OPEN/RESOLVED incidents in Postgres, and
emits SSE events without blocking on LLM calls.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from app.core.config import settings
from app.core.validation import to_float
from app.services.events import EventBus
from app.services.incident_store import (
    IncidentRecord,
    IncidentSeverity,
    IncidentStore,
    TriggeredRule,
)
from app.services.logs_service import LogsService
from app.services.metrics_service import (
    build_promql,
    extract_vector,
    parse_cb_by_route,
    parse_route_values,
)
from app.services.prometheus import PrometheusClient
from app.services.rca_service import RCAScheduler

logger = logging.getLogger(__name__)

RuleState = Literal["breach", "healthy", "unknown"]

RULE_ERROR_RATE = "error_rate"
RULE_P99_LATENCY = "p99_latency"
RULE_CIRCUIT_BREAKER = "circuit_breaker"
RULE_ERROR_LOGS = "error_logs"


@dataclass(slots=True)
class RuleEval:
    """Result of evaluating a single rule for a route."""

    rule: str
    state: RuleState
    observed: float | str | None = None
    threshold: float | str | None = None
    detail: str | None = None

    def to_rule_entry(self, timestamp: datetime) -> TriggeredRule:
        return TriggeredRule(
            rule=self.rule,
            observed=self.observed,
            threshold=self.threshold,
            detail=self.detail,
            triggered_at=timestamp.isoformat(),
        )


@dataclass(slots=True)
class TelemetrySnapshot:
    """Collected telemetry maps for one cycle (`None` means query failed/unavailable)."""

    req_counts: dict[str, float] | None
    err_rates: dict[str, float] | None
    p99_ms: dict[str, float] | None
    cb_by_route: dict[str, str] | None
    loki_counts: dict[str, float] | None


@dataclass(slots=True)
class BreachStreak:
    """Consecutive breach counter and start timestamp for a (route, rule) pair."""

    count: int
    started_at: datetime


def compute_severity(rule_names: Iterable[str]) -> IncidentSeverity:
    """Return SEV1 for circuit-breaker, error-rate, or multi-rule incidents; else SEV2."""
    names = set(rule_names)
    if (
        RULE_CIRCUIT_BREAKER in names
        or RULE_ERROR_RATE in names
        or len(names) >= 2
    ):
        return "SEV1"
    return "SEV2"


def _eval_threshold_rule(
    *,
    rule: str,
    req_count: float | None,
    values: dict[str, float] | None,
    route: str,
    threshold: float,
    digits: int,
) -> RuleEval:
    if values is None or req_count is None or req_count < settings.detector_min_requests:
        return RuleEval(
            rule=rule,
            state="unknown",
            observed=req_count,
            threshold=threshold,
            detail="insufficient_traffic_or_telemetry",
        )
    val = values.get(route)
    if val is None:
        return RuleEval(
            rule=rule,
            state="unknown",
            threshold=threshold,
            detail="empty_result",
        )
    return RuleEval(
        rule=rule,
        state="breach" if val > threshold else "healthy",
        observed=round(val, digits),
        threshold=threshold,
    )


def evaluate_route(route: str, snap: TelemetrySnapshot) -> list[RuleEval]:
    """Evaluate all four detection rules for a single route against a TelemetrySnapshot."""
    req_count = snap.req_counts.get(route) if snap.req_counts is not None else None
    evals = [
        _eval_threshold_rule(
            rule=RULE_ERROR_RATE,
            req_count=req_count,
            values=snap.err_rates,
            route=route,
            threshold=settings.detector_error_rate_threshold,
            digits=4,
        ),
        _eval_threshold_rule(
            rule=RULE_P99_LATENCY,
            req_count=req_count,
            values=snap.p99_ms,
            route=route,
            threshold=settings.detector_p99_latency_ms_threshold,
            digits=2,
        ),
    ]

    if snap.cb_by_route is None:
        evals.append(
            RuleEval(
                rule=RULE_CIRCUIT_BREAKER,
                state="unknown",
                threshold="OPEN",
                detail="telemetry_unavailable",
            )
        )
    elif (cb_val := snap.cb_by_route.get(route)) is None:
        evals.append(
            RuleEval(
                rule=RULE_CIRCUIT_BREAKER,
                state="unknown",
                threshold="OPEN",
                detail="empty_result",
            )
        )
    else:
        cb_state: RuleState = (
            "breach"
            if cb_val in ("OPEN", "FORCED_OPEN")
            else "healthy" if cb_val == "CLOSED" else "unknown"
        )
        evals.append(
            RuleEval(
                rule=RULE_CIRCUIT_BREAKER,
                state=cb_state,
                observed=cb_val,
                threshold="OPEN",
            )
        )

    log_thresh = settings.detector_error_log_threshold
    if snap.loki_counts is None:
        evals.append(
            RuleEval(
                rule=RULE_ERROR_LOGS,
                state="unknown",
                threshold=log_thresh,
                detail="loki_unavailable",
            )
        )
    elif (err_logs := snap.loki_counts.get(route)) is None:
        evals.append(
            RuleEval(
                rule=RULE_ERROR_LOGS,
                state="unknown",
                threshold=log_thresh,
                detail="no_traffic_silent_logs",
            )
        )
    else:
        evals.append(
            RuleEval(
                rule=RULE_ERROR_LOGS,
                state="breach" if err_logs > log_thresh else "healthy",
                observed=err_logs,
                threshold=log_thresh,
            )
        )

    return evals


class IncidentDetector:
    """Periodic telemetry evaluator and incident lifecycle manager."""

    def __init__(
        self,
        prom: PrometheusClient | None = None,
        logs: LogsService | None = None,
        store: IncidentStore | None = None,
        events: EventBus | None = None,
        rca: RCAScheduler | None = None,
    ) -> None:
        self.prom = prom or PrometheusClient()
        self.logs = logs or LogsService()
        self.store = store or IncidentStore()
        self.events = events or EventBus()
        self.rca = rca or RCAScheduler(store=self.store)

        self._breach_streaks: dict[tuple[str, str], BreachStreak] = {}
        self._resolve_streaks: dict[str, int] = {}
        self.telemetry_missing: bool = False
        self.telemetry_missing_reasons: list[str] = []
        self.last_check_at: datetime | None = None
        self.last_routes: dict[str, dict[str, RuleState]] = {}

    def reset_route_streaks(self, route: str) -> None:
        """Clear breach and resolve streaks for a route (e.g. after manual resolve)."""
        self._resolve_streaks.pop(route, None)
        for key in [k for k in self._breach_streaks if k[0] == route]:
            self._breach_streaks.pop(key, None)

    async def resolve_incident(self, incident_id: int) -> IncidentRecord | None:
        """Resolve an OPEN incident, reset streaks, and broadcast `incident.resolved`."""
        resolved = await self.store.resolve_incident(incident_id)
        if resolved is None:
            return await self.store.get_incident(incident_id)
        self.reset_route_streaks(resolved.route)
        self.events.publish("incident.resolved", resolved.model_dump(mode="json"))
        return resolved

    async def _check_prometheus_freshness(self) -> tuple[bool, str | None]:
        """Return (prom_fresh, reason_if_bad) using gateway `up` and sample timestamp."""
        job = settings.detector_gateway_job
        up_res, ts_res = await asyncio.gather(
            self.prom.query(f'up{{job="{job}"}}'),
            self.prom.query(f'timestamp(up{{job="{job}"}} == 1)'),
            return_exceptions=True,
        )

        if isinstance(up_res, asyncio.CancelledError):
            raise up_res
        if isinstance(ts_res, asyncio.CancelledError):
            raise ts_res

        if isinstance(up_res, BaseException):
            logger.warning("Prometheus unreachable: %s", up_res)
            return False, f"prometheus_unreachable: {up_res}"

        up_vec = extract_vector(up_res)
        if not up_vec:
            return False, "gateway_metrics_missing"

        any_up = any(
            to_float(pair[1] if len(pair) > 1 else None) == 1.0
            for item in up_vec
            for pair in [item.get("value", [None, None])]
        )
        if not any_up:
            return False, "gateway_target_down"

        if isinstance(ts_res, BaseException):
            logger.warning("Prometheus timestamp query failed: %s", ts_res)
            return False, "gateway_metrics_stale"

        now_ts = time.time()
        freshest_age: float | None = None
        for item in extract_vector(ts_res):
            pair = item.get("value", [None, None])
            eval_ts = to_float(pair[0] if len(pair) > 0 else None)
            sample_ts = to_float(pair[1] if len(pair) > 1 else None)
            if sample_ts is None:
                continue
            age = (eval_ts if eval_ts is not None else now_ts) - sample_ts
            if freshest_age is None or age < freshest_age:
                freshest_age = age

        if freshest_age is None or freshest_age > settings.detector_stale_seconds:
            return False, "gateway_metrics_stale"
        return True, None

    async def _query_prom_safe(self, promql: str) -> list[dict[str, Any]] | None:
        try:
            return extract_vector(await self.prom.query(promql))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Prometheus query failed (%s): %s", promql, exc)
            return None

    async def _query_loki_safe(self, window: str) -> dict[str, float] | None:
        try:
            return await self.logs.query_error_counts_by_route(window)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Loki query failed: %s", exc)
            return None

    def _update_telemetry_alert(self, reasons: list[str]) -> None:
        missing = len(reasons) > 0
        was_missing = self.telemetry_missing
        self.telemetry_missing = missing
        self.telemetry_missing_reasons = reasons

        if missing and not was_missing:
            self.events.publish(
                "telemetry.missing",
                {"message": "telemetry missing", "reasons": reasons},
            )
        elif not missing and was_missing:
            self.events.publish(
                "telemetry.restored",
                {"message": "telemetry restored"},
            )

    async def run_once(self) -> None:
        """Execute a single detection cycle."""
        now = datetime.now(UTC)
        window = settings.detector_window

        (prom_fresh, prom_reason), loki_counts, open_incidents = await asyncio.gather(
            self._check_prometheus_freshness(),
            self._query_loki_safe(window),
            self.store.list_open_incidents(),
        )

        if prom_fresh:
            req_vec, err_vec, p99_vec, cb_vec = await asyncio.gather(
                self._query_prom_safe(build_promql("request_count", window=window)),
                self._query_prom_safe(build_promql("error_rate", window=window)),
                self._query_prom_safe(build_promql("p99_latency", window=window)),
                self._query_prom_safe(build_promql("circuit_breaker", window=window)),
            )
        else:
            req_vec = err_vec = p99_vec = cb_vec = None

        reasons: list[str] = []
        if prom_reason:
            reasons.append(prom_reason)
        elif req_vec is None and err_vec is None and p99_vec is None and cb_vec is None:
            reasons.append("prometheus_queries_failed")
        if loki_counts is None:
            reasons.append("loki_unreachable")
        self._update_telemetry_alert(reasons)

        snap = TelemetrySnapshot(
            req_counts=(
                parse_route_values(req_vec, default_route=None)
                if req_vec is not None
                else None
            ),
            err_rates=(
                parse_route_values(err_vec, default_route=None)
                if err_vec is not None
                else None
            ),
            p99_ms=(
                parse_route_values(p99_vec, scale=1000.0, default_route=None)
                if p99_vec is not None
                else None
            ),
            cb_by_route=parse_cb_by_route(cb_vec) if cb_vec is not None else None,
            loki_counts=loki_counts,
        )

        open_by_route = {inc.route: inc for inc in open_incidents}
        all_routes: set[str] = set(open_by_route) | set(settings.circuit_breaker_route_map)
        for mapping in (
            snap.req_counts,
            snap.err_rates,
            snap.p99_ms,
            snap.cb_by_route,
            snap.loki_counts,
        ):
            if mapping:
                all_routes.update(mapping)

        for key in [k for k in self._breach_streaks if k[0] not in all_routes]:
            self._breach_streaks.pop(key, None)
        for route_key in [r for r in self._resolve_streaks if r not in open_by_route]:
            self._resolve_streaks.pop(route_key, None)

        route_states: dict[str, dict[str, RuleState]] = {}
        for route in sorted(all_routes):
            evals = evaluate_route(route, snap)
            route_states[route] = {e.rule: e.state for e in evals}
            await self._reconcile_route(route, evals, open_by_route.get(route), now)

        self.last_routes = route_states
        self.last_check_at = now

    async def _reconcile_route(
        self,
        route: str,
        evals: list[RuleEval],
        open_incident: IncidentRecord | None,
        now: datetime,
    ) -> None:
        by_rule = {e.rule: e for e in evals}
        breaching_ready: list[RuleEval] = []

        for ev in evals:
            key = (route, ev.rule)
            if ev.state == "breach":
                streak = self._breach_streaks.get(key)
                if streak is None:
                    streak = BreachStreak(count=1, started_at=now)
                    self._breach_streaks[key] = streak
                else:
                    streak.count += 1
                if streak.count >= settings.detector_breach_consecutive:
                    breaching_ready.append(ev)
            else:
                self._breach_streaks.pop(key, None)

        if open_incident is None:
            if not breaching_ready:
                return
            self._resolve_streaks.pop(route, None)
            first_breach = min(
                (
                    self._breach_streaks[(route, e.rule)].started_at
                    for e in breaching_ready
                    if (route, e.rule) in self._breach_streaks
                ),
                default=now,
            )
            incident, created = await self.store.create_incident(
                route=route,
                severity=compute_severity(e.rule for e in breaching_ready),
                triggered_rules=[e.to_rule_entry(now) for e in breaching_ready],
                window_start=first_breach - timedelta(minutes=5),
                window_end=now,
            )
            if created:
                self.events.publish("incident.opened", incident.model_dump(mode="json"))
                self.rca.schedule(incident.id)
            return

        existing_rules = {r.rule for r in open_incident.triggered_rules}
        new_breaches = [ev for ev in breaching_ready if ev.rule not in existing_rules]
        updated_incident = open_incident
        if new_breaches:
            new_sev = compute_severity(existing_rules | {e.rule for e in new_breaches})
            res, appended = await self.store.append_triggered_rules(
                open_incident.id,
                [e.to_rule_entry(now) for e in new_breaches],
                severity=new_sev,
            )
            if res is not None:
                updated_incident = res
                if appended:
                    self.events.publish(
                        "incident.updated", updated_incident.model_dump(mode="json")
                    )

        triggered_names = [r.rule for r in updated_incident.triggered_rules]
        all_healthy = (
            not self.telemetry_missing
            and len(triggered_names) > 0
            and all(
                by_rule.get(name) is not None and by_rule[name].state == "healthy"
                for name in triggered_names
            )
        )

        if all_healthy:
            streak_count = self._resolve_streaks.get(route, 0) + 1
            self._resolve_streaks[route] = streak_count
            if streak_count >= settings.detector_resolve_consecutive:
                resolved = await self.store.resolve_incident(updated_incident.id)
                self._resolve_streaks.pop(route, None)
                if resolved is not None:
                    self.events.publish(
                        "incident.resolved", resolved.model_dump(mode="json")
                    )
        else:
            self._resolve_streaks[route] = 0

    async def run_forever(self) -> None:
        """Background loop running every ~detector_interval_seconds."""
        logger.info(
            "Incident detector started (interval=%.1fs)",
            settings.detector_interval_seconds,
        )
        while True:
            started = time.monotonic()
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Detector cycle failed; continuing next tick")
            elapsed = time.monotonic() - started
            sleep_for = max(0.5, settings.detector_interval_seconds - elapsed)
            await asyncio.sleep(sleep_for)

    async def close(self) -> None:
        """Close bus, RCA scheduler, and upstream telemetry clients."""
        self.events.close()
        await self.rca.shutdown()
        await self.prom.close()
        await self.logs.close()
