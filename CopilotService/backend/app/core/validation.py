"""Shared validation and scalar parsing helpers for telemetry services."""

from __future__ import annotations

import math
import re
from typing import Any

_ROUTE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_WINDOW_RE = re.compile(r"^(\d+)(s|m|h)$")
_MAX_WINDOW_SECONDS = 24 * 3600
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600}


def validate_route(route: str | None) -> str | None:
    """Validate and normalize an optional route filter."""
    clean = route.strip() if route else ""
    if not clean:
        return None
    if not _ROUTE_RE.fullmatch(clean):
        raise ValueError(
            f"Invalid route '{clean}'. Use only letters, digits, '-' and '_'."
        )
    return clean


def parse_window(window: str) -> int:
    """Parse a positive integer window string (s/m/h, max 24h) into seconds."""
    match = _WINDOW_RE.match(window.strip())
    if not match:
        raise ValueError(
            f"Invalid window '{window}'. Use a positive integer with s/m/h, "
            "max 24h (e.g. 5m, 1h, 24h)."
        )
    value = int(match.group(1))
    unit = match.group(2)
    if value <= 0:
        raise ValueError("window must be positive")
    seconds = value * _UNIT_SECONDS[unit]
    if seconds > _MAX_WINDOW_SECONDS:
        raise ValueError(f"window {window} exceeds 24h maximum")
    return seconds


def to_float(raw: Any) -> float | None:
    """Convert raw value to a finite float, or None (rejecting bools)."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def to_int(raw: Any) -> int | None:
    """Convert raw value to an int, or None (rejecting bools)."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None
