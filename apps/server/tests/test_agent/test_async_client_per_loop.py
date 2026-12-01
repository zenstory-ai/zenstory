"""Async provider clients are rebuilt for a new event loop (openai 3 / httpx)."""

import asyncio

from agent.core import llm_providers


def _client_in_new_loop():
    async def grab():
        provider = llm_providers.primary_provider()
        return llm_providers.get_async_client(provider)

    return asyncio.run(grab())


def test_each_event_loop_gets_its_own_async_client(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-key")
    llm_providers.reset_provider_client_cache()
    try:
        first_client = _client_in_new_loop()
        second_client = _client_in_new_loop()

        assert first_client is not second_client

        async def same_loop_twice():
            provider = llm_providers.primary_provider()
            return llm_providers.get_async_client(provider) is llm_providers.get_async_client(provider)

        assert asyncio.run(same_loop_twice()) is True
    finally:
        llm_providers.reset_provider_client_cache()
