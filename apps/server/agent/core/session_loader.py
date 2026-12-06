"""
Session loader helpers for author manual-edit alerts, session-written files,
session read snapshots, and loop status card history replay.
"""

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import case, desc, func, or_
from sqlalchemy.orm import aliased
from sqlmodel import Session, and_, select

from config.datetime_utils import normalize_datetime_to_utc
from utils.logger import get_logger, log_with_context
from utils.text_metrics import count_words

logger = get_logger(__name__)

WORKING_SET_USER_MESSAGE_LABEL = "【本轮用户消息】"
# 本轮开始时核对作者手改的非焦点文件上限。
AUTHOR_EDITS_MAX_FILES = 30
# session_written_file_ids 每次读多少条 assistant 行（只读 tool_calls 列）：凑够名额就不再往前读。
SESSION_WRITTEN_FILES_PAGE_ROWS = 20
# 本轮开始时从本会话结转未变更文件快照的上限（最多结转这么多文件、最多往前翻这么多页，控制 prepare_context 耗时）。
SESSION_SNAPSHOT_MAX_FILES = 20
SESSION_SNAPSHOT_MAX_PAGES = 2

_FAILED_TOOL_STATUSES = {"error", "failed", "failure"}
_PENDING_TOOL_STATUS = "pending"


@dataclass(frozen=True)
class _FileSnapshot:
    """Plain-Python snapshot of File metadata immune to SQLAlchemy session.rollback() expiration."""

    id: str
    title: str
    content: str
    updated_at: datetime | None


class SessionLoader:
    """
    Helpers for author manual-edit alerts, session-written files, session read snapshots,
    and loop status-card summaries.
    """

    def __init__(
        self,
        project_id: str,
        user_id: str | None,
    ):
        self.project_id = project_id
        self.user_id = user_id

    def author_edits_for_files(
        self,
        session: Session,
        ordered: list[str],
        fallback_titles: dict[str, str],
        *,
        force_en: bool = False,
        cancel_event: threading.Event | None = None,
        alert_state_out: list[tuple[str, str, int, int]] | None = None,
        failed_out: list[bool] | None = None,
        include_content: bool = False,
    ) -> tuple[str, set[str], dict[str, Any] | None]:
        """用单次批量 ``FileVersion`` 元数据查询核对 ``ordered``（至多 ``AUTHOR_EDITS_MAX_FILES`` 个）
        中哪些文件在最近一次 AI 写入之后被作者手动修改过，返回 ``(<author_edits> 块, 被手改 id 集, id → FileSnapshot)``。

        判定规则（零无谓 ``File.content`` / ``FileVersion.content`` TOAST 传输，零 ``SequenceMatcher``）：
        - 先按元数据投影（含 ``file_metadata``）过滤文件夹与已删文件，不触碰 ``File.content``；
        - 批量查询 ``FileVersion`` 元数据汇总，跳过 0 版本或无 AI 版本的文件；
        - 仅对有 AI 版本的候选在 SQL 侧查 ``length(coalesce(File.content, ''))``（零正文传输），
          结合 ``cached_word_count(file_metadata)`` 判定长度/字数差异；
        - 仅在缺少缓存字数、等长等字数候选或调用方显式传 ``include_content=True`` 时，
          才按子集补查 ``File.content``；
        - 所有可选查询包裹在 ``session.begin_nested()`` savepoint 中，异常只回滚 savepoint 绝不破坏外层事务，
          失败时返回 ``None`` 避免暴露过期 ORM 对象；
        - 0 个版本或从未有过 AI 版本（作者原创/导入原稿）：不提醒；
        - 存在严格 AI 版本且最新版本不是严格 AI（作者编辑 / 作者回滚 / 审阅保存等）：提醒；
        - 最新版本是严格 AI，但正文字符数或字数与最新版本不一致或时间戳缺失：提醒；
          ``file.updated_at > latest.created_at``（可能为 ``rename_file`` / 侧栏拖序或同长无版本手改）
          统一进入 ``equal_len_candidates`` 批量还原最新 AI 版本正文核验，杜绝零宽限误报。
        """
        from agent.tools.author_changes import (
            _REVIEWED_AI_EDIT_SUMMARY,
            render_manual_edit_alerts,
        )
        from models import File
        from models.file_model import cached_word_count
        from models.file_version import FileVersion

        if not ordered:
            return "", set(), {}

        if cancel_event is not None and cancel_event.is_set():
            return "", set(), {}

        unchecked_titles: list[str] = []
        len_by_id: dict[str, int] = {}
        try:
            with session.begin_nested():
                meta_rows = session.exec(
                    select(File.id, File.title, File.updated_at, File.file_metadata).where(
                        File.id.in_(ordered),
                        File.project_id == self.project_id,
                        File.is_deleted.is_(False),
                        File.file_type != "folder",
                    )
                ).all()

                meta_by_id: dict[str, tuple[str, datetime | None, int | None]] = {
                    str(fid): (
                        str(title or "").strip() or ("(untitled)" if force_en else "（未命名）"),
                        updated_at,
                        cached_word_count(raw_metadata),
                    )
                    for fid, title, updated_at, raw_metadata in meta_rows
                }
                present = [file_id for file_id in ordered if file_id in meta_by_id]
                checked, unchecked = present[:AUTHOR_EDITS_MAX_FILES], present[AUTHOR_EDITS_MAX_FILES:]
                unchecked_titles = [
                    f'"{meta_by_id[fid][0]}"' if force_en else f"《{meta_by_id[fid][0]}》"
                    for fid in unchecked
                ]

                if not checked:
                    return (
                        render_manual_edit_alerts([], force_en=force_en, unchecked_titles=unchecked_titles),
                        set(),
                        {},
                    )

                if cancel_event is not None and cancel_event.is_set():
                    all_unchecked = [
                        f'"{meta_by_id[fid][0]}"' if force_en else f"《{meta_by_id[fid][0]}》"
                        for fid in present
                    ]
                    return (
                        render_manual_edit_alerts([], force_en=force_en, unchecked_titles=all_unchecked),
                        set(),
                        {},
                    )

                potential_ai_expr = or_(
                    FileVersion.change_source == "ai",
                    FileVersion.change_type == "ai_edit",
                )
                strict_ai_expr = or_(
                    FileVersion.change_source == "ai",
                    and_(
                        FileVersion.change_type == "ai_edit",
                        or_(
                            FileVersion.change_summary.is_(None),
                            ~FileVersion.change_summary.startswith(_REVIEWED_AI_EDIT_SUMMARY),
                        ),
                    ),
                )
                agg_subq = (
                    select(
                        FileVersion.file_id.label("file_id"),
                        func.max(FileVersion.version_number).label("max_ver"),
                        func.sum(case((potential_ai_expr, 1), else_=0)).label("potential_ai_count"),
                        func.max(case((potential_ai_expr, FileVersion.version_number), else_=None)).label(
                            "max_potential_ai_ver"
                        ),
                        func.max(case((strict_ai_expr, FileVersion.version_number), else_=None)).label(
                            "max_strict_ai_ver"
                        ),
                    )
                    .where(FileVersion.file_id.in_(checked))
                    .group_by(FileVersion.file_id)
                    .subquery()
                )
                ai_fv = aliased(FileVersion)
                ai_ver_expr = func.coalesce(agg_subq.c.max_strict_ai_ver, agg_subq.c.max_potential_ai_ver)
                summary_rows = session.exec(
                    select(
                        agg_subq.c.file_id,
                        agg_subq.c.max_ver,
                        agg_subq.c.potential_ai_count,
                        agg_subq.c.max_potential_ai_ver,
                        agg_subq.c.max_strict_ai_ver,
                        FileVersion.char_count,
                        FileVersion.word_count,
                        FileVersion.created_at,
                        case((strict_ai_expr, 1), else_=0).label("latest_is_strict_ai"),
                        ai_fv.version_number.label("ai_version_number"),
                        ai_fv.char_count.label("ai_char_count"),
                        ai_fv.word_count.label("ai_word_count"),
                    )
                    .join(
                        FileVersion,
                        and_(
                            FileVersion.file_id == agg_subq.c.file_id,
                            FileVersion.version_number == agg_subq.c.max_ver,
                        ),
                    )
                    .outerjoin(
                        ai_fv,
                        and_(
                            ai_fv.file_id == agg_subq.c.file_id,
                            ai_fv.version_number == ai_ver_expr,
                        ),
                    )
                ).all()

                version_summary: dict[
                    str,
                    tuple[
                        int,
                        int,
                        int | None,
                        int | None,
                        int,
                        int,
                        datetime | None,
                        bool,
                        int | None,
                        int | None,
                        int | None,
                    ],
                ] = {
                    str(fid): (
                        int(max_ver or 0),
                        int(potential_ai_count or 0),
                        int(max_potential_ai_ver) if max_potential_ai_ver is not None else None,
                        int(max_strict_ai_ver) if max_strict_ai_ver is not None else None,
                        int(char_count or 0),
                        int(word_count or 0),
                        latest_created_at,
                        bool(latest_is_strict_ai),
                        int(ai_version_number) if ai_version_number is not None else None,
                        int(ai_char_count) if ai_char_count is not None else None,
                        int(ai_word_count) if ai_word_count is not None else None,
                    )
                    for (
                        fid,
                        max_ver,
                        potential_ai_count,
                        max_potential_ai_ver,
                        max_strict_ai_ver,
                        char_count,
                        word_count,
                        latest_created_at,
                        latest_is_strict_ai,
                        ai_version_number,
                        ai_char_count,
                        ai_word_count,
                    ) in summary_rows
                }

                definite_edited_ids: set[str] = set()
                need_len_ids: list[str] = []
                alert_len_ids: list[str] = []
                for file_id in checked:
                    summary = version_summary.get(file_id)
                    if summary is None:
                        continue
                    (
                        max_ver,
                        potential_ai_count,
                        max_potential_ai_ver,
                        max_strict_ai_ver,
                        _latest_char_count,
                        _latest_word_count,
                        _latest_created_at,
                        latest_is_strict_ai,
                        ai_version_number,
                        ai_char_count,
                        ai_word_count,
                    ) = summary
                    if potential_ai_count <= 0:
                        continue
                    if not latest_is_strict_ai:
                        # A non-AI version (user edit, user restore, reviewed AI edit, system restore)
                        # exists after a strict AI version, OR after a legacy "AI edit (reviewed)"
                        # version (e.g. create/user -> ai_edit/reviewed -> edit/user).
                        has_post_ai_ver = max_strict_ai_ver is not None or (
                            max_potential_ai_ver is not None and max_ver > max_potential_ai_ver
                        )
                        if not has_post_ai_ver:
                            continue
                        if ai_version_number is None or ai_char_count is None or ai_word_count is None:
                            definite_edited_ids.add(file_id)
                            if alert_state_out is not None:
                                alert_len_ids.append(file_id)
                            continue
                    need_len_ids.append(file_id)

                content_by_id: dict[str, str] = {}
                if include_content:
                    content_rows = session.exec(
                        select(File.id, File.content).where(
                            File.id.in_(checked),
                            File.project_id == self.project_id,
                            File.is_deleted.is_(False),
                            File.file_type != "folder",
                        )
                    ).all()
                    for fid, content in content_rows:
                        text = content or ""
                        content_by_id[str(fid)] = text
                        len_by_id[str(fid)] = len(text)
                    checked = [fid for fid in checked if fid in content_by_id]
                else:
                    len_query_ids = need_len_ids + alert_len_ids
                    if len_query_ids:
                        len_rows = session.exec(
                            select(File.id, func.length(func.coalesce(File.content, ""))).where(
                                File.id.in_(len_query_ids),
                                File.project_id == self.project_id,
                                File.is_deleted.is_(False),
                                File.file_type != "folder",
                            )
                        ).all()
                        len_by_id = {str(fid): int(length or 0) for fid, length in len_rows}

                equal_len_candidates: dict[str, int] = {}
                missing_wc_candidates: list[str] = []
                for file_id in need_len_ids:
                    if file_id not in len_by_id:
                        continue
                    char_len = len_by_id[file_id]
                    _title, updated_at, cached_wc = meta_by_id[file_id]
                    (
                        max_ver,
                        _potential_ai_count,
                        _max_potential_ai_ver,
                        _max_strict_ai_ver,
                        latest_char_count,
                        latest_word_count,
                        latest_created_at,
                        latest_is_strict_ai,
                        ai_version_number,
                        ai_char_count,
                        ai_word_count,
                    ) = version_summary[file_id]
                    if not latest_is_strict_ai:
                        assert ai_version_number is not None
                        assert ai_char_count is not None
                        assert ai_word_count is not None
                        if char_len != ai_char_count:
                            # Distinct char length vs the AI version -> edited with 0 content reads.
                            definite_edited_ids.add(file_id)
                        elif cached_wc is not None:
                            if cached_wc != ai_word_count:
                                definite_edited_ids.add(file_id)
                            else:
                                # Rare equal-length/equal-word-count candidate: resolve AI version text in batch
                                # to distinguish same-length edits from no-op identical-content saves.
                                equal_len_candidates[file_id] = ai_version_number
                        else:
                            missing_wc_candidates.append(file_id)
                        continue
                    if char_len != latest_char_count:
                        # Unversioned manual edit after the latest AI version (e.g. version quota exhausted).
                        definite_edited_ids.add(file_id)
                    elif not isinstance(updated_at, datetime) or not isinstance(latest_created_at, datetime):
                        # Fail closed on missing timestamps.
                        definite_edited_ids.add(file_id)
                    elif cached_wc is not None:
                        if cached_wc != latest_word_count:
                            definite_edited_ids.add(file_id)
                        elif normalize_datetime_to_utc(updated_at) > normalize_datetime_to_utc(latest_created_at):
                            # Metadata-only writes (rename_file, sidebar reorder, timestamp advance) bump
                            # file.updated_at without creating a FileVersion or editing text. Verify actual
                            # content against the latest AI version in batch instead of blindly flagging.
                            equal_len_candidates[file_id] = max_ver
                    else:
                        missing_wc_candidates.append(file_id)

                # Targeted second query: fetch File.content ONLY for files that actually need text
                # inspection (missing cached_word_count or equal-length edge cases).
                need_content_ids = [
                    fid
                    for fid in checked
                    if (fid in equal_len_candidates or fid in missing_wc_candidates) and fid not in content_by_id
                ]
                if need_content_ids:
                    content_rows = session.exec(
                        select(File.id, File.content).where(
                            File.id.in_(need_content_ids),
                            File.project_id == self.project_id,
                            File.is_deleted.is_(False),
                            File.file_type != "folder",
                        )
                    ).all()
                    for fid, content in content_rows:
                        text = content or ""
                        content_by_id[str(fid)] = text
                        len_by_id[str(fid)] = len(text)

                for file_id in missing_wc_candidates:
                    if file_id not in content_by_id:
                        continue
                    current_text = content_by_id[file_id]
                    wc = count_words(current_text)
                    _title, updated_at, _cached_wc = meta_by_id[file_id]
                    (
                        max_ver,
                        _potential_ai_count,
                        _max_potential_ai_ver,
                        _max_strict_ai_ver,
                        _latest_char_count,
                        latest_word_count,
                        latest_created_at,
                        latest_is_strict_ai,
                        ai_version_number,
                        _ai_char_count,
                        ai_word_count,
                    ) = version_summary[file_id]
                    if not latest_is_strict_ai:
                        assert ai_version_number is not None
                        assert ai_word_count is not None
                        if wc != ai_word_count:
                            definite_edited_ids.add(file_id)
                        else:
                            equal_len_candidates[file_id] = ai_version_number
                    else:
                        if wc != latest_word_count:
                            definite_edited_ids.add(file_id)
                        elif (
                            isinstance(updated_at, datetime)
                            and isinstance(latest_created_at, datetime)
                            and normalize_datetime_to_utc(updated_at) > normalize_datetime_to_utc(latest_created_at)
                        ):
                            equal_len_candidates[file_id] = max_ver

                active_equal_len = {
                    fid: ver for fid, ver in equal_len_candidates.items() if fid in content_by_id
                }
                if active_equal_len:
                    from services.features.file_version_service import FileVersionService

                    pair_filters = [
                        and_(FileVersion.file_id == fid, FileVersion.version_number == ver)
                        for fid, ver in active_equal_len.items()
                    ]
                    target_versions = {
                        str(v.file_id): v
                        for v in session.exec(select(FileVersion).where(or_(*pair_filters))).all()
                    }
                    ai_contents = (
                        FileVersionService()._get_contents_for_versions(session, target_versions)
                        if target_versions
                        else {}
                    )
                    for fid in active_equal_len:
                        reconstructed = ai_contents.get(fid)
                        if reconstructed is None or content_by_id[fid] != reconstructed:
                            definite_edited_ids.add(fid)

                snapshots_by_id = {
                    fid: _FileSnapshot(
                        id=fid,
                        title=meta_by_id[fid][0],
                        content=content_by_id.get(fid, ""),
                        updated_at=meta_by_id[fid][1],
                    )
                    for fid in checked
                }
        except Exception as exc:
            if failed_out is not None:
                failed_out.append(True)
            log_with_context(
                logger,
                30,  # WARNING
                "Author edits build failed",
                project_id=self.project_id,
                user_id=self.user_id,
                error=str(exc),
                error_type=type(exc).__name__,
            )
            fallback_unchecked = unchecked_titles or [
                fallback_titles.get(file_id) or ("(untitled)" if force_en else "（未命名）")
                for file_id in ordered[AUTHOR_EDITS_MAX_FILES:]
            ]
            return (
                render_manual_edit_alerts(
                    [],
                    force_en=force_en,
                    unchecked_titles=fallback_unchecked,
                    failed=True,
                ),
                set(),
                None,
            )

        edited_files: list[tuple[str, str]] = []
        edited_ids: set[str] = set()
        for file_id in checked:
            if file_id in definite_edited_ids:
                snap = snapshots_by_id[file_id]
                edited_files.append((file_id, snap.title))
                edited_ids.add(file_id)
                if alert_state_out is not None:
                    updated_iso = (
                        normalize_datetime_to_utc(snap.updated_at).isoformat()
                        if isinstance(snap.updated_at, datetime)
                        else ""
                    )
                    summary_entry = version_summary.get(snap.id)
                    ver_num = summary_entry[0] if summary_entry is not None else 0
                    char_count = len_by_id.get(file_id, len(snap.content))
                    alert_state_out.append((file_id, updated_iso, ver_num, char_count))

        block = render_manual_edit_alerts(
            edited_files,
            force_en=force_en,
            unchecked_titles=unchecked_titles,
        )
        return block, edited_ids, snapshots_by_id

    @staticmethod
    def _iter_session_projection_desc(
        session: Session,
        *,
        chat_session_id: str,
        roles: tuple[str, ...],
        column_names: tuple[str, ...],
        page_size: int,
        max_rows: int | None = None,
        cancel_event: threading.Event | None = None,
        before_cold_fallback: Callable[[], bool] | None = None,
    ):
        """Lazy 2-way descending keyset iterator across ``ChatMessage`` and ``ChatMessageArchive``.

        Yields tuples of the requested ``column_names`` in strict ``(created_at, id) DESC``
        order, deduplicating by ``id`` (hot wins). Uses an index-only cold watermark on
        ``(session_id, created_at, id)`` so hot-only sessions or early-stopping callers
        never execute full-row cold queries.
        """
        from models import ChatMessage, ChatMessageArchive
        from models.chat_message_archive import has_chat_message_archive_table

        def _fetch_page(model: Any, cursor: tuple[Any, Any] | None) -> list[Any]:
            cols = [model.id, model.created_at, *(getattr(model, name) for name in column_names)]
            stmt = select(*cols).where(
                and_(
                    model.session_id == chat_session_id,
                    model.role.in_(roles),
                )
            )
            if cursor is not None:
                cursor_created_at, cursor_id = cursor
                stmt = stmt.where(
                    or_(
                        model.created_at < cursor_created_at,
                        and_(model.created_at == cursor_created_at, model.id < cursor_id),
                    )
                )
            return list(
                session.exec(
                    stmt.order_by(desc(model.created_at), desc(model.id)).limit(page_size)
                ).all()
            )

        hot_buf: list[Any] = []
        hot_idx = 0
        hot_cursor: tuple[Any, Any] | None = None
        hot_exhausted = False
        hot_pages_fetched = 0

        has_archive_table = has_chat_message_archive_table(session)
        cold_buf: list[Any] = []
        cold_idx = 0
        cold_cursor: tuple[Any, Any] | None = None
        cold_exhausted = not has_archive_table
        cold_watermark: tuple[Any, Any] | None = None
        cold_watermark_checked = False
        cold_active = False
        cold_reprobed = False

        seen_ids: set[str] = set()
        yielded = 0

        def _peek_hot() -> Any | None:
            nonlocal hot_buf, hot_idx, hot_cursor, hot_exhausted, hot_pages_fetched
            if hot_idx >= len(hot_buf) and not hot_exhausted:
                if cancel_event is not None and cancel_event.is_set():
                    hot_exhausted = True
                    return None
                hot_pages_fetched += 1
                hot_buf = _fetch_page(ChatMessage, hot_cursor)
                hot_idx = 0
                if hot_buf:
                    hot_cursor = (hot_buf[-1][1], hot_buf[-1][0])
                if len(hot_buf) < page_size:
                    hot_exhausted = True
            return hot_buf[hot_idx] if hot_idx < len(hot_buf) else None

        def _fetch_cold_watermark() -> tuple[Any, Any] | None:
            row = session.exec(
                select(ChatMessageArchive.created_at, ChatMessageArchive.id)
                .where(ChatMessageArchive.session_id == chat_session_id)
                .order_by(desc(ChatMessageArchive.created_at), desc(ChatMessageArchive.id))
                .limit(1)
            ).first()
            return (row[0], row[1]) if row is not None else None

        def _ensure_cold_watermark() -> tuple[Any, Any] | None:
            nonlocal cold_watermark, cold_watermark_checked, cold_exhausted
            if not cold_watermark_checked:
                cold_watermark_checked = True
                if cold_exhausted:
                    return None
                cold_watermark = _fetch_cold_watermark()
                if cold_watermark is None:
                    cold_exhausted = True
            return cold_watermark

        def _peek_cold() -> Any | None:
            nonlocal cold_buf, cold_idx, cold_cursor, cold_exhausted
            if cold_idx >= len(cold_buf) and not cold_exhausted:
                if cancel_event is not None and cancel_event.is_set():
                    cold_exhausted = True
                    return None
                cold_buf = _fetch_page(ChatMessageArchive, cold_cursor)
                cold_idx = 0
                if cold_buf:
                    cold_cursor = (cold_buf[-1][1], cold_buf[-1][0])
                if len(cold_buf) < page_size:
                    cold_exhausted = True
            return cold_buf[cold_idx] if cold_idx < len(cold_buf) else None

        while True:
            if cancel_event is not None and cancel_event.is_set():
                return
            if max_rows is not None and yielded >= max_rows:
                return

            hot_row = _peek_hot()
            if cold_active:
                cold_row = _peek_cold()
            elif cold_exhausted:
                cold_row = None
            else:
                watermark = _ensure_cold_watermark()
                if watermark is None:
                    cold_row = None
                elif hot_row is None or (hot_row[1], hot_row[0]) < watermark:
                    if before_cold_fallback is not None and before_cold_fallback():
                        return
                    cold_active = True
                    cold_row = _peek_cold()
                else:
                    cold_row = None

            if (
                hot_row is None
                and cold_row is None
                and has_archive_table
                and cold_watermark_checked
                and cold_watermark is None
                and not cold_reprobed
                and hot_pages_fetched > 1
                and (cancel_event is None or not cancel_event.is_set())
            ):
                # Re-probe cold once after multi-page hot exhaustion to catch rows archived mid-iteration.
                cold_reprobed = True
                reprobed = _fetch_cold_watermark()
                if reprobed is not None:
                    if before_cold_fallback is not None and before_cold_fallback():
                        return
                    cold_watermark = reprobed
                    cold_exhausted = False
                    cold_active = True
                    cold_row = _peek_cold()

            if hot_row is None and cold_row is None:
                return
            if cold_row is None:
                chosen = hot_row
                hot_idx += 1
            elif hot_row is None:
                chosen = cold_row
                cold_idx += 1
            elif (hot_row[1], hot_row[0]) >= (cold_row[1], cold_row[0]):
                chosen = hot_row
                hot_idx += 1
            else:
                chosen = cold_row
                cold_idx += 1

            row_id = chosen[0]
            if row_id in seen_ids:
                continue
            seen_ids.add(row_id)
            yielded += 1
            yield chosen[2:]

    def session_written_file_ids(
        self,
        session: Session,
        *,
        chat_session_id: str,
        limit: int,
        file_types: tuple[str, ...] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[str]:
        """这个会话里 AI 成功写过（create_file / write_chapter / edit_file / rename_file）的文件 id，新 → 旧，至多 limit 个。

        之后被删掉的（结果未知的删除不算）不列。只读 assistant 行持久化的 tool_calls，不读正文。
        给了 file_types 时先按本项目、未删除、这些类型筛，再计 limit：别的类型的文件不占名额。
        热表不足或已归档时按需懒回退到 ``chat_message_archive``。
        """
        from models import File

        if limit <= 0 or (cancel_event is not None and cancel_event.is_set()):
            return []

        # 新 → 旧按页 keyset 分页（热表不足或已归档时懒回退到 chat_message_archive），
        # 每页结束后执行单次批量 SELECT File.id 消除逐行 N+1，凑够 limit 即刻提前终止。
        written: list[str] = []
        seen: set[str] = set()
        deleted: set[str] = set()
        page_candidates: list[str] = []
        rows_in_batch = 0

        def _flush_candidates() -> None:
            if not page_candidates:
                return
            if file_types is None:
                written.extend(page_candidates)
            else:
                accepted = set(
                    session.exec(
                        select(File.id).where(
                            File.id.in_(page_candidates),
                            File.project_id == self.project_id,
                            File.is_deleted.is_(False),
                            File.file_type.in_(file_types),
                        )
                    ).all()
                )
                written.extend(fid for fid in page_candidates if fid in accepted)
            page_candidates.clear()

        def _stop_before_cold() -> bool:
            nonlocal rows_in_batch
            _flush_candidates()
            rows_in_batch = 0
            return len(written) >= limit

        for (tool_calls,) in self._iter_session_projection_desc(
            session,
            chat_session_id=chat_session_id,
            roles=("assistant",),
            column_names=("tool_calls",),
            page_size=SESSION_WRITTEN_FILES_PAGE_ROWS,
            cancel_event=cancel_event,
            before_cold_fallback=_stop_before_cold,
        ):
            actions = self._extract_file_actions(tool_calls)
            for action in actions:
                if action["name"] == "delete_file" and action["file_id"] and not action.get("outcome_unknown"):
                    deleted.add(action["file_id"])
            for action in actions:
                file_id = action["file_id"]
                if (
                    not file_id
                    or action["name"] in ("delete_file", "query_files", "read_files", "search_files")
                    or action.get("outcome_unknown")
                    or file_id in deleted
                    or file_id in seen
                ):
                    continue
                seen.add(file_id)
                page_candidates.append(file_id)
            rows_in_batch += 1
            if rows_in_batch >= SESSION_WRITTEN_FILES_PAGE_ROWS:
                _flush_candidates()
                rows_in_batch = 0
                if len(written) >= limit:
                    break

        if len(written) < limit:
            _flush_candidates()

        return written[:limit]

    @staticmethod
    def _same_utc_timestamp(db_dt: Any, iso_str: Any) -> bool:
        """Compare a DB datetime against an ISO timestamp string in UTC."""
        if not isinstance(db_dt, datetime) or not isinstance(iso_str, str) or not iso_str.strip():
            return False
        raw = iso_str.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return False
        return normalize_datetime_to_utc(db_dt) == normalize_datetime_to_utc(parsed)

    @staticmethod
    def _extract_undo_proof(undo: Any) -> tuple[str | None, str | None]:
        """从 edit_file / write_chapter(replaced) 的 undo 锚点提取内容哈希与时间戳凭证。

        必须包含 expected_after_content_sha256（仅时间戳无内容哈希不放行）；已撤销卡片
        （undo.undone is True）一律返回 (None, None) 以 fail closed。
        """
        if not isinstance(undo, dict) or undo.get("undone") is True:
            return None, None
        raw_sha = undo.get("expected_after_content_sha256")
        exp_sha = raw_sha.strip() if isinstance(raw_sha, str) and raw_sha.strip() else None
        if exp_sha is None:
            return None, None
        raw_ts = undo.get("expected_after_updated_at")
        exp_ts = raw_ts.strip() if isinstance(raw_ts, str) and raw_ts.strip() else None
        return exp_sha, exp_ts

    def session_read_snapshots(
        self,
        session: Session,
        *,
        chat_session_id: str,
        exclude_ids: set[str] | None = None,
        limit: int = SESSION_SNAPSHOT_MAX_FILES,
        cancel_event: threading.Event | None = None,
        allow_slimmed_read_sha256: bool = False,
    ) -> dict[str, str]:
        """本会话此前轮次读过或写过、且至今未被修改的文件快照（file_id → 当前全文）。

        安全不变量（绝不绕过 StaleContentError）：
        - 只有当前 DB 状态与本会话最近一次工具触达时的精确凭证一致，才结转进 read_snapshots["initial"]：
          - query_files 全文读（原始正文或落库瘦身后的 content_sha256） / create_file 直接写入：
            正文或哈希逐字一致且（若有）updated_at 一致；
          - edit_file / write_chapter(replaced)：必须有 undo.expected_after_content_sha256 且未被撤销
            （undo.undone != True），并与当前正文哈希及（若有）expected_after_updated_at 一致；
          - write_chapter(created) / create_file(<file> 落库)：file.updated_at <= 该轮 assistant 行创建时间，
            且最新 FileVersion 为 AI 写入且正文与当前 file.content 逐字一致；
        - 只要作者在轮间改过文件（哪怕未推进 updated_at 或未建版本），一律不结转。
        - 仅扫描单循环（engine == "loop"）assistant 行，同时检查 user 与 assistant 行的有效压缩点。
        - 最多扫 SESSION_SNAPSHOT_MAX_PAGES 页、最多取 limit 个文件，单次批量 SELECT File。
        """
        from agent.loop.history import LOOP_ENGINE_METADATA_VALUE, valid_compaction
        from agent.tools.author_changes import AI, version_actor
        from models import File
        from models.file_version import FileVersion
        from services.features.file_version_service import FileVersionService, content_sha256

        if limit <= 0 or (cancel_event is not None and cancel_event.is_set()):
            return {}

        excluded = set(exclude_ids or ())
        deleted: set[str] = set()
        # 较新的写工具若没有可验证凭证（或已撤销），也占位阻止更早的读记录盖过它。
        unverifiable: set[str] = set()
        candidates: dict[str, dict[str, Any]] = {}

        # 每轮包含 user + assistant 两行：按双倍行宽 keyset 分页以维持相同轮次覆盖深度，
        # 并在热表耗尽或与冷表交错时懒回退到 chat_message_archive。
        page_rows = SESSION_WRITTEN_FILES_PAGE_ROWS * 2
        max_scan_rows = SESSION_SNAPSHOT_MAX_PAGES * page_rows

        hit_compaction = False
        for role, tool_calls_raw, row_created_at, metadata_raw in self._iter_session_projection_desc(
            session,
            chat_session_id=chat_session_id,
            roles=("user", "assistant"),
            column_names=("role", "tool_calls", "created_at", "message_metadata"),
            page_size=page_rows,
            max_rows=max_scan_rows,
            cancel_event=cancel_event,
        ):
            meta = self._parse_json_value(metadata_raw)
            has_compaction = isinstance(meta, dict) and valid_compaction(meta) is not None
            if role == "user":
                if has_compaction:
                    # 压缩发生在这一条未得到助手回复的轮次开始前：更早的轮次已被折叠进摘要。
                    hit_compaction = True
                    break
                continue

            if has_compaction:
                # 压缩发生在本轮开始前：本行的工具调用仍在压缩后历史里，更早的行不再扫描。
                hit_compaction = True

            # 旧多角色图写下的 assistant 行只回放单行文本面包屑、不回放工具正文，绝不结转。
            if not isinstance(meta, dict) or meta.get("engine") != LOOP_ENGINE_METADATA_VALUE:
                if hit_compaction:
                    break
                continue

            tool_calls = self._parse_json_value(tool_calls_raw)
            if isinstance(tool_calls, list):
                for tc in reversed(tool_calls):
                    if not isinstance(tc, dict):
                        continue
                    name = str(tc.get("name") or "").strip()
                    status = str(tc.get("status") or "").strip().lower()
                    if status in _FAILED_TOOL_STATUSES or status == _PENDING_TOOL_STATUS or tc.get("error"):
                        continue

                    result = self._parse_json_value(tc.get("result"))
                    if name == "delete_file":
                        res_data = (
                            result.get("data")
                            if isinstance(result, dict) and "data" in result
                            else result
                        )
                        if (
                            result is not False
                            and res_data is not False
                            and not (
                                isinstance(res_data, dict)
                                and (res_data.get("mutation_applied") is False or res_data.get("restored") is True)
                            )
                        ):
                            fid = self._extract_breadcrumb_file_id(tc)
                            if fid:
                                deleted.add(fid)
                        continue

                    if name in ("query_files", "read_files") and status == "success" and isinstance(result, list):
                        for item in reversed(result):
                            if not isinstance(item, dict):
                                continue
                            fid = str(item.get("id") or "").strip()
                            if (
                                not fid
                                or fid in excluded
                                or fid in deleted
                                or fid in unverifiable
                                or fid in candidates
                            ):
                                continue
                            if (
                                item.get("file_type") == "folder"
                                or item.get("content_truncated")
                                or item.get("content_partial")
                            ):
                                continue
                            updated_at = item.get("updated_at")
                            norm_ts = (
                                updated_at.strip()
                                if isinstance(updated_at, str) and updated_at.strip()
                                else None
                            )
                            content = item.get("content")
                            raw_sha = item.get("raw_content_sha256")
                            if not (isinstance(raw_sha, str) and raw_sha.strip()):
                                raw_sha = item.get("content_sha256")
                            has_raw_sha = isinstance(raw_sha, str) and bool(raw_sha.strip())
                            if isinstance(content, str):
                                if item.get("paragraph_stats_annotated") is True and has_raw_sha:
                                    candidates[fid] = {
                                        "kind": "read_sha256",
                                        "sha256": raw_sha.strip(),
                                        "updated_at": norm_ts,
                                    }
                                else:
                                    candidates[fid] = {
                                        "kind": "read",
                                        "content": content,
                                        "updated_at": norm_ts,
                                    }
                                if len(candidates) >= limit:
                                    break
                            elif has_raw_sha:
                                if allow_slimmed_read_sha256:
                                    candidates[fid] = {
                                        "kind": "read_sha256",
                                        "sha256": raw_sha.strip(),
                                        "updated_at": norm_ts,
                                    }
                                    if len(candidates) >= limit:
                                        break
                                else:
                                    # Cold DB replay: persist-slimmed entry has archived_note without
                                    # full content in model history -> refuse snapshot carryover and
                                    # block older reads from masquerading as latest.
                                    unverifiable.add(fid)
                            elif (
                                not allow_slimmed_read_sha256
                                and isinstance(item.get("archived_note"), str)
                                and item["archived_note"].strip()
                            ):
                                unverifiable.add(fid)
                        if len(candidates) >= limit:
                            break
                        continue

                    if name == "edit_file" and isinstance(result, dict):
                        if result.get("all_failed"):
                            continue
                        applied = status == "success" or (
                            status == "partial" and result.get("mutation_applied") is True
                        )
                        if not applied or result.get("mutation_applied") is False:
                            continue
                        fid = self._extract_breadcrumb_file_id(tc)
                        if not fid or fid in excluded or fid in deleted or fid in unverifiable or fid in candidates:
                            continue
                        exp_sha, exp_ts = self._extract_undo_proof(result.get("undo"))
                        if exp_sha is not None:
                            candidates[fid] = {
                                "kind": "undo_write",
                                "updated_at": exp_ts,
                                "sha256": exp_sha,
                            }
                        else:
                            unverifiable.add(fid)
                        if len(candidates) >= limit:
                            break
                        continue

                    if name == "batch_replace_files" and isinstance(result, dict):
                        res_data = result.get("data") if isinstance(result.get("data"), dict) else result
                        if res_data.get("dry_run") is True or res_data.get("mutation_applied") is False:
                            continue
                        applied = status == "success" or (
                            status == "partial" and res_data.get("mutation_applied") is not False
                        )
                        if not applied:
                            continue
                        entries = res_data.get("files") if isinstance(res_data.get("files"), list) else []
                        for entry in reversed(entries):
                            if not isinstance(entry, dict):
                                continue
                            fid = str(entry.get("id") or "").strip()
                            if not fid or fid in excluded or fid in deleted or fid in unverifiable or fid in candidates:
                                continue
                            exp_sha, exp_ts = self._extract_undo_proof(entry.get("undo"))
                            if exp_sha is not None:
                                candidates[fid] = {
                                    "kind": "undo_write",
                                    "updated_at": exp_ts,
                                    "sha256": exp_sha,
                                }
                            else:
                                unverifiable.add(fid)
                            if len(candidates) >= limit:
                                break
                        if len(candidates) >= limit:
                            break
                        continue

                    if name in {"write_chapter", "create_file"} and status == "success" and isinstance(result, dict):
                        fid = self._extract_breadcrumb_file_id(tc)
                        if not fid or fid in excluded or fid in deleted or fid in unverifiable or fid in candidates:
                            continue
                        if result.get("file_type") == "folder":
                            continue
                        if name == "write_chapter" and result.get("action") == "replaced":
                            if result.get("body_saved") is not True:
                                continue
                            exp_sha, exp_ts = self._extract_undo_proof(result.get("undo"))
                            if exp_sha is not None:
                                candidates[fid] = {
                                    "kind": "undo_write",
                                    "updated_at": exp_ts,
                                    "sha256": exp_sha,
                                }
                            else:
                                unverifiable.add(fid)
                        elif result.get("awaiting_body") is True or result.get("body_in_reply") is True:
                            if result.get("body_saved") is False:
                                continue
                            if isinstance(row_created_at, datetime):
                                candidates[fid] = {
                                    "kind": "streamed_create",
                                    "turn_created_at": row_created_at,
                                }
                            else:
                                unverifiable.add(fid)
                        elif isinstance(result.get("content"), str):
                            updated_at = result.get("updated_at")
                            candidates[fid] = {
                                "kind": "read",
                                "content": result["content"],
                                "updated_at": (
                                    updated_at.strip()
                                    if isinstance(updated_at, str) and updated_at.strip()
                                    else None
                                ),
                            }
                        if len(candidates) >= limit:
                            break
            if len(candidates) >= limit or hit_compaction:
                break

        if not candidates or (cancel_event is not None and cancel_event.is_set()):
            return {}

        files = session.exec(
            select(File).where(
                File.id.in_(list(candidates)),
                File.project_id == self.project_id,
                File.is_deleted.is_(False),
            )
        ).all()
        by_id = {str(f.id): f for f in files if f.file_type != "folder"}
        if not by_id:
            return {}

        snapshots: dict[str, str] = {}
        streamed_check_ids: list[str] = []

        for fid, spec in candidates.items():
            file = by_id.get(fid)
            if file is None:
                continue
            current_content = file.content or ""
            kind = spec["kind"]
            if kind == "read":
                if current_content != spec["content"]:
                    continue
                if spec["updated_at"] is not None and not self._same_utc_timestamp(
                    file.updated_at, spec["updated_at"]
                ):
                    continue
                snapshots[fid] = current_content
            elif kind in ("undo_write", "read_sha256"):
                if content_sha256(current_content) != spec["sha256"]:
                    continue
                if spec["updated_at"] is not None and not self._same_utc_timestamp(
                    file.updated_at, spec["updated_at"]
                ):
                    continue
                snapshots[fid] = current_content
            elif (
                kind == "streamed_create"
                and isinstance(file.updated_at, datetime)
                and normalize_datetime_to_utc(file.updated_at)
                <= normalize_datetime_to_utc(spec["turn_created_at"])
            ):
                streamed_check_ids.append(fid)

        if streamed_check_ids and not (cancel_event is not None and cancel_event.is_set()):
            latest_subq = (
                select(
                    FileVersion.file_id,
                    func.max(FileVersion.version_number).label("max_ver"),
                )
                .where(FileVersion.file_id.in_(streamed_check_ids))
                .group_by(FileVersion.file_id)
                .subquery()
            )
            latest_rows = session.exec(
                select(FileVersion).join(
                    latest_subq,
                    and_(
                        FileVersion.file_id == latest_subq.c.file_id,
                        FileVersion.version_number == latest_subq.c.max_ver,
                    ),
                )
            ).all()
            ai_latest = {
                str(ver.file_id): ver
                for ver in latest_rows
                if version_actor(ver) == AI
            }
            if ai_latest:
                contents_by_id = FileVersionService()._get_contents_for_versions(session, ai_latest)
                for fid, expected_content in contents_by_id.items():
                    file = by_id.get(fid)
                    if file is not None and (file.content or "") == expected_content:
                        snapshots[fid] = file.content or ""

        return snapshots

    @staticmethod
    def attach_working_set_to_user_content(user_content: str, working_set_context: str) -> str:
        """把本轮上下文块放在本轮用户消息之前（同一条 user 消息里）。

        放在这里而不是系统提示里：系统提示与历史消息保持不变，前缀缓存可以
        一直命中到上一轮为止；这些块每轮都会变，只能放在最末尾。也不单独插一条
        user 消息，避免连续两条 user 消息。
        """
        if not working_set_context:
            return user_content
        return f"{working_set_context}\n\n{WORKING_SET_USER_MESSAGE_LABEL}\n{user_content}"

    @staticmethod
    def _parse_json_value(value: Any) -> Any:
        """tool_calls / arguments 可能以 JSON 字符串持久化，统一解析成 Python 值。"""
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (TypeError, json.JSONDecodeError):
                return None
        return value

    def _extract_file_actions(self, tool_calls_raw: Any) -> list[dict[str, Any]]:
        """把持久化的 tool_calls 归一成文件写入/删除动作列表（供 ``session_written_file_ids`` 使用）。"""
        tool_calls = self._parse_json_value(tool_calls_raw)
        if not isinstance(tool_calls, list):
            return []

        actions: list[dict[str, Any]] = []
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue

            name = str(tc.get("name") or "").strip()
            status = str(tc.get("status") or "").strip().lower()
            if status in _FAILED_TOOL_STATUSES or tc.get("error"):
                continue

            unknown = {"outcome_unknown": True} if status == _PENDING_TOOL_STATUS else {}
            if name == "delete_file":
                raw_res = self._parse_json_value(tc.get("result"))
                res_data = raw_res.get("data") if isinstance(raw_res, dict) and "data" in raw_res else raw_res
                if raw_res is False or res_data is False:
                    continue
                if isinstance(res_data, dict) and (
                    res_data.get("mutation_applied") is False or res_data.get("restored") is True
                ):
                    continue
            if name == "batch_replace_files":
                raw_res = self._parse_json_value(tc.get("result"))
                res_data = (
                    raw_res.get("data")
                    if isinstance(raw_res, dict) and isinstance(raw_res.get("data"), dict)
                    else raw_res
                )
                if isinstance(res_data, dict):
                    if res_data.get("dry_run") is True or res_data.get("mutation_applied") is False:
                        continue
                    for entry in res_data.get("files") or []:
                        if isinstance(entry, dict):
                            fid = entry.get("id")
                            if isinstance(fid, str) and fid.strip():
                                actions.append({"name": name, "file_id": fid.strip(), **unknown})
                continue
            if name in {"create_file", "write_chapter", "edit_file", "delete_file", "rename_file"}:
                actions.append(
                    {
                        "name": name,
                        "file_id": self._extract_breadcrumb_file_id(tc),
                        **unknown,
                    }
                )
        return actions

    @staticmethod
    def _extract_breadcrumb_file_id(tc: dict[str, Any]) -> str | None:
        """Resolve the file id from a persisted tool-call record (result first, then args)."""
        result = tc.get("result")
        if isinstance(result, dict):
            for key in ("id", "file_id", "fileId"):
                value = result.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()

        args = tc.get("arguments")
        if isinstance(args, dict):
            for key in ("id", "file_id", "fileId"):
                value = args.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    @staticmethod
    def _workflow_stopped_card_summary(card: dict[str, Any]) -> str:
        """停止卡的回放文本。"""
        parts = ["[workflow_stopped]"]
        reason = str(card.get("reason") or "").strip()
        question = str(card.get("question") or card.get("message") or "").strip()
        context = str(card.get("context") or "").strip()
        details = card.get("details")

        if reason:
            parts.append(f"reason: {reason}")
        if question:
            parts.append(f"question: {question}")
        if context:
            parts.append(f"context: {context}")
        if isinstance(details, list):
            normalized_details = [
                str(detail).strip()
                for detail in details
                if detail is not None and str(detail).strip()
            ]
            if normalized_details:
                parts.append("details: " + "; ".join(normalized_details))
        return "\n".join(parts)

    def _build_status_cards_history_content(
        self,
        status_cards: list[Any],
    ) -> str:
        """Build a lightweight text summary so status-only turns remain visible to the model."""
        summaries: list[str] = []

        for card in status_cards:
            if not isinstance(card, dict):
                continue

            card_type = str(card.get("type") or "").strip()
            if card_type == "workflow_stopped":
                summaries.append(self._workflow_stopped_card_summary(card))
                continue

            if card_type == "iteration_exhausted":
                parts = ["[iteration_exhausted]"]
                layer = str(card.get("layer") or "").strip()
                iterations_used = card.get("iterationsUsed")
                max_iterations = card.get("maxIterations")
                reason = str(card.get("reason") or "").strip()
                last_agent = str(card.get("lastAgent") or "").strip()

                if layer:
                    parts.append(f"layer: {layer}")
                if iterations_used is not None or max_iterations is not None:
                    parts.append(
                        "iterations: "
                        f"{iterations_used if iterations_used is not None else '?'}"
                        "/"
                        f"{max_iterations if max_iterations is not None else '?'}"
                    )
                if reason:
                    parts.append(f"reason: {reason}")
                if last_agent:
                    parts.append(f"last_agent: {last_agent}")

                summaries.append("\n".join(parts))

        return "\n\n".join(summary for summary in summaries if summary)
