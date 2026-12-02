"""Native protocol stream adapters and shared wire/stream helpers."""

from __future__ import annotations

from typing import Any

from agent.core.llm_providers import ModelProvider
from agent.runtime.stream_timeouts import close_stream_bounded, schedule_stream_teardown
from agent.runtime.types import ModelTurnInput, StreamModelAdapter, get_field
from config import agent_runtime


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
