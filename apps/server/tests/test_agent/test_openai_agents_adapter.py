"""Tests for the native ZenStory writing-agent runtime adapter & runner."""

import asyncio
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _reset_model_cache():
    from agent.core.llm_failover import reset_failover_state
    from agent.core.llm_providers import reset_provider_client_cache

    reset_provider_client_cache()
    reset_failover_state()
    yield
    reset_provider_client_cache()
    reset_failover_state()


@pytest.mark.unit
def test_primary_provider_requires_its_api_key(monkeypatch):
    from agent.core.llm_providers import primary_provider

    monkeypatch.delenv("LLM_PRIMARY_PROVIDER", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        primary_provider()


@pytest.mark.unit
def test_every_run_sends_the_same_tool_list():
    """The tool list precedes the conversation in the request: if it changes, nothing after it is a cache hit."""
    from agent.runtime.guards.repeat_read_guard import RepeatReadGuard
    from agent.runtime.guards.tool_failure_breaker import ToolFailureBreaker
    from agent.runtime.tool_executor import ToolExecutor
    from agent.runtime.wire import ItemWireConverter

    first_resp = ItemWireConverter.serialize_tools_responses()
    later_resp = ItemWireConverter.serialize_tools_responses()
    first_chat = ItemWireConverter.serialize_tools_chat()
    later_chat = ItemWireConverter.serialize_tools_chat()

    assert json.dumps(later_resp, ensure_ascii=False) == json.dumps(first_resp, ensure_ascii=False)
    assert json.dumps(later_chat, ensure_ascii=False) == json.dumps(first_chat, ensure_ascii=False)
    assert all(tool["strict"] is False for tool in first_resp)
    assert all(tool["function"]["strict"] is False for tool in first_chat)

    executor = ToolExecutor(failure_breaker=ToolFailureBreaker(), read_guard=RepeatReadGuard())
    assert executor.allowed_tool_names == frozenset(t["name"] for t in first_resp)


@pytest.mark.asyncio
@pytest.mark.unit
async def test_invoke_project_tool_returns_mcp_text():
    from agent.runtime.tool_executor import invoke_project_tool

    async def fake_tool(args):
        return {"content": [{"type": "text", "text": json.dumps({"status": "success", "args": args})}]}

    with patch.dict("agent.runtime.tool_executor.TOOL_FUNCTIONS", {"demo_tool": fake_tool}, clear=True):
        result_text = await invoke_project_tool("demo_tool", '{"x": 1}')

    assert json.loads(result_text) == {"status": "success", "args": {"x": 1}}


@pytest.mark.unit
def test_normalize_messages_for_agent_omits_thinking_blocks():
    from agent.runtime.runner import normalize_messages_for_agent

    messages = normalize_messages_for_agent(
        [
            {"role": "user", "content": "写一章"},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "internal"},
                    {"type": "text", "text": "正文"},
                ],
                "usage": {"input_tokens": 1},
            },
            {"role": "tool", "content": "ignored"},
        ]
    )

    assert messages == [
        {"role": "user", "content": "写一章"},
        {"role": "assistant", "content": "正文"},
    ]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_maps_text_tool_and_message_end(monkeypatch):
    from agent.core.workflow_events import StreamEventType
    from agent.runtime import tool_executor
    from agent.runtime.runner import run_native_streaming_agent
    from agent.runtime.types import ResponseDone, TextDelta

    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)
    result_text = json.dumps({"status": "success", "data": [{"id": "f1", "title": "第一章"}]}, ensure_ascii=False)

    async def fake_invoke(_name: str, _raw_args: str, **_kw) -> str:
        return result_text

    monkeypatch.setattr(tool_executor, "invoke_project_tool", fake_invoke)

    turn = 0

    class _ScriptedClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, _turn_input):
            nonlocal turn
            turn += 1
            if turn == 1:
                yield TextDelta(delta="正文")
                yield ResponseDone(
                    output_items=[
                        {
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": "正文", "annotations": []}],
                        },
                        {
                            "type": "function_call",
                            "call_id": "call-1",
                            "name": "query_files",
                            "arguments": json.dumps({"id": "f1"}, ensure_ascii=False),
                            "status": "completed",
                        },
                    ]
                )
            else:
                yield ResponseDone(
                    output_items=[
                        {
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": "完成", "annotations": []}],
                        }
                    ]
                )

    state = {"user_message": "写一章", "messages": [], "system_prompt": "base"}
    events = [
        event
        async for event in run_native_streaming_agent(
            state=state,
            agent_type="writer",
            system_prompt="system",
            model_client=_ScriptedClient(),
        )
    ]

    assert [event.type for event in events] == [
        StreamEventType.MESSAGE_START,
        StreamEventType.TEXT,
        StreamEventType.TOOL_USE,
        StreamEventType.TOOL_RESULT,
        StreamEventType.MESSAGE_END,
    ]
    assert events[1].data["text"] == "正文"
    assert events[2].data["name"] == "query_files"
    assert state["run_items"][-1]["role"] == "assistant"
    assert state["run_items"][-1]["content"][0]["text"] == "完成"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_closes_upstream_stream_when_consumer_closes_before_stream_exhaustion(monkeypatch):
    from agent.core.workflow_events import StreamEventType
    from agent.runtime.runner import run_native_streaming_agent
    from agent.runtime.types import ResponseDone, TextDelta

    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)
    upstream_closed = False

    class _SlowClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, _turn_input):
            nonlocal upstream_closed
            try:
                yield TextDelta(delta="半截正文")
                yield ResponseDone(output_items=[])
            finally:
                upstream_closed = True

    event_stream = run_native_streaming_agent(
        state={"user_message": "写一章", "messages": [], "system_prompt": "base"},
        agent_type="writer",
        system_prompt="system",
        model_client=_SlowClient(),
    )

    assert (await anext(event_stream)).type == StreamEventType.MESSAGE_START
    assert (await anext(event_stream)).type == StreamEventType.TEXT
    await event_stream.aclose()
    # GeneratorExit detaches teardown to background task so it never awaits inline.
    await asyncio.sleep(0)
    assert upstream_closed is True


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_detaches_wedged_upstream_aclose_on_consumer_close(monkeypatch):
    """When consumer closes mid-stream and upstream aclose() hangs, aclose() returns promptly via detached teardown."""
    from agent.core.workflow_events import StreamEventType
    from agent.runtime import stream_timeouts
    from agent.runtime.runner import run_native_streaming_agent
    from agent.runtime.types import TextDelta

    monkeypatch.setattr(stream_timeouts, "_STREAM_TEARDOWN_TIMEOUT_S", 0.08)
    aclose_started = asyncio.Event()

    class _WedgedStream:
        def __init__(self) -> None:
            self._yielded = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._yielded:
                self._yielded = True
                return TextDelta(delta="半截正文")
            await asyncio.sleep(10.0)

        async def aclose(self):
            aclose_started.set()
            await asyncio.sleep(10.0)

    class _WedgedClient:
        served_model = "deepseek-flash"

        def stream_turn(self, _turn_input):
            return _WedgedStream()

    event_stream = run_native_streaming_agent(
        state={"user_message": "写一章", "messages": [], "system_prompt": "base"},
        agent_type="writer",
        system_prompt="system",
        model_client=_WedgedClient(),
    )

    assert (await anext(event_stream)).type == StreamEventType.MESSAGE_START
    assert (await anext(event_stream)).type == StreamEventType.TEXT
    started = time.monotonic()
    await event_stream.aclose()
    assert time.monotonic() - started < 0.3
    await asyncio.wait_for(aclose_started.wait(), timeout=0.5)
    await asyncio.sleep(0.12)
    assert not stream_timeouts._pending_stream_teardowns


@pytest.mark.unit
def test_parse_mcp_tool_payload_skips_unusable_entries_before_valid_json():
    from agent.runtime.guards.events import parse_mcp_tool_payload

    payload = {
        "content": [
            {"type": "text", "text": ""},
            {"type": "text", "text": "not-json"},
            {"type": "text", "text": '{"status":"success"}'},
        ]
    }

    assert parse_mcp_tool_payload(payload) == {"status": "success"}


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_consumes_steering_at_tool_output_boundary(monkeypatch):
    """工具输出边界必须消费 steering：向前端发确认事件，并把内容写入 state['pending_steering']。"""
    from agent.core.workflow_events import StreamEventType
    from agent.runtime import tool_executor
    from agent.runtime.runner import run_native_streaming_agent
    from agent.runtime.types import ResponseDone, TextDelta

    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)

    async def fake_invoke(_name: str, _raw_args: str, **_kw) -> str:
        return json.dumps({"status": "success", "data": []}, ensure_ascii=False)

    monkeypatch.setattr(tool_executor, "invoke_project_tool", fake_invoke)

    turn = 0

    class _ToolThenTextClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, _turn_input):
            nonlocal turn
            turn += 1
            if turn == 1:
                yield ResponseDone(
                    output_items=[
                        {
                            "type": "function_call",
                            "call_id": "call-1",
                            "name": "query_files",
                            "arguments": json.dumps({"query": "第一章"}, ensure_ascii=False),
                            "status": "completed",
                        }
                    ]
                )
            else:
                yield TextDelta(delta="正文")
                yield ResponseDone(
                    output_items=[
                        {
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": "正文", "annotations": []}],
                        }
                    ]
                )

    steering_calls = {"n": 0}

    async def fake_get_steering_messages():
        steering_calls["n"] += 1
        # 第 1 次：run 开始前的初始注入（队列为空）；
        # 第 2 次：工具输出边界（用户在生成期间发来了引导）。
        if steering_calls["n"] == 2:
            return [{"id": "steer-1", "content": "改成第一人称"}]
        return []

    state = {"user_message": "写一章", "messages": [], "system_prompt": "base"}
    events = [
        event
        async for event in run_native_streaming_agent(
            state=state,
            agent_type="writer",
            system_prompt="system",
            get_steering_messages=fake_get_steering_messages,
            model_client=_ToolThenTextClient(),
        )
    ]

    assert steering_calls["n"] >= 2, "工具输出边界必须轮询 steering 队列"

    type_values = [getattr(event.type, "value", "") for event in events]
    message_start_idx = type_values.index(StreamEventType.MESSAGE_START.value)
    steering_indexes = [
        idx for idx, value in enumerate(type_values) if value == "steering_received"
    ]
    assert steering_indexes, "消费到的 steering 必须向前端发确认事件"
    assert all(idx > message_start_idx for idx in steering_indexes)
    assert events[steering_indexes[0]].data["preview"] == "改成第一人称"

    # run 结束后引导内容记入 state["pending_steering"]，供下一次续跑注入模型
    assert state["pending_steering"] == ["改成第一人称"]


def _wait_until_serving(host: str, port: int, timeout: float = 5.0) -> None:
    """Block until the local server accepts a TCP connection (or timeout)."""
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return
        except OSError as exc:  # not listening yet
            last_err = exc
            time.sleep(0.02)
    raise AssertionError(f"local test server never started listening on {host}:{port}: {last_err}")


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_streams_through_openai_compatible_http_endpoint(monkeypatch):
    """Exercise native runner + FailoverStreamClient + AsyncOpenAI + SSE wiring without calling an external LLM."""
    from agent.core.llm_providers import reset_provider_client_cache
    from agent.core.workflow_events import StreamEventType
    from agent.runtime.runner import run_native_streaming_agent

    requests: list[dict] = []
    server_errors: list[str] = []

    class LocalChatCompletionsHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002
            return

        def do_POST(self):
            try:
                request_length = int(self.headers.get("content-length") or "0")
                body = json.loads(self.rfile.read(request_length) or b"{}")
                requests.append(body)

                if self.path != "/chat/completions":
                    raise AssertionError(f"unexpected path: {self.path}")
                if body.get("model") != "deepseek-flash":
                    raise AssertionError(f"unexpected model: {body.get('model')}")
                if body.get("stream") is not True:
                    raise AssertionError("expected streaming request")

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()

                chunks = [
                    {
                        "id": "chatcmpl-local",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "deepseek-flash",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": ""},
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-local",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "deepseek-flash",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "本地"},
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-local",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "deepseek-flash",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "smoke"},
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-local",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "deepseek-flash",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 3,
                            "completion_tokens": 2,
                            "total_tokens": 5,
                        },
                    },
                ]
                for chunk in chunks:
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except Exception as exc:  # pragma: no cover - surfaced via assertion below
                server_errors.append(f"{type(exc).__name__}: {exc}")
                self.send_response(500)
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), LocalChatCompletionsHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _wait_until_serving("127.0.0.1", port)

    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "deepseek")
    monkeypatch.delenv("LLM_BACKUP_PROVIDER", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-local-test-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)
    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)
    reset_provider_client_cache()

    state = {"user_message": "请输出 smoke", "messages": [], "system_prompt": "base"}
    try:
        events = [
            event
            async for event in run_native_streaming_agent(
                state=state,
                agent_type="writer",
                system_prompt="你是测试助手",
            )
        ]
    finally:
        server.shutdown()
        server.server_close()
        await asyncio.to_thread(thread.join, 1)
        reset_provider_client_cache()

    assert server_errors == []
    assert requests, (
        "local OpenAI-compatible endpoint was not called. "
        f"event_types={[getattr(e, 'type', None) for e in events]}; "
        f"event_data={[getattr(e, 'data', None) for e in events][:6]}"
    )
    assert requests[0]["model"] == "deepseek-flash"
    assert [event.type for event in events] == [
        StreamEventType.MESSAGE_START,
        StreamEventType.TEXT,
        StreamEventType.TEXT,
        StreamEventType.MESSAGE_END,
    ]
    assert events[0].data == {"model": "deepseek-flash", "agent_type": "writer"}
    assert "".join(event.data.get("text", "") for event in events) == "本地smoke"
    assert state["run_items"], "完成的原生 run 必须把 wire-format items 写进 state['run_items']"
    assert "本地smoke" in json.dumps(state["run_items"], ensure_ascii=False)


@pytest.mark.unit
def test_normalize_omits_tool_use_and_tool_result_blocks():
    """Replayed history must not leak raw tool JSON as prose/user messages (review #1)."""
    from agent.runtime.runner import normalize_messages_for_agent

    messages = normalize_messages_for_agent(
        [
            {"role": "user", "content": "写第一章"},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "我来创建章节文件。"},
                    {
                        "type": "tool_use",
                        "id": "call_1",
                        "name": "create_file",
                        "input": {"title": "第一章", "content": "secret"},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "call_1", "content": '{"id":"f1"}'},
                ],
            },
        ]
    )

    # Only the user request and the assistant's prose survive; tool calls/results are dropped.
    assert messages == [
        {"role": "user", "content": "写第一章"},
        {"role": "assistant", "content": "我来创建章节文件。"},
    ]
    blob = str(messages)
    assert "create_file" not in blob and "secret" not in blob
    assert "工具调用" not in blob and "工具结果" not in blob


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_wires_intra_run_trimmer_and_runs_tools_sequentially(monkeypatch):
    """Native runner invokes IntraRunToolOutputTrimmer on every call and runs tool calls sequentially (concurrency=1)."""
    from agent.runtime import tool_executor
    from agent.runtime.guards.intra_run_trimmer import IntraRunToolOutputTrimmer
    from agent.runtime.runner import run_native_streaming_agent
    from agent.runtime.types import ResponseDone

    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)

    trim_calls = 0
    orig_trim = IntraRunToolOutputTrimmer.trim_items

    def spy_trim(self, items, *, instructions_chars=0):
        nonlocal trim_calls
        trim_calls += 1
        return orig_trim(self, items, instructions_chars=instructions_chars)

    monkeypatch.setattr(IntraRunToolOutputTrimmer, "trim_items", spy_trim)

    active = 0
    max_concurrent = 0
    order: list[str] = []

    async def fake_invoke(_name: str, raw_args: str, **_kw) -> str:
        nonlocal active, max_concurrent
        active += 1
        max_concurrent = max(max_concurrent, active)
        tag = json.loads(raw_args)["file_ids"][0]
        order.append(f"start:{tag}")
        await asyncio.sleep(0.01)
        order.append(f"end:{tag}")
        active -= 1
        return json.dumps({"status": "success", "data": {"id": tag}})

    monkeypatch.setattr(tool_executor, "invoke_project_tool", fake_invoke)

    turn = 0

    class _ParallelToolsClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, _turn_input):
            nonlocal turn
            turn += 1
            if turn == 1:
                yield ResponseDone(
                    output_items=[
                        {
                            "type": "function_call",
                            "call_id": "c1",
                            "name": "read_files",
                            "arguments": '{"file_ids":["f1"]}',
                            "status": "completed",
                        },
                        {
                            "type": "function_call",
                            "call_id": "c2",
                            "name": "read_files",
                            "arguments": '{"file_ids":["f2"]}',
                            "status": "completed",
                        },
                    ]
                )
            else:
                yield ResponseDone(output_items=[])

    state = {"user_message": "hi", "messages": [], "system_prompt": "base"}
    _ = [
        event
        async for event in run_native_streaming_agent(
            state=state,
            agent_type="writer",
            system_prompt="system",
            model_client=_ParallelToolsClient(),
        )
    ]

    assert trim_calls == 2
    assert max_concurrent == 1
    assert order == ["start:f1", "end:f1", "start:f2", "end:f2"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_continuation_consumes_pending_steering_and_clears_run_items_on_max_turns(monkeypatch):
    """续跑从 state['run_items'] 追加 pending_steering 与新的 user_message 并清空待消费插话；
    若遇到 max_turns 用尽，旧的 run_items 必须清除，避免把残缺前缀泄露给后续轮次或缓存。"""
    from agent.core.workflow_events import StreamEventType
    from agent.runtime import runner, tool_executor
    from agent.runtime.types import ResponseDone, TextDelta

    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)

    async def fake_invoke(_name: str, _raw_args: str, **_kw) -> str:
        return json.dumps({"status": "success", "data": {}})

    monkeypatch.setattr(tool_executor, "invoke_project_tool", fake_invoke)

    seen_inputs: list[list] = []

    class _FirstContinueClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, turn_input):
            seen_inputs.append(list(turn_input.items))
            yield TextDelta(delta="已按插话改写")
            yield ResponseDone(
                output_items=[
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "已按插话改写", "annotations": []}],
                    }
                ]
            )

    class _MaxTurnsClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, turn_input):
            seen_inputs.append(list(turn_input.items))
            yield ResponseDone(
                output_items=[
                    {
                        "type": "function_call",
                        "call_id": "call-cap",
                        "name": "query_files",
                        "arguments": "{}",
                        "status": "completed",
                    }
                ]
            )

    prior_items = [
        {"role": "user", "content": "写第一章"},
        {"role": "assistant", "content": "初稿完成"},
    ]
    state = {
        "user_message": "[系统提醒] 请处理插话",
        "run_items": list(prior_items),
        "pending_steering": ["把主角改名为林川"],
        "system_prompt": "base",
    }

    events_1 = [
        ev
        async for ev in runner.run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="sys",
            model_client=_FirstContinueClient(),
        )
    ]
    assert events_1[-1].type == StreamEventType.MESSAGE_END
    assert seen_inputs[0][: len(prior_items)] == prior_items
    assert seen_inputs[0][len(prior_items) :] == [
        {"role": "user", "content": "把主角改名为林川"},
        {"role": "user", "content": "[系统提醒] 请处理插话"},
    ]
    assert not state.get("pending_steering")
    assert state["run_items"][-1]["role"] == "assistant"
    assert state["run_items"][-1]["content"][0]["text"] == "已按插话改写"

    monkeypatch.setattr(runner, "AGENT_TOOL_CALL_MAX_ITERATIONS", 1)
    state["user_message"] = "再继续"
    events_2 = [
        ev
        async for ev in runner.run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="sys",
            model_client=_MaxTurnsClient(),
        )
    ]
    assert any(ev.type == StreamEventType.ITERATION_EXHAUSTED for ev in events_2)
    assert "run_items" not in state


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_defers_wall_clock_soft_landing_when_run_policy_requests_it(monkeypatch):
    """RunExecutionPolicy(defer_wall_clock_soft_landing=True) 时，runner 在墙钟软着陆下
    不直接发 ITERATION_EXHAUSTED 与 run_deadline_exceeded，而是记入 policy 并按 end_turn 结束。"""
    from agent.core.run_meter import AgentRunMeter
    from agent.core.workflow_events import StreamEventType
    from agent.runtime.runner import RunExecutionPolicy, run_native_streaming_agent
    from agent.runtime.types import ResponseDone, TextDelta

    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)

    class _WrapUpClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, _turn_input):
            yield TextDelta(delta="已保存")
            yield ResponseDone(
                output_items=[
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "已保存", "annotations": []}],
                    }
                ]
            )

    policy = RunExecutionPolicy(defer_wall_clock_soft_landing=True)
    state = {"user_message": "自查", "run_meter": AgentRunMeter(wrap_up_after_s=0)}
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="sys",
            run_policy=policy,
            model_client=_WrapUpClient(),
        )
    ]

    assert not any(ev.type == StreamEventType.ITERATION_EXHAUSTED for ev in events)
    msg_ends = [ev for ev in events if ev.type == StreamEventType.MESSAGE_END]
    assert len(msg_ends) == 1
    assert msg_ends[0].data["stop_reason"] == "end_turn"
    assert policy.deferred_wall_clock_exhausted is not None
    assert policy.deferred_wall_clock_exhausted["limit"] == "wall_clock"
    assert policy.deferred_wall_clock_exhausted["layer"] == "tool_call"
