"""Round-3 回归测试：原生 Agent 运行时（runner）。

覆盖：
- 调用工具集里已经没有的工具（例如照着旧会话历史调已删除的 request_clarification）时，
  错误交还模型、run 继续，不以致命 ERROR 结束。
- #30 DeepSeek 流式请求缺 stream_options.include_usage，MESSAGE_END 的 usage 恒为空。

大部分用例跑真实的原生 run-loop + 真实 AsyncOpenAI 客户端，只是把
base_url 指向本地 SSE 桩服务器，并把会落库的工具换成 spy。
"""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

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


# ---------------------------------------------------------------------------
# 本地 OpenAI 兼容 SSE 桩
# ---------------------------------------------------------------------------


def _chunk(delta=None, finish=None, usage=None):
    payload = {
        "id": "chatcmpl-local",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "deepseek-flash",
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


def _text_turn(text: str, usage=None):
    return [
        _chunk(delta={"role": "assistant", "content": ""}),
        _chunk(delta={"content": text}),
        _chunk(finish="stop", usage=usage),
    ]


def _tool_turn(call_id: str, name: str, arguments: dict, *, prefix_text: str | None = None, usage=None):
    chunks = [_chunk(delta={"role": "assistant", "content": ""})]
    if prefix_text:
        chunks.append(_chunk(delta={"content": prefix_text}))
    chunks.append(
        _chunk(
            delta={
                "tool_calls": [
                    {
                        "index": 0,
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(arguments, ensure_ascii=False),
                        },
                    }
                ]
            }
        )
    )
    chunks.append(_chunk(finish="tool_calls", usage=usage))
    return chunks


def _wait_until_serving(host: str, port: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return
        except OSError as exc:
            last_err = exc
            time.sleep(0.02)
    raise AssertionError(f"本地桩服务器未能启动: {last_err}")


class _ChatCompletionsStub:
    """按脚本逐次返回 turn 的 /chat/completions 桩，并记录收到的请求体。"""

    def __init__(self, turns, fallback, *, usage_only_when_requested=None):
        self.turns = turns
        self.fallback = fallback
        # 传入 usage dict 时，模拟 DeepSeek 官方行为：只有请求带
        # stream_options.include_usage=true 才在末尾 chunk 补发 usage。
        self.usage_only_when_requested = usage_only_when_requested
        self.requests: list[dict] = []
        self.errors: list[str] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                return

            def do_POST(self):
                try:
                    length = int(self.headers.get("content-length") or "0")
                    body = json.loads(self.rfile.read(length) or b"{}")
                    with outer._lock:
                        index = len(outer.requests)
                        outer.requests.append(body)
                    chunks = outer.turns[index] if index < len(outer.turns) else outer.fallback
                    chunks = [dict(chunk) for chunk in chunks]
                    if outer.usage_only_when_requested is not None:
                        include_usage = bool(
                            (body.get("stream_options") or {}).get("include_usage")
                        )
                        if include_usage:
                            chunks.append(
                                {
                                    "id": "chatcmpl-local",
                                    "object": "chat.completion.chunk",
                                    "created": 1,
                                    "model": "deepseek-flash",
                                    "choices": [],
                                    "usage": outer.usage_only_when_requested,
                                }
                            )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for chunk in chunks:
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except Exception as exc:  # pragma: no cover - 通过断言暴露
                    outer.errors.append(f"{type(exc).__name__}: {exc}")
                    try:
                        self.send_response(500)
                        self.end_headers()
                    except Exception:
                        pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        _wait_until_serving("127.0.0.1", self.port)
        return self

    def __exit__(self, *exc_info):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(2)
        return False


def _point_client_at_stub(monkeypatch, port: int) -> None:
    from agent.core.llm_failover import reset_failover_state
    from agent.core.llm_providers import reset_provider_client_cache

    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "deepseek")
    monkeypatch.delenv("LLM_BACKUP_PROVIDER", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-local-test-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", f"http://127.0.0.1:{port}")
    # 本地回环请求不能走代理，否则客户端连不到桩服务器。
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)
    reset_provider_client_cache()
    reset_failover_state()


async def _run_agent(agent_type: str = "writer"):
    from agent.runtime.runner import run_native_streaming_agent

    state = {"user_message": "帮我写点东西", "messages": [], "system_prompt": "base"}
    events = [
        event
        async for event in run_native_streaming_agent(
            state=state, agent_type=agent_type, system_prompt="你是测试助手"
        )
    ]
    return state, events


def _event_names(events):
    return [getattr(event.type, "value", str(event.type)) for event in events]


def _joined_text(events):
    return "".join(
        event.data.get("text", "")
        for event in events
        if getattr(event.type, "value", "") == "text"
    )


# ---------------------------------------------------------------------------
# 已删除的工具：错误交还模型
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_call_to_a_removed_tool_returns_an_error_and_keeps_the_run_alive(monkeypatch):
    """模型照着旧会话历史调用已删除的工具：错误交还模型，同一个 run 内接着做。"""
    stub = _ChatCompletionsStub(
        turns=[
            _tool_turn("call-bad", "request_clarification", {"question": ""}),
            _text_turn("RECOVERED_TEXT"),
        ],
        fallback=_text_turn("UNEXPECTED_EXTRA"),
    )
    with stub:
        _point_client_at_stub(monkeypatch, stub.port)
        _, events = await _run_agent()

    assert stub.errors == []
    assert len(stub.requests) == 2, "工具报错后模型应当还能继续本次 run"
    assert "RECOVERED_TEXT" in _joined_text(events)
    assert "workflow_stopped" not in _event_names(events)


@pytest.mark.asyncio
@pytest.mark.unit
async def test_native_runner_wires_breaker_stop_and_chat_include_usage(monkeypatch):
    """原生运行时必须同时带上「熔断终态截断」和「回传 usage」两项契约。"""
    from agent.core.llm_providers import (
        API_SURFACE_CHAT_COMPLETIONS,
        DEEPSEEK,
        SLOT_PRIMARY,
        ModelProvider,
    )
    from agent.core.workflow_events import StreamEventType
    from agent.runtime import runner, tool_executor
    from agent.runtime.adapters import ChatCompletionsStreamAdapter
    from agent.runtime.guards.tool_failure_breaker import ToolFailureBreaker
    from agent.runtime.types import ModelTurnInput, ResponseDone

    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)

    provider = ModelProvider(
        slot=SLOT_PRIMARY,
        kind=DEEPSEEK,
        model="deepseek-flash",
        api_key="dummy-local-test-key",
        base_url="https://api.deepseek.com",
        reasoning_effort=None,
        api_surface=API_SURFACE_CHAT_COMPLETIONS,
    )
    kwargs = ChatCompletionsStreamAdapter().build_request_kwargs(
        ModelTurnInput(system_prompt="system", items=[{"role": "user", "content": "hi"}]),
        provider=provider,
    )
    assert kwargs["stream_options"] == {"include_usage": True}

    async def failing_tool(_name: str, _raw_args: str, **_kw) -> str:
        return json.dumps({"status": "error", "error": "boom", "error_type": "db"})

    monkeypatch.setattr(tool_executor, "invoke_project_tool", failing_tool)

    calls = 0

    class _RepeatFailClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, _turn_input):
            nonlocal calls
            calls += 1
            yield ResponseDone(
                output_items=[
                    {
                        "type": "function_call",
                        "call_id": f"call-{calls}",
                        "name": "edit_file",
                        "arguments": '{"id":"f1"}',
                        "status": "completed",
                    }
                ]
            )

    breaker = ToolFailureBreaker()
    events = [
        ev
        async for ev in runner.run_native_streaming_agent(
            state={"user_message": "改一下", "messages": []},
            agent_type="writer",
            system_prompt="system",
            failure_breaker=breaker,
            model_client=_RepeatFailClient(),
        )
    ]
    assert breaker.trip is not None
    assert calls == 3
    end_ev = next(ev for ev in events if ev.type == StreamEventType.MESSAGE_END)
    err_ev = next(ev for ev in events if ev.type == StreamEventType.ERROR)
    assert end_ev.data["stop_reason"] == runner.TOOL_FAILURE_STOP_REASON
    assert err_ev.data["code"] == "ERR_AGENT_TOOL_FAILURE_LIMIT"


# ---------------------------------------------------------------------------
# #30 stream_options.include_usage 与 usage 解析
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_request_carries_stream_options_include_usage(monkeypatch):
    """请求体必须带 stream_options.include_usage，否则 DeepSeek 不回发 usage。

    桩服务器模拟 DeepSeek 官方行为：只有 include_usage=true 才补发带 usage 的 chunk。
    """
    from agent.core.workflow_events import StreamEventType

    stub = _ChatCompletionsStub(
        turns=[_text_turn("本地smoke")],
        fallback=_text_turn("UNEXPECTED_EXTRA"),
        usage_only_when_requested={
            "prompt_tokens": 120,
            "completion_tokens": 30,
            "total_tokens": 150,
            "prompt_tokens_details": {"cached_tokens": 100},
        },
    )
    with stub:
        _point_client_at_stub(monkeypatch, stub.port)
        _, events = await _run_agent()

    assert stub.errors == []
    assert stub.requests, "本地 OpenAI 兼容端点未被调用"
    assert stub.requests[0].get("stream_options") == {"include_usage": True}

    message_end = [event for event in events if event.type == StreamEventType.MESSAGE_END]
    assert len(message_end) == 1
    usage = message_end[0].data["usage"]
    assert usage, "MESSAGE_END 必须带上真实 usage"
    # 缓存命中部分从 input 里拆出来，避免按输入价 + 缓存价重复计费
    assert usage["input_tokens"] == 20
    assert usage["cache_read_tokens"] == 100
    assert usage["output_tokens"] == 30
    assert usage["total_tokens"] == 150


@pytest.mark.unit
def test_usage_dict_accumulates_and_splits_cached_tokens():
    """多次模型响应的 usage 累加；cached_tokens 拆成 cache_read_tokens。"""
    from agent.runtime.runner import _usage_dict_from_usages

    def _usage(input_tokens, output_tokens, total_tokens, cached):
        return SimpleNamespace(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            input_tokens_details=SimpleNamespace(cached_tokens=cached),
        )

    usages = [
        _usage(100, 10, 110, 64),
        _usage(50, 5, 55, 0),
    ]

    assert _usage_dict_from_usages(usages) == {
        "input_tokens": 86,  # (100-64) + 50
        "output_tokens": 15,
        "total_tokens": 165,
        "cache_read_tokens": 64,
    }


@pytest.mark.unit
def test_usage_dict_is_empty_without_usage_payload():
    """没有 usage 时仍返回空 dict —— 下游用非空判断是否拿到真实用量。"""
    from agent.runtime.runner import _usage_dict_from_usages

    assert _usage_dict_from_usages([]) == {}
    assert _usage_dict_from_usages([None]) == {}
    # cached_tokens 大于 input_tokens 属于异常上游数据，不得让 input 变成负数
    weird = [
        SimpleNamespace(
            input_tokens=10,
            output_tokens=1,
            total_tokens=11,
            input_tokens_details=SimpleNamespace(cached_tokens=999),
        )
    ]
    # 归零后的 input_tokens 按既有契约不落键，但绝不能是负数
    assert _usage_dict_from_usages(weird) == {
        "output_tokens": 1,
        "total_tokens": 11,
        "cache_read_tokens": 10,
    }


@pytest.mark.asyncio
@pytest.mark.unit
async def test_stream_exception_closes_stream_and_emits_error(monkeypatch):
    """流式消费过程中抛出非取消异常时，立即关闭上游事件流并向调用方发出 ERROR。"""
    from agent.core.workflow_events import StreamEventType
    from agent.runtime.runner import run_native_streaming_agent
    from agent.runtime.types import TextDelta

    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-local-test-key")

    stream_closed = False

    class _FailingStreamClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, _turn_input):
            nonlocal stream_closed
            try:
                yield TextDelta(delta="半截")
                raise RuntimeError("upstream socket broken")
            finally:
                stream_closed = True

    state = {"user_message": "测试异常取消", "messages": [], "system_prompt": "base"}
    events = [
        event
        async for event in run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="你是测试助手",
            model_client=_FailingStreamClient(),
        )
    ]

    assert stream_closed is True
    assert events[-1].type == StreamEventType.ERROR
