"""Responses API (``/v1/responses``) streaming adapter for the native runtime.

Hard cost-guard invariant: MUST call ``await client.responses.create(..., stream=True)`` —
NEVER ``client.responses.stream()`` — so ``services/usage/model_call_guard.py`` wraps every call.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import openai

from agent.core import llm_providers
from agent.core.llm_providers import ModelProvider
from agent.runtime.adapters import (
    build_assistant_message_item,
    build_function_call_item,
    clean_str,
    close_adapter_stream,
    drain_after_terminal,
    resolve_max_output_tokens,
    teardown_cancelled_adapter_stream,
)
from agent.runtime.types import (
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
)
from agent.runtime.wire import FAKE_RESPONSES_ID, ItemWireConverter

_DUMP_FALLBACK_KEYS = (
    "id",
    "type",
    "role",
    "status",
    "content",
    "summary",
    "encrypted_content",
    "call_id",
    "name",
    "arguments",
)

_DELTA_EVENT_CLS: dict[str, type[ReasoningDelta | TextDelta | RefusalDelta]] = {
    "response.reasoning_text.delta": ReasoningDelta,
    "response.reasoning_summary_text.delta": ReasoningDelta,
    "response.output_text.delta": TextDelta,
    "response.refusal.delta": RefusalDelta,
}


@dataclass
class _TrackedToolCall:
    output_index: int
    item_id: str = ""
    call_id: str = ""
    name: str = ""
    arguments_parts: list[str] = field(default_factory=list)
    done_emitted: bool = False


def _real_item_id(value: Any) -> str:
    cleaned = clean_str(value)
    return "" if not cleaned or cleaned == FAKE_RESPONSES_ID else cleaned


def _int_index(event: Any) -> int:
    raw = get_field(event, "output_index", 0)
    return raw if isinstance(raw, int) else 0


def _responses_url(provider: ModelProvider) -> str:
    return (
        f"{provider.base_url.rstrip('/')}/responses"
        if provider.base_url
        else "https://responses.local/v1/responses"
    )


def _build_stream_api_error(event: Any, provider: ModelProvider) -> openai.APIError:
    """Convert ``response.failed`` / ``error`` to an in-stream ``openai.APIError`` (``status_code=None``)."""
    resp = get_field(event, "response")
    err = get_field(resp, "error") if resp is not None else None
    if err is None:
        err = get_field(event, "error")

    code = clean_str(get_field(err, "code")) or clean_str(get_field(event, "code"))
    message = clean_str(get_field(err, "message")) or clean_str(get_field(event, "message"))
    err_payload = {k: v for k, v in (("code", code), ("message", message)) if v is not None}

    exc = openai.APIError(
        message=f"Responses stream failed ({code or 'unknown'}): {message or 'upstream error'}",
        request=httpx.Request("POST", _responses_url(provider)),
        body={"error": err_payload} if err_payload else None,
    )
    if code is not None:
        exc.code = code
    return exc


def _dump_output_item(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return dict(item)
    if hasattr(item, "model_dump") and callable(item.model_dump):
        return dict(item.model_dump(exclude_unset=True))
    return {
        k: val for k in _DUMP_FALLBACK_KEYS if (val := getattr(item, k, None)) is not None
    }


def _canonicalize_output_item(raw_item: Any) -> dict[str, Any]:
    dumped = _dump_output_item(raw_item)
    item_type = dumped.get("type")
    real_id = _real_item_id(dumped.get("id"))

    if item_type == "message" and dumped.get("role") == "assistant":
        raw_content = dumped.get("content")
        canonical_content: list[dict[str, Any]] = []
        if isinstance(raw_content, list):
            for part in raw_content:
                part_dict = _dump_output_item(part)
                ptype = part_dict.get("type")
                if ptype == "output_text":
                    annotations = part_dict.get("annotations")
                    canonical_content.append(
                        {
                            "type": "output_text",
                            "text": str(part_dict.get("text") or ""),
                            "annotations": list(annotations) if isinstance(annotations, list) else [],
                        }
                    )
                elif ptype == "refusal":
                    canonical_content.append(
                        {"type": "refusal", "refusal": str(part_dict.get("refusal") or "")}
                    )
                else:
                    canonical_content.append(part_dict)
        elif isinstance(raw_content, str):
            canonical_content.append({"type": "output_text", "text": raw_content, "annotations": []})
        return build_assistant_message_item(canonical_content, item_id=real_id)

    if item_type == "function_call":
        return build_function_call_item(
            str(dumped.get("call_id") or ""),
            str(dumped.get("name") or ""),
            str(dumped.get("arguments") or ""),
            item_id=real_id,
            status=str(dumped.get("status") or "completed"),
        )

    # Reasoning and other Responses items: preserve opaque encrypted_content verbatim; strip fake IDs.
    if "id" in dumped and not real_id:
        dumped.pop("id", None)
    return dumped


def _flush_pending_tool_calls(tracked_calls: dict[int, _TrackedToolCall]) -> list[ToolCallDone]:
    events: list[ToolCallDone] = []
    for tc in tracked_calls.values():
        if not tc.done_emitted:
            tc.done_emitted = True
            events.append(
                ToolCallDone(
                    output_index=tc.output_index,
                    item_id=tc.item_id,
                    call_id=tc.call_id,
                    name=tc.name,
                    arguments="".join(tc.arguments_parts),
                )
            )
    return events


class ResponsesStreamAdapter:
    """Thin pull-based SSE adapter over ``AsyncOpenAI.responses.create(stream=True)``."""

    def build_request_kwargs(
        self,
        turn_input: ModelTurnInput,
        *,
        provider: ModelProvider,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": provider.model,
            "instructions": turn_input.system_prompt,
            "input": ItemWireConverter.to_responses_input(turn_input.items),
            "tools": ItemWireConverter.serialize_tools_responses(turn_input.tools),
            "include": [],
            "store": False,
            "temperature": turn_input.temperature,
            "top_p": turn_input.top_p,
            "max_output_tokens": resolve_max_output_tokens(turn_input),
            "stream": True,
        }
        if cache_key := llm_providers.prompt_cache_key_for_session(turn_input.session_id):
            kwargs["prompt_cache_key"] = cache_key
        if effort := provider.reasoning_effort_for(turn_input.reasoning_effort):
            kwargs["reasoning"] = {"effort": effort}
        # Never pass tool_choice="none": MiniMax strips the ~4.3k tools prefix block.
        return kwargs

    async def stream_turn(
        self,
        turn_input: ModelTurnInput,
        *,
        provider: ModelProvider,
        client: Any,
    ) -> AsyncIterator[ProviderStreamEvent]:
        kwargs = self.build_request_kwargs(turn_input, provider=provider)
        # Hard cost-guard rule: MUST use client.responses.create(stream=True), NEVER .stream().
        raw_stream = await client.responses.create(**kwargs)
        raw_aiter = raw_stream.__aiter__()
        tracked_calls: dict[int, _TrackedToolCall] = {}
        done_items: dict[int, Any] = {}
        terminal_seen = False
        exiting_via_cancel = False

        try:
            async for event in raw_aiter:
                event_type = get_field(event, "type")

                if event_type == "response.created":
                    yield ResponseStarted()
                elif (delta_cls := _DELTA_EVENT_CLS.get(event_type)) is not None:
                    delta = get_field(event, "delta")
                    if isinstance(delta, str) and delta:
                        yield delta_cls(delta=delta)
                elif event_type == "response.output_item.added":
                    item = get_field(event, "item")
                    if get_field(item, "type") == "function_call":
                        output_index = _int_index(event)
                        tc = _TrackedToolCall(
                            output_index=output_index,
                            item_id=_real_item_id(get_field(item, "id")),
                            call_id=str(get_field(item, "call_id") or ""),
                            name=str(get_field(item, "name") or ""),
                        )
                        tracked_calls[output_index] = tc
                        yield ToolCallStart(
                            output_index=output_index,
                            item_id=tc.item_id,
                            call_id=tc.call_id,
                            name=tc.name,
                        )
                elif event_type == "response.function_call_arguments.delta":
                    delta = get_field(event, "delta")
                    if isinstance(delta, str) and delta:
                        output_index = _int_index(event)
                        item_id = _real_item_id(get_field(event, "item_id"))
                        tc = tracked_calls.get(output_index)
                        if tc is not None:
                            if not tc.item_id and item_id:
                                tc.item_id = item_id
                            tc.arguments_parts.append(delta)
                            item_id = item_id or tc.item_id
                        yield ToolCallArgsDelta(
                            output_index=output_index, item_id=item_id, delta=delta
                        )
                elif event_type == "response.function_call_arguments.done":
                    output_index = _int_index(event)
                    item_id = _real_item_id(get_field(event, "item_id"))
                    tc = tracked_calls.setdefault(
                        output_index, _TrackedToolCall(output_index=output_index, item_id=item_id)
                    )
                    if not tc.done_emitted:
                        tc.done_emitted = True
                        raw_args = get_field(event, "arguments")
                        raw_name = get_field(event, "name")
                        yield ToolCallDone(
                            output_index=output_index,
                            item_id=item_id or tc.item_id,
                            call_id=tc.call_id,
                            name=raw_name if isinstance(raw_name, str) and raw_name else tc.name,
                            arguments=raw_args if isinstance(raw_args, str) else "".join(tc.arguments_parts),
                        )
                elif event_type == "response.output_item.done":
                    item = get_field(event, "item")
                    if item is not None:
                        raw_idx = get_field(event, "output_index")
                        done_idx = (
                            raw_idx if isinstance(raw_idx, int) else (max(done_items, default=-1) + 1)
                        )
                        done_items[done_idx] = item
                    if get_field(item, "type") == "function_call":
                        output_index = _int_index(event)
                        tc = tracked_calls.setdefault(
                            output_index, _TrackedToolCall(output_index=output_index)
                        )
                        if not tc.done_emitted:
                            tc.done_emitted = True
                            raw_args = get_field(item, "arguments")
                            yield ToolCallDone(
                                output_index=output_index,
                                item_id=_real_item_id(get_field(item, "id")) or tc.item_id,
                                call_id=str(get_field(item, "call_id") or tc.call_id),
                                name=str(get_field(item, "name") or tc.name),
                                arguments=raw_args if isinstance(raw_args, str) else "".join(tc.arguments_parts),
                            )
                elif event_type in ("response.completed", "response.incomplete"):
                    resp = get_field(event, "response")
                    if event_type == "response.incomplete":
                        reason = clean_str(get_field(get_field(resp, "incomplete_details"), "reason")) or "unknown"
                        if reason != "max_output_tokens":
                            raise ProviderIncompleteResponseError(reason=reason, provider=provider.name)
                        output_capped, stop_basis = True, "response_incomplete_max_output_tokens"
                    else:
                        output_capped, stop_basis = False, "completed"
                    raw_output = get_field(resp, "output")
                    if not raw_output and done_items:
                        raw_output = [done_items[idx] for idx in sorted(done_items)]
                    output_items = [_canonicalize_output_item(it) for it in (raw_output or ())]
                    for done_ev in _flush_pending_tool_calls(tracked_calls):
                        yield done_ev
                    terminal_seen = True
                    yield ResponseDone(
                        output_items=output_items,
                        usage=get_field(resp, "usage"),
                        output_capped=output_capped,
                        stop_basis=stop_basis,
                    )
                    # 读到响应体结尾再关闭，连接才回到连接池；下一次调用不必重新握手。
                    await drain_after_terminal(raw_aiter)
                    return
                elif event_type in ("response.failed", "error", "response.error"):
                    raise _build_stream_api_error(event, provider)

            if not terminal_seen:
                raise openai.APIConnectionError(
                    message=(
                        f"Responses stream ended unexpectedly before terminal event "
                        f"(provider={provider.name})"
                    ),
                    request=httpx.Request("POST", _responses_url(provider)),
                )
        except (GeneratorExit, asyncio.CancelledError):
            exiting_via_cancel = True
            raise
        finally:
            if exiting_via_cancel:
                teardown_cancelled_adapter_stream(raw_aiter, raw_stream)
            else:
                await close_adapter_stream(raw_aiter, raw_stream)
