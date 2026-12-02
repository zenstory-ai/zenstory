"""一次 agent run 只想、没写就撞上输出上限：按可重试错误结束，不当成正常完成。

根因追查（2026-10-09，loop-rootcause.md）：openai-agents 的流式 handler 不处理
finish_reason，被 max_tokens 截断的响应与正常结束无从区分。一次 run 若只有思考、
没有正文、没有工具调用就撞上上限，graph 里 agent_content 为空，工作流静默结束，作者只
看到一大段思考，没有任何结果或提示。这里只补「状态正确」：发 ERROR（可重试），
是否退还额度交给 stream_billing 的既有规则。
"""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from agent.core import llm_failover, llm_providers
from agent.core.stream_billing import StreamBillingTracker
from agent.core.workflow_events import StreamEventType
from core.error_codes import ErrorCode, get_error_message

THINKING = "Let me plan the edits. "


def _wait_until_serving(host: str, port: int, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.02)
    raise AssertionError(f"local test server never started listening on {host}:{port}")


def _chunk(delta: dict, finish_reason: str | None = None, usage: dict | None = None) -> dict:
    payload = {
        "id": "chatcmpl-local",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "deepseek-flash",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


def _tool_call_chunks(call_id: str, name: str, arguments: str) -> list[dict]:
    return [
        _chunk({"role": "assistant", "content": ""}),
        _chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": arguments},
                    }
                ]
            }
        ),
        _chunk({}, "tool_calls", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}),
    ]


async def _run_against_local_model(
    monkeypatch,
    script,
    edit_impl,
    *,
    state_extra: dict | None = None,
    tool_impls: dict | None = None,
    agent_type: str = "writer",
    followups: list[dict] | None = None,
    run_starts: list[int] | None = None,
    client_may_disconnect: bool = False,
):
    """script(request_index) -> 该次模型调用要返回的 chunk 列表（走真实 native runner + 本地 HTTP SSE）。"""
    from agent.runtime.runner import run_native_streaming_agent

    requests: list[dict] = []
    server_errors: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002
            return

        def do_POST(self):
            try:
                length = int(self.headers.get("content-length") or "0")
                body = json.loads(self.rfile.read(length) or b"{}")
                requests.append(body)
                chunks = script(len(requests) - 1)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                for chunk in chunks:
                    self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError) as exc:
                if not client_may_disconnect:  # pragma: no cover - surfaced via assertion
                    server_errors.append(f"{type(exc).__name__}: {exc}")
            except Exception as exc:  # pragma: no cover - surfaced via assertion
                server_errors.append(f"{type(exc).__name__}: {exc}")
                self.send_response(500)
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _wait_until_serving("127.0.0.1", port)

    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "deepseek")
    monkeypatch.delenv("LLM_BACKUP_PROVIDER", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-local-test-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    for proxy_var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(proxy_var, raising=False)
    llm_failover.reset_failover_state()
    llm_providers.reset_provider_client_cache()
    llm_providers.reset_key_routing_state()

    state = {"user_message": "把第一章的甲改成乙", "messages": [], "system_prompt": "base"}
    state.update(state_extra or {})
    impls = {"edit_file": edit_impl, **(tool_impls or {})}
    try:
        with (
            patch.dict("agent.runtime.tool_executor.TOOL_FUNCTIONS", impls),
            patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
        ):
            events = []
            for run in [{"agent_type": agent_type, "state": {}}, *(followups or [])]:
                state.update(run.get("state") or {})
                if run_starts is not None:
                    run_starts.append(len(requests))
                events.extend([
                    event
                    async for event in run_native_streaming_agent(
                        state=state,
                        agent_type=run["agent_type"],
                        system_prompt="你是测试助手",
                    )
                ])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        llm_failover.reset_failover_state()
        llm_providers.reset_provider_client_cache()
        llm_providers.reset_key_routing_state()

    assert not server_errors, f"local model server errors: {server_errors}"
    return events, requests, state


def _max_tokens() -> int:
    from agent.runtime import runner

    return runner.AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS


def _reasoning_chunks(
    completion_tokens: int,
    *,
    text: str = "",
    finish_reason: str = "length",
) -> list[dict]:
    chunks = [
        _chunk({"role": "assistant", "content": ""}),
        _chunk({"reasoning_content": THINKING}),
        _chunk({"reasoning_content": THINKING}),
    ]
    if text:
        chunks.append(_chunk({"content": text}))
    chunks.append(
        _chunk(
            {},
            finish_reason,
            {
                "prompt_tokens": 100,
                "completion_tokens": completion_tokens,
                "total_tokens": 100 + completion_tokens,
            },
        )
    )
    return chunks


async def _unused_edit(_args):  # pragma: no cover - 这些场景不调用 edit_file
    raise AssertionError("edit_file should not be called")


@pytest.fixture(autouse=True)
def _reset_model_cache():
    llm_failover.reset_failover_state()
    llm_providers.reset_provider_client_cache()
    llm_providers.reset_key_routing_state()
    yield
    llm_failover.reset_failover_state()
    llm_providers.reset_provider_client_cache()
    llm_providers.reset_key_routing_state()


@pytest.fixture
def warnings(monkeypatch):
    from agent.runtime import runner

    captured: list[tuple[str, dict]] = []
    original = runner.log_with_context

    def spy(logger, level, message, **fields):
        if level == 30:
            captured.append((message, fields))
        return original(logger, level, message, **fields)

    monkeypatch.setattr(runner, "log_with_context", spy)
    return captured


def _types(events) -> list[StreamEventType]:
    return [event.type for event in events]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_reasoning_only_run_at_output_cap_ends_with_continue_error(monkeypatch, warnings):
    from agent.runtime.runner import OUTPUT_TRUNCATED_STOP_REASON

    events, requests, state = await _run_against_local_model(
        monkeypatch,
        lambda _index: _reasoning_chunks(_max_tokens()),
        _unused_edit,
    )

    assert len(requests) == 1
    types = _types(events)
    assert StreamEventType.THINKING in types
    assert StreamEventType.TEXT not in types
    assert types[-2:] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]

    message_end = events[-2].data
    assert message_end["stop_reason"] == OUTPUT_TRUNCATED_STOP_REASON
    # 本次 run 的用量照常入账。
    assert message_end["usage"]["output_tokens"] == _max_tokens()

    error = events[-1].data
    assert error["code"] == ErrorCode.AGENT_OUTPUT_TRUNCATED
    # 与同类「回复继续」的停止一致：不给重试按钮（重试会重发原请求、从头再做），且已进入模型执行照常计费。
    assert error["retryable"] is False
    assert error["refundable"] is False
    assert error["error"] == get_error_message(ErrorCode.AGENT_OUTPUT_TRUNCATED, "zh")
    # 思考原文不进 ERROR 事件。
    assert THINKING.strip() not in json.dumps(error, ensure_ascii=False)

    truncated_logs = [fields for message, fields in warnings if "output cap" in message]
    assert len(truncated_logs) == 1
    fields = truncated_logs[0]
    assert fields["agent_type"] == "writer"
    assert fields["output_tokens"] == _max_tokens()
    assert fields["max_output_tokens"] == _max_tokens()
    assert fields["thinking_chars"] == len(THINKING) * 2
    assert fields["stop_basis"] == "finish_reason_length"

    # 思考已通过 THINKING 事件流出，且截断终态不留残缺的 run_items。
    streamed_thinking = "".join(
        event.data.get("thinking", "") for event in events if event.type == StreamEventType.THINKING
    )
    assert THINKING in streamed_thinking
    assert "run_items" not in state


@pytest.mark.asyncio
@pytest.mark.unit
async def test_reasoning_only_run_below_cap_is_not_an_error(monkeypatch, warnings):
    events, _requests, _state = await _run_against_local_model(
        monkeypatch,
        lambda _index: _reasoning_chunks(1000, finish_reason="stop"),
        _unused_edit,
    )

    types = _types(events)
    assert StreamEventType.ERROR not in types
    assert types[-1] == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"
    assert not [message for message, _ in warnings if "output cap" in message]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_run_with_reply_text_at_cap_is_not_an_error(monkeypatch):
    events, _requests, _state = await _run_against_local_model(
        monkeypatch,
        lambda _index: _reasoning_chunks(_max_tokens(), text="第三章写好了。"),
        _unused_edit,
    )

    types = _types(events)
    assert StreamEventType.TEXT in types
    assert StreamEventType.ERROR not in types
    assert events[-1].data["stop_reason"] == "end_turn"


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize("at_cap", [True, False])
async def test_reply_text_at_cap_marks_message_end_as_output_capped(monkeypatch, at_cap):
    """写了正文、最后一次响应撞上输出上限：照常 end_turn，MESSAGE_END 带结构化的
    output_capped，loop 引擎据此区分「正文被输出上限截断」与「正文写完」（不看文字内容）。"""
    tokens = _max_tokens() if at_cap else 1000
    events, _requests, _state = await _run_against_local_model(
        monkeypatch,
        lambda _index: _reasoning_chunks(
            tokens,
            text="<file>\n合成正文写到一半",
            finish_reason="length" if at_cap else "stop",
        ),
        _unused_edit,
    )

    end = events[-1]
    assert end.type == StreamEventType.MESSAGE_END
    assert end.data["stop_reason"] == "end_turn"
    assert end.data.get("output_capped", False) is at_cap


@pytest.mark.asyncio
@pytest.mark.unit
async def test_tool_call_then_thinking_only_truncated_turn_ends_as_truncated(monkeypatch):
    """交接后的 writer 常先调工具重读稿件，最后那次响应只剩思考并撞上输出上限：
    只看最后一次响应，这种情况同样不能当作正常结束。"""

    async def read_files(_args):
        return {"content": [{"type": "text", "text": json.dumps({"status": "success", "data": []})}]}

    def script(index: int) -> list[dict]:
        if index == 0:
            return _tool_call_chunks("call-0", "read_files", json.dumps({"ids": ["f1"]}))
        return _reasoning_chunks(_max_tokens())

    events, requests, _state = await _run_against_local_model(
        monkeypatch, script, _unused_edit, tool_impls={"read_files": read_files}
    )

    assert len(requests) == 2
    types = _types(events)
    assert StreamEventType.TOOL_USE in types
    assert StreamEventType.ERROR in types
    error = next(e for e in events if e.type == StreamEventType.ERROR).data
    assert error["code"] == ErrorCode.AGENT_OUTPUT_TRUNCATED
    end = [e for e in events if e.type == StreamEventType.MESSAGE_END][-1]
    assert end.data["stop_reason"] == "output_truncated"


# ------------------------------------------------------------------ 计费：沿用既有规则


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _truncated_error_frame() -> str:
    return _sse(
        "error",
        {
            "message": get_error_message(ErrorCode.AGENT_OUTPUT_TRUNCATED, "zh"),
            "code": ErrorCode.AGENT_OUTPUT_TRUNCATED,
            "retryable": False,
            "refundable": False,
        },
    )


@pytest.mark.unit
def test_truncated_round_without_output_is_charged_after_model_start():
    tracker = StreamBillingTracker()
    tracker.observe(_sse("thinking", {"message": THINKING}))
    tracker.observe(_truncated_error_frame())

    assert tracker.decide(
        client_disconnected=False, unexpected_exception=False, provider_attempted=True
    ) == ("non_model_error", False)


@pytest.mark.unit
def test_truncated_round_after_output_is_billed():
    tracker = StreamBillingTracker()
    # 同一请求里前一个 agent 已经写进了正文（writer → 审稿人 → writer 第二次截断）。
    tracker.observe(
        _sse(
            "tool_result",
            {
                "tool_name": "edit_file",
                "status": "success",
                "data": {"id": "f1", "mutation_applied": True},
            },
        )
    )
    tracker.observe(_sse("agent_selected", {"agent_type": "writer"}))
    tracker.observe(_sse("thinking", {"message": THINKING}))
    tracker.observe(_truncated_error_frame())

    assert tracker.decide(
        client_disconnected=False, unexpected_exception=False, provider_attempted=True
    ) == ("non_model_error", False)
