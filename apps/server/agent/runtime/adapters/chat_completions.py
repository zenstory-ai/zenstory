"""Chat Completions (``/v1/chat/completions``) streaming adapter for the native runtime.

Hard cost-guard invariant:
MUST call ``await client.chat.completions.create(..., stream=True, stream_options={"include_usage": True})``
— NEVER ``.stream()``. ``services/usage/model_call_guard.py`` wraps
``client.chat.completions.create``, ensuring every model call passes through
sanitization, ``AICostReservation``, ``max_retries=0``,
``notify_model_transport_start()`` (``provider_attempted=True``), and
``_BudgetedAsyncStream`` settlement.

Zero ``agents.*`` imports.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from agent.core.llm_providers import ModelProvider
from agent.runtime.stream_timeouts import STREAM_TEARDOWN_TIMEOUT_S, schedule_stream_teardown
from agent.runtime.types import (
    OUTPUT_CAP_RATIO,
    ModelTurnInput,
    ProviderIncompleteResponseError,
    ProviderStreamEvent,
    ReasoningDelta,
    RefusalDelta,
    ResponseDone,
    ResponseStarted,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallDone,
    ToolCallStart,
)
from agent.runtime.wire import ItemWireConverter
from config import agent_runtime
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)


@dataclass
class _ToolCallAcc:
    index: int
    call_id: str = ""
    name: str = ""
    arguments_parts: list[str] = field(default_factory=list)
    started_emitted: bool = False


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _nonempty_str(obj: Any, name: str) -> str:
    value = _field(obj, name)
    return value if isinstance(value, str) and value else ""


def _usage_output_tokens(usage: Any) -> int:
    if usage is None:
        return 0
    for key in ("completion_tokens", "output_tokens"):
        val = _field(usage, key)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    return 0


class ChatCompletionsStreamAdapter:
    """Thin pull-based SSE adapter over ``AsyncOpenAI.chat.completions.create(stream=True)``."""

    def build_request_kwargs(
        self,
        turn_input: ModelTurnInput,
        *,
        provider: ModelProvider,
    ) -> dict[str, Any]:
        """Build exact ``client.chat.completions.create`` kwargs matching ``OpenAIChatCompletionsModel``."""
        max_tokens = (
            turn_input.max_output_tokens
            if turn_input.max_output_tokens is not None
            else agent_runtime.AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS
        )
        messages = ItemWireConverter.to_chat_messages(
            turn_input.system_prompt,
            turn_input.items,
            replay_reasoning=True,
        )
        tools = ItemWireConverter.serialize_tools_chat(turn_input.tools)

        kwargs: dict[str, Any] = {
            "model": provider.model,
            "messages": messages,
            "temperature": turn_input.temperature,
            "top_p": turn_input.top_p,
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            kwargs["tools"] = tools
        effort = provider.reasoning_effort_for(turn_input.reasoning_effort)
        if effort:
            kwargs["reasoning_effort"] = effort
        # Strictly strip Responses-only parameters so failover never leaks them to DeepSeek.
        kwargs.pop("store", None)
        kwargs.pop("prompt_cache_key", None)
        return kwargs

    async def stream_turn(
        self,
        turn_input: ModelTurnInput,
        *,
        provider: ModelProvider,
        client: Any,
    ) -> AsyncIterator[ProviderStreamEvent]:
        kwargs = self.build_request_kwargs(turn_input, provider=provider)
        max_tokens = int(kwargs["max_tokens"])
        # Hard cost-guard rule: MUST use client.chat.completions.create(stream=True), NEVER .stream().
        raw_stream = await client.chat.completions.create(**kwargs)
        raw_aiter = raw_stream.__aiter__()

        started_emitted = False
        latest_usage: Any = None
        finish_reason: str | None = None
        reasoning_parts: list[str] = []
        text_parts: list[str] = []
        refusal_parts: list[str] = []
        tool_calls: dict[int, _ToolCallAcc] = {}
        warned_extra_choice = False
        exiting_via_generator_exit = False

        try:
            async for chunk in raw_aiter:
                if not started_emitted:
                    started_emitted = True
                    yield ResponseStarted()

                # Overwrite latest_usage on every chunk that carries usage (never double-count),
                # and never break early on finish_reason so trailing choices=[] usage arrives.
                chunk_usage = _field(chunk, "usage")
                if chunk_usage is not None:
                    latest_usage = chunk_usage

                choices = _field(chunk, "choices")
                if not isinstance(choices, list) or not choices:
                    continue

                choice = None
                for candidate in choices:
                    c_idx = _field(candidate, "index", 0)
                    if c_idx == 0 and choice is None:
                        choice = candidate
                    elif c_idx != 0 and not warned_extra_choice:
                        warned_extra_choice = True
                        log_with_context(
                            logger,
                            30,  # WARNING
                            "Chat Completions stream returned extra choice index; ignoring",
                            provider=provider.name,
                            choice_index=c_idx,
                        )
                if choice is None:
                    continue

                chunk_finish_reason = _nonempty_str(choice, "finish_reason")
                if chunk_finish_reason:
                    finish_reason = chunk_finish_reason

                delta = _field(choice, "delta")
                if delta is None:
                    continue

                reasoning_delta = _nonempty_str(delta, "reasoning_content") or _nonempty_str(
                    delta, "reasoning"
                )
                content_delta = _nonempty_str(delta, "content")
                refusal_delta = _nonempty_str(delta, "refusal")
                tc_deltas = _field(delta, "tool_calls")
                has_tc_deltas = isinstance(tc_deltas, list) and len(tc_deltas) > 0

                # Skip empty role/keepalive frames without emitting or resetting timers.
                if (
                    not reasoning_delta
                    and not content_delta
                    and not refusal_delta
                    and not has_tc_deltas
                ):
                    continue

                if reasoning_delta:
                    reasoning_parts.append(reasoning_delta)
                    yield ReasoningDelta(delta=reasoning_delta)

                if content_delta:
                    text_parts.append(content_delta)
                    yield TextDelta(delta=content_delta)

                if refusal_delta:
                    refusal_parts.append(refusal_delta)
                    yield RefusalDelta(delta=refusal_delta)

                if has_tc_deltas:
                    for tc in tc_deltas:
                        raw_idx = _field(tc, "index")
                        tc_index = raw_idx if isinstance(raw_idx, int) else 0
                        acc = tool_calls.get(tc_index)
                        if acc is None:
                            acc = _ToolCallAcc(index=tc_index)
                            tool_calls[tc_index] = acc

                        tc_id = _nonempty_str(tc, "id")
                        if tc_id and not acc.call_id:
                            acc.call_id = tc_id

                        fn = _field(tc, "function")
                        fn_name = _nonempty_str(fn, "name") if fn is not None else ""
                        fn_args = _nonempty_str(fn, "arguments") if fn is not None else ""

                        if fn_name:
                            acc.name += fn_name

                        if not acc.started_emitted and acc.name:
                            acc.started_emitted = True
                            yield ToolCallStart(
                                output_index=tc_index,
                                item_id="",
                                call_id=acc.call_id,
                                name=acc.name,
                            )

                        if fn_args:
                            acc.arguments_parts.append(fn_args)
                            yield ToolCallArgsDelta(
                                output_index=tc_index,
                                item_id="",
                                delta=fn_args,
                            )

            reasoning_text = "".join(reasoning_parts)
            text_content = "".join(text_parts)
            refusal_content = "".join(refusal_parts)
            ordered_tool_calls = [tool_calls[idx] for idx in sorted(tool_calls)]

            if (
                finish_reason == "content_filter"
                and not text_content
                and not refusal_content
                and not ordered_tool_calls
            ):
                raise ProviderIncompleteResponseError(
                    reason="content_filter",
                    provider=provider.name,
                )

            for acc in ordered_tool_calls:
                if not acc.started_emitted and acc.name:
                    acc.started_emitted = True
                    yield ToolCallStart(
                        output_index=acc.index,
                        item_id="",
                        call_id=acc.call_id,
                        name=acc.name,
                    )
                yield ToolCallDone(
                    output_index=acc.index,
                    item_id="",
                    call_id=acc.call_id,
                    name=acc.name,
                    arguments="".join(acc.arguments_parts),
                )

            output_items: list[dict[str, Any]] = []
            if reasoning_text:
                output_items.append(
                    {
                        "type": "reasoning",
                        "summary": [{"type": "summary_text", "text": reasoning_text}],
                    }
                )
            if text_content or refusal_content:
                msg_content: list[dict[str, Any]] = []
                if text_content:
                    msg_content.append(
                        {"type": "output_text", "text": text_content, "annotations": []}
                    )
                if refusal_content:
                    msg_content.append({"type": "refusal", "refusal": refusal_content})
                output_items.append(
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": msg_content,
                    }
                )
            for acc in ordered_tool_calls:
                output_items.append(
                    {
                        "type": "function_call",
                        "call_id": acc.call_id,
                        "name": acc.name,
                        "arguments": "".join(acc.arguments_parts),
                        "status": "completed",
                    }
                )

            if finish_reason == "length":
                output_capped = True
                stop_basis = "finish_reason_length"
            elif finish_reason is None:
                output_tokens = _usage_output_tokens(latest_usage)
                if max_tokens > 0 and output_tokens >= int(max_tokens * OUTPUT_CAP_RATIO):
                    output_capped = True
                    stop_basis = "usage_ratio_fallback"
                else:
                    output_capped = False
                    stop_basis = "completed"
            else:
                output_capped = False
                stop_basis = "completed"

            yield ResponseDone(
                output_items=output_items,
                usage=latest_usage,
                output_capped=output_capped,
                stop_basis=stop_basis,
            )
        except GeneratorExit:
            exiting_via_generator_exit = True
            raise
        finally:
            if exiting_via_generator_exit:
                schedule_settlement = getattr(raw_stream, "_schedule_cancelled_settlement", None)
                if callable(schedule_settlement):
                    schedule_settlement()
                schedule_stream_teardown(raw_aiter, raw_stream)
            else:
                aclose = getattr(raw_aiter, "aclose", None)
                if callable(aclose):
                    with contextlib.suppress(Exception):
                        res = aclose()
                        if inspect.isawaitable(res):
                            await asyncio.wait_for(res, timeout=STREAM_TEARDOWN_TIMEOUT_S)
                close = getattr(raw_stream, "close", None)
                if callable(close):
                    with contextlib.suppress(Exception):
                        res = close()
                        if inspect.isawaitable(res):
                            await asyncio.wait_for(res, timeout=STREAM_TEARDOWN_TIMEOUT_S)
