"""Responses 适配器在终态事件后把响应体读到结尾，HTTP keep-alive 连接回到连接池。

收到 ``response.completed`` 就关闭、没读到分块结束标记的响应，httpx 会直接断开那条连接，
同一轮里的下一次模型调用只能重新做 TCP + TLS 握手（生产上到 MiniMax 约 0.6 秒以上）。
这里用本机真实的 HTTP/1.1 服务器数连接：``httpx.MockTransport`` 不经过连接池，测不出这个问题。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time

import openai
import pytest
from openai import AsyncOpenAI

import agent.runtime.adapters as adapters_module
from agent.core.llm_providers import (
    API_SURFACE_RESPONSES,
    KEY_SLOT_PRIMARY,
    MINIMAX,
    SLOT_PRIMARY,
    ModelProvider,
)
from agent.runtime.adapters import ResponsesStreamAdapter
from agent.runtime.types import ModelTurnInput, ResponseDone, TextDelta


def _chunk(payload: bytes) -> bytes:
    return f"{len(payload):x}\r\n".encode() + payload + b"\r\n"


def _sse_events() -> list[bytes]:
    response = {
        "id": "resp_1",
        "object": "response",
        "created_at": 0,
        "status": "completed",
        "model": "MiniMax-M3.1-Flash",
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "好", "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 1,
            "output_tokens": 1,
            "total_tokens": 2,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }
    events = [
        {"type": "response.created", "sequence_number": 0, "response": {**response, "status": "in_progress", "output": []}},
        {
            "type": "response.output_text.delta",
            "sequence_number": 1,
            "item_id": "msg_1",
            "output_index": 0,
            "content_index": 0,
            "delta": "好",
            "logprobs": [],
        },
        {"type": "response.completed", "sequence_number": 2, "response": response},
    ]
    return [f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events]


class _KeepAliveSSEServer:
    """HTTP/1.1 keep-alive server answering every request with a chunked Responses SSE stream."""

    def __init__(self, *, terminator_delay_s: float) -> None:
        self.terminator_delay_s = terminator_delay_s
        self.connections = 0
        self.requests = 0
        self._server: asyncio.base_events.Server | None = None
        # 「结束标记迟迟不来」用事件等待：退出时直接放行，测试拆除不必干等。
        self._release = asyncio.Event()

    async def __aenter__(self) -> _KeepAliveSSEServer:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        self._release.set()
        self._server.close()
        await self._server.wait_closed()

    @property
    def base_url(self) -> str:
        assert self._server is not None
        port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}/v1"

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                length = 0
                for line in head.split(b"\r\n"):
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":", 1)[1])
                await reader.readexactly(length)
                self.requests += 1
                writer.write(
                    b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n"
                )
                for event in _sse_events():
                    writer.write(_chunk(event))
                    await writer.drain()
                # 分块结束标记晚于终态事件单独到达（真实流式服务常见）。
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._release.wait(), timeout=self.terminator_delay_s)
                writer.write(b"0\r\n\r\n")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


def _provider(base_url: str) -> ModelProvider:
    return ModelProvider(
        slot=SLOT_PRIMARY,
        kind=MINIMAX,
        model="MiniMax-M3.1-Flash",
        api_key="test-key",
        base_url=base_url,
        reasoning_effort=None,
        key_slot=KEY_SLOT_PRIMARY,
        api_surface=API_SURFACE_RESPONSES,
    )


def _client(base_url: str) -> AsyncOpenAI:
    # trust_env=False：本机若设了代理环境变量，代理会把响应改成 Connection: close，测不出连接复用。
    return AsyncOpenAI(
        api_key="test-key",
        base_url=base_url,
        max_retries=0,
        http_client=openai.DefaultAsyncHttpxClient(trust_env=False),
    )


_TURN = ModelTurnInput(
    system_prompt="s",
    items=[{"role": "user", "content": "hi"}],
    temperature=1.0,
    top_p=0.95,
    max_output_tokens=100,
    session_id="session-1",
)


async def _run_turn(adapter: ResponsesStreamAdapter, provider: ModelProvider, client: AsyncOpenAI) -> list:
    return [event async for event in adapter.stream_turn(_TURN, provider=provider, client=client)]


@pytest.mark.asyncio
async def test_sequential_calls_reuse_one_connection() -> None:
    async with _KeepAliveSSEServer(terminator_delay_s=0.03) as server:
        provider = _provider(server.base_url)
        client = _client(server.base_url)
        adapter = ResponsesStreamAdapter()
        try:
            for _ in range(3):
                events = await _run_turn(adapter, provider, client)
                assert sum(isinstance(e, ResponseDone) for e in events) == 1
                assert "".join(e.delta for e in events if isinstance(e, TextDelta)) == "好"
        finally:
            await client.close()

    assert server.requests == 3
    assert server.connections == 1


@pytest.mark.asyncio
async def test_missing_terminator_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """服务器迟迟不发结束标记时，读结尾有上限：这一次调用照常结束，ResponseDone 只出现一次。"""
    monkeypatch.setattr(adapters_module, "TERMINAL_DRAIN_TIMEOUT_S", 0.2)
    async with _KeepAliveSSEServer(terminator_delay_s=30.0) as server:
        provider = _provider(server.base_url)
        client = _client(server.base_url)
        try:
            started = time.monotonic()
            events = await _run_turn(ResponsesStreamAdapter(), provider, client)
            elapsed = time.monotonic() - started
        finally:
            await client.close()

    assert sum(isinstance(e, ResponseDone) for e in events) == 1
    assert elapsed < 2.0
