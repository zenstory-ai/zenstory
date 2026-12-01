"""Backwards-compatible re-export shim for ``agent.runtime.guards.events``."""

from __future__ import annotations

import sys

from agent.runtime.guards import events as _impl
from agent.runtime.guards.events import (
    extract_tool_result_text,
    mcp_text_result,
    parse_json_object,
    parse_mcp_tool_payload,
    tool_error_text,
)

__all__ = [
    "extract_tool_result_text",
    "mcp_text_result",
    "parse_json_object",
    "parse_mcp_tool_payload",
    "tool_error_text",
]

sys.modules[__name__] = _impl
