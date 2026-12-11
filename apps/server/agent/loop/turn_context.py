"""单循环 agent 每轮附在作者消息前的结构化上下文。

只放这一轮请求本身带来的东西：项目信息与写作约定、紧凑的项目文件索引（`<project_files>`，按
类型与章节顺序确定性排序、有界封顶，避免模型首步空跑 `query_files(list)`）、作者正在看的文件、
附加的文件、附加的素材库条目、引用的文字、作者选的技能；另附 <author_edits>：焦点、附加文件和
本会话 AI 写过的正文文件里，作者在 AI 写过之后亲手改了哪几处（与图同一套 SessionLoader.author_edits_for_files，
有文件数上限）。解析沿用 ContextAssembler 的既有解析器（归属校验、素材库格式化、渲染标注都一样），
不做优先级裁剪和检索片段：文件正文由模型按索引 ID 用 query_files 读取。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
from dataclasses import dataclass, field
from typing import Any

from sqlmodel import Session, select

from agent.core.message_manager import (
    TURN_CONTEXT_CLOSE,
    TURN_CONTEXT_OPEN,
    MessageManager,
    is_non_zh_language,
)
from agent.loop.ui_actions import UIAction, build_ui_action_turn_section
from utils.logger import get_logger, log_with_context
from utils.text_metrics import count_words

logger = get_logger(__name__)

PROJECT_FILES_OPEN = "<project_files>"
PROJECT_FILES_CLOSE = "</project_files>"
PROJECT_FILES_UNCHANGED_MARKER = '<project_files unchanged="true"/>'
AUTHOR_EDITS_UNCHANGED_MARKER = '<author_edits unchanged="true"/>'
PROJECT_FILES_MANIFEST_MAX_FILES = 150
SSE_CONTEXT_PREVIEW_MAX_CHARS = 500
# 仅对达到一定长度的全文文件做温缓存跨轮去重，避免替几十字短条目标注占位符反而增加冗余。
_WARM_DEDUP_FILE_MIN_CHARS = 500
_WARM_DEDUP_MAX_TRACKED_FILES = 20
_UNCHANGED_FILE_POINTER_ZH = "（与本会话近期上下文中已提供的全文一致，未变更；沿用前文全文，无需重复读取）"
_UNCHANGED_FILE_POINTER_EN = (
    "(Unchanged since the full text provided earlier in this session; reuse that text without re-reading)"
)
# 参考资料优先于大批量正文分章，确保超大长篇封顶时大纲/角色/设定不被数百章正文挤出索引。
_MANIFEST_TYPE_ORDER: dict[str, int] = {
    "outline": 0,
    "character": 1,
    "lore": 2,
    "snippet": 3,
    "document": 4,
    "draft": 5,
    "script": 6,
}
# 各项目类型对应的标准非正文资料目录（短篇默认无 lore 目录），用于在 <project_files> 中确定性提示空资料目录。
_STANDARD_REFERENCE_TYPES_BY_PROJECT_TYPE: dict[str, tuple[str, ...]] = {
    "novel": ("outline", "character", "lore"),
    "short": ("outline", "character"),
    "screenplay": ("outline", "character", "lore"),
}

_PREAMBLE = (
    "这一段由系统在本轮开始时附上（不是作者写的）：作者这一轮附带的文件、素材和引用，以及项目信息。"
    "标注 [全文] 的是截至本轮开始的完整内容；与之前的对话不一致时，以这一段为准。"
)
_PREAMBLE_EN = (
    "The system attached this block at the start of this turn (the author did not write it): the files, "
    "materials and quotes the author attached, and the project information. Items marked [Full] are complete "
    "as of the start of this turn; where they differ from earlier conversation, follow this block."
)
# 全文正文带段落号（#584）时附在说明后面：[Pxx · N字] 是视图标注，不是原文。
_PARAGRAPH_MARKERS_NOTE = (
    "[全文] 正文每段开头的 [Pxx · N字] 是段落号与字数标注（一个非空行算一段），不是原文："
    "edit_file 可用 paragraph=段落号定位，old / new 里不要抄这个前缀。"
)
_PARAGRAPH_MARKERS_NOTE_EN = (
    "Each paragraph of a [Full] body starts with a [Pxx · N] marker (paragraph number and length; one non-empty "
    "line is one paragraph). It is not part of the text: edit_file can target paragraph=N; never copy the marker "
    "into old / new."
)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_auto_focus_only_context_item(item: dict[str, Any]) -> bool:
    """Match frontend ``isAutoFocusOnlyContextItem`` (messageHelpers.ts) exactly.

    Auto-injected open editor tab items (not explicitly attached, library material,
    or quoted) are hidden by the frontend context card, so omit them from SSE.
    """
    meta = item.get("metadata")
    if not isinstance(meta, dict) or meta.get("is_focus") is not True:
        return False
    if (
        meta.get("attached") is True
        or meta.get("library_material") is True
        or meta.get("relation") == "attached"
    ):
        return False
    return not (item.get("type") == "quote" or meta.get("is_quote") is True)


def project_sse_context_items(
    items: list[dict[str, Any]],
    *,
    max_preview_chars: int = SSE_CONTEXT_PREVIEW_MAX_CHARS,
) -> list[dict[str, Any]]:
    """Project turn context items for SSE ``event: context`` only.

    Leaves ``LoopTurnContext.items``, prompt assembly, and ``read_snapshots`` intact:
    - omits auto-focus-only items (discarded by the frontend);
    - caps each remaining item's ``content`` to ``max_preview_chars`` chars (+ ``…`` when truncated).
    """
    if not items:
        return []
    limit = max(0, int(max_preview_chars))
    projected: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or is_auto_focus_only_context_item(item):
            continue
        content = item.get("content")
        if isinstance(content, str) and len(content) > limit:
            slim_item = dict(item)
            slim_item["content"] = content[:limit] + "…"
            projected.append(slim_item)
        else:
            projected.append(dict(item))
    return projected


@dataclass
class LoopTurnContext:
    text: str = ""
    # 当本轮基于温缓存指纹做了去重省略时，保留未省略的完整 <turn_context>（供 Stage 2 压缩或历史截断回退）。
    full_text: str = ""
    # 以全文给模型看的项目文件正文（file_id → 正文）：edit_file 的陈旧检查以它为起点。
    read_snapshots: dict[str, str] = field(default_factory=dict)
    # 仅从本会话此前轮次结转、未在当前 <turn_context> 全文给出的文件 id（轮间压缩成功时撤销）。
    session_carried_snapshot_ids: set[str] = field(default_factory=set)
    # 前端 context 事件的条目（与图同一个形状）。
    items: list[dict[str, Any]] = field(default_factory=list)
    # 本轮上下文轻量指纹（写入 wire_prefix_cache 供下一温缓存轮次去重，0 KV 前缀破坏）。
    context_fingerprints: dict[str, Any] = field(default_factory=dict)
    # 本轮 <turn_context> 实际以带 [Pxx · N字] 段落号的 [全文] 发出的项目文件 id：本请求内没改过时，
    # 不带范围、不带段落统计的 read_files 只返回简短说明（RepeatReadGuard）。温缓存去重成「与前文一致」
    # 指针的文件不算（前文那份可能是没有段落号的 read_files 结果），角色卡等不标注的文件也不算。
    marked_full_text_file_ids: set[str] = field(default_factory=set)


def build_loop_turn_context(
    session: Session,
    *,
    project_id: str,
    user_id: str | None,
    metadata: dict[str, Any] | None,
    language: str,
    author_message: str = "",  # noqa: ARG001 - kept for caller compatibility; reply language is decided by the model
    selected_skills: list[dict[str, Any]] | None = None,
    context_assembler: Any = None,
    chat_session_id: str | None = None,
    carried_compaction: dict[str, Any] | None = None,
    cancel_event: threading.Event | None = None,
    ui_action: UIAction | None = None,
    selected_text: str | None = None,
    prior_context_fingerprints: dict[str, Any] | None = None,
    allow_slimmed_read_snapshots: bool = False,
) -> LoopTurnContext:
    from agent.context import get_context_assembler
    from agent.tools.permissions import ForbiddenError, NotFoundError, check_project_ownership
    from models import File

    assembler = context_assembler or get_context_assembler()
    force_en = is_non_zh_language(language)
    metadata = metadata if isinstance(metadata, dict) else {}
    result = LoopTurnContext()

    if cancel_event is not None and cancel_event.is_set():
        return result

    if user_id is not None:
        try:
            check_project_ownership(session, project_id, user_id)
        except (ForbiddenError, NotFoundError):
            # 与 assembler 同口径：没有权限就不附任何项目内容。
            log_with_context(logger, 40, "Loop turn context blocked: permission denied", project_id=project_id)
            return result

    items: list[Any] = []
    attached_file_ids = metadata.get("attached_file_ids")
    if isinstance(attached_file_ids, list) and attached_file_ids:
        items.extend(assembler.get_attached_files(session, project_id, [str(i) for i in attached_file_ids]))
    materials = metadata.get("attached_library_materials")
    if isinstance(materials, list) and materials:
        items.extend(assembler.get_attached_library_materials(session, user_id, materials))
    quotes = metadata.get("text_quotes")
    if isinstance(quotes, list) and quotes:
        items.extend(assembler.get_text_quotes([q for q in quotes if isinstance(q, dict)]))
    focus_file = None
    focus_file_id = metadata.get("current_file_id")
    if isinstance(focus_file_id, str) and focus_file_id:
        focus = session.get(File, focus_file_id)
        if focus is not None and not focus.is_deleted and focus.project_id == project_id and focus.file_type != "folder":
            focus_file = focus
            items.append(assembler.file_to_context_item(focus, is_focus=True))
    from agent.loop.history import estimate_provider_text_tokens, valid_compaction

    manager = MessageManager(project_id=project_id, user_id=user_id)
    selected_skill_lines = (
        manager._build_selected_skill_section(selected_skills, force_en) if selected_skills else []
    )
    selected_skill_tokens = (
        estimate_provider_text_tokens("\n".join(selected_skill_lines)) if selected_skill_lines else 0
    )

    items = assembler.deduplicate_items(items)
    # 段落号标注（#584）计入本轮上下文预算：说明文字先预留，各条目的标注开销在 _bound_turn_context_items 里计。
    marker_note_tokens = (
        estimate_provider_text_tokens(_PARAGRAPH_MARKERS_NOTE_EN if force_en else _PARAGRAPH_MARKERS_NOTE)
        if any(_is_markable_item(item, assembler.item_file_id(item)) for item in items)
        else 0
    )
    items = _bound_turn_context_items(
        items, assembler, reserved_provider_tokens=selected_skill_tokens + marker_note_tokens
    )

    project_status = assembler.get_project_status(session, project_id)

    prior_fp = prior_context_fingerprints if isinstance(prior_context_fingerprints, dict) else None
    prior_file_hashes: dict[str, str] = (
        {
            str(k): str(v)
            for k, v in prior_fp.get("full_file_hashes", {}).items()
            if isinstance(k, str) and isinstance(v, str)
        }
        if prior_fp and isinstance(prior_fp.get("full_file_hashes"), dict)
        else {}
    )

    loaded_word_counts: dict[str, int] = {}
    current_full_file_hashes: dict[str, str] = {}
    in_context_full_ids: set[str] = set()
    render_items: list[Any] = []
    deduped_any = False
    pointer_text = _UNCHANGED_FILE_POINTER_EN if force_en else _UNCHANGED_FILE_POINTER_ZH

    # [全文] 正文按 [Pxx · N字] 标注段落号（#584）；指纹、read_snapshots 与陈旧检查仍用原文。
    marked_items = [
        _with_paragraph_markers(item) if _is_markable_item(item, assembler.item_file_id(item)) else item
        for item in items
    ]

    rendered_has_markers = False
    for item, marked in zip(items, marked_items, strict=True):
        file_id = assembler.item_file_id(item)
        if file_id and not item.is_truncated and isinstance(item.content, str):
            loaded_word_counts[file_id] = count_words(item.content)
            in_context_full_ids.add(file_id)
            if len(item.content) >= _WARM_DEDUP_FILE_MIN_CHARS:
                f_hash = _sha256_text(item.content)
                current_full_file_hashes[file_id] = f_hash
                if prior_file_hashes.get(file_id) == f_hash:
                    deduped_any = True
                    if hasattr(item, "model_copy"):
                        render_items.append(item.model_copy(update={"content": pointer_text}))
                    else:
                        render_items.append(item)
                    continue
        render_items.append(marked)
        if marked is not item:
            rendered_has_markers = True
            result.marked_full_text_file_ids.add(str(file_id))
    full_has_markers = any(m is not i for i, m in zip(items, marked_items, strict=True))

    def _format_ctx(target_items: list[Any]) -> str:
        if force_en:
            try:
                return assembler.format_context(target_items, None, project_status, force_en=True)
            except TypeError:
                return assembler.format_context(target_items, None, project_status)
        return assembler.format_context(target_items, None, project_status)

    rendered = _format_ctx(render_items)

    project_files = _project_files_block(
        session,
        project_id=project_id,
        force_en=force_en,
        loaded_word_counts=loaded_word_counts,
        cancel_event=cancel_event,
    )
    project_files_sha = _sha256_text(project_files) if project_files else ""
    emitted_project_files = project_files
    if project_files and prior_fp and prior_fp.get("project_files_sha256") == project_files_sha:
        emitted_project_files = PROJECT_FILES_UNCHANGED_MARKER
        deduped_any = True

    author_edits, author_edit_states, author_edits_failed = _author_edits_block(
        session,
        project_id=project_id,
        user_id=user_id,
        chat_session_id=chat_session_id,
        in_context_full_ids=in_context_full_ids,
        force_en=force_en,
        cancel_event=cancel_event,
    )
    author_edits_sha = (
        _sha256_text(
            json.dumps(
                {
                    "block": author_edits,
                    "states": [list(state) for state in author_edit_states],
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        if author_edits and not author_edits_failed
        else ""
    )
    emitted_author_edits = author_edits
    if author_edits_sha and prior_fp and prior_fp.get("author_edits_sha256") == author_edits_sha:
        emitted_author_edits = AUTHOR_EDITS_UNCHANGED_MARKER
        deduped_any = True

    metadata_section = manager._build_metadata_section(metadata, force_en)
    selected_skill_section = selected_skill_lines
    ui_action_section = (
        build_ui_action_turn_section(
            session,
            ui_action=ui_action,
            force_en=force_en,
            focus_file_id=focus_file.id,
            focus_file_title=focus_file.title,
            focus_file_type=focus_file.file_type,
            has_selected_text=bool((selected_text or "").strip()),
        )
        if ui_action is not None and focus_file is not None
        else []
    )

    def _assemble_turn_text(rendered_ctx: str, pf_block: str, ae_block: str, *, with_markers: bool) -> str:
        preamble = _PREAMBLE_EN if force_en else _PREAMBLE
        if with_markers:
            note = _PARAGRAPH_MARKERS_NOTE_EN if force_en else _PARAGRAPH_MARKERS_NOTE
            preamble = f"{preamble} {note}" if force_en else f"{preamble}{note}"
        assembled: list[str] = [TURN_CONTEXT_OPEN, preamble, "", rendered_ctx.strip()]
        if pf_block:
            assembled.extend(["", pf_block])
        if ae_block:
            assembled.extend(["", ae_block])
        assembled.extend(metadata_section)
        assembled.extend(selected_skill_section)
        assembled.extend(ui_action_section)
        assembled.append(TURN_CONTEXT_CLOSE)
        return "\n".join(assembled)

    result.text = _assemble_turn_text(
        rendered, emitted_project_files, emitted_author_edits, with_markers=rendered_has_markers
    )
    if deduped_any:
        full_rendered = _format_ctx(marked_items)
        result.full_text = _assemble_turn_text(
            full_rendered, project_files, author_edits, with_markers=full_has_markers
        )

    # Carry forward recent full-file hashes (bounded) + overwrite with this turn's hashes.
    merged_file_hashes: dict[str, str] = {}
    if prior_file_hashes:
        merged_file_hashes.update(prior_file_hashes)
    merged_file_hashes.update(current_full_file_hashes)
    if len(merged_file_hashes) > _WARM_DEDUP_MAX_TRACKED_FILES:
        trimmed_keys = list(merged_file_hashes)[-_WARM_DEDUP_MAX_TRACKED_FILES:]
        merged_file_hashes = {k: merged_file_hashes[k] for k in trimmed_keys}
    result.context_fingerprints = {
        "project_files_sha256": project_files_sha,
        "full_file_hashes": merged_file_hashes,
        "author_edits_sha256": author_edits_sha,
        # 记录本轮实际按完整正文发出的指纹（供 Stage 2 压缩回退到 full_text 时重置指纹使用）。
        "_current_full_file_hashes": current_full_file_hashes,
        # 记录本轮 <author_edits> 提醒到的 file_id，若本轮 query_files 读过其中任一文件则清空 author_edits_sha256。
        "_author_edits_file_ids": [fid for fid, _ts, _ver, _chars in author_edit_states],
    }

    for item in items:
        file_id = assembler.item_file_id(item)
        if file_id and not item.is_truncated and isinstance(item.content, str):
            result.read_snapshots[file_id] = item.content
    has_carried_compaction = isinstance(carried_compaction, dict) and valid_compaction(carried_compaction) is not None
    if chat_session_id and not has_carried_compaction and not (cancel_event is not None and cancel_event.is_set()):
        carried = _session_read_snapshots(
            session,
            project_id=project_id,
            user_id=user_id,
            chat_session_id=chat_session_id,
            exclude_ids=set(result.read_snapshots),
            cancel_event=cancel_event,
            allow_slimmed_read_sha256=allow_slimmed_read_snapshots,
        )
        for file_id, content in carried.items():
            if file_id not in result.read_snapshots:
                result.read_snapshots[file_id] = content
                result.session_carried_snapshot_ids.add(file_id)
    result.items = [item.to_dict() for item in items]
    return result


def _is_full_file_item(item: Any, file_id: str | None) -> bool:
    """标注 [全文] 的项目文件条目（不含截断、检索片段与引用）。"""
    if not file_id or getattr(item, "is_truncated", False) or not isinstance(getattr(item, "content", None), str):
        return False
    metadata = getattr(item, "metadata", None) or {}
    return not metadata.get("retrieved") and getattr(item, "type", None) != "quote" and bool(item.content.strip())


def _is_markable_item(item: Any, file_id: str | None) -> bool:
    """[全文] 条目标段落号；角色卡正文混有由元数据拼出的行，编号与存储原文对不上，不标注。"""
    metadata = getattr(item, "metadata", None) or {}
    return _is_full_file_item(item, file_id) and metadata.get("file_type") != "character"


def _with_paragraph_markers(item: Any) -> Any:
    from agent.tools.file_ops.content_range import format_paragraph_stats

    if not hasattr(item, "model_copy"):
        return item
    return item.model_copy(update={"content": format_paragraph_stats(item.content)[0]})


# 本会话 AI 写过、会一起核对作者手改的正文类文件。
_BODY_FILE_TYPES = ("draft", "script")


def _decode_file_metadata(raw_metadata: str | None) -> dict[str, Any]:
    if not raw_metadata:
        return {}
    try:
        parsed = json.loads(raw_metadata)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _project_files_block(
    session: Session,
    *,
    project_id: str,
    force_en: bool,
    loaded_word_counts: dict[str, int] | None = None,
    max_files: int = PROJECT_FILES_MANIFEST_MAX_FILES,
    cancel_event: threading.Event | None = None,
) -> str:
    """构建紧凑有界的 `<project_files>` 索引块（仅查元数据列，不触发 PostgreSQL TOAST 解压）。

    放在每轮动态 `<turn_context>` 内（静态系统提示与已缓存历史之后），保持前缀缓存 100% 稳定，
    同时消除模型首步为找文件 ID 空跑 `query_files(list)` 的额外往返。
    """
    from models import File, Project
    from models.file_model import cached_word_count
    from utils.title_sequence import build_sequence_sort_key

    if max_files <= 0 or (cancel_event is not None and cancel_event.is_set()):
        return ""
    try:
        rows = session.exec(
            select(
                File.id,
                File.title,
                File.file_type,
                File.order,
                File.file_metadata,
                File.created_at,
            ).where(
                File.project_id == project_id,
                File.file_type != "folder",
                File.is_deleted.is_(False),
            )
        ).all()
        project = session.get(Project, project_id)
    except Exception as exc:  # noqa: BLE001 - 增益信息，失败不影响本轮
        with contextlib.suppress(Exception):
            session.rollback()
        log_with_context(
            logger,
            30,
            "Loop project files manifest build failed",
            project_id=project_id,
            error_type=type(exc).__name__,
        )
        return ""

    project_type = str(getattr(project, "project_type", None) or "novel").strip().lower()
    expected_ref_types = _STANDARD_REFERENCE_TYPES_BY_PROJECT_TYPE.get(
        project_type, ("outline", "character", "lore")
    )
    present_types = {str(file_type or "document") for _, _, file_type, _, _, _ in rows}
    empty_ref_types = [t for t in expected_ref_types if t not in present_types]

    if not rows:
        if project is None or getattr(project, "is_deleted", False):
            return ""
        empty_summary = (
            f"(No files yet; empty reference folders: {' / '.join(empty_ref_types)})"
            if force_en
            else f"（当前尚无文件；空资料目录：{' / '.join(empty_ref_types)}）"
        )
        return "\n".join([PROJECT_FILES_OPEN, empty_summary, PROJECT_FILES_CLOSE])

    entries: list[tuple[tuple[int, str, int, int, str, str], str]] = []
    for file_id, title, file_type, file_order, raw_metadata, created_at in rows:
        meta = _decode_file_metadata(raw_metadata)
        ftype = str(file_type or "document")
        clean_title = " ".join(str(title or "").split()) or "(untitled)"
        effective_order, seq_num = build_sequence_sort_key(
            file_order,
            title=clean_title,
            metadata=meta,
            file_type=ftype,
        )
        created_key = created_at.isoformat() if created_at is not None else ""
        sort_key = (
            _MANIFEST_TYPE_ORDER.get(ftype, len(_MANIFEST_TYPE_ORDER)),
            ftype,
            effective_order,
            seq_num,
            created_key,
            str(file_id),
        )
        word_count = cached_word_count(raw_metadata)
        if word_count is None and loaded_word_counts and file_id in loaded_word_counts:
            word_count = loaded_word_counts[file_id]
        wc_part = (
            (f", {word_count} words" if force_en else f", {word_count}字")
            if isinstance(word_count, int)
            else ""
        )
        line = f"- [{ftype}] {clean_title} (id={file_id}{wc_part})"
        entries.append((sort_key, line))

    entries.sort(key=lambda item: item[0])
    shown = entries[:max_files]
    remaining = len(entries) - len(shown)

    lines = [PROJECT_FILES_OPEN, *(line for _, line in shown)]
    if remaining > 0:
        footer = (
            f"... (+{remaining} more; use search_files to list or search remaining files)"
            if force_en
            else f"... (+{remaining} more；其余文件可用 search_files 查阅)"
        )
        lines.append(footer)
    if empty_ref_types:
        empty_note = (
            f"Empty reference folders: {' / '.join(empty_ref_types)}"
            if force_en
            else f"空资料目录：{' / '.join(empty_ref_types)}"
        )
        lines.append(empty_note)
    lines.append(PROJECT_FILES_CLOSE)
    return "\n".join(lines)


def _bound_turn_context_items(
    items: list[Any],
    assembler: Any,
    max_provider_tokens: int | None = None,
    *,
    reserved_provider_tokens: int = 0,
) -> list[Any]:
    """限制单轮焦点/附加文件与素材的总预算，扣除显式技能占用；常态多章附加原样给全文，超大卷宗自动截断并引导 query_files。"""
    if not items:
        return items
    from agent.context.budget import TokenBudget
    from agent.loop.history import estimate_provider_text_tokens
    from config.agent_runtime import AGENT_LOOP_TURN_CONTEXT_MAX_TOKENS

    limit = AGENT_LOOP_TURN_CONTEXT_MAX_TOKENS if max_provider_tokens is None else max_provider_tokens
    effective_limit = max(0, limit - max(0, int(reserved_provider_tokens or 0)))
    if effective_limit <= 0:
        return []
    base_overhead = assembler.item_render_overhead_tokens
    marker_cache: dict[int, tuple[Any, int]] = {}

    def _marker_tokens(item: Any) -> int:
        """[全文] 条目标注段落号后多出的 token（#584）；截断的条目不标注，为 0。"""
        if not _is_markable_item(item, assembler.item_file_id(item)):
            return 0
        cached = marker_cache.get(id(item))
        if cached is None or cached[0] is not item:
            extra = estimate_provider_text_tokens(_with_paragraph_markers(item).content)
            cached = (item, max(0, extra - estimate_provider_text_tokens(item.content)))
            marker_cache[id(item)] = cached
        return cached[1]

    class _MarkerAwareBudget(TokenBudget):
        def truncate_item(self, item: Any, max_tokens: int) -> Any:
            # 截断稿不标注：截断额度不扣标注开销。
            return super().truncate_item(item, max_tokens + _marker_tokens(item))

    budget = _MarkerAwareBudget(
        max_tokens=effective_limit,
        item_overhead=lambda item: int(base_overhead(item) or 0) + _marker_tokens(item),
        token_estimator=estimate_provider_text_tokens,
    )
    if sum(budget.estimate_item_tokens(item) for item in items) <= effective_limit:
        return items

    # 优先保住引用与当前打开的焦点文件全文（使 edit_file 快照可用），超大附加参考稿在剩余额度内截断。
    orig_order = {(str(item.type), str(item.id)): idx for idx, item in enumerate(items)}
    prioritized = sorted(
        items,
        key=lambda item: (
            0 if item.type == "quote" else 1 if item.is_focus else 2,
            orig_order[(str(item.type), str(item.id))],
        ),
    )
    selected, _ = budget.select_items(prioritized)
    # TokenBudget 对 CRITICAL 条目只截断不静默丢弃；按原进入顺序排回以便渲染稳定。
    selected.sort(key=lambda item: orig_order.get((str(item.type), str(item.id)), len(items)))
    return selected


def _author_edits_block(
    session: Session,
    *,
    project_id: str,
    user_id: str | None,
    chat_session_id: str | None,
    in_context_full_ids: set[str],
    force_en: bool = False,
    cancel_event: threading.Event | None = None,
) -> tuple[str, list[tuple[str, str, int, int]], bool]:
    """本会话 AI 写过但不在本轮全文上下文中的正文文件：若在最近 AI 写入后被作者手改，给 1 行提醒。

    返回 ``(rendered_block, [(file_id, updated_at_iso, version_number, char_count), ...], failed)``。
    焦点与附加文件已在本轮 ``<turn_context>`` 里给出最新全文，无需重复提醒；
    增益信息：算不出来时不影响本轮。
    """
    from agent.core.session_loader import AUTHOR_EDITS_MAX_FILES, SessionLoader

    if not user_id or not chat_session_id or (cancel_event is not None and cancel_event.is_set()):
        return "", [], False
    loader = SessionLoader(project_id=project_id, user_id=user_id)
    try:
        # 先按本项目、未删除的正文文件筛，再计名额：大纲、设定等文件不挤掉 AI 写过的章节。
        written = loader.session_written_file_ids(
            session,
            chat_session_id=chat_session_id,
            limit=AUTHOR_EDITS_MAX_FILES,
            file_types=_BODY_FILE_TYPES,
            cancel_event=cancel_event,
        )
        if cancel_event is not None and cancel_event.is_set():
            return "", [], False
        non_context_written = [fid for fid in written if fid not in in_context_full_ids]
        if not non_context_written:
            return "", [], False
        alert_states: list[tuple[str, str, int, int]] = []
        failed_flags: list[bool] = []
        block, _edited, _files = loader.author_edits_for_files(
            session,
            non_context_written,
            {},
            force_en=force_en,
            cancel_event=cancel_event,
            alert_state_out=alert_states,
            failed_out=failed_flags,
        )
        return block, alert_states, bool(failed_flags)
    except Exception as exc:  # noqa: BLE001 - 增益信息，失败不影响本轮
        with contextlib.suppress(Exception):
            session.rollback()
        log_with_context(
            logger, 30, "Loop author edits build failed", project_id=project_id, error_type=type(exc).__name__
        )
        return "", [], True


def _session_read_snapshots(
    session: Session,
    *,
    project_id: str,
    user_id: str | None,
    chat_session_id: str,
    exclude_ids: set[str],
    cancel_event: threading.Event | None = None,
    allow_slimmed_read_sha256: bool = False,
) -> dict[str, str]:
    """结转本会话此前轮次读/写过且未变更的文件快照（增益信息，失败不影响本轮）。"""
    from agent.core.session_loader import SESSION_SNAPSHOT_MAX_FILES, SessionLoader

    if cancel_event is not None and cancel_event.is_set():
        return {}
    loader = SessionLoader(project_id=project_id, user_id=user_id)
    try:
        return loader.session_read_snapshots(
            session,
            chat_session_id=chat_session_id,
            exclude_ids=exclude_ids,
            limit=SESSION_SNAPSHOT_MAX_FILES,
            cancel_event=cancel_event,
            allow_slimmed_read_sha256=allow_slimmed_read_sha256,
        )
    except Exception as exc:  # noqa: BLE001 - 增益信息，失败不影响本轮
        with contextlib.suppress(Exception):
            session.rollback()
        log_with_context(
            logger,
            30,
            "Loop session read snapshots carryover failed",
            project_id=project_id,
            error_type=type(exc).__name__,
        )
        return {}
