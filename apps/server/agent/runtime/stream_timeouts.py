"""Two-tier stream timeouts and detached 2s teardown for the pull-based native loop.

Key pull-loop invariant:
- Phase 1 (``first_event_timeout_s``): wall-clock deadline until the first meaningful
  progress event arrives. Empty deltas and lifecycle frames (``ResponseStarted``,
  ``ToolCallStart``, ``ToolCallDone``) never reset this timer.
- Phase 2 (``idle_timeout_s``): **upstream-only** silence budget. Only time spent
  awaiting ``aiter.__anext__()`` is charged against ``idle_timeout_s``; time spent
  suspended at downstream ``yield`` (e.g., ``StreamAdapter`` saving a ``<file>`` body
  to PostgreSQL for up to 15s, or slow SSE client reads) is excluded so downstream
  backpressure never false-trips the upstream LLM idle timeout.
- On timeout or ``GeneratorExit``, cleanup is detached into a bounded 2s background
  task so a wedged TCP socket never blocks failover or awaits inside ``GeneratorExit``.

Zero ``agents.*`` imports.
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

# Bounded timeout for detached background teardown of a timed-out/wedged stream.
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

    # Fallback for duck-typed raw events (used in isolated timeout unit tests).
    event_type = getattr(event, "type", None)
    if event_type in _RAW_TERMINAL_EVENT_TYPES:
        return True
    if event_type not in _RAW_PROGRESS_EVENT_TYPES:
        return False
    delta = getattr(event, "delta", _MISSING)
    return delta is _MISSING or (isinstance(delta, str) and delta != "")


def _schedule_stream_teardown(
    aiter: Any,
    stream: Any | None = None,
    *,
    timeout_s: float | None = None,
) -> asyncio.Task[Any] | None:
    """Detach and close a timed-out/wedged stream in the background with a bounded timeout.

    Safe to call inside ``GeneratorExit`` / ``finally`` without awaiting inline.
    """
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
            remaining = deadline - time.monotonic()
            if remaining > 0:
                with contextlib.suppress(Exception):
                    res = aclose()
                    if inspect.isawaitable(res):
                        await asyncio.wait_for(res, timeout=remaining)
        if has_close:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                with contextlib.suppress(Exception):
                    res = close()
                    if inspect.isawaitable(res):
                        await asyncio.wait_for(res, timeout=remaining)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(_teardown())
    _pending_stream_teardowns.add(task)
    task.add_done_callback(_pending_stream_teardowns.discard)
    return task


schedule_stream_teardown = _schedule_stream_teardown


def _build_stream_timeout_error(
    provider_name: str,
    *,
    phase: str,
    timeout_s: float,
) -> TimeoutError:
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
    return TimeoutError(
        f"{provider_name} stream produced no output for {timeout_s:g}s (idle timeout)"
    )


async def iter_with_stream_timeouts(
    stream: AsyncIterator[Any],
    *,
    first_event_timeout_s: float,
    idle_timeout_s: float,
    provider_name: str,
) -> AsyncIterator[Any]:
    """Yield events from ``stream`` with two-tier timeouts and pull-loop yield-time exclusion.

    - Phase 1 (``first_event``): waits up to ``first_event_timeout_s`` (wall clock) until
      the first meaningful progress event arrives (``0`` disables Phase 1).
    - Phase 2 (``idle``): after first meaningful progress, tracks a per-gap upstream wait
      budget of ``idle_timeout_s`` (``0`` disables Phase 2). Only time spent awaiting
      ``aiter.__anext__()`` decrements the budget; time suspended at downstream ``yield``
      is never counted. Non-meaningful frames do not reset the remaining budget.
    - On timeout or ``GeneratorExit``, ``aclose()`` is detached via 2s background teardown.
    """
    aiter = stream.__aiter__()
    received_first_meaningful = False
    phase1_deadline: float | None = (
        time.monotonic() + first_event_timeout_s if first_event_timeout_s > 0 else None
    )
    phase2_budget_remaining: float | None = None
    timed_out = False
    exiting_via_generator_exit = False
    try:
        while True:
            if not received_first_meaningful:
                if phase1_deadline is not None:
                    remaining = phase1_deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        raise _build_stream_timeout_error(
                            provider_name,
                            phase="first_event",
                            timeout_s=first_event_timeout_s,
                        )
                    cm = asyncio.timeout(remaining)
                    try:
                        async with cm:
                            event = await aiter.__anext__()
                    except StopAsyncIteration:
                        break
                    except TimeoutError:
                        if cm.expired():
                            timed_out = True
                            raise _build_stream_timeout_error(
                                provider_name,
                                phase="first_event",
                                timeout_s=first_event_timeout_s,
                            ) from None
                        raise
                else:
                    try:
                        event = await aiter.__anext__()
                    except StopAsyncIteration:
                        break
            else:
                if phase2_budget_remaining is not None:
                    if phase2_budget_remaining <= 0:
                        timed_out = True
                        raise _build_stream_timeout_error(
                            provider_name,
                            phase="idle",
                            timeout_s=idle_timeout_s,
                        )
                    wait_started = time.monotonic()
                    cm = asyncio.timeout(phase2_budget_remaining)
                    try:
                        async with cm:
                            event = await aiter.__anext__()
                    except StopAsyncIteration:
                        break
                    except TimeoutError:
                        if cm.expired():
                            timed_out = True
                            raise _build_stream_timeout_error(
                                provider_name,
                                phase="idle",
                                timeout_s=idle_timeout_s,
                            ) from None
                        raise
                    phase2_budget_remaining -= max(0.0, time.monotonic() - wait_started)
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
            aclose = getattr(aiter, "aclose", None)
            if callable(aclose):
                with contextlib.suppress(Exception):
                    res = aclose()
                    if inspect.isawaitable(res):
                        await asyncio.wait_for(res, timeout=_STREAM_TEARDOWN_TIMEOUT_S)
