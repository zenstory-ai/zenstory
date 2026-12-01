"""Backwards-compatible re-export shim for ``agent.runtime.guards.reasoning_loop_guard``."""

from __future__ import annotations

import sys

from agent.runtime.guards import reasoning_loop_guard as _impl
from agent.runtime.guards.reasoning_loop_guard import (
    LOOP_DISTINCT,
    LOOP_WINDOW,
    RUN_ON_DISTINCT,
    RUN_ON_UNITS,
    UNIT_KEPT,
    UNIT_MOST,
    ReasoningLoopGuard,
    ReasoningLoopTrip,
    UnitRun,
    has_word_or_emoji,
    run_on_words,
    unit_key,
)

__all__ = [
    "LOOP_DISTINCT",
    "LOOP_WINDOW",
    "RUN_ON_DISTINCT",
    "RUN_ON_UNITS",
    "UNIT_KEPT",
    "UNIT_MOST",
    "ReasoningLoopGuard",
    "ReasoningLoopTrip",
    "UnitRun",
    "has_word_or_emoji",
    "run_on_words",
    "unit_key",
]

sys.modules[__name__] = _impl
