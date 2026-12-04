"""Cross-layer timing regressions with synthetic SDK/tool events only.

These tests exercise the production runner boundaries without
calling a model provider or persisting author content.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agent.core.run_meter import AgentRunMeter
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.runtime import ResponseDone, TextDelta, run_native_streaming_agent


class _ScriptedClient:
    def __init__(self, stream_factory) -> None:
        self._stream_factory = stream_factory
        self.served_model = "synthetic-model"
        self.served_key_slot = None
        self.unrecovered_provider_error = None
        self.last_response_output_capped = False
        self.last_response_stop_basis = "completed"

    def take_call_timing(self):
        return None

    def take_thinking_before_answer(self):
        return None

    def stream_turn(self, _turn_input):
        return self._stream_factory()


def _response_usage(*, input_tokens: int, output_tokens: int):
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        input_tokens_details=SimpleNamespace(cached_tokens=0),
    )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_hooks_record_completed_model_and_preserve_usage_terminal():
    meter = AgentRunMeter()
    usage = _response_usage(input_tokens=2, output_tokens=3)

    async def stream():
        yield TextDelta("synthetic reply")
        yield ResponseDone(
            output_items=[
                {
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "synthetic reply", "annotations": []}],
                }
            ],
            usage=usage,
        )

    with (
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="synthetic-model")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record") as schedule_usage,
    ):
        events = [
            event
            async for event in run_native_streaming_agent(
                state={
                    "user_message": "synthetic request",
                    "messages": [],
                    "system_prompt": "synthetic system",
                    "run_meter": meter,
                },
                agent_type="loop",
                system_prompt="synthetic system",
                model_client=_ScriptedClient(stream),
            )
        ]

    assert [event.type for event in events] == [
        StreamEventType.MESSAGE_START,
        StreamEventType.TEXT,
        StreamEventType.MESSAGE_END,
    ]
    assert events[-1].data == {
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 2, "output_tokens": 3, "total_tokens": 5},
        "natural_text_eof": True,
    }
    schedule_usage.assert_called_once()
    report = meter.timing_report()["stage_timings"]
    assert report["model"]["count"] == 1
    assert report["model"]["error_count"] == 0
    assert report["model"]["interrupted_count"] == 0
    assert report["agent_loop"]["count"] == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_closes_pending_model_timing_as_error_without_fabricating_usage():
    meter = AgentRunMeter()

    async def stream():
        raise RuntimeError("synthetic provider failure")
        yield  # pragma: no cover - keeps this an async generator

    with (
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="synthetic-model")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record") as schedule_usage,
    ):
        events = [
            event
            async for event in run_native_streaming_agent(
                state={
                    "user_message": "synthetic request",
                    "messages": [],
                    "system_prompt": "synthetic system",
                    "run_meter": meter,
                },
                agent_type="loop",
                system_prompt="synthetic system",
                model_client=_ScriptedClient(stream),
            )
        ]

    assert [event.type for event in events] == [
        StreamEventType.MESSAGE_START,
        StreamEventType.ERROR,
    ]
    schedule_usage.assert_not_called()
    report = meter.timing_report()["stage_timings"]
    assert report["model"]["error_count"] == 1
    assert report["agent_loop"]["error_count"] == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_closes_pending_model_timing_as_interrupted_on_cancellation():
    meter = AgentRunMeter()
    model_started = asyncio.Event()
    never_finishes = asyncio.Event()

    async def stream():
        model_started.set()
        await never_finishes.wait()
        yield  # pragma: no cover - cancellation ends the stream first

    with (
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="synthetic-model")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record") as schedule_usage,
    ):
        event_stream = run_native_streaming_agent(
            state={
                "user_message": "synthetic request",
                "messages": [],
                "system_prompt": "synthetic system",
                "run_meter": meter,
            },
            agent_type="loop",
            system_prompt="synthetic system",
            model_client=_ScriptedClient(stream),
        )
        first = await event_stream.__anext__()
        assert first.type == StreamEventType.MESSAGE_START
        pending = asyncio.create_task(event_stream.__anext__())
        await model_started.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await event_stream.aclose()

    schedule_usage.assert_not_called()
    report = meter.timing_report()["stage_timings"]
    assert report["model"]["interrupted_count"] == 1
    assert report["agent_loop"]["interrupted_count"] == 1


def _tool_result(call_id: str, name: str, payload: dict) -> StreamEvent:
    return StreamEvent(
        type=StreamEventType.TOOL_RESULT,
        data={
            "tool_use_id": call_id,
            "name": name,
            "result": {
                "content": [
                    {"type": "text", "text": json.dumps(payload, ensure_ascii=False)}
                ]
            },
        },
    )
