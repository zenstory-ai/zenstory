"""Write per-call LLM usage rows to the ``llm_usage_event`` ledger.

Metering must never break a user request: every public function here catches
and logs its own errors, and writes through its own short-lived session (never
the caller's, which may be mid-transaction or shared with agent tools).

Call sites that report a ``CallTiming`` write one row per provider attempt,
including failed and cancelled attempts without tokens, for the admin model
metrics.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Mapping
from contextvars import Context
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlmodel import Session

from config.datetime_utils import utcnow
from models.llm_usage import LLMUsageEvent
from services.usage.pricing import PRICING_VERSION, naive_utc, price_band, pricing_version_for_model
from utils.logger import get_logger, log_with_context
from utils.request_context import bind_request_context, get_log_context

logger = get_logger(__name__)

SessionFactory = Callable[[], Session]


def _default_session_factory() -> Session:
    from database import create_session

    return create_session()


# Tests point this at their own database.
_session_factory: SessionFactory = _default_session_factory


@dataclass(frozen=True)
class UsageTokens:
    cache_hit: int = 0
    cache_miss: int = 0
    output: int = 0

    @property
    def total(self) -> int:
        return self.cache_hit + self.cache_miss + self.output


@dataclass(frozen=True)
class CallTiming:
    """How one provider attempt ended. Numbers and an outcome only, never content."""

    outcome: str
    duration_ms: int
    # Streaming calls only: request sent -> first output delta.
    ttft_ms: int | None = None


def elapsed_ms(started: float) -> int:
    """Milliseconds since a ``time.monotonic()`` reading."""
    return max(0, round((time.monotonic() - started) * 1000))


def failure_outcome(exc: BaseException) -> str | None:
    """How a failed attempt ended: ``cancelled``, ``timeout`` or ``error``; None when no provider was asked.

    Cancellation covers the author's stop, a disconnect, the run's wall-clock
    limit, deploy drain and the suggestion deadline: the call did not fail, it
    was abandoned, so it stays out of the success rate. Our own refusal before
    the request (``APIException``: the free cost backstop, a budget we cannot
    confirm) is not a provider attempt and returns None. A read timeout in the
    middle of a stream surfaces as ``httpx.TimeoutException`` (the OpenAI client
    only wraps timeouts while sending), so both count as ``timeout``.
    """
    import httpx
    import httpx2
    import openai

    from core.error_handler import APIException
    from models.llm_usage import CALL_OUTCOME_CANCELLED, CALL_OUTCOME_ERROR, CALL_OUTCOME_TIMEOUT

    if isinstance(exc, APIException):
        return None
    if isinstance(exc, asyncio.CancelledError | GeneratorExit):
        return CALL_OUTCOME_CANCELLED
    if isinstance(exc, TimeoutError | httpx.TimeoutException | httpx2.TimeoutException | openai.APITimeoutError):
        return CALL_OUTCOME_TIMEOUT
    return CALL_OUTCOME_ERROR


@dataclass(frozen=True)
class LLMUsageAttribution:
    """Who a model call is billed to; passed down to the call site."""

    user_id: str | None
    source: str
    project_id: str | None = None
    correlation_id: str | None = None


def _field(source: Any, name: str) -> Any:
    if source is None:
        return None
    if isinstance(source, Mapping):
        return source.get(name)
    return getattr(source, name, None)


def _int_field(source: Any, name: str) -> int | None:
    """Integer usage field, or None when absent or not a real number."""
    value = _field(source, name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return max(0, int(value))


def extract_usage_tokens(usage: Any) -> UsageTokens:
    """Split any usage object/dict into cache-hit, cache-miss and output tokens.

    Accepts Chat Completions usage (``prompt_tokens`` / ``completion_tokens``)
    and Responses API usage (``input_tokens`` / ``output_tokens``).
    DeepSeek's ``prompt_cache_hit_tokens`` / ``prompt_cache_miss_tokens`` win
    when present; otherwise the hit count comes from
    ``prompt_tokens_details.cached_tokens`` (or ``input_tokens_details``) and
    the miss count is prompt minus hit. Output includes reasoning tokens.
    """
    if usage is None:
        return UsageTokens()

    prompt = _int_field(usage, "prompt_tokens")
    if prompt is None:
        prompt = _int_field(usage, "input_tokens")
    output = _int_field(usage, "completion_tokens")
    if output is None:
        output = _int_field(usage, "output_tokens")

    hit = _int_field(usage, "prompt_cache_hit_tokens")
    miss = _int_field(usage, "prompt_cache_miss_tokens")
    if hit is None:
        hit = _int_field(_field(usage, "prompt_tokens_details"), "cached_tokens")
    if hit is None:
        hit = _int_field(_field(usage, "input_tokens_details"), "cached_tokens")
    hit = hit or 0
    if miss is None:
        miss = max(0, (prompt or 0) - hit)
    return UsageTokens(cache_hit=hit, cache_miss=miss, output=output or 0)


def build_usage_event(
    *,
    user_id: str,
    source: str,
    model: str,
    tokens: UsageTokens,
    project_id: str | None = None,
    correlation_id: str | None = None,
    occurred_at: datetime | None = None,
    is_backfilled: bool = False,
    timing: CallTiming | None = None,
) -> LLMUsageEvent:
    moment = naive_utc(occurred_at or utcnow())
    return LLMUsageEvent(
        user_id=user_id,
        project_id=project_id,
        source=source,
        model=model,
        cache_hit_tokens=tokens.cache_hit,
        cache_miss_tokens=tokens.cache_miss,
        output_tokens=tokens.output,
        price_band=price_band(moment),
        # An unpriced model keeps the DeepSeek table; the cost budget refuses it for free users.
        pricing_version=pricing_version_for_model(model) or PRICING_VERSION,
        occurred_at=moment,
        correlation_id=correlation_id,
        is_backfilled=is_backfilled,
        outcome=timing.outcome if timing is not None else None,
        duration_ms=timing.duration_ms if timing is not None else None,
        ttft_ms=timing.ttft_ms if timing is not None else None,
    )


def record_llm_usage(
    attribution: LLMUsageAttribution | None,
    *,
    model: str,
    usage: Any = None,
    tokens: UsageTokens | None = None,
    occurred_at: datetime | None = None,
    session_factory: SessionFactory | None = None,
    timing: CallTiming | None = None,
) -> bool:
    """Insert one ledger row. Returns True when a row was written.

    Skips silently when there is no user to bill, or no tokens and no timing;
    swallows and logs every error.
    """
    try:
        if attribution is None or not attribution.user_id:
            return False
        from services.usage.cost_budget import call_started_at
        occurred_at = occurred_at or call_started_at(attribution.user_id)
        counted = tokens if tokens is not None else extract_usage_tokens(usage)
        if counted.total <= 0 and timing is None:
            return False
        event = build_usage_event(
            user_id=attribution.user_id,
            source=attribution.source,
            model=model,
            tokens=counted,
            project_id=attribution.project_id,
            correlation_id=attribution.correlation_id,
            occurred_at=occurred_at,
            timing=timing,
        )
        session = (session_factory or _session_factory)()
        try:
            session.add(event)
            session.commit()
        finally:
            session.close()
        return True
    except Exception as exc:
        log_with_context(
            logger,
            40,  # ERROR
            "LLM usage metering failed",
            source=getattr(attribution, "source", None),
            user_id=getattr(attribution, "user_id", None),
            error=str(exc),
            error_type=type(exc).__name__,
        )
        return False


# Strong references to in-flight background writes: the event loop only keeps
# weak references to tasks, so an unreferenced task can be garbage-collected
# before it finishes.
_pending_records: set[asyncio.Task[bool]] = set()


def _logging_only_context() -> Context:
    """Return a fresh context containing only structured-log identifiers."""
    values = get_log_context()
    context = Context()
    context.run(
        bind_request_context,
        request_id=values.get("request_id"),
        trace_id=values.get("trace_id"),
        agent_run_id=values.get("agent_run_id"),
    )
    return context


def _on_record_done(task: asyncio.Task[bool]) -> None:
    _pending_records.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        log_with_context(
            logger,
            40,  # ERROR
            "LLM usage metering failed",
            error=str(exc),
            error_type=type(exc).__name__,
        )


def schedule_llm_usage_record(
    attribution: LLMUsageAttribution | None,
    *,
    model: str,
    usage: Any = None,
    tokens: UsageTokens | None = None,
    timing: CallTiming | None = None,
) -> asyncio.Task[bool] | None:
    """Fire-and-forget ledger write for code running on the event loop.

    Tokens and the timestamp are taken now; the database write runs in a
    background task (``asyncio.to_thread``) so the caller never waits on it.
    Every call site on the loop (native runtime usage metering and ``FailoverStreamClient``,
    ``llm_failover.acreate_chat_completion`` for routing, suggestions and polish)
    sits in a request path, and suggest wraps its model call in
    ``asyncio.wait_for``, so none of them may wait on the database. Returns
    the task (for tests), or None when nothing is to be written. Never raises.
    """
    try:
        if attribution is None or not attribution.user_id:
            return None
        counted = tokens if tokens is not None else extract_usage_tokens(usage)
        if counted.total <= 0 and timing is None:
            return None
        from services.usage.cost_budget import call_started_at
        occurred_at = call_started_at(attribution.user_id) or utcnow()
        context = _logging_only_context()
        task = asyncio.get_running_loop().create_task(
            asyncio.to_thread(
                record_llm_usage,
                attribution,
                model=model,
                tokens=counted,
                occurred_at=occurred_at,
                timing=timing,
            ),
            context=context,
        )
        _pending_records.add(task)
        task.add_done_callback(_on_record_done, context=context)
        return task
    except Exception as exc:
        log_with_context(
            logger,
            40,  # ERROR
            "LLM usage metering failed",
            source=getattr(attribution, "source", None),
            error=str(exc),
            error_type=type(exc).__name__,
        )
        return None


async def drain_pending_usage_records() -> None:
    """Wait for every scheduled ledger write of the running loop (tests, shutdown)."""
    loop = asyncio.get_running_loop()
    pending = [task for task in _pending_records if task.get_loop() is loop]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


# ---------------------------------------------------------------------------
# Material flows: bill the novel owner
# ---------------------------------------------------------------------------

_owner_cache_lock = threading.Lock()
_novel_owner_cache: dict[int, str] = {}
_chapter_novel_cache: dict[int, int] = {}


def resolve_material_owner(
    session: Session,
    *,
    novel_id: int | None = None,
    chapter_id: int | None = None,
) -> tuple[str | None, int | None]:
    """Return (user_id, novel_id) of the novel that a flow call works on."""
    from models.material_models import Chapter, Novel

    if novel_id is None and chapter_id is not None:
        with _owner_cache_lock:
            novel_id = _chapter_novel_cache.get(chapter_id)
        if novel_id is None:
            chapter = session.get(Chapter, chapter_id)
            if chapter is None:
                return None, None
            novel_id = chapter.novel_id
            with _owner_cache_lock:
                _chapter_novel_cache[chapter_id] = novel_id
    if novel_id is None:
        return None, None
    with _owner_cache_lock:
        owner = _novel_owner_cache.get(novel_id)
    if owner is None:
        novel = session.get(Novel, novel_id)
        if novel is None:
            return None, novel_id
        owner = novel.user_id
        with _owner_cache_lock:
            _novel_owner_cache[novel_id] = owner
    return owner, novel_id


def record_material_llm_usage(
    *,
    model: str,
    usage: Any,
    novel_id: int | None = None,
    chapter_id: int | None = None,
    session_factory: SessionFactory | None = None,
) -> bool:
    """Meter one material-flow call, billed to the owner of the novel."""
    from models.llm_usage import LLM_USAGE_SOURCE_MATERIAL

    try:
        if novel_id is None and chapter_id is None:
            return False
        tokens = extract_usage_tokens(usage)
        if tokens.total <= 0:
            return False
        factory = session_factory or _session_factory
        session = factory()
        try:
            user_id, resolved_novel_id = resolve_material_owner(
                session, novel_id=novel_id, chapter_id=chapter_id
            )
        finally:
            session.close()
        if not user_id:
            log_with_context(
                logger,
                30,  # WARNING
                "LLM usage metering skipped: novel owner not found",
                novel_id=novel_id,
                chapter_id=chapter_id,
            )
            return False
        attribution = LLMUsageAttribution(
            user_id=user_id,
            source=LLM_USAGE_SOURCE_MATERIAL,
            correlation_id=f"novel:{resolved_novel_id}",
        )
        return record_llm_usage(
            attribution, model=model, tokens=tokens, session_factory=factory
        )
    except Exception as exc:
        log_with_context(
            logger,
            40,  # ERROR
            "LLM usage metering failed",
            source="material",
            novel_id=novel_id,
            chapter_id=chapter_id,
            error=str(exc),
            error_type=type(exc).__name__,
        )
        return False
