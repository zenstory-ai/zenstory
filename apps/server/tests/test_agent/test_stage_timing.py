"""Synthetic monotonic-clock tests; no model requests or author content."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.core.run_meter import AgentRunMeter
from agent.runtime.usage_metering import ModelCallTimer, agent_usage_attribution, record_turn_usage


def test_stage_totals_max_and_interrupted_outcomes(monkeypatch):
    clock = iter([10.0, 12.0, 13.0, 16.0, 20.0, 24.0])
    monkeypatch.setattr("agent.core.run_meter.time.monotonic", lambda: next(clock))
    meter = AgentRunMeter(started_at=0.0)
    with meter.measure_stage("compaction"):
        pass
    with pytest.raises(ValueError), meter.measure_stage("compaction"):
        raise ValueError("synthetic-private-exception-must-not-appear")
    with pytest.raises(asyncio.CancelledError), meter.measure_stage("compaction"):
        raise asyncio.CancelledError
    timing = meter.timing_report()["stage_timings"]["compaction"]
    assert timing == {
        "count": 3,
        "total_ms": 9000.0,
        "max_ms": 4000.0,
        "error_count": 1,
        "interrupted_count": 1,
    }
    assert "private" not in str(meter.timing_report())


def test_first_boundaries_are_idempotent_and_not_budget_start(monkeypatch):
    monkeypatch.setattr("agent.core.run_meter.time.monotonic", lambda: 12.0)
    meter = AgentRunMeter(started_at=10.0, timing_origin=8.0)
    assert meter.timing_report()["first_body_persisted_ms"] is None
    meter.mark_first_tool_started()
    meter.mark_first_body_persisted()
    monkeypatch.setattr("agent.core.run_meter.time.monotonic", lambda: 20.0)
    meter.mark_first_tool_started()
    meter.mark_first_body_persisted()
    assert meter.first_tool_started_ms == 4000.0
    assert meter.first_body_persisted_ms == 4000.0
    assert meter.elapsed_s() == 10.0  # Existing wrap-up budget unchanged.


@pytest.mark.asyncio
async def test_model_hooks_exclude_tool_gap_and_keep_real_usage(monkeypatch):
    now = [10.0]
    monkeypatch.setattr("agent.runtime.usage_metering.time.monotonic", lambda: now[0])
    meter = AgentRunMeter(started_at=0.0)
    timer = ModelCallTimer(meter)
    attribution = agent_usage_attribution(None)
    response = SimpleNamespace(usage=SimpleNamespace(input_tokens=2, output_tokens=3))
    with patch("agent.runtime.usage_metering.schedule_llm_usage_record") as schedule:
        timer.start()
        now[0] = 12.0
        timer.finish("completed")
        record_turn_usage(attribution, model="synthetic-model", usage=response.usage, run_meter=meter)
        now[0] = 90.0  # Tool execution is not model time.
        timer.start()
        now[0] = 93.0
        timer.finish("interrupted")
        timer.finish("interrupted")  # Close is idempotent.
    assert schedule.call_count == 1
    assert schedule.call_args.kwargs["usage"] is response.usage
    assert meter.timing_report()["stage_timings"]["model"] == {
        "count": 2,
        "total_ms": 5000.0,
        "max_ms": 3000.0,
        "error_count": 0,
        "interrupted_count": 1,
    }


@pytest.mark.asyncio
async def test_usage_hook_writes_the_answered_attempt_timing_once():
    from services.usage.llm_usage_service import CallTiming

    timing = CallTiming("success", 12_000, 1_500)
    meter = AgentRunMeter(started_at=0.0)
    attribution = agent_usage_attribution(None)
    response = SimpleNamespace(usage=SimpleNamespace(input_tokens=2, output_tokens=3))
    with patch("agent.runtime.usage_metering.schedule_llm_usage_record") as schedule:
        record_turn_usage(
            attribution,
            model="deepseek-flash",
            usage=response.usage,
            timing=timing,
            run_meter=meter,
        )
        # An agent whose model reports no timing (tests, other models) keeps outcome NULL.
        record_turn_usage(
            attribution,
            model="synthetic-model",
            usage=response.usage,
            timing=None,
            run_meter=meter,
        )
    assert schedule.call_args_list[0].kwargs["timing"] is timing
    assert schedule.call_args_list[0].kwargs["model"] == "deepseek-flash"
    assert schedule.call_args_list[1].kwargs["timing"] is None


def test_role_timing_keeps_sdk_run_counter():
    meter = AgentRunMeter()
    meter.record_agent_run(123.0, agent_type="loop")
    meter.record_agent_run(300.0, agent_type="loop", outcome="interrupted")
    assert (meter.agent_runs, meter.llm_duration_ms) == (2, 423.0)
    report = meter.timing_report()
    assert report["stage_timings"]["agent_loop"]["total_ms"] == 423.0
    assert report["stage_timings"]["agent_loop"]["interrupted_count"] == 1
