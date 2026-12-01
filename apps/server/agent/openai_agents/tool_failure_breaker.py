"""Backwards-compatible re-export shim for ``agent.runtime.guards.tool_failure_breaker``."""

from __future__ import annotations

import sys

from agent.runtime.guards import tool_failure_breaker as _impl
from agent.runtime.guards.tool_failure_breaker import (
    MAX_IDENTICAL_TOOL_FAILURES,
    MAX_LIFETIME_TOOL_FAILURES_MULTIPLIER,
    MAX_TOOL_FAILURES_PER_REQUEST,
    SOFT_STOP_REASON_PROJECT_FIELD_TOO_LONG,
    TRIP_REASON_IDENTICAL,
    TRIP_REASON_RECOVERY,
    TRIP_REASON_TOTAL,
    ToolFailureBreaker,
    ToolFailureSoftStop,
    ToolFailureTrip,
)
from agent.runtime.guards.tool_failure_breaker import (
    _parse_error_payload as _parse_error_payload,
)
from agent.runtime.guards.tool_failure_breaker import (
    _with_recovery_hint as _with_recovery_hint,
)

__all__ = [
    "MAX_IDENTICAL_TOOL_FAILURES",
    "MAX_LIFETIME_TOOL_FAILURES_MULTIPLIER",
    "MAX_TOOL_FAILURES_PER_REQUEST",
    "SOFT_STOP_REASON_PROJECT_FIELD_TOO_LONG",
    "TRIP_REASON_IDENTICAL",
    "TRIP_REASON_RECOVERY",
    "TRIP_REASON_TOTAL",
    "ToolFailureBreaker",
    "ToolFailureSoftStop",
    "ToolFailureTrip",
]

sys.modules[__name__] = _impl
