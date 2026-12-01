"""Backwards-compatible re-export shim for ``agent.runtime.guards.repeat_read_guard``."""

from __future__ import annotations

import sys

from agent.runtime.guards import repeat_read_guard as _impl
from agent.runtime.guards.repeat_read_guard import (
    GUARD_ERROR_TYPES,
    MAX_BLOCKED_READS_PER_REQUEST,
    NO_PROGRESS_ERROR_TYPE,
    NO_PROGRESS_SHORT_CIRCUIT_ERROR_TYPE,
    NO_PROGRESS_STOP_REASON,
    NO_PROGRESS_USER_MESSAGE,
    READ_BLOCK_AT,
    READ_HINT_AT,
    READ_TOOL_NAME,
    READ_TOOL_NAMES,
    READ_WARN_AT,
    REPEATED_READ_ERROR_TYPE,
    SKILL_LOAD_TOOL_NAME,
    SKILL_READ_TOOL_NAMES,
    SKILL_RESOURCE_TOOL_NAME,
    WRITE_TOOL_NAMES,
    NoProgressTrip,
    ReadKey,
    ReadPlan,
    RepeatReadGuard,
)

__all__ = [
    "GUARD_ERROR_TYPES",
    "MAX_BLOCKED_READS_PER_REQUEST",
    "NO_PROGRESS_ERROR_TYPE",
    "NO_PROGRESS_SHORT_CIRCUIT_ERROR_TYPE",
    "NO_PROGRESS_STOP_REASON",
    "NO_PROGRESS_USER_MESSAGE",
    "READ_BLOCK_AT",
    "READ_HINT_AT",
    "READ_TOOL_NAME",
    "READ_TOOL_NAMES",
    "READ_WARN_AT",
    "REPEATED_READ_ERROR_TYPE",
    "SKILL_LOAD_TOOL_NAME",
    "SKILL_READ_TOOL_NAMES",
    "SKILL_RESOURCE_TOOL_NAME",
    "WRITE_TOOL_NAMES",
    "NoProgressTrip",
    "ReadKey",
    "ReadPlan",
    "RepeatReadGuard",
]

sys.modules[__name__] = _impl
