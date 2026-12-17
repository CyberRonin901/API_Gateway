"""Background incident detector loop.

Evaluates Prometheus and Loki telemetry every ~15s, applies minimum-traffic
and anti-flapping guards, manages OPEN/RESOLVED incidents in Postgres, and
emits SSE events without ever blocking on LLM calls.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from app.core.config import settings
from app.services.events import EventBus, event_bus
from app.services.incident_store import IncidentRecord, IncidentStore
from app.services.loki import LokiClient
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

    def to_rule_entry(self, timestamp: datetime) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "observed": self.observed,
            "threshold": self.threshold,
            "detail": self.detail,
            "triggered_at": timestamp.isoformat(),
        }


def _extract_vector(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data", {})
    result = data.get("result", [])
    return result if isinstance(result, list) else []


def _finite(raw: Any) -> float | None:
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _route_map_from_vector(results: list[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for item in results:
        metric = item.get("metric", {})
        route = metric.get("routeId") or metric.get("route")
        if not route:
            continue
        value_pair = item.get("value", [None, None])
        val = _finite(value_pair[1] if len(value_pair) > 1 else None)
        if val is not None:
            out[str(route)] = val
    return out


_CB_STATE_PRIORITY: dict[str, int] = {
    "OPEN": 4,
    "FORCED_OPEN": 4,
    "HALF_OPEN": 3,
    "DISABLED": 2,
    "METRICS_ONLY": 2,
    "CLOSED": 1,
}


def _is_error_payload(payload: Any) -> bool:
    return isinstance(payload, dict) and "status" in payload and payload["status"] != "success"


def _cb_states_from_vector(results: list[dict[str, Any]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in results:
        metric = item.get("metric", {})
        name = metric.get("name")
        state = metric.get("state")
        value_pair = item.get("value", [None, None])
        val = _finite(value_pair[1] if len(value_pair) > 1 else None)
        if name and state and val == 1.0:
            key = str(name)
            normalized = str(state).upper()
            prev = out.get(key)
            if prev is None or _CB_STATE_PRIORITY.get(normalized, 2) > _CB_STATE_PRIORITY.get(prev, 2):
                out[key] = normalized
    return out


def _compute_severity(rule_names: list[str]) -> str:
    if (
        RULE_CIRCUIT_BREAKER in rule_names
        or RULE_ERROR_RATE in rule_names
        or len(rule_names) >= 2
    ):
        return "SEV1"
    return "SEV2"


class IncidentDetector:
    """Periodic telemetry evaluator and incident lifecycle manager."""

    def __init__(
        self,
        prom: PrometheusClient | None = None,
        loki: LokiClient | None = None,
        store: IncidentStore | None = None,
        events: EventBus | None = None,
        rca: RCAScheduler | None = None,
    ) -> None:
        self.prom = prom or PrometheusClient()
        self.loki = loki or LokiClient()
        self.store = store or IncidentStore()
        self.events = events or event_bus
        self.rca = rca or RCAScheduler(store=self.store)

        self._breach_streaks: dict[tuple[str, str], int] = {}
        self._first_breach_at: dict[tuple[str, str], datetime] = {}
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
        for key in [k for k in self._first_breach_at if k[0] == route]:
            self._first_breach_at.pop(key, None)

    async def _check_prometheus_freshness(
        self, now_ts: float
    ) -> tuple[bool, bool, str | None]:
        """Return (prom_reachable, gateway_metrics_fresh, reason_if_bad)."""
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
            return False, False, f"prometheus_unreachable: {up_res}"
        if _is_error_payload(up_res):
            logger.warning("Prometheus returned error payload: %s", up_res.get("error"))
            return False, False, f"prometheus_error: {up_res.get('error', 'unknown')}"

        vec = _extract_vector(up_res)
        if not vec:
            return True, False, "gateway_metrics_missing"

        any_up = any(
            _finite(item.get("value", [None, None])[1]) == 1.0
            for item in vec
            if len(item.get("value", [])) > 1
        )
        if not any_up:
            return True, False, "gateway_target_down"

        if isinstance(ts_res, BaseException):
            logger.warning("Prometheus timestamp query failed: %s", ts_res)
            return True, False, "gateway_metrics_stale"
        if _is_error_payload(ts_res):
            logger.warning("Prometheus timestamp error payload: %s", ts_res.get("error"))
            return True, False, "gateway_metrics_stale"

        # timestamp() returns the actual sample timestamp in value[1], while
        # value[0] is Prometheus's own evaluation timestamp (avoiding clock skew).
        freshest_age: float | None = None
        for item in _extract_vector(ts_res):
            pair = item.get("value", [None, None])
            eval_ts = _finite(pair[0] if len(pair) > 0 else None)
            sample_ts = _finite(pair[1] if len(pair) > 1 else None)
            if sample_ts is None:
                continue
            ref_ts = eval_ts if eval_ts is not None else now_ts
            age = ref_ts - sample_ts
            if freshest_age is None or age < freshest_age:
                freshest_age = age

        if freshest_age is None or freshest_age > settings.detector_stale_seconds:
            return True, False, "gateway_metrics_stale"
        return True, True, None

    async def _query_prom_safe(self, promql: str) -> tuple[list[dict[str, Any]] | None, bool]:
        try:
            payload = await self.prom.query(promql)
            if _is_error_payload(payload):
                logger.warning("Prometheus query returned error (%s): %s", promql, payload.get("error"))
                return None, False
            return _extract_vector(payload), True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Prometheus query failed (%s): %s", promql, exc)
            return None, False

    async def _query_loki_error_counts(self) -> tuple[dict[str, float] | None, bool]:
        """ERROR counts per route, 0 for routes that logged without errors."""
        base = f'{{container="{settings.loki_gateway_container}"}} | json | __error__=""'
        group = f"sum by ({settings.loki_route_field}) "
        window = settings.detector_window
        all_q = f"{group}(count_over_time({base} [{window}]))"
        err_q = (
            f"{group}(count_over_time({base} "
            f'| {settings.loki_level_field}="{settings.loki_error_level}" [{window}]))'
        )

        try:
            all_res, err_res = await asyncio.gather(
                self.loki.query(all_q), self.loki.query(err_q)
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Loki query failed: %s", exc)
            return None, False

        if _is_error_payload(all_res) or _is_error_payload(err_res):
            logger.warning("Loki returned error payload")
            return None, False

        counts: dict[str, float] = {}
        for item in _extract_vector(all_res):
            route = item.get("metric", {}).get(settings.loki_route_field)
            pair = item.get("value", [None, None])
            val = _finite(pair[1] if len(pair) > 1 else None)
            if route and val is not None and val > 0:
                counts[str(route)] = 0.0
        for item in _extract_vector(err_res):
            route = item.get("metric", {}).get(settings.loki_route_field)
            pair = item.get("value", [None, None])
            val = _finite(pair[1] if len(pair) > 1 else None)
            if route and val is not None:
                counts[str(route)] = val
        return counts, True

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
        now_ts = time.time()
        window = settings.detector_window
        http_total = settings.metric_http_requests_total
        http_bucket = settings.metric_http_requests_seconds_bucket
        cb_state = settings.metric_circuit_breaker_state

        prom_ok, metrics_fresh, prom_reason = await self._check_prometheus_freshness(
            now_ts
        )

        # Run telemetry queries in parallel when Prometheus is reachable.
        if prom_ok and metrics_fresh:
            req_count_q = (
                f'sum by (routeId) (increase({http_total}{{routeId=~".+"}}[{window}]))'
            )
            err_rate_q = (
                f'(sum by (routeId) (rate({http_total}{{routeId=~".+",httpStatusCode=~"5.."}}[{window}])) '
                f'or sum by (routeId) (rate({http_total}{{routeId=~".+"}}[{window}])) * 0) '
                f'/ sum by (routeId) (rate({http_total}{{routeId=~".+"}}[{window}]))'
            )
            p99_q = (
                f'histogram_quantile(0.99, sum by (routeId, le) '
                f'(rate({http_bucket}{{routeId=~".+"}}[{window}])))'
            )
            cb_q = f'{cb_state}{{name=~".+"}} == 1'

            (
                (req_vec, req_ok),
                (err_vec, err_ok),
                (p99_vec, p99_ok),
                (cb_vec, cb_ok),
                (loki_counts, loki_ok),
            ) = await asyncio.gather(
                self._query_prom_safe(req_count_q),
                self._query_prom_safe(err_rate_q),
                self._query_prom_safe(p99_q),
                self._query_prom_safe(cb_q),
                self._query_loki_error_counts(),
            )
        else:
            req_vec = err_vec = p99_vec = cb_vec = None
            req_ok = err_ok = p99_ok = cb_ok = False
            loki_counts, loki_ok = await self._query_loki_error_counts()

        reasons: list[str] = []
        if prom_reason:
            reasons.append(prom_reason)
        elif prom_ok and metrics_fresh and not (req_ok or err_ok or p99_ok or cb_ok):
            reasons.append("prometheus_queries_failed")
        if not loki_ok:
            reasons.append("loki_unreachable")
        self._update_telemetry_alert(reasons)

        req_counts = _route_map_from_vector(req_vec or []) if req_ok else {}
        err_rates = _route_map_from_vector(err_vec or []) if err_ok else {}
        p99_ms_map = (
            {r: v * 1000.0 for r, v in _route_map_from_vector(p99_vec or []).items()}
            if p99_ok
            else {}
        )
        cb_raw = _cb_states_from_vector(cb_vec or []) if cb_ok else {}
        breaker_to_routes: dict[str, list[str]] = {}
        for route_id, breaker_name in settings.circuit_breaker_route_map.items():
            breaker_to_routes.setdefault(breaker_name, []).append(route_id)
        cb_by_route: dict[str, str] = {}
        for name, state in cb_raw.items():
            mapped_routes = breaker_to_routes.get(name)
            if mapped_routes:
                for route_id in mapped_routes:
                    cb_by_route[route_id] = state
            else:
                cb_by_route[name] = state

        open_incidents = await self.store.list_open_incidents()
        open_by_route: dict[str, IncidentRecord] = {
            inc.route: inc for inc in open_incidents
        }

        all_routes: set[str] = set(open_by_route.keys())
        all_routes.update(settings.circuit_breaker_route_map.keys())
        all_routes.update(req_counts.keys())
        all_routes.update(err_rates.keys())
        all_routes.update(p99_ms_map.keys())
        all_routes.update(cb_by_route.keys())
        if loki_counts:
            all_routes.update(loki_counts.keys())

        # Clear stale streaks for routes that dropped out of telemetry / open incidents.
        for key in [k for k in self._breach_streaks if k[0] not in all_routes]:
            self._breach_streaks.pop(key, None)
            self._first_breach_at.pop(key, None)
        for route_key in [r for r in self._resolve_streaks if r not in open_by_route]:
            self._resolve_streaks.pop(route_key, None)

        route_states: dict[str, dict[str, RuleState]] = {}

        for route in sorted(all_routes):
            evals = self._evaluate_route(
                route=route,
                prom_ok=prom_ok and metrics_fresh,
                req_ok=req_ok,
                err_ok=err_ok,
                p99_ok=p99_ok,
                cb_ok=cb_ok,
                loki_ok=loki_ok,
                req_counts=req_counts,
                err_rates=err_rates,
                p99_ms_map=p99_ms_map,
                cb_by_route=cb_by_route,
                loki_counts=loki_counts,
            )
            route_states[route] = {e.rule: e.state for e in evals}
            await self._reconcile_route(
                route=route,
                evals=evals,
                open_incident=open_by_route.get(route),
                now=now,
            )

        self.last_routes = route_states
        self.last_check_at = now

    def _evaluate_route(
        self,
        *,
        route: str,
        prom_ok: bool,
        req_ok: bool,
        err_ok: bool,
        p99_ok: bool,
        cb_ok: bool,
        loki_ok: bool,
        req_counts: dict[str, float],
        err_rates: dict[str, float],
        p99_ms_map: dict[str, float],
        cb_by_route: dict[str, str],
        loki_counts: dict[str, float] | None,
    ) -> list[RuleEval]:
        evals: list[RuleEval] = []
        min_req = settings.detector_min_requests
        req_count = req_counts.get(route) if (prom_ok and req_ok) else None
        has_min_traffic = req_count is not None and req_count >= min_req

        # Rule 1: 5xx error rate > 5% (min traffic >= 20)
        if not (prom_ok and req_ok and err_ok) or not has_min_traffic:
            evals.append(
                RuleEval(
                    rule=RULE_ERROR_RATE,
                    state="unknown",
                    observed=req_count,
                    threshold=settings.detector_error_rate_threshold,
                    detail="insufficient_traffic_or_telemetry",
                )
            )
        else:
            err_val = err_rates.get(route)
            if err_val is None:
                evals.append(
                    RuleEval(
                        rule=RULE_ERROR_RATE,
                        state="unknown",
                        threshold=settings.detector_error_rate_threshold,
                        detail="empty_result",
                    )
                )
            elif err_val > settings.detector_error_rate_threshold:
                evals.append(
                    RuleEval(
                        rule=RULE_ERROR_RATE,
                        state="breach",
                        observed=round(err_val, 4),
                        threshold=settings.detector_error_rate_threshold,
                    )
                )
            else:
                evals.append(
                    RuleEval(
                        rule=RULE_ERROR_RATE,
                        state="healthy",
                        observed=round(err_val, 4),
                        threshold=settings.detector_error_rate_threshold,
                    )
                )

        # Rule 2: P99 latency > 1000ms (min traffic >= 20)
        if not (prom_ok and req_ok and p99_ok) or not has_min_traffic:
            evals.append(
                RuleEval(
                    rule=RULE_P99_LATENCY,
                    state="unknown",
                    observed=req_count,
                    threshold=settings.detector_p99_latency_ms_threshold,
                    detail="insufficient_traffic_or_telemetry",
                )
            )
        else:
            p99_val = p99_ms_map.get(route)
            if p99_val is None:
                evals.append(
                    RuleEval(
                        rule=RULE_P99_LATENCY,
                        state="unknown",
                        threshold=settings.detector_p99_latency_ms_threshold,
                        detail="empty_result",
                    )
                )
            elif p99_val > settings.detector_p99_latency_ms_threshold:
                evals.append(
                    RuleEval(
                        rule=RULE_P99_LATENCY,
                        state="breach",
                        observed=round(p99_val, 2),
                        threshold=settings.detector_p99_latency_ms_threshold,
                    )
                )
            else:
                evals.append(
                    RuleEval(
                        rule=RULE_P99_LATENCY,
                        state="healthy",
                        observed=round(p99_val, 2),
                        threshold=settings.detector_p99_latency_ms_threshold,
                    )
                )

        # Rule 3: Circuit breaker state is OPEN
        if not (prom_ok and cb_ok):
            evals.append(
                RuleEval(
                    rule=RULE_CIRCUIT_BREAKER,
                    state="unknown",
                    threshold="OPEN",
                    detail="telemetry_unavailable",
                )
            )
        else:
            cb_val = cb_by_route.get(route)
            if cb_val is None:
                evals.append(
                    RuleEval(
                        rule=RULE_CIRCUIT_BREAKER,
                        state="unknown",
                        threshold="OPEN",
                        detail="empty_result",
                    )
                )
            else:
                if cb_val in ("OPEN", "FORCED_OPEN"):
                    state: RuleState = "breach"
                elif cb_val == "CLOSED":
                    state = "healthy"
                else:
                    state = "unknown"
                evals.append(
                    RuleEval(
                        rule=RULE_CIRCUIT_BREAKER,
                        state=state,
                        observed=cb_val,
                        threshold="OPEN",
                    )
                )
        # Rule 4: > 10 ERROR log lines for route in 1m
        if not loki_ok or loki_counts is None:
            evals.append(
                RuleEval(
                    rule=RULE_ERROR_LOGS,
                    state="unknown",
                    threshold=settings.detector_error_log_threshold,
                    detail="loki_unavailable",
                )
            )
        else:
            err_log_count = loki_counts.get(route)
            if err_log_count is not None and err_log_count > settings.detector_error_log_threshold:
                evals.append(
                    RuleEval(
                        rule=RULE_ERROR_LOGS,
                        state="breach",
                        observed=err_log_count,
                        threshold=settings.detector_error_log_threshold,
                    )
                )
            elif err_log_count is not None:
                evals.append(
                    RuleEval(
                        rule=RULE_ERROR_LOGS,
                        state="healthy",
                        observed=err_log_count,
                        threshold=settings.detector_error_log_threshold,
                    )
                )
            else:
                evals.append(
                    RuleEval(
                        rule=RULE_ERROR_LOGS,
                        state="unknown",
                        threshold=settings.detector_error_log_threshold,
                        detail="no_traffic_silent_logs",
                    )
                )

        return evals

    async def _reconcile_route(
        self,
        *,
        route: str,
        evals: list[RuleEval],
        open_incident: IncidentRecord | None,
        now: datetime,
    ) -> None:
        by_rule = {e.rule: e for e in evals}

        # Update consecutive breach streaks per (route, rule).
        breaching_ready: list[RuleEval] = []
        for ev in evals:
            key = (route, ev.rule)
            if ev.state == "breach":
                prev = self._breach_streaks.get(key, 0)
                if prev == 0:
                    self._first_breach_at[key] = now
                self._breach_streaks[key] = prev + 1
                if self._breach_streaks[key] >= settings.detector_breach_consecutive:
                    breaching_ready.append(ev)
            else:
                self._breach_streaks[key] = 0
                self._first_breach_at.pop(key, None)

        if open_incident is None:
            if not breaching_ready:
                return

            self._resolve_streaks.pop(route, None)
            rule_entries = [e.to_rule_entry(now) for e in breaching_ready]
            severity = _compute_severity([e.rule for e in breaching_ready])
            first_breach = min(
                (self._first_breach_at.get((route, e.rule), now) for e in breaching_ready),
                default=now,
            )
            window_start = first_breach - timedelta(minutes=5)

            # 1. Save to Postgres first (rca_status='pending').
            incident, created = await self.store.create_incident(
                route=route,
                severity=severity,
                triggered_rules=rule_entries,
                window_start=window_start,
                window_end=now,
            )
            if created:
                # 2. Push SSE event.
                self.events.publish(
                    "incident.opened",
                    incident.model_dump(mode="json"),
                )
                # 3. Schedule RCA as a separate task without waiting on the LLM.
                self.rca.schedule(incident.id)
            return

        # Existing OPEN incident: append any newly breaching rules (dedupe/grouping).
        existing_rules = {
            str(r.get("rule")) for r in open_incident.triggered_rules if r.get("rule")
        }
        updated_incident = open_incident
        for ev in breaching_ready:
            if ev.rule not in existing_rules:
                new_names = list(existing_rules | {ev.rule})
                new_sev = _compute_severity(new_names)
                res, appended = await self.store.append_triggered_rule(
                    updated_incident.id,
                    ev.to_rule_entry(now),
                    severity=new_sev,
                )
                if res is not None:
                    updated_incident = res
                    existing_rules.add(ev.rule)
                    if appended:
                        self.events.publish(
                            "incident.updated",
                            updated_incident.model_dump(mode="json"),
                        )

        # Auto-resolve only if EVERY triggered rule is healthy for N consecutive checks.
        # 'unknown' never counts towards resolving.
        triggered_names = [
            str(r.get("rule"))
            for r in updated_incident.triggered_rules
            if r.get("rule")
        ]
        all_healthy = (
            not self.telemetry_missing
            and len(triggered_names) > 0
            and all(
                by_rule.get(name) is not None and by_rule[name].state == "healthy"
                for name in triggered_names
            )
        )

        if all_healthy:
            streak = self._resolve_streaks.get(route, 0) + 1
            self._resolve_streaks[route] = streak
            if streak >= settings.detector_resolve_consecutive:
                resolved = await self.store.resolve_incident(updated_incident.id)
                self._resolve_streaks.pop(route, None)
                if resolved is not None:
                    self.events.publish(
                        "incident.resolved",
                        resolved.model_dump(mode="json"),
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
        self.events.close()
        await self.rca.shutdown()
        await self.prom.close()
        await self.loki.close()
