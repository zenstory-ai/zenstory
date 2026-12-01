"""Comprehensive unit & transport tests for native agent runtime wire/adapters/timeouts/failover.

Covers:
- Raw UTF-8 byte parity between ``ItemWireConverter`` / native adapters and ``openai-agents 0.21``
  SDK converters & models for both ``/v1/responses`` and ``/v1/chat/completions``.
- Real ``AsyncOpenAI`` + ``install_async_cost_guard`` + ``httpx.MockTransport`` non-bypass
  verification for both adapters (reservation, ``provider_attempted``, settlement, daily cap).
- ``ResponsesStreamAdapter`` SSE state machine, ``response.incomplete(max_output_tokens)``
  vs ``content_filter``, ``response.failed``/``error``, unexpected EOF, ``encrypted_content``.
- ``ChatCompletionsStreamAdapter`` real ``finish_reason=="length"``, ``content_filter``,
  multi-chunk usage overwrite without early break or double count, empty role delta filtering,
  indexed ``tool_calls`` assembly, canonical ``type="message"`` output.
- Pull-loop ``stream_timeouts``: Phase 1 timeout, Phase 2 upstream-only timeout excluding
  downstream ``yield`` consumer latency, 2s detached teardown on wedged ``aclose()``.
- ``FailoverStreamClient``: preamble holdback, ``on_served`` + ``on_served_provider``,
  reasoning-only failover, DeepSeek 400 precheck skip, two-branch error handling
  (``is_in_stream_error`` session-only pin vs ``is_provider_unavailable`` circuit +
  ``key_cooled`` preventing ``arecord_success`` overwrite), and 0-token failed attempt ledger.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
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
from agent.runtime import stream_timeouts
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
from models.llm_usage import CALL_OUTCOME_ERROR, LLMUsageEvent
from services.usage import cost_budget as budget
from services.usage.llm_usage_service import LLMUsageAttribution
from services.usage.model_call_guard import (
    drain_pending_cost_settlements,
    install_async_cost_guard,
)

NOW = datetime(2026, 12, 1, 2, tzinfo=UTC)  # 10:00 Beijing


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
    api_surface: str = API_SURFACE_RESPONSES,
    first_event_timeout_s: float = 10.0,
    stream_idle_timeout_s: float = 10.0,
) -> ModelProvider:
    return ModelProvider(
        slot=slot,
        kind=MINIMAX,
        model="MiniMax-M3.1-Flash",
        api_key="sk-minimax-test",
        base_url="https://mock.invalid/v1",
        reasoning_effort="high",
        key_slot=key_slot,
        api_surface=api_surface,
        first_event_timeout_s=first_event_timeout_s,
        stream_idle_timeout_s=stream_idle_timeout_s,
    )


def _deepseek_provider(
    *,
    slot: str = SLOT_BACKUP,
    first_event_timeout_s: float = 10.0,
    stream_idle_timeout_s: float = 10.0,
) -> ModelProvider:
    return ModelProvider(
        slot=slot,
        kind=DEEPSEEK,
        model="deepseek-flash",
        api_key="sk-deepseek-test",
        base_url="https://mock.invalid/v1",
        reasoning_effort=None,
        key_slot=KEY_SLOT_PRIMARY,
        api_surface=API_SURFACE_CHAT_COMPLETIONS,
        first_event_timeout_s=first_event_timeout_s,
        stream_idle_timeout_s=stream_idle_timeout_s,
    )


def _responses_sse(events: list[dict[str, Any]]) -> str:
    return "".join(
        f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
        for ev in events
    )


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


# ---------------------------------------------------------------------------
# 1. Raw UTF-8 byte parity: ItemWireConverter vs openai-agents SDK Converter
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_tools_json_raw_utf8_byte_parity_responses_and_chat():
    from agents.models.chatcmpl_converter import Converter as ChatConverter
    from agents.models.openai_responses import (
        Converter as ResponsesConverter,
    )
    from agents.models.openai_responses import (
        _materialize_responses_tool_params,
    )

    from agent.openai_agents.tools_adapter import build_agent_function_tools

    sdk_tools = build_agent_function_tools()

    sdk_resp_tools = [
        dict(t)
        for t in _materialize_responses_tool_params(
            ResponsesConverter.convert_tools(sdk_tools, []).tools
        )
    ]
    native_resp_tools = ItemWireConverter.serialize_tools_responses()
    assert json.dumps(native_resp_tools, ensure_ascii=False).encode("utf-8") == json.dumps(
        sdk_resp_tools, ensure_ascii=False
    ).encode("utf-8")
    assert all(
        list(t.keys()) == ["name", "parameters", "strict", "type", "description"]
        and t["strict"] is False
        for t in native_resp_tools
    )

    sdk_chat_tools = [dict(ChatConverter.tool_to_openai(t)) for t in sdk_tools]
    native_chat_tools = ItemWireConverter.serialize_tools_chat()
    assert json.dumps(native_chat_tools, ensure_ascii=False).encode("utf-8") == json.dumps(
        sdk_chat_tools, ensure_ascii=False
    ).encode("utf-8")
    assert all(
        list(t.keys()) == ["type", "function"]
        and list(t["function"].keys()) == ["name", "description", "parameters", "strict"]
        and t["function"]["strict"] is False
        for t in native_chat_tools
    )


@pytest.mark.asyncio
async def test_end_to_end_raw_http_request_utf8_byte_parity_both_surfaces():
    """Capture raw httpx.Request.content bytes from native adapters vs SDK models."""
    from agents import ModelSettings, OpenAIChatCompletionsModel, OpenAIResponsesModel
    from agents.models.interface import ModelTracing
    from openai.types.shared import Reasoning

    from agent.openai_agents.model import (
        _replay_reasoning_content,
        bridge_responses_reasoning_for_chat_completions,
    )
    from agent.openai_agents.tools_adapter import build_agent_function_tools

    items: list[dict[str, Any]] = [
        {"role": "user", "content": "先查大纲并读前两章"},
        {
            "id": "rs_turn1",
            "type": "reasoning",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": "需要同时读大纲和第一章"}],
            "encrypted_content": "opaque_sig_turn1",
            "status": "completed",
        },
        {
            "id": "fc_1",
            "type": "function_call",
            "call_id": "call_1",
            "name": "read_files",
            "arguments": '{"file_ids":["outline_1"]}',
            "status": "completed",
        },
        {
            "id": "fc_2",
            "type": "function_call",
            "call_id": "call_2",
            "name": "read_files",
            "arguments": '{"file_ids":["ch_1"]}',
            "status": "completed",
        },
        {"type": "function_call_output", "call_id": "call_1", "output": '{"ok":true,"id":"outline_1"}'},
        {"type": "function_call_output", "call_id": "call_2", "output": '{"ok":true,"id":"ch_1"}'},
        {
            "id": "rs_turn2",
            "type": "reasoning",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": "已读完，准备回复"}],
            "encrypted_content": "opaque_sig_turn2",
            "status": "completed",
        },
        {
            "id": "msg_turn2",
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "已阅读大纲与第一章。", "annotations": []}],
        },
        {"role": "assistant", "content": "冷回放助手纯文本"},
        {"role": "user", "content": "继续写第二章"},
    ]

    captured_sdk: dict[str, bytes] = {}
    captured_native: dict[str, bytes] = {}

    def make_handler(bucket: dict[str, bytes]):
        async def handle(req: httpx.Request) -> httpx.Response:
            bucket[req.url.path] = req.content
            if req.url.path.endswith("/responses"):
                return httpx.Response(
                    200, headers={"content-type": "text/event-stream"}, content=""
                )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content="data: [DONE]\n\n",
            )

        return handle

    sdk_tools = build_agent_function_tools()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(captured_sdk))) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        rm = OpenAIResponsesModel(model="MiniMax-M3.1-Flash", openai_client=client)
        ms_resp = ModelSettings(
            temperature=1.0,
            top_p=0.95,
            max_tokens=16384,
            include_usage=True,
            store=False,
            reasoning=Reasoning(effort="high"),
            extra_args={"prompt_cache_key": "zs:sess-parity"},
        )
        try:
            async for _ in rm.stream_response(
                "SYS_PROMPT", items, ms_resp, sdk_tools, None, [], ModelTracing.DISABLED
            ):
                pass
        except Exception:
            pass

        cm = OpenAIChatCompletionsModel(
            model="deepseek-flash",
            openai_client=client,
            should_replay_reasoning_content=_replay_reasoning_content,
        )
        ms_chat = ModelSettings(
            temperature=1.0,
            top_p=0.95,
            max_tokens=16384,
            include_usage=True,
        )
        try:
            async for _ in cm.stream_response(
                "SYS_PROMPT",
                bridge_responses_reasoning_for_chat_completions(items),
                ms_chat,
                sdk_tools,
                None,
                [],
                ModelTracing.DISABLED,
            ):
                pass
        except Exception:
            pass

    turn_input = ModelTurnInput(
        system_prompt="SYS_PROMPT",
        items=items,
        temperature=1.0,
        top_p=0.95,
        max_output_tokens=16384,
        session_id="sess-parity",
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(make_handler(captured_native))
    ) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        try:
            async for _ in ResponsesStreamAdapter().stream_turn(
                turn_input, provider=_minimax_provider(), client=client
            ):
                pass
        except Exception:
            pass
        try:
            async for _ in ChatCompletionsStreamAdapter().stream_turn(
                turn_input, provider=_deepseek_provider(), client=client
            ):
                pass
        except Exception:
            pass

    assert captured_native["/v1/responses"] == captured_sdk["/v1/responses"]
    assert captured_native["/v1/chat/completions"] == captured_sdk["/v1/chat/completions"]

    # Confirm Chat Completions merged consecutive tool calls with JSON null content.
    chat_body = json.loads(captured_native["/v1/chat/completions"])
    tool_turn = chat_body["messages"][2]
    assert tool_turn["role"] == "assistant"
    assert tool_turn["content"] is None
    assert tool_turn["reasoning_content"] == "需要同时读大纲和第一章"
    assert [tc["id"] for tc in tool_turn["tool_calls"]] == ["call_1", "call_2"]
    assert "store" not in chat_body
    assert "prompt_cache_key" not in chat_body


@pytest.mark.unit
def test_rolling_deploy_fake_id_provider_data_and_synthetic_reasoning_stripping():
    legacy_redis_items: list[dict[str, Any]] = [
        {"role": "user", "content": "写第一章"},
        # Chat Completions synthetic reasoning with provider_data (legacy SDK) -> must drop
        {
            "id": FAKE_RESPONSES_ID,
            "type": "reasoning",
            "summary": [{"type": "summary_text", "text": "旧 SDK 思考"}],
            "provider_data": {"model": "deepseek-flash"},
        },
        # Native Chat Completions reasoning without encrypted_content -> must drop for /v1/responses
        {
            "type": "reasoning",
            "summary": [{"type": "summary_text", "text": "原生 Chat 思考"}],
        },
        # Valid Responses reasoning with encrypted_content -> must preserve
        {
            "id": "rs_real_1",
            "type": "reasoning",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": "Responses 思考"}],
            "encrypted_content": "enc_keep_me",
            "status": "completed",
        },
        # Assistant message with legacy __fake_id__ and provider_data -> strip both keys
        {
            "id": FAKE_RESPONSES_ID,
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "好的", "annotations": []}],
            "provider_data": {"foo": "bar"},
        },
        # Canonical native assistant message WITHOUT id
        {
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "无 id 正文", "annotations": []}],
        },
        # Legacy function_call with __fake_id__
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

    snapshot = json.dumps(legacy_redis_items, ensure_ascii=False)
    responses_input = ItemWireConverter.to_responses_input(legacy_redis_items)
    # Must never mutate caller's items in place.
    assert json.dumps(legacy_redis_items, ensure_ascii=False) == snapshot

    # Dropped both synthetic reasoning items; kept valid Responses reasoning.
    reasoning_items = [it for it in responses_input if it.get("type") == "reasoning"]
    assert len(reasoning_items) == 1
    assert reasoning_items[0]["encrypted_content"] == "enc_keep_me"
    # No __fake_id__ and no provider_data anywhere.
    for it in responses_input:
        assert it.get("id") != FAKE_RESPONSES_ID
        assert "provider_data" not in it

    # Chat conversion handles canonical assistant message without id AND summary/content reasoning.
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


@pytest.mark.unit
def test_rejects_missing_tool_turn_reasoning_deepseek_precheck():
    deepseek = _deepseek_provider()
    minimax = _minimax_provider()

    missing_after_user = [
        {"role": "user", "content": "查一下"},
        {"type": "function_call", "call_id": "c1", "name": "read_files", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "{}"},
    ]
    assert ItemWireConverter.rejects_missing_tool_turn_reasoning(deepseek, missing_after_user) is True
    assert ItemWireConverter.rejects_missing_tool_turn_reasoning(minimax, missing_after_user) is False

    # With Responses reasoning content[].reasoning_text -> OK
    with_responses_reasoning = [
        {"role": "user", "content": "查一下"},
        {
            "type": "reasoning",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": "先读文件"}],
            "encrypted_content": "enc",
        },
        {"type": "function_call", "call_id": "c1", "name": "read_files", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "{}"},
    ]
    assert (
        ItemWireConverter.rejects_missing_tool_turn_reasoning(deepseek, with_responses_reasoning)
        is False
    )

    # Missing reasoning BEFORE the last user message -> OK for DeepSeek
    before_last_user = [
        *missing_after_user,
        {"role": "user", "content": "新一轮"},
    ]
    assert ItemWireConverter.rejects_missing_tool_turn_reasoning(deepseek, before_last_user) is False


# ---------------------------------------------------------------------------
# 2. Cost-guard non-bypass guarantee (real AsyncOpenAI + install_async_cost_guard)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_responses_adapter_cost_guard_reserves_notifies_settles_and_blocks_over_cap(
    db_session, monkeypatch
):
    account = _make_user(db_session, "resp_guard")
    monkeypatch.setattr(budget, "utcnow", lambda: NOW)
    transport_notified: list[bool] = []
    captured_bodies: list[dict[str, Any]] = []

    completed = _make_response(
        status="completed",
        text="正文内容",
        input_tokens=1_000_100,
        cached_tokens=1_000_000,
        output_tokens=100,
    )
    sse = _responses_sse([
        {"type": "response.created", "sequence_number": 0, "response": completed.model_dump(mode="json")},
        {
            "type": "response.output_text.delta",
            "sequence_number": 1,
            "item_id": "msg_1",
            "output_index": 0,
            "content_index": 0,
            "delta": "正文内容",
            "logprobs": [],
        },
        {"type": "response.completed", "sequence_number": 2, "response": completed.model_dump(mode="json")},
    ])

    async def handle(request: httpx.Request) -> httpx.Response:
        db_session.expire_all()
        assert db_session.exec(select(AICostReservation)).one().settled_units is None
        captured_bodies.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    provider = _minimax_provider()
    turn_input = ModelTurnInput(
        system_prompt="系统\x00提示\n保留换行",
        items=[
            {"role": "user", "content": "写\x07正文\t保留制表"},
            {
                "id": "rs_opaque",
                "type": "reasoning",
                "summary": [],
                "content": [{"type": "reasoning_text", "text": "思\x1f考"}],
                "encrypted_content": "opaque\x00keep",
            },
        ],
        tools=[],
        max_output_tokens=1000,
        session_id="sess-guard",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = install_async_cost_guard(
            AsyncOpenAI(
                api_key="test-key",
                base_url="https://mock.invalid/v1",
                http_client=hc,
                max_retries=2,
            )
        )
        attribution = LLMUsageAttribution(user_id=account.id, source="agent")
        with (
            budget.budget_attribution(attribution),
            budget.on_model_transport_start(lambda: transport_notified.append(True)),
        ):
            events = [
                ev
                async for ev in ResponsesStreamAdapter().stream_turn(
                    turn_input, provider=provider, client=client
                )
            ]
            assert any(isinstance(ev, ResponseDone) for ev in events)
            assert transport_notified == [True]
            assert len(captured_bodies) == 1
            assert captured_bodies[0]["instructions"] == "系统提示\n保留换行"
            assert captured_bodies[0]["input"][0]["content"] == "写正文\t保留制表"
            assert captured_bodies[0]["input"][1]["encrypted_content"] == "opaque\x00keep"
            assert captured_bodies[0]["prompt_cache_key"] == "zs:sess-guard"
            assert captured_bodies[0]["store"] is False

            db_session.expire_all()
            reservation = db_session.exec(select(AICostReservation)).one()
            bucket = db_session.exec(select(AICostDailyBudget)).one()
            # MiniMax M3.1-Flash: 1M hit (10M) + 100 miss (10k) + 100 out (40k) = 10,050,000
            assert reservation.settled_units == bucket.charged_units == 10_050_000

            # Exhaust daily cap -> next call blocked BEFORE transport
            bucket.charged_units = budget.FREE_DAILY_BUDGET_UNITS
            db_session.add(bucket)
            db_session.commit()
            with pytest.raises(APIException):
                async for _ in ResponsesStreamAdapter().stream_turn(
                    turn_input, provider=provider, client=client
                ):
                    pass
            assert len(captured_bodies) == 1
            assert transport_notified == [True]


@pytest.mark.asyncio
async def test_chat_completions_adapter_cost_guard_reserves_notifies_settles_and_blocks_over_cap(
    db_session, monkeypatch
):
    account = _make_user(db_session, "chat_guard")
    monkeypatch.setattr(budget, "utcnow", lambda: NOW)
    transport_notified: list[bool] = []
    captured_bodies: list[dict[str, Any]] = []

    sse = _chat_sse([
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": "正文"}, "finish_reason": None}],
        },
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        },
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [],
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 200,
                "total_tokens": 1200,
                "prompt_tokens_details": {"cached_tokens": 800},
            },
        },
    ])

    async def handle(request: httpx.Request) -> httpx.Response:
        db_session.expire_all()
        assert db_session.exec(select(AICostReservation)).one().settled_units is None
        captured_bodies.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    provider = _deepseek_provider()
    turn_input = ModelTurnInput(
        system_prompt="系统提示",
        items=[{"role": "user", "content": "你好"}],
        tools=[],
        max_output_tokens=1000,
        session_id="sess-chat-guard",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = install_async_cost_guard(
            AsyncOpenAI(
                api_key="test-key",
                base_url="https://mock.invalid/v1",
                http_client=hc,
                max_retries=2,
            )
        )
        attribution = LLMUsageAttribution(user_id=account.id, source="agent")
        with (
            budget.budget_attribution(attribution),
            budget.on_model_transport_start(lambda: transport_notified.append(True)),
        ):
            events = [
                ev
                async for ev in ChatCompletionsStreamAdapter().stream_turn(
                    turn_input, provider=provider, client=client
                )
            ]
            assert any(isinstance(ev, ResponseDone) for ev in events)
            assert transport_notified == [True]
            assert captured_bodies[0]["stream"] is True
            assert captured_bodies[0]["stream_options"] == {"include_usage": True}
            assert "store" not in captured_bodies[0]
            assert "prompt_cache_key" not in captured_bodies[0]

            db_session.expire_all()
            reservation = db_session.exec(select(AICostReservation)).one()
            bucket = db_session.exec(select(AICostDailyBudget)).one()
            assert reservation.settled_units is not None and reservation.settled_units > 0
            assert bucket.charged_units == reservation.settled_units

            bucket.charged_units = budget.FREE_DAILY_BUDGET_UNITS
            db_session.add(bucket)
            db_session.commit()
            with pytest.raises(APIException):
                async for _ in ChatCompletionsStreamAdapter().stream_turn(
                    turn_input, provider=provider, client=client
                ):
                    pass
            assert len(captured_bodies) == 1
            assert transport_notified == [True]


@pytest.mark.asyncio
async def test_adapters_early_aclose_triggers_cancelled_cost_settlement(db_session, monkeypatch):
    account = _make_user(db_session, "cancel_settle")
    monkeypatch.setattr(budget, "utcnow", lambda: NOW)

    sse = _chat_sse([
        {
            "id": "chatcmpl-c",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "delta": {"content": "一段文字"}, "finish_reason": None}],
        },
        {
            "id": "chatcmpl-c",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "delta": {"content": "更多文字"}, "finish_reason": None}],
        },
    ])

    async def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    provider = _deepseek_provider()
    turn_input = ModelTurnInput(
        system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[], max_output_tokens=500
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = install_async_cost_guard(
            AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        )
        attribution = LLMUsageAttribution(user_id=account.id, source="agent")
        with budget.budget_attribution(attribution):
            gen = ChatCompletionsStreamAdapter().stream_turn(
                turn_input, provider=provider, client=client
            )
            first = await gen.__anext__()
            assert isinstance(first, ResponseStarted)
            second = await gen.__anext__()
            assert isinstance(second, TextDelta)
            await gen.aclose()
            await drain_pending_cost_settlements()

    db_session.expire_all()
    reservation = db_session.exec(select(AICostReservation)).one()
    assert reservation.settled_units is not None and reservation.settled_units > 0

    # Also verify early aclose() on ResponsesStreamAdapter triggers cancelled settlement.
    resp_started = _make_response(status="in_progress", text="")
    resp_sse = _responses_sse([
        {"type": "response.created", "sequence_number": 0, "response": resp_started.model_dump(mode="json")},
        {"type": "response.refusal.delta", "sequence_number": 1, "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "无法协助"},
        {"type": "response.output_text.delta", "sequence_number": 2, "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "更多", "logprobs": []},
    ])

    async def handle_resp(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=resp_sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle_resp)) as hc:
        client = install_async_cost_guard(
            AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        )
        with budget.budget_attribution(attribution):
            gen_r = ResponsesStreamAdapter().stream_turn(
                turn_input, provider=_minimax_provider(), client=client
            )
            assert isinstance(await gen_r.__anext__(), ResponseStarted)
            assert await gen_r.__anext__() == RefusalDelta("无法协助")
            await gen_r.aclose()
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
        {
            "type": "response.output_item.added",
            "sequence_number": 4,
            "output_index": 2,
            "item": {"id": "fc_real_9", "type": "function_call", "call_id": "call_9", "name": "read_files", "arguments": "", "status": "in_progress"},
        },
        {"type": "response.function_call_arguments.delta", "sequence_number": 5, "item_id": "fc_real_9", "output_index": 2, "delta": '{"file_ids":'},
        {"type": "response.function_call_arguments.delta", "sequence_number": 6, "item_id": "fc_real_9", "output_index": 2, "delta": '["f1"]}'},
        {"type": "response.function_call_arguments.done", "sequence_number": 7, "item_id": "fc_real_9", "output_index": 2, "name": "read_files", "arguments": '{"file_ids":["f1"]}'},
        {
            "type": "response.output_item.done",
            "sequence_number": 8,
            "output_index": 2,
            "item": {"id": "fc_real_9", "type": "function_call", "call_id": "call_9", "name": "read_files", "arguments": '{"file_ids":["f1"]}', "status": "completed"},
        },
        {"type": "response.completed", "sequence_number": 9, "response": completed.model_dump(mode="json")},
    ])

    captured: list[dict[str, Any]] = []

    async def handle(req: httpx.Request) -> httpx.Response:
        captured.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        events = [
            ev
            async for ev in ResponsesStreamAdapter().stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}], session_id="s1"),
                provider=_minimax_provider(),
                client=client,
            )
        ]

    assert "tool_choice" not in captured[0]
    assert captured[0]["include"] == []
    assert captured[0]["store"] is False
    assert captured[0]["prompt_cache_key"] == "zs:s1"
    assert captured[0]["reasoning"] == {"effort": "high"}

    assert events[0] == ResponseStarted()
    assert events[1] == ReasoningDelta("先读")
    assert events[2] == ReasoningDelta("大纲")
    assert events[3] == TextDelta("准备读文件。")
    assert events[4] == ToolCallStart(output_index=2, item_id="fc_real_9", call_id="call_9", name="read_files")
    assert events[5] == ToolCallArgsDelta(output_index=2, item_id="fc_real_9", delta='{"file_ids":')
    assert events[6] == ToolCallArgsDelta(output_index=2, item_id="fc_real_9", delta='["f1"]}')
    # ToolCallDone emitted once (deduplicated between arguments.done and output_item.done)
    done_calls = [ev for ev in events if isinstance(ev, ToolCallDone)]
    assert done_calls == [
        ToolCallDone(
            output_index=2,
            item_id="fc_real_9",
            call_id="call_9",
            name="read_files",
            arguments='{"file_ids":["f1"]}',
        )
    ]

    final = events[-1]
    assert isinstance(final, ResponseDone)
    assert final.output_capped is False
    assert final.stop_basis == "completed"
    reasoning_out, msg_out, fc_out = final.output_items
    assert reasoning_out["encrypted_content"] == "enc_secret_blob"
    assert msg_out == {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": "准备读文件。", "annotations": []}],
    }
    assert fc_out["id"] == "fc_real_9"
    assert fc_out["call_id"] == "call_9"


@pytest.mark.asyncio
async def test_responses_adapter_incomplete_max_output_tokens_is_non_fatal_capped():
    incomplete = _make_response(
        status="incomplete",
        text="写到一半被截断",
        incomplete_reason="max_output_tokens",
        output_tokens=16384,
    )
    sse = _responses_sse([
        {"type": "response.created", "sequence_number": 0, "response": incomplete.model_dump(mode="json")},
        {"type": "response.output_text.delta", "sequence_number": 1, "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "写到一半被截断", "logprobs": []},
        {"type": "response.incomplete", "sequence_number": 2, "response": incomplete.model_dump(mode="json")},
    ])

    async def handle(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        events = [
            ev
            async for ev in ResponsesStreamAdapter().stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[]),
                provider=_minimax_provider(),
                client=client,
            )
        ]

    final = events[-1]
    assert isinstance(final, ResponseDone)
    assert final.output_capped is True
    assert final.stop_basis == "response_incomplete_max_output_tokens"
    assert final.output_items[0]["type"] == "message"
    assert final.output_items[0]["status"] == "completed"


@pytest.mark.asyncio
async def test_responses_adapter_incomplete_content_filter_raises_typed_error():
    incomplete = _make_response(
        status="incomplete",
        text="",
        incomplete_reason="content_filter",
    )
    sse = _responses_sse([
        {"type": "response.created", "sequence_number": 0, "response": incomplete.model_dump(mode="json")},
        {"type": "response.incomplete", "sequence_number": 1, "response": incomplete.model_dump(mode="json")},
    ])

    async def handle(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        with pytest.raises(ProviderIncompleteResponseError) as exc_info:
            async for _ in ResponsesStreamAdapter().stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[]),
                provider=_minimax_provider(),
                client=client,
            ):
                pass

    err = exc_info.value
    assert err.reason == "content_filter"
    assert err.provider == "minimax"
    assert llm_failover.is_upstream_provider_error(err) is False
    assert llm_failover.is_provider_unavailable(err) is False
    assert llm_failover.is_in_stream_error(err) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "events_payload,expected_code",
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
            [
                {
                    "type": "error",
                    "sequence_number": 0,
                    "code": "internal_error",
                    "message": "stream broke",
                    "param": None,
                }
            ],
            "internal_error",
        ),
    ],
)
async def test_responses_adapter_failed_and_error_events_raise_in_stream_api_error(
    events_payload: list[dict[str, Any]], expected_code: str
):
    sse = _responses_sse(events_payload)

    async def handle(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        with pytest.raises(openai.APIError) as exc_info:
            async for _ in ResponsesStreamAdapter().stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[]),
                provider=_minimax_provider(),
                client=client,
            ):
                pass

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

    async def handle(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        with pytest.raises(openai.APIConnectionError):
            async for _ in ResponsesStreamAdapter().stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[]),
                provider=_minimax_provider(),
                client=client,
            ):
                pass


# ---------------------------------------------------------------------------
# 4. ChatCompletionsStreamAdapter semantics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_adapter_finish_reason_length_and_multi_chunk_usage_no_double_count():
    sse = _chat_sse([
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
        },
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "delta": {"content": "长正文"}, "finish_reason": None}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105},
        },
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            # finish_reason arrives BEFORE trailing usage chunk — must NOT break early!
            "choices": [{"index": 0, "delta": {"content": "被截断"}, "finish_reason": "length"}],
        },
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        },
    ])

    async def handle(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        events = [
            ev
            async for ev in ChatCompletionsStreamAdapter().stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[]),
                provider=_deepseek_provider(),
                client=client,
            )
        ]

    # Empty role delta was filtered out: only ResponseStarted, two TextDeltas, and ResponseDone.
    assert events[:-1] == [ResponseStarted(), TextDelta("长正文"), TextDelta("被截断")]
    final = events[-1]
    assert isinstance(final, ResponseDone)
    assert final.output_capped is True
    assert final.stop_basis == "finish_reason_length"
    # Usage was overwritten with final chunk (50), NOT summed (5 + 50 = 55).
    assert final.usage.prompt_tokens == 100
    assert final.usage.completion_tokens == 50
    assert final.usage.total_tokens == 150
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
        {
            "id": "c_cf",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
        },
        {
            "id": "c_cf",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "content_filter"}],
        },
    ])

    async def handle(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        with pytest.raises(ProviderIncompleteResponseError) as exc_info:
            async for _ in ChatCompletionsStreamAdapter().stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[]),
                provider=_deepseek_provider(),
                client=client,
            ):
                pass

    assert exc_info.value.reason == "content_filter"
    assert exc_info.value.provider == "deepseek"


@pytest.mark.asyncio
async def test_chat_adapter_indexed_tool_calls_reasoning_and_canonical_output():
    sse = _chat_sse([
        # Empty role chunk -> filtered
        {
            "id": "c2",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
        },
        # Reasoning + ignored choice 1
        {
            "id": "c2",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [
                {"index": 0, "delta": {"reasoning_content": "思考一下"}, "finish_reason": None},
                {"index": 1, "delta": {"content": "IGNORE_ME"}, "finish_reason": None},
            ],
        },
        # Interleaved tool calls index 0 and index 1
        {
            "id": "c2",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "id": "call_a", "type": "function", "function": {"name": "read_files", "arguments": '{"file_ids":'}}
                        ]
                    },
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "c2",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 1, "id": "call_b", "type": "function", "function": {"name": "search_files", "arguments": '{"query":"剑"}'}}
                        ]
                    },
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "c2",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '["f1"]}'}}
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
        },
    ])

    async def handle(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(api_key="k", base_url="https://mock.invalid/v1", http_client=hc)
        events = [
            ev
            async for ev in ChatCompletionsStreamAdapter().stream_turn(
                ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}], tools=[]),
                provider=_deepseek_provider(),
                client=client,
            )
        ]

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
        {
            "type": "function_call",
            "call_id": "call_a",
            "name": "read_files",
            "arguments": '{"file_ids":["f1"]}',
            "status": "completed",
        },
        {
            "type": "function_call",
            "call_id": "call_b",
            "name": "search_files",
            "arguments": '{"query":"剑"}',
            "status": "completed",
        },
    ]
    assert all(item.get("id") != FAKE_RESPONSES_ID for item in final.output_items)


# ---------------------------------------------------------------------------
# 5. stream_timeouts.py: Phase 1, Phase 2 (yield-excluded), wedged 2s teardown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_timeouts_phase1_ignores_lifecycle_and_empty_deltas():
    async def keepalive_then_stall() -> AsyncIterator[ProviderStreamEvent]:
        yield ResponseStarted()
        await asyncio.sleep(0.03)
        yield TextDelta("")  # empty delta does not count as meaningful progress
        await asyncio.sleep(0.2)
        yield TextDelta("late")

    with pytest.raises(TimeoutError, match="first_event timeout"):
        async for _ in iter_with_stream_timeouts(
            keepalive_then_stall(),
            first_event_timeout_s=0.06,
            idle_timeout_s=1.0,
            provider_name="minimax",
        ):
            pass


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
        fast_upstream(),
        first_event_timeout_s=0.5,
        idle_timeout_s=0.06,
        provider_name="minimax",
    ):
        received.append(ev)
        if isinstance(ev, TextDelta):
            # Sleep > 2x idle_timeout_s inside downstream consumer (simulates DB file save)
            await asyncio.sleep(0.14)

    assert len(received) == 4
    assert isinstance(received[-1], ResponseDone)

    # Now verify genuine upstream silence > idle_timeout_s DOES trigger Phase 2 timeout.
    async def stalled_upstream() -> AsyncIterator[ProviderStreamEvent]:
        yield TextDelta("chunk-1")
        await asyncio.sleep(0.2)
        yield TextDelta("never-reached")

    with pytest.raises(TimeoutError, match="idle timeout"):
        async for _ in iter_with_stream_timeouts(
            stalled_upstream(),
            first_event_timeout_s=0.5,
            idle_timeout_s=0.05,
            provider_name="minimax",
        ):
            pass


@pytest.mark.asyncio
async def test_stream_timeouts_wedged_aclose_uses_detached_bounded_teardown(monkeypatch):
    monkeypatch.setattr(stream_timeouts, "_STREAM_TEARDOWN_TIMEOUT_S", 0.08)
    aclose_called = asyncio.Event()
    never = asyncio.Event()

    class WedgedStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            await never.wait()

        async def aclose(self):
            aclose_called.set()
            await never.wait()

    # 1) On timeout: returns promptly without blocking on wedged aclose()
    t0 = time.monotonic()
    with pytest.raises(TimeoutError, match="first_event timeout"):
        async for _ in iter_with_stream_timeouts(
            WedgedStream(),  # type: ignore[arg-type]
            first_event_timeout_s=0.03,
            idle_timeout_s=0.5,
            provider_name="minimax",
        ):
            pass
    elapsed = time.monotonic() - t0
    assert elapsed < 0.2
    await asyncio.wait_for(aclose_called.wait(), timeout=0.2)

    # 2) On GeneratorExit (caller aclose): also detaches without awaiting inside GeneratorExit
    aclose_called_2 = asyncio.Event()

    class WedgedStream2:
        def __init__(self) -> None:
            self._sent = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._sent:
                self._sent = True
                return TextDelta("hello")
            await never.wait()

        async def aclose(self):
            aclose_called_2.set()
            await never.wait()

    gen = iter_with_stream_timeouts(
        WedgedStream2(),  # type: ignore[arg-type]
        first_event_timeout_s=1.0,
        idle_timeout_s=1.0,
        provider_name="minimax",
    )
    first = await gen.__anext__()
    assert first == TextDelta("hello")
    t1 = time.monotonic()
    await gen.aclose()
    assert time.monotonic() - t1 < 0.1
    await asyncio.wait_for(aclose_called_2.wait(), timeout=0.2)

    # Wait briefly for detached 0.08s teardown tasks to finish cleanly.
    if stream_timeouts._pending_stream_teardowns:
        await asyncio.gather(*list(stream_timeouts._pending_stream_teardowns), return_exceptions=True)
    assert len(stream_timeouts._pending_stream_teardowns) == 0


# ---------------------------------------------------------------------------
# 6. FailoverStreamClient: preamble, reasoning-only failover, two-branch errors, key_cooled
# ---------------------------------------------------------------------------


class _ScriptedAdapter:
    def __init__(self, scripts: dict[str, Any]) -> None:
        self._scripts = scripts
        self.calls: list[str] = []

    async def stream_turn(
        self,
        turn_input: ModelTurnInput,
        *,
        provider: ModelProvider,
        client: Any,
    ) -> AsyncIterator[ProviderStreamEvent]:
        del turn_input, client
        self.calls.append(provider.name)
        script = self._scripts[provider.name]
        for step in script:
            if isinstance(step, BaseException):
                raise step
            yield step


@pytest.mark.asyncio
async def test_failover_preamble_holdback_and_served_callbacks_normal_and_empty(monkeypatch):
    llm_failover.reset_failover_state()
    minimax = _minimax_provider()
    monkeypatch.setattr(llm_failover, "aordered_providers", lambda _sid: asyncio.sleep(0, result=[minimax]))

    served_models: list[str] = []
    served_providers: list[ModelProvider] = []
    adapter = _ScriptedAdapter(
        {
            "minimax": [
                ResponseStarted(),
                ReasoningDelta("想一下"),
                TextDelta("回答"),
                ResponseDone(output_items=[], usage=None, output_capped=False, stop_basis="completed"),
            ]
        }
    )
    fc = FailoverStreamClient(
        "sess-1",
        on_served=served_models.append,
        on_served_provider=served_providers.append,
        adapter_factory=lambda _p: adapter,
        client_factory=lambda _p: object(),
    )

    seen_before_first_yield: list[bool] = []
    events: list[ProviderStreamEvent] = []
    async for ev in fc.stream_turn(ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])):
        seen_before_first_yield.append(bool(served_providers))
        events.append(ev)

    assert events[0] == ResponseStarted()
    # on_served & on_served_provider fired at preamble flush before first event was yielded
    assert seen_before_first_yield[0] is True
    assert served_models == ["MiniMax-M3.1-Flash"]
    assert served_providers == [minimax]
    assert fc.served_provider_name == "minimax"
    assert fc.served_model == "MiniMax-M3.1-Flash"
    assert fc.served_key_slot == KEY_SLOT_PRIMARY
    timing = fc.take_call_timing()
    assert timing is not None and timing.ttft_ms is not None
    assert fc.take_call_timing() is None
    thinking = fc.take_thinking_before_answer()
    assert thinking is not None and thinking[0] == len("想一下") and thinking[1] is not None
    assert fc.take_thinking_before_answer() is None

    # Empty completion (only ResponseStarted, no output delta) still fires on_served & on_served_provider
    served_models.clear()
    served_providers.clear()
    empty_adapter = _ScriptedAdapter({"minimax": [ResponseStarted()]})
    fc2 = FailoverStreamClient(
        "sess-2",
        on_served=served_models.append,
        on_served_provider=served_providers.append,
        adapter_factory=lambda _p: empty_adapter,
        client_factory=lambda _p: object(),
    )
    empty_events = [
        ev
        async for ev in fc2.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
        )
    ]
    assert empty_events == [ResponseStarted()]
    assert served_models == ["MiniMax-M3.1-Flash"]
    assert served_providers == [minimax]


@pytest.mark.asyncio
async def test_failover_reasoning_only_to_deepseek_and_failed_attempt_ledger(
    db_session, monkeypatch
):
    llm_failover.reset_failover_state()
    account = _make_user(db_session, "failover_ledger")
    minimax = _minimax_provider(slot=SLOT_PRIMARY)
    deepseek = _deepseek_provider(slot=SLOT_BACKUP)
    monkeypatch.setattr(llm_providers, "configured_providers", lambda **_kw: [minimax, deepseek])

    conn_err = openai.APIConnectionError(
        message="primary dropped after reasoning",
        request=httpx.Request("POST", "https://mock.invalid/v1/responses"),
    )
    adapter = _ScriptedAdapter(
        {
            "minimax": [ResponseStarted(), ReasoningDelta("主源思考"), conn_err],
            "deepseek": [
                ResponseStarted(),
                TextDelta("备源正文"),
                ResponseDone(
                    output_items=[
                        {
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": "备源正文", "annotations": []}],
                        }
                    ],
                    usage=None,
                ),
            ],
        }
    )
    served_providers: list[ModelProvider] = []
    fc = FailoverStreamClient(
        "sess-reason-fo",
        on_served_provider=served_providers.append,
        usage_attribution=LLMUsageAttribution(user_id=account.id, source="agent"),
        adapter_factory=lambda _p: adapter,
        client_factory=lambda _p: object(),
    )

    events = [
        ev
        async for ev in fc.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "写一段"}])
        )
    ]
    assert adapter.calls == ["minimax", "deepseek"]
    assert any(ev == ReasoningDelta("主源思考") for ev in events)
    assert any(ev == TextDelta("备源正文") for ev in events)
    assert fc.served_provider_name == "deepseek"
    assert fc.served_model == "deepseek-flash"
    assert [p.name for p in served_providers] == ["minimax", "deepseek"]
    assert fc.unrecovered_provider_error is None

    # Allow fire-and-forget ledger task to commit 0-token row for failed primary attempt.
    await asyncio.sleep(0.05)
    db_session.expire_all()
    rows = db_session.exec(select(LLMUsageEvent)).all()
    assert len(rows) == 1
    assert rows[0].model == "MiniMax-M3.1-Flash"
    assert rows[0].outcome == CALL_OUTCOME_ERROR
    assert rows[0].cache_hit_tokens == 0
    assert rows[0].cache_miss_tokens == 0
    assert rows[0].output_tokens == 0


@pytest.mark.asyncio
async def test_failover_skipped_by_deepseek_400_precheck_and_after_answer_propagates(monkeypatch):
    llm_failover.reset_failover_state()
    minimax = _minimax_provider(slot=SLOT_PRIMARY)
    deepseek = _deepseek_provider(slot=SLOT_BACKUP)
    monkeypatch.setattr(llm_providers, "configured_providers", lambda **_kw: [minimax, deepseek])

    conn_err = openai.APIConnectionError(
        message="primary down",
        request=httpx.Request("POST", "https://mock.invalid/v1/responses"),
    )
    adapter = _ScriptedAdapter({"minimax": [conn_err], "deepseek": [TextDelta("should-not-run")]})
    fc = FailoverStreamClient(
        "sess-ds400",
        adapter_factory=lambda _p: adapter,
        client_factory=lambda _p: object(),
    )

    items_missing_reasoning = [
        {"role": "user", "content": "查一下"},
        {"type": "function_call", "call_id": "c1", "name": "read_files", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "{}"},
    ]
    with pytest.raises(openai.APIConnectionError):
        async for _ in fc.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=items_missing_reasoning)
        ):
            pass

    assert adapter.calls == ["minimax"]
    assert fc.unrecovered_provider_error is conn_err

    # After answer output starts (answered=True), failover must NOT occur.
    llm_failover.reset_failover_state()
    stream_err = openai.APIError(
        message="mid-answer fail",
        request=httpx.Request("POST", "https://mock.invalid/v1/responses"),
        body={"error": {"code": "server_error"}},
    )
    adapter2 = _ScriptedAdapter(
        {
            "minimax": [ResponseStarted(), TextDelta("已出正文"), stream_err],
            "deepseek": [TextDelta("should-not-run")],
        }
    )
    fc2 = FailoverStreamClient(
        "sess-after-ans",
        adapter_factory=lambda _p: adapter2,
        client_factory=lambda _p: object(),
    )
    with pytest.raises(openai.APIError):
        async for _ in fc2.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
        ):
            pass
    assert adapter2.calls == ["minimax"]
    assert fc2.unrecovered_provider_error is stream_err


@pytest.mark.asyncio
async def test_failover_two_branch_in_stream_vs_unavailable_and_key_cooled(monkeypatch):
    # Branch A: is_in_stream_error -> apin_session_to_other ONLY (no global circuit count)
    llm_failover.reset_failover_state()
    minimax = _minimax_provider(slot=SLOT_PRIMARY)
    deepseek = _deepseek_provider(slot=SLOT_BACKUP)
    monkeypatch.setattr(llm_providers, "configured_providers", lambda **_kw: [minimax, deepseek])
    monkeypatch.setattr(llm_providers, "other_key", lambda _p: None)

    in_stream_err = openai.APIError(
        message="Responses stream failed (internal_error)",
        request=httpx.Request("POST", "https://mock.invalid/v1/responses"),
        body={"error": {"code": "internal_error"}},
    )
    assert llm_failover.is_provider_unavailable(in_stream_err) is False
    assert llm_failover.is_in_stream_error(in_stream_err) is True

    adapter_a = _ScriptedAdapter(
        {
            "minimax": [ResponseStarted(), in_stream_err],
            "deepseek": [ResponseStarted(), TextDelta("备源接管"), ResponseDone(output_items=[])],
        }
    )
    fc_a = FailoverStreamClient(
        "sess-instream",
        adapter_factory=lambda _p: adapter_a,
        client_factory=lambda _p: object(),
    )
    events_a = [
        ev
        async for ev in fc_a.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
        )
    ]
    assert any(ev == TextDelta("备源接管") for ev in events_a)
    # This session is pinned to backup, while another session still starts on primary (circuit untouched).
    assert (await llm_failover.aordered_providers("sess-instream"))[0].slot == SLOT_BACKUP
    assert (await llm_failover.aordered_providers("other-session"))[0].slot == SLOT_PRIMARY
    assert llm_failover._memory._failures == {}

    # Branch B: is_provider_unavailable (429) on dual-key MiniMax -> key_cooled=True
    # cools primary key, fails over this call to DeepSeek, and PREVENTS arecord_success
    # from pinning the session to DeepSeek!
    llm_failover.reset_failover_state()
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-primary")
    monkeypatch.setenv("MINIMAX_SECONDARY_API_KEY", "sk-secondary")
    monkeypatch.setenv("MINIMAX_SECONDARY_KEY_WEIGHT_PERCENT", "20")
    monkeypatch.undo()  # restore other_key, then re-apply configured_providers
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-primary")
    monkeypatch.setenv("MINIMAX_SECONDARY_API_KEY", "sk-secondary")
    monkeypatch.setenv("MINIMAX_SECONDARY_KEY_WEIGHT_PERCENT", "20")
    monkeypatch.setattr(llm_providers, "configured_providers", lambda **_kw: [minimax, deepseek])

    rate_limit_err = openai.RateLimitError(
        message="rate limited",
        response=httpx.Response(429, request=httpx.Request("POST", "https://mock.invalid/v1/responses")),
        body={"error": {"message": "429"}},
    )
    assert llm_failover.is_provider_unavailable(rate_limit_err) is True

    adapter_b = _ScriptedAdapter(
        {
            "minimax": [rate_limit_err],
            "deepseek": [ResponseStarted(), TextDelta("备源兜底"), ResponseDone(output_items=[])],
        }
    )
    fc_b = FailoverStreamClient(
        "sess-keycool",
        adapter_factory=lambda _p: adapter_b,
        client_factory=lambda _p: object(),
    )
    events_b = [
        ev
        async for ev in fc_b.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
        )
    ]
    assert any(ev == TextDelta("备源兜底") for ev in events_b)
    # Next call for the SAME session stays on MiniMax (switched to secondary key), NOT pinned to DeepSeek!
    next_ordered = await llm_failover.aordered_providers("sess-keycool")
    assert next_ordered[0].slot == SLOT_PRIMARY
    assert next_ordered[0].key_slot == llm_providers.KEY_SLOT_SECONDARY


@pytest.mark.asyncio
async def test_failover_provider_incomplete_error_does_not_failover_or_set_unrecovered(monkeypatch):
    llm_failover.reset_failover_state()
    minimax = _minimax_provider(slot=SLOT_PRIMARY)
    deepseek = _deepseek_provider(slot=SLOT_BACKUP)
    monkeypatch.setattr(llm_providers, "configured_providers", lambda **_kw: [minimax, deepseek])

    inc_err = ProviderIncompleteResponseError("content_filter", "minimax")
    adapter = _ScriptedAdapter({"minimax": [inc_err], "deepseek": [TextDelta("no")]})
    fc = FailoverStreamClient(
        "sess-cf",
        adapter_factory=lambda _p: adapter,
        client_factory=lambda _p: object(),
    )

    with pytest.raises(ProviderIncompleteResponseError):
        async for _ in fc.stream_turn(
            ModelTurnInput(system_prompt="SYS", items=[{"role": "user", "content": "hi"}])
        ):
            pass

    assert adapter.calls == ["minimax"]
    assert fc.unrecovered_provider_error is None
    assert adapter_for_provider(minimax).__class__ is ResponsesStreamAdapter
    assert adapter_for_provider(deepseek).__class__ is ChatCompletionsStreamAdapter
