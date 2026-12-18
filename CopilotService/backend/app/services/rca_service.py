"""Background incident Root Cause Analysis (RCA) runner and scheduler."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, AgentRetries, PromptedOutput

from app.core.config import settings
from app.core.state import AppServices
from app.core.validation import validate_route
from app.services.incident_store import IncidentRecord, IncidentStore, RCAStatus
from app.services.llm import (
    LLMConfigurationError,
    build_google_model,
    prepare_budgeted_run,
)
from app.services.rag_service import RunbookSearchResult
from app.services.tools import (
    CircuitBreakerStatesResult,
    ErrorRateResult,
    GatewayOverviewResult,
    LatencyPercentilesResult,
    LogSearchResult,
    fetch_circuit_breaker_states,
    fetch_error_rate,
    fetch_gateway_overview,
    fetch_latency_percentiles,
    fetch_logs,
    fetch_runbooks,
)

logger = logging.getLogger(__name__)

RCASeverity = Literal["SEV1", "SEV2", "SEV3", "unknown"]

_BASE_RCA_INSTRUCTIONS = (
    "You are an API Gateway SRE performing automated Root Cause Analysis (RCA) for an incident.\n"
    "Analyze the triggered rules, observed values, thresholds, evidence window, pre-fetched "
    "metrics, circuit-breaker history, error logs, and runbook chunks provided in the prompt.\n"
    "Use the available read-only tools only if you need additional metrics, logs, or runbook "
    "context within the evidence window.\n"
    "Rules:\n"
    "- Cite exact observed values, thresholds, log messages, and UTC timestamps/windows.\n"
    "- If evidence is missing or inconclusive, explicitly state 'insufficient evidence' in "
    "likely_cause (and use severity 'unknown' when severity cannot be determined).\n"
    "- Base recommended_steps on the provided/retrieved runbook guidance. If the prompt states "
    "that no runbook exists, do not invent runbook procedures; give safe, evidence-grounded "
    "next steps or state 'insufficient evidence'.\n"
    "- Respond strictly with JSON matching the RCAReport schema."
)

_RCA_SYNTHESIS_PROMPT = (
    "Tool call limit reached. Output the final RCAReport JSON now using only the evidence "
    "already gathered above. Cite exact values and UTC time windows, and use "
    "'insufficient evidence' for anything undetermined."
)

_RULE_QUERY_HINTS = {
    "error_rate": "5xx error rate spike",
    "p99_latency": "high latency slow downstream",
    "circuit_breaker": "circuit breaker open",
    "error_logs": "gateway error logs",
}


class RCAReport(BaseModel):
    """Structured Root Cause Analysis report stored in incidents.rca_json."""

    summary: str = Field(min_length=1)
    severity: RCASeverity
    likely_cause: str = Field(min_length=1)
    evidence: list[str] = Field(default_factory=list)
    recommended_steps: list[str] = Field(default_factory=list)


_RCA_OUTPUT_TYPE = PromptedOutput(RCAReport)


class RCAConflictError(RuntimeError):
    """Raised when an RCA retry conflicts with current incident state."""


class RCAPrefetchError(RuntimeError):
    """Raised when deterministic telemetry pre-fetch fails."""


class _PrefetchedEvidence(BaseModel):
    """Typed deterministic evidence bundle passed to the RCA LLM prompt."""

    gateway_overview: GatewayOverviewResult
    latency_percentiles: LatencyPercentilesResult | None = None
    error_rate: ErrorRateResult | None = None
    circuit_breaker_states: CircuitBreakerStatesResult
    error_logs: LogSearchResult
    runbooks: list[RunbookSearchResult] = Field(default_factory=list)
    runbooks_note: str | None = None


def _build_runbook_query(incident: IncidentRecord) -> str:
    """Build a concise semantic search query from incident route and triggered rules."""
    parts: list[str] = []
    if incident.route and incident.route != "*":
        parts.append(incident.route)
    for rule in incident.triggered_rules:
        hint = _RULE_QUERY_HINTS.get(rule.rule, rule.rule)
        if hint not in parts:
            parts.append(hint)
        if rule.detail and rule.detail not in parts:
            parts.append(rule.detail)
    return " ".join(parts).strip() or "API gateway incident"


def _build_rca_prompt(
    incident: IncidentRecord,
    start_iso: str,
    end_iso: str,
    prefetched: _PrefetchedEvidence,
) -> str:
    """Format incident context and deterministic pre-fetched evidence for the LLM."""
    rules_payload = [
        r.model_dump(mode="json", exclude_none=True) for r in incident.triggered_rules
    ]
    payload = {
        "incident": {
            "id": incident.id,
            "route": incident.route,
            "status": incident.status,
            "detector_severity": incident.severity,
            "opened_at": incident.opened_at.astimezone(UTC).isoformat(),
            "evidence_window": {"start": start_iso, "end": end_iso},
            "triggered_rules": rules_payload,
        },
        "prefetched_evidence": prefetched.model_dump(mode="json", exclude_none=True),
    }
    return (
        "Perform Root Cause Analysis for this API Gateway incident using the evidence below.\n\n"
        f"{json.dumps(payload, indent=2)}"
    )


class RCAScheduler:
    """Schedules non-blocking LLM RCA tasks and re-queues incomplete ones on startup."""

    def __init__(
        self,
        store: IncidentStore | None = None,
        services: AppServices | None = None,
        agent: Agent[AppServices, RCAReport] | None = None,
    ) -> None:
        self._store = store or IncidentStore()
        self._services = services
        self._agent = agent
        self._tasks: dict[int, asyncio.Task[None]] = {}

    def bind_services(self, services: AppServices) -> None:
        """Bind the initialized AppServices container after lifespan construction."""
        self._services = services

    def is_active(self, incident_id: int) -> bool:
        """Return True if an RCA background task is currently running for incident_id."""
        task = self._tasks.get(incident_id)
        return task is not None and not task.done()

    def _get_agent(self) -> Agent[AppServices, RCAReport]:
        if self._agent is None:
            self._agent = Agent[AppServices, RCAReport](
                build_google_model(),
                deps_type=AppServices,
                output_type=_RCA_OUTPUT_TYPE,
            )
        return self._agent

    def _publish_incident(self, event: str, incident: IncidentRecord | None) -> None:
        if self._services is None or incident is None:
            return
        self._services.events.publish(event, incident.model_dump(mode="json"))

    async def _mark_failed(
        self,
        incident_id: int,
        *,
        expected_statuses: tuple[RCAStatus, ...] = ("pending", "running"),
    ) -> None:
        try:
            updated = await self._store.update_rca_status(
                incident_id,
                "failed",
                expected_statuses=expected_statuses,
            )
        except Exception:
            logger.exception("Failed to mark RCA as failed for incident %s", incident_id)
            return
        self._publish_incident("incident.updated", updated)

    async def _prefetch_evidence(
        self,
        services: AppServices,
        incident: IncidentRecord,
        start_iso: str,
        end_iso: str,
    ) -> _PrefetchedEvidence:
        """Deterministically pre-fetch metrics, breaker history, error logs, and runbooks."""
        clean_route: str | None = None
        if incident.route and incident.route != "*":
            try:
                clean_route = validate_route(incident.route)
            except ValueError as exc:
                logger.warning(
                    "Invalid incident route %r for incident %s; pre-fetching without route filter: %s",
                    incident.route,
                    incident.id,
                    exc,
                )

        async with asyncio.TaskGroup() as tg:
            overview_t = tg.create_task(fetch_gateway_overview(services, start_iso, end_iso))
            breakers_t = tg.create_task(fetch_circuit_breaker_states(services, start_iso, end_iso))
            logs_t = tg.create_task(
                fetch_logs(
                    services,
                    start_iso,
                    end_iso,
                    route=clean_route,
                    level=settings.loki_error_level,
                    limit=settings.rca_prefetch_log_limit,
                )
            )
            runbooks_t = tg.create_task(fetch_runbooks(services, _build_runbook_query(incident)))
            latency_t = (
                tg.create_task(
                    fetch_latency_percentiles(services, clean_route, start_iso, end_iso)
                )
                if clean_route is not None
                else None
            )
            error_rate_t = (
                tg.create_task(fetch_error_rate(services, clean_route, start_iso, end_iso))
                if clean_route is not None
                else None
            )

        overview = overview_t.result()
        breakers = breakers_t.result()
        logs = logs_t.result()
        runbooks = runbooks_t.result()
        latency = latency_t.result() if latency_t is not None else None
        error_rate = error_rate_t.result() if error_rate_t is not None else None

        telemetry_errors = [
            f"{label}: {item.error}"
            for label, item in (
                ("gateway_overview", overview),
                ("circuit_breaker_states", breakers),
                ("error_logs", logs),
                ("latency_percentiles", latency),
                ("error_rate", error_rate),
            )
            if item is not None and item.error
        ]
        if telemetry_errors:
            raise RCAPrefetchError("; ".join(telemetry_errors))

        if runbooks.chunks:
            runbooks_note: str | None = None
        elif runbooks.error:
            runbooks_note = (
                "No runbook exists in the knowledge base or could be retrieved "
                f"({runbooks.error})."
            )
        else:
            runbooks_note = "No runbook exists in the knowledge base or matched this incident."

        return _PrefetchedEvidence(
            gateway_overview=overview,
            latency_percentiles=latency,
            error_rate=error_rate,
            circuit_breaker_states=breakers,
            error_logs=logs,
            runbooks=runbooks.chunks,
            runbooks_note=runbooks_note,
        )

    async def _run_llm(
        self,
        agent: Agent[AppServices, RCAReport],
        services: AppServices,
        incident: IncidentRecord,
        start_iso: str,
        end_iso: str,
        prefetched: _PrefetchedEvidence,
    ) -> RCAReport:
        """Run the bounded tool-calling LLM loop and validate RCAReport JSON."""
        prompt = _build_rca_prompt(incident, start_iso, end_iso, prefetched)
        run_cfg = prepare_budgeted_run(
            base_instructions=_BASE_RCA_INSTRUCTIONS,
            synthesis_prompt=_RCA_SYNTHESIS_PROMPT,
            max_calls=settings.rca_max_tool_calls,
        )
        result = await agent.run(
            prompt,
            deps=services,
            output_type=_RCA_OUTPUT_TYPE,
            instructions=run_cfg.instructions,
            toolsets=run_cfg.toolsets,
            model_settings=run_cfg.model_settings,
            retries=AgentRetries(tools=1, output=1),
            usage_limits=run_cfg.usage_limits,
        )
        return result.output

    async def _run_rca(self, incident_id: int, *, skip_wait: bool = False) -> None:
        """Execute the full RCA lifecycle for one incident."""
        if self._services is None:
            logger.error("RCA services not bound; failing incident %s", incident_id)
            await self._mark_failed(incident_id)
            return

        services = self._services
        try:
            incident = await self._store.get_incident(incident_id)
            if incident is None:
                logger.warning("Incident %s disappeared before RCA started", incident_id)
                return
            if incident.rca_status != "pending":
                logger.info(
                    "Skipping RCA for incident %s with status '%s'",
                    incident_id,
                    incident.rca_status,
                )
                return

            if not skip_wait:
                remaining = (
                    settings.rca_attach_delay_seconds
                    - (datetime.now(UTC) - incident.opened_at).total_seconds()
                )
                if remaining > 0:
                    await asyncio.sleep(remaining)
                    incident = await self._store.get_incident(incident_id)
                    if incident is None:
                        logger.warning("Incident %s disappeared during RCA wait", incident_id)
                        return
                    if incident.rca_status != "pending":
                        logger.info(
                            "Skipping RCA for incident %s with status '%s' after wait",
                            incident_id,
                            incident.rca_status,
                        )
                        return
                if incident.status != "OPEN":
                    logger.info(
                        "Incident %s resolved during RCA attach wait; skipping RCA",
                        incident_id,
                    )
                    await self._mark_failed(incident_id, expected_statuses=("pending",))
                    return

            now = datetime.now(UTC)
            fallback_start = incident.opened_at - timedelta(minutes=5)
            fallback_end = max(now, fallback_start + timedelta(seconds=1))
            started = await self._store.start_rca(incident_id, fallback_start, fallback_end)
            if started is None:
                logger.warning(
                    "Incident %s missing or not pending when starting RCA", incident_id
                )
                return
            self._publish_incident("incident.updated", started)

            agent = self._get_agent()

            win_start = started.window_start or fallback_start
            win_end = started.window_end or fallback_end
            if win_end <= win_start:
                win_end = win_start + timedelta(seconds=1)
            start_iso = win_start.astimezone(UTC).isoformat()
            end_iso = win_end.astimezone(UTC).isoformat()

            async with asyncio.timeout(settings.rca_timeout_seconds):
                prefetched = await self._prefetch_evidence(services, started, start_iso, end_iso)
                report = await self._run_llm(
                    agent, services, started, start_iso, end_iso, prefetched
                )

            updated = await self._store.update_rca_status(
                incident_id,
                "done",
                report.model_dump(mode="json"),
                expected_statuses=("running",),
            )
            self._publish_incident("incident.rca_ready", updated)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            logger.warning(
                "RCA timed out after %.1fs for incident %s",
                settings.rca_timeout_seconds,
                incident_id,
            )
            await self._mark_failed(incident_id)
        except (RCAPrefetchError, LLMConfigurationError) as exc:
            logger.warning("RCA aborted for incident %s: %s", incident_id, exc)
            await self._mark_failed(incident_id)
        except Exception:
            logger.exception("RCA failed for incident %s", incident_id)
            await self._mark_failed(incident_id)

    async def retry(self, incident_id: int) -> IncidentRecord | None:
        """Reset a failed or completed incident to pending and schedule immediate RCA."""
        if self.is_active(incident_id):
            raise RCAConflictError(f"RCA is already active for incident {incident_id}")

        incident, reset = await self._store.reset_rca_for_retry(incident_id)
        if incident is None:
            return None
        if not reset:
            raise RCAConflictError(
                f"Cannot retry RCA when status is '{incident.rca_status}'"
            )

        self._publish_incident("incident.updated", incident)
        self.schedule(incident.id, skip_wait=True)
        return incident

    def schedule(
        self, incident_id: int, *, skip_wait: bool = False
    ) -> asyncio.Task[None] | None:
        """Schedule RCA for an incident without blocking the caller."""
        if self.is_active(incident_id):
            return None

        task = asyncio.create_task(
            self._run_rca(incident_id, skip_wait=skip_wait),
            name=f"rca-{incident_id}",
        )
        self._tasks[incident_id] = task

        def _cleanup(done_task: asyncio.Task[None]) -> None:
            if self._tasks.get(incident_id) is done_task:
                self._tasks.pop(incident_id, None)

        task.add_done_callback(_cleanup)
        return task

    async def requeue_incomplete(self) -> list[int]:
        """Re-queue any incidents left in 'pending' or 'running' on startup."""
        was_running = await self._store.reset_running_rca()
        incidents = await self._store.get_pending_or_running_incidents()
        requeued: list[int] = []
        for inc in incidents:
            self.schedule(inc.id, skip_wait=inc.id in was_running)
            requeued.append(inc.id)
        if requeued:
            logger.info("Re-queued %d incomplete RCA incidents: %s", len(requeued), requeued)
        return requeued

    async def shutdown(self) -> None:
        """Cancel any active RCA tasks on application shutdown."""
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
