"""
File version service.

Handles file version creation, retrieval, diff computation, and rollback.
Uses incremental diff storage with periodic base versions for efficiency.
"""

import contextlib
import difflib
import hashlib
import json
import os
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import InstrumentedAttribute, defer
from sqlmodel import Session, col, func, select

from config.datetime_utils import advance_timestamp, normalize_datetime_to_utc, utcnow
from models import File, FileVersion, Snapshot
from models.file_version import (
    CHANGE_SOURCE_SYSTEM,
    CHANGE_SOURCE_USER,
    CHANGE_TYPE_AUTO_SAVE,
    CHANGE_TYPE_CREATE,
    CHANGE_TYPE_EDIT,
    CHANGE_TYPE_RESTORE,
    VERSION_BASE_INTERVAL,
)
from services.quota_service import quota_service
from utils.logger import get_logger
from utils.text_metrics import count_words

logger = get_logger(__name__)


def content_sha256(content: str | None) -> str:
    """正文的 UTF-8 SHA-256（十六进制），撤销锚点用它判断正文是否逐字相同。"""
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()
MAX_CREATE_VERSION_RETRIES = 3
CONTENT_RECONSTRUCTION_BATCH_SIZE = 200
DEFAULT_USER_VERSION_COALESCE_WINDOW_SECONDS = 600
# 覆盖前系统备份的固定说明（前端 versionSummary.ts 按字符串映射成本地化文案，不要改写）。
BEFORE_AI_EDIT_SUMMARY = "Before AI edit"


class VersionNotFoundError(ValueError):
    """Raised when a requested file version number does not exist."""


class FileLookupNotFoundError(ValueError):
    """Raised when the target file row is missing or soft-deleted."""


def is_version_quota_exceeded(exc: Exception) -> bool:
    """create_version 因额度已满且腾不出位置而没有建版本（正文应照常保存）。"""
    from core.error_codes import ErrorCode
    from core.error_handler import APIException

    return isinstance(exc, APIException) and exc.error_code == ErrorCode.QUOTA_FILE_VERSIONS_EXCEEDED


def before_restore_summary(version_number: int) -> str:
    return f"Before restoring version {version_number}"


def user_version_coalesce_window_seconds() -> int:
    """连续手动保存合并进同一个版本的时间窗（秒）。

    环境变量 USER_VERSION_COALESCE_WINDOW_SECONDS 可覆盖；非法值或负数回落默认值，
    0 表示关闭合并（每次正文变化都新建版本）。
    """
    raw = os.getenv("USER_VERSION_COALESCE_WINDOW_SECONDS")
    if raw is None or not raw.strip():
        return DEFAULT_USER_VERSION_COALESCE_WINDOW_SECONDS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_USER_VERSION_COALESCE_WINDOW_SECONDS
    return value if value >= 0 else DEFAULT_USER_VERSION_COALESCE_WINDOW_SECONDS


class FileVersionService:
    """Service for managing file versions with diff-based storage."""

    def create_initial_version(self, session: Session, file: File) -> FileVersion | None:
        """Capture a new populated file before its caller commits creation.

        This structural baseline is not a user save and does not consume their
        version quota. Only call for newly added files; existing-file history
        and its best-effort/quota semantics still use create_version directly.
        An unexpected error propagates so creation and v1 roll back together.
        """
        if file.file_type == "folder" or not file.content:
            return None

        session.flush()
        return self.create_version(
            session=session,
            file_id=file.id,
            new_content=file.content,
            change_type=CHANGE_TYPE_CREATE,
            change_source=CHANGE_SOURCE_SYSTEM,
            change_summary="Initial version",
            force_base=True,
            skip_quota=True,
            commit=False,
        )

    def create_version(
        self,
        session: Session,
        file_id: str,
        new_content: str,
        change_type: str = CHANGE_TYPE_EDIT,
        change_source: str = CHANGE_SOURCE_USER,
        change_summary: str | None = None,
        force_base: bool = False,
        user_id: str | None = None,
        skip_quota: bool = False,
        quota_source: str | None = None,
        commit: bool = True,
        precomputed_word_count: int | None = None,
    ) -> FileVersion:
        """
        Create a new version of a file.

        Args:
            session: Database session
            file_id: ID of the file
            new_content: New content of the file
            change_type: Type of change (create/edit/ai_edit/restore/auto_save)
            change_source: Source of change (user/ai/system)
            change_summary: Optional description of changes
            force_base: Force this to be a base version (full content)
            user_id: Optional user ID for quota checking. On a full file one old
                user version makes room for the new one (_make_room_for_user_version).
            skip_quota: 跳过配额闸门（初始版本、系统备份等不占用户额度的内部写入）
            quota_source: 配额判定用的来源。缺省时沿用 change_source；
                当 change_source 可能来自**客户端请求体**时，调用方必须显式传入
                服务端自己判定的来源（见下方说明），否则配额可被绕过。
            commit: Whether this service owns the transaction. Content-writing
                callers pass False, flush the version in their existing locked
                transaction, and commit content plus snapshot exactly once.

        Returns:
            Created FileVersion object
        """
        # 配额闸门只约束「用户来源」的版本。
        #
        # 历史缺陷：AI 侧（agent/tools/file_ops/*.py）建版本时不传 user_id，永远
        # 不被检查；而计数用的 get_version_count 又把 AI 行一并算进用户额度。
        # 结果免费用户（每文件 10 版）在十来次 AI 编辑之后，自己的手动保存和版本
        # 回滚被 AI 自己耗尽的额度挡住，且没有任何回收路径。
        # 因此这里把「被计数的集合」和「被闸门约束的集合」对齐成同一个：
        # 只有 user 来源的版本占用户额度，也只有它会触发腾位或被拒绝。
        #
        # 但「来源」绝不能直接取自请求体：POST /files/{id}/versions 的
        # change_source 是客户端可控字段，若拿它当闸门判据，任何登录用户发一个
        # {"change_source": "ai"} 就能无限建版本。因此判据独立成 quota_source，
        # 由服务端调用方决定；只有内部调用（agent、系统备份与恢复）才允许省略。
        effective_quota_source = quota_source if quota_source is not None else change_source
        enforce_user_quota = (
            bool(user_id)
            and not skip_quota
            and effective_quota_source == CHANGE_SOURCE_USER
        )

        for attempt in range(1, MAX_CREATE_VERSION_RETRIES + 1):
            # The quota count, eviction and version insert must share one per-file
            # transaction boundary, so concurrent saves can neither exceed the plan
            # limit nor remove two versions for one new one. PostgreSQL's file row
            # is the serialization point. A retry runs in a new transaction (the
            # rollback released the lock and undid the eviction): repeat all of it.
            if enforce_user_quota:
                session.exec(
                    select(File.id).where(File.id == file_id).with_for_update(key_share=True)
                ).first()

            file = session.get(File, file_id)
            if not file or file.is_deleted:
                raise ValueError(f"File {file_id} not found")

            if enforce_user_quota:
                assert user_id is not None
                self._make_room_for_user_version(session, file_id, user_id)

            # Get latest version
            latest = self.get_latest_version(session, file_id)
            version_number = (latest.version_number + 1) if latest else 1

            # Determine if this should be a base version
            is_base = (
                force_base
                or version_number == 1
                or (version_number % VERSION_BASE_INTERVAL == 0)
                or change_type == CHANGE_TYPE_CREATE
            )

            # Get previous content for diff
            previous_content = ""
            if latest:
                previous_content = self.get_content_at_version(
                    session,
                    file_id,
                    latest.version_number,
                )

            # Calculate diff and line statistics in a single SequenceMatcher pass for deltas
            if is_base:
                lines_added, lines_removed = self._calculate_diff_stats(
                    previous_content,
                    new_content,
                )
                content = new_content
            else:
                content, lines_added, lines_removed = self._create_diff_and_stats(
                    previous_content,
                    new_content,
                )

            # Calculate word/char counts
            word_count = (
                precomputed_word_count
                if precomputed_word_count is not None
                else count_words(new_content)
            )
            char_count = len(new_content)

            # Create version
            version = FileVersion(
                file_id=file_id,
                project_id=file.project_id,
                version_number=version_number,
                content=content,
                is_base_version=is_base,
                word_count=word_count,
                char_count=char_count,
                change_type=change_type,
                change_source=change_source,
                change_summary=change_summary,
                lines_added=lines_added,
                lines_removed=lines_removed,
            )

            session.add(version)
            if not commit:
                session.flush()
                return version

            try:
                session.commit()
                session.refresh(version)
                return version
            except IntegrityError as err:
                session.rollback()
                if attempt >= MAX_CREATE_VERSION_RETRIES:
                    raise ValueError(
                        "Failed to create version due to concurrent updates. Please retry."
                    ) from err
                logger.warning(
                    "Version number conflict detected, retrying create_version",
                    extra={"file_id": file_id, "attempt": attempt},
                )

        raise ValueError("Failed to create file version")

    def _make_room_for_user_version(self, session: Session, file_id: str, user_id: str) -> None:
        """额度已满时删掉一个最旧的用户版本，给即将写入的新版本腾位。

        一次只腾一个：Pro 到期后超出上限的历史不会被批量删除。没有可删的版本、
        或删除失败（savepoint 已还原历史）时抛 QUOTA_FILE_VERSIONS_EXCEEDED，由调用方
        照常保存正文。调用方必须已持有该文件的写锁。
        """
        allowed, existing_count, max_versions = self.check_user_version_quota(
            session,
            file_id,
            user_id,
            # create_version owns (or participates in) the encompassing transaction. A
            # lazy subscription expiry must be committed with the snapshot, never here.
            commit=False,
        )
        if allowed:
            return

        evicted = False
        try:
            with session.begin_nested():
                evicted = self._evict_oldest_user_version(session, file_id)
        except Exception:
            logger.warning(
                "Failed to evict the oldest user version",
                exc_info=True,
                extra={"file_id": file_id},
            )
        if evicted:
            return

        from core.error_codes import ErrorCode
        from core.error_handler import APIException

        raise APIException(
            error_code=ErrorCode.QUOTA_FILE_VERSIONS_EXCEEDED,
            status_code=402,
            detail=f"Version limit reached ({existing_count}/{max_versions}). Please upgrade your plan.",
        )

    def _evict_oldest_user_version(self, session: Session, file_id: str) -> bool:
        """删除最旧的一个用户版本，其余版本仍逐字可还原；没有可删的返回 False。

        不删被项目快照引用的版本，也不删最新版本（它是新版本 diff 的基准，留着它
        版本号就不会被复用）。增量版本相对「编号更小的上一个现存版本」还原，所以删除前
        先把紧随其后的增量改存全文。
        """
        latest_number = (
            select(func.max(FileVersion.version_number))
            .where(FileVersion.file_id == file_id)
            .scalar_subquery()
        )
        oldest = session.exec(
            select(FileVersion)
            .where(
                FileVersion.file_id == file_id,
                FileVersion.change_source == CHANGE_SOURCE_USER,
                col(FileVersion.snapshot_id).is_(None),
                col(FileVersion.version_number) < latest_number,
            )
            .order_by(col(FileVersion.version_number))
            .limit(1)
        ).first()
        if oldest is None:
            return False

        following = session.exec(
            select(FileVersion)
            .where(
                FileVersion.file_id == file_id,
                col(FileVersion.version_number) > oldest.version_number,
            )
            .order_by(col(FileVersion.version_number))
            .limit(1)
        ).one()
        if not following.is_base_version:
            following.content = self._get_contents_for_versions(session, {file_id: following})[file_id]
            following.is_base_version = True
            session.add(following)
        session.delete(oldest)
        session.flush()
        return True

    def get_versions(
        self,
        session: Session,
        file_id: str,
        limit: int = 50,
        offset: int = 0,
        include_auto_save: bool = False,
        *,
        include_content: bool = True,
    ) -> list[FileVersion]:
        """
        Get version history for a file.

        Args:
            session: Database session
            file_id: ID of the file
            limit: Maximum number of versions to return
            offset: Number of versions to skip
            include_auto_save: Whether to include auto-save versions
            include_content: Load stored bodies/diffs (false for metadata-only lists)

        Returns:
            List of FileVersion objects (newest first)
        """
        query = select(FileVersion).where(FileVersion.file_id == file_id)
        if not include_content:
            query = query.options(defer(cast(InstrumentedAttribute[str], FileVersion.content)))

        if not include_auto_save:
            query = query.where(FileVersion.change_type != CHANGE_TYPE_AUTO_SAVE)

        query = (
            query.order_by(FileVersion.version_number.desc())  # type: ignore[attr-defined]
            .offset(offset)
            .limit(limit)
        )

        return list(session.exec(query).all())

    def get_version(
        self,
        session: Session,
        version_id: str,
        *,
        include_content: bool = True,
    ) -> FileVersion | None:
        """Get a specific version by ID, loading its stored body by default."""
        return session.get(
            FileVersion,
            version_id,
            options=(
                None
                if include_content
                else [defer(cast(InstrumentedAttribute[str], FileVersion.content))]
            ),
        )

    def get_version_by_number(
        self, session: Session, file_id: str, version_number: int
    ) -> FileVersion | None:
        """Get a file's version by its per-file version number."""
        return session.exec(
            select(FileVersion).where(
                FileVersion.file_id == file_id,
                FileVersion.version_number == version_number,
            )
        ).first()

    def get_latest_version(
        self,
        session: Session,
        file_id: str,
        *,
        include_content: bool = True,
    ) -> FileVersion | None:
        """Get the latest version, loading its stored body by default."""
        query = select(FileVersion).where(FileVersion.file_id == file_id)
        if not include_content:
            query = query.options(
                defer(cast(InstrumentedAttribute[str], FileVersion.content))
            )
        query = (
            query.order_by(FileVersion.version_number.desc())  # type: ignore[attr-defined]
            .limit(1)
        )
        return session.exec(query).first()

    def find_coalescible_user_version_with_prev(
        self,
        session: Session,
        file: File,
        *,
        pre_save_content: str | None,
        now: datetime | None = None,
    ) -> tuple[FileVersion | None, str | None]:
        """返回 ``(可合并的最新版本, 上一个版本正文)``；不可合并时返回 ``(None, None)``。

        对于 delta 版本，在校验最新内容的过程中只回放一次基准+增量链，同时捕获
        上一个现存版本的正文，避免 ``amend_latest_user_version`` 重复查库与回放。
        """
        window = user_version_coalesce_window_seconds()
        if window <= 0:
            return None, None

        latest = self.get_latest_version(session, file.id)
        if latest is None:
            return None, None
        if latest.change_source != CHANGE_SOURCE_USER or latest.change_type != CHANGE_TYPE_EDIT:
            return None, None
        if latest.snapshot_id is not None:
            return None, None

        current_time = normalize_datetime_to_utc(now or utcnow())
        started_at = normalize_datetime_to_utc(latest.created_at)
        if current_time - started_at >= timedelta(seconds=window):
            return None, None

        # Snapshot rows are legacy; this keeps versions they reference from being amended.
        later_snapshot = session.exec(
            select(Snapshot.id)
            .where(
                Snapshot.project_id == file.project_id,
                col(Snapshot.created_at) >= latest.created_at,
            )
            .limit(1)
        ).first()
        if later_snapshot is not None:
            return None, None

        latest_content, prev_content = self._reconstruct_version_and_prev(session, latest)
        # file.content 此时已是本次要保存的新正文；L 已经等于它时改写是空操作，
        # 也不会抹掉任何历史（避免再建一条内容相同的版本）。
        if latest_content not in (pre_save_content or "", file.content or ""):
            return None, None

        return latest, prev_content

    def find_coalescible_user_version(
        self,
        session: Session,
        file: File,
        *,
        pre_save_content: str | None,
        now: datetime | None = None,
    ) -> FileVersion | None:
        """返回可以吸收本次手动保存的最新版本；不可合并时返回 None。"""
        version, _ = self.find_coalescible_user_version_with_prev(
            session,
            file,
            pre_save_content=pre_save_content,
            now=now,
        )
        return version

    def amend_latest_user_version(
        self,
        session: Session,
        version: FileVersion,
        new_content: str,
        *,
        previous_content: str | None = None,
        word_count: int | None = None,
        verified_latest: bool = False,
    ) -> FileVersion:
        """把新正文改写进最新的用户版本（不新建版本、不占额度）。

        base 版本直接存全文；delta 版本相对上一个现存版本的内容重新算 diff
        （最旧的版本会给新版本腾位，编号不保证连续）。
        word/char 计数和行增删统计一并按「上一个版本 -> 新正文」重算；
        created_at 保持窗口起点，所以连续保存不会无限续期同一个版本。
        只负责 flush，事务由调用方（持锁的 update_file）提交。
        """
        if not verified_latest:
            latest = self.get_latest_version(session, version.file_id)
            if latest is None or latest.id != version.id:
                raise ValueError("Only the latest file version can be amended")

        if previous_content is None:
            previous = session.exec(
                select(FileVersion)
                .where(
                    FileVersion.file_id == version.file_id,
                    col(FileVersion.version_number) < version.version_number,
                )
                .order_by(col(FileVersion.version_number).desc())
                .limit(1)
            ).first()
            previous_content = (
                self._get_contents_for_versions(session, {version.file_id: previous})[version.file_id]
                if previous is not None
                else ""
            )

        if version.is_base_version:
            version.content = new_content
            version.lines_added, version.lines_removed = self._calculate_diff_stats(
                previous_content,
                new_content,
            )
        else:
            version.content, version.lines_added, version.lines_removed = (
                self._create_diff_and_stats(previous_content, new_content)
            )
        version.word_count = word_count if word_count is not None else count_words(new_content)
        version.char_count = len(new_content)
        session.add(version)
        session.flush()
        return version

    def _reconstruct_version_and_prev(
        self, session: Session, target: FileVersion
    ) -> tuple[str, str | None]:
        """Reconstruct ``target`` and (when cheap) the version before it in 1 pass."""
        if target.is_base_version:
            prev = "" if target.version_number <= 1 else None
            return target.content, prev

        base = session.exec(
            select(FileVersion)
            .where(
                col(FileVersion.file_id) == target.file_id,
                col(FileVersion.is_base_version).is_(True),
                col(FileVersion.version_number) <= target.version_number,
            )
            .order_by(col(FileVersion.version_number).desc())
            .limit(1)
        ).first()
        content = base.content if base else ""
        start_ver = (base.version_number + 1) if base else 1

        if start_ver < target.version_number:
            prior_deltas = session.exec(
                select(FileVersion.content)
                .where(
                    col(FileVersion.file_id) == target.file_id,
                    col(FileVersion.is_base_version).is_(False),
                    col(FileVersion.version_number) >= start_ver,
                    col(FileVersion.version_number) < target.version_number,
                )
                .order_by(col(FileVersion.version_number))
            ).all()
            for delta_content in prior_deltas:
                content = self._apply_diff(content, delta_content)

        prev_content = content
        latest_content = self._apply_diff(prev_content, target.content)
        return latest_content, prev_content

    def get_content_at_version(
        self, session: Session, file_id: str, version_number: int
    ) -> str:
        """
        Reconstruct content at a specific version.

        This may require applying diffs from the nearest base version.

        Args:
            session: Database session
            file_id: ID of the file
            version_number: Version number to retrieve

        Returns:
            Content at the specified version
        """
        # Get the target version
        target = session.exec(
            select(FileVersion).where(
                FileVersion.file_id == file_id,
                FileVersion.version_number == version_number,
            )
        ).first()

        if not target:
            raise VersionNotFoundError(f"Version {version_number} not found for file {file_id}")

        return self._get_contents_for_versions(session, {file_id: target})[file_id]

    def _get_contents_for_versions(
        self, session: Session, targets: Mapping[str, FileVersion]
    ) -> dict[str, str]:
        """Replay already-selected targets, one per file, without per-file SQL.

        Full bases need no query. A delta target reads its nearest base and the chain
        after it in ONE statement, as plain columns: a concurrent save may evict the
        oldest version and turn the next delta into a base, so separate statements (or
        rows already loaded in this session) could pair a base with the wrong deltas.
        Chunking bounds query predicates, not the number of files.
        """
        contents = {file_id: target.content for file_id, target in targets.items() if target.is_base_version}
        deltas = [(file_id, target) for file_id, target in targets.items() if not target.is_base_version]
        for offset in range(0, len(deltas), CONTENT_RECONSTRUCTION_BATCH_SIZE):
            chunk = deltas[offset:offset + CONTENT_RECONSTRUCTION_BATCH_SIZE]
            target_bounds = or_(*(
                and_(col(FileVersion.file_id) == file_id, col(FileVersion.version_number) <= target.version_number)
                for file_id, target in chunk
            ))
            base_numbers = (
                select(FileVersion.file_id, func.max(col(FileVersion.version_number)).label("number"))
                .where(col(FileVersion.is_base_version).is_(True), target_bounds)
                .group_by(col(FileVersion.file_id))
                .subquery()
            )
            chain = session.exec(
                select(
                    FileVersion.file_id,
                    FileVersion.version_number,
                    FileVersion.is_base_version,
                    FileVersion.content,
                )
                .outerjoin(base_numbers, col(FileVersion.file_id) == base_numbers.c.file_id)
                .where(
                    target_bounds,
                    col(FileVersion.version_number) >= func.coalesce(base_numbers.c.number, 1),
                )
                .order_by(col(FileVersion.file_id), col(FileVersion.version_number))
            ).all()
            replayed: dict[str, int] = {}
            for file_id, number, is_base, stored in chain:
                contents[file_id] = stored if is_base else self._apply_diff(contents.get(file_id, ""), stored)
                replayed[file_id] = number
            for file_id, target in chunk:
                if replayed.get(file_id) != target.version_number:
                    raise VersionNotFoundError(f"Version {target.version_number} not found for file {file_id}")
        return contents

    def compare_versions(
        self,
        session: Session,
        file_id: str,
        version1: int,
        version2: int,
    ) -> dict[str, Any]:
        """
        Compare two versions of a file.

        Args:
            session: Database session
            file_id: ID of the file
            version1: First version number (older)
            version2: Second version number (newer)

        Returns:
            Dict with comparison data including unified diff
        """
        v1 = self.get_version_by_number(session, file_id, version1)
        if v1 is None:
            raise VersionNotFoundError(f"Version {version1} not found for file {file_id}")
        v2 = v1 if version1 == version2 else self.get_version_by_number(session, file_id, version2)
        if v2 is None:
            raise VersionNotFoundError(f"Version {version2} not found for file {file_id}")
        content1 = self._get_contents_for_versions(session, {file_id: v1})[file_id]
        content2 = content1 if version1 == version2 else self._get_contents_for_versions(session, {file_id: v2})[file_id]

        # Generate unified diff
        diff_lines = list(
            difflib.unified_diff(
                content1.splitlines(keepends=True),
                content2.splitlines(keepends=True),
                fromfile=f"v{version1}",
                tofile=f"v{version2}",
                lineterm="",
            )
        )

        # Generate HTML diff for display
        html_diff = self._generate_html_diff(content1, content2)

        # Structured rows already encode the same splitlines comparison used
        # for counts; do not run a third SequenceMatcher just for statistics.
        lines_added = sum(line["type"] == "added" for line in html_diff)
        lines_removed = sum(line["type"] == "removed" for line in html_diff)

        return {
            "file_id": file_id,
            "version1": {
                "number": version1,
                "created_at": v1.created_at.isoformat(),
                "change_type": v1.change_type,
                "change_source": v1.change_source,
                "word_count": v1.word_count,
            },
            "version2": {
                "number": version2,
                "created_at": v2.created_at.isoformat(),
                "change_type": v2.change_type,
                "change_source": v2.change_source,
                "word_count": v2.word_count,
            },
            "unified_diff": "".join(diff_lines),
            "html_diff": html_diff,
            "stats": {
                "lines_added": lines_added,
                "lines_removed": lines_removed,
                "word_diff": v2.word_count - v1.word_count,
            },
        }

    def rollback_to_version(
        self,
        session: Session,
        file_id: str,
        version_number: int,
        user_id: str,
        *,
        expected_updated_at: datetime | None = None,
        expected_after_content_sha256: str | None = None,
        restore_title: str | None = None,
        expected_current_title: str | None = None,
    ) -> tuple[File, FileVersion | None, bool]:
        """
        Rollback a file to a previous version.

        Creates a new version with the old content (doesn't delete history).
        When the live content is non-empty and differs from the latest version,
        it is first saved as a system backup version ("Before restoring version
        N", not counted against the user's quota) in the same transaction; if
        that backup fails, the restore is aborted with a 500 and nothing changes.

        Args:
            session: Database session
            file_id: ID of the file
            version_number: Version number to rollback to
            user_id: User ID for quota checking
            expected_updated_at: Optional exact post-edit token for immutable undo
            expected_after_content_sha256: Optional digest of the content that
                edit produced. Only consulted when the token differs: a file
                whose live content is byte-identical to that edit's result
                (for example after a later edit was undone) is not stale.

        Returns:
            Tuple of (updated File, optional new FileVersion,
            version_quota_exceeded). When user version quota is full and no old
            version can make room, the content is still restored without a snapshot.
        """
        # 回滚同样是「读旧内容 -> 整篇覆盖 File.content」的用户侧写入，由 PostgreSQL
        # FOR NO KEY UPDATE 行锁与 agent 的 edit_file 走同一条串行化通道。
        with contextlib.nullcontext():
            file = session.exec(
                select(File).where(File.id == file_id).with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            ).first()
            if not file or file.is_deleted:
                raise FileLookupNotFoundError(f"File {file_id} not found")

            if expected_updated_at is not None:
                current = normalize_datetime_to_utc(file.updated_at)
                expected = normalize_datetime_to_utc(expected_updated_at)
                # 令牌变了但正文与这次修改的结果逐字相同（后面那次修改已被撤销）时不算过期；
                # 正文只要有任何不同，仍按并发冲突拒绝。
                content_unchanged = (
                    expected_after_content_sha256 is not None
                    and content_sha256(file.content) == expected_after_content_sha256
                )
                if current != expected and not content_unchanged:
                    from core.error_codes import ErrorCode
                    from core.error_handler import APIException

                    raise APIException(
                        error_code=ErrorCode.RESOURCE_CONFLICT,
                        status_code=409,
                        detail={
                            "reason": "stale_write",
                            "file_id": file.id,
                            "current_updated_at": current.isoformat(),
                            "base_updated_at": expected.isoformat(),
                        },
                    )

            content = self.get_content_at_version(session, file_id, version_number)

            # 覆盖正文之前，先把「还没进历史」的当前正文存成一个系统备份版本。
            # 否则用户手动改过、又恰好没形成版本（合并窗口外的额度已满、或旧客户端
            # 跳过版本）的正文，一次恢复就永久丢了。备份不占用户额度；备份失败时
            # 整体放弃这次恢复，正文保持不变——宁可恢复失败，也不能丢稿。
            self._backup_unversioned_content_before_restore(
                session,
                file,
                restored_content=content,
                version_number=version_number,
            )

            # Update file content (and restore pre-replace chapter title when undoing a renamed write_chapter card)
            if expected_updated_at is not None and restore_title:
                from models.file_model import validate_file_title
                from utils.title_sequence import resolve_persisted_sequence_order

                candidate_title = restore_title.replace("\x00", "").strip()
                cleaned_restore_title: str | None = None
                if candidate_title:
                    with contextlib.suppress(ValueError):
                        validate_file_title(candidate_title)
                        cleaned_restore_title = candidate_title
                title_unmodified_since_card = current == expected or (
                    isinstance(expected_current_title, str)
                    and bool(expected_current_title.strip())
                    and file.title == expected_current_title.strip()
                )
                if (
                    cleaned_restore_title is not None
                    and cleaned_restore_title != file.title
                    and title_unmodified_since_card
                ):
                    clash = session.exec(
                        select(File.id).where(
                            File.project_id == file.project_id,
                            File.parent_id == file.parent_id,
                            File.title == cleaned_restore_title,
                            File.is_deleted.is_(False),
                            File.id != file.id,
                        )
                    ).first()
                    if clash is None:
                        file.title = cleaned_restore_title
                        with contextlib.suppress(ValueError):
                            file.order = resolve_persisted_sequence_order(
                                file.order,
                                title=cleaned_restore_title,
                                metadata=file.get_metadata(),
                                file_type=file.file_type,
                            )

            file.content = content
            file.updated_at = advance_timestamp(file.updated_at, now=utcnow())
            session.add(file)

            # Restoration itself is never blocked. The audit snapshot still
            # belongs to the user's quota, though; otherwise repeated rollbacks
            # can create unlimited full base rows.
            version_quota_exceeded = False
            new_version: FileVersion | None = None
            try:
                with session.begin_nested():
                    new_version = self.create_version(
                        session=session,
                        file_id=file_id,
                        new_content=content,
                        change_type=CHANGE_TYPE_RESTORE,
                        change_source=CHANGE_SOURCE_USER,
                        change_summary=f"Restored to version {version_number}",
                        force_base=True,
                        user_id=user_id,
                        commit=False,
                    )
            except Exception as exc:
                new_version = None
                version_quota_exceeded = is_version_quota_exceeded(exc)
                if not version_quota_exceeded:
                    logger.warning(
                        "Failed to create rollback snapshot; restored content will persist",
                        exc_info=True,
                        extra={"file_id": file_id, "version_number": version_number},
                    )

            session.commit()
            session.refresh(file)

        return file, new_version, version_quota_exceeded

    def backup_unversioned_content(
        self,
        session: Session,
        file_id: str,
        current_content: str | None,
        *,
        change_summary: str,
        unless_equal_to: str | None = None,
    ) -> FileVersion | None:
        """覆盖正文之前，把「还没进历史」的当前正文存成系统备份版本。

        恢复历史版本（rollback_to_version）和 AI 覆盖（agent 的 update_file /
        edit_file）共用这一条规则，不要在别处另写一份：

        - 当前正文去掉空白后为空，或等于 ``unless_equal_to``（这次写入会写回同样
          的内容）时不备份；
        - 当前正文等于最新版本的内容（没有版本按空串算）时不备份——它已经在
          历史里了，同一份正文不会被备份两次；
        - 否则建 ``change_type=edit``、``change_source=system`` 的 base 版本，
          ``skip_quota=True``：系统来源本来就不计入用户额度，额度满时照样备份。

        调用方必须已持有该文件的写锁，并在同一事务里随后覆盖正文；这里只 flush
        不 commit。失败时直接抛出，失败策略由调用方决定：恢复路径中止恢复
        （宁可恢复失败也不丢稿），AI 写入路径在 savepoint 里吞掉异常、照常写入。
        """
        current = current_content or ""
        if not current.strip():
            return None
        if unless_equal_to is not None and current == unless_equal_to:
            return None

        latest = self.get_latest_version(session, file_id)
        latest_content = (
            self._get_contents_for_versions(session, {file_id: latest})[file_id]
            if latest is not None
            else ""
        )
        if latest_content == current:
            return None

        return self.create_version(
            session=session,
            file_id=file_id,
            new_content=current,
            change_type=CHANGE_TYPE_EDIT,
            change_source=CHANGE_SOURCE_SYSTEM,
            change_summary=change_summary,
            force_base=True,
            skip_quota=True,
            commit=False,
        )

    def _backup_unversioned_content_before_restore(
        self,
        session: Session,
        file: File,
        *,
        restored_content: str,
        version_number: int,
    ) -> FileVersion | None:
        """恢复前备份当前正文；无需备份时返回 None，备份失败抛 500 并回滚事务。"""
        try:
            return self.backup_unversioned_content(
                session,
                file.id,
                file.content,
                change_summary=before_restore_summary(version_number),
                unless_equal_to=restored_content,
            )
        except Exception as exc:
            session.rollback()
            logger.error(
                "Failed to back up current content before restore; restore aborted",
                exc_info=True,
                extra={"file_id": file.id, "version_number": version_number},
            )
            from core.error_codes import ErrorCode
            from core.error_handler import APIException

            raise APIException(
                error_code=ErrorCode.VERSION_RESTORE_FAILED,
                status_code=500,
                detail="Could not back up the current text before restoring; nothing was changed.",
            ) from exc

    def get_version_count(
        self,
        session: Session,
        file_id: str,
        include_auto_save: bool = True,
        change_source: str | None = None,
    ) -> int:
        """
        Get total number of versions for a file.

        Args:
            change_source: 只统计该来源（user/ai/system）的版本；None 表示不过滤。
                配额判定必须传 CHANGE_SOURCE_USER，否则 AI/系统写入的版本会占用
                用户的 per-file 版本额度。
        """
        query = select(func.count(FileVersion.id)).where(FileVersion.file_id == file_id)  # type: ignore[arg-type]

        if not include_auto_save:
            query = query.where(FileVersion.change_type != CHANGE_TYPE_AUTO_SAVE)

        if change_source is not None:
            query = query.where(FileVersion.change_source == change_source)

        result = session.exec(query).one()
        return int(result or 0)

    def get_user_version_limit(self, session: Session, user_id: str, *, commit: bool = True) -> int:
        """该用户的套餐为每个文件保留多少个用户版本；-1 表示不限。"""
        plan = quota_service.get_user_plan(session, user_id, commit=commit)
        # 与 /plans、后台卡片同一个解析：缺键时用该套餐自己的默认值（Pro 为 100）。
        return quota_service.get_plan_feature(plan, "file_versions_per_file", 10)

    def check_user_version_quota(
        self,
        session: Session,
        file_id: str,
        user_id: str,
        *,
        commit: bool = True,
    ) -> tuple[bool, int, int]:
        """
        用户在该文件上的版本额度。用满时由 create_version 删掉一个旧版本腾位，
        这里只负责计数。

        Returns:
            (是否还有额度, 已占用的用户版本数, 计划上限；-1 表示不限)

        ``commit=False`` keeps lazy subscription-expiry writes inside the
        caller's transaction. Standalone checks retain the historical
        service-owned behavior by default.
        """
        max_versions = self.get_user_version_limit(session, user_id, commit=commit)
        if max_versions == -1:
            return True, 0, -1

        existing_count = self.get_version_count(
            session,
            file_id,
            change_source=CHANGE_SOURCE_USER,
        )
        return existing_count < max_versions, existing_count, max_versions

    # Private helper methods

    def _create_diff_and_stats(
        self, old_content: str, new_content: str
    ) -> tuple[str, int, int]:
        """Create unified diff JSON and (lines_added, lines_removed) in a single SequenceMatcher pass."""
        old_lines = old_content.splitlines(keepends=True)
        new_lines = new_content.splitlines(keepends=True)
        matcher = difflib.SequenceMatcher(None, old_lines, new_lines)

        diff: list[str] = []
        started = False
        added = 0
        removed = 0
        for group in matcher.get_grouped_opcodes(3):
            if not started:
                started = True
                diff.append("--- \n")
                diff.append("+++ \n")
            first, last = group[0], group[-1]
            file1_range = difflib._format_range_unified(first[1], last[2])
            file2_range = difflib._format_range_unified(first[3], last[4])
            diff.append(f"@@ -{file1_range} +{file2_range} @@\n")
            for tag, i1, i2, j1, j2 in group:
                if tag == "equal":
                    for line in old_lines[i1:i2]:
                        diff.append(" " + line)
                    continue
                if tag in {"replace", "delete"}:
                    removed += i2 - i1
                    for line in old_lines[i1:i2]:
                        diff.append("-" + line)
                if tag in {"replace", "insert"}:
                    added += j2 - j1
                    for line in new_lines[j1:j2]:
                        diff.append("+" + line)

        if "\r" in old_content or "\r" in new_content:
            added, removed = self._calculate_diff_stats(old_content, new_content)
        else:
            old_no_eof_nl = bool(old_content) and not old_content.endswith("\n")
            new_no_eof_nl = bool(new_content) and not new_content.endswith("\n")
            if old_no_eof_nl or new_no_eof_nl:
                # Re-count only opcodes where EOF newline absence could split an equal line;
                # keeps 100% parity with splitlines() without running a 2nd full-file matcher.
                added = 0
                removed = 0
                for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                    if tag == "equal":
                        continue
                    if tag == "delete":
                        removed += i2 - i1
                    elif tag == "insert":
                        added += j2 - j1
                    elif tag == "replace":
                        if i2 == len(old_lines) or j2 == len(new_lines):
                            hunk_added, hunk_removed = self._calculate_diff_stats(
                                "".join(old_lines[i1:i2]),
                                "".join(new_lines[j1:j2]),
                            )
                            added += hunk_added
                            removed += hunk_removed
                        else:
                            removed += i2 - i1
                            added += j2 - j1

        return json.dumps(diff), added, removed

    def _create_diff(self, old_content: str, new_content: str) -> str:
        """Create a diff between two contents (stored as JSON)."""
        diff = list(
            difflib.unified_diff(
                old_content.splitlines(keepends=True),
                new_content.splitlines(keepends=True),
            )
        )
        return json.dumps(diff)

    def _apply_diff(self, content: str, diff_json: str) -> str:
        """Apply a diff to content to get new content."""
        try:
            diff_lines = json.loads(diff_json)
        except json.JSONDecodeError:
            # If diff is not valid JSON, assume it's raw content
            return diff_json

        if not diff_lines:
            return content

        # Parse unified diff and apply
        lines = content.splitlines(keepends=True)
        result_lines = []
        line_idx = 0
        in_hunk = False

        for line in diff_lines:
            # Parse hunk header (in-hunk content lines always start with
            # " ", "-" or "+", so "@@" here is unambiguous)
            if line.startswith("@@"):
                in_hunk = True
                # Extract line numbers from @@ -start,count +start,count @@
                match = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
                if match:
                    old_start = int(match.group(1)) - 1  # 0-indexed

                    # Add unchanged lines before this hunk
                    while line_idx < old_start and line_idx < len(lines):
                        result_lines.append(lines[line_idx])
                        line_idx += 1
                continue

            # File headers ("---"/"+++") only appear before the first hunk;
            # inside a hunk the same prefixes can be real content (e.g. a
            # removed "---" separator line becomes "----"), so header
            # skipping must stop once the first hunk starts
            if not in_hunk:
                continue

            # Process diff content
            if line.startswith("-"):
                # Line removed - skip it in original
                line_idx += 1
            elif line.startswith("+"):
                # Line added - add to result
                result_lines.append(line[1:])
            elif line.startswith(" "):
                # Context line - copy from original
                if line_idx < len(lines):
                    result_lines.append(lines[line_idx])
                    line_idx += 1
            else:
                # Unknown line type, add as-is
                if line_idx < len(lines):
                    result_lines.append(lines[line_idx])
                    line_idx += 1

        # Add remaining lines
        while line_idx < len(lines):
            result_lines.append(lines[line_idx])
            line_idx += 1

        return "".join(result_lines)

    def _calculate_diff_stats(
        self, old_content: str, new_content: str
    ) -> tuple[int, int]:
        """Calculate lines added and removed."""
        old_lines = old_content.splitlines()
        new_lines = new_content.splitlines()

        matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
        added = 0
        removed = 0

        for op, i1, i2, j1, j2 in matcher.get_opcodes():
            if op == "replace":
                removed += i2 - i1
                added += j2 - j1
            elif op == "delete":
                removed += i2 - i1
            elif op == "insert":
                added += j2 - j1

        return added, removed

    def _generate_html_diff(self, old_content: str, new_content: str) -> list[dict]:
        """
        Generate structured diff data for HTML rendering.

        Returns a list of diff operations for the frontend to render.
        """
        old_lines = old_content.splitlines()
        new_lines = new_content.splitlines()

        matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
        result = []

        for op, i1, i2, j1, j2 in matcher.get_opcodes():
            if op == "equal":
                for i in range(i1, i2):
                    result.append({
                        "type": "equal",
                        "old_line": i + 1,
                        "new_line": j1 + (i - i1) + 1,
                        "content": old_lines[i],
                    })
            elif op == "replace":
                # Show removed lines
                for i in range(i1, i2):
                    result.append({
                        "type": "removed",
                        "old_line": i + 1,
                        "new_line": None,
                        "content": old_lines[i],
                    })
                # Show added lines
                for j in range(j1, j2):
                    result.append({
                        "type": "added",
                        "old_line": None,
                        "new_line": j + 1,
                        "content": new_lines[j],
                    })
            elif op == "delete":
                for i in range(i1, i2):
                    result.append({
                        "type": "removed",
                        "old_line": i + 1,
                        "new_line": None,
                        "content": old_lines[i],
                    })
            elif op == "insert":
                for j in range(j1, j2):
                    result.append({
                        "type": "added",
                        "old_line": None,
                        "new_line": j + 1,
                        "content": new_lines[j],
                    })

        return result


# Singleton instance
_file_version_service: FileVersionService | None = None


def get_file_version_service() -> FileVersionService:
    """Get singleton file version service instance."""
    global _file_version_service
    if _file_version_service is None:
        _file_version_service = FileVersionService()
    return _file_version_service
