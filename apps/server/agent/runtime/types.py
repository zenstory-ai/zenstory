"""Core strongly-typed contracts for the native ZenStory agent runtime.

Zero ``agents.*`` imports: all types here are pure Python dataclasses, protocols,
and stdlib exceptions shared across wire conversion, stream adapters, failover,
tool execution, usage metering, and the native pull-based runner.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agent.core.llm_providers import ModelProvider

# Fallback output-cap ratio when a Chat Completions proxy omits ``finish_reason``.
OUTPUT_CAP_RATIO = 0.98


@dataclass
class RunExecutionPolicy:
    """外层单循环交给 runner 的单次 run 收尾策略。

    ``defer_wall_clock_soft_landing=True``（例如保存后自查 run）：
    触发墙钟软着陆时不直接发 ``ITERATION_EXHAUSTED`` 与 ``stop_reason=run_deadline_exceeded``，
    而是把暂停卡载荷记在 ``deferred_wall_clock_exhausted`` 上、照常发 ``MESSAGE_END(stop_reason="end_turn")``，
    由外层循环核验结构化完成事实后决定正常结束还是补发暂停卡。
    """

    defer_wall_clock_soft_landing: bool = False
    deferred_wall_clock_exhausted: dict[str, Any] | None = None
    soft_stopped_by_breaker: bool = False


@dataclass(frozen=True)
class ModelTurnInput:
    """Provider-neutral input for a single model turn."""

    system_prompt: str
    items: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None = None
    temperature: float = 1.0
    top_p: float = 0.95
    max_output_tokens: int | None = None
    reasoning_effort: str | None = None
    session_id: str | None = None


@dataclass(frozen=True)
class ResponseStarted:
    """Lifecycle frame emitted when a provider response stream opens (not meaningful progress)."""


@dataclass(frozen=True)
class ReasoningDelta:
    """Non-empty reasoning/thinking text increment (counts TTFT, does not set ``answered``)."""

    delta: str


@dataclass(frozen=True)
class TextDelta:
    """Non-empty assistant reply text increment (counts TTFT and sets ``answered=True``)."""

    delta: str


@dataclass(frozen=True)
class RefusalDelta:
    """Non-empty assistant refusal text increment (counts TTFT and sets ``answered=True``)."""

    delta: str


@dataclass(frozen=True)
class ToolCallStart:
    """Emitted when a streamed function call is announced with its tool name."""

    output_index: int
    item_id: str
    call_id: str
    name: str


@dataclass(frozen=True)
class ToolCallArgsDelta:
    """Non-empty function-call arguments increment (counts TTFT and sets ``answered=True``)."""

    output_index: int
    item_id: str
    delta: str


@dataclass(frozen=True)
class ToolCallDone:
    """Emitted when a streamed function call's arguments are complete."""

    output_index: int
    item_id: str
    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ResponseDone:
    """Terminal event carrying canonical output items, raw provider usage, and cap state."""

    output_items: list[dict[str, Any]]
    usage: Any = None
    output_capped: bool = False
    stop_basis: str = "completed"


ProviderStreamEvent = (
    ResponseStarted
    | ReasoningDelta
    | TextDelta
    | RefusalDelta
    | ToolCallStart
    | ToolCallArgsDelta
    | ToolCallDone
    | ResponseDone
)


@dataclass
class ProviderTurnResult:
    """Aggregated terminal result of one completed model turn."""

    output_items: list[dict[str, Any]]
    usage: Any = None
    output_capped: bool = False
    stop_basis: str = "completed"
    served_provider_name: str | None = None
    served_model: str | None = None
    served_key_slot: str | None = None


class ProviderIncompleteResponseError(RuntimeError):
    """Non-token-limit incomplete response from provider (e.g. ``content_filter``).

    Intentionally not an ``openai.APIError`` / transport error so it does not trip
    failover or ``is_upstream_provider_error`` (keeps ``unrecovered_provider_error=None``,
    maps to ``ErrorCode.AGENT_RUN_FAILED`` with ``retryable=True`` and ``is_model_error=False``).
    """

    def __init__(self, reason: str, provider: str | None = None) -> None:
        self.reason = reason
        self.provider = provider
        prefix = f"{provider} " if provider else ""
        super().__init__(f"{prefix}response incomplete (reason={reason})")


@runtime_checkable
class StreamModelAdapter(Protocol):
    """Protocol implemented by wire-level provider stream adapters and scripted test doubles."""

    def stream_turn(
        self,
        turn_input: ModelTurnInput,
        *,
        provider: ModelProvider,
        client: Any,
    ) -> AsyncIterator[ProviderStreamEvent]: ...
