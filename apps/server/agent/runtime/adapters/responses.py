"""Responses API (``/v1/responses``) streaming adapter for the native runtime.

Hard cost-guard invariant:
MUST call ``await client.responses.create(..., stream=True)`` — NEVER
``client.responses.stream()``. ``services/usage/model_call_guard.py`` wraps
``client.responses.create`` (not ``.stream()``), ensuring every model call passes
through sanitization, ``AICostReservation``, ``max_retries=0``,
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

import httpx
import openai

from agent.core import llm_providers
from agent.core.llm_providers import ModelProvider
from agent.runtime.stream_timeouts import STREAM_TEARDOWN_TIMEOUT_S, schedule_stream_teardown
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
)
from agent.runtime.wire import FAKE_RESPONSES_ID, ItemWireConverter
from config import agent_runtime


@dataclass
class _TrackedToolCall:
    output_index: int
    item_id: str = ""
    call_id: str = ""
    name: str = ""
    arguments_parts: list[str] = field(default_factory=list)
    done_emitted: bool = False


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _real_item_id(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if not cleaned or cleaned == FAKE_RESPONSES_ID:
        return ""
    return cleaned


def _clean_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _build_stream_api_error(event: Any, provider: ModelProvider) -> openai.APIError:
    """Convert Responses ``response.failed`` / ``error`` / ``response.error`` to an in-stream ``openai.APIError``.

    Leaves ``status_code`` unset (``None``) so ``llm_failover.is_in_stream_error`` and
    ``is_upstream_provider_error`` handle pre-answer failover, session-only pinning, and
    upstream model-error refunds identically to Chat Completions stream errors.
    """
    resp = _field(event, "response")
    err = _field(resp, "error") if resp is not None else None
    if err is None:
        err = _field(event, "error")

    code = _clean_str(_field(err, "code")) or _clean_str(_field(event, "code"))
    message = _clean_str(_field(err, "message")) or _clean_str(_field(event, "message"))

    err_payload: dict[str, str] = {}
    if code is not None:
        err_payload["code"] = code
    if message is not None:
        err_payload["message"] = message
    body: dict[str, Any] | None = {"error": err_payload} if err_payload else None

    url = (
        f"{provider.base_url.rstrip('/')}/responses"
        if provider.base_url
        else "https://responses.local/v1/responses"
    )
    exc = openai.APIError(
        message=f"Responses stream failed ({code or 'unknown'}): {message or 'upstream error'}",
        request=httpx.Request("POST", url),
        body=body,
    )
    if code is not None:
        exc.code = code
    return exc


def _dump_output_item(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        dumped = dict(item)
    elif hasattr(item, "model_dump") and callable(item.model_dump):
        dumped = dict(item.model_dump(exclude_unset=True))
    else:
        dumped = {
            k: getattr(item, k)
            for k in (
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
            if hasattr(item, k) and getattr(item, k) is not None
        }
    return dumped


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
                        {
                            "type": "refusal",
                            "refusal": str(part_dict.get("refusal") or ""),
                        }
                    )
                else:
                    canonical_content.append(part_dict)
        elif isinstance(raw_content, str):
            canonical_content.append(
                {"type": "output_text", "text": raw_content, "annotations": []}
            )

        canonical: dict[str, Any] = {}
        if real_id:
            canonical["id"] = real_id
        canonical["type"] = "message"
        canonical["role"] = "assistant"
        canonical["status"] = "completed"
        canonical["content"] = canonical_content
        return canonical

    if item_type == "function_call":
        canonical = {}
        if real_id:
            canonical["id"] = real_id
        canonical["type"] = "function_call"
        canonical["call_id"] = str(dumped.get("call_id") or "")
        canonical["name"] = str(dumped.get("name") or "")
        canonical["arguments"] = str(dumped.get("arguments") or "")
        canonical["status"] = str(dumped.get("status") or "completed")
        return canonical

    # Reasoning and any other Responses items: preserve all upstream fields verbatim
    # (including opaque encrypted_content), stripping only placeholder IDs.
    if "id" in dumped and not real_id:
        dumped.pop("id", None)
    return dumped


def _serialize_response_output_items(resp: Any) -> list[dict[str, Any]]:
    raw_output = _field(resp, "output") or []
    return [_canonicalize_output_item(item) for item in raw_output]


class ResponsesStreamAdapter:
    """Thin pull-based SSE adapter over ``AsyncOpenAI.responses.create(stream=True)``."""

    def build_request_kwargs(
        self,
        turn_input: ModelTurnInput,
        *,
        provider: ModelProvider,
    ) -> dict[str, Any]:
        """Build exact ``client.responses.create`` kwargs matching ``OpenAIResponsesModel``."""
        max_output_tokens = (
            turn_input.max_output_tokens
            if turn_input.max_output_tokens is not None
            else agent_runtime.AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS
        )
        kwargs: dict[str, Any] = {
            "model": provider.model,
            "instructions": turn_input.system_prompt,
            "input": ItemWireConverter.to_responses_input(turn_input.items),
            "tools": ItemWireConverter.serialize_tools_responses(turn_input.tools),
            "include": [],
            "store": False,
            "temperature": turn_input.temperature,
            "top_p": turn_input.top_p,
            "max_output_tokens": max_output_tokens,
            "stream": True,
        }
        cache_key = llm_providers.prompt_cache_key_for_session(turn_input.session_id)
        if cache_key:
            kwargs["prompt_cache_key"] = cache_key
        effort = provider.reasoning_effort_for(turn_input.reasoning_effort)
        if effort:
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
        terminal_seen = False
        exiting_via_generator_exit = False

        try:
            async for event in raw_aiter:
                event_type = _field(event, "type")

                if event_type == "response.created":
                    yield ResponseStarted()
                    continue

                if event_type in (
                    "response.reasoning_text.delta",
                    "response.reasoning_summary_text.delta",
                ):
                    delta = _field(event, "delta")
                    if isinstance(delta, str) and delta:
                        yield ReasoningDelta(delta=delta)
                    continue

                if event_type == "response.output_text.delta":
                    delta = _field(event, "delta")
                    if isinstance(delta, str) and delta:
                        yield TextDelta(delta=delta)
                    continue

                if event_type == "response.refusal.delta":
                    delta = _field(event, "delta")
                    if isinstance(delta, str) and delta:
                        yield RefusalDelta(delta=delta)
                    continue

                if event_type == "response.output_item.added":
                    item = _field(event, "item")
                    if _field(item, "type") == "function_call":
                        raw_idx = _field(event, "output_index", 0)
                        output_index = raw_idx if isinstance(raw_idx, int) else 0
                        item_id = _real_item_id(_field(item, "id"))
                        call_id = str(_field(item, "call_id") or "")
                        name = str(_field(item, "name") or "")
                        tracked_calls[output_index] = _TrackedToolCall(
                            output_index=output_index,
                            item_id=item_id,
                            call_id=call_id,
                            name=name,
                        )
                        yield ToolCallStart(
                            output_index=output_index,
                            item_id=item_id,
                            call_id=call_id,
                            name=name,
                        )
                    continue

                if event_type == "response.function_call_arguments.delta":
                    delta = _field(event, "delta")
                    if isinstance(delta, str) and delta:
                        raw_idx = _field(event, "output_index", 0)
                        output_index = raw_idx if isinstance(raw_idx, int) else 0
                        item_id = _real_item_id(_field(event, "item_id"))
                        tc = tracked_calls.get(output_index)
                        if tc is not None:
                            if not tc.item_id and item_id:
                                tc.item_id = item_id
                            tc.arguments_parts.append(delta)
                            effective_item_id = item_id or tc.item_id
                        else:
                            effective_item_id = item_id
                        yield ToolCallArgsDelta(
                            output_index=output_index,
                            item_id=effective_item_id,
                            delta=delta,
                        )
                    continue

                if event_type == "response.function_call_arguments.done":
                    raw_idx = _field(event, "output_index", 0)
                    output_index = raw_idx if isinstance(raw_idx, int) else 0
                    item_id = _real_item_id(_field(event, "item_id"))
                    tc = tracked_calls.get(output_index)
                    if tc is None:
                        tc = _TrackedToolCall(output_index=output_index, item_id=item_id)
                        tracked_calls[output_index] = tc
                    if not tc.done_emitted:
                        tc.done_emitted = True
                        raw_args = _field(event, "arguments")
                        arguments = (
                            raw_args if isinstance(raw_args, str) else "".join(tc.arguments_parts)
                        )
                        raw_name = _field(event, "name")
                        name = str(raw_name) if isinstance(raw_name, str) and raw_name else tc.name
                        yield ToolCallDone(
                            output_index=output_index,
                            item_id=item_id or tc.item_id,
                            call_id=tc.call_id,
                            name=name,
                            arguments=arguments,
                        )
                    continue

                if event_type == "response.output_item.done":
                    item = _field(event, "item")
                    if _field(item, "type") == "function_call":
                        raw_idx = _field(event, "output_index", 0)
                        output_index = raw_idx if isinstance(raw_idx, int) else 0
                        tc = tracked_calls.get(output_index)
                        if tc is None:
                            tc = _TrackedToolCall(output_index=output_index)
                            tracked_calls[output_index] = tc
                        if not tc.done_emitted:
                            tc.done_emitted = True
                            item_id = _real_item_id(_field(item, "id")) or tc.item_id
                            call_id = str(_field(item, "call_id") or tc.call_id)
                            name = str(_field(item, "name") or tc.name)
                            raw_args = _field(item, "arguments")
                            arguments = (
                                raw_args
                                if isinstance(raw_args, str)
                                else "".join(tc.arguments_parts)
                            )
                            yield ToolCallDone(
                                output_index=output_index,
                                item_id=item_id,
                                call_id=call_id,
                                name=name,
                                arguments=arguments,
                            )
                    continue

                if event_type == "response.completed":
                    resp = _field(event, "response")
                    output_items = _serialize_response_output_items(resp)
                    for tc in tracked_calls.values():
                        if not tc.done_emitted:
                            tc.done_emitted = True
                            yield ToolCallDone(
                                output_index=tc.output_index,
                                item_id=tc.item_id,
                                call_id=tc.call_id,
                                name=tc.name,
                                arguments="".join(tc.arguments_parts),
                            )
                    terminal_seen = True
                    yield ResponseDone(
                        output_items=output_items,
                        usage=_field(resp, "usage"),
                        output_capped=False,
                        stop_basis="completed",
                    )
                    return

                if event_type == "response.incomplete":
                    resp = _field(event, "response")
                    details = _field(resp, "incomplete_details")
                    reason = _clean_str(_field(details, "reason")) or "unknown"
                    if reason == "max_output_tokens":
                        output_items = _serialize_response_output_items(resp)
                        for tc in tracked_calls.values():
                            if not tc.done_emitted:
                                tc.done_emitted = True
                                yield ToolCallDone(
                                    output_index=tc.output_index,
                                    item_id=tc.item_id,
                                    call_id=tc.call_id,
                                    name=tc.name,
                                    arguments="".join(tc.arguments_parts),
                                )
                        terminal_seen = True
                        yield ResponseDone(
                            output_items=output_items,
                            usage=_field(resp, "usage"),
                            output_capped=True,
                            stop_basis="response_incomplete_max_output_tokens",
                        )
                        return
                    raise ProviderIncompleteResponseError(reason=reason, provider=provider.name)

                if event_type in ("response.failed", "error", "response.error"):
                    raise _build_stream_api_error(event, provider)

            if not terminal_seen:
                url = (
                    f"{provider.base_url.rstrip('/')}/responses"
                    if provider.base_url
                    else "https://responses.local/v1/responses"
                )
                raise openai.APIConnectionError(
                    message=(
                        f"Responses stream ended unexpectedly before terminal event "
                        f"(provider={provider.name})"
                    ),
                    request=httpx.Request("POST", url),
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
