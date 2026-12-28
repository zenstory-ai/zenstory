"""Core strongly-typed contracts for the native ZenStory agent runtime."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agent.core.llm_providers import ModelProvider

# Fallback output-cap ratio when a Chat Completions proxy omits ``finish_reason``.
OUTPUT_CAP_RATIO = 0.98


def get_field(obj: Any, name: str, default: Any = None) -> Any:
    """Safely read a key/attribute from a Mapping or arbitrary object."""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def usage_output_tokens(usage: Any) -> int:
    """Read non-negative completion/output token count from Chat Completions or Responses usage."""
    if usage is None:
        return 0
    for key in ("completion_tokens", "output_tokens"):
        val = get_field(usage, key)
        if val is not None and not isinstance(val, bool):
            try:
                return max(0, int(val))
            except (TypeError, ValueError):
                continue
    return 0


@dataclass
class RunExecutionPolicy:
    """外层单循环交给 runner 的单次 run 收尾策略。

    ``defer_wall_clock_soft_landing=True``：触发墙钟软着陆时不直接发
    ``ITERATION_EXHAUSTED``，改为记到 ``deferred_wall_clock_exhausted`` 并正常 ``end_turn``，
    由外层循环核验结构化完成事实后决定正常收尾（含补发确定性已保存说明）或补发暂停卡。
    ``wall_clock_interrupted`` 标记本次墙钟软着陆是否由思考截停（``reasoning_deadline_cut``）
    或收尾拦截耗尽（``wall_clock_landing_exhausted``）强制中断，而非模型自然收束。
    ``last_reply_finished`` 标记最后一次模型回复正常收完、且没有调用工具（思考截停、撞输出上限、
    被供应商中途断开的不算）。
    """

    defer_wall_clock_soft_landing: bool = False
    deferred_wall_clock_exhausted: dict[str, Any] | None = None
    wall_clock_interrupted: bool = False
    last_reply_finished: bool = False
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
    preferred_provider: str | None = None


@dataclass(frozen=True)
class ResponseStarted:
    """Stream opened lifecycle frame (does not count as meaningful progress)."""


@dataclass(frozen=True)
class ReasoningDelta:
    delta: str


@dataclass(frozen=True)
class TextDelta:
    delta: str


@dataclass(frozen=True)
class RefusalDelta:
    delta: str


@dataclass(frozen=True)
class ToolCallStart:
    output_index: int
    item_id: str
    call_id: str
    name: str


@dataclass(frozen=True)
class ToolCallArgsDelta:
    output_index: int
    item_id: str
    delta: str


@dataclass(frozen=True)
class ToolCallDone:
    output_index: int
    item_id: str
    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ResponseDone:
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


class ProviderIncompleteResponseError(RuntimeError):
    """Non-token-limit incomplete response (e.g. ``content_filter``).

    Intentionally NOT an ``openai.APIError`` so it does not trip failover or
    ``is_upstream_provider_error`` (keeps ``unrecovered_provider_error=None``).
    """

    def __init__(self, reason: str, provider: str | None = None) -> None:
        self.reason = reason
        self.provider = provider
        prefix = f"{provider} " if provider else ""
        super().__init__(f"{prefix}response incomplete (reason={reason})")


@runtime_checkable
class StreamModelAdapter(Protocol):
    def stream_turn(
        self,
        turn_input: ModelTurnInput,
        *,
        provider: ModelProvider,
        client: Any,
    ) -> AsyncIterator[ProviderStreamEvent]: ...
