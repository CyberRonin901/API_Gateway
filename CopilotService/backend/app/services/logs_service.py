"""Logs service layer — LogQL query building, Loki stream parsing, and validation."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.loki import LokiClient
from app.services.metrics_service import parse_window

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Validation & timestamp helpers
# ---------------------------------------------------------------------------

_ROUTE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_STATUS_EXACT_RE = re.compile(r"^[1-5]\d{2}$")
_STATUS_CLASS_RE = re.compile(r"^([1-5])xx$", re.IGNORECASE)
_VALID_LEVELS = frozenset({"TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"})
_VALID_DIRECTIONS = frozenset({"backward", "forward"})
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_NS_PER_SECOND = 1_000_000_000
_MAX_SEARCH_RANGE = timedelta(days=7)
_MAX_SEARCH_RANGE_NS = int(_MAX_SEARCH_RANGE.total_seconds()) * _NS_PER_SECOND
_ISO_FRAC_RE = re.compile(
    r"[Tt ]\d{2}:\d{2}:\d{2}\.(\d+)(?:[Zz]|[+-]\d{2}:?\d{2})?$"
)
_DETECTED_LEVEL_ALIASES = {"WARNING": "WARN", "CRITICAL": "FATAL"}


def _normalize_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def validate_route(route: str | None) -> str | None:
    """Validate and normalize an optional route filter."""
    clean = _normalize_optional(route)
    if clean is None:
        return None
    if not _ROUTE_RE.fullmatch(clean):
        raise ValueError(
            f"Invalid route '{clean}'. Use only letters, digits, '-' and '_'."
        )
    return clean


def validate_level(level: str | None) -> str | None:
    """Validate and normalize an optional log level filter."""
    clean = _normalize_optional(level)
    if clean is None:
        return None
    upper = clean.upper()
    if upper not in _VALID_LEVELS:
        allowed = ", ".join(sorted(_VALID_LEVELS))
        raise ValueError(f"Invalid level '{clean}'. Supported: {allowed}.")
    return upper


def validate_status(status: str | None) -> str | None:
    """Validate and normalize an optional HTTP status filter (e.g. '500' or '5xx')."""
    clean = _normalize_optional(status)
    if clean is None:
        return None
    if _STATUS_EXACT_RE.fullmatch(clean):
        return clean
    class_match = _STATUS_CLASS_RE.fullmatch(clean)
    if class_match:
        return f"{class_match.group(1)}xx"
    raise ValueError(
        f"Invalid status '{clean}'. Use a 3-digit code (100-599) or class like '5xx'."
    )


def parse_timestamp_utc(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    clean = value.strip()
    if not clean:
        raise ValueError("Timestamp cannot be empty.")
    try:
        dt = datetime.fromisoformat(clean)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp '{value}'.") from exc
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def datetime_to_ns(dt: datetime) -> int:
    """Convert a datetime to exact integer Unix nanoseconds without float loss."""
    dt_utc = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    delta = dt_utc - _EPOCH
    return (
        delta.days * 86_400 * _NS_PER_SECOND
        + delta.seconds * _NS_PER_SECOND
        + delta.microseconds * 1_000
    )


def ns_to_iso_utc(ts_ns: int) -> str:
    """Convert integer Unix nanoseconds into a UTC ISO-8601 string."""
    seconds, rem_ns = divmod(ts_ns, _NS_PER_SECOND)
    return (
        datetime.fromtimestamp(seconds, tz=UTC)
        .replace(microsecond=rem_ns // 1_000)
        .isoformat()
    )


def parse_iso_to_ns(value: str) -> int:
    """Parse an ISO-8601 timestamp into integer Unix nanoseconds, preserving sub-microsecond digits."""
    clean = value.strip()
    dt = parse_timestamp_utc(clean)
    ns = datetime_to_ns(dt)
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


# ---------------------------------------------------------------------------
# LogQL builder
# ---------------------------------------------------------------------------


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_logql(
    *,
    route: str | None = None,
    level: str | None = None,
    status: str | None = None,
) -> str:
    """Build a bounded LogQL query for the gateway container logs."""
    clean_route = validate_route(route)
    clean_level = validate_level(level)
    clean_status = validate_status(status)

    container = _escape_label_value(settings.loki_gateway_container)
    query = f'{{container="{container}"}}'

    if clean_route is None and clean_level is None and clean_status is None:
        return query

    if clean_route is None and clean_status is None and clean_level is not None:
        return (
            f"{query} | json | "
            f'(__error__="" and {settings.loki_level_field}="{clean_level}") '
            f'or (__error__!="" and detected_level="{clean_level.lower()}")'
        )

    query += ' | json | __error__=""'
    if clean_route is not None:
        query += f' | {settings.loki_route_field}="{clean_route}"'
    if clean_level is not None:
        query += f' | {settings.loki_level_field}="{clean_level}"'
    if clean_status is not None:
        if clean_status.endswith("xx"):
            query += f' | {settings.loki_status_field}=~"{clean_status[0]}[0-9]{{2}}"'
        else:
            query += f' | {settings.loki_status_field}="{clean_status}"'
    return query


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class LogEntry(BaseModel):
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
    logs: list[LogEntry] = Field(default_factory=list)
    count: int
    start: str
    end: str
    limit: int
    route: str | None = None
    level: str | None = None
    status: str | None = None


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _first_non_empty(mapping: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        val = mapping.get(key)
        if val is not None:
            text = str(val).strip()
            if text:
                return text
    return None


def _coerce_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _coerce_finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def parse_loki_streams(
    payload: dict[str, Any],
    *,
    direction: str = "backward",
    limit: int | None = None,
) -> list[LogEntry]:
    """Flatten, parse, and sort Loki stream results into LogEntry models."""
    if (
        isinstance(payload, dict)
        and "status" in payload
        and payload["status"] != "success"
    ):
        raise RuntimeError(
            f"Loki returned error payload: {payload.get('error', 'unknown')}"
        )

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return []
    streams = data.get("result")
    if not isinstance(streams, list):
        return []

    parsed_rows: list[tuple[int, LogEntry]] = []

    for stream in streams:
        if not isinstance(stream, dict):
            continue
        stream_labels = stream.get("stream")
        if not isinstance(stream_labels, dict):
            stream_labels = {}
        values = stream.get("values")
        if not isinstance(values, list):
            continue

        detected_level_raw = stream_labels.get("detected_level")
        detected_level_norm = (
            str(detected_level_raw).strip().upper()
            if detected_level_raw is not None and str(detected_level_raw).strip()
            else None
        )
        if detected_level_norm is not None:
            detected_level_norm = _DETECTED_LEVEL_ALIASES.get(
                detected_level_norm, detected_level_norm
            )
        detected_level = (
            detected_level_norm if detected_level_norm in _VALID_LEVELS else None
        )

        for row in values:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                continue
            ts_ns_raw, raw_line_obj = row[0], row[1]
            try:
                ts_ns_int = int(ts_ns_raw)
                iso_ts = ns_to_iso_utc(ts_ns_int)
            except (TypeError, ValueError, OverflowError, OSError):
                continue
            ts_ns_str = str(ts_ns_raw)
            raw_line = raw_line_obj if isinstance(raw_line_obj, str) else str(raw_line_obj)

            parsed_json: dict[str, Any] | None = None
            try:
                loaded = json.loads(raw_line)
                if isinstance(loaded, dict):
                    parsed_json = loaded
            except (TypeError, ValueError):
                parsed_json = None

            if parsed_json is not None:
                level_str = _first_non_empty(
                    parsed_json, settings.loki_level_field, "level"
                )
                entry_level = level_str.upper() if level_str else detected_level
                entry_route = _first_non_empty(
                    parsed_json, settings.loki_route_field, "route", "routeId"
                )
                entry_method = _first_non_empty(parsed_json, "method")
                entry_path = _first_non_empty(parsed_json, "path")

                raw_status = parsed_json.get(settings.loki_status_field)
                if raw_status is None:
                    raw_status = parsed_json.get("status")
                entry_status = _coerce_int(raw_status)

                raw_latency: Any = None
                for lat_key in ("latencyMs", "latency_ms", "durationMs"):
                    if parsed_json.get(lat_key) is not None:
                        raw_latency = parsed_json[lat_key]
                        break
                entry_latency = _coerce_finite_float(raw_latency)

                entry_request_id = _first_non_empty(
                    parsed_json, "requestId", "request_id", "X-Request-Id"
                )
                entry_event = _first_non_empty(parsed_json, "event")
                entry_logger = _first_non_empty(parsed_json, "logger_name", "logger")
                raw_msg = parsed_json.get("message")
                entry_message = str(raw_msg) if raw_msg is not None else raw_line
            else:
                entry_level = detected_level
                entry_route = None
                entry_method = None
                entry_path = None
                entry_status = None
                entry_latency = None
                entry_request_id = None
                entry_event = None
                entry_logger = None
                entry_message = raw_line

            entry = LogEntry(
                timestamp=iso_ts,
                timestamp_ns=ts_ns_str,
                level=entry_level,
                route=entry_route,
                method=entry_method,
                path=entry_path,
                status=entry_status,
                latency_ms=entry_latency,
                request_id=entry_request_id,
                event=entry_event,
                logger=entry_logger,
                message=entry_message,
                raw=raw_line,
            )
            parsed_rows.append((ts_ns_int, entry))

    parsed_rows.sort(key=lambda pair: pair[0], reverse=(direction == "backward"))
    entries = [entry for _, entry in parsed_rows]
    if limit is not None:
        return entries[:limit]
    return entries


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class LogsService:
    """Read-only Loki log search and streaming helper service."""

    def __init__(self, loki: LokiClient | None = None) -> None:
        self.loki = loki or LokiClient()
        self._shutdown_event = asyncio.Event()

    @property
    def shutdown_event(self) -> asyncio.Event:
        """Event set when the service is shutting down."""
        return self._shutdown_event

    def request_shutdown(self) -> None:
        """Signal active log stream generators to stop."""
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

        clean_route = validate_route(route)
        clean_level = validate_level(level)
        clean_status = validate_status(status)

        effective_limit = (
            settings.logs_default_limit if limit is None else limit
        )
        if effective_limit < 1 or effective_limit > settings.logs_max_limit:
            raise ValueError(
                f"limit must be between 1 and {settings.logs_max_limit}."
            )

        clean_end = _normalize_optional(end)
        clean_start = _normalize_optional(start)
        clean_window = _normalize_optional(window)

        end_ns = (
            parse_iso_to_ns(clean_end)
            if clean_end is not None
            else datetime_to_ns(datetime.now(UTC))
        )
        if clean_start is not None:
            start_ns = parse_iso_to_ns(clean_start)
        else:
            window_seconds = parse_window(
                clean_window if clean_window is not None else settings.logs_default_window
            )
            start_ns = end_ns - window_seconds * _NS_PER_SECOND

        if start_ns <= 0:
            raise ValueError("start must be after 1970-01-01T00:00:00Z.")
        if start_ns >= end_ns:
            raise ValueError("start must be strictly earlier than end.")
        if (end_ns - start_ns) > _MAX_SEARCH_RANGE_NS:
            raise ValueError("Time range cannot exceed 7 days.")

        logql = build_logql(
            route=clean_route,
            level=clean_level,
            status=clean_status,
        )

        try:
            payload = await self.loki.query_range(
                logql,
                start=start_ns,
                end=end_ns,
                limit=effective_limit,
                direction=direction,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Loki query_range failed: {type(exc).__name__}: {exc}"
            ) from exc

        entries = parse_loki_streams(
            payload,
            direction=direction,
            limit=effective_limit,
        )

        return LogsResponse(
            logs=entries,
            count=len(entries),
            start=ns_to_iso_utc(start_ns),
            end=ns_to_iso_utc(end_ns),
            limit=effective_limit,
            route=clean_route,
            level=clean_level,
            status=clean_status,
        )

    async def fetch_since(
        self,
        *,
        start_ns: int,
        end_ns: int,
        route: str | None = None,
        level: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        logql: str | None = None,
    ) -> list[LogEntry]:
        """Fetch forward-ordered logs in [start_ns, end_ns) for SSE tailing."""
        if start_ns >= end_ns:
            raise ValueError("start_ns must be strictly less than end_ns.")
        effective_limit = (
            settings.logs_stream_batch_limit if limit is None else limit
        )
        if effective_limit < 1 or effective_limit > settings.logs_max_limit:
            raise ValueError(
                f"limit must be between 1 and {settings.logs_max_limit}."
            )
        if logql is None:
            clean_route = validate_route(route)
            clean_level = validate_level(level)
            clean_status = validate_status(status)
            logql = build_logql(
                route=clean_route,
                level=clean_level,
                status=clean_status,
            )
        payload = await self.loki.query_range(
            logql,
            start=start_ns,
            end=end_ns,
            limit=effective_limit,
            direction="forward",
        )
        return parse_loki_streams(
            payload,
            direction="forward",
            limit=effective_limit,
        )

    async def close(self) -> None:
        """Signal shutdown and close the underlying Loki HTTP client."""
        self._shutdown_event.set()
        await self.loki.close()
