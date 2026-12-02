"""Comprehensive unit & integration tests for the native Agent Core runner, tool executor, and usage metering.

Covers all critical scenarios from Issue #501 Phase 1 Section 5.3:
- Gap #2: ``GeneratorExit`` (``aclose``), ``CancelledError`` (``task.cancel``), and
  early-stop repetition teardown over real ``install_async_cost_guard`` + ``httpx.MockTransport``
  (zero ``RuntimeError``, <=2s teardown, conservative ``AICostReservation.settled_units``,
  0-token ``CALL_OUTCOME_CANCELLED`` ledger row, cleared ``state["run_items"]``).
- Gap #3: ``response.incomplete(reason="max_output_tokens")`` with ``<file>`` partial body
  and ``OUTPUT_CAPPED_KEY=True``, thinking-only truncation error, and real Chat Completions
  ``finish_reason="length"`` detection below 98% ratio.
- Gap #4: ``ProviderIncompleteResponseError`` non-refundable billing contract (no failover,
  ``unrecovered_provider_error=None``, ``ErrorCode.AGENT_RUN_FAILED``, ``retryable=True``,
  ``refundable=False`` after ``provider_attempted=True``, no ``error_source="model"``) vs
  upstream ``openai.APIStatusError`` (``error_source="model"``, ``refundable=True``).
- Gap #6: Multi-tool single turn strict sequential execution (``concurrency=1``),
  ``tool_call_scope(call_id)`` isolation, mid-batch ``ToolFailureBreaker`` / ``RepeatReadGuard``
  short-circuit with paired ``function_call_output`` items and sync Hook 5 stop.
- Gap #7: Pull-loop ``<file>`` & ``offer_reply_prebody`` interleaving (both
  ``<file>ch1</file> + create_file(ch2)`` and write-then-create ``<file>body</file> + create_file``)
  plus downstream slow consumer latency excluded from upstream ``stream_idle_timeout_s``.
- Gap #10: ``leaked_tool_call`` early stop preserving balanced prefix for ``FILE_BODY_RESUME``
  and ``ReasoningLoopGuard`` early stop on repeated reasoning units.
- Hook 1: ``past_wrap_up`` + ``remaining < SOFT_LANDING_TURNS`` overlap arming L3
  ``wall_clock_wrap_up``, ephemeral soft-landing prompt not persisted to ``run_items``,
  isolated ``promote_pending_reads`` failure not blocking ``begin_model_reply``.
- ``tool_not_found`` localized structured error (zh & en) without tripping ``ToolFailureBreaker``.
- ``RunExecutionPolicy.defer_wall_clock_soft_landing`` deferral vs direct ``ITERATION_EXHAUSTED``.
- ``ToolExecutor`` L2 overdue rules (cancel exemption, non-conflicting cap, same-target repeat cap),
  ``batch_replace_files`` cross-file breaker reset, ``record_turn_usage`` for both usage shapes,
  Stage 0 precheck & ``continuing`` flag, Hook 2 tool-arg progress throttling, Hook 5 ``max_turns`` /
  budget exhaustion, and Hook 6 boundary steering persistence.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from openai import AsyncOpenAI
from sqlmodel import select

from agent.core import llm_failover
from agent.core.llm_providers import (
    API_SURFACE_CHAT_COMPLETIONS,
    API_SURFACE_RESPONSES,
    DEEPSEEK,
    KEY_SLOT_PRIMARY,
    MINIMAX,
    SLOT_PRIMARY,
    ModelProvider,
)
from agent.core.round_outcome import RunOutcome
from agent.core.run_meter import AgentRunMeter
from agent.core.stream_errors import (
    MODEL_CALL_LIMIT_ERROR_TYPE,
    REPETITION_LOOP_STOP_REASON,
)
from agent.core.stream_processor import LEAKED_TOOL_CALL_STOP_REASON
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.runtime import (
    LANDING_LIMIT_WALL_CLOCK,
    MAX_TURNS_STOP_REASON,
    MODEL_CALL_BUDGET_STOP_REASON,
    NO_PROGRESS_STOP,
    OUTPUT_CAPPED_KEY,
    OUTPUT_TRUNCATED_STOP_REASON,
    RUN_DEADLINE_STOP_REASON,
    SOFT_LANDING_TURNS,
    TOOL_FAILURE_STOP_REASON,
    TOOL_PREPARING_STEP,
    WALL_CLOCK_WRAP_UP_ERROR_TYPE,
    FailoverStreamClient,
    ModelTurnInput,
    ProviderIncompleteResponseError,
    ProviderStreamEvent,
    ReasoningDelta,
    ResponseDone,
    ResponseStarted,
    RunExecutionPolicy,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallDone,
    ToolCallStart,
    ToolExecutor,
    agent_usage_attribution,
    handle_post_call_file_state,
    record_turn_usage,
    run_native_streaming_agent,
)
from agent.runtime import runner as runtime_runner
from agent.runtime.guards import (
    RepeatReadGuard,
    ToolFailureBreaker,
)
from agent.runtime.runner import _sanitized_early_stop_items
from agent.runtime.usage_metering import _reply_has_closed_file_block, _response_message_text
from agent.tools.tool_context import AgentRequestContext
from core.error_codes import ErrorCode
from models import AICostReservation, User
from models.llm_usage import CALL_OUTCOME_CANCELLED, LLMUsageEvent
from services.usage import cost_budget as budget
from services.usage import llm_usage_service
from services.usage.model_call_guard import (
    drain_pending_cost_settlements,
    install_async_cost_guard,
)

NOW = datetime(2026, 12, 1, 2, tzinfo=UTC)  # 10:00 Beijing


# ---------------------------------------------------------------------------
# Helpers & scripted doubles
# ---------------------------------------------------------------------------


def _make_state(
    *,
    user_message: str = "继续写第一章",
    language: str = "zh",
    run_meter: AgentRunMeter | None = None,
    run_outcome: RunOutcome | None = None,
    req_ctx: AgentRequestContext | None = None,
    history_items: list[dict[str, Any]] | None = None,
    run_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "project_id": "proj-native-1",
        "user_id": "user-native-1",
        "session_id": "sess-native-1",
        "user_message": user_message,
        "language": language,
        "history_items": list(history_items or []),
        "request_context": req_ctx
        or AgentRequestContext(
            project_id="proj-native-1",
            user_id="user-native-1",
            session_id="sess-native-1",
        ),
        "run_meter": run_meter or AgentRunMeter(),
        "run_outcome": run_outcome or RunOutcome(),
    }
    if run_items is not None:
        state["run_items"] = list(run_items)
    return state


def _msg_item(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def _fc_item(call_id: str, name: str, args: dict[str, Any] | str) -> dict[str, Any]:
    return {
        "type": "function_call",
        "call_id": call_id,
        "name": name,
        "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False),
        "status": "completed",
    }


@dataclass
class _ScriptedTurn:
    events: list[ProviderStreamEvent] | Callable[[ModelTurnInput], AsyncIterator[ProviderStreamEvent]]
    raise_exc: BaseException | None = None
    unrecovered_error: BaseException | None = None
    mark_transport_started: bool = True


class ScriptedModelClient:
    """Lightweight scripted ``FailoverStreamClient`` test double."""

    def __init__(
        self,
        turns: list[_ScriptedTurn],
        *,
        served_model: str = "MiniMax-M2.7",
        served_key_slot: str = "primary",
    ) -> None:
        self._turns = list(turns)
        self.received_inputs: list[ModelTurnInput] = []
        self.served_model: str | None = served_model
        self.served_key_slot: str | None = served_key_slot
        self.unrecovered_provider_error: BaseException | None = None
        self.last_response_output_capped: bool = False
        self.last_response_stop_basis: str = ""
        self.closed_streams: int = 0

    def take_call_timing(self):
        from models.llm_usage import CALL_OUTCOME_SUCCESS
        from services.usage.llm_usage_service import CallTiming

        return CallTiming(CALL_OUTCOME_SUCCESS, duration_ms=12, ttft_ms=4)

    def take_thinking_before_answer(self) -> tuple[int, int | None] | None:
        return (10, 5)

    async def stream_turn(
        self, turn_input: ModelTurnInput
    ) -> AsyncIterator[ProviderStreamEvent]:
        self.received_inputs.append(turn_input)
        self.unrecovered_provider_error = None
        self.last_response_output_capped = False
        self.last_response_stop_basis = ""
        turn = self._turns.pop(0)
        if turn.mark_transport_started:
            budget.notify_model_transport_start()
        try:
            if turn.raise_exc is not None:
                if turn.unrecovered_error is not None:
                    self.unrecovered_provider_error = turn.unrecovered_error
                raise turn.raise_exc
            if callable(turn.events):
                async for ev in turn.events(turn_input):
                    if isinstance(ev, ResponseDone):
                        self.last_response_output_capped = ev.output_capped
                        self.last_response_stop_basis = ev.stop_basis
                    yield ev
            else:
                for ev in turn.events:
                    if isinstance(ev, ResponseDone):
                        self.last_response_output_capped = ev.output_capped
                        self.last_response_stop_basis = ev.stop_basis
                    yield ev
        finally:
            self.closed_streams += 1


def _make_user(db_session, suffix: str) -> User:
    account = User(
        username=f"native_runner_{suffix}",
        email=f"native_runner_{suffix}@example.com",
        hashed_password="x",
    )
    db_session.add(account)
    db_session.commit()
    db_session.refresh(account)
    return account


def _make_provider(
    *,
    api_surface: str = API_SURFACE_RESPONSES,
    first_event_timeout_s: float = 10.0,
    stream_idle_timeout_s: float = 10.0,
) -> ModelProvider:
    if api_surface == API_SURFACE_RESPONSES:
        return ModelProvider(
            slot=SLOT_PRIMARY,
            kind=MINIMAX,
            api_key="test-key",
            base_url="https://api.minimax.test/v1",
            model=MINIMAX.default_model,
            reasoning_effort=None,
            key_slot=KEY_SLOT_PRIMARY,
            api_surface=API_SURFACE_RESPONSES,
            first_event_timeout_s=first_event_timeout_s,
            stream_idle_timeout_s=stream_idle_timeout_s,
        )
    return ModelProvider(
        slot=SLOT_PRIMARY,
        kind=DEEPSEEK,
        api_key="test-key",
        base_url="https://api.deepseek.test/v1",
        model=DEEPSEEK.default_model,
        reasoning_effort=None,
        key_slot=KEY_SLOT_PRIMARY,
        api_surface=API_SURFACE_CHAT_COMPLETIONS,
        first_event_timeout_s=first_event_timeout_s,
        stream_idle_timeout_s=stream_idle_timeout_s,
    )


def _sse_frame(event_name: str | None, payload: dict[str, Any] | str) -> bytes:
    data = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    if event_name:
        return f"event: {event_name}\ndata: {data}\n\n".encode()
    return f"data: {data}\n\n".encode()


def _setup_cost_and_usage_db(monkeypatch) -> None:
    """Fix the cost-budget clock for deterministic Beijing-day accounting."""
    monkeypatch.setattr(budget, "utcnow", lambda: NOW)


# ---------------------------------------------------------------------------
# Gap #2: GeneratorExit / CancelledError / Early-stop unified teardown & cost
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap2_generator_exit_aclose_settles_cost_and_records_cancelled_ledger(
    monkeypatch, db_session
):
    """aclose() mid-stream: zero RuntimeError, <=2s teardown, cost settled, 0-token cancelled ledger, run_items cleared."""
    _setup_cost_and_usage_db(monkeypatch)
    user = _make_user(db_session, "gap2_aclose")
    provider = _make_provider(api_surface=API_SURFACE_RESPONSES)

    async def fake_ordered(_sid):
        return [provider]

    monkeypatch.setattr(llm_failover, "aordered_providers", fake_ordered)

    stream_closed = asyncio.Event()

    class HangingResponsesByteStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield _sse_frame("response.created", {"type": "response.created", "response": {"id": "resp_1"}})
            yield _sse_frame(
                "response.output_text.delta",
                {"type": "response.output_text.delta", "delta": "第一章开篇文字"},
            )
            try:
                await asyncio.sleep(30)
            finally:
                stream_closed.set()

        async def aclose(self) -> None:
            stream_closed.set()

    transport = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=HangingResponsesByteStream(),
        )
    )
    http_client = httpx.AsyncClient(transport=transport)
    sdk_client = install_async_cost_guard(
        AsyncOpenAI(
            api_key=provider.api_key,
            base_url=provider.base_url,
            http_client=http_client,
            max_retries=0,
        )
    )

    req_ctx = AgentRequestContext(project_id="p-aclose", user_id=user.id, session_id="s-aclose")
    run_meter = AgentRunMeter()
    run_outcome = RunOutcome()
    state = _make_state(req_ctx=req_ctx, run_meter=run_meter, run_outcome=run_outcome)
    state["run_items"] = [{"role": "user", "content": "stale"}]

    attribution = agent_usage_attribution(req_ctx)
    failover_client = FailoverStreamClient(
        req_ctx.session_id,
        on_served=run_meter.record_served_model,
        on_served_provider=run_meter.record_served_provider,
        usage_attribution=attribution,
        client_factory=lambda _p: sdk_client,
    )

    with budget.budget_attribution(attribution):
        gen = run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="sys",
            request_context=req_ctx,
            model_client=failover_client,
        )
        received: list[StreamEvent] = []
        async for ev in gen:
            received.append(ev)
            if ev.type == StreamEventType.TEXT:
                break
        close_started = time.monotonic()
        await gen.aclose()
        close_elapsed = time.monotonic() - close_started

    assert close_elapsed < 2.0
    await asyncio.wait_for(stream_closed.wait(), timeout=2.0)
    await drain_pending_cost_settlements()
    await llm_usage_service.drain_pending_usage_records()
    await http_client.aclose()

    assert run_outcome.provider_attempted is True
    assert "run_items" not in state

    db_session.expire_all()
    reservations = db_session.exec(
        select(AICostReservation).where(AICostReservation.user_id == user.id)
    ).all()
    assert len(reservations) == 1
    assert reservations[0].settled_units is not None
    assert reservations[0].settled_units > 0

    usage_rows = db_session.exec(
        select(LLMUsageEvent).where(LLMUsageEvent.user_id == user.id)
    ).all()
    assert any(
        row.outcome == CALL_OUTCOME_CANCELLED and row.output_tokens == 0
        for row in usage_rows
    )


@pytest.mark.asyncio
async def test_gap2_task_cancel_settles_cost_and_records_cancelled_ledger(
    monkeypatch, db_session
):
    """task.cancel() (CancelledError) mid-stream settles cost reservation and logs cancelled ledger row."""
    _setup_cost_and_usage_db(monkeypatch)
    user = _make_user(db_session, "gap2_cancel")
    provider = _make_provider(api_surface=API_SURFACE_RESPONSES)

    async def fake_ordered(_sid):
        return [provider]

    monkeypatch.setattr(llm_failover, "aordered_providers", fake_ordered)

    got_text = asyncio.Event()

    class HangingStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield _sse_frame("response.created", {"type": "response.created", "response": {"id": "resp_c"}})
            yield _sse_frame(
                "response.output_text.delta",
                {"type": "response.output_text.delta", "delta": "片段一"},
            )
            await asyncio.sleep(30)

    transport = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=HangingStream(),
        )
    )
    http_client = httpx.AsyncClient(transport=transport)
    sdk_client = install_async_cost_guard(
        AsyncOpenAI(
            api_key=provider.api_key,
            base_url=provider.base_url,
            http_client=http_client,
            max_retries=0,
        )
    )

    req_ctx = AgentRequestContext(project_id="p-cancel", user_id=user.id, session_id="s-cancel")
    run_meter = AgentRunMeter()
    state = _make_state(req_ctx=req_ctx, run_meter=run_meter)
    attribution = agent_usage_attribution(req_ctx)
    failover_client = FailoverStreamClient(
        req_ctx.session_id,
        on_served=run_meter.record_served_model,
        on_served_provider=run_meter.record_served_provider,
        usage_attribution=attribution,
        client_factory=lambda _p: sdk_client,
    )

    async def runner_task() -> None:
        with budget.budget_attribution(attribution):
            async for ev in run_native_streaming_agent(
                state=state,
                agent_type="loop",
                system_prompt="sys",
                request_context=req_ctx,
                model_client=failover_client,
            ):
                if ev.type == StreamEventType.TEXT:
                    got_text.set()

    task = asyncio.create_task(runner_task())
    await asyncio.wait_for(got_text.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await drain_pending_cost_settlements()
    await llm_usage_service.drain_pending_usage_records()
    await http_client.aclose()

    assert "run_items" not in state
    assert run_meter.agent_runs == 1

    db_session.expire_all()
    reservations = db_session.exec(
        select(AICostReservation).where(AICostReservation.user_id == user.id)
    ).all()
    assert len(reservations) == 1
    assert reservations[0].settled_units is not None

    usage_rows = db_session.exec(
        select(LLMUsageEvent).where(LLMUsageEvent.user_id == user.id)
    ).all()
    assert any(row.outcome == CALL_OUTCOME_CANCELLED for row in usage_rows)


@pytest.mark.asyncio
async def test_gap2_repetition_early_stop_settles_cost_and_clears_run_items(
    monkeypatch, db_session
):
    """Text repetition loop early stop over cost-guarded stream settles reservation and emits MESSAGE_END+ERROR."""
    _setup_cost_and_usage_db(monkeypatch)
    user = _make_user(db_session, "gap2_rep")
    provider = _make_provider(api_surface=API_SURFACE_RESPONSES)

    async def fake_ordered(_sid):
        return [provider]

    monkeypatch.setattr(llm_failover, "aordered_providers", fake_ordered)

    # REPEAT_WINDOW_CHARS=800: a >=900-char block repeated 4 times triggers find_repetition_start immediately.
    passage = (
        "林砚站在青石台阶上望着远处沉沉的暮色，风吹过廊下铜铃发出一阵清脆的响声，"
        "他握紧手中泛黄的书信慢慢转身走向后院的石桥，桥下流水映出残阳与枯柳的影子，"
        "门房老周提着一盏昏黄的纸灯笼从月洞门外匆匆赶来，压低声音说城南码头的商船"
        "提前靠岸了，船上带来的旧账本和印鉴已经送进书房暗格里妥善收好，只等他亲自"
        "核对每一笔陈年旧账的来龙去脉，好决定明日早朝之前究竟该如何应对各方盘问。\n"
    ) * 6

    stream_closed = asyncio.Event()

    class RepeatingStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield _sse_frame("response.created", {"type": "response.created", "response": {"id": "resp_r"}})
            for _ in range(5):
                yield _sse_frame(
                    "response.output_text.delta",
                    {"type": "response.output_text.delta", "delta": passage},
                )
            try:
                await asyncio.sleep(10)
            finally:
                stream_closed.set()

        async def aclose(self) -> None:
            stream_closed.set()

    transport = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=RepeatingStream(),
        )
    )
    http_client = httpx.AsyncClient(transport=transport)
    sdk_client = install_async_cost_guard(
        AsyncOpenAI(
            api_key=provider.api_key,
            base_url=provider.base_url,
            http_client=http_client,
            max_retries=0,
        )
    )

    req_ctx = AgentRequestContext(project_id="p-rep", user_id=user.id, session_id="s-rep")
    run_meter = AgentRunMeter()
    state = _make_state(req_ctx=req_ctx, run_meter=run_meter)
    attribution = agent_usage_attribution(req_ctx)
    failover_client = FailoverStreamClient(
        req_ctx.session_id,
        on_served=run_meter.record_served_model,
        on_served_provider=run_meter.record_served_provider,
        usage_attribution=attribution,
        client_factory=lambda _p: sdk_client,
    )

    events: list[StreamEvent] = []
    with budget.budget_attribution(attribution):
        async for ev in run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="sys",
            request_context=req_ctx,
            model_client=failover_client,
        ):
            events.append(ev)

    await asyncio.wait_for(stream_closed.wait(), timeout=2.0)
    await drain_pending_cost_settlements()
    await llm_usage_service.drain_pending_usage_records()
    await http_client.aclose()

    assert [e.type for e in events[-2:]] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]
    assert events[-2].data["stop_reason"] == REPETITION_LOOP_STOP_REASON
    assert events[-1].data["reason"] == REPETITION_LOOP_STOP_REASON
    assert "run_items" not in state

    db_session.expire_all()
    reservations = db_session.exec(
        select(AICostReservation).where(AICostReservation.user_id == user.id)
    ).all()
    assert len(reservations) == 1
    assert reservations[0].settled_units is not None


# ---------------------------------------------------------------------------
# Gap #3: response.incomplete(max_output_tokens) + finish_reason="length"
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap3_responses_incomplete_max_output_tokens_marks_output_capped(monkeypatch):
    """Responses API response.incomplete(reason='max_output_tokens') yields MESSAGE_END(output_capped=True)."""
    provider = _make_provider(api_surface=API_SURFACE_RESPONSES)

    async def fake_ordered(_sid):
        return [provider]

    monkeypatch.setattr(llm_failover, "aordered_providers", fake_ordered)

    partial_body = "<file>\n第一章 正文写到一半突然截断"
    incomplete_resp = {
        "id": "resp_inc_1",
        "status": "incomplete",
        "incomplete_details": {"reason": "max_output_tokens"},
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "incomplete",
                "content": [{"type": "output_text", "text": partial_body, "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 500,
            "output_tokens": 2048,
            "total_tokens": 2548,
        },
    }

    body_bytes = (
        _sse_frame("response.created", {"type": "response.created", "response": {"id": "resp_inc_1"}})
        + _sse_frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": partial_body})
        + _sse_frame("response.incomplete", {"type": "response.incomplete", "response": incomplete_resp})
    )
    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body_bytes)
    )
    http_client = httpx.AsyncClient(transport=transport)
    sdk_client = AsyncOpenAI(
        api_key=provider.api_key, base_url=provider.base_url, http_client=http_client, max_retries=0
    )

    state = _make_state()
    failover_client = FailoverStreamClient(
        state["session_id"],
        on_served=state["run_meter"].record_served_model,
        on_served_provider=state["run_meter"].record_served_provider,
        client_factory=lambda _p: sdk_client,
    )

    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="sys",
            model_client=failover_client,
        )
    ]
    await http_client.aclose()

    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"
    assert events[-1].data.get(OUTPUT_CAPPED_KEY) is True
    assert events[-1].data["usage"]["output_tokens"] == 2048


@pytest.mark.asyncio
async def test_gap3_thinking_only_at_output_cap_emits_output_truncated_error():
    """Thinking-only ResponseDone with output_capped=True emits OUTPUT_TRUNCATED_STOP_REASON + ERROR."""
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ReasoningDelta("先梳理整章结构……"),
                    ResponseDone(
                        output_items=[
                            {
                                "type": "reasoning",
                                "summary": [{"type": "summary_text", "text": "先梳理整章结构……"}],
                            }
                        ],
                        usage={"input_tokens": 200, "output_tokens": 4096, "total_tokens": 4296},
                        output_capped=True,
                        stop_basis="response_incomplete_max_output_tokens",
                    ),
                ]
            )
        ]
    )
    state = _make_state()
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]

    assert [e.type for e in events[-2:]] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]
    assert events[-2].data["stop_reason"] == OUTPUT_TRUNCATED_STOP_REASON
    assert events[-1].data["code"] == ErrorCode.AGENT_OUTPUT_TRUNCATED
    assert events[-1].data["retryable"] is False
    assert events[-1].data["refundable"] is False
    assert "run_items" not in state


@pytest.mark.asyncio
async def test_gap3_chat_completions_real_finish_reason_length_marks_output_capped(monkeypatch):
    """ChatCompletions finish_reason='length' marks OUTPUT_CAPPED_KEY=True even below 98% token heuristic."""
    provider = _make_provider(api_surface=API_SURFACE_CHAT_COMPLETIONS)

    async def fake_ordered(_sid):
        return [provider]

    monkeypatch.setattr(llm_failover, "aordered_providers", fake_ordered)

    chunks = (
        _sse_frame(
            None,
            {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "deepseek-chat",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "半截正文"}, "finish_reason": None}],
            },
        )
        + _sse_frame(
            None,
            {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "deepseek-chat",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "length"}],
            },
        )
        + _sse_frame(
            None,
            {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "deepseek-chat",
                "choices": [],
                "usage": {"prompt_tokens": 300, "completion_tokens": 500, "total_tokens": 800},
            },
        )
        + b"data: [DONE]\n\n"
    )
    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=chunks)
    )
    http_client = httpx.AsyncClient(transport=transport)
    sdk_client = AsyncOpenAI(
        api_key=provider.api_key, base_url=provider.base_url, http_client=http_client, max_retries=0
    )

    state = _make_state()
    failover_client = FailoverStreamClient(
        state["session_id"],
        on_served=state["run_meter"].record_served_model,
        on_served_provider=state["run_meter"].record_served_provider,
        client_factory=lambda _p: sdk_client,
    )
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=failover_client
        )
    ]
    await http_client.aclose()

    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"
    assert events[-1].data.get(OUTPUT_CAPPED_KEY) is True
    assert events[-1].data["usage"]["output_tokens"] == 500
    assert state["run_meter"].last_prompt_tokens == 300


# ---------------------------------------------------------------------------
# Gap #4: ProviderIncompleteResponseError non-refundable billing contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap4_provider_incomplete_content_filter_non_refundable_after_transport():
    """ProviderIncompleteResponseError after transport start: non-model error, retryable=True, refundable=False."""
    run_outcome = RunOutcome()
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[],
                raise_exc=ProviderIncompleteResponseError(reason="content_filter", provider="minimax"),
                unrecovered_error=None,
                mark_transport_started=True,
            )
        ]
    )
    state = _make_state(run_outcome=run_outcome)
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]

    assert run_outcome.provider_attempted is True
    assert events[-1].type == StreamEventType.ERROR
    err = events[-1].data
    assert err["code"] == ErrorCode.AGENT_RUN_FAILED
    assert err["retryable"] is True
    assert err["refundable"] is False
    assert "error_source" not in err
    assert err["error_type"] == "ProviderIncompleteResponseError"


@pytest.mark.asyncio
async def test_gap4_provider_incomplete_before_transport_is_refundable():
    """Before provider transport starts (provider_attempted=False), errors remain refundable."""
    run_outcome = RunOutcome()
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[],
                raise_exc=ProviderIncompleteResponseError(reason="content_filter", provider="minimax"),
                unrecovered_error=None,
                mark_transport_started=False,
            )
        ]
    )
    state = _make_state(run_outcome=run_outcome)
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]

    assert run_outcome.provider_attempted is False
    err = events[-1].data
    assert err["refundable"] is True
    assert "error_source" not in err


@pytest.mark.asyncio
async def test_gap4_unrecovered_upstream_model_error_sets_error_source_model_and_refundable():
    """Unrecovered upstream API error sets error_source='model' and refundable=True even after transport."""
    run_outcome = RunOutcome()
    upstream_exc = openai.APIError(
        message="upstream 502",
        request=httpx.Request("POST", "https://api.minimax.test/v1/responses"),
        body=None,
    )
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[],
                raise_exc=upstream_exc,
                unrecovered_error=upstream_exc,
                mark_transport_started=True,
            )
        ]
    )
    state = _make_state(run_outcome=run_outcome)
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]

    assert run_outcome.provider_attempted is True
    err = events[-1].data
    assert err["error_source"] == "model"
    assert err["refundable"] is True


# ---------------------------------------------------------------------------
# Gap #6: Sequential concurrency=1 multi-tool + mid-batch trip + tool_call_scope
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap6_multi_tool_sequential_concurrency_one_and_mid_batch_breaker_trip(monkeypatch):
    """Multi-tool batch runs strictly sequentially (concurrency=1), isolates tool_call_scope,
    short-circuits remaining calls on breaker trip, and emits paired function_call_output."""
    from agent.runtime import tool_executor as te_mod

    active = 0
    max_concurrency = 0
    observed_call_ids: list[str | None] = []
    invocations = 0

    async def failing_edit(args, *, request_context=None, tool_call_id=None):
        nonlocal active, max_concurrency, invocations
        active += 1
        max_concurrency = max(max_concurrency, active)
        observed_call_ids.append(
            request_context.current_tool_call_id() if request_context is not None else tool_call_id
        )
        invocations += 1
        await asyncio.sleep(0.01)
        active -= 1
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "status": "error",
                            "error": "anchor not found",
                            "error_type": "anchor_not_found",
                        }
                    ),
                }
            ]
        }

    patched_funcs = dict(te_mod.TOOL_FUNCTIONS)
    patched_funcs["edit_file"] = failing_edit
    monkeypatch.setattr(te_mod, "TOOL_FUNCTIONS", patched_funcs)

    same_args = {"id": "file-1", "edits": [{"old_str": "a", "new_str": "b"}]}
    # 4 identical failing edit_file calls in a single turn:
    # Call 1..3 fail and trip ToolFailureBreaker (MAX_IDENTICAL_TOOL_FAILURES=3);
    # Call 4 MUST be short-circuited by L1 without calling handler!
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[
                            _fc_item("c1", "edit_file", same_args),
                            _fc_item("c2", "edit_file", same_args),
                            _fc_item("c3", "edit_file", same_args),
                            _fc_item("c4", "edit_file", same_args),
                        ],
                        usage={"input_tokens": 100, "output_tokens": 50},
                    ),
                ]
            ),
            # Must NEVER be reached because Hook 5 stops synchronously!
            _ScriptedTurn(events=[ResponseDone(output_items=[_msg_item("should not run")])]),
        ]
    )

    state = _make_state()
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]

    assert max_concurrency == 1
    assert invocations == 3
    assert observed_call_ids == ["c1", "c2", "c3"]
    assert len(model.received_inputs) == 1

    tool_uses = [e for e in events if e.type == StreamEventType.TOOL_USE]
    tool_results = [e for e in events if e.type == StreamEventType.TOOL_RESULT]
    assert [e.data["id"] for e in tool_uses] == ["c1", "c2", "c3", "c4"]
    assert [e.data["tool_use_id"] for e in tool_results] == ["c1", "c2", "c3", "c4"]
    # 4th call received short-circuit error from L1.
    fourth_payload = json.loads(tool_results[3].data["result"]["content"][0]["text"])
    assert fourth_payload["status"] == "error"

    assert [e.type for e in events[-2:]] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]
    assert events[-2].data["stop_reason"] == TOOL_FAILURE_STOP_REASON
    assert "run_items" not in state


@pytest.mark.asyncio
async def test_gap6_repeat_read_guard_trip_stops_synchronously_in_hook5(monkeypatch):
    """RepeatReadGuard trip halts the loop in Hook 5 with NO_PROGRESS_STOP + ERROR."""
    from agent.runtime import tool_executor as te_mod

    async def fake_read(_args, **_kwargs):
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {"status": "success", "data": [{"id": "f-loop", "title": "第一章", "content": "正文"}]}
                    ),
                }
            ]
        }

    patched_funcs = dict(te_mod.TOOL_FUNCTIONS)
    patched_funcs["read_files"] = fake_read
    monkeypatch.setattr(te_mod, "TOOL_FUNCTIONS", patched_funcs)

    read_args = {"ids": ["f-loop"]}
    # Repeated reads until RepeatReadGuard trips (no writes).
    turns = [
        _ScriptedTurn(
            events=[
                ResponseStarted(),
                ResponseDone(
                    output_items=[_fc_item(f"r-{i}", "read_files", read_args)],
                    usage={"input_tokens": 100, "output_tokens": 20},
                ),
            ]
        )
        for i in range(12)
    ]
    model = ScriptedModelClient(turns)
    state = _make_state()
    read_guard = RepeatReadGuard(request_context=state["request_context"])
    state["repeat_read_guard"] = read_guard

    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]

    assert read_guard.trip is not None
    assert len(model.received_inputs) < 12
    assert [e.type for e in events[-2:]] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]
    assert events[-2].data["stop_reason"] == NO_PROGRESS_STOP
    assert events[-1].data["reason"] == NO_PROGRESS_STOP


# ---------------------------------------------------------------------------
# Gap #7: Pull-loop <file> & offer_reply_prebody + downstream save vs idle timeout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap7_closed_file_body_then_create_file_and_prebody_claim(monkeypatch):
    """Verify both (a) <file>ch1</file> + create_file(ch2) and (b) write-then-create prebody claim."""
    from agent.runtime import tool_executor as te_mod

    # --- Case (a): pending ch1, reply writes closed <file>ch1</file> + calls create_file(ch2) ---
    req_ctx_a = AgentRequestContext(project_id="p-a", user_id="u-a", session_id="s-a")
    req_ctx_a.begin_model_reply()
    req_ctx_a.set_pending_empty_file("ch1-id", "第一章")

    create_called_a = False

    async def fake_create_a(_args, **_kwargs):
        nonlocal create_called_a
        create_called_a = True
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {"status": "success", "data": {"id": "ch2-id", "title": "第二章", "file_type": "draft"}}
                    ),
                }
            ]
        }

    patched_a = dict(te_mod.TOOL_FUNCTIONS)
    patched_a["create_file"] = fake_create_a
    monkeypatch.setattr(te_mod, "TOOL_FUNCTIONS", patched_a)

    ch1_text = "<file>\n第一章完整正文内容。\n</file>"
    model_a = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta(ch1_text),
                    ResponseDone(
                        output_items=[
                            _msg_item(ch1_text),
                            _fc_item("call-ch2", "create_file", {"title": "第二章", "file_type": "draft"}),
                        ],
                        usage={"input_tokens": 100, "output_tokens": 80},
                    ),
                ]
            ),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("已创建第二章。"),
                    ResponseDone(output_items=[_msg_item("已创建第二章。")]),
                ]
            ),
        ]
    )

    state_a = _make_state(req_ctx=req_ctx_a)
    events_a = [
        ev
        async for ev in run_native_streaming_agent(
            state=state_a, agent_type="loop", system_prompt="sys", model_client=model_a
        )
    ]
    assert create_called_a is True
    tool_res_a = next(e for e in events_a if e.type == StreamEventType.TOOL_RESULT)
    assert json.loads(tool_res_a.data["result"]["content"][0]["text"])["status"] == "success"

    # --- Case (b): NO pending file, reply writes <file>body</file> + calls create_file -> prebody offered! ---
    req_ctx_b = AgentRequestContext(project_id="p-b", user_id="u-b", session_id="s-b")
    claimed_prebody = False

    async def fake_create_b(_args, *, request_context=None, **_kwargs):
        nonlocal claimed_prebody
        assert request_context is not None
        claimed_prebody = request_context.take_reply_prebody()
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "status": "success",
                            "data": {"id": "pre-id", "title": "设定集", "body_in_reply": claimed_prebody},
                        }
                    ),
                }
            ]
        }

    patched_b = dict(te_mod.TOOL_FUNCTIONS)
    patched_b["create_file"] = fake_create_b
    monkeypatch.setattr(te_mod, "TOOL_FUNCTIONS", patched_b)

    prebody_text = "<file>\n这是先写正文再建文件的完整内容。\n</file>"
    model_b = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta(prebody_text),
                    ResponseDone(
                        output_items=[
                            _msg_item(prebody_text),
                            _fc_item("call-pre", "create_file", {"title": "设定集", "file_type": "notes"}),
                        ],
                        usage={"input_tokens": 100, "output_tokens": 80},
                    ),
                ]
            ),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("已保存设定集。"),
                    ResponseDone(output_items=[_msg_item("已保存设定集。")]),
                ]
            ),
        ]
    )

    state_b = _make_state(req_ctx=req_ctx_b)
    _ = [
        ev
        async for ev in run_native_streaming_agent(
            state=state_b, agent_type="loop", system_prompt="sys", model_client=model_b
        )
    ]
    assert claimed_prebody is True


@pytest.mark.asyncio
async def test_gap7_slow_downstream_consumer_does_not_trip_upstream_idle_timeout(monkeypatch):
    """Slow downstream consumer (simulating StreamAdapter DB save) sleeping longer than
    stream_idle_timeout_s during yield TEXT must NOT trip upstream idle timeout."""
    provider = _make_provider(
        api_surface=API_SURFACE_RESPONSES,
        first_event_timeout_s=2.0,
        stream_idle_timeout_s=0.12,
    )

    async def fake_ordered(_sid):
        return [provider]

    monkeypatch.setattr(llm_failover, "aordered_providers", fake_ordered)

    done_resp = {
        "id": "resp_slow_save",
        "status": "completed",
        "output": [_msg_item("<file>\n正文</file>完成")],
        "usage": {"input_tokens": 50, "output_tokens": 20, "total_tokens": 70},
    }
    sse_bytes = (
        _sse_frame("response.created", {"type": "response.created", "response": {"id": "resp_slow_save"}})
        + _sse_frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": "<file>\n正文</file>"})
        + _sse_frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": "完成"})
        + _sse_frame("response.completed", {"type": "response.completed", "response": done_resp})
    )
    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_bytes)
    )
    http_client = httpx.AsyncClient(transport=transport)
    sdk_client = AsyncOpenAI(
        api_key=provider.api_key, base_url=provider.base_url, http_client=http_client, max_retries=0
    )

    state = _make_state()
    failover_client = FailoverStreamClient(
        state["session_id"],
        client_factory=lambda _p: sdk_client,
    )

    events: list[StreamEvent] = []
    async for ev in run_native_streaming_agent(
        state=state, agent_type="loop", system_prompt="sys", model_client=failover_client
    ):
        events.append(ev)
        if ev.type == StreamEventType.TEXT and "</file>" in ev.data.get("text", ""):
            # Sleep > 2x stream_idle_timeout_s to simulate slow DB persistence.
            await asyncio.sleep(0.28)

    await http_client.aclose()
    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"
    assert not any(e.type == StreamEventType.ERROR for e in events)


# ---------------------------------------------------------------------------
# Gap #10: leaked_tool_call balanced prefix + ReasoningLoopGuard early stop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap10_leaked_tool_call_early_stop_preserves_balanced_prefix(monkeypatch):
    """leaked_tool_call during overdue <file> body early-stops with LEAKED_TOOL_CALL_STOP_REASON
    (no ERROR) and preserves only balanced prefix from completed turns in state['run_items']."""
    from agent.runtime import tool_executor as te_mod

    req_ctx = AgentRequestContext(project_id="p-leak", user_id="u-leak", session_id="s-leak")

    async def fake_write_chapter(_args, *, request_context=None, **_kwargs):
        assert request_context is not None
        request_context.set_pending_empty_file("ch1-leak", "第一章")
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "status": "success",
                            "data": {"id": "ch1-leak", "title": "第一章", "awaiting_body": True},
                        }
                    ),
                }
            ]
        }

    patched = dict(te_mod.TOOL_FUNCTIONS)
    patched["write_chapter"] = fake_write_chapter
    monkeypatch.setattr(te_mod, "TOOL_FUNCTIONS", patched)

    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[
                            _fc_item("call-wc", "write_chapter", {"chapter": 1, "title": "第一章"}),
                        ],
                        usage={"input_tokens": 120, "output_tokens": 30},
                    ),
                ]
            ),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    # Model leaks tool_call XML head instead of writing <file> body.
                    TextDelta("<tool_call>"),
                    TextDelta("should_never_be_reached"),
                    ResponseDone(output_items=[_msg_item("never")]),
                ]
            ),
        ]
    )

    state = _make_state(req_ctx=req_ctx)
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]

    assert not any(e.type == StreamEventType.ERROR for e in events)
    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == LEAKED_TOOL_CALL_STOP_REASON
    assert events[-1].data["usage"]["input_tokens"] == 120

    # state["run_items"] preserves balanced prefix from Turn 1 (user + function_call + function_call_output).
    saved = state.get("run_items")
    assert isinstance(saved, list)
    types_and_roles = [(item.get("type") or item.get("role")) for item in saved]
    assert types_and_roles == ["user", "function_call", "function_call_output"]


def test_gap10_sanitized_early_stop_items_strips_dangling_reasoning_and_unpaired_call():
    """_sanitized_early_stop_items drops trailing reasoning and unpaired function_call items."""
    raw = [
        {"role": "user", "content": "写第一章"},
        {"type": "function_call", "call_id": "c1", "name": "write_chapter", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "{}"},
        {"type": "reasoning", "summary": [{"type": "summary_text", "text": "dangling"}]},
        {"type": "function_call", "call_id": "c2", "name": "edit_file", "arguments": "{}"},
    ]
    cleaned = _sanitized_early_stop_items(raw)
    assert cleaned == raw[:3]


@pytest.mark.asyncio
async def test_gap10_reasoning_loop_guard_early_stop():
    """ReasoningLoopGuard triggers early stop on repeated reasoning deltas with REPETITION_LOOP_STOP_REASON."""
    # Feed >= 256 identical non-numeric sentence units to exceed ReasoningLoopGuard's LOOP_WINDOW.
    repeated_chunk = "先确认这一段人物动机是否连贯。\n再确认这一段伏笔是否回收。\n" * 140
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ReasoningDelta(repeated_chunk),
                    ReasoningDelta(repeated_chunk),
                    TextDelta("should never appear"),
                    ResponseDone(output_items=[_msg_item("never")]),
                ]
            )
        ]
    )
    state = _make_state()
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]

    assert not any(e.type == StreamEventType.TEXT for e in events)
    assert [e.type for e in events[-2:]] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]
    assert events[-2].data["stop_reason"] == REPETITION_LOOP_STOP_REASON
    assert events[-1].data["reason"] == REPETITION_LOOP_STOP_REASON
    assert "run_items" not in state


# ---------------------------------------------------------------------------
# Hook 1: past_wrap_up + remaining < SOFT_LANDING_TURNS overlap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hook1_past_wrap_up_overlap_arms_wall_clock_landing_and_blocks_tools(monkeypatch):
    """CRITICAL: When BOTH remaining < SOFT_LANDING_TURNS AND past_wrap_up are True,
    record_wall_clock_landing_call() MUST still be called so L3 wall_clock_wrap_up arms."""
    monkeypatch.setattr(runtime_runner, "AGENT_TOOL_CALL_MAX_ITERATIONS", 3)

    run_meter = AgentRunMeter(
        max_model_calls=20,
        started_at=time.monotonic() - 1000.0,
        wrap_up_after_s=10.0,
    )
    assert run_meter.past_wrap_up is True

    tool_called = False
    from agent.runtime import tool_executor as te_mod

    async def should_not_run(_args, **_kwargs):
        nonlocal tool_called
        tool_called = True
        return {"content": [{"type": "text", "text": json.dumps({"status": "success"})}]}

    patched = dict(te_mod.TOOL_FUNCTIONS)
    patched["read_files"] = should_not_run
    monkeypatch.setattr(te_mod, "TOOL_FUNCTIONS", patched)

    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[_fc_item("c-wrap", "read_files", {"ids": ["f1"]})],
                        usage={"input_tokens": 50, "output_tokens": 10},
                    ),
                ]
            ),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("阶段总结如下。"),
                    ResponseDone(
                        output_items=[_msg_item("阶段总结如下。")],
                        usage={"input_tokens": 80, "output_tokens": 20},
                    ),
                ]
            ),
        ]
    )

    state = _make_state(run_meter=run_meter)
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="STATIC_SYSTEM_PROMPT",
            model_client=model,
        )
    ]

    # Turn 1 had remaining = 3 - 1 = 2 < SOFT_LANDING_TURNS (3) AND past_wrap_up=True!
    assert run_meter.wall_clock_landing_injected is True
    assert run_meter.wall_clock_landing_calls == 2
    # Tool call on Turn 1 was synchronously blocked by L3 wall_clock_wrap_up.
    assert tool_called is False
    tool_res = next(e for e in events if e.type == StreamEventType.TOOL_RESULT)
    res_payload = json.loads(tool_res.data["result"]["content"][0]["text"])
    assert res_payload["error_type"] == WALL_CLOCK_WRAP_UP_ERROR_TYPE
    # Ephemeral soft-landing reminder was NOT persisted into state["run_items"] and system_prompt untouched.
    assert all(inp.system_prompt == "STATIC_SYSTEM_PROMPT" for inp in model.received_inputs)
    assert any("系统提醒" in str(item.get("content", "")) for item in model.received_inputs[0].items)
    assert not any("系统提醒" in str(item.get("content", "")) for item in state["run_items"])


@pytest.mark.asyncio
async def test_hook1_promote_pending_reads_error_does_not_block_begin_model_reply():
    """Isolated try/except in Hook 1: promote_pending_reads failure still advances reply_seq."""
    req_ctx = AgentRequestContext(project_id="p-iso", user_id="u-iso", session_id="s-iso")

    def boom():
        raise RuntimeError("promote failed")

    req_ctx.promote_pending_reads = boom  # type: ignore[method-assign]

    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[ResponseStarted(), TextDelta("ok"), ResponseDone(output_items=[_msg_item("ok")])]
            )
        ]
    )
    state = _make_state(req_ctx=req_ctx)
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]
    assert req_ctx.model_reply_seq() == 1
    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"


# ---------------------------------------------------------------------------
# tool_not_found handling (zh & en, never trips ToolFailureBreaker)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("language,expected_fragment", [("zh", "不在当前可用的工具清单里"), ("en", "not in the currently available tool list")])
async def test_tool_not_found_localized_and_never_trips_breaker(language, expected_fragment):
    """Unknown or retired tool names return localized tool_not_found and never trip ToolFailureBreaker."""
    breaker = ToolFailureBreaker()
    executor = ToolExecutor(failure_breaker=breaker, english=(language == "en"))

    for _ in range(5):
        out = await executor.execute("retired_ghost_tool", '{"x": 1}')
        payload = json.loads(out)
        assert payload["status"] == "error"
        assert payload["error_type"] == "tool_not_found"
        assert payload["tool_name"] == "retired_ghost_tool"
        assert expected_fragment in payload["error"]

    assert breaker.is_open is False
    assert breaker.trip is None


@pytest.mark.asyncio
async def test_tool_not_found_in_runner_returns_error_to_model_without_raising():
    """End-to-end runner handles unknown tool call cleanly and continues to next model turn."""
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[_fc_item("c-ghost", "nonexistent_tool", {"foo": "bar"})],
                        usage={"input_tokens": 50, "output_tokens": 10},
                    ),
                ]
            ),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("已改用可用方式回答。"),
                    ResponseDone(output_items=[_msg_item("已改用可用方式回答。")]),
                ]
            ),
        ]
    )
    state = _make_state()
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state, agent_type="loop", system_prompt="sys", model_client=model
        )
    ]

    tool_res = next(e for e in events if e.type == StreamEventType.TOOL_RESULT)
    payload = json.loads(tool_res.data["result"]["content"][0]["text"])
    assert payload["error_type"] == "tool_not_found"
    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"


# ---------------------------------------------------------------------------
# RunExecutionPolicy.defer_wall_clock_soft_landing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("defer", [True, False])
async def test_run_execution_policy_defer_wall_clock_soft_landing(defer):
    """defer_wall_clock_soft_landing=True stores payload on run_policy and ends with end_turn."""
    run_meter = AgentRunMeter(
        max_model_calls=50,
        started_at=time.monotonic() - 1000.0,
        wrap_up_after_s=10.0,
    )
    policy = RunExecutionPolicy(defer_wall_clock_soft_landing=defer)
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("自查完毕。"),
                    ResponseDone(
                        output_items=[_msg_item("自查完毕。")],
                        usage={"input_tokens": 100, "output_tokens": 20},
                    ),
                ]
            )
        ]
    )
    state = _make_state(run_meter=run_meter)
    events = [
        ev
        async for ev in run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="sys",
            run_policy=policy,
            model_client=model,
        )
    ]

    exhausted_events = [e for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    message_end = events[-1]
    assert message_end.type == StreamEventType.MESSAGE_END

    if defer:
        assert exhausted_events == []
        assert policy.deferred_wall_clock_exhausted is not None
        assert policy.deferred_wall_clock_exhausted["limit"] == LANDING_LIMIT_WALL_CLOCK
        assert message_end.data["stop_reason"] == "end_turn"
    else:
        assert len(exhausted_events) == 1
        assert exhausted_events[0].data["limit"] == LANDING_LIMIT_WALL_CLOCK
        assert policy.deferred_wall_clock_exhausted is None
        assert message_end.data["stop_reason"] == RUN_DEADLINE_STOP_REASON


# ---------------------------------------------------------------------------
# Additional ToolExecutor, UsageMetering, Stage 0, Hook 2/5/6 invariants
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_executor_l2_overdue_cancel_non_conflicting_cap_and_batch_replace_reset():
    """Verify L2 overdue non-conflicting cap (2 allowed + reminder, 3rd blocked),
    exact delete_file cancel exemption clearing pending entry, and batch_replace_files breaker reset."""
    req_ctx = AgentRequestContext(project_id="p-l2", user_id="u-l2", session_id="s-l2")
    req_ctx.begin_model_reply()
    req_ctx.set_pending_empty_file("pend-1", "第一章", version="2026-12-01T00:00:00")
    req_ctx.begin_model_reply()  # Now overdue!

    async def fake_read(_args, **_kwargs):
        return {"content": [{"type": "text", "text": json.dumps({"status": "success", "data": []})}]}

    async def fake_delete(_args, **_kwargs):
        return {"content": [{"type": "text", "text": json.dumps({"status": "success", "mutation_applied": True})}]}

    async def fake_batch_replace(_args, **_kwargs):
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "status": "success",
                            "mutation_applied": True,
                            "data": {"files": [{"id": "f-a"}, {"id": "f-b"}]},
                        }
                    ),
                }
            ]
        }

    breaker = ToolFailureBreaker()
    breaker.consecutive_failures = 5
    executor = ToolExecutor(
        request_context=req_ctx,
        failure_breaker=breaker,
        exposed_tool_names={"read_files", "delete_file", "batch_replace_files"},
        tool_functions={
            "read_files": fake_read,
            "delete_file": fake_delete,
            "batch_replace_files": fake_batch_replace,
        },
    )

    # First 2 non-conflicting reads allowed with pending_file_reminder attached.
    out1 = json.loads(await executor.execute("read_files", '{"ids": ["other"]}'))
    assert out1["status"] == "success"
    assert "pending_file_reminder" in out1
    out2 = json.loads(await executor.execute("read_files", '{"ids": ["other"]}'))
    assert out2["status"] == "success"
    assert "pending_file_reminder" in out2
    # 3rd non-conflicting read blocked with file_body_pending.
    out3 = json.loads(await executor.execute("read_files", '{"ids": ["other"]}'))
    assert out3["status"] == "error"
    assert out3["error_type"] == "file_body_pending"

    # Exact non-recursive delete_file cancels pending empty file and clears guard.
    del_out = json.loads(await executor.execute("delete_file", '{"id": "pend-1", "recursive": false}'))
    assert del_out["status"] == "success"
    assert not req_ctx.has_pending_empty_file()

    # batch_replace_files cross-file write resets consecutive_failures.
    br_out = json.loads(await executor.execute("batch_replace_files", "{}"))
    assert br_out["status"] == "success"
    assert breaker.consecutive_failures == 0


@pytest.mark.asyncio
async def test_stage0_precheck_continuing_read_guard_and_boundary_steering(monkeypatch):
    """Verify Stage 0 exhausted precheck, continuing=True preserving read_guard, and Hook 6 steering flush."""
    # 1) Exhausted precheck -> immediate ERROR, no MESSAGE_START, no agent_run counted.
    exhausted_meter = AgentRunMeter(max_model_calls=2, model_calls=2)
    state_ex = _make_state(run_meter=exhausted_meter)
    events_ex = [
        ev
        async for ev in run_native_streaming_agent(
            state=state_ex, agent_type="loop", system_prompt="sys", model_client=ScriptedModelClient([])
        )
    ]
    assert len(events_ex) == 1
    assert events_ex[0].type == StreamEventType.ERROR
    assert events_ex[0].data["error_type"] == MODEL_CALL_LIMIT_ERROR_TYPE
    assert exhausted_meter.agent_runs == 0

    # 2) continuing=True must NOT call read_guard.begin_agent_run().
    req_ctx = AgentRequestContext(project_id="p-cont", user_id="u-cont", session_id="s-cont")
    read_guard = RepeatReadGuard(request_context=req_ctx)
    begin_calls = 0
    orig_begin = read_guard.begin_agent_run

    def spy_begin():
        nonlocal begin_calls
        begin_calls += 1
        return orig_begin()

    read_guard.begin_agent_run = spy_begin  # type: ignore[method-assign]

    from agent.runtime import tool_executor as te_mod

    async def fake_read(_args, **_kwargs):
        return {"content": [{"type": "text", "text": json.dumps({"status": "success", "data": []})}]}

    patched = dict(te_mod.TOOL_FUNCTIONS)
    patched["read_files"] = fake_read
    monkeypatch.setattr(te_mod, "TOOL_FUNCTIONS", patched)

    steering_queue = [
        [],  # initial steering
        [{"id": "st-1", "content": "请顺便把结局改短一点"}],  # boundary steering after tool
    ]

    async def get_steering():
        return steering_queue.pop(0) if steering_queue else []

    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ToolCallStart(output_index=0, item_id="fc_1", call_id="c-st", name="edit_file"),
                    ToolCallArgsDelta(output_index=0, item_id="fc_1", delta="x" * 1600),
                    ToolCallDone(output_index=0, item_id="fc_1", call_id="c-st", name="read_files", arguments="{}"),
                    ResponseDone(
                        output_items=[_fc_item("c-st", "read_files", {"ids": ["f1"]})],
                        usage={"input_tokens": 80, "output_tokens": 15},
                    ),
                ]
            ),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("完成。"),
                    ResponseDone(
                        output_items=[_msg_item("完成。")],
                        usage={"input_tokens": 100, "output_tokens": 10},
                    ),
                ]
            ),
        ]
    )

    state_cont = _make_state(
        req_ctx=req_ctx,
        run_items=[{"role": "user", "content": "上一轮消息"}],
    )
    state_cont["repeat_read_guard"] = read_guard

    events_cont = [
        ev
        async for ev in run_native_streaming_agent(
            state=state_cont,
            agent_type="loop",
            system_prompt="sys",
            get_steering_messages=get_steering,
            model_client=model,
        )
    ]

    assert begin_calls == 0
    # Hook 2 emitted TOOL_PREPARING_STEP for both ToolCallStart and >=1500 byte ToolCallArgsDelta.
    prep_events = [
        e
        for e in events_cont
        if e.type == StreamEventType.THINKING and e.data.get("step") == TOOL_PREPARING_STEP
    ]
    assert len(prep_events) == 2
    # Hook 6 flushed mid_run_steering to state["pending_steering"].
    assert state_cont.get("pending_steering") == ["请顺便把结局改短一点"]


@pytest.mark.asyncio
async def test_hook5_max_turns_and_budget_exhausted_after_tools(monkeypatch):
    """Hook 5 checks run_meter.exhausted (budget_stopped) before max_turns, and hard-exhausts max_turns after tools."""
    from agent.runtime import tool_executor as te_mod

    async def fake_read(_args, **_kwargs):
        return {"content": [{"type": "text", "text": json.dumps({"status": "success", "data": []})}]}

    patched = dict(te_mod.TOOL_FUNCTIONS)
    patched["read_files"] = fake_read
    monkeypatch.setattr(te_mod, "TOOL_FUNCTIONS", patched)

    # Case 1: max_turns=1 reached after tool execution -> hard max_turns_exhausted + run_items cleared.
    monkeypatch.setattr(runtime_runner, "AGENT_TOOL_CALL_MAX_ITERATIONS", 1)
    model_mt = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[_fc_item("c-mt", "read_files", {"ids": ["f1"]})],
                        usage={"input_tokens": 50, "output_tokens": 10},
                    ),
                ]
            )
        ]
    )
    state_mt = _make_state(run_meter=AgentRunMeter(max_model_calls=10))
    events_mt = [
        ev
        async for ev in run_native_streaming_agent(
            state=state_mt, agent_type="loop", system_prompt="sys", model_client=model_mt
        )
    ]
    assert any(e.type == StreamEventType.ITERATION_EXHAUSTED for e in events_mt)
    assert events_mt[-1].type == StreamEventType.MESSAGE_END
    assert events_mt[-1].data["stop_reason"] == MAX_TURNS_STOP_REASON
    assert "run_items" not in state_mt

    # Case 2: run_meter.exhausted after tools takes priority over max_turns -> budget_stopped + ERROR.
    model_bg = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[_fc_item("c-bg", "read_files", {"ids": ["f2"]})],
                        usage={"input_tokens": 50, "output_tokens": 10},
                    ),
                ]
            )
        ]
    )
    meter_bg = AgentRunMeter(max_model_calls=1)
    state_bg = _make_state(run_meter=meter_bg)
    events_bg = [
        ev
        async for ev in run_native_streaming_agent(
            state=state_bg, agent_type="loop", system_prompt="sys", model_client=model_bg
        )
    ]
    assert meter_bg.budget_stopped is True
    assert [e.type for e in events_bg[-2:]] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]
    assert events_bg[-2].data["stop_reason"] == MODEL_CALL_BUDGET_STOP_REASON
    assert events_bg[-1].data["error_type"] == MODEL_CALL_LIMIT_ERROR_TYPE


def test_usage_metering_handles_both_usage_shapes_and_file_probes(monkeypatch):
    """record_turn_usage updates last_prompt_tokens for both ChatCompletions and Responses usage;
    _response_message_text and _reply_has_closed_file_block work on canonical dict output items."""
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "agent.runtime.usage_metering.schedule_llm_usage_record",
        lambda attr, **kw: recorded.append({"attr": attr, **kw}),
    )

    req_ctx = AgentRequestContext(project_id="p-u", user_id="u-u", session_id="s-u")
    meter = AgentRunMeter()
    attr = agent_usage_attribution(req_ctx)

    # Chat Completions usage shape (prompt_tokens / completion_tokens).
    chat_usage = SimpleNamespace(
        prompt_tokens=1234,
        completion_tokens=456,
        completion_tokens_details=SimpleNamespace(reasoning_tokens=100),
    )
    record_turn_usage(
        attr,
        model="deepseek-chat",
        usage=chat_usage,
        run_meter=meter,
        thinking_before_answer=(50, 10),
    )
    assert meter.last_prompt_tokens == 1234

    # Responses usage shape (input_tokens / output_tokens).
    resp_usage = SimpleNamespace(
        input_tokens=5678,
        output_tokens=321,
        output_tokens_details=SimpleNamespace(reasoning_tokens=80),
    )
    record_turn_usage(
        attr,
        model="MiniMax-M2.7",
        usage=resp_usage,
        run_meter=meter,
        thinking_before_answer=(30, 5),
        key_slot="primary",
    )
    assert meter.last_prompt_tokens == 5678
    assert len(recorded) == 2

    # File probes & idempotent handle_post_call_file_state.
    items = [
        {"type": "reasoning", "summary": [{"type": "summary_text", "text": "thinking"}]},
        _msg_item("<file>\n正文内容\n</file>"),
    ]
    assert _response_message_text(items) == "<file>\n正文内容\n</file>"
    assert _reply_has_closed_file_block("<file>\n正文内容\n</file>") is True
    assert _reply_has_closed_file_block("<file>\n未闭合") is False

    # When no pending file, handle_post_call_file_state offers prebody.
    handle_post_call_file_state(req_ctx, items)
    assert req_ctx.take_reply_prebody() is True
    # Calling again with a pending file marks streamed idempotently.
    req_ctx.begin_model_reply()
    req_ctx.set_pending_empty_file("f-id", "第一章")
    handle_post_call_file_state(req_ctx, items)
    assert req_ctx.overdue_file_bodies() == []
    assert SOFT_LANDING_TURNS == 3
