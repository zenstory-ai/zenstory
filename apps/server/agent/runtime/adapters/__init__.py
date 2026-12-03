"""Native protocol stream adapters and shared wire/stream helpers."""

from __future__ import annotations

import asyncio
from typing import Any

from agent.core.llm_providers import ModelProvider
from agent.runtime.stream_timeouts import close_stream_bounded, schedule_stream_teardown
from agent.runtime.types import ModelTurnInput, StreamModelAdapter, get_field
from config import agent_runtime
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)


def nonempty_str(obj: Any, name: str) -> str:
    value = get_field(obj, name)
    return value if isinstance(value, str) and value else ""


def clean_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def resolve_max_output_tokens(turn_input: ModelTurnInput) -> int:
    return (
        turn_input.max_output_tokens
        if turn_input.max_output_tokens is not None
        else agent_runtime.AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS
    )


def build_assistant_message_item(
    content: list[dict[str, Any]],
    *,
    item_id: str = "",
) -> dict[str, Any]:
    item: dict[str, Any] = {}
    if item_id:
        item["id"] = item_id
    item["type"] = "message"
    item["role"] = "assistant"
    item["status"] = "completed"
    item["content"] = content
    return item


def build_function_call_item(
    call_id: str,
    name: str,
    arguments: str,
    *,
    item_id: str = "",
    status: str = "completed",
) -> dict[str, Any]:
    item: dict[str, Any] = {}
    if item_id:
        item["id"] = item_id
    item["type"] = "function_call"
    item["call_id"] = call_id
    item["name"] = name
    item["arguments"] = arguments
    item["status"] = status
    return item


def teardown_cancelled_adapter_stream(raw_aiter: Any, raw_stream: Any) -> None:
    """Schedule cost-guard settlement and detached teardown without awaiting (GeneratorExit-safe)."""
    schedule_settlement = getattr(raw_stream, "_schedule_cancelled_settlement", None)
    if callable(schedule_settlement):
        schedule_settlement()
    schedule_stream_teardown(raw_aiter, raw_stream)


async def close_adapter_stream(raw_aiter: Any, raw_stream: Any) -> None:
    await close_stream_bounded(raw_aiter, raw_stream)


# 终态事件之后读到响应体结尾的上限。正常情况下分块结束标记紧跟在终态事件后面，只要几毫秒。
TERMINAL_DRAIN_TIMEOUT_S = 1.0


async def drain_after_terminal(raw_aiter: Any) -> None:
    """终态事件之后把响应体读到结尾，让 HTTP 连接回到连接池。

    没读到结尾就关闭的响应，httpx 会直接断开那条连接，下一次模型调用只能重新做 TCP + TLS 握手。
    终态之后到达的内容一律丢弃；超时或出错时只记错误类型（不记内容），由调用方照常关闭
    （等同不读的旧行为）。取消（``CancelledError``）照常向上抛。
    """
    try:
        async with asyncio.timeout(TERMINAL_DRAIN_TIMEOUT_S):
            async for _ in raw_aiter:
                pass
    except Exception as exc:  # noqa: BLE001
        log_with_context(
            logger,
            20,  # INFO
            "Responses stream body not drained after terminal event; connection will not be reused",
            reason="timeout" if isinstance(exc, TimeoutError) else type(exc).__name__,
        )


from agent.runtime.adapters.chat_completions import ChatCompletionsStreamAdapter  # noqa: E402
from agent.runtime.adapters.responses import ResponsesStreamAdapter  # noqa: E402

_RESPONSES_ADAPTER = ResponsesStreamAdapter()
_CHAT_COMPLETIONS_ADAPTER = ChatCompletionsStreamAdapter()


def adapter_for_provider(provider: ModelProvider) -> StreamModelAdapter:
    """Select the wire-level stream adapter matching ``provider.api_surface``."""
    return _RESPONSES_ADAPTER if provider.uses_responses_api else _CHAT_COMPLETIONS_ADAPTER


__all__ = [
    "ChatCompletionsStreamAdapter",
    "ResponsesStreamAdapter",
    "adapter_for_provider",
    "build_assistant_message_item",
    "build_function_call_item",
    "clean_str",
    "close_adapter_stream",
    "nonempty_str",
    "resolve_max_output_tokens",
    "teardown_cancelled_adapter_stream",
]
