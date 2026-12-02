"""Native protocol stream adapters for Responses and Chat Completions APIs."""

from __future__ import annotations

from agent.core.llm_providers import ModelProvider
from agent.runtime.adapters.chat_completions import ChatCompletionsStreamAdapter
from agent.runtime.adapters.responses import ResponsesStreamAdapter
from agent.runtime.types import StreamModelAdapter

_RESPONSES_ADAPTER = ResponsesStreamAdapter()
_CHAT_COMPLETIONS_ADAPTER = ChatCompletionsStreamAdapter()


def adapter_for_provider(provider: ModelProvider) -> StreamModelAdapter:
    """Select the wire-level stream adapter matching ``provider.api_surface``."""
    if provider.uses_responses_api:
        return _RESPONSES_ADAPTER
    return _CHAT_COMPLETIONS_ADAPTER


__all__ = [
    "ChatCompletionsStreamAdapter",
    "ResponsesStreamAdapter",
    "adapter_for_provider",
]
