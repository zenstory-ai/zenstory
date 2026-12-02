"""Permanent byte-level KV Prefix Cache golden tests for the native agent wire layer.

The fixture ``fixtures/wire_parity_golden.json`` freezes the exact raw UTF-8
``httpx.Request.content`` bytes captured from ``openai-agents 0.21.1`` and proven
100% byte-for-byte identical to ``agent.runtime.wire.ItemWireConverter``,
``ResponsesStreamAdapter``, ``ChatCompletionsStreamAdapter``, and
``agent.loop.compaction``.

This test module has ZERO legacy SDK imports so it remains a permanent
KV-prefix regression gate after ``openai-agents`` is removed.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import AsyncOpenAI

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
from agent.core.usage import agent_usage_attribution
from agent.loop import compaction
from agent.loop.history import LoopHistory
from agent.runtime.adapters import ChatCompletionsStreamAdapter, ResponsesStreamAdapter
from agent.runtime.types import ModelTurnInput
from agent.runtime.wire import FAKE_RESPONSES_ID, ItemWireConverter
from config import agent_runtime
from models.llm_usage import LLM_USAGE_SOURCE_AGENT
from utils.request_context import bind_request_context, reset_request_context

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "wire_parity_golden.json"
GOLDEN_DATA: dict[str, Any] = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
INPUTS: dict[str, Any] = GOLDEN_DATA["inputs"]
GOLDEN: dict[str, Any] = GOLDEN_DATA["golden"]


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _minimax_provider() -> ModelProvider:
    return ModelProvider(
        slot=SLOT_PRIMARY,
        kind=MINIMAX,
        model="MiniMax-M3.1-Flash",
        api_key="sk-mm-golden",
        base_url="https://mock.invalid/v1",
        reasoning_effort="high",
        key_slot=KEY_SLOT_PRIMARY,
        api_surface=API_SURFACE_RESPONSES,
    )


def _deepseek_provider() -> ModelProvider:
    return ModelProvider(
        slot=SLOT_BACKUP,
        kind=DEEPSEEK,
        model="deepseek-flash",
        api_key="sk-ds-golden",
        base_url="https://mock.invalid/v1",
        reasoning_effort=None,
        key_slot=KEY_SLOT_PRIMARY,
        api_surface=API_SURFACE_CHAT_COMPLETIONS,
    )


def _responses_completed_sse(summary_text: str) -> str:
    response_obj = {
        "id": "resp_golden_1",
        "created_at": 1.0,
        "model": "MiniMax-M3.1-Flash",
        "object": "response",
        "output": [
            {
                "id": "msg_golden_1",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": summary_text, "annotations": []}],
            }
        ],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "status": "completed",
        "usage": {
            "input_tokens": 1000,
            "input_tokens_details": {"cached_tokens": 900},
            "output_tokens": 40,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 1040,
        },
    }
    events = [
        {"type": "response.created", "sequence_number": 0, "response": response_obj},
        {
            "type": "response.output_text.delta",
            "sequence_number": 1,
            "item_id": "msg_golden_1",
            "output_index": 0,
            "content_index": 0,
            "delta": summary_text,
            "logprobs": [],
        },
        {"type": "response.completed", "sequence_number": 2, "response": response_obj},
    ]
    return "".join(f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n" for ev in events)


async def _capture_responses_adapter_bytes(
    *,
    system_prompt: str,
    items: list[dict[str, Any]],
    session_id: str,
    max_output_tokens: int,
) -> tuple[str, bytes]:
    captured: list[tuple[str, bytes]] = []

    async def handle(req: httpx.Request) -> httpx.Response:
        captured.append((req.url.path, req.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_responses_completed_sse("已收到。"),
        )

    turn_input = ModelTurnInput(
        system_prompt=system_prompt,
        items=items,
        temperature=1.0,
        top_p=0.95,
        max_output_tokens=max_output_tokens,
        session_id=session_id,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(
            api_key="k",
            base_url="https://mock.invalid/v1",
            http_client=hc,
            max_retries=0,
        )
        async for _ in ResponsesStreamAdapter().stream_turn(
            turn_input, provider=_minimax_provider(), client=client
        ):
            pass

    assert len(captured) == 1
    return captured[0]


async def _capture_chat_adapter_bytes(
    *,
    system_prompt: str,
    items: list[dict[str, Any]],
    session_id: str,
    max_output_tokens: int,
) -> tuple[str, bytes]:
    captured: list[tuple[str, bytes]] = []

    minimal_chat_sse = (
        "data: "
        + json.dumps(
            {
                "id": "chatcmpl-golden-stub",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "deepseek-flash",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "已收到。"}, "finish_reason": "stop"}],
            },
            ensure_ascii=False,
        )
        + "\n\ndata: [DONE]\n\n"
    )

    async def handle(req: httpx.Request) -> httpx.Response:
        captured.append((req.url.path, req.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=minimal_chat_sse,
        )

    turn_input = ModelTurnInput(
        system_prompt=system_prompt,
        items=items,
        temperature=1.0,
        top_p=0.95,
        max_output_tokens=max_output_tokens,
        session_id=session_id,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(
            api_key="k",
            base_url="https://mock.invalid/v1",
            http_client=hc,
            max_retries=0,
        )
        async for _ in ChatCompletionsStreamAdapter().stream_turn(
            turn_input, provider=_deepseek_provider(), client=client
        ):
            pass

    assert len(captured) == 1
    return captured[0]


@pytest.mark.unit
def test_golden_fixture_checksums_and_schema_integrity():
    assert GOLDEN_DATA["schema_version"] == 1
    assert GOLDEN_DATA["frozen_from_sdk_version"].startswith("openai-agents 0.21")
    for name, entry in GOLDEN.items():
        raw_text = entry.get("raw_body_utf8") if "raw_body_utf8" in entry else entry["raw_utf8"]
        assert _sha256(raw_text.encode("utf-8")) == entry["sha256"], f"checksum mismatch in {name}"


@pytest.mark.unit
def test_tools_json_matches_frozen_golden_bytes_both_surfaces():
    # MiniMax /v1/responses tools
    expected_resp_bytes = GOLDEN["minimax_responses_tools"]["raw_utf8"].encode("utf-8")
    wire_resp = ItemWireConverter.serialize_tools_responses()
    comp_resp = compaction._responses_tools()
    wire_resp_bytes = json.dumps(wire_resp, ensure_ascii=False).encode("utf-8")
    comp_resp_bytes = json.dumps(comp_resp, ensure_ascii=False).encode("utf-8")

    assert wire_resp_bytes == expected_resp_bytes
    assert comp_resp_bytes == expected_resp_bytes
    assert _sha256(wire_resp_bytes) == GOLDEN["minimax_responses_tools"]["sha256"]
    assert all(
        list(tool.keys()) == ["name", "parameters", "strict", "type", "description"]
        and tool["strict"] is False
        for tool in wire_resp
    )

    # DeepSeek /v1/chat/completions tools
    expected_chat_bytes = GOLDEN["deepseek_chat_tools"]["raw_utf8"].encode("utf-8")
    wire_chat = ItemWireConverter.serialize_tools_chat()
    comp_chat = compaction._chat_tools()
    wire_chat_bytes = json.dumps(wire_chat, ensure_ascii=False).encode("utf-8")
    comp_chat_bytes = json.dumps(comp_chat, ensure_ascii=False).encode("utf-8")

    assert wire_chat_bytes == expected_chat_bytes
    assert comp_chat_bytes == expected_chat_bytes
    assert _sha256(wire_chat_bytes) == GOLDEN["deepseek_chat_tools"]["sha256"]
    assert all(
        list(tool.keys()) == ["type", "function"]
        and list(tool["function"].keys()) == ["name", "description", "parameters", "strict"]
        and tool["function"]["strict"] is False
        for tool in wire_chat
    )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_minimax_responses_multi_turn_with_stage1_archive_matches_golden_bytes():
    # Prove deterministic Stage 1 tool_archive reproduces the exact frozen archived items.
    raw_items = INPUTS["raw_minimax_history_items"]
    stage1 = compaction.archive_old_tool_results(
        LoopHistory(
            items=raw_items,
            last_prompt_tokens=320_000,
            last_message_id="msg-golden-10",
            author_messages=[
                "请先读第一章并核对大纲，然后准备写第二章。",
                "好的，开始写第2章。",
            ],
        ),
        keep_recent_turns=1,
        min_output_chars=2000,
        min_savings_tokens=1,
        compact_at_tokens=400_000,
    )
    assert stage1.admitted is True
    assert stage1.archived_count == 1
    assert stage1.items == INPUTS["minimax_archived_items"]

    path, raw_bytes = await _capture_responses_adapter_bytes(
        system_prompt=INPUTS["system_prompt"],
        items=stage1.items,
        session_id=INPUTS["session_id_minimax"],
        max_output_tokens=INPUTS["max_output_tokens"],
    )
    golden = GOLDEN["minimax_responses_multi_turn"]
    assert path == golden["path"]
    assert raw_bytes == golden["raw_body_utf8"].encode("utf-8")
    assert _sha256(raw_bytes) == golden["sha256"]

    parsed = json.loads(raw_bytes)
    assert parsed["store"] is False
    assert parsed["prompt_cache_key"] == "zs:sess-golden-minimax-01"
    assert parsed["reasoning"] == {"effort": "high"}
    assert "tool_choice" not in parsed
    encrypted = [it["encrypted_content"] for it in parsed["input"] if it.get("type") == "reasoning"]
    assert encrypted == ["enc_mm_opaque_blob_turn1_v1", "enc_mm_opaque_blob_turn2_v1"]
    archived_receipt = json.loads(parsed["input"][4]["output"])
    assert archived_receipt["archived"] is True
    assert archived_receipt["tool_name"] == "read_files"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_minimax_responses_stage2_compaction_matches_golden_bytes_and_kv_prefix(monkeypatch):
    monkeypatch.setattr(agent_runtime, "AGENT_LOOP_TOOL_ARCHIVE_ENABLED", False)
    provider = _minimax_provider()
    monkeypatch.setattr(llm_failover, "aordered_providers", AsyncMock(return_value=[provider]))
    monkeypatch.setattr(llm_failover, "arecord_success", AsyncMock())

    captured: list[tuple[str, bytes]] = []

    async def handle(req: httpx.Request) -> httpx.Response:
        captured.append((req.url.path, req.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_responses_completed_sse("## 交接摘要\n- 已完成第1章并核对大纲"),
        )

    history = LoopHistory(
        items=INPUTS["minimax_archived_items"],
        last_prompt_tokens=320_000,
        last_message_id="msg-golden-10",
        author_messages=["请先读第一章并核对大纲，然后准备写第二章。", "好的，开始写第2章。"],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(
            api_key="k",
            base_url="https://mock.invalid/v1",
            http_client=hc,
            max_retries=0,
        )
        monkeypatch.setattr(llm_providers, "get_async_client", lambda _p: client)
        outcome = await compaction.compact_history(
            history,
            system_prompt=INPUTS["system_prompt"],
            session_id=INPUTS["session_id_minimax"],
        )

    assert outcome.record is not None
    assert len(captured) == 1
    path, raw_bytes = captured[0]
    golden = GOLDEN["minimax_responses_stage2_compaction"]
    assert path == golden["path"]
    assert raw_bytes == golden["raw_body_utf8"].encode("utf-8")
    assert _sha256(raw_bytes) == golden["sha256"]

    # KV prefix identity with main loop ResponsesStreamAdapter request
    main_body = json.loads(GOLDEN["minimax_responses_multi_turn"]["raw_body_utf8"])
    comp_body = json.loads(raw_bytes)
    assert comp_body["instructions"] == main_body["instructions"]
    assert comp_body["prompt_cache_key"] == main_body["prompt_cache_key"]
    assert comp_body["store"] is False
    assert comp_body["stream"] is True
    assert json.dumps(comp_body["tools"], ensure_ascii=False) == json.dumps(
        main_body["tools"], ensure_ascii=False
    )
    assert json.dumps(comp_body["input"][:-1], ensure_ascii=False) == json.dumps(
        main_body["input"], ensure_ascii=False
    )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_deepseek_chat_multi_turn_matches_golden_bytes():
    path, raw_bytes = await _capture_chat_adapter_bytes(
        system_prompt=INPUTS["system_prompt"],
        items=INPUTS["deepseek_multi_turn_items"],
        session_id=INPUTS["session_id_deepseek"],
        max_output_tokens=INPUTS["max_output_tokens"],
    )
    golden = GOLDEN["deepseek_chat_multi_turn"]
    assert path == golden["path"]
    assert raw_bytes == golden["raw_body_utf8"].encode("utf-8")
    assert _sha256(raw_bytes) == golden["sha256"]

    parsed = json.loads(raw_bytes)
    assert "store" not in parsed
    assert "prompt_cache_key" not in parsed
    assert parsed["stream"] is True
    assert parsed["stream_options"] == {"include_usage": True}
    assert list(parsed["messages"][0].keys()) == ["content", "role"]
    assert all(tool["function"]["strict"] is False for tool in parsed["tools"])

    # Turn 1: Responses reasoning replayed onto tool-only assistant message with JSON null content
    turn1_asst = parsed["messages"][2]
    assert turn1_asst["role"] == "assistant"
    assert turn1_asst["content"] is None
    assert turn1_asst["reasoning_content"] == "来自 Responses 历史的思考：先并行读取两个文件。"
    assert [tc["id"] for tc in turn1_asst["tool_calls"]] == ["call_ds_1", "call_ds_2"]

    # Turn 2: Chat summary reasoning replayed onto text assistant message
    turn2_asst = parsed["messages"][5]
    assert turn2_asst["role"] == "assistant"
    assert turn2_asst["content"] == "已核对完毕，发现一处错别字。"
    assert turn2_asst["reasoning_content"] == "来自 Chat Completions 历史的思考：文件已读完，准备回复。"

    # Turn 3: Chat summary reasoning replayed onto tool-only assistant message with JSON null content
    turn3_asst = parsed["messages"][7]
    assert turn3_asst["role"] == "assistant"
    assert turn3_asst["content"] is None
    assert turn3_asst["reasoning_content"] == "调用 edit_file 修正错别字。"
    assert [tc["id"] for tc in turn3_asst["tool_calls"]] == ["call_ds_3"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_deepseek_chat_stage2_compaction_matches_golden_bytes_and_kv_prefix(monkeypatch):
    monkeypatch.setattr(agent_runtime, "AGENT_LOOP_TOOL_ARCHIVE_ENABLED", False)
    provider = _deepseek_provider()
    monkeypatch.setattr(llm_failover, "aordered_providers", AsyncMock(return_value=[provider]))
    monkeypatch.setattr(llm_failover, "arecord_success", AsyncMock())

    captured: list[tuple[str, bytes]] = []

    async def handle(req: httpx.Request) -> httpx.Response:
        captured.append((req.url.path, req.content))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-golden-c2",
                "object": "chat.completion",
                "created": 1,
                "model": "deepseek-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "## 交接摘要\n- 已修正错别字"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 30, "total_tokens": 1030},
            },
        )

    history = LoopHistory(
        items=INPUTS["deepseek_multi_turn_items"],
        last_prompt_tokens=320_000,
        last_message_id="msg-golden-ds-10",
        author_messages=["帮我检查第一章和大纲，并修改错别字。", "请直接用 edit_file 改掉。"],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as hc:
        client = AsyncOpenAI(
            api_key="k",
            base_url="https://mock.invalid/v1",
            http_client=hc,
            max_retries=0,
        )
        monkeypatch.setattr(llm_providers, "get_async_client", lambda _p: client)
        outcome = await compaction.compact_history(
            history,
            system_prompt=INPUTS["system_prompt"],
            session_id=INPUTS["session_id_deepseek"],
        )

    assert outcome.record is not None
    assert len(captured) == 1
    path, raw_bytes = captured[0]
    golden = GOLDEN["deepseek_chat_stage2_compaction"]
    assert path == golden["path"]
    assert raw_bytes == golden["raw_body_utf8"].encode("utf-8")
    assert _sha256(raw_bytes) == golden["sha256"]

    # KV prefix identity with main loop ChatCompletionsStreamAdapter request
    main_body = json.loads(GOLDEN["deepseek_chat_multi_turn"]["raw_body_utf8"])
    comp_body = json.loads(raw_bytes)
    assert json.dumps(comp_body["tools"], ensure_ascii=False) == json.dumps(
        main_body["tools"], ensure_ascii=False
    )
    assert json.dumps(comp_body["messages"][:-1], ensure_ascii=False) == json.dumps(
        main_body["messages"], ensure_ascii=False
    )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_cross_surface_failover_responses_history_to_deepseek_chat_matches_golden_bytes():
    items = INPUTS["cross_responses_to_deepseek_items"]
    snapshot = json.dumps(items, ensure_ascii=False)

    assert ItemWireConverter.rejects_missing_tool_turn_reasoning(_deepseek_provider(), items) is False

    path, raw_bytes = await _capture_chat_adapter_bytes(
        system_prompt=INPUTS["system_prompt"],
        items=items,
        session_id=INPUTS["session_id_cross"],
        max_output_tokens=INPUTS["max_output_tokens"],
    )
    # Input history must never be mutated in place.
    assert json.dumps(items, ensure_ascii=False) == snapshot

    golden = GOLDEN["cross_surface_responses_to_deepseek_chat"]
    assert path == golden["path"]
    assert raw_bytes == golden["raw_body_utf8"].encode("utf-8")
    assert _sha256(raw_bytes) == golden["sha256"]

    parsed = json.loads(raw_bytes)
    assert "store" not in parsed
    assert "prompt_cache_key" not in parsed
    assert "encrypted_content" not in raw_bytes.decode("utf-8")
    tool_turn = parsed["messages"][2]
    assert tool_turn["role"] == "assistant"
    assert tool_turn["content"] is None
    assert tool_turn["reasoning_content"] == "先调用 search_files 查找设定集文件。"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_cross_surface_rolling_deploy_legacy_chat_history_to_minimax_responses_matches_golden_bytes():
    items = INPUTS["cross_legacy_chat_to_minimax_items"]
    snapshot = json.dumps(items, ensure_ascii=False)

    path, raw_bytes = await _capture_responses_adapter_bytes(
        system_prompt=INPUTS["system_prompt"],
        items=items,
        session_id=INPUTS["session_id_cross"],
        max_output_tokens=INPUTS["max_output_tokens"],
    )
    assert json.dumps(items, ensure_ascii=False) == snapshot

    golden = GOLDEN["cross_surface_legacy_chat_to_minimax_responses"]
    assert path == golden["path"]
    assert raw_bytes == golden["raw_body_utf8"].encode("utf-8")
    assert _sha256(raw_bytes) == golden["sha256"]

    parsed = json.loads(raw_bytes)
    assert FAKE_RESPONSES_ID not in raw_bytes.decode("utf-8")
    assert "provider_data" not in raw_bytes.decode("utf-8")
    # Valid Responses reasoning preserved verbatim; legacy synthetic Chat reasoning dropped.
    reasoning_items = [it for it in parsed["input"] if it.get("type") == "reasoning"]
    assert len(reasoning_items) == 1
    assert reasoning_items[0]["encrypted_content"] == "enc_preserve_verbatim_123"

    # Compaction _responses_input shares the exact same sanitized prefix.
    comp_prefix = compaction._responses_input(items)[:-1]
    assert json.dumps(comp_prefix, ensure_ascii=False) == json.dumps(
        parsed["input"], ensure_ascii=False
    )

    # Native Chat synthetic reasoning (no provider_data and no encrypted_content) is also dropped.
    native_chat_items = [
        {"role": "user", "content": "hi"},
        {"type": "reasoning", "summary": [{"type": "summary_text", "text": "原生 Chat 思考"}]},
        {"role": "assistant", "content": "答复"},
    ]
    assert compaction._responses_input(native_chat_items)[:-1] == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "答复"},
    ]


@pytest.mark.unit
def test_agent_usage_attribution_reads_request_context_and_run_id():
    tokens = bind_request_context(agent_run_id="run-golden-42")
    try:
        ctx = SimpleNamespace(user_id="user-1", project_id="proj-1")
        attr = agent_usage_attribution(ctx)
        assert attr.user_id == "user-1"
        assert attr.project_id == "proj-1"
        assert attr.source == LLM_USAGE_SOURCE_AGENT
        assert attr.correlation_id == "run-golden-42"

        anon = agent_usage_attribution(None)
        assert anon.user_id is None
        assert anon.project_id is None
        assert anon.source == LLM_USAGE_SOURCE_AGENT
        assert anon.correlation_id == "run-golden-42"
    finally:
        reset_request_context(tokens)
