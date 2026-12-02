"""AGENT_REASONING_EFFORT is an off-by-default evaluation switch (#278)."""

import importlib

import pytest

from agent.core.llm_providers import (
    API_SURFACE_CHAT_COMPLETIONS,
    API_SURFACE_RESPONSES,
    DEEPSEEK,
    MINIMAX,
    SLOT_PRIMARY,
    ModelProvider,
)
from agent.runtime import runner
from agent.runtime.adapters import ChatCompletionsStreamAdapter, ResponsesStreamAdapter
from agent.runtime.types import ModelTurnInput, ResponseDone
from config import agent_runtime


@pytest.mark.parametrize(("raw", "expected"), [("", None), ("LOW", "low"), ("medium", "medium"), ("fast", None)])
def test_only_known_effort_values_are_used(monkeypatch, raw, expected):
    monkeypatch.setenv("AGENT_REASONING_EFFORT", raw)
    try:
        assert importlib.reload(agent_runtime).AGENT_REASONING_EFFORT == expected
    finally:
        monkeypatch.delenv("AGENT_REASONING_EFFORT")
        importlib.reload(agent_runtime)


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", [None, "low"])
async def test_agent_sends_reasoning_effort_only_when_set(monkeypatch, effort):
    monkeypatch.setattr(agent_runtime, "AGENT_REASONING_EFFORT", effort)
    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)

    seen_inputs: list[ModelTurnInput] = []

    class _RecordingClient:
        served_model = "mock-model"

        async def stream_turn(self, turn_input: ModelTurnInput):
            seen_inputs.append(turn_input)
            yield ResponseDone(output_items=[])

    state = {"user_message": "你好", "history_items": []}
    async for _ in runner.run_native_streaming_agent(
        state,  # type: ignore[arg-type]
        "writer",
        "system prompt",
        model_client=_RecordingClient(),
    ):
        pass

    assert len(seen_inputs) == 1
    assert seen_inputs[0].reasoning_effort == effort

    # Verify adapters honor ModelTurnInput.reasoning_effort per provider capabilities.
    minimax = ModelProvider(
        slot=SLOT_PRIMARY,
        kind=MINIMAX,
        model="MiniMax-M3.1-Flash",
        api_key="sk-test",
        base_url="https://api.minimaxi.com/v1",
        reasoning_effort=None,
        api_surface=API_SURFACE_RESPONSES,
    )
    resp_kwargs = ResponsesStreamAdapter().build_request_kwargs(seen_inputs[0], provider=minimax)
    if effort is None:
        assert "reasoning" not in resp_kwargs
    else:
        assert resp_kwargs["reasoning"] == {"effort": effort}

    deepseek = ModelProvider(
        slot=SLOT_PRIMARY,
        kind=DEEPSEEK,
        model="deepseek-flash",
        api_key="sk-test",
        base_url="https://api.deepseek.com",
        reasoning_effort=None,
        api_surface=API_SURFACE_CHAT_COMPLETIONS,
    )
    chat_kwargs = ChatCompletionsStreamAdapter().build_request_kwargs(seen_inputs[0], provider=deepseek)
    if effort is None:
        assert "reasoning_effort" not in chat_kwargs
    else:
        assert chat_kwargs["reasoning_effort"] == effort
