"""Logs API endpoints — search/history and real-time SSE tailing."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.core.config import settings
from app.services.logs_service import (
    LogsResponse,
    LogsService,
    build_logql,
    parse_cursor_ns,
    validate_level,
    validate_route,
    validate_status,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["logs"])
_default_service = LogsService()

_NS_PER_SECOND = 1_000_000_000
_MAX_STREAM_LOOKBACK_NS = 24 * 3600 * _NS_PER_SECOND
_MAX_STREAM_FUTURE_SKEW_NS = 60 * _NS_PER_SECOND
_MAX_IDLE_LOOKBACK_NS = 300 * _NS_PER_SECOND


def _get_service(request: Request) -> LogsService:
    service = getattr(request.app.state, "logs_service", None)
    return service if service is not None else _default_service


def _format_sse(
    event: str,
    data: dict[str, object],
    event_id: str | None = None,
) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/logs", response_model=LogsResponse)
async def get_logs(
    request: Request,
    route: str | None = Query(
        default=None,
        description="Optional route filter (letters, digits, '-', '_' only)",
    ),
    level: str | None = Query(
        default=None,
        description="Optional log level (TRACE, DEBUG, INFO, WARN, ERROR, FATAL)",
    ),
    status: str | None = Query(
        default=None,
        description="Optional HTTP status code (e.g. 500) or class (e.g. 5xx)",
    ),
    limit: int = Query(
        default=settings.logs_default_limit,
        ge=1,
        le=settings.logs_max_limit,
        description="Maximum number of log lines to return",
    ),
    window: str | None = Query(
        default=None,
        description="Look-back window when start is omitted (e.g. 15m, 1h)",
    ),
    start: str | None = Query(
        default=None,
        description="Explicit UTC/ISO-8601 start timestamp",
    ),
    end: str | None = Query(
        default=None,
        description="Explicit UTC/ISO-8601 end timestamp (defaults to now)",
    ),
    direction: Literal["backward", "forward"] = Query(
        default="backward",
        description="Sort direction: 'backward' (newest first) or 'forward'",
    ),
) -> LogsResponse:
    """Query gateway logs from Loki with optional route, level, and status filters."""
    service = _get_service(request)
    try:
        return await service.search_logs(
            route=route,
            level=level,
            status=status,
            limit=limit,
            window=window,
            start=start,
            end=end,
            direction=direction,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/logs/stream")
async def stream_logs(
    request: Request,
    route: str | None = Query(default=None),
    level: str | None = Query(default=None),
    status: str | None = Query(default=None),
    since: str | None = Query(
        default=None,
        description="Optional start cursor (nanosecond epoch or ISO-8601 timestamp)",
    ),
) -> StreamingResponse:
    """Stream live gateway logs over SSE by polling Loki every 2s."""
    try:
        clean_route = validate_route(route)
        clean_level = validate_level(level)
        clean_status = validate_status(status)

        now_ns = time.time_ns()
        clean_since = since.strip() if since is not None else ""
        last_event_id = (request.headers.get("last-event-id") or "").strip()

        if last_event_id:
            cursor_ns = parse_cursor_ns(last_event_id, exclusive=True)
            if cursor_ns > (now_ns + _MAX_STREAM_FUTURE_SKEW_NS):
                raise ValueError("Last-Event-ID cursor cannot be more than 60s in the future.")
            if (now_ns - cursor_ns) > _MAX_STREAM_LOOKBACK_NS:
                cursor_ns = now_ns - _MAX_STREAM_LOOKBACK_NS
        elif clean_since:
            cursor_ns = parse_cursor_ns(clean_since, exclusive=False)
            if (now_ns - cursor_ns) > _MAX_STREAM_LOOKBACK_NS:
                raise ValueError("since cursor cannot be older than 24h.")
            if cursor_ns > (now_ns + _MAX_STREAM_FUTURE_SKEW_NS):
                raise ValueError("since cursor cannot be more than 60s in the future.")
        else:
            cursor_ns = (
                now_ns - settings.logs_stream_initial_lookback_seconds * _NS_PER_SECOND
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    service = _get_service(request)
    logql = build_logql(
        route=clean_route,
        level=clean_level,
        status=clean_status,
    )
    poll_interval = settings.logs_stream_poll_interval_seconds
    keepalive_seconds = settings.logs_stream_keepalive_seconds
    batch_limit = settings.logs_stream_batch_limit

    async def _generator() -> AsyncIterator[str]:
        nonlocal cursor_ns
        last_activity = time.monotonic()
        loki_errored = False
        seen_at_ts: tuple[int, Counter[str]] | None = None

        yield _format_sse(
            "connected",
            {
                "route": clean_route,
                "level": clean_level,
                "status": clean_status,
                "poll_interval_seconds": poll_interval,
            },
        )

        while not service.shutdown_event.is_set() and not await request.is_disconnected():
            poll_now_ns = time.time_ns()
            draining = False
            if cursor_ns < poll_now_ns:
                try:
                    entries = await service.fetch_since(
                        start_ns=cursor_ns,
                        end_ns=poll_now_ns,
                        limit=batch_limit,
                        logql=logql,
                    )
                    if service.shutdown_event.is_set() or await request.is_disconnected():
                        return

                    if loki_errored:
                        loki_errored = False
                        yield _format_sse("status", {"status": "ok"})
                        last_activity = time.monotonic()

                    if entries:
                        remaining_seen: Counter[str] | None = None
                        seen_ts: int | None = None
                        if seen_at_ts is not None:
                            seen_ts, counts = seen_at_ts
                            remaining_seen = counts.copy()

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
                            yield _format_sse(
                                "log",
                                entry.model_dump(mode="json"),
                                event_id=entry.timestamp_ns,
                            )
                            emitted_any = True

                        first_ts = int(entries[0].timestamp_ns)
                        last_ts = int(entries[-1].timestamp_ns)
                        if len(entries) == batch_limit and first_ts != last_ts:
                            cursor_ns = last_ts
                            seen_at_ts = (
                                last_ts,
                                Counter(
                                    e.raw
                                    for e in entries
                                    if int(e.timestamp_ns) == last_ts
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
                    if service.shutdown_event.is_set():
                        return
                    logger.warning("Loki log stream poll failed: %s", exc)
                    if not loki_errored:
                        loki_errored = True
                        yield _format_sse(
                            "status",
                            {"status": "error", "message": f"Loki query failed: {exc}"},
                        )
                        last_activity = time.monotonic()

            if (time.monotonic() - last_activity) >= keepalive_seconds:
                yield ": keepalive\n\n"
                last_activity = time.monotonic()

            if draining:
                await asyncio.sleep(0)
                continue

            remaining = poll_interval
            while remaining > 0:
                if service.shutdown_event.is_set() or await request.is_disconnected():
                    return
                step = min(0.5, remaining)
                try:
                    await asyncio.wait_for(service.shutdown_event.wait(), timeout=step)
                    return
                except TimeoutError:
                    pass
                remaining -= step

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
