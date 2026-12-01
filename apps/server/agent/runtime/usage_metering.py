"""Per-turn usage metering, timing, and post-call ``<file>`` state hooks for the native runtime.

Replaces the legacy SDK run hooks with explicit functions invoked in
Hook 3 (Post-Call / Pre-Tool) of ``run_native_streaming_agent``.

Zero external agent-SDK imports.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

from agent.core.run_meter import AgentRunMeter, TimingOutcome
from agent.core.stream_processor import StreamProcessor, extract_reply_prebody
from agent.runtime.failover_client import log_thinking_before_answer
from agent.tools.tool_context import AgentRequestContext
from models.llm_usage import LLM_USAGE_SOURCE_AGENT
from services.usage.llm_usage_service import (
    CallTiming,
    LLMUsageAttribution,
    schedule_llm_usage_record,
)
from utils.logger import get_logger
from utils.request_context import get_agent_run_id

logger = get_logger(__name__)


def _field(source: Any, name: str, default: Any = None) -> Any:
    if source is None:
        return default
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _int_field(source: Any, name: str) -> int | None:
    value = _field(source, name)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _extract_prompt_tokens(usage: Any) -> int | None:
    """Read prompt/input token count from either Chat Completions or Responses usage."""
    value = _int_field(usage, "prompt_tokens")
    if value is None:
        value = _int_field(usage, "input_tokens")
    return value


def _extract_output_tokens(usage: Any) -> int | None:
    """Read completion/output token count from either Chat Completions or Responses usage."""
    value = _int_field(usage, "completion_tokens")
    if value is None:
        value = _int_field(usage, "output_tokens")
    return value


def _extract_reasoning_tokens(usage: Any) -> int | None:
    """Read reasoning token count from either Responses or Chat Completions usage details."""
    output_details = _field(usage, "output_tokens_details")
    value = _int_field(output_details, "reasoning_tokens")
    if value is None:
        completion_details = _field(usage, "completion_tokens_details")
        value = _int_field(completion_details, "reasoning_tokens")
    return value


class ModelCallTimer:
    """Track an in-flight model call stage duration with idempotent completion."""

    def __init__(self, run_meter: AgentRunMeter | None = None) -> None:
        self._run_meter = run_meter
        self._started_at: float | None = None

    def start(self) -> None:
        self._started_at = time.monotonic()

    def finish(self, outcome: TimingOutcome) -> None:
        """Close an unfinished model call stage without inventing usage."""
        if self._started_at is not None:
            if self._run_meter is not None:
                self._run_meter.record_stage(
                    "model",
                    (time.monotonic() - self._started_at) * 1000,
                    outcome=outcome,
                )
            self._started_at = None


def agent_usage_attribution(
    request_context: AgentRequestContext | None = None,
) -> LLMUsageAttribution:
    """The current request's user/project/run id (read at run start)."""
    return LLMUsageAttribution(
        user_id=request_context.user_id if request_context is not None else None,
        source=LLM_USAGE_SOURCE_AGENT,
        project_id=request_context.project_id if request_context is not None else None,
        correlation_id=get_agent_run_id(),
    )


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

    prompt_tokens = _extract_prompt_tokens(usage)
    if run_meter is not None and prompt_tokens is not None and prompt_tokens > 0:
        run_meter.last_prompt_tokens = prompt_tokens

    # Observation only: never let logging failures abort a run.
    if thinking_before_answer is not None:
        try:
            reasoning_tokens = _extract_reasoning_tokens(usage)
            output_tokens = _extract_output_tokens(usage)
            log_thinking_before_answer(
                model,
                outcome="completed",
                thinking_chars=thinking_before_answer[0],
                first_answer_ms=thinking_before_answer[1],
                duration_ms=getattr(timing, "duration_ms", None),
                reasoning_tokens=reasoning_tokens,
                output_tokens=output_tokens,
                key_slot=key_slot if isinstance(key_slot, str) else None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Thinking observation after model call failed: {exc}")


def _response_message_text(output_items: Sequence[Any] | None) -> str:
    """拼出本次模型调用回复正文（message 的 output_text），不含 reasoning。"""
    parts: list[str] = []
    for item in output_items or ():
        if _field(item, "type") != "message":
            continue
        content = _field(item, "content")
        if isinstance(content, str):
            parts.append(content)
            continue
        for part in content or ():
            if _field(part, "type") == "output_text":
                text = _field(part, "text", "")
                if isinstance(text, str):
                    parts.append(text)
    return "".join(parts)


def _reply_has_closed_file_block(text: str) -> bool:
    """本条回复里是否有一个闭合且非空的 <file>…</file> 正文块。

    用一个全新的 StreamProcessor 把整段回复一次性 process_content，判定口径与
    StreamAdapter 捕获正文一致（代码块 / 行内代码里的 <file> 是字面量）。只认
    真实的 </file> 收尾：绝不调用 finalize_on_stream_end，它会把未闭合的块自动
    补全，误判为已写完。
    """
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
    """Update pre-tool ``<file>`` body tracking in Hook 3 (Pre-Tool).

    - Always runs ``offer_reply_prebody()`` before tools so write-then-create replies
      (``<file>body</file> + create_file`` when no file is pending) bind cleanly.
    - Keeps idempotent ``mark_latest_pending_body_streamed()`` as a safety layer when
      ``StreamAdapter`` has not yet cleared the pending entry (e.g. direct runner tests,
      ``process_file_markers=False``, or tail-buffered ``</file>``).
    - Never raises into the run loop.
    """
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
