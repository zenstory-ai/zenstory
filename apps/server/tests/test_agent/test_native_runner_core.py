"""Focused integration tests for native Agent Core runner invariants not covered by migrated suites.

Retains genuinely unique native-runtime guarantees:
- Gap #2: ``GeneratorExit`` (``aclose``), ``CancelledError`` (``task.cancel``), and text repetition
  early-stop teardown over real ``install_async_cost_guard`` + ``httpx.MockTransport``
  (<=2s teardown, conservative ``AICostReservation.settled_units``, 0-token ``CALL_OUTCOME_CANCELLED``
  ledger row, cleared ``state["run_items"]``).
- Gap #3: Real Chat Completions ``finish_reason="length"`` detection below 98% token heuristic
  through ``run_native_streaming_agent``.
- Gap #4: ``ProviderIncompleteResponseError`` non-refundable billing contract (``refundable=False``
  after transport start, ``refundable=True`` before transport start, no ``error_source="model"``)
  contrasted against unrecovered upstream ``openai.APIError`` (``error_source="model"``, refundable).
- Gap #6: Multi-tool single-turn strict sequential execution (``concurrency=1``),
  ``tool_call_scope(call_id)`` isolation, mid-batch ``ToolFailureBreaker`` short-circuit with
  paired ``TOOL_USE`` / ``TOOL_RESULT`` events and synchronous Hook 5 stop.
- Gap #7: Pull-loop ``<file>`` + ``create_file`` & ``offer_reply_prebody`` interleaving, plus
  downstream slow consumer latency excluded from upstream ``stream_idle_timeout_s``.
- Gap #10: ``leaked_tool_call`` early stop preserving balanced completed prefix in ``state["run_items"]``.
- Hook 1: ``past_wrap_up`` + ``remaining < SOFT_LANDING_TURNS`` overlap arming L3 ``wall_clock_wrap_up``
  without persisting ephemeral reminders or mutating ``system_prompt``.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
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
from agent.core.output_truncation import INTERRUPTED_ROUND_NOTES, is_interrupted_round_note
from agent.core.round_outcome import RunOutcome
from agent.core.run_meter import AgentRunMeter
from agent.core.stream_errors import REPETITION_LOOP_STOP_REASON
from agent.core.stream_processor import LEAKED_TOOL_CALL_STOP_REASON
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.runtime import (
    OUTPUT_CAPPED_KEY,
    OUTPUT_TRUNCATED_STOP_REASON,
    TOOL_FAILURE_STOP_REASON,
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
    agent_usage_attribution,
    run_native_streaming_agent,
)
from agent.runtime import runner as runtime_runner
from agent.runtime import tool_executor as te_mod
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
# Shared helpers & scripted doubles
# ---------------------------------------------------------------------------


def _make_state(
    *,
    user_message: str = "继续写第一章",
    language: str = "zh",
    run_meter: AgentRunMeter | None = None,
    run_outcome: RunOutcome | None = None,
    req_ctx: AgentRequestContext | None = None,
    run_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "project_id": "proj-native-1",
        "user_id": "user-native-1",
        "session_id": "sess-native-1",
        "user_message": user_message,
        "language": language,
        "history_items": [],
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


def _mcp_json(payload: dict[str, Any]) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}


def _patch_tool(monkeypatch, name: str, fn: Callable[..., Any]) -> None:
    patched = dict(te_mod.TOOL_FUNCTIONS)
    patched[name] = fn
    monkeypatch.setattr(te_mod, "TOOL_FUNCTIONS", patched)


@dataclass
class _ScriptedTurn:
    events: list[ProviderStreamEvent]
    raise_exc: BaseException | None = None
    unrecovered_error: BaseException | None = None
    mark_transport_started: bool = True


class ScriptedModelClient:
    """Lightweight scripted ``FailoverStreamClient`` test double."""

    def __init__(self, turns: list[_ScriptedTurn]) -> None:
        self._turns = list(turns)
        self.received_inputs: list[ModelTurnInput] = []
        self.served_model: str | None = "MiniMax-M2.7"
        self.served_key_slot: str | None = "primary"
        self.unrecovered_provider_error: BaseException | None = None
        self.last_response_output_capped: bool = False
        self.last_response_stop_basis: str = ""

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
        if turn.raise_exc is not None:
            if turn.unrecovered_error is not None:
                self.unrecovered_provider_error = turn.unrecovered_error
            raise turn.raise_exc
        for ev in turn.events:
            if isinstance(ev, ResponseDone):
                self.last_response_output_capped = ev.output_capped
                self.last_response_stop_basis = ev.stop_basis
            yield ev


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
    is_resp = api_surface == API_SURFACE_RESPONSES
    kind = MINIMAX if is_resp else DEEPSEEK
    return ModelProvider(
        slot=SLOT_PRIMARY,
        kind=kind,
        api_key="test-key",
        base_url=f"https://api.{kind.name}.test/v1",
        model=kind.default_model,
        reasoning_effort=None,
        key_slot=KEY_SLOT_PRIMARY,
        api_surface=api_surface,
        first_event_timeout_s=first_event_timeout_s,
        stream_idle_timeout_s=stream_idle_timeout_s,
    )


def _sse_frame(event_name: str | None, payload: dict[str, Any] | str) -> bytes:
    data = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return (f"event: {event_name}\ndata: {data}\n\n" if event_name else f"data: {data}\n\n").encode()


def _hanging_byte_stream(
    frames: list[bytes],
    *,
    closed_event: asyncio.Event | None = None,
    sleep_s: float = 30.0,
) -> httpx.AsyncByteStream:
    class _Stream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for frame in frames:
                yield frame
            try:
                await asyncio.sleep(sleep_s)
            finally:
                if closed_event is not None:
                    closed_event.set()

        async def aclose(self) -> None:
            if closed_event is not None:
                closed_event.set()

    return _Stream()


def _wire_http_failover(
    monkeypatch,
    *,
    provider: ModelProvider,
    session_id: str,
    response_factory: Callable[[httpx.Request], httpx.Response],
    run_meter: AgentRunMeter | None = None,
    usage_attribution: Any = None,
    with_cost_guard: bool = False,
) -> tuple[FailoverStreamClient, httpx.AsyncClient]:
    async def fake_ordered(_sid):
        return [provider]

    monkeypatch.setattr(llm_failover, "aordered_providers", fake_ordered)
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(response_factory))
    sdk_client = AsyncOpenAI(
        api_key=provider.api_key,
        base_url=provider.base_url,
        http_client=http_client,
        max_retries=0,
    )
    if with_cost_guard:
        sdk_client = install_async_cost_guard(sdk_client)
    failover = FailoverStreamClient(
        session_id,
        on_served=run_meter.record_served_model if run_meter else None,
        on_served_provider=run_meter.record_served_provider if run_meter else None,
        usage_attribution=usage_attribution,
        client_factory=lambda _p: sdk_client,
    )
    return failover, http_client


async def _collect_events(state: dict[str, Any], model_client: Any, **kwargs: Any) -> list[StreamEvent]:
    return [
        ev
        async for ev in run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt=kwargs.pop("system_prompt", "sys"),
            model_client=model_client,
            **kwargs,
        )
    ]


# ---------------------------------------------------------------------------
# Gap #2: GeneratorExit / CancelledError / Repetition teardown + cost & ledger
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap2_generator_exit_aclose_settles_cost_and_records_cancelled_ledger(
    monkeypatch, db_session
):
    """aclose() mid-stream: <=2s teardown, cost settled, 0-token cancelled ledger, run_items cleared."""
    monkeypatch.setattr(budget, "utcnow", lambda: NOW)
    user = _make_user(db_session, "gap2_aclose")
    stream_closed = asyncio.Event()
    frames = [
        _sse_frame("response.created", {"type": "response.created", "response": {"id": "resp_1"}}),
        _sse_frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": "第一章开篇文字"}),
    ]

    req_ctx = AgentRequestContext(project_id="p-aclose", user_id=user.id, session_id="s-aclose")
    run_meter, run_outcome = AgentRunMeter(), RunOutcome()
    state = _make_state(
        req_ctx=req_ctx,
        run_meter=run_meter,
        run_outcome=run_outcome,
        run_items=[{"role": "user", "content": "stale"}],
    )
    attribution = agent_usage_attribution(req_ctx)
    failover_client, http_client = _wire_http_failover(
        monkeypatch,
        provider=_make_provider(),
        session_id=req_ctx.session_id,
        response_factory=lambda _r: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_hanging_byte_stream(frames, closed_event=stream_closed),
        ),
        run_meter=run_meter,
        usage_attribution=attribution,
        with_cost_guard=True,
    )

    with budget.budget_attribution(attribution):
        gen = run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="sys",
            request_context=req_ctx,
            model_client=failover_client,
        )
        async for ev in gen:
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
    assert len(reservations) == 1 and (reservations[0].settled_units or 0) > 0
    usage_rows = db_session.exec(
        select(LLMUsageEvent).where(LLMUsageEvent.user_id == user.id)
    ).all()
    assert any(row.outcome == CALL_OUTCOME_CANCELLED and row.output_tokens == 0 for row in usage_rows)


@pytest.mark.asyncio
async def test_gap2_task_cancel_settles_cost_and_records_cancelled_ledger(monkeypatch, db_session):
    """task.cancel() (CancelledError) mid-stream settles cost reservation and logs cancelled ledger row."""
    monkeypatch.setattr(budget, "utcnow", lambda: NOW)
    user = _make_user(db_session, "gap2_cancel")
    got_text = asyncio.Event()
    frames = [
        _sse_frame("response.created", {"type": "response.created", "response": {"id": "resp_c"}}),
        _sse_frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": "片段一"}),
    ]

    req_ctx = AgentRequestContext(project_id="p-cancel", user_id=user.id, session_id="s-cancel")
    run_meter = AgentRunMeter()
    state = _make_state(req_ctx=req_ctx, run_meter=run_meter)
    attribution = agent_usage_attribution(req_ctx)
    failover_client, http_client = _wire_http_failover(
        monkeypatch,
        provider=_make_provider(),
        session_id=req_ctx.session_id,
        response_factory=lambda _r: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_hanging_byte_stream(frames),
        ),
        run_meter=run_meter,
        usage_attribution=attribution,
        with_cost_guard=True,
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
    assert len(reservations) == 1 and reservations[0].settled_units is not None
    usage_rows = db_session.exec(
        select(LLMUsageEvent).where(LLMUsageEvent.user_id == user.id)
    ).all()
    assert any(row.outcome == CALL_OUTCOME_CANCELLED for row in usage_rows)


@pytest.mark.asyncio
async def test_gap2_repetition_early_stop_settles_cost_and_clears_run_items(monkeypatch, db_session):
    """Text repetition loop early stop over cost-guarded stream settles reservation and emits MESSAGE_END+ERROR."""
    monkeypatch.setattr(budget, "utcnow", lambda: NOW)
    user = _make_user(db_session, "gap2_rep")
    # REPEAT_WINDOW_CHARS=800: >=900-char block repeated 4+ times triggers find_repetition_start.
    passage = (
        "林砚站在青石台阶上望着远处沉沉的暮色，风吹过廊下铜铃发出一阵清脆的响声，"
        "他握紧手中泛黄的书信慢慢转身走向后院的石桥，桥下流水映出残阳与枯柳的影子，"
        "门房老周提着一盏昏黄的纸灯笼从月洞门外匆匆赶来，压低声音说城南码头的商船"
        "提前靠岸了，船上带来的旧账本和印鉴已经送进书房暗格里妥善收好，只等他亲自"
        "核对每一笔陈年旧账的来龙去脉，好决定明日早朝之前究竟该如何应对各方盘问。\n"
    ) * 6
    stream_closed = asyncio.Event()
    frames = [
        _sse_frame("response.created", {"type": "response.created", "response": {"id": "resp_r"}}),
        *[
            _sse_frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": passage})
            for _ in range(5)
        ],
    ]

    req_ctx = AgentRequestContext(project_id="p-rep", user_id=user.id, session_id="s-rep")
    run_meter = AgentRunMeter()
    state = _make_state(req_ctx=req_ctx, run_meter=run_meter)
    attribution = agent_usage_attribution(req_ctx)
    failover_client, http_client = _wire_http_failover(
        monkeypatch,
        provider=_make_provider(),
        session_id=req_ctx.session_id,
        response_factory=lambda _r: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_hanging_byte_stream(frames, closed_event=stream_closed, sleep_s=10.0),
        ),
        run_meter=run_meter,
        usage_attribution=attribution,
        with_cost_guard=True,
    )

    with budget.budget_attribution(attribution):
        events = await _collect_events(state, failover_client, request_context=req_ctx)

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
    assert len(reservations) == 1 and reservations[0].settled_units is not None


# ---------------------------------------------------------------------------
# Gap #3: Real Chat Completions finish_reason="length" below 98% heuristic
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap3_chat_completions_real_finish_reason_length_marks_output_capped(monkeypatch):
    """ChatCompletions finish_reason='length' marks OUTPUT_CAPPED_KEY=True even below 98% token heuristic."""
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
    state = _make_state()
    failover_client, http_client = _wire_http_failover(
        monkeypatch,
        provider=_make_provider(api_surface=API_SURFACE_CHAT_COMPLETIONS),
        session_id=state["session_id"],
        response_factory=lambda _r: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=chunks
        ),
        run_meter=state["run_meter"],
    )
    events = await _collect_events(state, failover_client)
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
@pytest.mark.parametrize(
    ("exc_factory", "is_unrecovered", "transport_started", "expected_refundable", "expected_source"),
    [
        (
            lambda: ProviderIncompleteResponseError(reason="content_filter", provider="minimax"),
            False,
            True,
            False,
            None,
        ),
        (
            lambda: ProviderIncompleteResponseError(reason="content_filter", provider="minimax"),
            False,
            False,
            True,
            None,
        ),
        (
            lambda: openai.APIError(
                message="upstream 502",
                request=httpx.Request("POST", "https://api.minimax.test/v1/responses"),
                body=None,
            ),
            True,
            True,
            True,
            "model",
        ),
    ],
    ids=["incomplete_after_transport", "incomplete_before_transport", "unrecovered_upstream_api_error"],
)
async def test_gap4_provider_incomplete_vs_upstream_error_billing_contract(
    exc_factory, is_unrecovered, transport_started, expected_refundable, expected_source
):
    """ProviderIncompleteResponseError is non-model and non-refundable after transport (refundable before),
    whereas unrecovered upstream APIError sets error_source='model' and refundable=True."""
    exc = exc_factory()
    run_outcome = RunOutcome()
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[],
                raise_exc=exc,
                unrecovered_error=exc if is_unrecovered else None,
                mark_transport_started=transport_started,
            )
        ]
    )
    events = await _collect_events(_make_state(run_outcome=run_outcome), model)

    assert run_outcome.provider_attempted is transport_started
    assert events[-1].type == StreamEventType.ERROR
    err = events[-1].data
    assert err["refundable"] is expected_refundable
    assert err.get("error_source") == expected_source
    if expected_source is None:
        assert err["code"] == ErrorCode.AGENT_CONTENT_BLOCKED
        assert err["retryable"] is True
        assert err["error_type"] == "ProviderIncompleteResponseError"


# ---------------------------------------------------------------------------
# Gap #6: Sequential concurrency=1 multi-tool + mid-batch breaker short-circuit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap6_multi_tool_sequential_concurrency_one_and_mid_batch_breaker_trip(monkeypatch):
    """Multi-tool batch runs strictly sequentially (concurrency=1), isolates tool_call_scope,
    short-circuits remaining calls on breaker trip, and emits paired function_call_output."""
    active = max_concurrency = invocations = 0
    observed_call_ids: list[str | None] = []

    async def failing_edit(_args, *, request_context=None, tool_call_id=None):
        nonlocal active, max_concurrency, invocations
        active += 1
        max_concurrency = max(max_concurrency, active)
        observed_call_ids.append(
            request_context.current_tool_call_id() if request_context is not None else tool_call_id
        )
        invocations += 1
        await asyncio.sleep(0.01)
        active -= 1
        return _mcp_json(
            {"status": "error", "error": "anchor not found", "error_type": "anchor_not_found"}
        )

    _patch_tool(monkeypatch, "edit_file", failing_edit)
    same_args = {"id": "file-1", "edits": [{"old_str": "a", "new_str": "b"}]}
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[_fc_item(f"c{i}", "edit_file", same_args) for i in range(1, 5)],
                        usage={"input_tokens": 100, "output_tokens": 50},
                    ),
                ]
            ),
            _ScriptedTurn(events=[ResponseDone(output_items=[_msg_item("should not run")])]),
        ]
    )

    state = _make_state()
    events = await _collect_events(state, model)

    assert max_concurrency == 1
    assert invocations == 3
    assert observed_call_ids == ["c1", "c2", "c3"]
    assert len(model.received_inputs) == 1

    tool_uses = [e for e in events if e.type == StreamEventType.TOOL_USE]
    tool_results = [e for e in events if e.type == StreamEventType.TOOL_RESULT]
    assert [e.data["id"] for e in tool_uses] == ["c1", "c2", "c3", "c4"]
    assert [e.data["tool_use_id"] for e in tool_results] == ["c1", "c2", "c3", "c4"]
    assert json.loads(tool_results[3].data["result"]["content"][0]["text"])["status"] == "error"
    assert [e.type for e in events[-2:]] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]
    assert events[-2].data["stop_reason"] == TOOL_FAILURE_STOP_REASON
    assert "run_items" not in state


# ---------------------------------------------------------------------------
# Gap #7: Pull-loop <file> & offer_reply_prebody + slow consumer vs idle timeout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap7_closed_file_body_then_create_file_and_prebody_claim(monkeypatch):
    """Verify both (a) <file>ch1</file> + create_file(ch2) and (b) write-then-create prebody claim."""
    # (a) Pending ch1, reply writes closed <file>ch1</file> + calls create_file(ch2)
    req_ctx_a = AgentRequestContext(project_id="p-a", user_id="u-a", session_id="s-a")
    req_ctx_a.begin_model_reply()
    req_ctx_a.set_pending_empty_file("ch1-id", "第一章")
    create_called_a = False

    async def fake_create_a(_args, **_kwargs):
        nonlocal create_called_a
        create_called_a = True
        return _mcp_json({"status": "success", "data": {"id": "ch2-id", "title": "第二章", "file_type": "draft"}})

    _patch_tool(monkeypatch, "create_file", fake_create_a)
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
            _ScriptedTurn(events=[ResponseStarted(), TextDelta("已创建第二章。"), ResponseDone(output_items=[_msg_item("已创建第二章。")])]),
        ]
    )
    events_a = await _collect_events(_make_state(req_ctx=req_ctx_a), model_a)
    assert create_called_a is True
    tool_res_a = next(e for e in events_a if e.type == StreamEventType.TOOL_RESULT)
    assert json.loads(tool_res_a.data["result"]["content"][0]["text"])["status"] == "success"

    # (b) No pending file, reply writes <file>body</file> + calls create_file -> prebody offered
    #     (also exercises fallback file_type extraction from args when tool output omits file_type)
    req_ctx_b = AgentRequestContext(project_id="p-b", user_id="u-b", session_id="s-b")
    claimed_prebody = False

    async def fake_create_b(_args, *, request_context=None, **_kwargs):
        nonlocal claimed_prebody
        assert request_context is not None
        claimed_prebody = request_context.take_reply_prebody()
        request_context.set_pending_empty_file("pre-id", "设定集")
        return _mcp_json(
            {"status": "success", "data": {"id": "pre-id", "title": "设定集", "body_in_reply": claimed_prebody}}
        )

    _patch_tool(monkeypatch, "create_file", fake_create_b)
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
            _ScriptedTurn(events=[ResponseStarted(), TextDelta("已保存设定集。"), ResponseDone(output_items=[_msg_item("已保存设定集。")])]),
        ]
    )
    await _collect_events(_make_state(req_ctx=req_ctx_b), model_b)
    assert claimed_prebody is True


@pytest.mark.asyncio
async def test_gap7_slow_downstream_consumer_does_not_trip_upstream_idle_timeout(monkeypatch):
    """Slow downstream consumer (simulating StreamAdapter DB save) sleeping longer than
    stream_idle_timeout_s during yield TEXT must NOT trip upstream idle timeout."""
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
    state = _make_state()
    failover_client, http_client = _wire_http_failover(
        monkeypatch,
        provider=_make_provider(first_event_timeout_s=2.0, stream_idle_timeout_s=0.12),
        session_id=state["session_id"],
        response_factory=lambda _r: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=sse_bytes
        ),
    )

    events: list[StreamEvent] = []
    async for ev in run_native_streaming_agent(
        state=state, agent_type="loop", system_prompt="sys", model_client=failover_client
    ):
        events.append(ev)
        if ev.type == StreamEventType.TEXT and "</file>" in ev.data.get("text", ""):
            await asyncio.sleep(0.28)

    await http_client.aclose()
    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"
    assert not any(e.type == StreamEventType.ERROR for e in events)


# ---------------------------------------------------------------------------
# Gap #10: leaked_tool_call early stop preserving balanced prefix
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gap10_leaked_tool_call_early_stop_preserves_balanced_prefix(monkeypatch):
    """leaked_tool_call during overdue <file> body early-stops with LEAKED_TOOL_CALL_STOP_REASON
    (no ERROR) and preserves only balanced prefix from completed turns in state['run_items']."""
    req_ctx = AgentRequestContext(project_id="p-leak", user_id="u-leak", session_id="s-leak")

    async def fake_write_chapter(_args, *, request_context=None, **_kwargs):
        assert request_context is not None
        request_context.set_pending_empty_file("ch1-leak", "第一章")
        return _mcp_json(
            {"status": "success", "data": {"id": "ch1-leak", "title": "第一章", "awaiting_body": True}}
        )

    _patch_tool(monkeypatch, "write_chapter", fake_write_chapter)
    model = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[_fc_item("call-wc", "write_chapter", {"chapter": 1, "title": "第一章"})],
                        usage={"input_tokens": 120, "output_tokens": 30},
                    ),
                ]
            ),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("<tool_call>"),
                    TextDelta("should_never_be_reached"),
                    ResponseDone(output_items=[_msg_item("never")]),
                ]
            ),
        ]
    )

    state = _make_state(req_ctx=req_ctx)
    events = await _collect_events(state, model)

    assert not any(e.type == StreamEventType.ERROR for e in events)
    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == LEAKED_TOOL_CALL_STOP_REASON
    assert events[-1].data["usage"]["input_tokens"] == 120
    saved = state.get("run_items")
    assert isinstance(saved, list)
    assert [(item.get("type") or item.get("role")) for item in saved] == [
        "user",
        "function_call",
        "function_call_output",
    ]


# ---------------------------------------------------------------------------
# Hook 1: past_wrap_up + remaining < SOFT_LANDING_TURNS overlap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hook1_past_wrap_up_overlap_arms_wall_clock_landing_and_blocks_tools(monkeypatch):
    """When BOTH remaining < SOFT_LANDING_TURNS AND past_wrap_up are True,
    record_wall_clock_landing_call() MUST still be called so L3 wall_clock_wrap_up arms."""
    monkeypatch.setattr(runtime_runner, "AGENT_TOOL_CALL_MAX_ITERATIONS", 3)
    run_meter = AgentRunMeter(
        max_model_calls=20,
        started_at=time.monotonic() - 1000.0,
        wrap_up_after_s=10.0,
    )
    assert run_meter.past_wrap_up is True

    tool_called = False

    async def should_not_run(_args, **_kwargs):
        nonlocal tool_called
        tool_called = True
        return _mcp_json({"status": "success"})

    _patch_tool(monkeypatch, "read_files", should_not_run)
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
    events = await _collect_events(state, model, system_prompt="STATIC_SYSTEM_PROMPT")

    assert run_meter.wall_clock_landing_injected is True
    assert run_meter.wall_clock_landing_calls == 2
    assert tool_called is False
    tool_res = next(e for e in events if e.type == StreamEventType.TOOL_RESULT)
    assert json.loads(tool_res.data["result"]["content"][0]["text"])["error_type"] == WALL_CLOCK_WRAP_UP_ERROR_TYPE
    # Refusing a call because the round is wrapping up is not a tool failure.
    assert run_meter.timing_report()["tool_failures"] == {
        "read_files": {
            "count": 0,
            "rolled_back_batches": 0,
            "error_types": {},
            "unfinished": {WALL_CLOCK_WRAP_UP_ERROR_TYPE: 1},
        }
    }
    assert all(inp.system_prompt == "STATIC_SYSTEM_PROMPT" for inp in model.received_inputs)
    assert any("系统提醒" in str(item.get("content", "")) for item in model.received_inputs[0].items)
    assert not any("系统提醒" in str(item.get("content", "")) for item in state["run_items"])


# ---------------------------------------------------------------------------
# Review fixes: truncated tool args on output_capped, usage_output_tokens_at_cap,
#               #539 update_project soft-skip / soft-stop, Stage 0 try/finally
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_output_capped_blocks_truncated_tool_args_and_marks_incomplete_while_normal_turn_repairs(
    monkeypatch,
):
    """output_capped=True refuses json_repair on truncated edit_file JSON (zero write, status='incomplete',
    paired function_call_output), while output_capped=False still repairs minor malformed JSON."""
    written_payloads: list[dict[str, Any]] = []

    async def fake_edit_file(args, **_kwargs):
        written_payloads.append(dict(args))
        return _mcp_json({"status": "success", "mutation_applied": True, "data": {"id": args.get("id", "")}})

    _patch_tool(monkeypatch, "edit_file", fake_edit_file)

    # (a) output_capped=True with half-written JSON that json_repair WOULD normally close.
    truncated_raw = '{"id":"ch-1","edits":[{"op":"append","text":"半截未写完的正文'
    model_capped = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[_fc_item("call-trunc", "edit_file", truncated_raw)],
                        usage={"input_tokens": 100, "output_tokens": 16000},
                        output_capped=True,
                        stop_basis="response_incomplete_max_output_tokens",
                    ),
                ]
            ),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("我将拆分更小片段重试。"),
                    ResponseDone(output_items=[_msg_item("我将拆分更小片段重试。")], usage={"input_tokens": 200, "output_tokens": 30}),
                ]
            ),
        ]
    )
    state_capped = _make_state()
    events_capped = await _collect_events(state_capped, model_capped)

    assert written_payloads == []
    tool_res = next(e for e in events_capped if e.type == StreamEventType.TOOL_RESULT)
    err_payload = json.loads(tool_res.data["result"]["content"][0]["text"])
    assert err_payload["status"] == "error"
    assert err_payload["error_type"] == te_mod.TRUNCATED_TOOL_ARGUMENTS_ERROR_TYPE

    # Verify transcript / replay history marks function_call status="incomplete" AND pairs function_call_output.
    turn2_items = model_capped.received_inputs[1].items
    fc_in_history = next(it for it in turn2_items if it.get("type") == "function_call")
    fco_in_history = next(it for it in turn2_items if it.get("type") == "function_call_output")
    assert fc_in_history["call_id"] == "call-trunc"
    assert fc_in_history["status"] == "incomplete"
    assert fco_in_history["call_id"] == "call-trunc"
    assert json.loads(fco_in_history["output"])["error_type"] == te_mod.TRUNCATED_TOOL_ARGUMENTS_ERROR_TYPE
    assert any(it.get("type") == "function_call" and it.get("status") == "incomplete" for it in state_capped["run_items"])

    # (b) output_capped=False with minor malformed JSON (trailing comma) -> json_repair still works.
    minor_malformed_raw = '{"id":"ch-1","edits":[{"op":"append","text":"完整续写正文",}]}'
    model_normal = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ResponseDone(
                        output_items=[_fc_item("call-ok", "edit_file", minor_malformed_raw)],
                        usage={"input_tokens": 100, "output_tokens": 80},
                        output_capped=False,
                        stop_basis="completed",
                    ),
                ]
            ),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("已补写完成。"),
                    ResponseDone(output_items=[_msg_item("已补写完成。")], usage={"input_tokens": 200, "output_tokens": 20}),
                ]
            ),
        ]
    )
    state_normal = _make_state()
    await _collect_events(state_normal, model_normal)
    assert len(written_payloads) == 1
    assert written_payloads[0]["id"] == "ch-1"
    fc_normal = next(it for it in state_normal["run_items"] if it.get("type") == "function_call")
    assert fc_normal["status"] == "completed"


@pytest.mark.asyncio
async def test_runner_usage_output_tokens_at_cap_fallback_path(monkeypatch):
    """When adapter leaves output_capped=False and stop_basis='' while output_tokens >= 98% cap,
    runner falls back to usage_output_tokens_at_cap (and respects explicit stop_basis='completed')."""
    monkeypatch.setattr(runtime_runner, "AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS", 1000)

    # (a) Text turn with stop_basis="" and output_tokens=980 -> MESSAGE_END has OUTPUT_CAPPED_KEY=True.
    model_fallback = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("输出到上限"),
                    ResponseDone(
                        output_items=[_msg_item("输出到上限")],
                        usage={"input_tokens": 100, "output_tokens": 980},
                        output_capped=False,
                        stop_basis="",
                    ),
                ]
            )
        ]
    )
    events_fallback = await _collect_events(_make_state(), model_fallback)
    assert events_fallback[-1].type == StreamEventType.MESSAGE_END
    assert events_fallback[-1].data.get(OUTPUT_CAPPED_KEY) is True

    # (b) Thinking-only turn with stop_basis="" and output_tokens=980 -> OUTPUT_TRUNCATED_STOP_REASON.
    model_thinking = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    ReasoningDelta("一直在思考"),
                    ResponseDone(
                        output_items=[
                            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "一直在思考"}]}
                        ],
                        usage={"input_tokens": 100, "output_tokens": 980},
                        output_capped=False,
                        stop_basis="",
                    ),
                ]
            )
        ]
    )
    events_thinking = await _collect_events(_make_state(), model_thinking)
    assert [e.type for e in events_thinking[-2:]] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]
    assert events_thinking[-2].data["stop_reason"] == OUTPUT_TRUNCATED_STOP_REASON

    # (c) Explicit stop_basis="completed" with output_tokens=990 must NOT false-trip output_capped.
    model_completed = ScriptedModelClient(
        [
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("正常收尾"),
                    ResponseDone(
                        output_items=[_msg_item("正常收尾")],
                        usage={"input_tokens": 100, "output_tokens": 990},
                        output_capped=False,
                        stop_basis="completed",
                    ),
                ]
            )
        ]
    )
    events_completed = await _collect_events(_make_state(), model_completed)
    assert events_completed[-1].type == StreamEventType.MESSAGE_END
    assert events_completed[-1].data.get(OUTPUT_CAPPED_KEY) is None


@pytest.mark.asyncio
async def test_runner_update_project_overflow_soft_skip_and_soft_stop(monkeypatch):
    """#539: 3rd update_project overflow emits one-shot reminder without setting landing_injected;
    4th overflow sets run_policy.soft_stopped_by_breaker=True and emits wrap-up TEXT + MESSAGE_END(end_turn)."""

    async def failing_update_project(_args, **_kwargs):
        return _mcp_json(
            {
                "status": "error",
                "error": "summary 超过上限",
                "error_type": "project_field_too_long",
                "field_name": "summary",
                "actual_length": 2500,
                "recommended_target": 1200,
            }
        )

    _patch_tool(monkeypatch, "update_project", failing_update_project)

    def _overflow_turn(idx: int) -> _ScriptedTurn:
        return _ScriptedTurn(
            events=[
                ResponseStarted(),
                ResponseDone(
                    output_items=[_fc_item(f"up-{idx}", "update_project", {"summary": f"长摘要{idx}"})],
                    usage={"input_tokens": 100, "output_tokens": 40},
                ),
            ]
        )

    # (a) 3rd overflow -> one-shot reminder injected on turn 4, model complies -> clean end_turn, no ITERATION_EXHAUSTED.
    policy_skip = RunExecutionPolicy()
    model_skip = ScriptedModelClient(
        [
            _overflow_turn(1),
            _overflow_turn(2),
            _overflow_turn(3),
            _ScriptedTurn(
                events=[
                    ResponseStarted(),
                    TextDelta("已保存章节，暂不更新项目记忆。"),
                    ResponseDone(
                        output_items=[_msg_item("已保存章节，暂不更新项目记忆。")],
                        usage={"input_tokens": 200, "output_tokens": 30},
                    ),
                ]
            ),
        ]
    )
    state_skip = _make_state()
    events_skip = await _collect_events(state_skip, model_skip, run_policy=policy_skip)

    assert len(model_skip.received_inputs) == 4
    assert any(
        runtime_runner.LOOP_UPDATE_PROJECT_SOFT_SKIP_PROMPT in str(it.get("content", ""))
        for it in model_skip.received_inputs[3].items
    )
    assert not any(e.type == StreamEventType.ITERATION_EXHAUSTED for e in events_skip)
    assert not any(e.type == StreamEventType.ERROR for e in events_skip)
    assert events_skip[-1].type == StreamEventType.MESSAGE_END
    assert events_skip[-1].data["stop_reason"] == "end_turn"
    assert policy_skip.soft_stopped_by_breaker is False

    # (b) 4th overflow -> non-fatal soft-stop: sets soft_stopped_by_breaker, emits wrap-up TEXT + MESSAGE_END(end_turn), no ERROR.
    policy_stop = RunExecutionPolicy()
    model_stop = ScriptedModelClient(
        [
            _overflow_turn(1),
            _overflow_turn(2),
            _overflow_turn(3),
            _overflow_turn(4),
            _ScriptedTurn(events=[ResponseDone(output_items=[_msg_item("should not run")])]),
        ]
    )
    state_stop = _make_state()
    events_stop = await _collect_events(state_stop, model_stop, run_policy=policy_stop)

    assert len(model_stop.received_inputs) == 4
    assert policy_stop.soft_stopped_by_breaker is True
    assert not any(e.type == StreamEventType.ERROR for e in events_stop)
    text_events = [e for e in events_stop if e.type == StreamEventType.TEXT]
    assert text_events and "项目记忆" in text_events[-1].data["text"]
    assert events_stop[-1].type == StreamEventType.MESSAGE_END
    assert events_stop[-1].data["stop_reason"] == "end_turn"


@pytest.mark.asyncio
async def test_stage0_init_exception_is_caught_by_main_try_and_records_run(monkeypatch):
    """Exceptions during Stage 0 init are caught cleanly by the main try/except/finally block."""

    async def boom_preferred_model(_sid):
        raise RuntimeError("stage0 boom")

    monkeypatch.setattr(runtime_runner, "_preferred_model_name", boom_preferred_model)
    run_meter = AgentRunMeter()
    state = _make_state(run_meter=run_meter, run_items=[{"role": "user", "content": "stale"}])
    events = await _collect_events(state, ScriptedModelClient([]))

    assert len(events) == 1
    assert events[0].type == StreamEventType.ERROR
    assert events[0].data["error_type"] == "RuntimeError"
    assert events[0].data["refundable"] is True
    assert run_meter.agent_runs == 1
    assert "run_items" not in state


# ---------------------------------------------------------------------------
# Deadline-aware in-flight cut: a reasoning-only call past the cut point lands
# through the wall-clock pause card instead of running to the hard deadline.
# ---------------------------------------------------------------------------


class _ClockAdvancingModelClient(ScriptedModelClient):
    """Streams scripted events; ``("advance", seconds)`` moves the run meter's clock forward."""

    def __init__(self, run_meter: AgentRunMeter, scripts: list[list[Any]]) -> None:
        super().__init__([])
        self._run_meter = run_meter
        self._scripts = list(scripts)
        self.closed_early = False

    async def stream_turn(self, turn_input: ModelTurnInput) -> AsyncIterator[ProviderStreamEvent]:
        self.received_inputs.append(turn_input)
        budget.notify_model_transport_start()
        finished = False
        try:
            for step in self._scripts.pop(0):
                if isinstance(step, tuple) and step[0] == "advance":
                    self._run_meter.started_at -= step[1]
                    continue
                yield step
            finished = True
        finally:
            if not finished:
                self.closed_early = True


def _cut_meter(elapsed_s: float) -> AgentRunMeter:
    run_meter = AgentRunMeter(max_model_calls=20, wrap_up_after_s=540.0, reasoning_cut_after_s=720.0)
    run_meter.started_at = time.monotonic() - elapsed_s
    return run_meter


@pytest.mark.asyncio
async def test_reasoning_only_call_past_cut_point_lands_with_wall_clock_pause_card():
    """A call that started before wrap-up and keeps streaming reasoning past the cut point is
    stopped and the run ends through the wall-clock landing (pause card, run_deadline_exceeded),
    not left to run to the hard deadline."""
    run_meter = _cut_meter(500.0)  # the call starts before wrap-up: no landing reminder
    model = _ClockAdvancingModelClient(
        run_meter,
        [
            [
                ResponseStarted(),
                ReasoningDelta("先想一想。"),
                ("advance", 150.0),  # 650s: before the cut point, keep streaming
                ReasoningDelta("继续思考。"),
                ("advance", 100.0),  # 750s: past the cut point, still reasoning only
                ReasoningDelta("还在思考。"),
                ReasoningDelta("不应该再被消费。"),
                ResponseDone(output_items=[_msg_item("too late")], usage={"input_tokens": 1, "output_tokens": 1}),
            ]
        ],
    )

    state = _make_state(run_meter=run_meter)
    events = await _collect_events(state, model)

    assert model.closed_early is True
    thinking = [e.data.get("thinking") for e in events if e.type == StreamEventType.THINKING]
    assert "继续思考。" in thinking
    assert "不应该再被消费。" not in thinking
    assert not any(e.type == StreamEventType.ERROR for e in events)
    exhausted = [e for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert len(exhausted) == 1
    assert exhausted[0].data["limit"] == runtime_runner.LANDING_LIMIT_WALL_CLOCK
    assert exhausted[0].data["layer"] == "tool_call"
    # 被截断的调用没有写总结，且本轮 0 文件写入：不能说「阶段总结」也不能误称「已保存」。
    assert "阶段总结" not in exhausted[0].data["reason"]
    assert exhausted[0].data["saved_files"] is False
    assert "尚未写入文件" in exhausted[0].data["reason"]
    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == runtime_runner.RUN_DEADLINE_STOP_REASON
    assert OUTPUT_CAPPED_KEY not in events[-1].data
    # The cut reasoning is not replayed; a system note (never an assistant message, which the model would
    # take for its own words) closes the round and keeps the wire prefix cacheable.
    from agent.loop.wire_prefix_cache import is_well_formed_wire_prefix

    assert not [item for item in state["run_items"] if item.get("role") == "assistant"]
    assert state["run_items"][-1] == {"role": "user", "content": INTERRUPTED_ROUND_NOTES["run_deadline_exceeded"]}
    assert is_well_formed_wire_prefix(state["run_items"]) is True


@pytest.mark.asyncio
async def test_reasoning_deadline_cut_after_tool_call_seals_function_call_output_tail():
    """#548: reasoning_deadline_cut after a tool call appends a closing system note so wire_prefix_cache stays valid."""
    from agent.loop.wire_prefix_cache import is_well_formed_wire_prefix
    from agent.runtime.types import ToolCallDone, ToolCallStart

    run_meter = _cut_meter(700.0)
    model = _ClockAdvancingModelClient(
        run_meter,
        [
            [
                ResponseStarted(),
                ToolCallStart(output_index=0, item_id="fc1", call_id="c1", name="read_files"),
                ToolCallDone(output_index=0, item_id="fc1", call_id="c1", name="read_files", arguments="{}"),
                ResponseDone(
                    output_items=[
                        {"type": "function_call", "call_id": "c1", "name": "read_files", "arguments": "{}"}
                    ],
                    usage={"input_tokens": 10, "output_tokens": 5},
                ),
            ],
            [
                ResponseStarted(),
                ("advance", 30.0),  # past 720s cut point
                ReasoningDelta("工具之后开始超长思考。"),
                ReasoningDelta("不应该再被消费。"),
            ],
        ],
    )
    state = _make_state(run_meter=run_meter)
    events = await _collect_events(state, model)

    assert model.closed_early is True
    assert state["run_items"][-2]["type"] == "function_call_output"
    assert is_interrupted_round_note(state["run_items"][-1]) is True
    assert is_well_formed_wire_prefix(state["run_items"]) is True
    exhausted = [e for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert len(exhausted) == 1
    assert exhausted[0].data["saved_files"] is False


@pytest.mark.asyncio
async def test_reasoning_deadline_cut_after_synthetic_user_tail_seals_wire_prefix():
    """#548: reasoning_deadline_cut after a continuing synthetic user prompt closes with the system note."""
    from agent.loop.wire_prefix_cache import is_well_formed_wire_prefix

    run_meter = _cut_meter(700.0)
    model = _ClockAdvancingModelClient(
        run_meter,
        [
            [
                ResponseStarted(),
                ("advance", 30.0),
                ReasoningDelta("续跑首轮超长思考。"),
            ],
        ],
    )
    prior_items = [
        {"role": "user", "content": "写大纲"},
        {"role": "assistant", "content": "<file>\n大纲\n</file>"},
    ]
    state = _make_state(
        run_meter=run_meter,
        run_items=prior_items,
    )
    state["run_input_override"] = "[系统提醒] 上一次回复写完的正文已保存。"
    await _collect_events(state, model)

    assert state["run_items"][-2]["role"] == "user"
    assert is_interrupted_round_note(state["run_items"][-1]) is True
    assert is_well_formed_wire_prefix(state["run_items"]) is True


@pytest.mark.asyncio
async def test_reasoning_only_call_before_cut_point_is_not_cut():
    """Long thinking alone (before the cut point) never stops a call."""
    model_run_meter = _cut_meter(10.0)
    model = _ClockAdvancingModelClient(
        model_run_meter,
        [
            [
                ResponseStarted(),
                ReasoningDelta("想了很久。"),
                ("advance", 600.0),  # 610s of thinking, still before the cut point
                ReasoningDelta("终于想好了。"),
                TextDelta("回复作者。"),
                ResponseDone(output_items=[_msg_item("回复作者。")], usage={"input_tokens": 5, "output_tokens": 5}),
            ]
        ],
    )
    events = await _collect_events(_make_state(run_meter=model_run_meter), model)

    assert model.closed_early is False
    assert not any(e.type == StreamEventType.ITERATION_EXHAUSTED for e in events)
    assert events[-1].data["stop_reason"] == "end_turn"


@pytest.mark.asyncio
@pytest.mark.parametrize("started_answer", ["text", "tool_call"])
async def test_call_that_started_text_or_tool_call_is_not_cut_past_cut_point(started_answer):
    """Once a call has produced text (a <file> body included) or a tool call, it runs on."""
    from agent.runtime import ToolCallStart

    run_meter = _cut_meter(500.0)
    answer: Any = (
        TextDelta("<file>正文开头")
        if started_answer == "text"
        else ToolCallStart(output_index=0, item_id="it-late", call_id="call-late", name="read_files")
    )
    tail = "，正文结尾</file>" if started_answer == "text" else "先停在这里。"
    model = _ClockAdvancingModelClient(
        run_meter,
        [
            [
                ResponseStarted(),
                ReasoningDelta("思考。"),
                answer,
                ("advance", 250.0),  # 750s: past the cut point
                ReasoningDelta("又想了一下。"),
                TextDelta(tail),
                ResponseDone(output_items=[_msg_item(tail)], usage={"input_tokens": 5, "output_tokens": 5}),
            ]
        ],
    )
    events = await _collect_events(_make_state(run_meter=run_meter), model)

    assert model.closed_early is False
    assert "又想了一下。" in [e.data.get("thinking") for e in events if e.type == StreamEventType.THINKING]
    assert not any(e.type == StreamEventType.ITERATION_EXHAUSTED for e in events)
    assert events[-1].data["stop_reason"] == "end_turn"
