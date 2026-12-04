"""Focused unit & transport tests for native runtime adapters, wire edge cases, timeouts, and failover.

Retains genuinely unique native-runtime guarantees not covered by ``test_wire_parity_golden.py``,
``test_minimax_responses_api.py``, ``test_llm_failover.py``, ``test_stream_timeouts.py``, or
``test_cost_budget.py``:
- ``ItemWireConverter`` edge cases: non-mutation, stripping ``FAKE_RESPONSES_ID`` / ``provider_data`` /
  synthetic Chat reasoning, and ``to_chat_messages`` on canonical assistant messages without ``id``.
- Real ``AsyncOpenAI`` + ``install_async_cost_guard`` + ``httpx.MockTransport`` non-bypass
  verification (reservation, ``on_model_transport_start``, settlement, over-cap refusal, and early
  ``aclose()`` cancelled settlement including ``RefusalDelta``) across both adapters.
- ``ResponsesStreamAdapter`` tool-call argument streaming & ``ToolCallDone`` dedup,
  ``encrypted_content``, ``ProviderIncompleteResponseError`` contract + no-failover,
  ``response.failed`` / ``error`` in-stream ``APIError`` mapping, and unexpected EOF -> ``APIConnectionError``.
- ``ChatCompletionsStreamAdapter`` real ``finish_reason=="length"`` + multi-chunk usage overwrite
  without early break, ``finish_reason=="content_filter"`` -> ``ProviderIncompleteResponseError``,
  empty role delta filtering, extra choice index ignoring, and interleaved indexed ``tool_calls``.
- Pull-loop ``stream_timeouts`` Phase 2 upstream-only timeout excluding downstream ``yield`` sleep.
- ``FailoverStreamClient`` empty preamble-only completion callbacks and ``key_cooled`` preventing
  ``arecord_success`` from pinning a session to backup.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import openai
import pytest
from openai import AsyncOpenAI
from openai.types.responses import (
    Response,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseReasoningItem,
)
from openai.types.responses.response import IncompleteDetails
from openai.types.responses.response_reasoning_item import Content as ReasoningContent
from openai.types.responses.response_usage import (
    InputTokensDetails,
    OutputTokensDetails,
    ResponseUsage,
)
from sqlmodel import select

from agent.core import llm_failover, llm_providers
from agent.core.llm_providers import (
    API_SURFACE_CHAT_COMPLETIONS,
    API_SURFACE_RESPONSES,
    DEEPSEEK,
    KEY_SLOT_PRIMARY,
    MINIMAX,
    SLOT_BACKUP,
    SLOT_PRIMARY,
    ModelProvider,
)
from agent.runtime.adapters import (
    ChatCompletionsStreamAdapter,
    ResponsesStreamAdapter,
    adapter_for_provider,
)
from agent.runtime.failover_client import FailoverStreamClient
from agent.runtime.stream_timeouts import iter_with_stream_timeouts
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
from core.error_handler import APIException
from models import AICostDailyBudget, AICostReservation, User
from services.usage import cost_budget as budget
from services.usage.llm_usage_service import LLMUsageAttribution
from services.usage.model_call_guard import (
    drain_pending_cost_settlements,
    install_async_cost_guard,
)

NOW = datetime(2026, 12, 1, 2, tzinfo=UTC)  # 10:00 Beijing


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _make_user(db_session, suffix: str) -> User:
    account = User(
        username=f"native_rt_{suffix}",
        email=f"native_rt_{suffix}@example.com",
        hashed_password="x",
    )
    db_session.add(account)
    db_session.commit()
    return account


def _minimax_provider(
    *,
    slot: str = SLOT_PRIMARY,
    key_slot: str = KEY_SLOT_PRIMARY,
) -> ModelProvider:
    return ModelProvider(
        slot=slot,
        kind=MINIMAX,
        model="MiniMax-M3.1-Flash",
        api_key="sk-minimax-test",
        base_url="https://mock.invalid/v1",
        reasoning_effort="high",
        key_slot=key_slot,
        api_surface=API_SURFACE_RESPONSES,
        first_event_timeout_s=10.0,
        stream_idle_timeout_s=10.0,
    )


def _deepseek_provider(*, slot: str = SLOT_BACKUP) -> ModelProvider:
    return ModelProvider(
        slot=slot,
        kind=DEEPSEEK,
        model="deepseek-flash",
        api_key="sk-deepseek-test",
        base_url="https://mock.invalid/v1",
        reasoning_effort=None,
        key_slot=KEY_SLOT_PRIMARY,
        api_surface=API_SURFACE_CHAT_COMPLETIONS,
        first_event_timeout_s=10.0,
        stream_idle_timeout_s=10.0,
    )


def _responses_sse(events: list[dict[str, Any]]) -> str:
    return "".join(
        f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
        for ev in events
    )


def _chat_chunk(
    choices: list[dict[str, Any]],
    *,
    chunk_id: str = "c1",
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "deepseek-flash",
        "choices": choices,
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


def _chat_sse(chunks: list[dict[str, Any]]) -> str:
    return (
        "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks)
        + "data: [DONE]\n\n"
    )


def _make_response(
    *,
    status: str = "completed",
    text: str = "正文回复。",
    thinking: str = "",
    encrypted_content: str = "enc_blob_123",
    output_tokens: int = 40,
    input_tokens: int = 1000,
    cached_tokens: int = 900,
    incomplete_reason: str | None = None,
    extra_output: list[Any] | None = None,
) -> Response:
    output: list[Any] = []
    if thinking:
        output.append(
            ResponseReasoningItem(
                id="rs_1",
                type="reasoning",
                summary=[],
                content=[ReasoningContent(type="reasoning_text", text=thinking)],
                encrypted_content=encrypted_content,
                status="completed",
            )
        )
    if text:
        output.append(
            ResponseOutputMessage(
                id="msg_1",
                type="message",
                role="assistant",
                status="completed" if status == "completed" else "incomplete",
                content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
            )
        )
    if extra_output:
        output.extend(extra_output)
    return Response(
        id="resp_test_1",
        created_at=1.0,
        model="MiniMax-M3.1-Flash",
        object="response",
        output=output,
        parallel_tool_calls=True,
        tool_choice="auto",
        tools=[],
        status=status,  # type: ignore[arg-type]
        incomplete_details=(
            IncompleteDetails(reason=incomplete_reason)  # type: ignore[arg-type]
            if incomplete_reason
            else None
        ),
        usage=ResponseUsage(
            input_tokens=input_tokens,
            input_tokens_details=InputTokensDetails(
                cached_tokens=cached_tokens, cache_write_tokens=0
            ),
            output_tokens=output_tokens,
            output_tokens_details=OutputTokensDetails(reasoning_tokens=10 if thinking else 0),
            total_tokens=input_tokens + output_tokens,
        ),
    )


async def _run_adapter_sse(
    adapter: ResponsesStreamAdapter | ChatCompletionsStreamAdapter,
    provider: ModelProvider,
    sse: str,
    *,
    turn_input: ModelTurnInput | None = None,
    on_request: Callable[[httpx.Request], None] | None = None,
) -> list[ProviderStreamEvent]:
    async def handle(req: httpx.Request) -> httpx.Response:
        if on_request is not None:
            on_request(req)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    ti = turn_input or ModelTurnInput(
        system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[]
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        return [ev async for ev in adapter.stream_turn(ti, provider=provider, client=client)]


class _ScriptedAdapter:
    def __init__(self, scripts: dict[str, list[Any]]) -> None:
        self._scripts = scripts
        self.calls: list[str] = []

    async def stream_turn(
        self, turn_input: ModelTurnInput, *, provider: ModelProvider, client: Any
    ) -> AsyncIterator[ProviderStreamEvent]:
        del turn_input, client
        self.calls.append(provider.name)
        for step in self._scripts[provider.name]:
            if isinstance(step, BaseException):
                raise step
            yield step


# ---------------------------------------------------------------------------
# 1. ItemWireConverter edge cases not covered in golden fixtures
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_wire_converter_edge_cases_non_mutation_and_idless_chat_messages():
    """to_responses_input strips __fake_id__, provider_data, and synthetic reasoning without mutating
    caller input; to_chat_messages converts canonical id-less assistant messages + summary reasoning."""
    legacy_items: list[dict[str, Any]] = [
        {"role": "user", "content": "写第一章"},
        {
            "id": FAKE_RESPONSES_ID,
            "type": "reasoning",
            "summary": [{"type": "summary_text", "text": "旧 SDK 思考"}],
            "provider_data": {"model": "deepseek-flash"},
        },
        {"type": "reasoning", "summary": [{"type": "summary_text", "text": "原生 Chat 思考"}]},
        {
            "id": "rs_real_1",
            "type": "reasoning",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": "Responses 思考"}],
            "encrypted_content": "enc_keep_me",
            "status": "completed",
        },
        {
            "id": FAKE_RESPONSES_ID,
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "好的", "annotations": []}],
            "provider_data": {"foo": "bar"},
        },
        {
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "无 id 正文", "annotations": []}],
        },
        {
            "id": FAKE_RESPONSES_ID,
            "type": "function_call",
            "call_id": "c1",
            "name": "read_files",
            "arguments": '{"file_ids":["f1"]}',
            "provider_data": {"raw": 1},
        },
        {"type": "function_call_output", "call_id": "c1", "output": "{}"},
    ]
    snapshot = json.dumps(legacy_items, ensure_ascii=False)
    responses_input = ItemWireConverter.to_responses_input(legacy_items)
    assert json.dumps(legacy_items, ensure_ascii=False) == snapshot

    reasoning_items = [it for it in responses_input if it.get("type") == "reasoning"]
    assert len(reasoning_items) == 1 and reasoning_items[0]["encrypted_content"] == "enc_keep_me"
    assert all(it.get("id") != FAKE_RESPONSES_ID and "provider_data" not in it for it in responses_input)

    chat_msgs = ItemWireConverter.to_chat_messages(
        "SYS",
        [
            {"role": "user", "content": "hi"},
            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "chat 思考"}]},
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "答复", "annotations": []}],
            },
        ],
    )
    assert chat_msgs == [
        {"content": "SYS", "role": "system"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "答复", "reasoning_content": "chat 思考"},
    ]


# ---------------------------------------------------------------------------
# 2. Cost-guard non-bypass guarantee across both native adapters + early aclose
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", [API_SURFACE_RESPONSES, API_SURFACE_CHAT_COMPLETIONS])
async def test_adapters_cost_guard_reserves_notifies_settles_and_blocks_over_cap(
    db_session, monkeypatch, surface
):
    """Real AsyncOpenAI + install_async_cost_guard non-bypass for both Responses and Chat adapters."""
    account = _make_user(db_session, f"guard_{surface}")
    monkeypatch.setattr(budget, "utcnow", lambda: NOW)
    transport_notified: list[bool] = []
    captured_bodies: list[dict[str, Any]] = []

    if surface == API_SURFACE_RESPONSES:
        adapter: ResponsesStreamAdapter | ChatCompletionsStreamAdapter = ResponsesStreamAdapter()
        provider = _minimax_provider()
        completed = _make_response(input_tokens=1_000_100, cached_tokens=1_000_000, output_tokens=100)
        sse = _responses_sse([
            {"type": "response.created", "sequence_number": 0, "response": completed.model_dump(mode="json")},
            {"type": "response.output_text.delta", "sequence_number": 1, "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "正文", "logprobs": []},
            {"type": "response.completed", "sequence_number": 2, "response": completed.model_dump(mode="json")},
        ])
    else:
        adapter = ChatCompletionsStreamAdapter()
        provider = _deepseek_provider()
        sse = _chat_sse([
            _chat_chunk([{"index": 0, "delta": {"role": "assistant", "content": "正文"}, "finish_reason": None}]),
            _chat_chunk([{"index": 0, "delta": {}, "finish_reason": "stop"}]),
            _chat_chunk(
                [],
                usage={
                    "prompt_tokens": 1000,
                    "completion_tokens": 200,
                    "total_tokens": 1200,
                    "prompt_tokens_details": {"cached_tokens": 800},
                },
            ),
        ])

    async def handle(request: httpx.Request) -> httpx.Response:
        db_session.expire_all()
        assert db_session.exec(select(AICostReservation)).one().settled_units is None
        captured_bodies.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    turn_input = ModelTurnInput(
        system_prompt="系统提示",
        items=[{"role": "user", "content": "你好"}],
        tools=[],
        max_output_tokens=1000,
        session_id="sess-guard",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = install_async_cost_guard(
            AsyncOpenAI(api_key="test-key", base_url="https://mock.invalid/v1", http_client=hc, max_retries=2)
        )
        attribution = LLMUsageAttribution(user_id=account.id, source="agent")
        with (
            budget.budget_attribution(attribution),
            budget.on_model_transport_start(lambda: transport_notified.append(True)),
        ):
            events = [ev async for ev in adapter.stream_turn(turn_input, provider=provider, client=client)]
            assert any(isinstance(ev, ResponseDone) for ev in events)
            assert transport_notified == [True]
            assert len(captured_bodies) == 1

            db_session.expire_all()
            reservation = db_session.exec(select(AICostReservation)).one()
            bucket = db_session.exec(select(AICostDailyBudget)).one()
            assert reservation.settled_units is not None and reservation.settled_units > 0
            assert bucket.charged_units == reservation.settled_units

            bucket.charged_units = budget.FREE_DAILY_BUDGET_UNITS
            db_session.add(bucket)
            db_session.commit()
            with pytest.raises(APIException):
                async for _ in adapter.stream_turn(turn_input, provider=provider, client=client):
                    pass
            assert len(captured_bodies) == 1
            assert transport_notified == [True]


@pytest.mark.asyncio
async def test_adapters_early_aclose_triggers_cancelled_cost_settlement(db_session, monkeypatch):
    """Early aclose() triggers conservative cancelled settlement on both adapters (including RefusalDelta)."""
    account = _make_user(db_session, "cancel_settle")
    monkeypatch.setattr(budget, "utcnow", lambda: NOW)
    turn_input = ModelTurnInput(
        system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[], max_output_tokens=500
    )
    attribution = LLMUsageAttribution(user_id=account.id, source="agent")

    chat_sse = _chat_sse([
        _chat_chunk([{"index": 0, "delta": {"content": "一段文字"}, "finish_reason": None}], chunk_id="chatcmpl-c"),
        _chat_chunk([{"index": 0, "delta": {"content": "更多文字"}, "finish_reason": None}], chunk_id="chatcmpl-c"),
    ])
    resp_started = _make_response(status="in_progress", text="")
    resp_sse = _responses_sse([
        {"type": "response.created", "sequence_number": 0, "response": resp_started.model_dump(mode="json")},
        {"type": "response.refusal.delta", "sequence_number": 1, "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "无法协助"},
        {"type": "response.output_text.delta", "sequence_number": 2, "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "更多", "logprobs": []},
    ])

    cases = [
        (ChatCompletionsStreamAdapter(), _deepseek_provider(), chat_sse, TextDelta("一段文字")),
        (ResponsesStreamAdapter(), _minimax_provider(), resp_sse, RefusalDelta("无法协助")),
    ]
    for adapter, provider, sse, expected_second in cases:
        async def handle(_req: httpx.Request, body: str = sse) -> httpx.Response:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
            client = install_async_cost_guard(
                AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
            )
            with budget.budget_attribution(attribution):
                gen = adapter.stream_turn(turn_input, provider=provider, client=client)
                assert isinstance(await gen.__anext__(), ResponseStarted)
                assert await gen.__anext__() == expected_second
                await gen.aclose()
                await drain_pending_cost_settlements()

    db_session.expire_all()
    all_res = db_session.exec(select(AICostReservation)).all()
    assert len(all_res) == 2
    assert all(r.settled_units is not None and r.settled_units > 0 for r in all_res)


# ---------------------------------------------------------------------------
# 3. ResponsesStreamAdapter semantics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_responses_adapter_full_stream_tool_calls_and_encrypted_content():
    completed = _make_response(
        status="completed",
        text="准备读文件。",
        thinking="先读大纲",
        encrypted_content="enc_secret_blob",
        extra_output=[
            {
                "id": "fc_real_9",
                "type": "function_call",
                "call_id": "call_9",
                "name": "read_files",
                "arguments": '{"file_ids":["f1"]}',
                "status": "completed",
            }
        ],
    )
    sse = _responses_sse([
        {"type": "response.created", "sequence_number": 0, "response": completed.model_dump(mode="json")},
        {"type": "response.reasoning_text.delta", "sequence_number": 1, "item_id": "rs_1", "output_index": 0, "content_index": 0, "delta": "先读"},
        {"type": "response.reasoning_summary_text.delta", "sequence_number": 2, "item_id": "rs_1", "output_index": 0, "summary_index": 0, "delta": "大纲"},
        {"type": "response.output_text.delta", "sequence_number": 3, "item_id": "msg_1", "output_index": 1, "content_index": 0, "delta": "准备读文件。", "logprobs": []},
        {"type": "response.output_item.added", "sequence_number": 4, "output_index": 2, "item": {"id": "fc_real_9", "type": "function_call", "call_id": "call_9", "name": "read_files", "arguments": "", "status": "in_progress"}},
        {"type": "response.function_call_arguments.delta", "sequence_number": 5, "item_id": "fc_real_9", "output_index": 2, "delta": '{"file_ids":'},
        {"type": "response.function_call_arguments.delta", "sequence_number": 6, "item_id": "fc_real_9", "output_index": 2, "delta": '["f1"]}'},
        {"type": "response.function_call_arguments.done", "sequence_number": 7, "item_id": "fc_real_9", "output_index": 2, "name": "read_files", "arguments": '{"file_ids":["f1"]}'},
        {"type": "response.output_item.done", "sequence_number": 8, "output_index": 2, "item": {"id": "fc_real_9", "type": "function_call", "call_id": "call_9", "name": "read_files", "arguments": '{"file_ids":["f1"]}', "status": "completed"}},
        {"type": "response.completed", "sequence_number": 9, "response": completed.model_dump(mode="json")},
    ])
    captured: list[dict[str, Any]] = []
    events = await _run_adapter_sse(
        ResponsesStreamAdapter(),
        _minimax_provider(),
        sse,
        turn_input=ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}], session_id="s1"),
        on_request=lambda req: captured.append(json.loads(req.content)),
    )

    assert "tool_choice" not in captured[0] and captured[0]["include"] == []
    assert captured[0]["store"] is False and captured[0]["prompt_cache_key"] == "zs:s1"
    assert events[:-1] == [
        ResponseStarted(),
        ReasoningDelta("先读"),
        ReasoningDelta("大纲"),
        TextDelta("准备读文件。"),
        ToolCallStart(output_index=2, item_id="fc_real_9", call_id="call_9", name="read_files"),
        ToolCallArgsDelta(output_index=2, item_id="fc_real_9", delta='{"file_ids":'),
        ToolCallArgsDelta(output_index=2, item_id="fc_real_9", delta='["f1"]}'),
        ToolCallDone(output_index=2, item_id="fc_real_9", call_id="call_9", name="read_files", arguments='{"file_ids":["f1"]}'),
    ]
    final = events[-1]
    assert isinstance(final, ResponseDone) and final.output_capped is False and final.stop_basis == "completed"
    reasoning_out, msg_out, fc_out = final.output_items
    assert reasoning_out["encrypted_content"] == "enc_secret_blob"
    assert msg_out["id"] == "msg_1" and fc_out["id"] == "fc_real_9" and fc_out["call_id"] == "call_9"


@pytest.mark.asyncio
async def test_responses_adapter_incomplete_content_filter_contract_and_no_failover(monkeypatch):
    incomplete = _make_response(status="incomplete", text="", incomplete_reason="content_filter")
    sse = _responses_sse([
        {"type": "response.created", "sequence_number": 0, "response": incomplete.model_dump(mode="json")},
        {"type": "response.incomplete", "sequence_number": 1, "response": incomplete.model_dump(mode="json")},
    ])
    with pytest.raises(ProviderIncompleteResponseError) as exc_info:
        await _run_adapter_sse(ResponsesStreamAdapter(), _minimax_provider(), sse)

    err = exc_info.value
    assert err.reason == "content_filter" and err.provider == "minimax"
    assert llm_failover.is_upstream_provider_error(err) is False
    assert llm_failover.is_provider_unavailable(err) is False
    assert llm_failover.is_in_stream_error(err) is False

    # 2-provider FailoverStreamClient must NOT fail over or set unrecovered_provider_error.
    llm_failover.reset_failover_state()
    minimax, deepseek = _minimax_provider(slot=SLOT_PRIMARY), _deepseek_provider(slot=SLOT_BACKUP)
    monkeypatch.setattr(llm_providers, "configured_providers", lambda **_kw: [minimax, deepseek])
    adapter = _ScriptedAdapter({"minimax": [err], "deepseek": [TextDelta("no")]})
    fc = FailoverStreamClient("sess-cf", adapter_factory=lambda _p: adapter, client_factory=lambda _p: object())
    with pytest.raises(ProviderIncompleteResponseError):
        async for _ in fc.stream_turn(ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])):
            pass
    assert adapter.calls == ["minimax"] and fc.unrecovered_provider_error is None
    assert isinstance(adapter_for_provider(minimax), ResponsesStreamAdapter)
    assert isinstance(adapter_for_provider(deepseek), ChatCompletionsStreamAdapter)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("events_payload", "expected_code"),
    [
        (
            [
                {
                    "type": "response.failed",
                    "sequence_number": 0,
                    "response": {
                        "id": "r1",
                        "created_at": 1.0,
                        "model": "MiniMax-M3.1-Flash",
                        "object": "response",
                        "output": [],
                        "parallel_tool_calls": True,
                        "tool_choice": "auto",
                        "tools": [],
                        "status": "failed",
                        "error": {"code": "server_error", "message": "upstream boom"},
                    },
                }
            ],
            "server_error",
        ),
        (
            [{"type": "error", "sequence_number": 0, "code": "internal_error", "message": "stream broke", "param": None}],
            "internal_error",
        ),
    ],
)
async def test_responses_adapter_failed_and_error_events_raise_in_stream_api_error(
    events_payload: list[dict[str, Any]], expected_code: str
):
    with pytest.raises(openai.APIError) as exc_info:
        await _run_adapter_sse(ResponsesStreamAdapter(), _minimax_provider(), _responses_sse(events_payload))

    err = exc_info.value
    assert getattr(err, "status_code", None) is None
    assert err.code == expected_code
    assert isinstance(err.body, dict) and err.body["error"]["code"] == expected_code
    assert llm_failover.is_in_stream_error(err) is True
    assert llm_failover.is_upstream_provider_error(err) is True


@pytest.mark.asyncio
async def test_responses_adapter_unexpected_eof_raises_api_connection_error():
    base_resp = _make_response(status="in_progress", text="")
    sse = _responses_sse([
        {"type": "response.created", "sequence_number": 0, "response": base_resp.model_dump(mode="json")},
        {"type": "response.output_text.delta", "sequence_number": 1, "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "半截", "logprobs": []},
    ])
    with pytest.raises(openai.APIConnectionError):
        await _run_adapter_sse(ResponsesStreamAdapter(), _minimax_provider(), sse)


# ---------------------------------------------------------------------------
# 4. ChatCompletionsStreamAdapter semantics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_adapter_finish_reason_length_and_multi_chunk_usage_no_double_count():
    sse = _chat_sse([
        _chat_chunk([{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]),
        _chat_chunk(
            [{"index": 0, "delta": {"content": "长正文"}, "finish_reason": None}],
            usage={"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105},
        ),
        # finish_reason arrives BEFORE trailing usage chunk — must NOT break early!
        _chat_chunk([{"index": 0, "delta": {"content": "被截断"}, "finish_reason": "length"}]),
        _chat_chunk([], usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}),
    ])
    events = await _run_adapter_sse(ChatCompletionsStreamAdapter(), _deepseek_provider(), sse)

    # Empty role delta filtered out; usage overwritten (50) rather than summed (5 + 50).
    assert events[:-1] == [ResponseStarted(), TextDelta("长正文"), TextDelta("被截断")]
    final = events[-1]
    assert isinstance(final, ResponseDone)
    assert final.output_capped is True and final.stop_basis == "finish_reason_length"
    assert (final.usage.prompt_tokens, final.usage.completion_tokens, final.usage.total_tokens) == (100, 50, 150)
    assert final.output_items == [
        {
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "长正文被截断", "annotations": []}],
        }
    ]
    assert "id" not in final.output_items[0]


@pytest.mark.asyncio
async def test_chat_adapter_finish_reason_content_filter_empty_raises_incomplete():
    sse = _chat_sse([
        _chat_chunk([{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}], chunk_id="c_cf"),
        _chat_chunk([{"index": 0, "delta": {}, "finish_reason": "content_filter"}], chunk_id="c_cf"),
    ])
    with pytest.raises(ProviderIncompleteResponseError) as exc_info:
        await _run_adapter_sse(ChatCompletionsStreamAdapter(), _deepseek_provider(), sse)

    assert exc_info.value.reason == "content_filter" and exc_info.value.provider == "deepseek"


@pytest.mark.asyncio
async def test_chat_adapter_indexed_tool_calls_reasoning_and_canonical_output():
    sse = _chat_sse([
        _chat_chunk([{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}], chunk_id="c2"),
        _chat_chunk(
            [
                {"index": 0, "delta": {"reasoning_content": "思考一下"}, "finish_reason": None},
                {"index": 1, "delta": {"content": "IGNORE_ME"}, "finish_reason": None},
            ],
            chunk_id="c2",
        ),
        _chat_chunk(
            [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_a", "type": "function", "function": {"name": "read_files", "arguments": '{"file_ids":'}}]}, "finish_reason": None}],
            chunk_id="c2",
        ),
        _chat_chunk(
            [{"index": 0, "delta": {"tool_calls": [{"index": 1, "id": "call_b", "type": "function", "function": {"name": "search_files", "arguments": '{"query":"剑"}'}}]}, "finish_reason": None}],
            chunk_id="c2",
        ),
        _chat_chunk(
            [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '["f1"]}'}}]}, "finish_reason": "tool_calls"}],
            chunk_id="c2",
        ),
    ])
    events = await _run_adapter_sse(ChatCompletionsStreamAdapter(), _deepseek_provider(), sse)

    assert events[:-1] == [
        ResponseStarted(),
        ReasoningDelta("思考一下"),
        ToolCallStart(output_index=0, item_id="", call_id="call_a", name="read_files"),
        ToolCallArgsDelta(output_index=0, item_id="", delta='{"file_ids":'),
        ToolCallStart(output_index=1, item_id="", call_id="call_b", name="search_files"),
        ToolCallArgsDelta(output_index=1, item_id="", delta='{"query":"剑"}'),
        ToolCallArgsDelta(output_index=0, item_id="", delta='["f1"]}'),
        ToolCallDone(output_index=0, item_id="", call_id="call_a", name="read_files", arguments='{"file_ids":["f1"]}'),
        ToolCallDone(output_index=1, item_id="", call_id="call_b", name="search_files", arguments='{"query":"剑"}'),
    ]
    final = events[-1]
    assert isinstance(final, ResponseDone)
    assert final.output_items == [
        {"type": "reasoning", "summary": [{"type": "summary_text", "text": "思考一下"}]},
        {"type": "function_call", "call_id": "call_a", "name": "read_files", "arguments": '{"file_ids":["f1"]}', "status": "completed"},
        {"type": "function_call", "call_id": "call_b", "name": "search_files", "arguments": '{"query":"剑"}', "status": "completed"},
    ]
    assert all(item.get("id") != FAKE_RESPONSES_ID for item in final.output_items)


# ---------------------------------------------------------------------------
# 5. stream_timeouts.py Phase 2 yield-sleep exclusion
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_timeouts_phase2_excludes_slow_downstream_yield_sleep():
    """Slow StreamAdapter DB saves during yield must NOT trip Phase 2 LLM idle timeout."""

    async def fast_upstream() -> AsyncIterator[ProviderStreamEvent]:
        yield ResponseStarted()
        yield TextDelta("chunk-1")
        await asyncio.sleep(0.01)
        yield TextDelta("chunk-2")
        await asyncio.sleep(0.01)
        yield ResponseDone(output_items=[], usage=None)

    received: list[ProviderStreamEvent] = []
    async for ev in iter_with_stream_timeouts(
        fast_upstream(), first_event_timeout_s=0.5, idle_timeout_s=0.06, provider_name="minimax"
    ):
        received.append(ev)
        if isinstance(ev, TextDelta):
            await asyncio.sleep(0.14)

    assert len(received) == 4 and isinstance(received[-1], ResponseDone)

    async def stalled_upstream() -> AsyncIterator[ProviderStreamEvent]:
        yield TextDelta("chunk-1")
        await asyncio.sleep(0.2)
        yield TextDelta("never-reached")

    with pytest.raises(TimeoutError, match="idle timeout"):
        async for _ in iter_with_stream_timeouts(
            stalled_upstream(), first_event_timeout_s=0.5, idle_timeout_s=0.05, provider_name="minimax"
        ):
            pass


# ---------------------------------------------------------------------------
# 6. FailoverStreamClient unique edge cases: empty preamble completion & key_cooled
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_failover_empty_preamble_only_completion_fires_served_callbacks(monkeypatch):
    """Stream ending after ResponseStarted with no output still flushes preamble and fires callbacks."""
    llm_failover.reset_failover_state()
    minimax = _minimax_provider()
    monkeypatch.setattr(llm_failover, "aordered_providers", lambda _sid: asyncio.sleep(0, result=[minimax]))

    served_models: list[str] = []
    served_providers: list[ModelProvider] = []
    fc = FailoverStreamClient(
        "sess-empty-preamble",
        on_served=served_models.append,
        on_served_provider=served_providers.append,
        adapter_factory=lambda _p: _ScriptedAdapter({"minimax": [ResponseStarted()]}),
        client_factory=lambda _p: object(),
    )
    events = [
        ev
        async for ev in fc.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
        )
    ]
    assert events == [ResponseStarted()]
    assert served_models == ["MiniMax-M3.1-Flash"]
    assert served_providers == [minimax]


@pytest.mark.asyncio
async def test_failover_key_cooled_prevents_backup_from_pinning_session(monkeypatch):
    """Dual-key 429 cools primary key, fails over this call to DeepSeek, and prevents
    arecord_success from pinning subsequent calls of the same session to DeepSeek."""
    llm_failover.reset_failover_state()
    minimax, deepseek = _minimax_provider(slot=SLOT_PRIMARY), _deepseek_provider(slot=SLOT_BACKUP)
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-primary")
    monkeypatch.setenv("MINIMAX_SECONDARY_API_KEY", "sk-secondary")
    monkeypatch.setenv("MINIMAX_SECONDARY_KEY_WEIGHT_PERCENT", "20")
    monkeypatch.setattr(llm_providers, "configured_providers", lambda **_kw: [minimax, deepseek])

    rate_limit_err = openai.RateLimitError(
        message="rate limited",
        response=httpx.Response(429, request=httpx.Request("POST", "https://mock.invalid/v1/responses")),
        body={"error": {"message": "429"}},
    )
    adapter = _ScriptedAdapter(
        {
            "minimax": [rate_limit_err],
            "deepseek": [ResponseStarted(), TextDelta("备源兜底"), ResponseDone(output_items=[])],
        }
    )
    fc = FailoverStreamClient(
        "sess-keycool", adapter_factory=lambda _p: adapter, client_factory=lambda _p: object()
    )
    events = [
        ev
        async for ev in fc.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
        )
    ]
    assert any(ev == TextDelta("备源兜底") for ev in events)
    next_ordered = await llm_failover.aordered_providers("sess-keycool")
    assert next_ordered[0].slot == SLOT_PRIMARY
    assert next_ordered[0].key_slot == llm_providers.KEY_SLOT_SECONDARY


# ---------------------------------------------------------------------------
# 7. Review fixes: non-blocking timeout failover, terminal fallback,
#    insufficient_system_resource, usage_ratio_fallback, empty EOF, empty call_id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("primary_surface", [API_SURFACE_RESPONSES, API_SURFACE_CHAT_COMPLETIONS])
async def test_adapter_timeout_with_hanging_aclose_fails_over_non_blocking(
    monkeypatch, primary_surface: str
):
    """Stream timeout (CancelledError) must NOT synchronously await a hanging aclose()/close();
    FailoverStreamClient must switch to backup in < 0.3s and still schedule cancelled settlement."""
    llm_failover.reset_failover_state()
    settlement_scheduled = False

    class _HangingRawStream:
        def _schedule_cancelled_settlement(self) -> None:
            nonlocal settlement_scheduled
            settlement_scheduled = True

        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(5.0)
            raise StopAsyncIteration

        async def aclose(self) -> None:
            await asyncio.sleep(5.0)

        async def close(self) -> None:
            await asyncio.sleep(5.0)

    class _HangingEndpoint:
        async def create(self, **_kwargs):
            return _HangingRawStream()

    class _HangingChat:
        completions = _HangingEndpoint()

    class _HangingClient:
        responses = _HangingEndpoint()
        chat = _HangingChat()

    if primary_surface == API_SURFACE_RESPONSES:
        primary = ModelProvider(
            slot=SLOT_PRIMARY,
            kind=MINIMAX,
            model="MiniMax-M3.1-Flash",
            api_key="sk-primary",
            base_url="https://mock.invalid/v1",
            reasoning_effort="high",
            key_slot=KEY_SLOT_PRIMARY,
            api_surface=API_SURFACE_RESPONSES,
            first_event_timeout_s=0.05,
            stream_idle_timeout_s=0.05,
        )
        backup = _deepseek_provider(slot=SLOT_BACKUP)
    else:
        primary = ModelProvider(
            slot=SLOT_PRIMARY,
            kind=DEEPSEEK,
            model="deepseek-flash",
            api_key="sk-primary",
            base_url="https://mock.invalid/v1",
            reasoning_effort=None,
            key_slot=KEY_SLOT_PRIMARY,
            api_surface=API_SURFACE_CHAT_COMPLETIONS,
            first_event_timeout_s=0.05,
            stream_idle_timeout_s=0.05,
        )
        backup = _minimax_provider(slot=SLOT_BACKUP)

    monkeypatch.setattr(llm_providers, "configured_providers", lambda **_kw: [primary, backup])
    backup_adapter = _ScriptedAdapter(
        {
            backup.name: [
                ResponseStarted(),
                TextDelta("备源秒切"),
                ResponseDone(output_items=[]),
            ]
        }
    )

    def _adapter_factory(provider: ModelProvider):
        if provider.slot == SLOT_PRIMARY:
            return adapter_for_provider(provider)
        return backup_adapter

    fc = FailoverStreamClient(
        f"sess-hang-{primary_surface}",
        adapter_factory=_adapter_factory,
        client_factory=lambda _p: _HangingClient(),
    )

    started_at = time.monotonic()
    events = [
        ev
        async for ev in fc.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
        )
    ]
    elapsed_s = time.monotonic() - started_at

    assert elapsed_s < 0.3, f"Failover blocked for {elapsed_s:.3f}s on hanging aclose()"
    assert settlement_scheduled is True
    assert any(ev == TextDelta("备源秒切") for ev in events)
    assert fc.served_provider_name == backup.name


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("terminal_type", "status", "incomplete_reason", "expected_capped"),
    [
        ("response.completed", "completed", None, False),
        ("response.incomplete", "incomplete", "max_output_tokens", True),
    ],
)
async def test_responses_adapter_terminal_event_missing_output_falls_back_to_done_items(
    terminal_type: str,
    status: str,
    incomplete_reason: str | None,
    expected_capped: bool,
):
    """When response.completed / response.incomplete omits output, normalize collected output_item.done items."""
    terminal_resp = _make_response(
        status=status,
        text="",
        incomplete_reason=incomplete_reason,
    ).model_dump(mode="json")
    terminal_resp["output"] = []

    sse = _responses_sse([
        {"type": "response.created", "sequence_number": 0, "response": terminal_resp},
        # Out-of-order output_index to verify sorting by output_index.
        {
            "type": "response.output_item.done",
            "sequence_number": 1,
            "output_index": 2,
            "item": {
                "id": "fc_fallback_2",
                "type": "function_call",
                "call_id": "call_fb_2",
                "name": "read_files",
                "arguments": '{"ids":["f1"]}',
                "status": "completed",
            },
        },
        {
            "type": "response.output_item.done",
            "sequence_number": 2,
            "output_index": 0,
            "item": {
                "id": "rs_fallback_0",
                "type": "reasoning",
                "summary": [],
                "content": [{"type": "reasoning_text", "text": "先思考"}],
                "encrypted_content": "enc_fb_0",
                "status": "completed",
            },
        },
        {
            "type": "response.output_item.done",
            "sequence_number": 3,
            "output_index": 1,
            "item": {
                "id": "msg_fallback_1",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "兜底正文", "annotations": []}],
            },
        },
        {"type": terminal_type, "sequence_number": 4, "response": terminal_resp},
    ])
    events = await _run_adapter_sse(ResponsesStreamAdapter(), _minimax_provider(), sse)
    final = events[-1]
    assert isinstance(final, ResponseDone)
    assert final.output_capped is expected_capped
    assert [it["type"] for it in final.output_items] == ["reasoning", "message", "function_call"]
    assert final.output_items[0]["encrypted_content"] == "enc_fb_0"
    assert final.output_items[1]["content"][0]["text"] == "兜底正文"
    assert final.output_items[2]["call_id"] == "call_fb_2"


@pytest.mark.asyncio
async def test_chat_adapter_insufficient_system_resource_failover_and_post_answer_error(monkeypatch):
    """DeepSeek finish_reason='insufficient_system_resource' raises in-stream APIError:
    pre-answer triggers failover; post-answer sets unrecovered_provider_error."""
    pre_answer_sse = _chat_sse([
        _chat_chunk([{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]),
        _chat_chunk([{"index": 0, "delta": {"reasoning_content": "思考中"}, "finish_reason": None}]),
        _chat_chunk([{"index": 0, "delta": {}, "finish_reason": "insufficient_system_resource"}]),
    ])
    with pytest.raises(openai.APIError) as exc_info:
        await _run_adapter_sse(ChatCompletionsStreamAdapter(), _deepseek_provider(), pre_answer_sse)

    err = exc_info.value
    assert getattr(err, "status_code", None) is None
    assert err.code == "insufficient_system_resource"
    assert isinstance(err.body, dict) and err.body["error"]["code"] == "insufficient_system_resource"
    assert llm_failover.is_in_stream_error(err) is True
    assert llm_failover.is_upstream_provider_error(err) is True

    # Pre-answer failover via FailoverStreamClient -> switches to backup cleanly.
    llm_failover.reset_failover_state()
    deepseek = _deepseek_provider(slot=SLOT_PRIMARY)
    minimax = _minimax_provider(slot=SLOT_BACKUP)
    monkeypatch.setattr(llm_providers, "configured_providers", lambda **_kw: [deepseek, minimax])

    async def handle_pre(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=pre_answer_sse)

    backup_adapter = _ScriptedAdapter(
        {"minimax": [ResponseStarted(), TextDelta("备源接管"), ResponseDone(output_items=[])]}
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle_pre)) as hc:
        ds_client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        fc = FailoverStreamClient(
            "sess-isr-pre",
            adapter_factory=lambda p: ChatCompletionsStreamAdapter() if p.slot == SLOT_PRIMARY else backup_adapter,
            client_factory=lambda _p: ds_client,
        )
        events = [
            ev
            async for ev in fc.stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
            )
        ]
    assert any(ev == TextDelta("备源接管") for ev in events)
    assert fc.unrecovered_provider_error is None

    # Post-answer (after TextDelta) -> does NOT fail over; records unrecovered_provider_error.
    llm_failover.reset_failover_state()
    post_answer_sse = _chat_sse([
        _chat_chunk([{"index": 0, "delta": {"content": "已经输出部分正文"}, "finish_reason": None}]),
        _chat_chunk([{"index": 0, "delta": {}, "finish_reason": "insufficient_system_resource"}]),
    ])

    async def handle_post(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=post_answer_sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle_post)) as hc:
        ds_client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        fc_post = FailoverStreamClient(
            "sess-isr-post",
            adapter_factory=lambda p: ChatCompletionsStreamAdapter() if p.slot == SLOT_PRIMARY else backup_adapter,
            client_factory=lambda _p: ds_client,
        )
        with pytest.raises(openai.APIError) as post_exc:
            async for _ in fc_post.stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
            ):
                pass
    assert post_exc.value.code == "insufficient_system_resource"
    assert fc_post.unrecovered_provider_error is post_exc.value
    assert llm_failover.is_upstream_provider_error(fc_post.unrecovered_provider_error) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("completion_tokens", "expected_capped", "expected_basis"),
    [
        (980, True, "usage_ratio_fallback"),
        (979, False, "incomplete_eof"),
    ],
)
async def test_chat_adapter_usage_ratio_fallback_when_finish_reason_missing(
    completion_tokens: int, expected_capped: bool, expected_basis: str
):
    """When finish_reason is omitted, completion_tokens >= 98% of max_tokens triggers usage_ratio_fallback."""
    sse = _chat_sse([
        _chat_chunk([{"index": 0, "delta": {"content": "一段很长的输出"}, "finish_reason": None}]),
        _chat_chunk(
            [],
            usage={
                "prompt_tokens": 100,
                "completion_tokens": completion_tokens,
                "total_tokens": 100 + completion_tokens,
            },
        ),
    ])
    events = await _run_adapter_sse(
        ChatCompletionsStreamAdapter(),
        _deepseek_provider(),
        sse,
        turn_input=ModelTurnInput(
            system_prompt="SYS", items=[{"role": "user", "content": "hi"}], max_output_tokens=1000
        ),
    )
    final = events[-1]
    assert isinstance(final, ResponseDone)
    assert final.output_capped is expected_capped
    assert final.stop_basis == expected_basis


@pytest.mark.asyncio
async def test_chat_adapter_unexpected_empty_eof_raises_api_connection_error():
    """Chat Completions stream ending with no finish_reason, no usage, and zero output raises APIConnectionError."""
    empty_sse = _chat_sse([
        _chat_chunk([{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]),
    ])
    with pytest.raises(openai.APIConnectionError):
        await _run_adapter_sse(ChatCompletionsStreamAdapter(), _deepseek_provider(), empty_sse)


@pytest.mark.asyncio
async def test_chat_adapter_empty_call_id_synthesizes_fallback_id():
    """When a Chat Completions tool_call omits id, synthesize non-empty call_{idx} for ToolCallDone and output_items."""
    sse = _chat_sse([
        _chat_chunk(
            [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "id": "", "type": "function", "function": {"name": "read_files", "arguments": '{"ids":["f1"]}'}},
                            {"index": 1, "type": "function", "function": {"name": "search_files", "arguments": '{"query":"剑"}'}},
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        )
    ])
    events = await _run_adapter_sse(ChatCompletionsStreamAdapter(), _deepseek_provider(), sse)
    done_events = [ev for ev in events if isinstance(ev, ToolCallDone)]
    assert [ev.call_id for ev in done_events] == ["call_0", "call_1"]
    final = events[-1]
    assert isinstance(final, ResponseDone)
    fc_items = [it for it in final.output_items if it.get("type") == "function_call"]
    assert [it["call_id"] for it in fc_items] == ["call_0", "call_1"]
