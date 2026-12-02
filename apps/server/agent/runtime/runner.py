"""Explicit pull-based single-coroutine native streaming runner for ZenStory.

Replaces the legacy SDK runner with an explicit pull loop directly
driving ``FailoverStreamClient`` and ``ToolExecutor`` across all 7 lifecycle hooks,
preserving every ZenStory domain invariant, error message, zh/en prompt, guard
priority, stop reason, and billing contract.

Zero external agent-SDK imports.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import inspect
import time
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from typing import Any

from agent.core.events import WALL_CLOCK_LIMIT
from agent.core.message_manager import is_non_zh_language
from agent.core.output_truncation import OUTPUT_TRUNCATED_HISTORY
from agent.core.run_meter import AgentRunMeter, TimingOutcome
from agent.core.server_drain import is_draining
from agent.core.stream_errors import (
    MODEL_CALL_LIMIT_ERROR_TYPE,
    REPETITION_LOOP_STOP_REASON,
    classify_stream_exception,
    log_stream_exception,
    model_call_limit_error,
    output_truncated_error,
    repetition_loop_error,
)
from agent.core.stream_processor import (
    FILE_START_PATTERN,
    LEAKED_TOOL_CALL_STOP_REASON,
    could_be_leaked_tool_call_prefix,
    find_repetition_start,
    starts_with_leaked_tool_call_marker,
)
from agent.core.usage import sum_response_usages
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.core.writing_state import WritingState
from agent.loop.wire_prefix_cache import (
    short_sha256,
    system_prompt_sha256,
    tools_schema_sha256,
)
from agent.runtime.failover_client import FailoverStreamClient
from agent.runtime.guards.events import mcp_text_result
from agent.runtime.guards.intra_run_trimmer import IntraRunToolOutputTrimmer
from agent.runtime.guards.reasoning_loop_guard import ReasoningLoopGuard
from agent.runtime.guards.repeat_edit_guard import RepeatEditGuard
from agent.runtime.guards.repeat_read_guard import (
    NO_PROGRESS_STOP_REASON,
    RepeatReadGuard,
)
from agent.runtime.guards.tool_failure_breaker import (
    ToolFailureBreaker,
    _parse_error_payload,
)
from agent.runtime.stream_timeouts import (
    STREAM_TEARDOWN_TIMEOUT_S,
    schedule_stream_teardown,
)
from agent.runtime.tool_executor import ToolExecutor, parse_tool_arguments
from agent.runtime.types import (
    OUTPUT_CAP_RATIO,
    ModelTurnInput,
    ReasoningDelta,
    RefusalDelta,
    ResponseDone,
    ResponseStarted,
    RunExecutionPolicy,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallDone,
    ToolCallStart,
)
from agent.runtime.usage_metering import (
    ModelCallTimer,
    agent_usage_attribution,
    handle_post_call_file_state,
    record_turn_usage,
)
from agent.tools.tool_context import AgentRequestContext
from config import agent_runtime
from config.agent_runtime import (
    AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS,
    AGENT_TOOL_CALL_MAX_ITERATIONS,
)
from services.usage.cost_budget import on_model_transport_start
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

MessageList = list[dict[str, Any]]

# 工具失败熔断后 MESSAGE_END 的 stop_reason（随 assistant 消息元数据落库）。
TOOL_FAILURE_STOP_REASON = "tool_failure_circuit_open"
# 请求级模型调用预算用尽、截停 run 后 MESSAGE_END 的 stop_reason；预算快用完时
# 由收尾提醒软着陆（模型写了阶段总结后结束）也用它，随 assistant 消息落库。
MODEL_CALL_BUDGET_STOP_REASON = "model_call_budget_exhausted"
# 单个 agent run 的工具调用轮数（max_turns）用尽，或已进入收尾提醒后结束时的
# stop_reason。随 assistant 消息落库，下一轮历史回放里注明这一轮没做完。
MAX_TURNS_STOP_REASON = "max_turns_exceeded"
# 接近请求墙钟时限、按提醒收尾（与 service 在时限取消时落库的 stop_reason 相同）。
RUN_DEADLINE_STOP_REASON = "run_deadline_exceeded"
# 重复读取守卫判定无进展、结束本轮时的 stop_reason（与 ERROR 事件 data.reason 相同）。
NO_PROGRESS_STOP = NO_PROGRESS_STOP_REASON
# 多少新字符检查一次重复（find_repetition_start 每次扫描整次调用的回复）。
_REPETITION_CHECK_EVERY_CHARS = 256
# 最后一次模型响应只有思考、没有正文和工具调用就撞上输出上限（max_tokens）时
# MESSAGE_END 的 stop_reason。
OUTPUT_TRUNCATED_STOP_REASON = "output_truncated"
# 正常结束的 run 最后一次响应也撞上了输出上限时，MESSAGE_END data 里带的结构化标记（值为 True）。
OUTPUT_CAPPED_KEY = "output_capped"

# 流式工具参数生成期间的轻量进度提示（经 StreamAdapter 转为瞬态 SSE `thinking` 事件，不落库）。
TOOL_PREPARING_STEP = "tool_preparing"
TOOL_ARG_PROGRESS_INTERVAL_S = 2.0
TOOL_ARG_PROGRESS_BYTES = 1_500
_TOOL_PREPARING_LABELS_ZH: dict[str, str] = {
    "edit_file": "正在准备编辑文件…",
    "batch_replace_files": "正在准备批量替换…",
    "write_chapter": "正在准备写入章节…",
    "create_file": "正在准备创建文件…",
    "read_files": "正在准备读取文件…",
    "search_files": "正在准备检索文件…",
    "query_files": "正在准备检索文件…",
    "update_project": "正在准备更新项目…",
    "delete_file": "正在准备删除文件…",
    "rename_file": "正在准备重命名文件…",
    "load_skill": "正在加载写作技能…",
    "read_skill_resource": "正在读取技能参考资料…",
}
_TOOL_PREPARING_LABELS_EN: dict[str, str] = {
    "edit_file": "Preparing file edits…",
    "batch_replace_files": "Preparing batch replace…",
    "write_chapter": "Preparing chapter write…",
    "create_file": "Preparing new file…",
    "read_files": "Preparing file read…",
    "search_files": "Preparing file search…",
    "query_files": "Preparing file lookup…",
    "update_project": "Preparing project update…",
    "delete_file": "Preparing file deletion…",
    "rename_file": "Preparing file rename…",
    "load_skill": "Loading writing skill…",
    "read_skill_resource": "Reading skill reference…",
}
_TOOL_ARG_PROGRESS_LABELS_ZH: dict[str, str] = {
    "edit_file": "正在生成文件修改内容（约 {chars} 字符）…",
    "batch_replace_files": "正在准备批量替换参数（约 {chars} 字符）…",
    "write_chapter": "正在准备写入章节（约 {chars} 字符）…",
    "create_file": "正在准备创建文件（约 {chars} 字符）…",
    "update_project": "正在准备更新项目（约 {chars} 字符）…",
}
_TOOL_ARG_PROGRESS_LABELS_EN: dict[str, str] = {
    "edit_file": "Generating file edits (~{chars} chars)…",
    "batch_replace_files": "Preparing batch replace (~{chars} chars)…",
    "write_chapter": "Preparing chapter write (~{chars} chars)…",
    "create_file": "Preparing new file (~{chars} chars)…",
    "update_project": "Preparing project update (~{chars} chars)…",
}

# 距离上限还剩多少次模型调用时开始收尾：在这几次调用的输入末尾追加提醒，
# 要求模型停止调用工具、写阶段总结（已完成 / 剩余 / 用到的文件 id）。上限取
# 本次 run 的 max_turns 与请求级模型调用预算（AgentRunMeter）中先到的那个。
SOFT_LANDING_TURNS = 3
# 收尾提醒由哪个上限触发（_TurnBudgetController.landing_limit）。
LANDING_LIMIT_MAX_TURNS = "max_turns"
LANDING_LIMIT_MODEL_CALL_BUDGET = "model_call_budget"
LANDING_LIMIT_WALL_CLOCK = WALL_CLOCK_LIMIT
# 收尾提醒：正文用 write_chapter（资料文件用 create_file）建好后等 <file>。
LOOP_SOFT_LANDING_PROMPT = (
    "[系统提醒] 本轮工具调用即将达到上限（本次之后最多还能调用模型 {remaining} 次）。"
    "请立即停止调用任何工具（包括 read_files / search_files / edit_file）。"
    "如果刚调用 write_chapter（或 create_file）还没写 <file> 正文，先在本次回复里写完它的"
    " <file> 正文，再做总结。"
    "然后直接用文字给出阶段总结：\n"
    "1. 已完成的工作；\n"
    "2. 尚未完成、需要下一轮继续的工作；\n"
    "3. 本轮用到或改动过的文件（标题 + id）。\n"
    "用户回复「继续」后会从这里接着完成剩余部分。"
)
LOOP_SOFT_LANDING_PROMPT_EN = (
    "[System note] This round is approaching its tool-call limit (at most {remaining} model call(s) left after this one). "
    "Stop calling any tools immediately (including read_files / search_files / edit_file). "
    "If you just called write_chapter (or create_file) and have not written its <file> body yet, finish writing that "
    "<file>...</file> body in this reply first, then summarize. "
    "Provide a concise progress summary in the author's language:\n"
    "1. Work already completed;\n"
    "2. Remaining work to finish in the next turn;\n"
    "3. Files used or modified this round (title + id).\n"
    'When the author replies "continue", you will pick up from here.'
)
LOOP_TIME_LANDING_PROMPT = (
    "[系统提醒] 这次请求的时间快用完了。请立即停止调用任何工具（包括 read_files / search_files / edit_file / "
    "write_chapter / create_file / update_project），思考尽量简短。"
    "正在写的 <file> 正文先写完并用 </file> 结束；刚调用 write_chapter（或 create_file）还没写正文的，"
    "在本次回复里写完它的 <file> 正文并用 </file> 结束。然后直接用文字给作者收尾：\n"
    "- 如果作者本轮要求的内容已经全部保存完成，直接用一到三句话总结已完成的文件与字数即可，不要编造待续工作；\n"
    "- 只有作者本轮明确要求、但还没来得及完成的部分，才如实写明已完成的工作与尚未完成的部分（用户回复「继续」后会接着完成剩余部分）。"
)
LOOP_TIME_LANDING_PROMPT_EN = (
    "[System note] This request is nearly out of time. Stop calling ALL tools immediately (including read_files / search_files / "
    "edit_file / write_chapter / create_file / update_project) and keep thinking minimal. "
    "If a <file> body is in progress or pending after write_chapter/create_file, finish writing it and close with </file>. "
    "Then wrap up directly in the author's language:\n"
    "- If everything the author requested this turn is already saved, summarize the saved files and word counts in 1–3 sentences without inventing remaining tasks;\n"
    '- Only if part of the author\'s explicit request could not be finished in time, state plainly what is done and what remains (the author can reply "continue" to finish the rest).'
)
LOOP_UPDATE_PROJECT_SOFT_SKIP_PROMPT = (
    "[系统提醒] update_project 已连续多次超出字数上限，本轮已暂停更新项目记忆"
    "（原有项目记忆保持不变，不影响已保存的章节或文件）。"
    "请立即停止调用 update_project，不要再尝试压缩或重提交，直接用文字向作者回复并总结本轮已完成的工作。"
)
LOOP_UPDATE_PROJECT_SOFT_SKIP_PROMPT_EN = (
    "[System note] update_project exceeded its field length limit repeatedly, so project memory updates are paused for this round "
    "(existing project memory remains unchanged, and all saved chapters/files are intact). "
    "Stop calling update_project immediately and reply directly to the author summarizing what was completed this round."
)

_LANDING_WRITE_FACTS_MAX_FILES = 20


@dataclasses.dataclass
class _ToolArgStreamState:
    """单次流式函数调用参数的节流进度跟踪。"""

    tool_name: str
    total_bytes: int = 0
    total_chars: int = 0
    last_emit_bytes: int = 0
    last_emit_at: float = 0.0


def _tool_preparing_message(tool_name: str, *, english: bool) -> str:
    labels = _TOOL_PREPARING_LABELS_EN if english else _TOOL_PREPARING_LABELS_ZH
    default_label = "Preparing tool call…" if english else "正在准备调用工具…"
    return labels.get(tool_name, default_label)


def _tool_arg_progress_message(tool_name: str, chars: int, *, english: bool) -> str:
    labels = _TOOL_ARG_PROGRESS_LABELS_EN if english else _TOOL_ARG_PROGRESS_LABELS_ZH
    template = labels.get(
        tool_name,
        "Preparing tool arguments (~{chars} chars)…" if english else "正在准备工具参数（约 {chars} 字符）…",
    )
    return template.format(chars=chars)


def _format_landing_file_label(file_id: str, title: str, *, english: bool) -> str:
    clean_title = title.strip()
    if clean_title:
        return f'"{clean_title}" (id={file_id})' if english else f"《{clean_title}》(id={file_id})"
    return f"id={file_id}"


def _landing_write_facts(
    read_guard: RepeatReadGuard | None,
    request_context: AgentRequestContext | None,
    *,
    english: bool = False,
) -> str:
    """生成收尾提醒附带的本轮真实写入事实清单（基于结构化执行台账，绝不从文本推测）。"""
    if read_guard is None and request_context is None:
        return ""
    pending_entries = request_context.get_pending_empty_files() if request_context is not None else []
    pending_by_id: dict[str, str] = {}
    for entry in pending_entries:
        fid = str(entry.get("file_id") or entry.get("id") or "").strip()
        if fid:
            pending_by_id[fid] = str(entry.get("title") or "").strip()

    unsaved_replacements = (
        request_context.unsaved_chapter_replacement_ids() if request_context is not None else set()
    )
    saved_bodies = request_context.saved_bodies_this_request() if request_context is not None else {}
    deleted_ids = set(read_guard.files_deleted) if read_guard is not None else set()
    written: dict[str, str] = {}
    deleted: dict[str, str] = {}
    if read_guard is not None:
        for fid, title in read_guard.files_written.items():
            clean_id = str(fid or "").strip()
            if not clean_id:
                continue
            clean_title = str(title or "").strip()
            if clean_id in deleted_ids:
                deleted[clean_id] = clean_title
            elif clean_id not in pending_by_id and clean_id not in unsaved_replacements:
                written[clean_id] = clean_title
    for fid, title in saved_bodies.items():
        clean_id = str(fid or "").strip()
        if clean_id and clean_id not in deleted_ids and clean_id not in unsaved_replacements:
            written[clean_id] = str(title or "").strip() or written.get(clean_id, "")

    unidentified_write = bool(
        not written
        and not deleted
        and read_guard is not None
        and read_guard.write_succeeded
        and not pending_by_id
    )

    parts: list[str] = []
    if written:
        items = [
            _format_landing_file_label(fid, title, english=english)
            for fid, title in list(written.items())[:_LANDING_WRITE_FACTS_MAX_FILES]
        ]
        if english:
            listed = ", ".join(items)
            if len(written) > _LANDING_WRITE_FACTS_MAX_FILES:
                listed += f" (and {len(written) - _LANDING_WRITE_FACTS_MAX_FILES} more)"
            parts.append(
                f"[Actual writes this round] Files actually written or modified in this round are strictly limited to: "
                f"{listed}. No other files were changed; do NOT claim edits to files outside this list."
            )
        else:
            listed = "、".join(items)
            if len(written) > _LANDING_WRITE_FACTS_MAX_FILES:
                listed += f"等共 {len(written)} 份文件"
            parts.append(
                f"[本轮实际写入事实] 本轮实际已写入/修改的文件仅限：{listed}。"
                "未在此清单中的文件均未改动，严禁宣称清单外的文件已修改或已保存。"
            )
    elif deleted:
        del_items = [
            _format_landing_file_label(fid, title, english=english)
            for fid, title in list(deleted.items())[:_LANDING_WRITE_FACTS_MAX_FILES]
        ]
        if english:
            parts.append(
                f"[Actual writes this round] No file contents were saved; files deleted in this round: "
                f"{', '.join(del_items)}. Do NOT claim any other file was modified or saved."
            )
        else:
            parts.append(
                f"[本轮实际写入事实] 本轮未保存新正文，仅删除了以下文件：{'、'.join(del_items)}。"
                "严禁宣称其他文件已修改或已保存。"
            )
    elif unidentified_write:
        if english:
            parts.append(
                "[Actual writes this round] A write succeeded in this round without full file details; "
                "report only edits directly confirmed by tool results and do NOT claim unexecuted changes."
            )
        else:
            parts.append(
                "[本轮实际写入事实] 本轮仅有工具结果明确确认的写入生效，严禁宣称未执行或失败的改动已保存。"
            )
    elif pending_by_id:
        pending_items = [
            _format_landing_file_label(fid, title, english=english)
            for fid, title in list(pending_by_id.items())[:_LANDING_WRITE_FACTS_MAX_FILES]
        ]
        if english:
            parts.append(
                f"[Actual writes this round] No file body has been saved yet in this round; "
                f"files still awaiting <file> body content: {', '.join(pending_items)} (not yet saved). "
                "Finish writing the pending <file>…</file> body first as instructed above; "
                "do NOT claim any other file was modified or saved."
            )
        else:
            parts.append(
                f"[本轮实际写入事实] 本轮目前尚无已完成保存的文件正文；仍在等待 <file> 正文写入的文件："
                f"{'、'.join(pending_items)}（正文尚未保存）。请先按上方提醒写完它的 <file>…</file> 正文，"
                "严禁宣称其他文件已修改或已保存。"
            )
        return "\n" + "\n".join(parts)
    else:
        if english:
            parts.append(
                "[Actual writes this round] No project files have been modified or saved in this round. "
                "State accurately that no project files were changed; "
                "do NOT claim any file was edited, updated, or saved."
            )
        else:
            parts.append(
                "[本轮实际写入事实] 本轮尚未修改或保存任何项目文件。"
                "总结时请如实说明未改动项目文件，严禁宣称任何文件「已修改」「已统一」或「已保存」。"
            )

    if pending_by_id:
        pending_items = [
            _format_landing_file_label(fid, title, english=english)
            for fid, title in list(pending_by_id.items())[:_LANDING_WRITE_FACTS_MAX_FILES]
        ]
        if english:
            parts.append(
                f"Files still awaiting <file> body content (not yet saved): {', '.join(pending_items)}."
            )
        else:
            parts.append(
                f"仍在等待 <file> 正文写入的文件：{'、'.join(pending_items)}（正文尚未保存）。"
            )

    return "\n" + "\n".join(parts)


def _saved_titles_for_soft_stop(
    read_guard: RepeatReadGuard | None,
    request_context: AgentRequestContext | None,
) -> list[str]:
    """Collect confirmed saved file titles (excluding pending empty files, unsaved replacements, and deletions)."""
    pending_ids: set[str] = set()
    if request_context is not None:
        for entry in request_context.get_pending_empty_files():
            fid = str(entry.get("file_id") or entry.get("id") or "").strip()
            if fid:
                pending_ids.add(fid)
    unsaved_replacements = (
        request_context.unsaved_chapter_replacement_ids() if request_context is not None else set()
    )
    deleted_ids = set(read_guard.files_deleted) if read_guard is not None else set()
    excluded = pending_ids | unsaved_replacements | deleted_ids

    titles_by_id: dict[str, str] = {}
    if request_context is not None:
        for fid, title in request_context.saved_bodies_this_request().items():
            clean_id = str(fid or "").strip()
            if clean_id and clean_id not in excluded:
                titles_by_id[clean_id] = str(title or "").strip()
    if read_guard is not None:
        for fid, title in read_guard.files_written.items():
            clean_id = str(fid or "").strip()
            if clean_id and clean_id not in excluded:
                titles_by_id[clean_id] = titles_by_id.get(clean_id) or str(title or "").strip()
    return list(dict.fromkeys(t for t in titles_by_id.values() if t))


def _soft_stop_wrap_up_text(
    read_guard: RepeatReadGuard | None,
    request_context: AgentRequestContext | None,
    *,
    english: bool,
    has_prior_chat_text: bool,
) -> str:
    """Deterministic factual wrap-up reply when update_project overflow soft-stops a stubborn run."""
    if has_prior_chat_text:
        return (
            "\n\n(Project memory fields exceeded the length limit and were not updated this round; "
            "existing project memory remains unchanged.)"
            if english
            else "\n\n（项目记忆字段超出字数上限，本次暂未更新项目记忆，原有内容保持不变。）"
        )
    saved_titles = _saved_titles_for_soft_stop(read_guard, request_context)
    if saved_titles:
        if english:
            named = ", ".join(f'"{t}"' for t in saved_titles[:10])
            if len(saved_titles) > 10:
                named += f" and {len(saved_titles) - 10} more"
            return (
                f"Saved {named}. Project memory fields exceeded the length limit and were not updated "
                "this round, while all saved files remain intact."
            )
        named = "、".join(f"《{t}》" for t in saved_titles[:10])
        if len(saved_titles) > 10:
            named += f"等 {len(saved_titles)} 份文件"
        return (
            f"{named}已保存；项目记忆字段超出字数上限，本次暂未更新项目记忆，其余已完成内容不受影响。"
        )
    if read_guard is not None and read_guard.write_succeeded:
        return (
            "Your file changes have been saved. Project memory fields exceeded the length limit and "
            "were not updated this round; existing project memory remains unchanged."
            if english
            else "本轮已完成的文件改动已保存；项目记忆字段超出字数上限，本次暂未更新项目记忆，原有内容保持不变。"
        )
    return (
        "Project memory fields exceeded the length limit and were not updated this round; "
        "existing project memory remains unchanged. You can trim them in the AI Memory panel and try again."
        if english
        else "项目记忆字段超出字数上限，本次暂未更新项目记忆，原有内容保持不变。您可以在项目记忆面板中适当精简后再试。"
    )


class _TurnBudgetController:
    """Pre-call turn counter, intra-run context safety valve, and soft-landing injector.

    Operates directly on canonical ``list[dict[str, Any]]`` items without mutating the
    caller's ``transcript_items`` or the static ``system_prompt`` (preserving KV cache).
    """

    def __init__(
        self,
        run_meter: AgentRunMeter,
        *,
        trimmer: IntraRunToolOutputTrimmer | None = None,
        max_turns: int | None = None,
        landing_turns: int = SOFT_LANDING_TURNS,
        read_guard: RepeatReadGuard | None = None,
        request_context: AgentRequestContext | None = None,
        failure_breaker: ToolFailureBreaker | None = None,
        english: bool = False,
    ) -> None:
        self._run_meter = run_meter
        self._trimmer = trimmer if trimmer is not None else IntraRunToolOutputTrimmer()
        self._max_turns = max_turns
        self._landing_turns = landing_turns
        self._read_guard = read_guard
        self._request_context = request_context
        self._failure_breaker = failure_breaker
        self._english = english
        self.calls: int = 0
        self.landing_injected: bool = False
        self.landing_limit: str | None = None

    def _remaining_calls(self) -> tuple[int, str]:
        """本次之后还能发起的模型调用数，以及先到的那个上限。"""
        remaining = self._run_meter.max_model_calls - self._run_meter.model_calls
        limit = LANDING_LIMIT_MODEL_CALL_BUDGET
        if self._max_turns:
            per_run = self._max_turns - self.calls
            if per_run <= remaining:
                remaining, limit = per_run, LANDING_LIMIT_MAX_TURNS
        return remaining, limit

    def _landing_remaining(self) -> int | None:
        """进入收尾区间时返回本次之后还剩的调用次数，否则 None。"""
        if self._landing_turns <= 0:
            return None
        remaining, _limit = self._remaining_calls()
        if remaining >= self._landing_turns:
            return None
        return max(remaining, 0)

    def prepare_call(
        self,
        transcript_items: list[dict[str, Any]],
        *,
        instructions_chars: int = 0,
    ) -> list[dict[str, Any]]:
        """Record one model call, trim if over safety valve, and append ephemeral soft-landing reminder."""
        self._run_meter.record_model_call()
        self.calls += 1

        call_items = self._trimmer.trim_items(
            transcript_items,
            instructions_chars=instructions_chars,
        )

        remaining = self._landing_remaining()
        if remaining is None and not self._run_meter.past_wrap_up:
            if (
                self._failure_breaker is not None
                and self._failure_breaker.consume_update_project_wrap_up_reminder()
            ):
                facts = _landing_write_facts(
                    self._read_guard,
                    self._request_context,
                    english=self._english,
                )
                prompt = (
                    LOOP_UPDATE_PROJECT_SOFT_SKIP_PROMPT_EN
                    if self._english
                    else LOOP_UPDATE_PROJECT_SOFT_SKIP_PROMPT
                )
                # One-shot soft-skip guidance: does NOT mark landing_injected so the
                # model delivers a normal end_turn summary with no ITERATION_EXHAUSTED card.
                reminder = {"role": "user", "content": prompt + facts}
                return [*call_items, reminder]
            return call_items

        if self._failure_breaker is not None:
            self._failure_breaker.consume_update_project_wrap_up_reminder()
        self.landing_injected = True
        facts = _landing_write_facts(
            self._read_guard,
            self._request_context,
            english=self._english,
        )
        if remaining is not None:
            self.landing_limit = self._remaining_calls()[1]
            # CRITICAL: Always arm wall-clock landing whenever past_wrap_up is True,
            # even when remaining < SOFT_LANDING_TURNS also matched.
            if self._run_meter.past_wrap_up:
                self._run_meter.record_wall_clock_landing_call()
            prompt = LOOP_SOFT_LANDING_PROMPT_EN if self._english else LOOP_SOFT_LANDING_PROMPT
            content = prompt.format(remaining=remaining) + facts
        else:
            self.landing_limit = LANDING_LIMIT_WALL_CLOCK
            self._run_meter.record_wall_clock_landing_call()
            prompt = LOOP_TIME_LANDING_PROMPT_EN if self._english else LOOP_TIME_LANDING_PROMPT
            content = prompt + facts

        reminder = {"role": "user", "content": content}
        return [*call_items, reminder]


def _is_file_body_pending_output(output: str) -> bool:
    payload = _parse_error_payload(output)
    return payload is not None and payload.get("error_type") == "file_body_pending"


def _sanitized_early_stop_items(raw_items: Sequence[Any]) -> list[Any] | None:
    """提取早停前已完成的平衡输入项，供同轮 FILE_BODY_RESUME 复用前缀缓存。

    防御性剔除任何末尾悬空的 reasoning 项或未配对的工具调用尾段，优先保留最长成对前缀，
    避免整表退回 None 清空 ``state["run_items"]``、导致纠偏轮丢失本轮作者原始消息。
    """
    items = list(raw_items)
    if not items:
        return None
    pending_call_ids: set[str] = set()
    last_balanced_len = 0
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            break
        item_type = item.get("type")
        if item_type == "function_call":
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id or call_id in pending_call_ids:
                break
            pending_call_ids.add(call_id)
        elif item_type == "function_call_output":
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id or call_id not in pending_call_ids:
                break
            pending_call_ids.remove(call_id)
            if not pending_call_ids:
                last_balanced_len = idx + 1
        elif pending_call_ids:
            break
        else:
            last_balanced_len = idx + 1
    if last_balanced_len <= 0:
        return None
    trimmed = items[:last_balanced_len]
    while trimmed and isinstance(trimmed[-1], dict) and trimmed[-1].get("type") == "reasoning":
        trimmed.pop()
    return trimmed or None


def extract_text_from_message_content(content: Any) -> str:
    """Convert persisted mixed content blocks to plain text."""
    if isinstance(content, str):
        return content

    if not isinstance(content, list):
        return "" if content is None else str(content)

    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            if block.strip():
                parts.append(block)
            continue
        if not isinstance(block, dict):
            continue

        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text)

    return "\n".join(part for part in parts if part.strip())


def normalize_messages_for_agent(messages: MessageList) -> MessageList:
    """Normalize project chat history to canonical easy-input messages."""
    normalized: MessageList = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "").strip().lower()
        if role not in {"user", "assistant", "system", "developer"}:
            continue

        text = extract_text_from_message_content(message.get("content"))
        if role == "assistant" and message.get("stop_reason") == OUTPUT_TRUNCATED_STOP_REASON:
            text = f"{text}\n\n{OUTPUT_TRUNCATED_HISTORY}".strip()
        if not text.strip():
            continue

        normalized.append({"role": role, "content": text})

    return normalized


def build_run_input(
    base_items: list[Any],
    *,
    pending_steering: list[str] | None = None,
    user_message: str = "",
    initial_steering: MessageList | None = None,
    agent_directive: str = "",
) -> list[Any]:
    """组装这次 run 的输入，只在末尾追加以保住前缀缓存。

    - 首次 run：``base_items`` 为 ``state["history_items"]``（跨轮历史），末尾追加本轮用户消息、
      初始插话与运行指令。
    - 续跑 run：``base_items`` 为 ``state["run_items"]``（上一轮完整的 canonical items，
      已包含上一轮的工具调用与结果），末尾追加上一轮未消费的插话、本次续跑说明（``state["user_message"]``）
      与新的初始插话。
    - ``agent_directive`` 用 user 角色放在末尾：DeepSeek 会把所有 system 消息合并到最前面，
      放在末尾的 system 消息会打断前缀缓存。
    """
    items: list[Any] = list(base_items)
    for content in pending_steering or ():
        if content:
            items.append({"role": "user", "content": content})
    if user_message:
        items.append({"role": "user", "content": user_message})
    if initial_steering:
        items.extend(initial_steering)
    if agent_directive:
        items.append({"role": "user", "content": agent_directive})
    return items


def _take_pending_steering(state: WritingState) -> list[str]:
    """取出并清空 state["pending_steering"] 中尚未喂进下一次 run 的插话文本。"""
    raw = state.pop("pending_steering", None)
    if not isinstance(raw, list):
        return []
    return [str(content) for content in raw if isinstance(content, str) and content]


def append_pending_steering(state: WritingState, messages: list[str]) -> None:
    """把运行中/边界消费到、尚未喂进下一次 run 的插话文本记进 state["pending_steering"]。"""
    non_empty = [content for content in messages if content]
    if not non_empty:
        return
    pending = list(state.get("pending_steering") or [])
    pending.extend(non_empty)
    state["pending_steering"] = pending


def _raw_item_value(raw_item: Any, key: str, default: Any = None) -> Any:
    if isinstance(raw_item, Mapping):
        return raw_item.get(key, default)
    return getattr(raw_item, key, default)


def _usage_output_tokens(usage: Any) -> int:
    """Read completion/output tokens from either Chat Completions or Responses usage."""
    if usage is None:
        return 0
    for key in ("completion_tokens", "output_tokens"):
        value = _raw_item_value(usage, key, None)
        if value is not None and not isinstance(value, bool):
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                continue
    return 0


def _response_is_thinking_only(output_items: Sequence[Any] | None) -> bool:
    """最后一次模型响应里只有思考：没有正文，也没有工具调用。"""
    if output_items is None:
        return False
    for item in output_items:
        item_type = _raw_item_value(item, "type", "")
        if item_type == "function_call":
            return False
        if item_type == "message":
            content = _raw_item_value(item, "content", None)
            if isinstance(content, str) and content.strip():
                return False
            for block in content or ():
                text = _raw_item_value(block, "text", "")
                if isinstance(text, str) and text.strip():
                    return False
                refusal = _raw_item_value(block, "refusal", "")
                if isinstance(refusal, str) and refusal.strip():
                    return False
    return True


def _usage_dict_from_usages(usages: Iterable[Any]) -> dict[str, int]:
    """汇总本次 run 全部模型响应的规范化 token 用量（委托给 agent.core.usage）。"""
    return sum_response_usages(usages)


def _emit_terminal_error(
    usages: Sequence[Any],
    *,
    stop_reason: str,
    error_data: dict[str, Any],
) -> tuple[StreamEvent, StreamEvent]:
    """Build the ordered terminal MESSAGE_END + ERROR pair so usage is always recorded before stopping."""
    return (
        StreamEvent(
            type=StreamEventType.MESSAGE_END,
            data={
                "stop_reason": stop_reason,
                "usage": _usage_dict_from_usages(usages),
            },
        ),
        StreamEvent(
            type=StreamEventType.ERROR,
            data=error_data,
        ),
    )


async def _preferred_model_name(session_id: str | None = None) -> str:
    """The model this run's first call will try (MESSAGE_START, ledger fallback)."""
    from agent.core import llm_failover, llm_providers

    try:
        return (await llm_failover.aordered_providers(session_id))[0].model
    except Exception:  # noqa: BLE001 - a missing key surfaces from the model call itself
        return llm_providers.primary_model_name()


async def _inject_initial_steering(
    api_messages: MessageList,
    get_steering_messages: Callable[[], Any] | None,
) -> AsyncIterator[StreamEvent]:
    if get_steering_messages is None:
        return

    try:
        steering_msgs = await get_steering_messages()
        for msg in steering_msgs or []:
            content = str(msg.get("content") or "") if isinstance(msg, dict) else ""
            if not content:
                continue
            api_messages.append({"role": "user", "content": content})
            from agent.core.events import steering_received_event

            yield steering_received_event(
                message_id=str(msg.get("id") or "") if isinstance(msg, dict) else "",
                preview=content[:50],
            )
    except Exception as exc:
        log_with_context(
            logger,
            40,  # ERROR
            "Failed to retrieve steering messages for native agent run",
            error=str(exc),
            error_type=type(exc).__name__,
        )


async def _consume_boundary_steering(
    collected: list[str],
    get_steering_messages: Callable[[], Any] | None,
) -> AsyncIterator[StreamEvent]:
    """Consume steering that arrived while tools were executing (Phase 1 compatible).

    Content is buffered into ``collected`` and flushed to ``state["pending_steering"]``
    when the run ends so ``loop/engine.py`` can schedule a follow-up run with
    ``STEERING_FOLLOWUP_CONTEXT`` and ``service.py`` preserves ``unconsumed_steering``
    prefix-cache semantics.
    """
    if get_steering_messages is None:
        return
    try:
        steering_msgs = await get_steering_messages()
    except Exception as exc:
        log_with_context(
            logger,
            40,  # ERROR
            "Failed to retrieve steering messages at tool boundary",
            error=str(exc),
            error_type=type(exc).__name__,
        )
        return
    for msg in steering_msgs or []:
        content = str(msg.get("content") or "") if isinstance(msg, dict) else ""
        if not content:
            continue
        collected.append(content)
        from agent.core.events import steering_received_event

        yield steering_received_event(
            message_id=str(msg.get("id") or "") if isinstance(msg, dict) else "",
            preview=content[:50],
        )


async def run_native_streaming_agent(
    state: WritingState,
    agent_type: str,
    system_prompt: str,
    get_steering_messages: Callable[[], Any] | None = None,
    failure_breaker: ToolFailureBreaker | None = None,
    agent_directive: str = "",
    run_policy: RunExecutionPolicy | None = None,
    request_context: AgentRequestContext | None = None,
    *,
    model_client: Any | None = None,
) -> AsyncIterator[StreamEvent]:
    """Run one writing agent natively via explicit single-coroutine pull loop.

    Executes all 7 lifecycle hooks in strict order:
    - Stage 0: Run init (budget precheck, ``read_guard.begin_agent_run`` if not continuing,
      steering drain, ``build_run_input``, ``MESSAGE_START``, ``on_model_transport_start``).
    - Hook 1 (Pre-Call): ``promote_pending_reads`` -> ``begin_model_reply`` ->
      ``record_model_call`` + ``model_turns += 1`` -> ``IntraRunToolOutputTrimmer`` ->
      ephemeral soft-landing injection (always arming wall-clock landing when ``past_wrap_up``).
    - Hook 2 (In-Stream): ``FailoverStreamClient.stream_turn``, all 8 ``ProviderStreamEvent``
      variants, tool-arg progress throttling, ``leaked_tool_call`` / repetition / reasoning-loop
      early stops, safe stream close without awaiting inside ``GeneratorExit``.
    - Hook 3 (Post-Call / Pre-Tool): stage timing -> append ``output_items`` to transcript ->
      ``record_turn_usage`` -> ``handle_post_call_file_state``.
    - Hook 4 (Tool Execution): sequential ``concurrency=1`` via ``ToolExecutor`` ->
      ``TOOL_USE`` -> execute -> append ``function_call_output`` -> ``TOOL_RESULT`` ->
      ``_consume_boundary_steering``.
    - Hook 5 (Post-Tool sync stop): ``failure_breaker`` -> ``read_guard`` ->
      ``run_meter.exhausted`` -> ``file_body_pending`` + overdue -> ``wall_clock_landing_exhausted``
      -> ``max_turns``.
    - Hook 6 (Steering): flush ``mid_run_steering`` to ``state["pending_steering"]`` in ``finally``.
    - Hook 7 (Finalization & Errors): exact terminal priority, ``RunExecutionPolicy`` deferral,
      ``OUTPUT_CAPPED_KEY``, ``is_model_error`` / ``refundable`` billing contract, and cleanup.
    """
    state.setdefault("previous_output_truncations", 0)
    req_ctx = (
        request_context
        if isinstance(request_context, AgentRequestContext)
        else state.get("request_context")
        if isinstance(state.get("request_context"), AgentRequestContext)
        else AgentRequestContext(
            project_id=state.get("project_id") or None,
            user_id=state.get("user_id") or None,
            session_id=state.get("session_id"),
        )
    )
    response_length = 0
    saw_file_tag = False
    thinking_chars = 0
    tool_calls_count = 0
    mid_run_steering: list[str] = []

    if failure_breaker is None:
        shared_breaker = state.get("tool_failure_breaker")
        failure_breaker = (
            shared_breaker
            if isinstance(shared_breaker, ToolFailureBreaker)
            else ToolFailureBreaker()
        )

    shared_guard = state.get("repeat_read_guard")
    read_guard = (
        shared_guard
        if isinstance(shared_guard, RepeatReadGuard)
        else RepeatReadGuard(request_context=req_ctx)
    )
    if read_guard.request_context is None:
        read_guard.request_context = req_ctx

    shared_edit_guard = state.get("repeat_edit_guard")
    edit_guard = (
        shared_edit_guard
        if isinstance(shared_edit_guard, RepeatEditGuard)
        else RepeatEditGuard(request_context=req_ctx)
    )
    if edit_guard.request_context is None:
        edit_guard.request_context = req_ctx

    previous_items = state.get("run_items")
    continuing = isinstance(previous_items, list) and bool(previous_items)
    if not continuing:
        read_guard.begin_agent_run()

    english = is_non_zh_language(state.get("language"))
    shared_meter = state.get("run_meter")
    run_meter = shared_meter if isinstance(shared_meter, AgentRunMeter) else AgentRunMeter()
    run_started_at = time.monotonic()
    completed_items: list[Any] | None = None

    # Stage 0: Pre-run budget check (no MESSAGE_START, no agent_run counted).
    if run_meter.exhausted:
        log_with_context(
            logger,
            30,  # WARNING
            "Model call budget exhausted before agent run",
            agent_type=agent_type,
            model_calls=run_meter.model_calls,
            max_model_calls=run_meter.max_model_calls,
        )
        yield StreamEvent(
            type=StreamEventType.ERROR,
            data=model_call_limit_error().as_event_data(
                error_type=MODEL_CALL_LIMIT_ERROR_TYPE, agent_type=agent_type
            ),
        )
        return

    initial_steering: MessageList = []
    async for steering_event in _inject_initial_steering(initial_steering, get_steering_messages):
        yield steering_event
    pending_steering = _take_pending_steering(state)
    base_items: list[Any] = (
        previous_items
        if continuing and isinstance(previous_items, list)
        else list(state.get("history_items") or [])
        if isinstance(state.get("history_items"), list)
        else []
    )
    run_input = build_run_input(
        base_items,
        pending_steering=pending_steering,
        user_message=str(state.get("user_message") or ""),
        initial_steering=initial_steering,
        agent_directive=agent_directive,
    )
    transcript_items: list[dict[str, Any]] = list(run_input)

    start_model = await _preferred_model_name(req_ctx.session_id)
    yield StreamEvent(
        type=StreamEventType.MESSAGE_START,
        data={"model": start_model, "agent_type": agent_type},
    )

    attribution = agent_usage_attribution(req_ctx)
    active_model_client: Any = (
        model_client
        if model_client is not None
        else FailoverStreamClient(
            req_ctx.session_id,
            on_served=run_meter.record_served_model,
            on_served_provider=run_meter.record_served_provider,
            usage_attribution=attribution,
        )
    )
    tool_executor = ToolExecutor(
        request_context=req_ctx,
        failure_breaker=failure_breaker,
        read_guard=read_guard,
        edit_guard=edit_guard,
        run_meter=run_meter,
        english=english,
    )
    turn_budget = _TurnBudgetController(
        run_meter,
        trimmer=IntraRunToolOutputTrimmer(),
        max_turns=AGENT_TOOL_CALL_MAX_ITERATIONS,
        read_guard=read_guard,
        request_context=req_ctx,
        failure_breaker=failure_breaker,
        english=english,
    )
    model_timer = ModelCallTimer(run_meter)
    reasoning_loop_guard = ReasoningLoopGuard()

    run_outcome = state.get("run_outcome")
    mark_attempted = getattr(run_outcome, "mark_provider_attempted", None)

    def _transport_scope() -> Any:
        if callable(mark_attempted):
            return on_model_transport_start(mark_attempted)
        return contextlib.nullcontext()

    repetition_stopped = False
    leaked_tool_call_stopped = False
    max_turns_exhausted = False
    turn_usages: list[Any] = []
    last_turn_output_items: list[dict[str, Any]] | None = None
    last_turn_usage: Any = None
    last_turn_output_capped = False
    last_turn_stop_basis = ""
    timing_outcome: TimingOutcome = "completed"

    try:
        while True:
            # ---------------- Hook 1: Pre-Call ----------------
            try:
                req_ctx.promote_pending_reads()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"Read snapshot promotion before model call failed: {exc}")
            try:
                req_ctx.begin_model_reply()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"Reply counter advance before model call failed: {exc}")

            call_items = turn_budget.prepare_call(
                transcript_items,
                instructions_chars=len(system_prompt),
            )
            turn_input = ModelTurnInput(
                system_prompt=system_prompt,
                items=call_items,
                temperature=1.0,
                top_p=0.95,
                max_output_tokens=AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS,
                reasoning_effort=agent_runtime.AGENT_REASONING_EFFORT,
                session_id=req_ctx.session_id,
            )
            model_timer.start()

            # ---------------- Hook 2: In-Stream ----------------
            call_text: list[str] = []
            call_text_length = 0
            repetition_checked_at = 0
            call_head_checked = False
            reasoning_loop_guard.reset()
            call_reasoning_length = 0
            active_tool_arg_streams: dict[str, _ToolArgStreamState] = {}
            last_tool_arg_stream_key: str | None = None
            turn_done: ResponseDone | None = None

            turn_stream = active_model_client.stream_turn(turn_input)
            turn_aiter = turn_stream.__aiter__()
            exiting_via_generator_exit = False
            try:
                while True:
                    try:
                        # Scoped per __anext__ so ContextVar is never held across a yield.
                        with _transport_scope():
                            event = await turn_aiter.__anext__()
                    except StopAsyncIteration:
                        break

                    if isinstance(event, ResponseStarted):
                        call_text = []
                        call_text_length = 0
                        repetition_checked_at = 0
                        call_head_checked = False
                        reasoning_loop_guard.reset()
                        call_reasoning_length = 0
                        active_tool_arg_streams.clear()
                        last_tool_arg_stream_key = None
                    elif isinstance(event, TextDelta):
                        text = event.delta
                        if text:
                            response_length += len(text)
                            yield StreamEvent(type=StreamEventType.TEXT, data={"text": text})
                            call_text.append(text)
                            call_text_length += len(text)
                            if (
                                not saw_file_tag
                                and FILE_START_PATTERN.search("".join(call_text[-4:])) is not None
                            ):
                                saw_file_tag = True
                            if not call_head_checked and req_ctx.overdue_file_bodies():
                                joined_head = "".join(call_text)
                                if FILE_START_PATTERN.search(joined_head) is not None:
                                    call_head_checked = True
                                elif starts_with_leaked_tool_call_marker(joined_head):
                                    log_with_context(
                                        logger,
                                        30,  # WARNING
                                        "Model emitted leaked tool_call protocol while awaiting <file> body; stopping run early",
                                        agent_type=agent_type,
                                        call_text_length=call_text_length,
                                    )
                                    leaked_tool_call_stopped = True
                                    break
                                elif not could_be_leaked_tool_call_prefix(joined_head):
                                    call_head_checked = True
                            if call_text_length - repetition_checked_at >= _REPETITION_CHECK_EVERY_CHARS:
                                repetition_checked_at = call_text_length
                                if find_repetition_start("".join(call_text)) is not None:
                                    log_with_context(
                                        logger,
                                        30,  # WARNING
                                        "Model output repeats a long passage; stopping agent run",
                                        source="output_text",
                                        agent_type=agent_type,
                                        call_text_length=call_text_length,
                                    )
                                    repetition_stopped = True
                                    break
                    elif isinstance(event, RefusalDelta):
                        # Refusal deltas count as answered in FailoverStreamClient and are
                        # preserved in ResponseDone.output_items; no UI text event emitted.
                        continue
                    elif isinstance(event, ReasoningDelta):
                        thinking = event.delta
                        if thinking:
                            thinking_chars += len(thinking)
                            call_reasoning_length += len(thinking)
                            yield StreamEvent(
                                type=StreamEventType.THINKING, data={"thinking": thinking}
                            )
                            reasoning_trip = reasoning_loop_guard.feed(thinking)
                            if reasoning_trip is not None:
                                log_with_context(
                                    logger,
                                    30,  # WARNING
                                    "Model reasoning entered a repetition loop; stopping agent run",
                                    source="reasoning",
                                    agent_type=agent_type,
                                    run_on=reasoning_trip.run_on,
                                    window=reasoning_trip.window,
                                    distinct_units=len(reasoning_trip.units),
                                    sample_units=reasoning_trip.units[:4],
                                    call_reasoning_length=call_reasoning_length,
                                )
                                repetition_stopped = True
                                break
                    elif isinstance(event, ToolCallStart):
                        tool_name = event.name or ""
                        if event.item_id:
                            stream_key = event.item_id
                        elif event.output_index is not None:
                            stream_key = f"idx:{event.output_index}"
                        else:
                            stream_key = event.call_id or f"seq:{len(active_tool_arg_streams)}"
                        active_tool_arg_streams[stream_key] = _ToolArgStreamState(
                            tool_name=tool_name,
                            last_emit_at=time.monotonic(),
                        )
                        last_tool_arg_stream_key = stream_key
                        yield StreamEvent(
                            type=StreamEventType.THINKING,
                            data={
                                "message": _tool_preparing_message(tool_name, english=english),
                                "step": TOOL_PREPARING_STEP,
                                "tool_name": tool_name,
                            },
                        )
                    elif isinstance(event, ToolCallArgsDelta):
                        arg_delta = event.delta
                        if arg_delta:
                            tracker = (
                                active_tool_arg_streams.get(event.item_id)
                                if event.item_id
                                else None
                            )
                            if tracker is None and event.output_index is not None:
                                tracker = active_tool_arg_streams.get(f"idx:{event.output_index}")
                            if (
                                tracker is None
                                and not event.item_id
                                and event.output_index is None
                                and last_tool_arg_stream_key is not None
                            ):
                                tracker = active_tool_arg_streams.get(last_tool_arg_stream_key)
                            if tracker is not None:
                                tracker.total_bytes += len(arg_delta.encode("utf-8"))
                                tracker.total_chars += len(arg_delta)
                                bytes_since_emit = tracker.total_bytes - tracker.last_emit_bytes
                                now = time.monotonic()
                                tracks_progress = (
                                    tracker.tool_name in _TOOL_ARG_PROGRESS_LABELS_ZH
                                    or tracker.total_bytes >= TOOL_ARG_PROGRESS_BYTES
                                )
                                if tracks_progress and (
                                    bytes_since_emit >= TOOL_ARG_PROGRESS_BYTES
                                    or (
                                        bytes_since_emit > 0
                                        and now - tracker.last_emit_at >= TOOL_ARG_PROGRESS_INTERVAL_S
                                    )
                                ):
                                    tracker.last_emit_bytes = tracker.total_bytes
                                    tracker.last_emit_at = now
                                    yield StreamEvent(
                                        type=StreamEventType.THINKING,
                                        data={
                                            "message": _tool_arg_progress_message(
                                                tracker.tool_name,
                                                tracker.total_chars,
                                                english=english,
                                            ),
                                            "step": TOOL_PREPARING_STEP,
                                            "tool_name": tracker.tool_name,
                                        },
                                    )
                    elif isinstance(event, ToolCallDone):
                        done_keys: list[str] = []
                        for candidate in (event.item_id, event.call_id):
                            if candidate and candidate not in done_keys:
                                done_keys.append(candidate)
                        if event.output_index is not None:
                            done_keys.append(f"idx:{event.output_index}")
                        for key in done_keys:
                            if (
                                active_tool_arg_streams.pop(key, None) is not None
                                and last_tool_arg_stream_key == key
                            ):
                                last_tool_arg_stream_key = None
                    elif isinstance(event, ResponseDone):
                        turn_done = event
            except GeneratorExit:
                exiting_via_generator_exit = True
                raise
            finally:
                aclose = getattr(turn_aiter, "aclose", None)
                if callable(aclose):
                    if exiting_via_generator_exit:
                        schedule_stream_teardown(turn_aiter)
                    else:
                        try:
                            res = aclose()
                            if inspect.isawaitable(res):
                                await asyncio.wait_for(res, timeout=STREAM_TEARDOWN_TIMEOUT_S)
                        except TimeoutError:
                            schedule_stream_teardown(turn_aiter)
                        except Exception:  # noqa: BLE001
                            pass

            if repetition_stopped or leaked_tool_call_stopped:
                model_timer.finish("interrupted")
                break

            # ---------------- Hook 3: Post-Call / Pre-Tool ----------------
            model_timer.finish("completed")
            output_items: list[dict[str, Any]] = (
                list(turn_done.output_items) if turn_done is not None else []
            )
            turn_usage = turn_done.usage if turn_done is not None else None
            turn_usages.append(turn_usage)
            last_turn_output_items = output_items
            last_turn_usage = turn_usage
            last_turn_output_capped = (
                turn_done.output_capped
                if turn_done is not None
                else bool(getattr(active_model_client, "last_response_output_capped", False))
            )
            last_turn_stop_basis = (
                turn_done.stop_basis
                if turn_done is not None
                else str(getattr(active_model_client, "last_response_stop_basis", "") or "")
            )
            transcript_items.extend(output_items)

            served_model = getattr(active_model_client, "served_model", None)
            model_for_usage = (
                served_model if isinstance(served_model, str) and served_model else start_model
            )
            take_timing = getattr(active_model_client, "take_call_timing", None)
            call_timing = take_timing() if callable(take_timing) else None
            take_thinking = getattr(active_model_client, "take_thinking_before_answer", None)
            thinking_info = take_thinking() if callable(take_thinking) else None
            served_key_slot = getattr(active_model_client, "served_key_slot", None)
            record_turn_usage(
                attribution,
                model=model_for_usage,
                usage=turn_usage,
                timing=call_timing,
                run_meter=run_meter,
                thinking_before_answer=thinking_info,
                key_slot=served_key_slot if isinstance(served_key_slot, str) else None,
            )
            handle_post_call_file_state(req_ctx, output_items)

            # ---------------- Hook 4: Tool Execution (concurrency=1) ----------------
            function_calls = [
                item
                for item in output_items
                if isinstance(item, dict) and item.get("type") == "function_call"
            ]
            if not function_calls:
                break

            batch_outputs: list[str] = []
            for fc in function_calls:
                tool_name = str(fc.get("name") or "")
                call_id = str(fc.get("call_id") or "")
                raw_arguments = fc.get("arguments")
                raw_args_str = (
                    raw_arguments
                    if isinstance(raw_arguments, str)
                    else ("" if raw_arguments is None else str(raw_arguments))
                )
                parsed_args, parse_error_text = parse_tool_arguments(
                    raw_args_str, tool_name=tool_name
                )
                tool_input = parsed_args if parsed_args is not None else {}
                tool_calls_count += 1
                yield StreamEvent(
                    type=StreamEventType.TOOL_USE,
                    data={
                        "id": call_id,
                        "name": tool_name,
                        "status": "complete",
                        "input": tool_input,
                    },
                )
                output_text = await tool_executor.execute(
                    tool_name,
                    raw_args_str,
                    tool_call_id=call_id or None,
                    parsed_args=parsed_args,
                    parse_error_text=parse_error_text,
                )
                transcript_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": output_text,
                    }
                )
                batch_outputs.append(output_text)
                yield StreamEvent(
                    type=StreamEventType.TOOL_RESULT,
                    data={
                        "tool_use_id": call_id,
                        "name": tool_name,
                        "result": mcp_text_result(output_text),
                    },
                )
                async for steering_event in _consume_boundary_steering(
                    mid_run_steering, get_steering_messages
                ):
                    yield steering_event

            # ---------------- Hook 5: Post-Tool Sync Stop Check ----------------
            if failure_breaker.trip is not None or failure_breaker.soft_stop is not None:
                break
            if read_guard.trip is not None:
                break
            if run_meter.exhausted:
                run_meter.budget_stopped = True
                break
            if (
                any(_is_file_body_pending_output(out) for out in batch_outputs)
                and req_ctx.overdue_file_bodies()
            ):
                break
            if run_meter.wall_clock_landing_exhausted:
                break
            if turn_budget.calls >= AGENT_TOOL_CALL_MAX_ITERATIONS:
                max_turns_exhausted = True
                break

        # ---------------- Hook 7: Finalization ----------------
        if repetition_stopped:
            for event in _emit_terminal_error(
                turn_usages,
                stop_reason=REPETITION_LOOP_STOP_REASON,
                error_data=repetition_loop_error().as_event_data(
                    reason=REPETITION_LOOP_STOP_REASON, agent_type=agent_type
                ),
            ):
                yield event
            return

        if leaked_tool_call_stopped:
            usage = _usage_dict_from_usages(turn_usages)
            yield StreamEvent(
                type=StreamEventType.MESSAGE_END,
                data={"stop_reason": LEAKED_TOOL_CALL_STOP_REASON, "usage": usage},
            )
            log_with_context(
                logger,
                20,  # INFO
                "Native agent streaming run stopped early on leaked tool_call protocol",
                agent_type=agent_type,
                model=(run_meter.last_served_model if run_meter is not None else None) or start_model,
                tool_calls=tool_calls_count,
                response_length=response_length,
                model_turns=len(turn_usages),
                stop_reason=LEAKED_TOOL_CALL_STOP_REASON,
                duration_ms=round((time.monotonic() - run_started_at) * 1000, 1),
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                cache_read_tokens=usage.get("cache_read_tokens", 0),
                continued_previous_run=continuing,
            )
            completed_items = _sanitized_early_stop_items(transcript_items) or list(run_input)
            return

        failure_trip = failure_breaker.trip
        if failure_trip is not None:
            log_with_context(
                logger,
                30,  # WARNING
                "Tool failure circuit breaker opened; stopping agent run",
                agent_type=agent_type,
                trip_reason=failure_trip.reason,
                tool_name=failure_trip.tool_name,
                failures=failure_trip.failures,
                total_failures=failure_breaker.total_failures,
                last_error=failure_trip.last_error,
            )
            for event in _emit_terminal_error(
                turn_usages,
                stop_reason=TOOL_FAILURE_STOP_REASON,
                error_data=failure_trip.as_event_data(agent_type),
            ):
                yield event
            return

        soft_stop = failure_breaker.consume_soft_stop()
        if soft_stop is not None:
            # 辅助工具（update_project 字段超限）在软跳过后仍被固执重试：
            # 不发致命 ERROR，避免抹掉已保存章节或留空助手回复；按结构化写入事实补一句确定性收尾后正常 end_turn。
            log_with_context(
                logger,
                30,  # WARNING
                "Soft-stopping agent run after repeated update_project field overflow",
                agent_type=agent_type,
                soft_stop_reason=soft_stop.reason,
                tool_name=soft_stop.tool_name,
                failures=soft_stop.failures,
                total_failures=failure_breaker.total_failures,
                last_error=soft_stop.last_error,
            )
            if run_policy is not None:
                run_policy.soft_stopped_by_breaker = True
            if not req_ctx.has_pending_empty_file():
                wrap_up = _soft_stop_wrap_up_text(
                    read_guard,
                    req_ctx,
                    english=english,
                    has_prior_chat_text=response_length > 0 and not saw_file_tag,
                )
                response_length += len(wrap_up)
                yield StreamEvent(type=StreamEventType.TEXT, data={"text": wrap_up})
            usage = _usage_dict_from_usages(turn_usages)
            yield StreamEvent(
                type=StreamEventType.MESSAGE_END,
                data={"stop_reason": "end_turn", "usage": usage},
            )
            return

        no_progress_trip = read_guard.trip
        if no_progress_trip is not None:
            log_with_context(
                logger,
                30,  # WARNING
                "Repeated reads without progress; stopping agent run",
                agent_type=agent_type,
                blocked_reads=read_guard.blocked_reads,
                duplicate_reads=read_guard.duplicate_reads,
                files_read=len(read_guard.files_read),
                files_written=len(read_guard.files_written),
                write_succeeded=read_guard.write_succeeded,
                model_turns=turn_budget.calls,
            )
            for event in _emit_terminal_error(
                turn_usages,
                stop_reason=NO_PROGRESS_STOP,
                error_data=no_progress_trip.as_event_data(agent_type),
            ):
                yield event
            return

        if run_meter.budget_stopped:
            log_with_context(
                logger,
                30,  # WARNING
                "Model call budget exhausted; stopping agent run",
                agent_type=agent_type,
                model_calls=run_meter.model_calls,
                max_model_calls=run_meter.max_model_calls,
            )
            for event in _emit_terminal_error(
                turn_usages,
                stop_reason=MODEL_CALL_BUDGET_STOP_REASON,
                error_data=model_call_limit_error().as_event_data(
                    error_type=MODEL_CALL_LIMIT_ERROR_TYPE, agent_type=agent_type
                ),
            ):
                yield event
            return

        last_output_tokens = _usage_output_tokens(last_turn_usage)
        model_capped = last_turn_output_capped or bool(
            getattr(active_model_client, "last_response_output_capped", False)
        )
        if model_capped:
            output_at_cap = True
            stop_basis = (
                last_turn_stop_basis
                or str(getattr(active_model_client, "last_response_stop_basis", "") or "")
                or "response_incomplete_max_output_tokens"
            )
        elif last_turn_stop_basis == "completed":
            output_at_cap = False
            stop_basis = "completed"
        else:
            output_at_cap = (
                AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS > 0
                and last_output_tokens >= AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS * OUTPUT_CAP_RATIO
            )
            stop_basis = "usage_output_tokens_at_cap" if output_at_cap else "completed"

        if (
            not max_turns_exhausted
            and output_at_cap
            and _response_is_thinking_only(last_turn_output_items)
        ):
            log_with_context(
                logger,
                30,  # WARNING
                "Agent run hit the output cap with thinking only; ending as truncated",
                agent_type=agent_type,
                output_tokens=last_output_tokens,
                max_output_tokens=AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS,
                thinking_chars=thinking_chars,
                stop_basis=stop_basis,
                model_turns=len(turn_usages),
            )
            truncation_count = state["previous_output_truncations"] + 1
            for event in _emit_terminal_error(
                turn_usages,
                stop_reason=OUTPUT_TRUNCATED_STOP_REASON,
                error_data=output_truncated_error(repeated=truncation_count > 1).as_event_data(
                    agent_type=agent_type, output_truncation_count=truncation_count
                ),
            ):
                yield event
            return

        model_turns = turn_budget.calls
        landed = turn_budget.landing_injected
        turns_exhausted = max_turns_exhausted or landed
        budget_landed = (
            not max_turns_exhausted
            and landed
            and turn_budget.landing_limit == LANDING_LIMIT_MODEL_CALL_BUDGET
        )
        time_landed = (
            not max_turns_exhausted
            and landed
            and turn_budget.landing_limit == LANDING_LIMIT_WALL_CLOCK
        )
        exhausted_stop_reason = (
            MODEL_CALL_BUDGET_STOP_REASON
            if budget_landed
            else RUN_DEADLINE_STOP_REASON
            if time_landed
            else MAX_TURNS_STOP_REASON
        )
        defer_wall_clock = (
            time_landed
            and run_policy is not None
            and run_policy.defer_wall_clock_soft_landing
        )
        if turns_exhausted:
            if time_landed:
                exhausted_log = "Agent run soft-landed near the wall-clock limit"
                limit_fields: dict[str, Any] = {
                    "elapsed_s": round(run_meter.elapsed_s(), 1),
                    "server_draining": is_draining(),
                }
            elif budget_landed:
                exhausted_log = "Agent run soft-landed at the request model-call budget"
                limit_fields = {}
            else:
                exhausted_log = "Agent run reached the tool-call turn cap"
                limit_fields = {}
            log_with_context(
                logger,
                30,  # WARNING
                exhausted_log,
                agent_type=agent_type,
                model_turns=model_turns,
                max_turns=AGENT_TOOL_CALL_MAX_ITERATIONS,
                hard_exhausted=max_turns_exhausted,
                soft_landed=bool(turn_budget.landing_injected),
                landing_limit=turn_budget.landing_limit,
                model_calls=run_meter.model_calls,
                max_model_calls=run_meter.max_model_calls,
                duplicate_reads=read_guard.duplicate_reads,
                blocked_reads=read_guard.blocked_reads,
                **limit_fields,
            )
            if time_landed:
                exhausted_data: dict[str, Any] = {
                    "layer": "tool_call",
                    "iterations_used": run_meter.model_calls,
                    "max_iterations": run_meter.max_model_calls,
                    "reason": (
                        "This round nearly ran out of time, so the AI wrapped up with a progress summary. "
                        'The task may not be finished; reply "continue" to pick it up.'
                        if english
                        else "这一轮的时间快用完了，AI 先写下了阶段总结。"
                        "任务可能还没做完，回复「继续」就能接着做。"
                    ),
                }
            elif budget_landed:
                exhausted_data = {
                    "layer": "tool_call",
                    "iterations_used": run_meter.model_calls,
                    "max_iterations": run_meter.max_model_calls,
                    "reason": (
                        f"This round approached its model-call limit ({run_meter.max_model_calls}), "
                        'so the AI wrapped up with a progress summary. Reply "continue" to finish the rest.'
                        if english
                        else f"这一轮的模型调用次数快到上限（{run_meter.max_model_calls} 次），"
                        "AI 先写下了阶段总结。任务可能还没做完，回复「继续」就能接着做。"
                    ),
                }
            else:
                exhausted_data = {
                    "layer": "tool_call",
                    "iterations_used": model_turns or AGENT_TOOL_CALL_MAX_ITERATIONS,
                    "max_iterations": AGENT_TOOL_CALL_MAX_ITERATIONS,
                    "reason": (
                        f"This round reached the tool-call turn limit ({AGENT_TOOL_CALL_MAX_ITERATIONS}). "
                        'The task may not be finished; reply "continue" to let the AI finish the rest.'
                        if english
                        else f"这一轮的工具调用轮数已达上限（{AGENT_TOOL_CALL_MAX_ITERATIONS} 轮）。"
                        "当前任务可能未完全完成，您可以回复「继续」让 AI 接着完成剩余工作。"
                    ),
                }
            exhausted_data["limit"] = (
                LANDING_LIMIT_WALL_CLOCK
                if time_landed
                else LANDING_LIMIT_MODEL_CALL_BUDGET
                if budget_landed
                else "max_turns"
            )
            if defer_wall_clock:
                assert run_policy is not None
                run_policy.deferred_wall_clock_exhausted = exhausted_data
            else:
                yield StreamEvent(type=StreamEventType.ITERATION_EXHAUSTED, data=exhausted_data)

        usage = _usage_dict_from_usages(turn_usages)
        run_stop_reason = (
            "end_turn"
            if (not turns_exhausted or defer_wall_clock)
            else exhausted_stop_reason
        )
        message_end: dict[str, Any] = {"stop_reason": run_stop_reason, "usage": usage}
        if (not turns_exhausted or time_landed) and output_at_cap:
            message_end[OUTPUT_CAPPED_KEY] = True
            log_with_context(
                logger,
                30,  # WARNING
                "Agent run hit the output cap after writing output",
                agent_type=agent_type,
                output_tokens=last_output_tokens,
                max_output_tokens=AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS,
                stop_basis=stop_basis,
            )
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data=message_end)

        log_with_context(
            logger,
            20,  # INFO
            "Native agent streaming run completed",
            agent_type=agent_type,
            model=(run_meter.last_served_model if run_meter is not None else None) or start_model,
            tool_calls=tool_calls_count,
            response_length=response_length,
            model_turns=len(turn_usages),
            stop_reason=run_stop_reason,
            duplicate_reads=read_guard.duplicate_reads,
            blocked_reads=read_guard.blocked_reads,
            blocked_edits=edit_guard.blocked_edits,
            guarded_self_reads=edit_guard.guarded_self_reads,
            duration_ms=round((time.monotonic() - run_started_at) * 1000, 1),
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cache_read_tokens=usage.get("cache_read_tokens", 0),
            continued_previous_run=continuing,
            system_prompt_sha256=short_sha256(system_prompt_sha256(system_prompt)),
            tools_sha256=short_sha256(tools_schema_sha256()),
        )
        if not max_turns_exhausted:
            completed_items = list(transcript_items) if transcript_items else list(run_input)

    except (asyncio.CancelledError, GeneratorExit):
        timing_outcome = "interrupted"
        raise
    except Exception as exc:
        timing_outcome = "error"
        model_error = getattr(active_model_client, "unrecovered_provider_error", None)
        is_model_error = model_error is not None and (
            exc is model_error or exc.__cause__ is model_error
        )
        error_info = classify_stream_exception(exc)
        run_outcome = state.get("run_outcome")
        provider_attempted = bool(getattr(run_outcome, "provider_attempted", False))
        error_info = dataclasses.replace(
            error_info,
            refundable=is_model_error or not provider_attempted,
        )
        log_stream_exception(
            logger,
            "Native agent streaming run failed",
            exc,
            error_info,
            agent_type=agent_type,
            model=(run_meter.last_served_model if run_meter is not None else None) or start_model,
            duration_ms=round((time.monotonic() - run_started_at) * 1000, 1),
        )
        yield StreamEvent(
            type=StreamEventType.ERROR,
            data=error_info.as_event_data(
                error_type=type(exc).__name__,
                **({"error_source": "model"} if is_model_error else {}),
            ),
        )
    finally:
        # A call lacking ResponseDone is unfinished, even if the consumer ended normally.
        model_timer.finish("error" if timing_outcome == "error" else "interrupted")
        run_meter.record_agent_run(
            (time.monotonic() - run_started_at) * 1000,
            agent_type=agent_type,
            outcome=timing_outcome,
        )
        if completed_items:
            state["run_items"] = completed_items
        else:
            state.pop("run_items", None)
        if mid_run_steering:
            # 工具边界消费的 steering 记入待消费列表，供同轮下一次 run 注入，
            # 同时告知 service 本轮存在未消费插话（跳过 wire_prefix_cache）。
            append_pending_steering(state, mid_run_steering)


__all__ = [
    "LANDING_LIMIT_MAX_TURNS",
    "LANDING_LIMIT_MODEL_CALL_BUDGET",
    "LANDING_LIMIT_WALL_CLOCK",
    "LOOP_SOFT_LANDING_PROMPT",
    "LOOP_SOFT_LANDING_PROMPT_EN",
    "LOOP_TIME_LANDING_PROMPT",
    "LOOP_TIME_LANDING_PROMPT_EN",
    "MAX_TURNS_STOP_REASON",
    "MODEL_CALL_BUDGET_STOP_REASON",
    "NO_PROGRESS_STOP",
    "OUTPUT_CAPPED_KEY",
    "OUTPUT_CAP_RATIO",
    "OUTPUT_TRUNCATED_STOP_REASON",
    "RUN_DEADLINE_STOP_REASON",
    "RunExecutionPolicy",
    "SOFT_LANDING_TURNS",
    "TOOL_ARG_PROGRESS_BYTES",
    "TOOL_ARG_PROGRESS_INTERVAL_S",
    "TOOL_FAILURE_STOP_REASON",
    "TOOL_PREPARING_STEP",
    "append_pending_steering",
    "build_run_input",
    "extract_text_from_message_content",
    "normalize_messages_for_agent",
    "run_native_streaming_agent",
]
