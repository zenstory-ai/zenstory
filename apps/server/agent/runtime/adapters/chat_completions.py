"""Chat Completions (``/v1/chat/completions``) streaming adapter for the native runtime.

Hard cost-guard invariant: MUST call
``await client.chat.completions.create(..., stream=True, stream_options={"include_usage": True})``
— NEVER ``.stream()`` — so ``services/usage/model_call_guard.py`` wraps every call.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import openai

from agent.core.llm_providers import ModelProvider
from agent.runtime.adapters import (
    build_assistant_message_item,
    build_function_call_item,
    close_adapter_stream,
    nonempty_str,
    resolve_max_output_tokens,
    teardown_cancelled_adapter_stream,
)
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
    get_field,
    usage_output_tokens,
)
from agent.runtime.wire import ItemWireConverter
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)


@dataclass
class _ToolCallAcc:
    index: int
    call_id: str = ""
    name: str = ""
    arguments_parts: list[str] = field(default_factory=list)
    started_emitted: bool = False


def _chat_url(provider: ModelProvider) -> str:
    return (
        f"{provider.base_url.rstrip('/')}/chat/completions"
        if provider.base_url
        else "https://chat.local/v1/chat/completions"
    )


def _build_insufficient_resource_error(provider: ModelProvider) -> openai.APIError:
    """Convert DeepSeek ``finish_reason='insufficient_system_resource'`` to an in-stream ``APIError``."""
    code = "insufficient_system_resource"
    message = f"Chat Completions stream failed ({code}): provider={provider.name}"
    exc = openai.APIError(
        message=message,
        request=httpx.Request("POST", _chat_url(provider)),
        body={"error": {"code": code, "message": message}},
    )
    exc.code = code
    return exc


class ChatCompletionsStreamAdapter:
    """Thin pull-based SSE adapter over ``AsyncOpenAI.chat.completions.create(stream=True)``."""

    def build_request_kwargs(
        self,
        turn_input: ModelTurnInput,
        *,
        provider: ModelProvider,
    ) -> dict[str, Any]:
        # Intentionally omit Responses-only keys (store, prompt_cache_key) for DeepSeek compatibility.
        kwargs: dict[str, Any] = {
            "model": provider.model,
            "messages": ItemWireConverter.to_chat_messages(
                turn_input.system_prompt,
                turn_input.items,
                replay_reasoning=True,
            ),
            "temperature": turn_input.temperature,
            "top_p": turn_input.top_p,
            "max_tokens": resolve_max_output_tokens(turn_input),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools := ItemWireConverter.serialize_tools_chat(turn_input.tools):
            kwargs["tools"] = tools
        if effort := provider.reasoning_effort_for(turn_input.reasoning_effort):
            kwargs["reasoning_effort"] = effort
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
        exiting_via_cancel = False

        try:
            async for chunk in raw_aiter:
                if not started_emitted:
                    started_emitted = True
                    yield ResponseStarted()

                # Overwrite latest_usage (never double-count) and keep reading after finish_reason
                # so trailing choices=[] usage frames still arrive.
                if (chunk_usage := get_field(chunk, "usage")) is not None:
                    latest_usage = chunk_usage

                choices = get_field(chunk, "choices")
                if not isinstance(choices, list) or not choices:
                    continue

                choice = None
                for candidate in choices:
                    c_idx = get_field(candidate, "index", 0)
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

                if chunk_finish_reason := nonempty_str(choice, "finish_reason"):
                    finish_reason = chunk_finish_reason

                delta = get_field(choice, "delta")
                if delta is None:
                    continue

                reasoning_delta = nonempty_str(delta, "reasoning_content") or nonempty_str(delta, "reasoning")
                content_delta = nonempty_str(delta, "content")
                refusal_delta = nonempty_str(delta, "refusal")
                tc_deltas = get_field(delta, "tool_calls")
                has_tc_deltas = isinstance(tc_deltas, list) and bool(tc_deltas)

                # Skip empty role/keepalive frames without emitting or resetting idle timers.
                if not (reasoning_delta or content_delta or refusal_delta or has_tc_deltas):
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
                        raw_idx = get_field(tc, "index")
                        tc_index = raw_idx if isinstance(raw_idx, int) else 0
                        acc = tool_calls.setdefault(tc_index, _ToolCallAcc(index=tc_index))

                        if (tc_id := nonempty_str(tc, "id")) and not acc.call_id:
                            acc.call_id = tc_id

                        fn = get_field(tc, "function")
                        if fn is not None:
                            if fn_name := nonempty_str(fn, "name"):
                                acc.name += fn_name
                            if not acc.started_emitted and acc.name:
                                acc.started_emitted = True
                                yield ToolCallStart(
                                    output_index=tc_index,
                                    item_id="",
                                    call_id=acc.call_id,
                                    name=acc.name,
                                )
                            if fn_args := nonempty_str(fn, "arguments"):
                                acc.arguments_parts.append(fn_args)
                                yield ToolCallArgsDelta(output_index=tc_index, item_id="", delta=fn_args)

            reasoning_text = "".join(reasoning_parts)
            text_content = "".join(text_parts)
            refusal_content = "".join(refusal_parts)
            ordered_tool_calls = [tool_calls[idx] for idx in sorted(tool_calls)]

            if finish_reason == "insufficient_system_resource":
                raise _build_insufficient_resource_error(provider)

            if (
                finish_reason is None
                and latest_usage is None
                and not reasoning_parts
                and not text_parts
                and not refusal_parts
                and not tool_calls
            ):
                raise openai.APIConnectionError(
                    message=(
                        f"Chat Completions stream ended unexpectedly with no output "
                        f"(provider={provider.name})"
                    ),
                    request=httpx.Request("POST", _chat_url(provider)),
                )

            if finish_reason == "content_filter" and not (
                text_content or refusal_content or ordered_tool_calls
            ):
                raise ProviderIncompleteResponseError(reason="content_filter", provider=provider.name)

            for idx, acc in enumerate(ordered_tool_calls):
                if not acc.call_id:
                    acc.call_id = f"call_{idx}"
                if not acc.started_emitted and acc.name:
                    acc.started_emitted = True
                    yield ToolCallStart(
                        output_index=acc.index, item_id="", call_id=acc.call_id, name=acc.name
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
                    {"type": "reasoning", "summary": [{"type": "summary_text", "text": reasoning_text}]}
                )
            if text_content or refusal_content:
                msg_content: list[dict[str, Any]] = []
                if text_content:
                    msg_content.append({"type": "output_text", "text": text_content, "annotations": []})
                if refusal_content:
                    msg_content.append({"type": "refusal", "refusal": refusal_content})
                output_items.append(build_assistant_message_item(msg_content))
            for acc in ordered_tool_calls:
                output_items.append(
                    build_function_call_item(acc.call_id, acc.name, "".join(acc.arguments_parts))
                )

            if finish_reason == "length":
                output_capped, stop_basis = True, "finish_reason_length"
            elif (
                finish_reason is None
                and max_tokens > 0
                and usage_output_tokens(latest_usage) >= int(max_tokens * OUTPUT_CAP_RATIO)
            ):
                output_capped, stop_basis = True, "usage_ratio_fallback"
            elif finish_reason == "content_filter":
                output_capped, stop_basis = False, "content_filter"
            elif finish_reason is None:
                output_capped, stop_basis = False, "incomplete_eof"
            else:
                output_capped, stop_basis = False, "completed"

            yield ResponseDone(
                output_items=output_items,
                usage=latest_usage,
                output_capped=output_capped,
                stop_basis=stop_basis,
            )
        except (GeneratorExit, asyncio.CancelledError):
            exiting_via_cancel = True
            raise
        finally:
            if exiting_via_cancel:
                teardown_cancelled_adapter_stream(raw_aiter, raw_stream)
            else:
                await close_adapter_stream(raw_aiter, raw_stream)
