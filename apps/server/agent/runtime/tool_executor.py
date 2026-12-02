"""Sequential project tool executor (concurrency=1) with 5-layer sync guard pipeline.

Ports all ZenStory domain guards from the legacy SDK adapter directly onto
``AgentRequestContext`` without any ``openai-agents`` or ``RunContextWrapper``
dependency.

Zero external agent-SDK imports.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Collection, Mapping
from contextlib import nullcontext
from typing import Any

from agent.core.run_meter import AgentRunMeter
from agent.runtime.guards.events import (
    extract_tool_result_text,
    parse_json_object,
    tool_error_text,
)
from agent.runtime.guards.repeat_edit_guard import RepeatEditGuard
from agent.runtime.guards.repeat_read_guard import RepeatReadGuard
from agent.runtime.guards.tool_failure_breaker import (
    ToolFailureBreaker,
    _parse_error_payload,
)
from agent.tools.registry import TOOL_FUNCTIONS, get_exposed_tools
from agent.tools.tool_context import AgentRequestContext
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

# 两次回复协议：上一次回复建好的文件，这一次回复必须先以 <file> 开头写正文。
# 只读/元数据工具与不占用 <file> 槽位的 create_file（folder / empty=True / source_text）以及
# 针对同一待写目标的重复 write_chapter / create_file 允许有限次数继续执行（附带简洁提醒或走工具既有幂等吸收，
# 不触发 file_body_pending / runner 提前结束；上限 _MAX_OVERDUE_NON_CONFLICTING_CALLS=2，第 3 次起硬挡回）；
# 真正冲突的写操作（edit_file / delete_file[除精确取消] / rename_file / 另一章 write_chapter /
# 新的待写 create_file / batch_replace_files）照旧以 file_body_pending 硬挡回。
_OVERDUE_NON_CONFLICTING_TOOLS: frozenset[str] = frozenset({
    "query_files",
    "read_files",
    "search_files",
    "update_project",
    "load_skill",
    "read_skill_resource",
})
_MAX_OVERDUE_NON_CONFLICTING_CALLS = 2
_MAX_ABSORBED_PENDING_WRITER_REPEATS = 1

WALL_CLOCK_WRAP_UP_ERROR_TYPE = "wall_clock_wrap_up"
_WALL_CLOCK_WRAP_UP_USER_MESSAGE = "本轮已进入收尾阶段，这一步留到下一轮继续。"


def _normalize_tool_result_text(result: Any) -> str:
    """Return the text sent back to the model for a project tool result."""
    text = extract_tool_result_text(result)
    if text:
        return text

    if isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    return str(result)


def parse_tool_arguments(
    raw_arguments: str, *, tool_name: str
) -> tuple[dict[str, Any] | None, str | None]:
    """Parse tool arguments JSON once with ``json_repair`` fallback."""
    parsed, parse_error, parse_metadata = parse_json_object(raw_arguments, tool_name=tool_name)
    if parse_error is None:
        if parse_metadata.get("strategy") == "json_repair":
            log_with_context(
                logger,
                20,  # INFO
                "Native runtime tool input JSON repaired",
                tool_name=tool_name,
                repair_actions=parse_metadata.get("repair_actions"),
            )
        return parsed, None

    log_with_context(
        logger,
        30,  # WARNING
        "Invalid native runtime tool input JSON",
        tool_name=tool_name,
        error=parse_error,
        repair_strategy=parse_metadata.get("strategy"),
        repair_error=parse_metadata.get("repair_error"),
    )
    return None, tool_error_text(
        "Invalid tool input JSON",
        error_type="invalid_tool_input_json",
        tool_name=tool_name,
    )


_parse_tool_arguments = parse_tool_arguments


def _parse_json_dict(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _is_partial_result(text: str, *, parsed_output: dict[str, Any] | None = None) -> bool:
    """status=partial: some edits applied, others failed (edit_file with continue_on_error)."""
    if parsed_output is not None:
        return parsed_output.get("status") == "partial"
    if '"partial"' not in text:
        return False
    payload = _parse_json_dict(text)
    return payload is not None and payload.get("status") == "partial"


def _is_rolled_back_edit_batch(tool_name: str, args: dict[str, Any]) -> bool:
    """Return True when a multi-edit call failed with effective continue_on_error=False."""
    if tool_name == "edit_file":
        try:
            from agent.tools.tool_inputs import EditFileInput

            validated = EditFileInput.model_validate(args)
            return len(validated.edits) > 1 and not validated.continue_on_error
        except Exception:  # noqa: BLE001
            pass
    raw_edits = args.get("edits") if isinstance(args.get("edits"), list) else args.get("operations")
    if not isinstance(raw_edits, list) or len(raw_edits) <= 1:
        return False
    from agent.constants import coerce_bool

    raw_continue = args.get("continue_on_error")
    if raw_continue is None:
        return tool_name != "edit_file"
    return not coerce_bool(raw_continue, default=False)


def _record_pending_empty_file_type(
    request_context: AgentRequestContext,
    tool_name: str,
    text: str,
    args: dict[str, Any],
    *,
    parsed_output: dict[str, Any] | None = None,
) -> None:
    """Stamp file_type onto a newly bound pending empty-file entry from create_file / write_chapter output."""
    if tool_name not in {"create_file", "write_chapter"} or not request_context.has_pending_empty_file():
        return
    payload = parsed_output if parsed_output is not None else _parse_json_dict(text)
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return
    data = payload.get("data")
    if not isinstance(data, dict):
        return
    file_id = str(data.get("id") or "").strip()
    if not file_id:
        return
    raw_type = data.get("file_type")
    if not isinstance(raw_type, str) or not raw_type.strip():
        raw_type = args.get("file_type")
    file_type = (
        raw_type.strip().lower()
        if isinstance(raw_type, str) and raw_type.strip()
        else ("draft" if tool_name == "write_chapter" else "")
    )
    if file_type:
        request_context.set_pending_empty_file_type(file_id, file_type)


def _record_business_failure(
    run_meter: AgentRunMeter,
    tool_name: str,
    args: dict[str, Any],
    text: str,
    *,
    parsed_output: dict[str, Any] | None = None,
) -> None:
    """Count an executed tool's status=error / partial result in the run summary (never affects the result)."""
    try:
        if parsed_output is not None:
            status = parsed_output.get("status")
            if status == "error":
                run_meter.record_tool_failure(
                    tool_name,
                    parsed_output.get("error_type"),
                    rolled_back_batch=_is_rolled_back_edit_batch(tool_name, args),
                )
            elif status == "partial":
                run_meter.record_tool_failure(tool_name, "partial", rolled_back_batch=False)
            return
        if '"error"' not in text and '"partial"' not in text:
            return
        payload = _parse_error_payload(text)
        if payload is not None:
            run_meter.record_tool_failure(
                tool_name,
                payload.get("error_type"),
                rolled_back_batch=_is_rolled_back_edit_batch(tool_name, args),
            )
        elif _is_partial_result(text):
            run_meter.record_tool_failure(tool_name, "partial", rolled_back_batch=False)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Tool failure count for the run summary failed: {type(exc).__name__}")


def _call_tool_handler(
    tool_func: Any,
    args: dict[str, Any],
    *,
    request_context: AgentRequestContext | None = None,
    tool_call_id: str | None = None,
) -> Any:
    """Invoke a registered tool handler, forwarding typed context kwargs when accepted."""
    try:
        params = inspect.signature(tool_func).parameters
    except (TypeError, ValueError):
        params = {}
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if request_context is not None and (has_var_kw or "request_context" in params):
        kwargs["request_context"] = request_context
    if tool_call_id is not None and (has_var_kw or "tool_call_id" in params):
        kwargs["tool_call_id"] = tool_call_id
    return tool_func(args, **kwargs)


async def invoke_project_tool(
    tool_name: str,
    raw_arguments: str,
    *,
    run_meter: AgentRunMeter | None = None,
    tool_call_id: str | None = None,
    request_context: AgentRequestContext | None = None,
    parsed_args: dict[str, Any] | None = None,
    tool_functions: Mapping[str, Any] | None = None,
) -> str:
    """Invoke a registered ZenStory project tool with timing, scope, and failure accounting."""
    if parsed_args is None:
        parsed_args, parse_error_text = parse_tool_arguments(raw_arguments, tool_name=tool_name)
        if parse_error_text is not None:
            return parse_error_text

    functions = TOOL_FUNCTIONS if tool_functions is None else tool_functions
    tool_func = functions.get(tool_name)
    if tool_func is None:
        return tool_error_text(
            f"Unknown tool: {tool_name}",
            error_type="tool_not_found",
            tool_name=tool_name,
        )

    try:
        if run_meter is not None:
            run_meter.mark_first_tool_started()
        timing = run_meter.measure_stage("tool") if run_meter is not None else nullcontext()
        call_scope = (
            request_context.tool_call_scope(tool_call_id)
            if request_context is not None
            else nullcontext()
        )
        with timing, call_scope:
            result = _call_tool_handler(
                tool_func,
                parsed_args or {},
                request_context=request_context,
                tool_call_id=tool_call_id,
            )
            if inspect.isawaitable(result):
                result = await result
        text = _normalize_tool_result_text(result)
        parsed_out: dict[str, Any] | None = None
        needs_pending_type = (
            request_context is not None
            and tool_name in {"create_file", "write_chapter"}
            and request_context.has_pending_empty_file()
        )
        needs_failure_check = run_meter is not None and ('"error"' in text or '"partial"' in text)
        if needs_pending_type or needs_failure_check:
            parsed_out = _parse_json_dict(text)
        if needs_pending_type and request_context is not None:
            _record_pending_empty_file_type(
                request_context, tool_name, text, parsed_args or {}, parsed_output=parsed_out
            )
        if needs_failure_check and run_meter is not None:
            _record_business_failure(
                run_meter, tool_name, parsed_args or {}, text, parsed_output=parsed_out
            )
        return text
    except Exception as exc:
        log_with_context(
            logger,
            40,  # ERROR
            "Native runtime tool execution error",
            tool_name=tool_name,
            error=str(exc),
            error_type=type(exc).__name__,
        )
        return tool_error_text(str(exc), tool_name=tool_name)


def _is_non_slotted_create_file(
    raw_arguments: str, *, parsed_args: dict[str, Any] | None = None
) -> bool:
    """create_file 不占用 <file> 正文槽位（folder / empty=True / 非空 source_text）时返回 True。"""
    from agent.constants import coerce_bool

    if parsed_args is not None:
        parsed = parsed_args
    else:
        parsed, parse_error = parse_tool_arguments(raw_arguments, tool_name="create_file")
        if parse_error is not None or not isinstance(parsed, dict):
            return False
    file_type = parsed.get("file_type")
    if isinstance(file_type, str) and file_type.strip().lower() == "folder":
        return True
    if coerce_bool(parsed.get("empty"), default=False):
        return True
    source_text = parsed.get("source_text")
    return isinstance(source_text, str) and bool(source_text.strip())


def _is_overdue_non_conflicting_tool(
    tool_name: str, raw_arguments: str, *, parsed_args: dict[str, Any] | None = None
) -> bool:
    """严格不与待写 <file> 槽位冲突的只读/元数据调用。"""
    if tool_name in _OVERDUE_NON_CONFLICTING_TOOLS:
        return True
    if tool_name == "create_file":
        return _is_non_slotted_create_file(raw_arguments, parsed_args=parsed_args)
    return False


def _match_same_target_pending_writer_repeat(
    tool_name: str,
    raw_arguments: str,
    overdue: list[dict[str, Any]],
    req_ctx: AgentRequestContext,
    *,
    parsed_args: dict[str, Any] | None = None,
) -> str | None:
    """若 write_chapter / create_file 指向已在等待正文的同一目标（且 file_type 兼容），返回其 file_id。"""
    if tool_name == "create_file":
        if parsed_args is not None:
            parsed = parsed_args
        else:
            parsed, parse_error = parse_tool_arguments(raw_arguments, tool_name="create_file")
            if parse_error is not None or not isinstance(parsed, dict):
                return None
        raw_title = parsed.get("title")
        title = raw_title.strip() if isinstance(raw_title, str) else ""
        if not title:
            return None
        raw_type = parsed.get("file_type")
        req_type = (
            raw_type.strip().lower()
            if isinstance(raw_type, str) and raw_type.strip()
            else "draft"
        )
        for entry in overdue:
            entry_id = str(entry.get("id") or "")
            if not entry_id or str(entry.get("title") or "").strip() != title:
                continue
            entry_type = str(entry.get("file_type") or "").strip().lower()
            if (
                entry_type
                and req_type != entry_type
                and not (entry_type == "script" and req_type in {"draft", "document"})
            ):
                continue
            return entry_id
        return None

    if tool_name == "write_chapter":
        from agent.tools.tool_inputs import WriteChapterInput, validate_tool_input
        from utils.title_sequence import extract_sequence_number, prefixed_chapter_heading

        if parsed_args is not None:
            parsed = parsed_args
        else:
            parsed, parse_error = parse_tool_arguments(raw_arguments, tool_name="write_chapter")
            if parse_error is not None or not isinstance(parsed, dict):
                return None
        validated, validation_error = validate_tool_input(
            WriteChapterInput, parsed, tool_name="write_chapter"
        )
        if validation_error is not None or validated is None:
            return None
        if bool(validated.empty):
            return None

        unit = "章" if validated.file_type == "draft" else "集"
        for entry in overdue:
            entry_id = str(entry.get("id") or "")
            if not entry_id:
                continue
            entry_type = str(entry.get("file_type") or "").strip().lower()
            if entry_type and entry_type != validated.file_type:
                continue
            armed = req_ctx.pending_chapter_replacement(entry_id)
            if isinstance(armed, dict):
                armed_chapter = armed.get("chapter")
                armed_type = str(armed.get("file_type") or "").strip().lower()
                if armed_chapter == validated.chapter and (not armed_type or armed_type == validated.file_type):
                    return entry_id
            entry_title = str(entry.get("title") or "").strip()
            if entry_title:
                entry_seq = extract_sequence_number(entry_title, unit=unit)
                if entry_seq is None:
                    prefixed = prefixed_chapter_heading(entry_title, unit)
                    entry_seq = prefixed[0] if prefixed is not None else None
                if entry_seq is not None and entry_seq == validated.chapter:
                    return entry_id
                if validated.title and entry_title == validated.title:
                    return entry_id
        return None

    return None


def _is_same_target_pending_writer_repeat(
    tool_name: str,
    raw_arguments: str,
    overdue: list[dict[str, Any]],
    req_ctx: AgentRequestContext,
    *,
    parsed_args: dict[str, Any] | None = None,
) -> bool:
    """判断 write_chapter / create_file 是否指向当前已在等待正文的同一个目标，交由工具层既有吸收逻辑处理。"""
    return (
        _match_same_target_pending_writer_repeat(
            tool_name, raw_arguments, overdue, req_ctx, parsed_args=parsed_args
        )
        is not None
    )


def _attach_pending_file_reminder(
    output: str, title: str, *, parsed_output: dict[str, Any] | None = None
) -> str:
    """在放行的非冲突工具结果上附带一行待写 <file> 提醒，不改变 status，不触发 runner 提前结束。"""
    payload = parsed_output if parsed_output is not None else _parse_json_dict(output)
    if not isinstance(payload, dict):
        return output
    if "pending_file_reminder" in payload:
        return output
    data = payload.get("data")
    if isinstance(data, dict) and data.get("awaiting_body") is True:
        return output
    reminded = dict(payload)
    reminded["pending_file_reminder"] = (
        f"「{title}」仍在等待正文，完成本步后请以 <file> 开头写完它的正文并用 </file> 结束。"
    )
    return json.dumps(reminded, ensure_ascii=False, separators=(",", ":"))


def _cancels_overdue_file(
    raw_arguments: str,
    overdue_ids: set[str],
    *,
    parsed_args: dict[str, Any] | None = None,
) -> str | None:
    """delete_file 的参数正好是「取消一份待写文件」（精确 id、非递归）时返回这个 id，否则 None。"""
    from agent.tools.tool_inputs import DeleteFileInput, validate_tool_input

    if parsed_args is not None:
        parsed = parsed_args
    else:
        parsed, parse_error = parse_tool_arguments(raw_arguments, tool_name="delete_file")
        if parse_error is not None or not isinstance(parsed, dict):
            return None
    validated, validation_error = validate_tool_input(DeleteFileInput, parsed, tool_name="delete_file")
    if validation_error is not None or validated is None:
        return None
    if validated.id in overdue_ids and not validated.recursive:
        return validated.id
    return None


def _deleted(output: str, *, parsed_output: dict[str, Any] | None = None) -> bool:
    payload = parsed_output if parsed_output is not None else _parse_json_dict(output)
    return isinstance(payload, dict) and payload.get("status") == "success" and payload.get("mutation_applied") is True


def file_body_pending_text(tool_name: str, title: str) -> str:
    return tool_error_text(
        f"「{title}」已经建好但还没写正文，{tool_name} 未执行。这一次回复先以 <file> 开头写完它的正文、"
        "用 </file> 结束，然后再调用其他工具；不要用 edit_file 分段补写正文。",
        error_type="file_body_pending",
        tool_name=tool_name,
    )


def wall_clock_wrap_up_text(tool_name: str) -> str:
    return tool_error_text(
        f"本轮已进入时间收尾阶段，{tool_name} 未执行。"
        "请立即停止调用任何工具，思考尽量简短，直接用文字向作者总结已完成和尚未完成的工作。",
        error_type=WALL_CLOCK_WRAP_UP_ERROR_TYPE,
        tool_name=tool_name,
        user_message=_WALL_CLOCK_WRAP_UP_USER_MESSAGE,
    )


def tool_not_found_text(tool_name: str, *, english: bool = False) -> str:
    """Build the localized structured ``tool_not_found`` error returned to the model."""
    message = (
        f"Tool `{tool_name}` is not in the currently available tool list; the call was not executed. "
        "Use only tools provided in the current tool list and do not call retired or nonexistent tool names."
        if english
        else f"工具 {tool_name} 不在当前可用的工具清单里，调用未执行。"
        "请只使用当前已提供的可用工具完成任务，不要再调用已停用或不存在的工具名。"
    )
    return tool_error_text(
        message,
        error_type="tool_not_found",
        tool_name=tool_name,
    )


def _maybe_reset_breaker_for_batch_replace(
    failure_breaker: ToolFailureBreaker,
    output: str,
    *,
    parsed_output: dict[str, Any] | None = None,
) -> None:
    """Reset consecutive failures when ``batch_replace_files`` commits cross-file writes."""
    if failure_breaker.is_open:
        return
    payload = parsed_output if parsed_output is not None else _parse_json_dict(output)
    if not isinstance(payload, dict):
        return
    status = str(payload.get("status") or "").strip().lower()
    if status not in {"success", "partial"} or payload.get("mutation_applied") is not True:
        return
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("dry_run") is True:
        return
    modified_ids = [
        str(item.get("id") or "").strip()
        for item in (data.get("files") or [])
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    ]
    if not modified_ids:
        return
    if len(modified_ids) >= 2 or any(fid != failure_breaker._last_mutated_file_id for fid in modified_ids):
        failure_breaker.consecutive_failures = 0
        failure_breaker._last_mutated_file_id = modified_ids[-1]


class ToolExecutor:
    """Sequential (concurrency=1) project tool executor with the 5-layer sync guard pipeline.

    Layers executed per call:
    - L1: ``failure_breaker.is_open`` / ``read_guard.is_open`` short-circuit.
    - Tool lookup: unknown/unexposed ``tool_name`` returns localized ``tool_not_found``
      passed through ``failure_breaker.observe`` (does not trip breaker).
    - Single JSON parse: ``parse_tool_arguments`` (skipped if caller already parsed).
    - L2: ``overdue_file_bodies`` guard (exact ``delete_file`` cancel exemption,
      bounded non-conflicting allowance, bounded same-target repeat absorption,
      otherwise ``file_body_pending``).
    - L3: ``wall_clock_wrap_up`` synchronous block when ``run_meter.wall_clock_landing_injected``.
    - L4: ``edit_guard.plan`` / ``read_guard.plan`` (and post-call ``observe``).
    - L5: ``invoke_project_tool`` inside ``run_meter.measure_stage("tool")`` +
      ``req_ctx.tool_call_scope(call_id)``, plus pending file type stamping,
      business failure counting, cancel cleanup, ``failure_breaker.observe``,
      and ``batch_replace_files`` cross-file breaker reset.
    """

    def __init__(
        self,
        *,
        request_context: AgentRequestContext | None = None,
        failure_breaker: ToolFailureBreaker | None = None,
        read_guard: RepeatReadGuard | None = None,
        edit_guard: RepeatEditGuard | None = None,
        run_meter: AgentRunMeter | None = None,
        english: bool = False,
        exposed_tool_names: Collection[str] | None = None,
        tool_functions: Mapping[str, Any] | None = None,
    ) -> None:
        self._request_context = request_context
        self._failure_breaker = failure_breaker
        self._read_guard = read_guard
        self._edit_guard = edit_guard
        self._run_meter = run_meter
        self._english = english
        self._tool_functions = tool_functions
        if exposed_tool_names is not None:
            self._allowed_tool_names: frozenset[str] = frozenset(
                str(name).strip() for name in exposed_tool_names if str(name).strip()
            )
        elif tool_functions is not None:
            self._allowed_tool_names = frozenset(tool_functions.keys())
        else:
            self._allowed_tool_names = frozenset(
                name
                for schema in get_exposed_tools()
                if (name := str(schema.get("name") or "").strip())
            )

    @property
    def allowed_tool_names(self) -> frozenset[str]:
        return self._allowed_tool_names

    async def execute(
        self,
        tool_name: str,
        raw_arguments: str,
        *,
        tool_call_id: str | None = None,
        parsed_args: dict[str, Any] | None = None,
        parse_error_text: str | None = None,
    ) -> str:
        """Execute a single tool call through all 5 synchronous guard layers."""
        req_ctx = self._request_context
        failure_breaker = self._failure_breaker
        read_guard = self._read_guard
        edit_guard = self._edit_guard
        run_meter = self._run_meter
        call_id = tool_call_id if isinstance(tool_call_id, str) and tool_call_id else None

        # L1: Short-circuit immediately once failure_breaker or read_guard has opened.
        if failure_breaker is not None and failure_breaker.is_open:
            return failure_breaker.short_circuit_text(tool_name)
        if read_guard is not None and read_guard.is_open:
            return read_guard.short_circuit_text(tool_name)

        # Tool exposure/registration check (never raises; never trips failure_breaker).
        functions = TOOL_FUNCTIONS if self._tool_functions is None else self._tool_functions
        if tool_name not in self._allowed_tool_names or tool_name not in functions:
            text = tool_not_found_text(tool_name, english=self._english)
            if failure_breaker is not None:
                text = failure_breaker.observe(tool_name, "", text)
            return text

        # Single JSON parse per tool call (reuses caller's parse result when provided).
        if parsed_args is None and parse_error_text is None:
            parsed_args, parse_error_text = parse_tool_arguments(
                raw_arguments, tool_name=tool_name
            )

        async def invoke_allowed(
            arguments: str,
            resolved_parsed_args: dict[str, Any] | None,
        ) -> str:
            if resolved_parsed_args is None and parse_error_text is not None:
                return parse_error_text
            return await invoke_project_tool(
                tool_name,
                arguments,
                run_meter=run_meter,
                tool_call_id=call_id,
                request_context=req_ctx,
                parsed_args=resolved_parsed_args,
                tool_functions=self._tool_functions,
            )

        # L2: Overdue <file> body guard.
        overdue = req_ctx.overdue_file_bodies() if req_ctx is not None else []
        cancelled_id = (
            _cancels_overdue_file(
                raw_arguments,
                {entry["id"] for entry in overdue if entry["created_here"]},
                parsed_args=parsed_args,
            )
            if overdue and tool_name == "delete_file" and parsed_args is not None
            else None
        )
        overdue_reminder_title: str | None = None
        wall_clock_wrapping = (
            run_meter is not None
            and getattr(run_meter, "wall_clock_landing_injected", False)
        )
        if cancelled_id is not None:
            overdue = []
        elif (
            overdue
            and req_ctx is not None
            and _is_overdue_non_conflicting_tool(
                tool_name, raw_arguments, parsed_args=parsed_args
            )
        ):
            if (
                parsed_args is None
                or wall_clock_wrapping
                or req_ctx.consume_overdue_non_conflicting(
                    overdue[0]["id"], max_uses=_MAX_OVERDUE_NON_CONFLICTING_CALLS
                )
            ):
                if parsed_args is not None:
                    overdue_reminder_title = overdue[0]["title"]
                overdue = []
        elif overdue and req_ctx is not None and parsed_args is not None:
            matched_repeat_id = _match_same_target_pending_writer_repeat(
                tool_name, raw_arguments, overdue, req_ctx, parsed_args=parsed_args
            )
            if matched_repeat_id is not None and (
                wall_clock_wrapping
                or req_ctx.consume_pending_writer_repeat(
                    matched_repeat_id, max_repeats=_MAX_ABSORBED_PENDING_WRITER_REPEATS
                )
            ):
                overdue_reminder_title = overdue[0]["title"]
                overdue = []

        parsed_output: dict[str, Any] | None = None
        if overdue:
            output = file_body_pending_text(tool_name, overdue[0]["title"])
            if run_meter is not None:
                run_meter.record_tool_failure(
                    tool_name, "file_body_pending", rolled_back_batch=False
                )
        elif (
            run_meter is not None
            and getattr(run_meter, "wall_clock_landing_injected", False)
            and cancelled_id is None
        ):
            # L3: Synchronous wall-clock wrap-up block.
            output = wall_clock_wrap_up_text(tool_name)
            run_meter.record_tool_failure(
                tool_name, WALL_CLOCK_WRAP_UP_ERROR_TYPE, rolled_back_batch=False
            )
        else:
            # L4 + L5: Edit guard -> Read guard -> Controlled execution -> Post-call observation.
            edit_plan = (
                edit_guard.plan(tool_name, raw_arguments, parsed_args=parsed_args)
                if edit_guard is not None
                else None
            )
            if edit_plan is not None and edit_plan.blocked_output is not None:
                output = edit_plan.blocked_output
            else:
                effective_raw = (
                    edit_plan.arguments
                    if edit_plan is not None and edit_plan.arguments is not None
                    else raw_arguments
                )
                effective_parsed = (
                    edit_plan.parsed_arguments
                    if edit_plan is not None and edit_plan.arguments is not None
                    else parsed_args
                )
                if read_guard is not None:
                    plan = read_guard.plan(
                        tool_name, effective_raw, parsed_args=effective_parsed
                    )
                    if plan.blocked_output is not None:
                        output = plan.blocked_output
                    else:
                        output = await invoke_allowed(plan.arguments, plan.parsed_arguments)
                        parsed_output = _parse_json_dict(output)
                        observed = read_guard.observe(
                            tool_name, plan, output, parsed_output=parsed_output
                        )
                        if observed != output:
                            output = observed
                            parsed_output = _parse_json_dict(output)
                else:
                    output = await invoke_allowed(effective_raw, effective_parsed)
                    parsed_output = _parse_json_dict(output)
            if edit_guard is not None and edit_plan is not None and edit_plan.blocked_output is None:
                if parsed_output is None:
                    parsed_output = _parse_json_dict(output)
                observed = edit_guard.observe(
                    tool_name, edit_plan, output, parsed_output=parsed_output
                )
                if observed != output:
                    output = observed
                    parsed_output = _parse_json_dict(output)
            if (
                overdue_reminder_title is not None
                and req_ctx is not None
                and req_ctx.overdue_file_bodies()
            ):
                if parsed_output is None:
                    parsed_output = _parse_json_dict(output)
                reminded = _attach_pending_file_reminder(
                    output, overdue_reminder_title, parsed_output=parsed_output
                )
                if reminded != output:
                    output = reminded
                    parsed_output = _parse_json_dict(output)

        if parsed_output is None:
            parsed_output = _parse_json_dict(output)
        if (
            cancelled_id is not None
            and _deleted(output, parsed_output=parsed_output)
            and req_ctx is not None
        ):
            req_ctx.clear_pending_empty_file(cancelled_id)
        if failure_breaker is not None:
            output = failure_breaker.observe(
                tool_name,
                raw_arguments,
                output,
                parsed_args=parsed_args,
                parsed_output=parsed_output,
                reply_seq=req_ctx.model_reply_seq() if req_ctx is not None else None,
            )
            if tool_name == "batch_replace_files":
                _maybe_reset_breaker_for_batch_replace(
                    failure_breaker, output, parsed_output=parsed_output
                )
        return output


__all__ = [
    "ToolExecutor",
    "WALL_CLOCK_WRAP_UP_ERROR_TYPE",
    "file_body_pending_text",
    "invoke_project_tool",
    "parse_tool_arguments",
    "tool_not_found_text",
    "wall_clock_wrap_up_text",
]
