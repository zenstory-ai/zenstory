"""Two-tier stream timeouts and detached 2s teardown for the pull-based native loop.

- Phase 1 (``first_event_timeout_s``): wall-clock deadline until the first meaningful progress
  event; empty deltas and lifecycle frames never reset this timer.
- Phase 2 (``idle_timeout_s``): upstream-only silence budget; time suspended at downstream
  ``yield`` is excluded so backpressure never false-trips upstream idle timeout.
- On timeout or ``GeneratorExit``, stream teardown detaches into a bounded 2s background task.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
from collections.abc import AsyncIterator
from typing import Any

from agent.runtime.types import (
    ReasoningDelta,
    RefusalDelta,
    ResponseDone,
    ResponseStarted,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallDone,
    ToolCallStart,
)
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

STREAM_TEARDOWN_TIMEOUT_S = 2.0
_STREAM_TEARDOWN_TIMEOUT_S = STREAM_TEARDOWN_TIMEOUT_S
# Strong references to detached teardown tasks so GC never drops them mid-cleanup.
_pending_stream_teardowns: set[asyncio.Task[Any]] = set()
_MISSING = object()

_RAW_PROGRESS_EVENT_TYPES = frozenset({
    "response.output_text.delta",
    "response.reasoning_text.delta",
    "response.reasoning_summary_text.delta",
    "response.refusal.delta",
    "response.function_call_arguments.delta",
})
_RAW_TERMINAL_EVENT_TYPES = frozenset({
    "response.completed",
    "response.incomplete",
    "response.failed",
    "error",
    "response.error",
})


def is_meaningful_stream_progress(event: Any) -> bool:
    """Whether ``event`` represents real model generation progress (not keepalive/lifecycle)."""
    if isinstance(event, ResponseDone):
        return True
    if isinstance(event, ReasoningDelta | TextDelta | RefusalDelta | ToolCallArgsDelta):
        return isinstance(event.delta, str) and event.delta != ""
    if isinstance(event, ResponseStarted | ToolCallStart | ToolCallDone):
        return False

    event_type = getattr(event, "type", None)
    if event_type in _RAW_TERMINAL_EVENT_TYPES:
        return True
    if event_type not in _RAW_PROGRESS_EVENT_TYPES:
        return False
    delta = getattr(event, "delta", _MISSING)
    return delta is _MISSING or (isinstance(delta, str) and delta != "")


async def _invoke_close_bounded(fn: Any, timeout_s: float) -> None:
    if timeout_s <= 0:
        return
    with contextlib.suppress(Exception):
        res = fn()
        if inspect.isawaitable(res):
            await asyncio.wait_for(res, timeout=timeout_s)


async def close_stream_bounded(
    aiter: Any,
    stream: Any | None = None,
    *,
    timeout_s: float | None = None,
) -> None:
    """Close ``aiter.aclose()`` and optionally ``stream.close()`` with bounded waits."""
    effective_timeout = _STREAM_TEARDOWN_TIMEOUT_S if timeout_s is None else timeout_s
    aclose = getattr(aiter, "aclose", None)
    if callable(aclose):
        await _invoke_close_bounded(aclose, effective_timeout)
    if stream is not None:
        close = getattr(stream, "close", None)
        if callable(close):
            await _invoke_close_bounded(close, effective_timeout)


def _schedule_stream_teardown(
    aiter: Any,
    stream: Any | None = None,
    *,
    timeout_s: float | None = None,
) -> asyncio.Task[Any] | None:
    """Detach and close a timed-out/wedged stream in the background (safe inside ``GeneratorExit``)."""
    aclose = getattr(aiter, "aclose", None)
    has_aclose = callable(aclose)
    close = (
        getattr(stream, "close", None)
        if stream is not None and (stream is not aiter or not has_aclose)
        else None
    )
    has_close = callable(close)
    if not has_aclose and not has_close:
        return None

    effective_timeout = _STREAM_TEARDOWN_TIMEOUT_S if timeout_s is None else timeout_s

    async def _teardown() -> None:
        deadline = time.monotonic() + max(0.0, effective_timeout)
        if has_aclose:
            await _invoke_close_bounded(aclose, deadline - time.monotonic())
        if has_close:
            await _invoke_close_bounded(close, deadline - time.monotonic())

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(_teardown())
    _pending_stream_teardowns.add(task)
    task.add_done_callback(_pending_stream_teardowns.discard)
    return task


schedule_stream_teardown = _schedule_stream_teardown


def _build_stream_timeout_error(provider_name: str, *, phase: str, timeout_s: float) -> TimeoutError:
    log_with_context(
        logger,
        30,  # WARNING
        "LLM stream timeout",
        provider=provider_name,
        timeout_phase=phase,
        timeout_s=timeout_s,
    )
    if phase == "first_event":
        return TimeoutError(
            f"{provider_name} stream produced no output before first_event for {timeout_s:g}s (first_event timeout)"
        )
    return TimeoutError(f"{provider_name} stream produced no output for {timeout_s:g}s (idle timeout)")


async def iter_with_stream_timeouts(
    stream: AsyncIterator[Any],
    *,
    first_event_timeout_s: float,
    idle_timeout_s: float,
    provider_name: str,
) -> AsyncIterator[Any]:
    """Yield events from ``stream`` with two-tier timeouts and pull-loop yield-time exclusion."""
    aiter = stream.__aiter__()
    received_first_meaningful = False
    phase1_deadline = time.monotonic() + first_event_timeout_s if first_event_timeout_s > 0 else None
    phase2_budget_remaining: float | None = None
    timed_out = False
    exiting_via_generator_exit = False
    try:
        while True:
            if not received_first_meaningful:
                phase, configured_s = "first_event", first_event_timeout_s
                budget = phase1_deadline - time.monotonic() if phase1_deadline is not None else None
            else:
                phase, configured_s = "idle", idle_timeout_s
                budget = phase2_budget_remaining

            if budget is not None:
                if budget <= 0:
                    timed_out = True
                    raise _build_stream_timeout_error(provider_name, phase=phase, timeout_s=configured_s)
                wait_started = time.monotonic()
                cm = asyncio.timeout(budget)
                try:
                    async with cm:
                        event = await aiter.__anext__()
                except StopAsyncIteration:
                    break
                except TimeoutError:
                    if cm.expired():
                        timed_out = True
                        raise _build_stream_timeout_error(
                            provider_name, phase=phase, timeout_s=configured_s
                        ) from None
                    raise
                if received_first_meaningful:
                    phase2_budget_remaining = budget - max(0.0, time.monotonic() - wait_started)
            else:
                try:
                    event = await aiter.__anext__()
                except StopAsyncIteration:
                    break

            if is_meaningful_stream_progress(event):
                received_first_meaningful = True
                phase2_budget_remaining = idle_timeout_s if idle_timeout_s > 0 else None
            yield event
    except GeneratorExit:
        exiting_via_generator_exit = True
        raise
    finally:
        if timed_out or exiting_via_generator_exit:
            _schedule_stream_teardown(aiter, stream)
        else:
            await close_stream_bounded(aiter)
