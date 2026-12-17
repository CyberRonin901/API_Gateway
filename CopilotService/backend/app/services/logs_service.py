"""Logs service layer — LogQL query building, Loki stream parsing, and SSE tailing."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.validation import parse_window, to_float, to_int, validate_route
from app.services.loki import LokiClient
from app.services.metrics_service import extract_vector

logger = logging.getLogger(__name__)

_STATUS_EXACT_RE = re.compile(r"^[1-5]\d{2}$")
_STATUS_CLASS_RE = re.compile(r"^([1-5])xx$", re.IGNORECASE)
_ISO_FRAC_RE = re.compile(r"[Tt ]\d{2}:\d{2}:\d{2}\.(\d+)(?:[Zz]|[+-]\d{2}:?\d{2})?$")
_VALID_LEVELS = frozenset({"TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"})
_VALID_DIRECTIONS = frozenset({"backward", "forward"})
_DETECTED_LEVEL_ALIASES = {"WARNING": "WARN", "CRITICAL": "FATAL"}

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_NS_PER_SECOND = 1_000_000_000
_MAX_SEARCH_RANGE_NS = 7 * 86_400 * _NS_PER_SECOND
_MAX_STREAM_LOOKBACK_NS = 24 * 3600 * _NS_PER_SECOND
_MAX_STREAM_FUTURE_SKEW_NS = 60 * _NS_PER_SECOND
_MAX_IDLE_LOOKBACK_NS = 300 * _NS_PER_SECOND


def validate_level(level: str | None) -> str | None:
    """Validate and normalize an optional log level filter."""
    clean = level.strip().upper() if level else ""
    if not clean:
        return None
    if clean not in _VALID_LEVELS:
        allowed = ", ".join(sorted(_VALID_LEVELS))
        raise ValueError(f"Invalid level '{clean}'. Supported: {allowed}.")
    return clean


def validate_status(status: str | None) -> str | None:
    """Validate and normalize an optional HTTP status filter (e.g. '500' or '5xx')."""
    clean = status.strip() if status else ""
    if not clean:
        return None
    if _STATUS_EXACT_RE.fullmatch(clean):
        return clean
    class_match = _STATUS_CLASS_RE.fullmatch(clean)
    if class_match:
        return f"{class_match.group(1)}xx"
    raise ValueError(
        f"Invalid status '{clean}'. Use a 3-digit code (100-599) or class like '5xx'."
    )


def parse_iso_utc(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    clean = value.strip()
    if not clean:
        raise ValueError("Timestamp cannot be empty.")
    try:
        dt = datetime.fromisoformat(clean)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp '{value}'.") from exc
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def dt_to_ns(dt: datetime) -> int:
    """Convert a datetime to exact integer Unix nanoseconds without float loss."""
    dt_utc = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    delta = dt_utc - _EPOCH
    return (
        delta.days * 86_400 * _NS_PER_SECOND
        + delta.seconds * _NS_PER_SECOND
        + delta.microseconds * 1_000
    )


def ns_to_iso(ts_ns: int) -> str:
    """Convert integer Unix nanoseconds into a UTC ISO-8601 string."""
    seconds, rem_ns = divmod(ts_ns, _NS_PER_SECOND)
    return (
        datetime.fromtimestamp(seconds, tz=UTC)
        .replace(microsecond=rem_ns // 1_000)
        .isoformat()
    )


def parse_iso_to_ns(value: str) -> int:
    """Parse an ISO-8601 timestamp into integer Unix nanoseconds, preserving sub-microseconds."""
    clean = value.strip()
    ns = dt_to_ns(parse_iso_utc(clean))
    match = _ISO_FRAC_RE.search(clean)
    if match:
        frac = match.group(1)
        if len(frac) > 6:
            ns += int(frac[6:9].ljust(3, "0"))
    return ns


def parse_cursor_ns(value: str, *, exclusive: bool = False) -> int:
    """Parse a nanosecond epoch string or ISO-8601 timestamp into nanoseconds."""
    clean = value.strip()
    if not clean:
        raise ValueError("Cursor timestamp cannot be empty.")
    if clean.isascii() and clean.isdigit():
        ts_ns = int(clean)
        if ts_ns <= 0:
            raise ValueError("Cursor timestamp must be positive.")
    else:
        ts_ns = parse_iso_to_ns(clean)
        if ts_ns <= 0:
            raise ValueError("Cursor timestamp must be after 1970-01-01T00:00:00Z.")
    return ts_ns + 1 if exclusive else ts_ns


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


@dataclass(frozen=True)
class LogFilter:
    """Validated gateway log filter parameters."""

    route: str | None = None
    level: str | None = None
    status: str | None = None

    @classmethod
    def from_raw(
        cls,
        *,
        route: str | None = None,
        level: str | None = None,
        status: str | None = None,
    ) -> LogFilter:
        return cls(
            route=validate_route(route),
            level=validate_level(level),
            status=validate_status(status),
        )

    def to_logql(self) -> str:
        """Build a LogQL selector + JSON filter pipeline for gateway logs."""
        container = _escape_label_value(settings.loki_gateway_container)
        query = f'{{container="{container}"}}'
        if self.route is None and self.level is None and self.status is None:
            return query

        if self.route is None and self.status is None and self.level is not None:
            return (
                f"{query} | json | "
                f'(__error__="" and {settings.loki_level_field}="{self.level}") '
                f'or (__error__!="" and detected_level="{self.level.lower()}")'
            )

        query += ' | json | __error__=""'
        if self.route is not None:
            query += f' | {settings.loki_route_field}="{self.route}"'
        if self.level is not None:
            query += f' | {settings.loki_level_field}="{self.level}"'
        if self.status is not None:
            if self.status.endswith("xx"):
                query += f' | {settings.loki_status_field}=~"{self.status[0]}[0-9]{{2}}"'
            else:
                query += f' | {settings.loki_status_field}="{self.status}"'
        return query


def build_logql(
    *,
    route: str | None = None,
    level: str | None = None,
    status: str | None = None,
) -> str:
    """Build a LogQL query for the gateway container logs."""
    return LogFilter.from_raw(route=route, level=level, status=status).to_logql()


class LogEntry(BaseModel):
    """Normalized gateway log record returned by search and SSE tailing."""

    timestamp: str
    timestamp_ns: str
    level: str | None = None
    route: str | None = None
    method: str | None = None
    path: str | None = None
    status: int | None = None
    latency_ms: float | None = None
    request_id: str | None = None
    event: str | None = None
    logger: str | None = None
    message: str = ""
    raw: str


class LogsResponse(BaseModel):
    """Response envelope for historical log queries."""

    logs: list[LogEntry] = Field(default_factory=list)
    count: int
    start: str
    end: str
    limit: int
    route: str | None = None
    level: str | None = None
    status: str | None = None


def _pick_str(data: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        val = data.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return None


def _normalize_detected_level(stream_labels: dict[str, Any]) -> str | None:
    raw = stream_labels.get("detected_level")
    if raw is None or not str(raw).strip():
        return None
    norm = _DETECTED_LEVEL_ALIASES.get(str(raw).strip().upper(), str(raw).strip().upper())
    return norm if norm in _VALID_LEVELS else None


def parse_loki_streams(
    payload: dict[str, Any],
    *,
    direction: str = "backward",
    limit: int | None = None,
) -> list[LogEntry]:
    """Flatten, parse, and sort Loki stream results into LogEntry models."""
    streams = extract_vector(payload)
    parsed_rows: list[tuple[int, LogEntry]] = []

    for stream in streams:
        if not isinstance(stream, dict):
            continue
        stream_labels = stream.get("stream")
        fallback_level = _normalize_detected_level(
            stream_labels if isinstance(stream_labels, dict) else {}
        )

        for row in stream.get("values", []):
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                continue
            ts_ns_raw, raw_line_obj = row[0], row[1]
            try:
                ts_ns_int = int(ts_ns_raw)
                iso_ts = ns_to_iso(ts_ns_int)
            except (TypeError, ValueError, OverflowError, OSError):
                continue

            raw_line = raw_line_obj if isinstance(raw_line_obj, str) else str(raw_line_obj)
            try:
                parsed = json.loads(raw_line)
                data = parsed if isinstance(parsed, dict) else {}
            except (TypeError, ValueError):
                data = {}

            raw_status = data.get(settings.loki_status_field)
            if raw_status is None:
                raw_status = data.get("status")

            raw_latency = next(
                (data[k] for k in ("latencyMs", "latency_ms", "durationMs") if data.get(k) is not None),
                None,
            )
            level_val = _pick_str(data, settings.loki_level_field, "level")

            entry = LogEntry(
                timestamp=iso_ts,
                timestamp_ns=str(ts_ns_raw),
                level=level_val.upper() if level_val else fallback_level,
                route=_pick_str(data, settings.loki_route_field, "route", "routeId"),
                method=_pick_str(data, "method"),
                path=_pick_str(data, "path"),
                status=to_int(raw_status),
                latency_ms=to_float(raw_latency),
                request_id=_pick_str(data, "requestId", "request_id", "X-Request-Id"),
                event=_pick_str(data, "event"),
                logger=_pick_str(data, "logger_name", "logger"),
                message=str(data["message"]) if data.get("message") is not None else raw_line,
                raw=raw_line,
            )
            parsed_rows.append((ts_ns_int, entry))

    parsed_rows.sort(key=lambda pair: pair[0], reverse=(direction == "backward"))
    entries = [entry for _, entry in parsed_rows]
    return entries[:limit] if limit is not None else entries


class LogsService:
    """Read-only Loki log search, aggregation, and SSE tailing service."""

    def __init__(self, loki: LokiClient | None = None) -> None:
        self.loki = loki or LokiClient()
        self._shutdown_event = asyncio.Event()

    @property
    def shutdown_event(self) -> asyncio.Event:
        """Event set when the service is shutting down."""
        return self._shutdown_event

    def request_shutdown(self) -> None:
        """Signal active log stream generators to stop promptly."""
        self._shutdown_event.set()

    async def search_logs(
        self,
        *,
        route: str | None = None,
        level: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        window: str | None = None,
        start: str | None = None,
        end: str | None = None,
        direction: Literal["backward", "forward"] = "backward",
    ) -> LogsResponse:
        """Query Loki for historical log entries matching optional filters."""
        if direction not in _VALID_DIRECTIONS:
            raise ValueError("direction must be 'backward' or 'forward'.")

        log_filter = LogFilter.from_raw(route=route, level=level, status=status)
        effective_limit = settings.logs_default_limit if limit is None else limit
        if effective_limit < 1 or effective_limit > settings.logs_max_limit:
            raise ValueError(
                f"limit must be between 1 and {settings.logs_max_limit}."
            )

        end_ns = (
            parse_iso_to_ns(end)
            if end and end.strip()
            else dt_to_ns(datetime.now(UTC))
        )
        if start and start.strip():
            start_ns = parse_iso_to_ns(start)
        else:
            seconds = parse_window(
                window.strip() if window and window.strip() else settings.logs_default_window
            )
            start_ns = end_ns - seconds * _NS_PER_SECOND

        if start_ns <= 0:
            raise ValueError("start must be after 1970-01-01T00:00:00Z.")
        if start_ns >= end_ns:
            raise ValueError("start must be strictly earlier than end.")
        if (end_ns - start_ns) > _MAX_SEARCH_RANGE_NS:
            raise ValueError("Time range cannot exceed 7 days.")

        payload = await self.loki.query_range(
            log_filter.to_logql(),
            start=start_ns,
            end=end_ns,
            limit=effective_limit,
            direction=direction,
        )
        entries = parse_loki_streams(payload, direction=direction, limit=effective_limit)

        return LogsResponse(
            logs=entries,
            count=len(entries),
            start=ns_to_iso(start_ns),
            end=ns_to_iso(end_ns),
            limit=effective_limit,
            route=log_filter.route,
            level=log_filter.level,
            status=log_filter.status,
        )

    async def query_error_counts_by_route(self, window: str) -> dict[str, float]:
        """Return ERROR log counts per route, or 0.0 for routes logging without errors."""
        parse_window(window)
        container = _escape_label_value(settings.loki_gateway_container)
        base = f'{{container="{container}"}} | json | __error__=""'
        group = f"sum by ({settings.loki_route_field}) "
        all_q = f"{group}(count_over_time({base} [{window}]))"
        err_q = (
            f"{group}(count_over_time({base} "
            f'| {settings.loki_level_field}="{settings.loki_error_level}" [{window}]))'
        )
        all_res, err_res = await asyncio.gather(
            self.loki.query(all_q), self.loki.query(err_q)
        )

        counts: dict[str, float] = {}
        for item in extract_vector(all_res):
            route = item.get("metric", {}).get(settings.loki_route_field)
            pair = item.get("value", [None, None])
            val = to_float(pair[1] if len(pair) > 1 else None)
            if route and val is not None and val > 0:
                counts[str(route)] = 0.0
        for item in extract_vector(err_res):
            route = item.get("metric", {}).get(settings.loki_route_field)
            pair = item.get("value", [None, None])
            val = to_float(pair[1] if len(pair) > 1 else None)
            if route and val is not None:
                counts[str(route)] = val
        return counts

    def resolve_stream_cursor(
        self,
        *,
        since: str | None = None,
        last_event_id: str | None = None,
    ) -> int:
        """Resolve the starting nanosecond cursor from Last-Event-ID, since, or default lookback."""
        now_ns = time.time_ns()
        clean_last_id = (last_event_id or "").strip()
        clean_since = (since or "").strip()

        if clean_last_id:
            cursor_ns = parse_cursor_ns(clean_last_id, exclusive=True)
            if cursor_ns > (now_ns + _MAX_STREAM_FUTURE_SKEW_NS):
                raise ValueError("Last-Event-ID cursor cannot be more than 60s in the future.")
            return max(cursor_ns, now_ns - _MAX_STREAM_LOOKBACK_NS)

        if clean_since:
            cursor_ns = parse_cursor_ns(clean_since, exclusive=False)
            if (now_ns - cursor_ns) > _MAX_STREAM_LOOKBACK_NS:
                raise ValueError("since cursor cannot be older than 24h.")
            if cursor_ns > (now_ns + _MAX_STREAM_FUTURE_SKEW_NS):
                raise ValueError("since cursor cannot be more than 60s in the future.")
            return cursor_ns

        return now_ns - settings.logs_stream_initial_lookback_seconds * _NS_PER_SECOND

    async def tail_logs(
        self,
        log_filter: LogFilter,
        *,
        cursor_ns: int,
        is_disconnected: Callable[[], Awaitable[bool]],
    ) -> AsyncIterator[tuple[str, dict[str, Any], str | None] | None]:
        """Yield SSE (event, data, event_id) tuples or None for keepalive frames."""
        logql = log_filter.to_logql()
        poll_interval = settings.logs_stream_poll_interval_seconds
        keepalive_seconds = settings.logs_stream_keepalive_seconds
        batch_limit = settings.logs_stream_batch_limit

        last_activity = time.monotonic()
        loki_errored = False
        seen_at_ts: tuple[int, Counter[str]] | None = None

        yield (
            "connected",
            {
                "route": log_filter.route,
                "level": log_filter.level,
                "status": log_filter.status,
                "poll_interval_seconds": poll_interval,
            },
            None,
        )

        while not self._shutdown_event.is_set() and not await is_disconnected():
            poll_now_ns = time.time_ns()
            draining = False

            if cursor_ns < poll_now_ns:
                try:
                    payload = await self.loki.query_range(
                        logql,
                        start=cursor_ns,
                        end=poll_now_ns,
                        limit=batch_limit,
                        direction="forward",
                    )
                    if self._shutdown_event.is_set() or await is_disconnected():
                        return

                    if loki_errored:
                        loki_errored = False
                        yield ("status", {"status": "ok"}, None)
                        last_activity = time.monotonic()

                    entries = parse_loki_streams(
                        payload, direction="forward", limit=batch_limit
                    )
                    if entries:
                        remaining_seen = seen_at_ts[1].copy() if seen_at_ts else None
                        seen_ts = seen_at_ts[0] if seen_at_ts else None
                        emitted_any = False

                        for entry in entries:
                            entry_ts = int(entry.timestamp_ns)
                            if (
                                remaining_seen is not None
                                and entry_ts == seen_ts
                                and remaining_seen[entry.raw] > 0
                            ):
                                remaining_seen[entry.raw] -= 1
                                continue
                            yield ("log", entry.model_dump(mode="json"), entry.timestamp_ns)
                            emitted_any = True

                        first_ts = int(entries[0].timestamp_ns)
                        last_ts = int(entries[-1].timestamp_ns)
                        if len(entries) == batch_limit and first_ts != last_ts:
                            cursor_ns = last_ts
                            seen_at_ts = (
                                last_ts,
                                Counter(
                                    e.raw for e in entries if int(e.timestamp_ns) == last_ts
                                ),
                            )
                        else:
                            cursor_ns = last_ts + 1
                            seen_at_ts = None

                        if emitted_any:
                            last_activity = time.monotonic()
                            if len(entries) == batch_limit and cursor_ns < poll_now_ns:
                                draining = True
                    elif (poll_now_ns - cursor_ns) > _MAX_IDLE_LOOKBACK_NS:
                        cursor_ns = poll_now_ns - _MAX_IDLE_LOOKBACK_NS
                        seen_at_ts = None
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    if self._shutdown_event.is_set():
                        return
                    logger.warning("Loki log stream poll failed: %s", exc)
                    if not loki_errored:
                        loki_errored = True
                        yield (
                            "status",
                            {"status": "error", "message": f"Loki query failed: {exc}"},
                            None,
                        )
                        last_activity = time.monotonic()

            if (time.monotonic() - last_activity) >= keepalive_seconds:
                yield None
                last_activity = time.monotonic()

            if draining:
                await asyncio.sleep(0)
                continue

            if not await self._sleep_poll_interval(poll_interval, is_disconnected):
                return

    async def _sleep_poll_interval(
        self,
        poll_interval: float,
        is_disconnected: Callable[[], Awaitable[bool]],
    ) -> bool:
        remaining = poll_interval
        while remaining > 0:
            if self._shutdown_event.is_set() or await is_disconnected():
                return False
            step = min(0.5, remaining)
            try:
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=step)
                return False
            except TimeoutError:
                pass
            remaining -= step
        return True

    async def close(self) -> None:
        """Signal shutdown and close the underlying Loki HTTP client."""
        self.request_shutdown()
        await self.loki.close()
