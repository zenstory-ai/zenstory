"""Per-turn usage metering, timing, and Hook 3 post-call ``<file>`` state probe."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from agent.core.run_meter import AgentRunMeter, TimingOutcome
from agent.core.stream_processor import StreamProcessor, extract_reply_prebody
from agent.core.usage import agent_usage_attribution
from agent.runtime.failover_client import log_thinking_before_answer
from agent.runtime.types import get_field
from agent.tools.tool_context import AgentRequestContext
from services.usage.llm_usage_service import (
    CallTiming,
    LLMUsageAttribution,
    schedule_llm_usage_record,
)
from utils.logger import get_logger

logger = get_logger(__name__)


def _int_field(source: Any, name: str) -> int | None:
    value = get_field(source, name)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _first_int_field(source: Any, *names: str) -> int | None:
    for name in names:
        if (val := _int_field(source, name)) is not None:
            return val
    return None


def _extract_reasoning_tokens(usage: Any) -> int | None:
    for details_key in ("output_tokens_details", "completion_tokens_details"):
        if (val := _int_field(get_field(usage, details_key), "reasoning_tokens")) is not None:
            return val
    return None


class ModelCallTimer:
    """Track an in-flight model call stage duration with idempotent completion."""

    def __init__(self, run_meter: AgentRunMeter | None = None) -> None:
        self._run_meter = run_meter
        self._started_at: float | None = None

    def start(self) -> None:
        self._started_at = time.monotonic()

    def finish(self, outcome: TimingOutcome) -> None:
        if self._started_at is not None:
            if self._run_meter is not None:
                self._run_meter.record_stage(
                    "model",
                    (time.monotonic() - self._started_at) * 1000,
                    outcome=outcome,
                )
            self._started_at = None


def record_turn_usage(
    attribution: LLMUsageAttribution,
    *,
    model: str,
    usage: Any,
    timing: CallTiming | None = None,
    run_meter: AgentRunMeter | None = None,
    thinking_before_answer: tuple[int, int | None] | None = None,
    key_slot: str | None = None,
) -> None:
    """Write one ``llm_usage_event`` row, update ``run_meter.last_prompt_tokens``, and log thinking stats."""
    schedule_llm_usage_record(attribution, model=model, usage=usage, timing=timing)

    prompt_tokens = _first_int_field(usage, "prompt_tokens", "input_tokens")
    if run_meter is not None and prompt_tokens is not None and prompt_tokens > 0:
        run_meter.last_prompt_tokens = prompt_tokens

    # Observation only: never let logging failures abort a run.
    if thinking_before_answer is not None:
        try:
            log_thinking_before_answer(
                model,
                outcome="completed",
                thinking_chars=thinking_before_answer[0],
                first_answer_ms=thinking_before_answer[1],
                duration_ms=getattr(timing, "duration_ms", None),
                reasoning_tokens=_extract_reasoning_tokens(usage),
                output_tokens=_first_int_field(usage, "completion_tokens", "output_tokens"),
                key_slot=key_slot if isinstance(key_slot, str) else None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Thinking observation after model call failed: {exc}")


def _response_message_text(output_items: Sequence[Any] | None) -> str:
    """Concatenate assistant message ``output_text`` segments (excluding reasoning)."""
    parts: list[str] = []
    for item in output_items or ():
        if get_field(item, "type") != "message":
            continue
        content = get_field(item, "content")
        if isinstance(content, str):
            parts.append(content)
            continue
        for part in content or ():
            if get_field(part, "type") == "output_text" and isinstance(
                text := get_field(part, "text", ""), str
            ):
                parts.append(text)
    return "".join(parts)


def _reply_has_closed_file_block(text: str) -> bool:
    """Whether ``text`` contains a real closed non-empty ``<file>...</file>`` block (never auto-completed)."""
    if not text:
        return False
    processor = StreamProcessor()
    processor.start_file_write("on-llm-end-probe")
    result = processor.process_content(text)
    return result.file_complete and not result.auto_completed and bool(result.final_content.strip())


def handle_post_call_file_state(
    req_ctx: AgentRequestContext | None,
    output_items: Sequence[Any] | None,
) -> None:
    """Update pre-tool ``<file>`` body tracking in Hook 3 (never raises into the run loop)."""
    if req_ctx is None:
        return
    try:
        text = _response_message_text(output_items)
        offered = extract_reply_prebody(text) is not None and req_ctx.offer_reply_prebody()
        if not offered and req_ctx.has_pending_empty_file() and _reply_has_closed_file_block(text):
            req_ctx.mark_latest_pending_body_streamed()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Pending file body check after model call failed: {exc}")


__all__ = [
    "ModelCallTimer",
    "_reply_has_closed_file_block",
    "_response_message_text",
    "agent_usage_attribution",
    "handle_post_call_file_state",
    "record_turn_usage",
]
