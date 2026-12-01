"""Backwards-compatible re-export shim for ``agent.runtime.guards.repeat_edit_guard``."""

from __future__ import annotations

import sys

from agent.runtime.guards import repeat_edit_guard as _impl
from agent.runtime.guards.repeat_edit_guard import (
    BATCH_REPLACE_TOOL_NAME,
    BULK_EDIT_MIN_ITEMS,
    CUMULATIVE_REWRITE_HINT_RATIO,
    EDIT_GUARD_ERROR_TYPES,
    EDIT_GUARD_ESCALATED_ERROR_TYPE,
    EDIT_REPEAT_LIMIT_ERROR_TYPE,
    EDIT_TOOL_NAME,
    EXISTING_HARD_BLOCK_AT,
    EXISTING_HINT_AT,
    EXISTING_MICRO_BLOCK_AT,
    EXISTING_MICRO_STREAK_MIN,
    MAX_CONSECUTIVE_GUARD_INTERCEPTS,
    MAX_PER_FILE_GUARD_INTERCEPTS,
    MICRO_EDIT_MAX_ITEMS,
    MICRO_EDIT_MAX_NET_DELTA,
    POST_WRITE_BLOCK_AT,
    POST_WRITE_BULK_ALLOWANCE,
    POST_WRITE_HINT_AT,
    READ_TOOL_NAME,
    READ_TOOL_NAMES,
    EditPlan,
    RepeatEditGuard,
    log_with_context,
)

__all__ = [
    "BATCH_REPLACE_TOOL_NAME",
    "BULK_EDIT_MIN_ITEMS",
    "CUMULATIVE_REWRITE_HINT_RATIO",
    "EDIT_GUARD_ERROR_TYPES",
    "EDIT_GUARD_ESCALATED_ERROR_TYPE",
    "EDIT_REPEAT_LIMIT_ERROR_TYPE",
    "EDIT_TOOL_NAME",
    "EXISTING_HARD_BLOCK_AT",
    "EXISTING_HINT_AT",
    "EXISTING_MICRO_BLOCK_AT",
    "EXISTING_MICRO_STREAK_MIN",
    "MAX_CONSECUTIVE_GUARD_INTERCEPTS",
    "MAX_PER_FILE_GUARD_INTERCEPTS",
    "MICRO_EDIT_MAX_ITEMS",
    "MICRO_EDIT_MAX_NET_DELTA",
    "POST_WRITE_BLOCK_AT",
    "POST_WRITE_BULK_ALLOWANCE",
    "POST_WRITE_HINT_AT",
    "READ_TOOL_NAME",
    "READ_TOOL_NAMES",
    "EditPlan",
    "RepeatEditGuard",
    "log_with_context",
]

sys.modules[__name__] = _impl
