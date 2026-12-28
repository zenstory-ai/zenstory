"""
SSE event types and definitions for streaming responses.

Defines the event structure for Server-Sent Events (SSE) used
to stream agent responses to the frontend.
"""

import json
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def _json_default(obj: Any) -> str:
    """Custom JSON serializer for SSE payloads (handles datetime objects)."""
    if isinstance(obj, datetime):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


class EventType(StrEnum):
    """Event types for SSE stream."""

    # Progress events
    THINKING = "thinking"       # AI is processing the request
    THINKING_CONTENT = "thinking_content"  # AI reasoning content chunk
    CONTEXT = "context"         # Context has been assembled

    # Content events
    CONTENT = "content"         # Generated content chunk
    CONTENT_START = "content_start"  # Content generation started
    CONTENT_END = "content_end"      # Content generation finished

    # Tool events (new)
    TOOL_CALL = "tool_call"     # AI is calling a tool
    TOOL_RESULT = "tool_result" # Tool execution result

    # File streaming events
    FILE_CREATED = "file_created"          # File created (for auto-select)
    FILE_CONTENT = "file_content"          # File content chunk (streaming)
    FILE_CONTENT_END = "file_content_end"  # File content streaming ended

    # File edit events
    FILE_EDIT_START = "file_edit_start"      # Started editing a file
    FILE_EDIT_APPLIED = "file_edit_applied"  # Single edit operation completed
    FILE_EDIT_END = "file_edit_end"          # All edits completed

    # Control events
    DONE = "done"               # Stream completed successfully
    ERROR = "error"             # Error occurred

    # Skill events
    SKILL_MATCHED = "skill_matched"  # Skill was matched and loaded

    # Agent / workflow events
    ITERATION_EXHAUSTED = "iteration_exhausted"  # Iteration limit reached
    WORKFLOW_STOPPED = "workflow_stopped"   # Workflow stopped (e.g., author stop)

    # Session lifecycle events
    SESSION_STARTED = "session_started"    # Agent session started

    # Steering events
    STEERING_RECEIVED = "steering_received"  # Steering message received

    # History compaction (single loop agent, between rounds)
    HISTORY_COMPACTED = "history_compacted"  # Earlier conversation was summarized for this round


class StreamEvent(BaseModel):
    """
    A single SSE event.

    Serialized to SSE format:
        event: {type}
        data: {json(data)}
    """

    type: EventType = Field(..., description="Event type")
    data: dict[str, Any] = Field(default_factory=dict, description="Event payload")

    def to_sse(self) -> str:
        """Convert to SSE format string with datetime handling."""
        data_json = json.dumps(self.data, ensure_ascii=False, default=_json_default)
        return f"event: {self.type.value}\ndata: {data_json}\n\n"


class FileEditEndEventData(BaseModel):
    """Data for file_edit_end events."""
    file_id: str = Field(..., description="ID of the file that finished editing")
    edits_applied: int = Field(..., description="Number of edits successfully applied")
    new_length: int = Field(..., description="New content length in characters")
    new_content: str | None = Field(default=None, description="Full content after edits (for diff review)")
    original_content: str | None = Field(default=None, description="Content before edits (for diff review)")
    content_changed: bool | None = Field(default=None, description="Whether file content actually changed")
    file_type: str | None = Field(default=None, description="Type of the edited file")
    title: str | None = Field(default=None, description="Title of the edited file")
    # 批量编辑可以部分失败（continue_on_error）。只报 edits_applied 会让前端把
    # "3 条里成功 1 条" 渲染成纯成功，用户看不到另外 2 条根本没改。
    failed_count: int = Field(default=0, description="Number of edits that failed")
    partial_success: bool = Field(
        default=False, description="True when some edits applied and some failed"
    )
    all_failed: bool = Field(default=False, description="True when every edit failed")
    warnings: list[str] = Field(
        default_factory=list, description="Non-fatal warnings raised while editing"
    )


# ========== Event Factory Functions ==========

def thinking_event(message: str, step: str | None = None) -> StreamEvent:
    """Create a thinking event."""
    return StreamEvent(
        type=EventType.THINKING,
        data={"message": message, "step": step},
    )


# thinking 事件的 step：轮与轮之间的历史压缩开始 / 没压缩成（前端据此显示「正在压缩对话…」并在结束时收起）。
HISTORY_COMPACTION_STEP = "history_compaction"
HISTORY_COMPACTION_SKIPPED_STEP = "history_compaction_skipped"


def history_compacted_event(summary: str) -> StreamEvent:
    """历史压缩成功：前端把「正在压缩对话…」变成会话里的「对话已压缩」标记，可展开看交接摘要。"""
    return StreamEvent(type=EventType.HISTORY_COMPACTED, data={"summary": summary})


def thinking_content_event(content: str, is_complete: bool = False) -> StreamEvent:
    """Create a thinking_content event."""
    return StreamEvent(
        type=EventType.THINKING_CONTENT,
        data={"content": content, "is_complete": is_complete},
    )


def context_event(items: list[dict], token_count: int | None = None) -> StreamEvent:
    """Create a context event."""
    return StreamEvent(
        type=EventType.CONTEXT,
        data={"items": items, "token_count": token_count},
    )


def content_event(text: str, index: int | None = None) -> StreamEvent:
    """Create a content event."""
    return StreamEvent(
        type=EventType.CONTENT,
        data={"text": text, "index": index},
    )


def content_start_event() -> StreamEvent:
    """Create a content start event."""
    return StreamEvent(type=EventType.CONTENT_START, data={})


def content_end_event() -> StreamEvent:
    """Create a content end event."""
    return StreamEvent(type=EventType.CONTENT_END, data={})


def error_event(
    message: str,
    code: str | None = None,
    retryable: bool = False,
    refundable: bool | None = None,
    reason: str | None = None,
    file_id: str | None = None,
    unconsumed_steering: list[dict[str, str]] | None = None,
) -> StreamEvent:
    """Create an error event."""
    data: dict[str, Any] = {
        "message": message,
        "code": code,
        "retryable": retryable,
        "refundable": refundable,
        "reason": reason,
    }
    if file_id is not None:
        data["file_id"] = file_id
    if unconsumed_steering:
        data["unconsumed_steering"] = unconsumed_steering
    return StreamEvent(type=EventType.ERROR, data=data)


def done_event(
    assistant_message_id: str | None = None,
    session_id: str | None = None,
    file_mutated: bool = False,
    stop_reason: str | None = None,
    charged: bool | None = None,
    produced_output: bool | None = None,
    written_files: list[dict[str, Any]] | None = None,
    unwritten_files: list[dict[str, Any]] | None = None,
    unconsumed_steering: list[dict[str, str]] | None = None,
    created_at: str | None = None,
) -> StreamEvent:
    """Create a done event.

    unconsumed_steering: this round's steering ``[{id, content}]`` that was drained but never
    placed into a model input (arrived after the last run boundary, or the round ended first).
    """
    data: dict[str, Any] = {
        "file_mutated": file_mutated,
        "assistant_message_id": assistant_message_id,
        "session_id": session_id,
    }
    # 只有提供这些可选回执时才带字段，其余 done 帧保持原样。
    if created_at is not None:
        data["created_at"] = created_at
    if stop_reason is not None:
        data["stop_reason"] = stop_reason
    if charged is not None:
        data["charged"] = charged
    if produced_output is not None:
        data["produced_output"] = produced_output
    if written_files:
        data["written_files"] = written_files
    if unwritten_files:
        data["unwritten_files"] = unwritten_files
    if unconsumed_steering:
        data["unconsumed_steering"] = unconsumed_steering
    return StreamEvent(type=EventType.DONE, data=data)


def tool_call_event(
    tool_name: str,
    arguments: dict[str, Any],
    tool_use_id: str | None = None,
) -> StreamEvent:
    """Create a tool call event."""
    return StreamEvent(
        type=EventType.TOOL_CALL,
        data={
            "tool_use_id": tool_use_id,
            "tool_name": tool_name,
            "arguments": arguments,
        },
    )


def tool_result_event(
    tool_name: str,
    status: str,
    data: Any | None = None,
    error: str | None = None,
    tool_use_id: str | None = None,
) -> StreamEvent:
    """Create a tool result event."""
    return StreamEvent(
        type=EventType.TOOL_RESULT,
        data={
            "tool_use_id": tool_use_id,
            "tool_name": tool_name,
            "status": status,
            "data": data,
            "error": error,
        },
    )


def file_created_event(
    file_id: str,
    file_type: str,
    title: str,
) -> StreamEvent:
    """Create a file_created event for auto-selecting new files."""
    return StreamEvent(
        type=EventType.FILE_CREATED,
        data={
            "file_id": file_id,
            "file_type": file_type,
            "title": title,
        },
    )


def file_content_event(
    file_id: str,
    chunk: str,
) -> StreamEvent:
    """Create a file_content event for streaming file content."""
    return StreamEvent(
        type=EventType.FILE_CONTENT,
        data={"file_id": file_id, "chunk": chunk},
    )


def file_content_end_event(
    file_id: str,
) -> StreamEvent:
    """Create a file_content_end event when streaming is complete."""
    return StreamEvent(
        type=EventType.FILE_CONTENT_END,
        data={"file_id": file_id},
    )


def file_edit_start_event(
    file_id: str,
    title: str,
    total_edits: int,
    file_type: str | None = None,
) -> StreamEvent:
    """Create a file_edit_start event when starting file edits."""
    return StreamEvent(
        type=EventType.FILE_EDIT_START,
        data={
            "file_id": file_id,
            "title": title,
            "total_edits": total_edits,
            "file_type": file_type,
        },
    )


def file_edit_applied_event(
    file_id: str,
    edit_index: int,
    op: str,
    old_preview: str | None = None,
    new_preview: str | None = None,
    success: bool = True,
    error: str | None = None,
) -> StreamEvent:
    """Create a file_edit_applied event when a single edit is completed."""
    return StreamEvent(
        type=EventType.FILE_EDIT_APPLIED,
        data={
            "file_id": file_id,
            "edit_index": edit_index,
            "op": op,
            "old_preview": old_preview,
            "new_preview": new_preview,
            "success": success,
            "error": error,
        },
    )


def file_edit_end_event(
    file_id: str,
    edits_applied: int,
    new_length: int,
    new_content: str | None = None,
    original_content: str | None = None,
    content_changed: bool | None = None,
    file_type: str | None = None,
    title: str | None = None,
    failed_count: int = 0,
    partial_success: bool = False,
    all_failed: bool = False,
    warnings: list[str] | None = None,
) -> StreamEvent:
    """Create a file_edit_end event when all edits are complete."""
    return StreamEvent(
        type=EventType.FILE_EDIT_END,
        data=FileEditEndEventData(
            file_id=file_id,
            edits_applied=edits_applied,
            new_length=new_length,
            new_content=new_content,
            original_content=original_content,
            content_changed=content_changed,
            file_type=file_type,
            title=title,
            failed_count=max(0, failed_count),
            partial_success=partial_success,
            all_failed=all_failed,
            warnings=[str(w) for w in (warnings or []) if w],
        ).model_dump(),
    )


def skill_matched_event(
    skill_id: str,
    skill_name: str,
    matched_trigger: str,
) -> StreamEvent:
    """Create a skill_matched event when a skill is loaded."""
    return StreamEvent(
        type=EventType.SKILL_MATCHED,
        data={
            "skill_id": skill_id,
            "skill_name": skill_name,
            "matched_trigger": matched_trigger,
        },
    )


# iteration_exhausted 的 limit：请求时间快用完了（runner 的时限收尾、循环收尾、墙钟硬超时且已有写入）。
# 前端据此显示「这一轮先做到这里」与继续按钮；StreamAdapter 据此把这一轮记成可「继续」的时限截停。
WALL_CLOCK_LIMIT = "wall_clock"
# iteration_exhausted 的一层：回复里有写成文字的完整工具调用、它没有执行（见
# loop.completion_evidence.unexecuted_tool_protocol）。不带 limit，不改 stop_reason，不是失控停止。
UNEXECUTED_TOOL_TEXT_LAYER = "unexecuted_tool_text"
# iteration_exhausted 的一层：write_chapter 定下的整章替换到这一轮结束都没有保存，原文不变。点名这些章节
# （unsaved_files），作者可以继续；不带 limit，不改 stop_reason，不是失控停止，也不是用完预算的暂停。
CHAPTER_REPLACEMENT_UNSAVED_LAYER = "chapter_replacement_unsaved"


def _exhausted_file_items(files: list[dict[str, str]]) -> list[dict[str, str]]:
    """Keep only id and title on iteration_exhausted file entries, never body text."""
    return [{"id": str(item["id"]), "title": str(item["title"])} for item in files]


def iteration_exhausted_event(
    layer: str,
    iterations_used: int,
    max_iterations: int,
    reason: str,
    limit: str | None = None,
    unfinished_files: list[dict[str, str]] | None = None,
    rolled_back_files: list[dict[str, str]] | None = None,
    saved_files: bool | None = None,
    unsaved_files: list[dict[str, str]] | None = None,
    closing_reply: bool | None = None,
) -> StreamEvent:
    """Create an iteration_exhausted event when iteration limit is reached."""
    data: dict[str, Any] = {
        "layer": layer,
        "iterations_used": iterations_used,
        "max_iterations": max_iterations,
        "reason": reason,
    }
    # Only the stops that carry them keep these keys; other events' stored shape is unchanged.
    if limit is not None:
        data["limit"] = limit
    if unfinished_files is not None:
        data["unfinished_files"] = _exhausted_file_items(unfinished_files)
    if rolled_back_files is not None:
        data["rolled_back_files"] = _exhausted_file_items(rolled_back_files)
    if unsaved_files is not None:
        data["unsaved_files"] = _exhausted_file_items(unsaved_files)
    if isinstance(saved_files, bool):
        data["saved_files"] = saved_files
    # 时限暂停卡：最后一次动作（工具、写文件）之后，作者有没有收到一段写完的回复。只说送达，不说做完，
    # 也不说回应了插话（没交给模型的插话见 unconsumed_steering）。
    if isinstance(closing_reply, bool):
        data["closing_reply"] = closing_reply
    return StreamEvent(type=EventType.ITERATION_EXHAUSTED, data=data)


def iteration_exhausted_status_card(data: dict[str, Any]) -> dict[str, Any]:
    """iteration_exhausted 事件落库成 message_metadata.status_cards 里的一张卡（前端 statusCards 的形状）。"""
    card: dict[str, Any] = {
        "type": "iteration_exhausted",
        "layer": data.get("layer"),
        "iterationsUsed": data.get("iterations_used"),
        "maxIterations": data.get("max_iterations"),
        "reason": data.get("reason"),
        "limit": data.get("limit"),
        # 空文件补不成：未写完 / 已撤销的文件；整章替换没保存的章节（id 与标题），刷新后照样说清楚。
        **{
            card_key: data[event_key]
            for event_key, card_key in (
                ("unfinished_files", "unfinishedFiles"),
                ("rolled_back_files", "rolledBackFiles"),
                ("unsaved_files", "unsavedFiles"),
            )
            if isinstance(data.get(event_key), list)
        },
    }
    if data.get("last_agent"):
        card["lastAgent"] = data["last_agent"]
    if isinstance(data.get("saved_files"), bool):
        card["savedFiles"] = data["saved_files"]
    if isinstance(data.get("closing_reply"), bool):
        card["closingReply"] = data["closing_reply"]
    return card


def session_started_event(session_id: str) -> StreamEvent:
    """Create a session_started event when an agent session begins."""
    return StreamEvent(
        type=EventType.SESSION_STARTED,
        data={"session_id": session_id},
    )


def steering_received_event(
    message_id: str,
    preview: str,
) -> StreamEvent:
    """Create a steering_received event when a steering message is received."""
    return StreamEvent(
        type=EventType.STEERING_RECEIVED,
        data={"message_id": message_id, "preview": preview},
    )
