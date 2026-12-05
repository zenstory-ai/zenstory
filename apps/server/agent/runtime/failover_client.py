"""Primary/backup streaming failover client for the native ZenStory agent runtime."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Any

from agent.core import llm_failover, llm_providers
from agent.core.llm_providers import ModelProvider
from agent.runtime.adapters import adapter_for_provider
from agent.runtime.stream_timeouts import iter_with_stream_timeouts, schedule_stream_teardown
from agent.runtime.types import (
    ModelTurnInput,
    ProviderStreamEvent,
    ReasoningDelta,
    RefusalDelta,
    ResponseDone,
    StreamModelAdapter,
    TextDelta,
    ToolCallArgsDelta,
)
from agent.runtime.wire import ItemWireConverter
from utils.logger import get_logger, log_with_context

if TYPE_CHECKING:
    from services.usage.llm_usage_service import CallTiming, LLMUsageAttribution

logger = get_logger(__name__)


def log_thinking_before_answer(
    model: str,
    *,
    outcome: str,
    thinking_chars: int,
    first_answer_ms: int | None,
    started: float | None = None,
    duration_ms: int | None = None,
    reasoning_tokens: int | None = None,
    output_tokens: int | None = None,
    key_slot: str | None = None,
) -> None:
    """Log per-call thinking-before-answer metrics (``first_answer_ms=None`` if no answer output)."""
    from services.usage.llm_usage_service import elapsed_ms

    log_with_context(
        logger,
        20,  # INFO
        "LLM call thinking before answer",
        model=model,
        key_slot=key_slot,
        outcome=outcome,
        thinking_chars_before_answer=thinking_chars,
        first_answer_ms=first_answer_ms,
        duration_ms=(
            duration_ms
            if duration_ms is not None
            else (elapsed_ms(started) if started is not None else None)
        ),
        reasoning_tokens=reasoning_tokens,
        output_tokens=output_tokens,
    )


class FailoverStreamClient:
    """Native streaming failover client serving each turn from the first available provider."""

    def __init__(
        self,
        session_id: str | None,
        *,
        on_served: Callable[[str], None] | None = None,
        on_served_provider: Callable[[ModelProvider], None] | None = None,
        usage_attribution: LLMUsageAttribution | None = None,
        adapter_factory: Callable[[ModelProvider], StreamModelAdapter] | None = None,
        client_factory: Callable[[ModelProvider], Any] | None = None,
    ) -> None:
        self._session_id = session_id
        self._on_served = on_served
        self._on_served_provider = on_served_provider
        self._usage_attribution = usage_attribution
        self._adapter_factory = adapter_factory or adapter_for_provider
        self._client_factory = client_factory or llm_providers.get_async_client

        self.served_provider_name: str | None = None
        self.served_model: str | None = None
        self.served_key_slot: str | None = None
        self._call_timing: CallTiming | None = None
        self._thinking_before_answer: tuple[int, int | None] | None = None
        self._unrecovered_provider_error: BaseException | None = None
        self.last_response_output_capped: bool = False
        self.last_response_stop_basis: str = ""

    @property
    def unrecovered_provider_error(self) -> BaseException | None:
        return self._unrecovered_provider_error

    def take_call_timing(self) -> CallTiming | None:
        timing, self._call_timing = self._call_timing, None
        return timing

    def take_thinking_before_answer(self) -> tuple[int, int | None] | None:
        thinking, self._thinking_before_answer = self._thinking_before_answer, None
        return thinking

    def _succeeded(self, started: float, ttft_ms: int | None = None) -> None:
        from models.llm_usage import CALL_OUTCOME_SUCCESS
        from services.usage.llm_usage_service import CallTiming, elapsed_ms

        self._call_timing = CallTiming(CALL_OUTCOME_SUCCESS, elapsed_ms(started), ttft_ms)

    def _record_failed_attempt(
        self,
        provider: ModelProvider,
        started: float,
        exc: BaseException,
        ttft_ms: int | None = None,
    ) -> None:
        """Write a zero-token ledger row for a failed/cancelled attempt (skips pre-request refusals)."""
        if self._usage_attribution is None:
            return
        from services.usage.llm_usage_service import (
            CallTiming,
            UsageTokens,
            elapsed_ms,
            failure_outcome,
            schedule_llm_usage_record,
        )

        outcome = failure_outcome(exc)
        if outcome is None:
            return
        schedule_llm_usage_record(
            self._usage_attribution,
            model=provider.model,
            tokens=UsageTokens(),
            timing=CallTiming(outcome, elapsed_ms(started), ttft_ms),
        )

    def _served(self, provider: ModelProvider) -> None:
        self.served_provider_name = provider.name
        self.served_model = provider.model
        self.served_key_slot = provider.key_slot
        if self._on_served is not None:
            self._on_served(provider.model)
        if self._on_served_provider is not None:
            self._on_served_provider(provider)

    async def stream_turn(self, turn_input: ModelTurnInput) -> AsyncIterator[ProviderStreamEvent]:
        """Stream one model turn with preamble holdback, reasoning-only failover, and timeouts."""
        from services.usage.llm_usage_service import elapsed_ms

        effective_session_id = (
            turn_input.session_id if turn_input.session_id is not None else self._session_id
        )
        resolved_input = (
            dataclasses.replace(turn_input, session_id=effective_session_id)
            if turn_input.session_id != effective_session_id
            else turn_input
        )

        ordered = (
            await llm_failover.aordered_providers(
                effective_session_id,
                preferred_provider=resolved_input.preferred_provider,
            )
            if resolved_input.preferred_provider
            else await llm_failover.aordered_providers(effective_session_id)
        )
        key_cooled = False
        self._call_timing = None
        self._thinking_before_answer = None
        self._unrecovered_provider_error = None
        self.last_response_output_capped = False
        self.last_response_stop_basis = ""

        for index, provider in enumerate(ordered):
            preamble: list[ProviderStreamEvent] = []
            started = answered = completed = exiting_via_generator_exit = False
            attempt_started = time.monotonic()
            ttft_ms: int | None = None
            thinking_chars = 0
            first_answer_ms: int | None = None
            self.last_response_output_capped = False
            self.last_response_stop_basis = ""
            guarded_stream: Any = None

            try:
                raw_stream = self._adapter_factory(provider).stream_turn(
                    resolved_input,
                    provider=provider,
                    client=self._client_factory(provider),
                )
                guarded_stream = iter_with_stream_timeouts(
                    raw_stream,
                    first_event_timeout_s=provider.first_event_timeout_s,
                    idle_timeout_s=provider.stream_idle_timeout_s,
                    provider_name=provider.name,
                )
                async for event in guarded_stream:
                    is_answer_delta = (
                        isinstance(event, TextDelta | RefusalDelta | ToolCallArgsDelta)
                        and event.delta != ""
                    )
                    is_reasoning_delta = isinstance(event, ReasoningDelta) and event.delta != ""
                    if ttft_ms is None and (is_answer_delta or is_reasoning_delta):
                        ttft_ms = elapsed_ms(attempt_started)

                    if is_answer_delta:
                        if not answered:
                            first_answer_ms = elapsed_ms(attempt_started)
                            answered = True
                    elif is_reasoning_delta and not answered:
                        thinking_chars += len(event.delta)

                    if isinstance(event, ResponseDone):
                        completed = True
                        self.last_response_output_capped = event.output_capped
                        self.last_response_stop_basis = event.stop_basis
                        self._succeeded(attempt_started, ttft_ms)
                        self._thinking_before_answer = (thinking_chars, first_answer_ms)

                    if not started:
                        if ttft_ms is None and not completed:
                            preamble.append(event)
                            continue
                        started = True
                        self._served(provider)
                        for held in preamble:
                            yield held
                        preamble.clear()

                    yield event
            except (GeneratorExit, asyncio.CancelledError) as exc:
                exiting_via_generator_exit = isinstance(exc, GeneratorExit)
                if not completed:
                    self._record_failed_attempt(provider, attempt_started, exc, ttft_ms)
                raise
            except Exception as exc:
                if not completed:
                    self._record_failed_attempt(provider, attempt_started, exc, ttft_ms)
                    llm_failover.log_provider_failure(
                        provider,
                        exc,
                        call_site="agent",
                        phase="stream" if started else "stream_start",
                    )
                    log_thinking_before_answer(
                        provider.model,
                        outcome="failed",
                        thinking_chars=thinking_chars,
                        first_answer_ms=first_answer_ms,
                        started=attempt_started,
                        key_slot=provider.key_slot,
                    )

                can_failover = False
                if llm_failover.is_provider_unavailable(exc):
                    # Pins session / cools key and counts toward the provider circuit breaker.
                    key_cooled = (
                        await llm_failover.arecord_failure(provider, effective_session_id, exc)
                        or key_cooled
                    )
                    can_failover = True
                elif llm_failover.is_in_stream_error(exc):
                    # Session-only pin without incrementing global circuit failures.
                    await llm_failover.apin_session_to_other(provider, effective_session_id)
                    can_failover = True

                if can_failover:
                    if answered or completed or index + 1 >= len(ordered):
                        reason = (
                            "response_completed"
                            if completed
                            else "answer_started"
                            if answered
                            else "single_provider"
                            if len(ordered) == 1
                            else "providers_exhausted"
                        )
                        log_with_context(
                            logger,
                            30,  # WARNING
                            "LLM stream failover not attempted",
                            provider=provider.name,
                            provider_count=len(ordered),
                            provider_index=index,
                            answer_started=answered,
                            response_completed=completed,
                            reason=reason,
                        )
                    elif ItemWireConverter.rejects_missing_tool_turn_reasoning(
                        ordered[index + 1], resolved_input.items
                    ):
                        llm_failover.log_failover_skipped(provider, ordered[index + 1], call_site="agent")
                    else:
                        llm_failover.log_failover(
                            provider, ordered[index + 1], call_site="agent", after_reasoning=started
                        )
                        continue

                if llm_failover.is_upstream_provider_error(exc):
                    self._unrecovered_provider_error = exc
                raise
            finally:
                if guarded_stream is not None:
                    if exiting_via_generator_exit:
                        schedule_stream_teardown(guarded_stream)
                    else:
                        with contextlib.suppress(Exception):
                            await guarded_stream.aclose()

            if not started:
                self._served(provider)
                for held in preamble:
                    yield held
            if not completed:
                self._succeeded(attempt_started, ttft_ms)
                self._thinking_before_answer = (thinking_chars, first_answer_ms)
            if not key_cooled:
                await llm_failover.arecord_success(provider, effective_session_id, ordered)
            return
