"""Primary/backup failover: which provider serves a call, and when it switches."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from agent.core import llm_failover, llm_providers
from agent.runtime import failover_client as failover_mod
from agent.runtime.failover_client import FailoverStreamClient
from agent.runtime.types import (
    ModelTurnInput,
    ReasoningDelta,
    ResponseDone,
    ResponseStarted,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallStart,
)
from agent.runtime.wire import ItemWireConverter
from core.error_handler import APIException


def _status_error(cls, status_code: int):
    response = httpx.Response(status_code, request=httpx.Request("POST", "https://llm.test"))
    return cls(f"status {status_code}", response=response, body=None)


def _ok(content: str = "ok"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
        usage=None,
    )


class _Provider:
    """A fake provider endpoint: answers from a script and records requests."""

    def __init__(self) -> None:
        self.script: list[object] = []
        self.calls: list[dict] = []

        async def create(**kwargs):
            self.calls.append(kwargs)
            outcome = self.script.pop(0) if self.script else _ok()
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        self.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


@pytest.fixture
def endpoints(monkeypatch):
    """MiniMax primary, DeepSeek backup, in-memory failover state."""
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "minimax")
    monkeypatch.setenv("MINIMAX_API_KEY", "synthetic-minimax")
    monkeypatch.setenv("LLM_BACKUP_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-deepseek")
    for name in ("LLM_PRIMARY_MODEL", "LLM_BACKUP_MODEL", "MINIMAX_REASONING_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    fakes = {"minimax": _Provider(), "deepseek": _Provider()}
    monkeypatch.setattr(llm_providers, "get_async_client", lambda provider: fakes[provider.name].client)
    llm_failover.reset_failover_state()
    yield fakes
    llm_failover.reset_failover_state()


async def _call(session_id: str | None = "s-1", **kwargs):
    return await llm_failover.acreate_chat_completion(
        call_site="test",
        session_id=session_id,
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=100,
        **kwargs,
    )


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.InternalServerError, 503),
        _status_error(openai.RateLimitError, 429),  # e.g. a subscription window used up
        _status_error(openai.AuthenticationError, 401),
        openai.APIConnectionError(request=httpx.Request("POST", "https://llm.test")),
        openai.APITimeoutError(request=httpx.Request("POST", "https://llm.test")),
    ],
)
async def test_provider_failure_before_output_is_served_by_backup(endpoints, error):
    endpoints["minimax"].script = [error]

    response, provider = await _call()

    assert response.choices[0].message.content == "ok"
    assert provider.name == "deepseek"
    assert endpoints["deepseek"].calls[0]["model"] == "deepseek-flash"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.BadRequestError, 400),  # context too long, malformed request
        APIException(error_code="ERR_QUOTA_AI_DAILY_COST_EXCEEDED", status_code=402),
        APIException(error_code="ERR_AI_COST_BUDGET_UNAVAILABLE", status_code=503),
    ],
)
async def test_request_and_budget_errors_do_not_fail_over(endpoints, error):
    endpoints["minimax"].script = [error]

    with pytest.raises(type(error)):
        await _call()

    assert endpoints["deepseek"].calls == []
    # Nothing was held against the primary: the session's next call still goes there.
    _, provider = await _call()
    assert provider.name == "minimax"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_failover_pins_the_session_not_other_sessions(endpoints):
    endpoints["minimax"].script = [_status_error(openai.InternalServerError, 502)]
    await _call("pinned")

    _, same_session = await _call("pinned")
    _, other_session = await _call("other")

    assert same_session.name == "deepseek"
    assert other_session.name == "minimax"
    assert len(endpoints["minimax"].calls) == 2  # the failure + the other session


@pytest.mark.unit
@pytest.mark.asyncio
async def test_repeated_primary_failures_send_new_sessions_to_backup_first(endpoints, monkeypatch):
    monkeypatch.setattr(llm_failover, "LLM_CIRCUIT_FAILURE_THRESHOLD", 2)
    down = _status_error(openai.InternalServerError, 503)
    endpoints["minimax"].script = [down, down]
    await _call("a")
    await _call("b")

    _, provider = await _call("fresh-session")

    assert provider.name == "deepseek"
    assert len(endpoints["minimax"].calls) == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_thinking_off_calls_use_a_provider_that_can_turn_it_off(endpoints):
    _, provider = await _call(thinking_enabled=False)

    assert provider.name == "deepseek"
    assert endpoints["deepseek"].calls[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert endpoints["minimax"].calls == []

    # When that provider is down, MiniMax answers without the field it rejects (HTTP 400),
    # at its lowest effort and with room for the reasoning it always does.
    endpoints["deepseek"].script = [_status_error(openai.InternalServerError, 503)]
    _, fallback = await _call("s-2", thinking_enabled=False)
    minimax_call = endpoints["minimax"].calls[0]
    assert fallback.name == "minimax"
    assert "extra_body" not in minimax_call
    assert minimax_call["reasoning_effort"] == "low"
    assert minimax_call["max_tokens"] == 100 + llm_failover.THINKING_HEADROOM_TOKENS


@pytest.mark.unit
def test_thinking_off_preference_does_not_override_an_open_circuit_or_pin(endpoints):
    """Thinking-off calls prefer the provider that can turn reasoning off only as a tie-break.

    While that provider's circuit is open (e.g. it stalls until the 25 s suggestion timeout),
    or the session is pinned away from it after a failure, the other provider goes first.
    """
    deepseek = next(p for p in llm_providers.configured_providers() if p.name == "deepseek")
    assert [p.name for p in llm_failover.ordered_providers(None, thinking_enabled=False)] == ["deepseek", "minimax"]

    llm_failover.record_failure(deepseek, "pinned", TimeoutError())
    assert [p.name for p in llm_failover.ordered_providers("pinned", thinking_enabled=False)] == ["minimax", "deepseek"]
    # One failure does not open the circuit: other calls keep the preference.
    assert llm_failover.ordered_providers(None, thinking_enabled=False)[0].name == "deepseek"

    for _ in range(llm_failover.LLM_CIRCUIT_FAILURE_THRESHOLD):
        llm_failover.record_failure(deepseek, None, TimeoutError())
    assert [p.name for p in llm_failover.ordered_providers(None, thinking_enabled=False)] == ["minimax", "deepseek"]
    assert [p.name for p in llm_failover.ordered_providers(None)] == ["minimax", "deepseek"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_minimax_gets_configured_effort_and_model_override(endpoints, monkeypatch):
    monkeypatch.setenv("LLM_PRIMARY_MODEL", "MiniMax-M3.1-Flash-Preview")
    monkeypatch.setenv("MINIMAX_REASONING_EFFORT", "medium")

    _, provider = await _call()

    call = endpoints["minimax"].calls[0]
    assert (provider.model, call["model"], call["reasoning_effort"]) == (
        "MiniMax-M3.1-Flash-Preview",
        "MiniMax-M3.1-Flash-Preview",
        "medium",
    )


@pytest.mark.unit
def test_backup_without_key_is_skipped_and_primary_without_key_fails(monkeypatch):
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "minimax")
    monkeypatch.setenv("MINIMAX_API_KEY", "synthetic-minimax")
    monkeypatch.setenv("LLM_BACKUP_PROVIDER", "deepseek")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    assert [p.name for p in llm_providers.configured_providers()] == ["minimax"]

    monkeypatch.delenv("MINIMAX_API_KEY")
    with pytest.raises(ValueError, match="MINIMAX_API_KEY"):
        llm_providers.configured_providers()


# --------------------------------------------------------------- native FailoverStreamClient


class _StreamingAdapter:
    def __init__(self, events: list[object], error: BaseException | None = None):
        self._events = events
        self._error = error
        self.calls = 0

    async def stream_turn(self, *_args, **_kwargs):
        self.calls += 1
        for event in self._events:
            yield event
        if self._error is not None:
            raise self._error


async def _drain(client: FailoverStreamClient, items: list[dict] | None = None) -> list[object]:
    turn_input = ModelTurnInput(system_prompt="sys", items=items or [])
    return [event async for event in client.stream_turn(turn_input)]


@pytest.fixture
def stream_adapters(endpoints):
    adapters: dict[str, _StreamingAdapter] = {}
    return adapters


def _failover_client(
    session_id: str | None,
    adapters: dict[str, Any] | None = None,
    **kwargs,
) -> FailoverStreamClient:
    if adapters is not None:
        return FailoverStreamClient(
            session_id,
            adapter_factory=lambda provider: adapters[provider.name],
            client_factory=lambda _provider: None,
            **kwargs,
        )
    return FailoverStreamClient(session_id, **kwargs)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agent_stream_fails_over_only_before_output(stream_adapters):
    down = _status_error(openai.InternalServerError, 503)
    d1, d2 = TextDelta(delta="d1"), TextDelta(delta="d2")
    done = ResponseDone(output_items=[])
    stream_adapters["minimax"] = _StreamingAdapter([], error=down)
    stream_adapters["deepseek"] = _StreamingAdapter([d1, d2, done])
    client = _failover_client("before-output", stream_adapters)

    assert await _drain(client) == [d1, d2, done]
    assert client.served_model == "deepseek-flash"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agent_stream_failure_after_output_raises_and_pins_the_retry(stream_adapters):
    d1, done = TextDelta(delta="d1"), ResponseDone(output_items=[])
    stream_adapters["minimax"] = _StreamingAdapter(
        [TextDelta(delta="m1")],
        error=openai.APIConnectionError(request=httpx.Request("POST", "https://llm.test")),
    )
    stream_adapters["deepseek"] = _StreamingAdapter([d1, done])
    client = _failover_client("mid-stream", stream_adapters)

    with pytest.raises(openai.APIConnectionError):
        await _drain(client)
    assert stream_adapters["deepseek"].calls == 0  # output had started: nothing generated twice

    # The author's retry in the same chat window goes to the backup.
    assert await _drain(_failover_client("mid-stream", stream_adapters)) == [d1, done]


# --------------------------------------------------------------- real ChatCompletionsStreamAdapter


def _chunk(*, role: str | None = None, content: str | None = None, finish_reason: str | None = None):
    from openai.types.chat.chat_completion_chunk import ChatCompletionChunk, Choice, ChoiceDelta

    return ChatCompletionChunk(
        id="chunk",
        object="chat.completion.chunk",
        created=0,
        model="synthetic",
        choices=[Choice(index=0, delta=ChoiceDelta(role=role, content=content), finish_reason=finish_reason)],
    )


@pytest.fixture
def chunk_endpoints(endpoints, monkeypatch):
    """Real ChatCompletionsStreamAdapter clients streaming scripted chunks, then optionally failing."""
    monkeypatch.setenv("MINIMAX_API_SURFACE", "chat_completions")
    scripts: dict[str, tuple[list, BaseException | None]] = {}
    calls: dict[str, int] = {"minimax": 0, "deepseek": 0}
    clients: dict[str, openai.AsyncOpenAI] = {}

    def client_for(provider):
        if provider.name not in clients:
            client = openai.AsyncOpenAI(api_key="synthetic", base_url="https://llm.test/v1", max_retries=0)

            async def create(**_kwargs):
                calls[provider.name] += 1
                chunks, error = scripts[provider.name]

                async def stream():
                    for chunk in chunks:
                        yield chunk
                    if error is not None:
                        raise error

                return stream()

            client.chat.completions.create = create
            clients[provider.name] = client
        return clients[provider.name]

    monkeypatch.setattr(llm_providers, "get_async_client", client_for)
    llm_providers.reset_provider_client_cache()
    yield scripts, calls
    llm_providers.reset_provider_client_cache()


async def _drain_real(client: FailoverStreamClient) -> list[object]:
    return [
        event
        async for event in client.stream_turn(
            ModelTurnInput(system_prompt="sys", items=[{"role": "user", "content": "hi"}])
        )
    ]


def _read_timeout():
    return openai.APITimeoutError(request=httpx.Request("POST", "https://llm.test"))


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("first_content", [None, ""], ids=["no_content", "empty_content"])
async def test_a_role_only_chunk_then_a_stall_still_fails_over(chunk_endpoints, first_content):
    """The adapter emits ``ResponseStarted`` on the first chunk of any kind; that is not output.

    DeepSeek-style providers send ``content: ""`` with the role; empty deltas are not output either."""
    scripts, calls = chunk_endpoints
    scripts["minimax"] = ([_chunk(role="assistant", content=first_content)], _read_timeout())
    scripts["deepseek"] = ([_chunk(role="assistant"), _chunk(content="答"), _chunk(finish_reason="stop")], None)
    client = _failover_client("role-only")

    events = await _drain_real(client)

    assert sum(isinstance(event, ResponseStarted) for event in events) == 1
    assert any(isinstance(event, TextDelta) and event.delta == "答" for event in events)
    assert isinstance(events[-1], ResponseDone)
    assert calls == {"minimax": 1, "deepseek": 1}
    assert client.served_model == "deepseek-flash"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_stall_after_real_output_does_not_fail_over(chunk_endpoints):
    scripts, calls = chunk_endpoints
    scripts["minimax"] = ([_chunk(role="assistant"), _chunk(content="写了一半")], _read_timeout())
    scripts["deepseek"] = ([_chunk(content="不该出现"), _chunk(finish_reason="stop")], None)
    client = _failover_client("after-output")

    with pytest.raises(openai.APITimeoutError):
        await _drain_real(client)
    assert calls == {"minimax": 1, "deepseek": 0}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_an_empty_normal_completion_is_a_success(chunk_endpoints):
    scripts, calls = chunk_endpoints
    scripts["minimax"] = ([_chunk(role="assistant"), _chunk(finish_reason="stop")], None)
    client = _failover_client("empty")

    events = await _drain_real(client)

    assert [type(event) for event in events] == [ResponseStarted, ResponseDone]
    assert calls == {"minimax": 1, "deepseek": 0}
    assert client.served_model == "MiniMax-M3.1-Flash"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, {"minimax": 120.0, "deepseek": 90.0}),
        ({"MINIMAX_CLIENT_TIMEOUT_S": "90", "DEEPSEEK_CLIENT_TIMEOUT_S": "30"}, {"minimax": 90.0, "deepseek": 30.0}),
    ],
)
def test_each_provider_gets_its_own_read_timeout(monkeypatch, env, expected):
    """Production (2026-10-21/22): 14 runs failed when the primary took over 45s to send its first byte
    on 150k+ token inputs; the backup answers fast and keeps the short timeout."""
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "minimax")
    monkeypatch.setenv("MINIMAX_API_KEY", "synthetic-minimax")
    monkeypatch.setenv("LLM_BACKUP_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-deepseek")
    for name in ("MINIMAX_CLIENT_TIMEOUT_S", "DEEPSEEK_CLIENT_TIMEOUT_S"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    llm_providers.reset_provider_client_cache()

    timeouts = {p.name: llm_providers.get_async_client(p).timeout.read for p in llm_providers.configured_providers()}
    sync_timeouts = {p.name: llm_providers.get_sync_client(p).timeout for p in llm_providers.configured_providers()}

    llm_providers.reset_provider_client_cache()
    assert timeouts == expected
    assert sync_timeouts == expected


# --------------------------------------------------------------- per-attempt model metrics


class _ClockedStreamingAdapter:
    """Streams (seconds offset, event) steps against a fake monotonic clock."""

    def __init__(self, clock: list[float], steps: list[tuple[float, object]], error: BaseException | None = None):
        self._clock = clock
        self._steps = steps
        self._error = error

    async def stream_turn(self, *_args, **_kwargs):
        for at, event in self._steps:
            self._clock[0] = at
            yield event
        if self._error is not None:
            raise self._error


@pytest.fixture
def attempts(monkeypatch):
    """Ledger rows the client would schedule, as (model, outcome, duration_ms, ttft_ms, tokens)."""
    from services.usage import llm_usage_service

    rows: list[tuple] = []

    def schedule(attribution, *, model, usage=None, tokens=None, timing=None):
        counted = tokens if tokens is not None else llm_usage_service.extract_usage_tokens(usage)
        rows.append((model, timing.outcome, timing.duration_ms, timing.ttft_ms, counted.total))

    monkeypatch.setattr(llm_usage_service, "schedule_llm_usage_record", schedule)
    return rows


@pytest.mark.unit
@pytest.mark.asyncio
async def test_first_token_is_the_first_output_delta_not_response_started(stream_adapters, monkeypatch, attempts):
    from services.usage.llm_usage_service import LLMUsageAttribution

    clock = [100.0]
    monkeypatch.setattr(failover_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr("services.usage.llm_usage_service.time.monotonic", lambda: clock[0])
    stream_adapters["minimax"] = _ClockedStreamingAdapter(clock, [
        (101.0, ResponseStarted()),  # first chunk of any kind (role only)
        (104.0, ToolCallStart(output_index=0, item_id="", call_id="c1", name="read_files")),
        (106.5, ToolCallArgsDelta(output_index=0, item_id="", delta="{}")),  # first generated output: tool arguments
        (110.0, TextDelta(delta="正文")),
        (120.0, ResponseDone(output_items=[])),
    ])
    client = _failover_client(
        "ttft", stream_adapters, usage_attribution=LLMUsageAttribution(user_id="u", source="agent")
    )
    await _drain(client)
    clock[0] = 130.0  # downstream consumes the completed event later; the call already ended

    timing = client.take_call_timing()
    assert (timing.outcome, timing.duration_ms, timing.ttft_ms) == ("success", 20_000, 6_500)
    assert client.take_call_timing() is None  # taken once by usage metering
    assert attempts == []  # the answered attempt's row is written by usage metering, with its tokens


@pytest.mark.unit
@pytest.mark.asyncio
async def test_failover_records_the_failed_attempt_under_its_own_model(stream_adapters, monkeypatch, attempts):
    from services.usage.llm_usage_service import LLMUsageAttribution

    clock = [0.0]
    monkeypatch.setattr(failover_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr("services.usage.llm_usage_service.time.monotonic", lambda: clock[0])
    down = openai.APITimeoutError(request=httpx.Request("POST", "https://llm.test"))
    stream_adapters["minimax"] = _ClockedStreamingAdapter(clock, [], error=down)
    stream_adapters["deepseek"] = _ClockedStreamingAdapter(
        clock, [(2.0, ReasoningDelta(delta="想")), (5.0, ResponseDone(output_items=[]))]
    )
    client = _failover_client(
        "failover", stream_adapters, usage_attribution=LLMUsageAttribution(user_id="u", source="agent")
    )
    await _drain(client)

    # One logical call, two attempts: the timed-out primary and the backup that answered.
    assert attempts == [("MiniMax-M3.1-Flash", "timeout", 0, None, 0)]
    timing = client.take_call_timing()
    assert (timing.outcome, timing.ttft_ms) == ("success", 2_000)
    assert client.served_model == "deepseek-flash"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_mid_stream_error_and_cancellation_are_recorded_without_tokens(stream_adapters, attempts):
    from services.usage.llm_usage_service import LLMUsageAttribution

    attribution = LLMUsageAttribution(user_id="u", source="agent")
    stream_adapters["minimax"] = _StreamingAdapter(
        [ResponseStarted(), TextDelta(delta="a")],
        error=openai.APIConnectionError(request=httpx.Request("POST", "https://llm.test")),
    )
    with pytest.raises(openai.APIConnectionError):
        await _drain(_failover_client("mid", stream_adapters, usage_attribution=attribution))
    assert [(row[1], row[3] is not None, row[4]) for row in attempts] == [("error", True, 0)]

    attempts.clear()
    stream_adapters["deepseek"] = _StreamingAdapter([ResponseStarted()], error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await _drain(_failover_client("mid", stream_adapters, usage_attribution=attribution))
    assert [(row[0], row[1], row[4]) for row in attempts] == [("deepseek-flash", "cancelled", 0)]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_single_shot_calls_record_every_attempt(endpoints, attempts):
    from services.usage.llm_usage_service import LLMUsageAttribution

    answered = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok"), finish_reason="stop")],
        usage={"prompt_tokens": 10, "completion_tokens": 5},
    )
    endpoints["minimax"].script = [_status_error(openai.InternalServerError, 503)]
    endpoints["deepseek"].script = [answered]
    await _call(usage_attribution=LLMUsageAttribution(user_id="u", source="suggest"))
    assert [(row[0], row[1], row[3], row[4]) for row in attempts] == [
        ("MiniMax-M3.1-Flash", "error", None, 0),
        ("deepseek-flash", "success", None, 15),  # non-streaming: no first-token time
    ]

    # No attribution (e.g. a call that is not billed to anyone): nothing is written.
    attempts.clear()
    await _call(session_id="s-2")
    assert attempts == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_stream_closed_after_it_completed_is_not_also_a_cancelled_attempt(stream_adapters, attempts):
    from services.usage.llm_usage_service import LLMUsageAttribution

    stream_adapters["minimax"] = _StreamingAdapter(
        [TextDelta(delta="a"), ResponseDone(output_items=[]), TextDelta(delta="trailing")]
    )
    client = _failover_client(
        "closed", stream_adapters, usage_attribution=LLMUsageAttribution(user_id="u", source="agent")
    )
    stream = client.stream_turn(ModelTurnInput(system_prompt="sys", items=[]))
    async for event in stream:
        if isinstance(event, ResponseDone):
            break
    await stream.aclose()  # GeneratorExit after the provider finished

    assert attempts == []  # only usage metering writes this call, as a success
    assert client.take_call_timing().outcome == "success"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_our_own_budget_refusal_is_not_a_provider_attempt(stream_adapters, endpoints, attempts):
    from services.usage.llm_usage_service import LLMUsageAttribution

    attribution = LLMUsageAttribution(user_id="u", source="agent")
    refusal = APIException(error_code="ERR_QUOTA_AI_DAILY_COST_EXCEEDED", status_code=402)
    stream_adapters["minimax"] = _StreamingAdapter([], error=refusal)
    with pytest.raises(APIException):
        await _drain(_failover_client("budget", stream_adapters, usage_attribution=attribution))

    endpoints["minimax"].script = [refusal]
    with pytest.raises(APIException):
        await _call(session_id="budget-2", usage_attribution=LLMUsageAttribution(user_id="u", source="router"))
    assert attempts == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_read_timeout_in_the_middle_of_a_stream_is_a_timeout(stream_adapters, attempts):
    from services.usage.llm_usage_service import LLMUsageAttribution

    # The OpenAI client wraps timeouts only while sending; mid-stream it surfaces httpx's own error.
    stream_adapters["minimax"] = _StreamingAdapter(
        [TextDelta(delta="a")], error=httpx.ReadTimeout("read timed out")
    )
    with pytest.raises(httpx.ReadTimeout):
        await _drain(
            _failover_client("slow", stream_adapters, usage_attribution=LLMUsageAttribution(user_id="u", source="agent"))
        )
    assert [row[1] for row in attempts] == ["timeout"]


# --------------------------------------------------------------- redacted failure diagnostics


def _private_status_error(status=422, body=None):
    response = httpx.Response(
        status,
        request=httpx.Request("POST", "https://llm.test/PRIVATE_URL"),
        headers={"x-request-id": "PRIVATE_PROVIDER_ID"},
    )
    return openai.APIStatusError("PRIVATE_EXCEPTION_TEXT", response=response, body=body)


def _diagnostics(caplog):
    return [r for r in caplog.records if r.getMessage() == "LLM provider attempt failed"]


def _assert_private_failure(record):
    assert not record.exc_info
    assert not record.exc_text
    assert "PRIVATE_" not in repr((record.getMessage(), record.custom_fields))


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["deepseek", "minimax"])
async def test_422_is_observed_without_retry_or_raw_data(endpoints, monkeypatch, caplog, attempts, provider):
    from services.usage.llm_usage_service import LLMUsageAttribution
    from utils.request_context import bind_request_context, reset_request_context

    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", provider)
    monkeypatch.setenv("LLM_BACKUP_PROVIDER", "minimax" if provider == "deepseek" else "deepseek")
    error = _private_status_error(body={
        "base_resp": {"status_code": 2013, "status_msg": "PRIVATE_BODY"},
        "message": "PRIVATE_MESSAGE",
        "param": "messages",
    })
    endpoints[provider].script = [error]
    tokens = bind_request_context(request_id="synthetic-request", agent_run_id="synthetic-run")
    try:
        with pytest.raises(openai.APIStatusError) as raised:
            await llm_failover.acreate_chat_completion(
                call_site="agent_loop_compaction", messages=[{"role": "user", "content": "PRIVATE_PROMPT"}],
                usage_attribution=LLMUsageAttribution(user_id="PRIVATE_ACCOUNT", source="agent_loop_compaction"),
            )
    finally:
        reset_request_context(tokens)

    assert raised.value is error
    assert sum(len(ep.calls) for ep in endpoints.values()) == 1
    assert len(attempts) == 1 and attempts[0][1:] == ("error", attempts[0][2], None, 0)
    records = _diagnostics(caplog)
    assert len(records) == 1
    record = records[0]
    _assert_private_failure(record)
    assert record.custom_fields == {
        "request_id": "synthetic-request", "agent_run_id": "synthetic-run",
        "provider": provider, "model": "deepseek-flash" if provider == "deepseek" else "MiniMax-M3.1-Flash",
        "slot": "primary", "key_slot": "primary", "call_site": "agent_loop_compaction", "phase": "request",
        "status_code": 422, "failure_category": "request_rejected",
        "provider_error_format": "base_resp",
        "provider_reason": "invalid_parameters",
        "provider_error_code": 2013 if provider == "minimax" else None,
        "failed_field": "messages",
    }


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    None, "PRIVATE_RAW_BODY", ["PRIVATE_LIST"],
    {"base_resp": {"status_code": True, "status_msg": "PRIVATE_BODY"}},
    {"base_resp": {"status_code": "2013", "status_msg": "PRIVATE_BODY"}},
    {"base_resp": {"status_code": 987654321, "status_msg": "PRIVATE_BODY"}},
    {"error": {"code": "PRIVATE_CODE", "type": "PRIVATE_TYPE", "param": "PRIVATE_PARAM"}},
    {"base_resp": "PRIVATE_BAD_SHAPE", "param": ["PRIVATE_PARAM"]},
])
async def test_unknown_minimax_errors_remain_unknown_and_private(endpoints, caplog, body):
    error = _private_status_error(body=body)
    endpoints["minimax"].script = [error]
    with pytest.raises(openai.APIStatusError):
        await _call()
    record, = _diagnostics(caplog)
    _assert_private_failure(record)
    assert record.custom_fields["provider_reason"] == "unknown"
    assert record.custom_fields["provider_error_code"] is None
    assert record.custom_fields["failed_field"] is None
    assert record.custom_fields["call_site"] == "other"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "status", "reason"), [
    ("deepseek", 400, "invalid_format"), ("deepseek", 401, "authentication_failed"),
    ("deepseek", 402, "insufficient_balance"), ("deepseek", 429, "rate_limited"),
    ("deepseek", 500, "server_error"), ("deepseek", 503, "server_overloaded"),
    ("deepseek", 418, "unknown"), ("minimax", 422, "unknown"),
])
async def test_provider_http_reasons_are_not_guessed_from_messages(
    endpoints, monkeypatch, caplog, provider, status, reason,
):
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", provider)
    monkeypatch.delenv("LLM_BACKUP_PROVIDER")
    endpoints[provider].script = [_private_status_error(status, {
        "code": "PRIVATE_CODE", "type": "PRIVATE_TYPE", "param": "PRIVATE_PARAM",
        "message": "PRIVATE_context length quota invalid request",
    })]
    with pytest.raises(openai.APIStatusError):
        await _call()
    record, = _diagnostics(caplog)
    _assert_private_failure(record)
    assert record.custom_fields["provider_reason"] == reason
    assert record.custom_fields["failed_field"] is None


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize("provider", ["deepseek", "minimax"])
async def test_native_stream_failure_is_observed_before_and_after_output(
    stream_adapters, endpoints, monkeypatch, caplog, attempts, started, provider,
):
    from services.usage.llm_usage_service import LLMUsageAttribution

    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", provider)
    monkeypatch.delenv("LLM_BACKUP_PROVIDER")
    error = httpx.ReadTimeout("PRIVATE_TIMEOUT")
    stream_adapters[provider] = _StreamingAdapter([TextDelta(delta="a")] if started else [], error)
    with pytest.raises(httpx.ReadTimeout) as raised:
        await _drain(
            _failover_client(
                "PRIVATE_SESSION",
                stream_adapters,
                usage_attribution=LLMUsageAttribution(user_id="PRIVATE_ACCOUNT", source="agent"),
            )
        )
    assert raised.value is error
    record, = _diagnostics(caplog)
    _assert_private_failure(record)
    assert record.custom_fields["phase"] == ("stream" if started else "stream_start")
    assert record.custom_fields["failure_category"] == "timeout"
    assert record.custom_fields["provider"] == provider
    assert [r[1] for r in attempts] == ["timeout"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_nonstream_invalid_characters_failure_has_diagnostics(endpoints, caplog):
    error = _private_status_error(body={"base_resp": {"status_code": 1042}})
    endpoints["minimax"].script = [error]
    with pytest.raises(openai.APIStatusError):
        await llm_failover.acreate_chat_completion(call_site="agent", session_id="synthetic", messages=[])
    record, = _diagnostics(caplog)
    _assert_private_failure(record)
    assert record.custom_fields["phase"] == "request"
    assert record.custom_fields["provider_reason"] == "invalid_characters"


@pytest.mark.unit
@pytest.mark.parametrize("provider", ["deepseek", "minimax"])
def test_sync_material_failure_has_the_same_safe_diagnostics(endpoints, monkeypatch, caplog, provider):
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", provider)
    monkeypatch.delenv("LLM_BACKUP_PROVIDER")
    error = _private_status_error(body={"base_resp": {"status_code": 2013, "status_msg": "PRIVATE_BODY"}})
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        raise error

    monkeypatch.setattr(llm_providers, "get_sync_client", lambda *_a, **_kw: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
    ))
    with pytest.raises(openai.APIStatusError) as raised:
        llm_failover.create_chat_completion(call_site="material", messages=[])
    assert raised.value is error and len(calls) == 1
    record, = _diagnostics(caplog)
    _assert_private_failure(record)
    assert record.custom_fields["provider"] == provider
    assert record.custom_fields["call_site"] == "material"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_each_failed_provider_has_one_diagnostic_even_when_backup_succeeds(endpoints, caplog):
    endpoints["minimax"].script = [_private_status_error(503, {"base_resp": {"status_code": 2064}})]
    _, served = await _call()
    assert served.name == "deepseek"
    record, = _diagnostics(caplog)
    assert record.custom_fields["provider_reason"] == "server_overloaded"
    assert record.custom_fields["provider_error_code"] == 2064
    _assert_private_failure(record)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_polish_failure_uses_its_existing_source_label(endpoints, caplog):
    endpoints["minimax"].script = [_private_status_error()]
    with pytest.raises(openai.APIStatusError):
        await llm_failover.acreate_chat_completion(call_site="polish", messages=[])
    record, = _diagnostics(caplog)
    assert record.custom_fields["call_site"] == "polish"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_httpx2_midstream_timeout_is_classified_without_reading_its_text(stream_adapters, caplog):
    import httpx2

    stream_adapters["minimax"] = _StreamingAdapter([TextDelta(delta="a")], httpx2.ReadTimeout("PRIVATE_TIMEOUT"))
    with pytest.raises(httpx2.ReadTimeout):
        await _drain(_failover_client("synthetic", stream_adapters))
    record, = _diagnostics(caplog)
    _assert_private_failure(record)
    assert record.custom_fields["failure_category"] == "timeout"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_unknown_exception_is_never_stringified(endpoints, caplog):
    class PrivateError(Exception):
        def __str__(self):
            raise AssertionError("must not read exception text")

    error = PrivateError()
    endpoints["minimax"].script = [error]
    with pytest.raises(PrivateError) as raised:
        await _call()
    assert raised.value is error
    record, = _diagnostics(caplog)
    _assert_private_failure(record)
    assert record.custom_fields["failure_category"] == "unknown"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_success_cancellation_and_our_budget_refusal_are_not_provider_errors(endpoints, caplog):
    import asyncio

    await _call()
    for error in [asyncio.CancelledError(), APIException(error_code="ERR_AI_COST_BUDGET_UNAVAILABLE", status_code=503)]:
        endpoints["minimax"].script = [error]
        with pytest.raises(type(error)):
            await _call()
    assert _diagnostics(caplog) == []


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("status", [413, 422, 503])
async def test_diagnostics_do_not_execute_exception_properties_or_change_failover(endpoints, caplog, status):
    class OriginalProviderError(Exception):
        @property
        def body(self):
            raise RuntimeError("PRIVATE_ACCESSOR")

        @property
        def param(self):
            raise RuntimeError("PRIVATE_ACCESSOR")

    original = OriginalProviderError()
    original.status_code = status
    endpoints["minimax"].script = [original]
    if status == 503:
        _, provider = await _call()
        assert provider.name == "deepseek"
        assert len(endpoints["deepseek"].calls) == 1
    else:
        with pytest.raises(OriginalProviderError) as raised:
            await _call()
        assert raised.value is original
        assert endpoints["deepseek"].calls == []
    record, = _diagnostics(caplog)
    _assert_private_failure(record)


# --------------------------------------------------------------- 2026-10-26 smoother failover


def _reasoning_chunk(text: str):
    chunk = _chunk()
    chunk.choices[0].delta.reasoning_content = text
    return chunk


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_call_that_streamed_only_reasoning_is_served_by_the_backup(chunk_endpoints, caplog):
    """Production (2026-10-25/26): MiniMax thought for 3-9 minutes, then timed out or sent an error,
    and the whole turn failed; nothing but reasoning had streamed, so the backup can answer the call."""
    scripts, calls = chunk_endpoints
    scripts["minimax"] = ([_chunk(role="assistant"), _reasoning_chunk("先想想第一章")], _read_timeout())
    scripts["deepseek"] = ([_chunk(role="assistant"), _chunk(content="答"), _chunk(finish_reason="stop")], None)
    client = _failover_client("reasoning-only")

    with caplog.at_level("WARNING"):
        events = await _drain_real(client)

    assert any(isinstance(event, ReasoningDelta) for event in events)  # the reasoning already shown stays
    assert isinstance(events[-1], ResponseDone)
    assert events[-1].output_items[-1]["content"][0]["text"] == "答"
    assert calls == {"minimax": 1, "deepseek": 1}
    assert client.served_model == "deepseek-flash"
    failover = [r for r in caplog.records if r.getMessage() == "LLM call failing over to the other provider"]
    assert failover and failover[0].custom_fields["after_reasoning"] is True
    # The author's next call in this chat goes to the backup as well.
    _, provider = await _call("reasoning-only")
    assert provider.name == "deepseek"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_an_error_event_inside_the_stream_is_answered_by_the_backup(chunk_endpoints):
    """MiniMax reports some failures as an error event in an HTTP 200 stream ("unknown error ... (1000)")."""
    scripts, calls = chunk_endpoints
    in_band = openai.APIError(
        "unknown error", request=httpx.Request("POST", "https://llm.test"), body={"message": "unknown error"}
    )
    assert llm_failover.is_in_stream_error(in_band)
    scripts["minimax"] = ([_chunk(role="assistant"), _reasoning_chunk("想")], in_band)
    scripts["deepseek"] = ([_chunk(content="答"), _chunk(finish_reason="stop")], None)

    events = await _drain_real(_failover_client("in-band"))

    assert isinstance(events[-1], ResponseDone)
    assert calls == {"minimax": 1, "deepseek": 1}


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["single_provider", "providers_exhausted", "answer_started"])
async def test_stream_error_explains_why_failover_cannot_run(chunk_endpoints, monkeypatch, caplog, case):
    """An upstream error must preserve its cause and explain the missing backup attempt."""
    scripts, calls = chunk_endpoints
    error = openai.APIError(
        "PRIVATE_PROVIDER_TEXT", request=httpx.Request("POST", "https://private-provider.test"),
        body={"message": "PRIVATE_BODY"},
    )
    if case == "single_provider":
        monkeypatch.delenv("LLM_BACKUP_PROVIDER")
    first_output = _chunk(content="PRIVATE_ANSWER") if case == "answer_started" else _reasoning_chunk("PRIVATE_THOUGHT")
    scripts["minimax"] = ([_chunk(role="assistant"), first_output], error)
    scripts["deepseek"] = ([_reasoning_chunk("PRIVATE_THOUGHT")], error)

    with caplog.at_level("WARNING"), pytest.raises(openai.APIError) as raised:
        await _drain_real(_failover_client("unavailable-backup"))

    assert raised.value is error
    assert calls == {"minimax": 1, "deepseek": int(case == "providers_exhausted")}
    record, = [r for r in caplog.records if r.getMessage() == "LLM stream failover not attempted"]
    fields = record.custom_fields
    assert fields["reason"] == case
    assert fields["provider_count"] == (1 if case == "single_provider" else 2)
    assert fields["provider_index"] == (1 if case == "providers_exhausted" else 0)
    assert fields["answer_started"] is (case == "answer_started")
    assert fields["response_completed"] is False
    assert not any(value in str(fields) for value in ("PRIVATE_", "private-provider.test", "synthetic-"))


@pytest.mark.unit
@pytest.mark.asyncio
async def test_in_stream_errors_never_open_the_circuit_for_other_authors(chunk_endpoints, monkeypatch):
    """An in-stream error may be about one author's content (e.g. a moderation rejection): it moves that
    session to the backup but must not count towards the primary's circuit."""
    monkeypatch.setattr(llm_failover, "LLM_CIRCUIT_FAILURE_THRESHOLD", 1)
    scripts, _calls = chunk_endpoints
    in_band = openai.APIError("rejected", request=httpx.Request("POST", "https://llm.test"), body={"message": "x"})
    assert not llm_failover.is_provider_unavailable(in_band)
    for session in ("author-a", "author-b", "author-c"):
        scripts["minimax"] = ([_chunk(role="assistant"), _reasoning_chunk("想")], in_band)
        scripts["deepseek"] = ([_chunk(content="答"), _chunk(finish_reason="stop")], None)
        await _drain_real(_failover_client(session))

    assert llm_failover.ordered_providers("author-a")[0].name == "deepseek"  # that session moved
    assert llm_failover.ordered_providers("someone-else")[0].name == "minimax"  # nobody else did


# --------------------------------------------------------------- 2026-10-26 thinking observation


@pytest.mark.unit
@pytest.mark.asyncio
async def test_each_call_records_how_much_it_thought_before_answering(chunk_endpoints, caplog):
    """Observation for a future cut-off: reasoning characters and time before the first answer output."""
    scripts, _calls = chunk_endpoints
    scripts["minimax"] = ([_chunk(role="assistant"), _reasoning_chunk("先想"), _reasoning_chunk("再想想"),
                           _chunk(content="答"), _reasoning_chunk("答完又想"), _chunk(finish_reason="stop")], None)
    client = _failover_client("observe")

    await _drain_real(client)

    chars, first_answer_ms = client.take_thinking_before_answer()
    assert chars == len("先想再想想")  # reasoning after the answer started is not counted
    assert isinstance(first_answer_ms, int)
    assert client.take_thinking_before_answer() is None  # taken once, by usage metering


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_call_that_failed_while_thinking_is_logged_with_what_it_thought(chunk_endpoints, caplog):
    scripts, _calls = chunk_endpoints
    scripts["minimax"] = ([_chunk(role="assistant"), _reasoning_chunk("想了很久")], _read_timeout())
    scripts["deepseek"] = ([_chunk(content="答"), _chunk(finish_reason="stop")], None)

    with caplog.at_level("INFO"):
        await _drain_real(_failover_client("observe-fail"))

    lines = [r.custom_fields for r in caplog.records if r.getMessage() == "LLM call thinking before answer"]
    assert lines and lines[0]["outcome"] == "failed"
    assert lines[0]["thinking_chars_before_answer"] == len("想了很久")
    assert lines[0]["first_answer_ms"] is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_usage_metering_logs_reasoning_tokens_with_the_thinking_observation(caplog, monkeypatch):
    from agent.runtime.usage_metering import record_turn_usage
    from services.usage.llm_usage_service import CallTiming, LLMUsageAttribution

    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)
    usage = SimpleNamespace(output_tokens=900, output_tokens_details=SimpleNamespace(reasoning_tokens=700),
                            input_tokens=10, input_tokens_details=None, total_tokens=910)
    with caplog.at_level("INFO"):
        record_turn_usage(
            LLMUsageAttribution(user_id="u", source="agent"),
            model="MiniMax-M3.1-Flash",
            usage=usage,
            timing=CallTiming(outcome="success", duration_ms=4200, ttft_ms=900),
            thinking_before_answer=(1234, 3100),
            key_slot="secondary",
        )

    line = next(r.custom_fields for r in caplog.records if r.getMessage() == "LLM call thinking before answer")
    assert (line["outcome"], line["thinking_chars_before_answer"], line["first_answer_ms"]) == ("completed", 1234, 3100)
    assert (line["reasoning_tokens"], line["output_tokens"], line["duration_ms"]) == (700, 900, 4200)
    assert line["key_slot"] == "secondary"  # the only per-call record of the real split between keys


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_broken_thinking_observation_never_fails_the_run(caplog, monkeypatch):
    from agent.runtime import usage_metering
    from services.usage.llm_usage_service import LLMUsageAttribution

    monkeypatch.setattr(usage_metering, "schedule_llm_usage_record", lambda *_a, **_kw: None)

    def broken_log(*_args, **_kwargs):
        raise RuntimeError("observation broke")

    monkeypatch.setattr(usage_metering, "log_thinking_before_answer", broken_log)
    with caplog.at_level("WARNING"):
        usage_metering.record_turn_usage(
            LLMUsageAttribution(user_id="u", source="agent"),
            model="MiniMax-M3.1-Flash",
            usage=None,
            thinking_before_answer=(10, 5),
        )

    assert any(
        "Thinking observation after model call failed: observation broke" in r.getMessage()
        for r in caplog.records
    )


# ------------------------------------------------- 2026-10-29 backup would reject the replayed input


def _tool_turn(call_id: str, *, reasoning: str | None) -> list[dict]:
    items: list[dict] = []
    if reasoning is not None:
        items.append({"type": "reasoning", "id": f"r-{call_id}", "summary": [{"type": "summary_text", "text": reasoning}]})
    items.append({"type": "function_call", "call_id": call_id, "name": "read_files", "arguments": "{}"})
    items.append({"type": "function_call_output", "call_id": call_id, "output": "[]"})
    return items


async def _drain_input(client: FailoverStreamClient, run_input) -> list[object]:
    return [
        event
        async for event in client.stream_turn(ModelTurnInput(system_prompt="sys", items=run_input))
    ]


def _in_band_error():
    return openai.APIError("unknown error", request=httpx.Request("POST", "https://llm.test"), body={"message": "x"})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_no_failover_when_the_backup_would_reject_a_tool_turn_without_reasoning(chunk_endpoints, caplog):
    """Production (2026-10-27..29): MiniMax answered a tool call without thinking, later failed mid-stream,
    and DeepSeek rejected the failover with HTTP 400 ("reasoning_content ... must be passed back"). The call
    now ends with MiniMax's own retryable error; the author's retry goes to the backup."""
    scripts, calls = chunk_endpoints
    scripts["minimax"] = ([_chunk(role="assistant"), _reasoning_chunk("想")], _in_band_error())
    scripts["deepseek"] = ([_chunk(content="答"), _chunk(finish_reason="stop")], None)
    run_input = [{"role": "user", "content": "写第三章"}, *_tool_turn("c1", reasoning=None)]

    with caplog.at_level("WARNING"), pytest.raises(openai.APIError):
        await _drain_input(_failover_client("gap"), run_input)

    assert calls == {"minimax": 1, "deepseek": 0}
    assert [r for r in caplog.records if r.getMessage().startswith("LLM failover skipped")]
    assert llm_failover.ordered_providers("gap")[0].name == "deepseek"  # the retry goes to the backup
    assert llm_failover.ordered_providers("someone-else")[0].name == "minimax"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "run_input",
    [
        # Every tool turn in this run carries its reasoning.
        [{"role": "user", "content": "写第三章"}, *_tool_turn("c1", reasoning="先查文件")],
        # The thinking-free tool turn came before the latest user message (an earlier run).
        [{"role": "user", "content": "上一轮"}, *_tool_turn("c0", reasoning=None), {"role": "user", "content": "写第三章"}],
    ],
)
async def test_failover_still_happens_when_the_backup_accepts_the_input(chunk_endpoints, run_input):
    scripts, calls = chunk_endpoints
    scripts["minimax"] = ([_chunk(role="assistant"), _reasoning_chunk("想")], _in_band_error())
    scripts["deepseek"] = ([_chunk(content="答"), _chunk(finish_reason="stop")], None)

    events = await _drain_input(_failover_client("no-gap"), run_input)

    assert isinstance(events[-1], ResponseDone)
    assert calls == {"minimax": 1, "deepseek": 1}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pre_stream_503_also_skips_a_failover_the_backup_would_reject(stream_adapters):
    stream_adapters["minimax"] = _StreamingAdapter([], error=_status_error(openai.InternalServerError, 503))
    stream_adapters["deepseek"] = _StreamingAdapter([TextDelta(delta="ok"), ResponseDone(output_items=[])])
    run_input = [{"role": "user", "content": "写第三章"}, *_tool_turn("c1", reasoning=None)]

    with pytest.raises(openai.InternalServerError):
        await _drain(_failover_client("gap-prestream", stream_adapters), items=run_input)
    assert stream_adapters["minimax"].calls == 1
    assert stream_adapters["deepseek"].calls == 0


@pytest.mark.unit
def test_an_input_the_converter_cannot_convert_keeps_the_existing_failover(monkeypatch):
    def broken(*_args, **_kwargs):
        raise ValueError("unsupported item")

    monkeypatch.setattr(ItemWireConverter, "to_chat_messages", classmethod(broken))
    deepseek = llm_providers.ModelProvider(
        slot="backup", kind=llm_providers.DEEPSEEK, model="deepseek-flash", api_key="synthetic",
        base_url="https://llm.test", reasoning_effort=None,
    )
    assert ItemWireConverter.rejects_missing_tool_turn_reasoning(deepseek, [{"type": "unknown"}]) is False


# ------------------------------------------- the reply that must be a pending file's body


@pytest.fixture
def request_tools():
    """A request context with the pending-file state the file_body_pending guard reads."""
    from agent.tools.tool_context import AgentRequestContext

    req_ctx = AgentRequestContext(session=None, user_id="u", project_id="p", session_id="s")
    try:
        yield req_ctx
    finally:
        req_ctx.clear()


@pytest.fixture
def recorded_requests(endpoints, monkeypatch):
    """Real ChatCompletionsStreamAdapter on clients that record each request's arguments and stream an answer."""
    monkeypatch.setenv("MINIMAX_API_SURFACE", "chat_completions")
    requests: list[tuple[str, dict]] = []
    failures: dict[str, BaseException] = {}
    # Scripted streaming chunk lists, in order (default: a <file> body).
    stream_scripts: list[list] = []

    def client_for(provider):
        client = openai.AsyncOpenAI(api_key="synthetic", base_url="https://llm.test/v1", max_retries=0)

        async def create(**kwargs):
            requests.append((provider.name, kwargs))
            if provider.name in failures:
                raise failures.pop(provider.name)
            chunks = (
                stream_scripts.pop(0)
                if stream_scripts
                else [_chunk(role="assistant", content="<file>正文</file>"), _chunk(finish_reason="stop")]
            )

            async def stream():
                for chunk in chunks:
                    yield chunk

            return stream()

        client.chat.completions.create = create
        return client

    monkeypatch.setattr(llm_providers, "get_async_client", client_for)
    llm_providers.reset_provider_client_cache()
    yield requests, failures, stream_scripts
    llm_providers.reset_provider_client_cache()


async def _model_call(client: FailoverStreamClient):
    turn_input = ModelTurnInput(
        system_prompt="sys",
        items=[{"role": "user", "content": "写第一章"}],
    )
    return [event async for event in client.stream_turn(turn_input)]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pending_file_body_reply_keeps_default_tool_choice_for_prompt_cache(
    request_tools, recorded_requests
):
    """MiniMax strips its ~4.3k tools block on tool_choice='none', breaking the cached prefix.

    Pending file-body replies (created file, whole-chapter replacement, and FILE_BODY_RESUME)
    must keep the exact same tools and default tool_choice as normal steps.
    """
    requests, _, _ = recorded_requests
    served_providers: list[str] = []
    client = _failover_client(
        "body-reply",
        on_served_provider=lambda p: served_providers.append(f"{p.name}:{p.model}:{p.key_slot}"),
    )

    request_tools.begin_model_reply()  # reply 1 creates the file
    request_tools.set_pending_empty_file("f1", "第一章", "v1")
    request_tools.begin_model_reply()  # reply 2: pending <file> body
    await _model_call(client)
    request_tools.mark_latest_pending_body_streamed()
    assert request_tools.rearm_pending_file_body("f1") is True
    request_tools.begin_model_reply()  # FILE_BODY_RESUME correction call
    await _model_call(client)
    request_tools.clear_pending_empty_file("f1")  # body saved
    request_tools.begin_model_reply()  # reply 3: self-check / next write_chapter
    await _model_call(client)

    assert len(requests) == 3
    for _name, kwargs in requests:
        assert kwargs.get("tool_choice") != "none"
    assert requests[0][1]["tools"] == requests[1][1]["tools"] == requests[2][1]["tools"]
    assert requests[0][1]["tools"]
    assert served_providers == [
        "minimax:MiniMax-M3.1-Flash:primary",
        "minimax:MiniMax-M3.1-Flash:primary",
        "minimax:MiniMax-M3.1-Flash:primary",
    ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_failover_during_body_reply_keeps_tool_choice_and_reports_backup_provider(
    request_tools, recorded_requests
):
    requests, failures, _ = recorded_requests
    failures["minimax"] = _status_error(openai.InternalServerError, 503)
    served_providers: list[str] = []

    request_tools.begin_model_reply()
    request_tools.set_pending_empty_file("f1", "第一章", "v1")
    request_tools.begin_model_reply()
    await _model_call(
        _failover_client(
            "body-reply-failover",
            on_served_provider=lambda p: served_providers.append(f"{p.name}:{p.model}:{p.key_slot}"),
        )
    )

    assert [name for name, _kwargs in requests] == ["minimax", "deepseek"]
    assert all(kwargs.get("tool_choice") != "none" for _name, kwargs in requests)
    assert served_providers == ["deepseek:deepseek-flash:primary"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pending_body_guard_and_stop_hook_enforce_two_reply_protocol_without_tool_choice_none(
    request_tools, recorded_requests, monkeypatch
):
    """Without tool_choice='none', if the model attempts a tool call while a file body is pending,
    the synchronous file_body_pending guard rejects it and Hook 5 ends the run."""
    from openai.types.chat import ChatCompletionChunk

    from agent.runtime.runner import run_native_streaming_agent

    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_kw: None)
    requests, _, stream_scripts = recorded_requests

    request_tools.begin_model_reply()  # reply 1 created f1
    request_tools.set_pending_empty_file("f1", "第一章", "v1")

    # Model ignores prompt and tries to call conflicting write tool edit_file instead of writing <file> body.
    stream_scripts.append([
        ChatCompletionChunk.model_validate({
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "MiniMax-M3.1-Flash",
            "choices": [{
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "tool_calls": [{
                        "index": 0,
                        "id": "call_rogue",
                        "type": "function",
                        "function": {
                            "name": "edit_file",
                            "arguments": '{"id":"f1","edits":[{"op":"replace","old":"a","new":"b"}]}',
                        },
                    }],
                },
                "finish_reason": None,
            }],
        }),
        _chunk(finish_reason="tool_calls"),
    ])

    state = {"user_message": "写第一章正文", "history_items": [], "request_context": request_tools}
    _ = [
        ev
        async for ev in run_native_streaming_agent(
            state=state,
            agent_type="loop",
            system_prompt="sys",
            request_context=request_tools,
        )
    ]

    # Only 1 model call happened: Hook 5 synchronously ended the run after file_body_pending rejection.
    assert len(requests) == 1
    assert requests[0][1].get("tool_choice") != "none"
    # Tool output carried file_body_pending rejection and f1 remains pending for FILE_BODY_RESUME.
    outputs = [
        item["output"]
        for item in (state.get("run_items") or [])
        if isinstance(item, dict) and item.get("type") == "function_call_output"
    ]
    assert len(outputs) == 1
    assert '"file_body_pending"' in outputs[0]
    assert request_tools.has_pending_empty_file() is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agent_stream_stalled_during_reasoning_times_out_and_fails_over(stream_adapters, monkeypatch):
    """A stream that stalls mid-reasoning (even while emitting empty keepalive frames) must
    time out cleanly and fail over to the backup while no answer output has started."""
    monkeypatch.setenv("MINIMAX_CLIENT_TIMEOUT_S", "0.05")
    closed = False

    class _StalledReasoningAdapter:
        calls = 0

        async def stream_turn(self, *_args, **_kwargs):
            nonlocal closed
            self.calls += 1
            try:
                yield ResponseStarted()
                yield ReasoningDelta(delta="先思考一下")
                # Keep emitting empty keepalive frames faster than the 50ms timeout:
                # raw byte timeouts would keep resetting, but meaningful-delta idle timeout must fire.
                for _ in range(10):
                    await asyncio.sleep(0.015)
                    yield TextDelta(delta="")
            finally:
                closed = True

    stream_adapters["minimax"] = _StalledReasoningAdapter()
    stream_adapters["deepseek"] = _StreamingAdapter([
        TextDelta(delta="备源回复"),
        ResponseDone(output_items=[]),
    ])
    client = _failover_client("stalled-reasoning", stream_adapters)

    events = await _drain(client)

    assert closed is True
    assert client.served_model == "deepseek-flash"
    assert any(isinstance(e, TextDelta) and e.delta == "备源回复" for e in events)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agent_stream_stalled_after_answer_raises_timeout_and_marks_unrecovered_provider_error(
    stream_adapters, monkeypatch
):
    """Once answer text has started, a stalled stream raises TimeoutError without duplicating
    output on the backup, records unrecovered_provider_error, and pins the retry."""
    monkeypatch.setenv("MINIMAX_CLIENT_TIMEOUT_S", "0.05")

    class _StalledAfterAnswerAdapter:
        calls = 0

        async def stream_turn(self, *_args, **_kwargs):
            self.calls += 1
            yield TextDelta(delta="已开始写正文")
            await asyncio.sleep(0.5)

    stream_adapters["minimax"] = _StalledAfterAnswerAdapter()
    stream_adapters["deepseek"] = _StreamingAdapter([TextDelta(delta="retry-ok"), ResponseDone(output_items=[])])
    client = _failover_client("stalled-after-answer", stream_adapters)

    with pytest.raises(TimeoutError, match="minimax stream produced no output"):
        await _drain(client)

    assert stream_adapters["deepseek"].calls == 0
    assert isinstance(client.unrecovered_provider_error, TimeoutError)
    # Next turn in the same session routes directly to the backup.
    retry_events = await _drain(_failover_client("stalled-after-answer", stream_adapters))
    assert [e.delta for e in retry_events if isinstance(e, TextDelta)] == ["retry-ok"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agent_stream_continuous_meaningful_deltas_do_not_hit_idle_timeout(stream_adapters, monkeypatch):
    """Ongoing reasoning/text deltas keep resetting the idle timer even when total duration exceeds it."""
    monkeypatch.setenv("MINIMAX_CLIENT_TIMEOUT_S", "0.2")

    class _SlowHealthyAdapter:
        calls = 0

        async def stream_turn(self, *_args, **_kwargs):
            self.calls += 1
            for idx in range(5):
                await asyncio.sleep(0.05)
                yield ReasoningDelta(delta=f"r{idx}")
            yield TextDelta(delta="done")
            yield ResponseDone(output_items=[])

    stream_adapters["minimax"] = _SlowHealthyAdapter()
    stream_adapters["deepseek"] = _StreamingAdapter([])
    client = _failover_client("slow-healthy", stream_adapters)

    events = await _drain(client)

    assert client.served_model == "MiniMax-M3.1-Flash"
    assert stream_adapters["deepseek"].calls == 0
    assert any(isinstance(e, TextDelta) and e.delta == "done" for e in events)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agent_stream_closes_inner_generator_immediately_on_caller_aclose(stream_adapters):
    """Exiting FailoverStreamClient.stream_turn at a yield deterministically closes the inner stream."""
    closed = False

    class _InfiniteStreamAdapter:
        calls = 0

        async def stream_turn(self, *_args, **_kwargs):
            nonlocal closed
            self.calls += 1
            try:
                yield TextDelta(delta="first")
                yield TextDelta(delta="second")
            finally:
                closed = True

    stream_adapters["minimax"] = _InfiniteStreamAdapter()
    stream_adapters["deepseek"] = _StreamingAdapter([])
    client = _failover_client("caller-aclose", stream_adapters)

    stream = client.stream_turn(ModelTurnInput(system_prompt="sys", items=[]))
    first = await stream.__anext__()
    assert isinstance(first, TextDelta) and first.delta == "first"
    assert closed is False

    await stream.aclose()
    # P0-6: GeneratorExit schedules background teardown instead of awaiting inline in finally.
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert closed is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agent_stream_preserves_inner_timeout_error_message(stream_adapters):
    """A TimeoutError raised directly by the upstream iterator before idle expiry is not masked."""
    inner_err = TimeoutError("upstream read socket timed out")
    stream_adapters["minimax"] = _StreamingAdapter(
        [TextDelta(delta="partial")],
        error=inner_err,
    )
    stream_adapters["deepseek"] = _StreamingAdapter([])
    client = _failover_client("inner-timeout", stream_adapters)

    with pytest.raises(TimeoutError, match="upstream read socket timed out"):
        await _drain(client)
