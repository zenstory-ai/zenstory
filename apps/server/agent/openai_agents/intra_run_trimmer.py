"""Backwards-compatible re-export shim for ``agent.runtime.guards.intra_run_trimmer``."""

from __future__ import annotations

import sys

from agent.runtime.guards import intra_run_trimmer as _impl
from agent.runtime.guards.intra_run_trimmer import (
    COMPACTION_REASON,
    DEFAULT_MAX_INPUT_CHARS,
    DEFAULT_MIN_COMPACT_CHARS,
    DEFAULT_PREVIEW_CHARS,
    DEFAULT_TARGET_RATIO,
    DEFAULT_TRIMMABLE_TOOLS,
    DEFAULT_WRITE_TOOLS,
    MAX_TRACE_VALUES,
    READ_COMPACTION_NOTE,
    SKILL_LOAD_COMPACTION_NOTE,
    SKILL_RESOURCE_COMPACTION_NOTE,
    SKILL_TRIMMABLE_TOOLS,
    WRITE_ARGUMENTS_COMPACTION_NOTE,
    WRITE_RECEIPT_COMPACTION_NOTE,
    IntraRunToolOutputTrimmer,
)

__all__ = [
    "COMPACTION_REASON",
    "DEFAULT_MAX_INPUT_CHARS",
    "DEFAULT_MIN_COMPACT_CHARS",
    "DEFAULT_PREVIEW_CHARS",
    "DEFAULT_TARGET_RATIO",
    "DEFAULT_TRIMMABLE_TOOLS",
    "DEFAULT_WRITE_TOOLS",
    "MAX_TRACE_VALUES",
    "READ_COMPACTION_NOTE",
    "SKILL_LOAD_COMPACTION_NOTE",
    "SKILL_RESOURCE_COMPACTION_NOTE",
    "SKILL_TRIMMABLE_TOOLS",
    "WRITE_ARGUMENTS_COMPACTION_NOTE",
    "WRITE_RECEIPT_COMPACTION_NOTE",
    "IntraRunToolOutputTrimmer",
]

sys.modules[__name__] = _impl
