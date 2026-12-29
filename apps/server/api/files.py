"""
File management API endpoints.

Provides REST API for the unified File model used by the AI agent.
"""
import contextlib
import json
import logging
import os
import threading
from collections.abc import Collection, Iterator, Mapping
from datetime import datetime
from functools import cached_property
from typing import Annotated, Any, Literal, NamedTuple

from fastapi import APIRouter, Body, Depends, Form, Header, Query, Response, UploadFile
from fastapi import File as FastAPIFile
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer, load_only
from sqlmodel import Session, col, select

from config.datetime_utils import advance_timestamp, normalize_datetime_to_utc, utcnow
from config.project_templates import (
    detect_project_language_from_folders,
    get_template_folder_title,
)
from core.error_codes import ErrorCode
from core.error_handler import APIException
from core.http_etag import (
    apply_conditional_headers,
    build_conditional_headers,
    build_not_modified_response,
    format_weak_etag,
    if_none_match_matches,
    weak_etag_from_hash,
)
from core.i18n import canonical_language, resolve_user_language
from core.messages import get_message
from core.project_access import verify_project_ownership
from database import get_session
from models import (
    ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED,
    ACTIVATION_EVENT_FIRST_FILE_SAVED,
    File,
    Project,
    User,
)
from models.file_model import MAX_FILE_TITLE_LENGTH
from models.file_version import (
    CHANGE_SOURCE_USER,
    CHANGE_TYPE_AI_EDIT,
    CHANGE_TYPE_AUTO_SAVE,
    CHANGE_TYPE_CREATE,
    CHANGE_TYPE_EDIT,
    CHANGE_TYPE_RESTORE,
)
from services.core.auth_service import get_current_active_user
from services.features.activation_event_service import activation_event_service
from services.features.file_version_service import get_file_version_service, is_version_quota_exceeded
from services.features.friction_service import record_draft_import_friction
from services.file_tree_rules import (
    MAX_FILE_ORDER,
    FileRestoreConflictError,
    FileRestoreNotFoundError,
    ParentNotFoundError,
    begin_file_creation_savepoint,
    load_file_for_write,
    load_live_subtree_postorder,
    lock_project_for_files,
    place_uploaded_chapters,
    resolve_new_file_order,
    restore_deleted_file,
    validate_parent_assignment,
)
from services.manuscript_split import (
    is_inside_one_chapter,
    read_title,
    renumber_chapters,
    split_lone_heading,
    split_manuscript,
)
from utils.logger import get_logger, log_with_context
from utils.text_metrics import count_words
from utils.title_sequence import (
    build_sequence_sort_key,
    extract_sequence_number,
    extract_sequence_number_with_metadata,
    resolve_persisted_sequence_order,
    title_without_file_name,
    validate_persisted_file_order,
)

logger = get_logger(__name__)


router = APIRouter(prefix="/api/v1", tags=["files"])


# ==================== Material Upload Constants ====================
MATERIAL_MAX_CHARS = 2_000_000  # 单文件最大 200 万字，与导入正文相同
MATERIAL_MAX_BYTES = 8_000_000  # 8MB hard byte cap
ALLOWED_EXTENSIONS = {".txt", ".md"}  # 纯文本；.md 与导入正文一样按纯文本读，不解析 Markdown
MATERIAL_AUTO_SPLIT_TRIGGER_CHARS = 20_000  # Auto-split long uploads above this size
MATERIAL_AUTO_SPLIT_MAX_CHARS = 20_000  # Keep each generated snippet manageable
MATERIAL_MAX_CHAPTER_SNIPPETS = 2_000  # Above this the "chapters" are numbered lines: split by length instead

# ==================== Draft Upload Constants ====================
DRAFT_MAX_CHARS = 2_000_000          # 单文件最大 200 万字
DRAFT_MAX_BYTES = 8_000_000          # 单文件 8MB：200 万字的 UTF-8 中文约 6MB，字数上限先生效
DRAFT_CHAPTER_MAX_CHARS = 500_000    # 拆分后单章最大 50 万字：没识别到标题的整本书不会变成一个超大文件
DRAFT_MAX_CHAPTERS = 5_000           # 单次导入最多拆出的章数：排序的耗时随章数平方增长
DRAFT_HEADING_MAX_CHARS = 60         # 章节标题接在文件名后面，最长显示 60 字
DRAFT_MAX_FILES = 20                 # 单次最多 20 个文件
ALLOWED_DRAFT_EXTENSIONS = {".txt", ".md"}

VALID_CHANGE_TYPES = {
    CHANGE_TYPE_CREATE,
    CHANGE_TYPE_EDIT,
    CHANGE_TYPE_AI_EDIT,
    CHANGE_TYPE_RESTORE,
    CHANGE_TYPE_AUTO_SAVE,
}


def _decode_uploaded_text(raw_bytes: bytes) -> str | None:
    """
    Text of an uploaded .txt / .md file, or None when no supported encoding fits.

    Strict on purpose: dropping or replacing the bytes that do not fit turns a GBK
    manuscript with one damaged byte into junk that looks like a successful upload.
    """
    is_utf16 = raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff"))
    for encoding in ("utf-16",) if is_utf16 else ("utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
        # Big5 also decodes as GB18030, into text full of private-use characters.
        if encoding == "gb18030" and sum("\ue000" <= char <= "\uf8ff" for char in text) * 100 > len(text):
            return None
        return text
    return None


def _split_content_by_length(content: str, max_chars: int = MATERIAL_AUTO_SPLIT_MAX_CHARS) -> list[str]:
    """Split long content into chunks while preferring newline boundaries."""
    if len(content) <= max_chars:
        return [content]

    chunks: list[str] = []
    start = 0
    total_length = len(content)

    while start < total_length:
        end = min(start + max_chars, total_length)

        if end < total_length:
            # Prefer cutting at a recent newline for better readability.
            search_start = start + int(max_chars * 0.6)
            newline_pos = content.rfind("\n", search_start, end)
            if newline_pos > start:
                end = newline_pos + 1

        piece = content[start:end].strip()
        if piece:
            chunks.append(piece)
        start = end

    return chunks


def _truncate_title(title: str, max_length: int = 80) -> str:
    normalized = " ".join((title or "").split())
    if len(normalized) <= max_length:
        return normalized
    return normalized[: max_length - 1].rstrip() + "…"


_MATERIAL_UPLOAD_FALLBACKS: dict[str, tuple[str, str]] = {
    "zh": ("素材", "第 {i} 部分"),
    "zh-TW": ("素材", "第 {i} 部分"),
    "en": ("material", "Part {i}"),
    "id": ("referensi", "Bagian {i}"),
    "pt": ("material", "Parte {i}"),
    "es": ("material", "Parte {i}"),
    "ja": ("資料", "パート {i}"),
    "ko": ("자료", "파트 {i}"),
    "vi": ("tư liệu", "Phần {i}"),
}


def _material_upload_fallbacks(lang: str | None) -> tuple[str, str]:
    if not isinstance(lang, str) or not lang.strip():
        return _MATERIAL_UPLOAD_FALLBACKS["en"]
    resolved = canonical_language(lang) or "en"
    return _MATERIAL_UPLOAD_FALLBACKS.get(resolved, _MATERIAL_UPLOAD_FALLBACKS["en"])


def _build_upload_snippets(
    base_title: str,
    content: str,
    *,
    lang: str | None = None,
) -> list[tuple[str, str]]:
    """
    Build snippet list (title, content) for uploaded material.

    Strategy:
    1. Short content -> keep as a single snippet.
    2. Long content -> try chapter-based split first.
    3. If no chapter structure (or far too many "chapters") -> split by length.
    """
    fallback_title, fallback_part_tpl = _material_upload_fallbacks(lang)
    normalized_base_title = _truncate_title(base_title.strip() or fallback_title)

    if len(content) <= MATERIAL_AUTO_SPLIT_TRIGGER_CHARS:
        return [(normalized_base_title, content)]

    sections = split_manuscript(content)
    snippets: list[tuple[str, str]] = []

    if 0 < len(sections) <= MATERIAL_MAX_CHAPTER_SNIPPETS:
        for section_index, section in enumerate(sections, start=1):
            chapter_label = _truncate_title(
                section.heading.label if section.heading else fallback_part_tpl.format(i=section_index),
                60,
            )
            chapter_title_base = f"{normalized_base_title} - {chapter_label}"

            sub_chunks = _split_content_by_length(section.raw, MATERIAL_AUTO_SPLIT_MAX_CHARS)
            if len(sub_chunks) == 1:
                snippets.append((chapter_title_base, sub_chunks[0]))
            else:
                total_sub = len(sub_chunks)
                for sub_index, sub_chunk in enumerate(sub_chunks, start=1):
                    snippets.append(
                        (f"{chapter_title_base} ({sub_index}/{total_sub})", sub_chunk)
                    )
    else:
        parts = _split_content_by_length(content, MATERIAL_AUTO_SPLIT_MAX_CHARS)
        if len(parts) == 1:
            snippets.append((normalized_base_title, parts[0]))
        else:
            total_parts = len(parts)
            for idx, part in enumerate(parts, start=1):
                snippets.append((f"{normalized_base_title} ({idx}/{total_parts})", part))

    return snippets or [(normalized_base_title, content)]


_DRAFT_UPLOAD_FALLBACKS: dict[str, tuple[str, str]] = {
    "zh": ("正文", "章节"),
    "zh-TW": ("正文", "章節"),
    "en": ("Draft", "Chapter"),
    "id": ("Naskah", "Bab"),
    "pt": ("Manuscrito", "Capítulo"),
    "es": ("Manuscrito", "Capítulo"),
    "ja": ("下書き", "章"),
    "ko": ("초고", "회차"),
    "vi": ("Bản thảo", "Chương"),
}


def _draft_upload_fallbacks(lang: str | None) -> tuple[str, str]:
    from core.i18n import canonical_language

    resolved = "zh" if (not lang or not lang.strip()) else (canonical_language(lang) or "en")
    return _DRAFT_UPLOAD_FALLBACKS.get(resolved, _DRAFT_UPLOAD_FALLBACKS["en"])


class _ExistingDraft(NamedTuple):
    file_id: str
    order: int
    number: int | None
    label: str  # The title without the name of the file it was imported from.
    metadata: dict[str, Any]


class ExistingChapters:
    """The drafts a folder has before a file is imported into it. Read once, when first needed."""

    def __init__(self, session: Session, project_id: str, parent_id: str) -> None:
        self._session = session
        self._in_folder = (
            File.project_id == project_id,
            File.parent_id == parent_id,
            File.file_type == "draft",
            File.is_deleted.is_(False),
        )
        self._added: list[_ExistingDraft] = []

    @cached_property
    def _stored(self) -> list["_ExistingDraft"]:
        rows = self._session.exec(select(File.id, File.order, File.title, File.file_metadata).where(*self._in_folder))
        return [
            _ExistingDraft(
                file_id,
                order,
                extract_sequence_number_with_metadata(title, metadata, file_type="draft"),
                title_without_file_name(title, metadata) or "",
                metadata,
            )
            for file_id, order, title, raw in rows
            for metadata in [_metadata_dict(raw)]
        ]

    def add(self, draft: File, number: int | None) -> None:
        metadata = draft.get_metadata()
        label = title_without_file_name(draft.title, metadata) or ""
        self._added.append(_ExistingDraft(draft.id, draft.order, number, label, metadata))

    def numbered_siblings(self) -> list[tuple[int, int]]:
        """(Order in the file tree, chapter number) of each draft that has a number."""
        return [
            (draft.order or draft.number, draft.number)
            for draft in (*self._stored, *self._added)
            if draft.number is not None
        ]

    def next_order(self) -> int:
        return max((draft.order for draft in (*self._stored, *self._added)), default=0) + 1

    def by_number(self, kind: str) -> dict[int, tuple[str, str]]:
        """File id and heading by chapter number, for chapters counted in the same unit."""
        found: dict[int, tuple[str, str]] = {}
        for draft in (*self._stored, *self._added):
            heading = read_title(draft.label)
            number = heading.number if heading and heading.kind == kind else None
            if number is None and kind == "章":
                number = draft.metadata.get("chapter_number")
            if isinstance(number, int):
                found[number] = (draft.file_id, heading.title if heading else "")
        return found

    def has_same_text(self, contents: Mapping[str, str]) -> bool:
        """Whether any of these files (new text by file id) already has that text."""
        ids = [file_id for file_id, content in contents.items() if content.strip()]
        for start in range(0, len(ids), 100):
            stored = self._session.exec(select(File.id, File.content).where(File.id.in_(ids[start : start + 100])))
            # Line ends and blank lines around the text depend on how it was imported or typed.
            if any(
                (content or "").replace("\r\n", "\n").strip() == contents[file_id].strip() for file_id, content in stored
            ):
                return True
        return False


def _metadata_dict(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw) if raw else None
    except ValueError:
        parsed = None
    return parsed if isinstance(parsed, dict) else {}


class DraftChapter(NamedTuple):
    title: str
    content: str
    number: int | None  # For ordering, in whatever unit the headings count.
    chapter_number: int | None
    # The author's heading, when the import gave the chapter another number.
    original_heading: str | None = None


def _title_with_heading(file_name: str, heading: str) -> str:
    """"第二卷 第1章" and "第1章 起" make "第二卷 第1章 起"; names with nothing in common are both kept."""
    if heading in file_name:
        return file_name
    named, label = read_title(file_name), read_title(heading)
    if named and label and not named.volume and (named.kind, named.number) == (label.kind, label.number):
        return heading  # "第四章 离去" in 第4章.txt
    shared = next((size for size in range(len(heading), 2, -1) if file_name.endswith(heading[:size])), 0)
    return file_name + heading[shared:] if shared else f"{file_name} - {heading}"


def _build_draft_chapters(
    base_title: str,
    content: str,
    lang: str = "zh",
    existing: "ExistingChapters | None" = None,
) -> list[DraftChapter]:
    """
    Build draft chapter list from uploaded novel text.
    Splits by chapter headings ONLY — no length-based splitting.
    No chapters = entire content as a single draft.

    A file that starts again at a number the target folder already has continues after the
    ``existing`` chapters, unless it is the same manuscript imported once more.
    """
    fallback_draft, fallback_chapter = _draft_upload_fallbacks(lang)
    normalized = _truncate_title(base_title.strip() or fallback_draft)

    sections = split_manuscript(content)
    whole_file = DraftChapter(
        normalized,
        content,
        extract_sequence_number(normalized),
        extract_sequence_number(normalized, unit="章"),
    )
    if sections and is_inside_one_chapter(sections, normalized):
        return [whole_file]
    if not sections:
        # Even without splitting, strip a lone chapter heading if present
        lone = split_lone_heading(content)
        if lone is not None:
            heading, body = lone
            # The heading leaves the text, so the title has to name it.
            title = _title_with_heading(normalized, heading.label)
            if len(title) <= MAX_FILE_TITLE_LENGTH:
                return [DraftChapter(title, body, heading.number, heading.chapter_number)]
        return [whole_file]

    def number_chapters(taken: Collection[int]) -> list[DraftChapter]:
        renumbered = renumber_chapters([section.heading for section in sections], taken)
        return [
            DraftChapter(
                f"{normalized} - {_truncate_title(heading.label if heading else fallback_chapter, DRAFT_HEADING_MAX_CHARS)}",
                # A heading too long for the title stays in the text.
                f"{section.heading.label}\n\n{section.text}"
                if section.heading and len(" ".join(section.heading.label.split())) > DRAFT_HEADING_MAX_CHARS
                else section.text,
                heading.number if heading else None,
                heading.chapter_number if heading else None,
                section.heading.label if section.heading and heading != section.heading else None,
            )
            for section, heading in zip(sections, renumbered, strict=True)
        ]

    chapters = number_chapters(())
    first = next((section.heading for section in sections if section.heading and section.heading.number), None)
    if existing is None or first is None:
        return chapters
    taken = existing.by_number(first.kind)
    continued = number_chapters(taken)
    if continued == chapters:
        return chapters
    # The same manuscript once more, revised or not, keeps its numbers.
    same_number = [
        (*taken[chapter.number], section.heading.title, section.text)
        for section, chapter in zip(sections, chapters, strict=True)
        if section.heading and chapter.number in taken
    ]
    same_titles = {title for _, title, new_title, _ in same_number if title and title == new_title}
    if (same_titles and len(same_titles) * 2 >= len(same_number)) or existing.has_same_text(
        {file_id: text for file_id, _, _, text in same_number}
    ):
        return chapters
    return continued


# Request/Response schemas
def _reject_embedded_nul(value: str | None) -> str | None:
    """Reject text PostgreSQL cannot store without otherwise normalizing it."""
    if value is not None and "\x00" in value:
        raise PydanticCustomError(
            "nul_character",
            "text must not contain NUL characters",
        )
    return value


class FileCreate(BaseModel):
    """Request body for creating a file."""
    title: str = Field(max_length=MAX_FILE_TITLE_LENGTH)
    file_type: str = "document"
    content: str = ""
    parent_id: str | None = None
    order: int = Field(default=0, le=MAX_FILE_ORDER)
    metadata: dict | None = None

    _validate_text_fields = field_validator("title", "content")(_reject_embedded_nul)


class FileUpdate(BaseModel):
    """Request body for updating a file."""
    # 上限只在改名时检查（见 update_file）：历史长标题的文件只改正文仍要能保存。
    title: str | None = None
    content: str | None = None
    word_count: int | None = Field(
        default=None,
        ge=0,
        description="Optional precomputed word count for draft/script content updates.",
    )
    parent_id: str | None = None
    order: int | None = Field(default=None, le=MAX_FILE_ORDER)
    metadata: dict | None = None
    change_type: Literal["create", "edit", "ai_edit", "restore", "auto_save"] | None = None
    change_source: Literal["user", "ai", "system"] | None = Field(
        default=None,
        description=(
            "Deprecated client hint retained for compatibility. Authenticated "
            "PUT versions are attributed to the user; use change_type for intent."
        ),
    )
    change_summary: str | None = None
    skip_version: bool = Field(
        default=False,
        description=(
            "Deprecated wire-compatibility flag. Content changes are always "
            "versioned: consecutive manual edits coalesce into the latest user "
            "version inside USER_VERSION_COALESCE_WINDOW_SECONDS."
        ),
    )
    base_revision: int | None = Field(
        default=None,
        ge=1,
        description=(
            "单调递增整型乐观锁令牌：客户端加载这份正文时拿到的 revision。"
            "优先于 base_updated_at 校验；服务端当前 revision 与之不等时返回 409。"
        ),
    )
    base_updated_at: datetime | None = Field(
        default=None,
        description=(
            "兼容旧客户端的乐观并发令牌：客户端加载这份正文时拿到的 updated_at。"
            "仅在未传 base_revision 时生效。"
        ),
    )

    _validate_text_fields = field_validator("title", "content")(_reject_embedded_nul)


class MoveFileRequest(BaseModel):
    """Request body for moving a file to a new parent."""
    target_parent_id: str | None = None


class ReorderFilesRequest(BaseModel):
    """Request body for reordering files within a parent."""
    ordered_ids: list[str]


class FileResponse(BaseModel):
    """Response model for a file."""
    id: str
    project_id: str
    title: str
    content: str
    file_type: str
    parent_id: str | None
    order: int
    file_metadata: str | None
    revision: int = Field(default=1, description="单调递增乐观锁修订号")
    created_at: datetime
    updated_at: datetime
    version_quota_exceeded: bool = Field(
        default=False,
        description=(
            "本次保存因版本额度已满而未生成版本快照。正文本身已保存成功——"
            "版本额度限制的是历史深度，不应该把用户的正文保存整体判负。"
        ),
    )

    model_config = ConfigDict(from_attributes=True)


_FILE_REFRESH_WITHOUT_CONTENT_ATTRS: tuple[str, ...] = (
    "id",
    "project_id",
    "title",
    "file_type",
    "parent_id",
    "order",
    "file_metadata",
    "revision",
    "created_at",
    "updated_at",
)


def _build_file_response(
    file: File,
    *,
    include_content: bool = True,
    version_quota_exceeded: bool = False,
) -> FileResponse:
    """Construct FileResponse without triggering deferred File.content loads when excluded."""
    return FileResponse(
        id=file.id,
        project_id=file.project_id,
        title=file.title,
        content=file.content if include_content else "",
        file_type=file.file_type,
        parent_id=file.parent_id,
        order=file.order,
        file_metadata=file.file_metadata,
        revision=file.revision,
        created_at=file.created_at,
        updated_at=file.updated_at,
        version_quota_exceeded=version_quota_exceeded,
    )


def _resolve_change_type(change_type: str | None) -> str:
    if change_type is None:
        return CHANGE_TYPE_EDIT
    if change_type not in VALID_CHANGE_TYPES:
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR,
            status_code=400,
            detail=f"Invalid change_type: {change_type}",
        )
    return change_type


def _load_file_for_write(
    session: Session,
    file_id: str,
    *,
    defer_content: bool = False,
) -> File | None:
    return load_file_for_write(session, file_id, defer_content=defer_content)


_stale_write_conflict_lock = threading.Lock()
_stale_write_conflict_counts: dict[str, int] = {}


def _record_stale_write_conflict(change_type: str) -> int:
    """Increment process-wide 409 stale_write counters and return the total."""
    with _stale_write_conflict_lock:
        _stale_write_conflict_counts[change_type] = (
            _stale_write_conflict_counts.get(change_type, 0) + 1
        )
        return sum(_stale_write_conflict_counts.values())


def get_stale_write_conflict_metrics() -> dict[str, Any]:
    """Return a snapshot of process-wide 409 stale_write counts."""
    with _stale_write_conflict_lock:
        by_change_type = dict(_stale_write_conflict_counts)
    return {
        "total": sum(by_change_type.values()),
        "by_change_type": by_change_type,
    }


def reset_stale_write_conflict_metrics() -> None:
    """Reset in-memory 409 stale_write conflict counters (for tests)."""
    with _stale_write_conflict_lock:
        _stale_write_conflict_counts.clear()


def _assert_not_stale_write(
    file: File,
    base_updated_at: datetime | None,
    *,
    base_revision: int | None = None,
    change_type: str = CHANGE_TYPE_EDIT,
) -> None:
    """
    乐观并发校验：客户端提交的是「整篇正文快照」，纯加锁挡不住丢更新——
    锁只保证串行，陈旧快照照样会在拿到锁之后原样覆盖别人刚写完的内容。

    优先比对单调整型 revision（无时钟回拨/微秒撞车/时区序列化歧义）；
    旧客户端未传 base_revision 时退回到 base_updated_at 比较，并在 409 detail
    中一并返回 current_revision，便于前端平滑收敛到单一 revision 状态机。
    """
    current_revision = file.revision if isinstance(file.revision, int) and file.revision >= 1 else 1
    current = normalize_datetime_to_utc(file.updated_at)

    if base_revision is not None:
        if current_revision == base_revision:
            return

        process_conflict_count = _record_stale_write_conflict(change_type)
        log_with_context(
            logger,
            logging.WARNING,
            "Editor save conflict 409",
            event="editor_save_conflict_409",
            project_id=file.project_id,
            file_id=file.id,
            change_type=change_type,
            reason="stale_write",
            base_revision=base_revision,
            current_revision=current_revision,
            process_conflict_count=process_conflict_count,
        )

        detail: dict[str, Any] = {
            "reason": "stale_write",
            "file_id": file.id,
            "current_content": file.content or "",
            "current_revision": current_revision,
            "base_revision": base_revision,
            "current_updated_at": current.isoformat(),
        }
        if base_updated_at is not None:
            detail["base_updated_at"] = normalize_datetime_to_utc(base_updated_at).isoformat()

        raise APIException(
            error_code=ErrorCode.RESOURCE_CONFLICT,
            status_code=409,
            detail=detail,
        )

    if base_updated_at is None:
        return

    base = normalize_datetime_to_utc(base_updated_at)
    if current <= base:
        return

    process_conflict_count = _record_stale_write_conflict(change_type)
    log_with_context(
        logger,
        logging.WARNING,
        "Editor save conflict 409",
        event="editor_save_conflict_409",
        project_id=file.project_id,
        file_id=file.id,
        change_type=change_type,
        reason="stale_write",
        current_revision=current_revision,
        stale_delta_ms=max(0, int((current - base).total_seconds() * 1000)),
        process_conflict_count=process_conflict_count,
    )

    raise APIException(
        error_code=ErrorCode.RESOURCE_CONFLICT,
        status_code=409,
        detail={
            "reason": "stale_write",
            "file_id": file.id,
            "current_content": file.content or "",
            "current_revision": current_revision,
            "current_updated_at": current.isoformat(),
            "base_updated_at": base.isoformat(),
        },
    )


def _validate_parent_assignment(
    session: Session,
    project_id: str,
    parent_id: str | None,
    *,
    moving_file_id: str | None = None,
    refresh_parent: bool = False,
) -> str | None:
    """
    Validate parent assignment invariants for file hierarchy operations.

    - parent must exist, be active, and belong to project
    - parent must be a folder
    - moving file cannot be assigned into its own descendant chain

    规则本身不在这里实现：唯一权威版本在 services/file_tree_rules.py，
    Agent 工具层（agent/tools/file_ops/crud.py）复用的是同一份。本函数只负责
    把 ValueError 翻译成 REST 契约要求的 error_code——历史上两个入口各写一遍
    校验，agent 那份漏了「parent 必须是 folder」，才有了 AI 写的章节在文件树里
    消失的缺陷。
    """
    try:
        return validate_parent_assignment(
            session,
            project_id,
            parent_id,
            moving_file_id=moving_file_id,
            refresh_parent=refresh_parent,
        )
    except ParentNotFoundError as exc:
        raise APIException(
            error_code=ErrorCode.FILE_NOT_FOUND,
            status_code=400,
        ) from exc
    except ValueError as exc:
        # 非 folder / 成环：沿用既有的 VALIDATION_ERROR，保持前端与既有测试不变
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR,
            status_code=400,
        ) from exc


def _recover_upload_folder(
    session: Session, folder: File, project_id: str, *, commit: bool,
) -> File:
    """Recover a canonical upload folder, preserving a live no-op's token.

    `commit=False` requires the caller's Project SHARE gate and transaction.
    Helper-owned mode must not contain unrelated pending writes: it takes the
    Project gate before the File lock and commits even if a waiter finds that
    another creator already restored the folder.
    """
    if folder.project_id != project_id or folder.file_type != "folder":
        raise APIException(error_code=ErrorCode.VALIDATION_ERROR, status_code=400)
    if not folder.is_deleted:
        return folder

    if commit:
        lock_project_for_files(session, project_id)
    fresh = _load_file_for_write(session, folder.id)
    if not fresh or fresh.project_id != project_id or fresh.file_type != "folder":
        raise APIException(error_code=ErrorCode.VALIDATION_ERROR, status_code=400)
    if fresh.is_deleted:
        fresh.is_deleted = False
        fresh.deleted_at = None
        fresh.updated_at = advance_timestamp(fresh.updated_at, now=utcnow())
        session.add(fresh)
        session.flush()
    if commit:
        session.commit()
    session.refresh(fresh)
    return fresh


def _detect_project_folder_lang(
    session: Session,
    project_id: str,
    *,
    fallback_lang: str | None = None,
) -> tuple[str, str | None]:
    """Detect a project's canonical UI locale from its existing root folders across all 9 locales."""
    project = session.get(Project, project_id)
    project_type = project.project_type if project else None
    effective_fallback = (
        (canonical_language(fallback_lang) or "en")
        if isinstance(fallback_lang, str) and fallback_lang.strip()
        else "zh"
    )
    root_titles = list(
        session.exec(
            select(File.title)
            .where(File.project_id == project_id)
            .where(File.file_type == "folder")
            .where(col(File.parent_id).is_(None))
            .where(File.is_deleted.is_(False))
        ).all()
    )
    detected = detect_project_language_from_folders(
        root_titles,
        project_type=project_type,
        fallback_lang=effective_fallback,
    )
    return detected or effective_fallback, project_type


def _ensure_material_folder(
    session: Session,
    project_id: str,
    *,
    commit: bool = True,
    fallback_lang: str | None = None,
) -> File:
    """
    Ensure the canonical material folder exists for upload workflows.

    Legacy non-novel projects may not have this folder pre-created. With
    `commit=False`, the caller owns the Project SHARE gate and transaction;
    helper-owned mode commits its mutation and must not contain unrelated writes.
    """
    material_folder_id = f"{project_id}-material-folder"
    material_folder = session.get(File, material_folder_id, populate_existing=True)

    if material_folder:
        return _recover_upload_folder(session, material_folder, project_id, commit=commit)

    if commit:
        lock_project_for_files(session, project_id)

    project_lang, project_type = _detect_project_folder_lang(
        session,
        project_id,
        fallback_lang=fallback_lang,
    )
    material_title = get_template_folder_title(
        "material-folder",
        project_type=project_type,
        lang=project_lang,
    )

    material_folder = File(
        id=material_folder_id,
        project_id=project_id,
        title=material_title,
        file_type="folder",
        parent_id=None,
        order=2,
    )
    try:
        with begin_file_creation_savepoint(session):
            session.add(material_folder)
            session.flush()
    except IntegrityError:
        # Concurrent create: revalidate/recover the authoritative winning row.
        existing = session.get(File, material_folder_id, populate_existing=True)
        if not existing:
            raise
        existing = _recover_upload_folder(session, existing, project_id, commit=False)
        if commit:
            session.commit()
            session.refresh(existing)
        return existing

    if commit:
        session.commit()
    session.refresh(material_folder)
    return material_folder


def _ensure_draft_folder(
    session: Session,
    project_id: str,
    *,
    commit: bool = True,
    fallback_lang: str | None = None,
) -> File:
    """Ensure the draft/script folder; transaction ownership matches material."""
    draft_folder_id = f"{project_id}-draft-folder"
    draft_folder = session.get(File, draft_folder_id, populate_existing=True)

    if draft_folder:
        return _recover_upload_folder(session, draft_folder, project_id, commit=commit)

    # Check for script-folder fallback (screenplay projects use "script" instead of "draft")
    script_folder_id = f"{project_id}-script-folder"
    script_folder = session.get(File, script_folder_id, populate_existing=True)
    if (
        script_folder
        and script_folder.project_id == project_id
        and script_folder.file_type == "folder"
    ):
        return _recover_upload_folder(session, script_folder, project_id, commit=commit)

    if commit:
        lock_project_for_files(session, project_id)

    project_lang, project_type = _detect_project_folder_lang(
        session,
        project_id,
        fallback_lang=fallback_lang,
    )
    draft_title = get_template_folder_title(
        "draft-folder",
        project_type=project_type,
        lang=project_lang,
    )

    draft_folder = File(
        id=draft_folder_id,
        project_id=project_id,
        title=draft_title,
        file_type="folder",
        parent_id=None,
        order=3,
    )
    try:
        with begin_file_creation_savepoint(session):
            session.add(draft_folder)
            session.flush()
    except IntegrityError:
        existing = session.get(File, draft_folder_id, populate_existing=True)
        if not existing:
            raise
        existing = _recover_upload_folder(session, existing, project_id, commit=False)
        if commit:
            session.commit()
            session.refresh(existing)
        return existing

    if commit:
        session.commit()
    session.refresh(draft_folder)
    return draft_folder


# ==================== File CRUD ====================

@router.get("/projects/{project_id}/files", response_model=list[FileResponse])
def get_files(
    project_id: str,
    file_type: str | None = Query(None, description="Filter by file type"),
    parent_id: str | None = Query(None, description="Filter by parent ID"),
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session)
):
    """
    Get all files for a project.

    Optionally filter by file_type and/or parent_id.
    Returns files in order.
    """
    # Check project ownership
    verify_project_ownership(project_id, current_user, session)

    query = (
        select(File)
        .options(
            load_only(
                File.id,
                File.project_id,
                File.title,
                File.content,
                File.file_type,
                File.parent_id,
                File.order,
                File.file_metadata,
                File.revision,
                File.created_at,
                File.updated_at,
            )
        )
        .where(File.project_id == project_id, File.is_deleted.is_(False))
    )

    if file_type:
        query = query.where(File.file_type == file_type)

    if parent_id is not None:
        query = query.where(File.parent_id == parent_id)

    query = query.order_by(File.order.asc(), col(File.created_at).desc())  # type: ignore[attr-defined]

    return session.exec(query).all()


def _normalize_etag_timestamp_iso(value: datetime | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    return normalize_datetime_to_utc(value).isoformat()


def _build_file_etag(revision: int | None, updated_at: datetime | str | None) -> str:
    rev = revision if isinstance(revision, int) and revision >= 1 else 1
    return format_weak_etag(f"r{rev}:{_normalize_etag_timestamp_iso(updated_at)}")


def _build_file_tree_etag(
    *,
    project_id: str,
    include_content: bool,
    file_count: int,
    max_revision: int,
    sum_revision: int,
    max_updated_at: datetime | str | None,
) -> str:
    fingerprint = (
        f"ft:{project_id}:{int(include_content)}:{file_count}:"
        f"{max_revision}:{sum_revision}:{_normalize_etag_timestamp_iso(max_updated_at)}"
    )
    return weak_etag_from_hash(fingerprint)


def _load_file_tree_fingerprint(
    session: Session,
    project_id: str,
) -> tuple[int, int, int, datetime | str | None]:
    row = session.exec(
        select(
            func.count(File.id),
            func.coalesce(func.max(File.revision), 0),
            func.coalesce(func.sum(File.revision), 0),
            func.max(File.updated_at),
        ).where(
            File.project_id == project_id,
            File.is_deleted.is_(False),
        )
    ).one()
    return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0), row[3]


@router.get("/files/{file_id}", response_model=FileResponse)
def get_file(
    file_id: str,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
):
    """Get a specific file by ID."""
    if if_none_match:
        # Lightweight metadata query avoids loading TOAST File.content on 304 hits.
        meta_row = session.exec(
            select(File.project_id, File.is_deleted, File.revision, File.updated_at).where(
                File.id == file_id
            )
        ).first()
        if not meta_row or meta_row[1]:
            raise APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404)
        verify_project_ownership(meta_row[0], current_user, session)
        etag = _build_file_etag(meta_row[2], meta_row[3])
        if if_none_match_matches(if_none_match, etag):
            return build_not_modified_response(etag)

    file = session.get(File, file_id)
    if not file or file.is_deleted:
        raise APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404)

    # Check project ownership
    verify_project_ownership(file.project_id, current_user, session)

    apply_conditional_headers(response, _build_file_etag(file.revision, file.updated_at))
    return file


@router.post("/projects/{project_id}/files", response_model=FileResponse)
def create_file(
    project_id: str,
    file_data: FileCreate,
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session)
):
    """Create a new file in a project."""
    # Check project ownership
    verify_project_ownership(project_id, current_user, session)
    lock_project_for_files(session, project_id)
    verify_project_ownership(project_id, current_user, session)

    normalized_parent_id = _validate_parent_assignment(
        session,
        project_id,
        file_data.parent_id,
        refresh_parent=True,
    )

    # Serialize metadata
    metadata_str = json.dumps(file_data.metadata) if file_data.metadata else None

    # Infer order when caller did not explicitly provide one.
    # NOTE: `FileCreate.order` has a default (0). We must use `model_fields_set`
    # to distinguish "explicitly set to 0" vs "omitted".
    try:
        resolved_order = resolve_new_file_order(
            session,
            project_id,
            normalized_parent_id,
            title=file_data.title,
            metadata=file_data.metadata,
            file_type=file_data.file_type,
            requested_order=file_data.order if "order" in file_data.model_fields_set else None,
        )
    except ValueError as exc:
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR, status_code=400, message=str(exc),
        ) from exc

    file = File(
        project_id=project_id,
        title=file_data.title,
        content=file_data.content,
        file_type=file_data.file_type,
        parent_id=normalized_parent_id,
        order=resolved_order,
        file_metadata=metadata_str,
    )

    session.add(file)
    get_file_version_service().create_initial_version(session, file)
    session.commit()
    session.refresh(file)


    return file


def _reject_renamed_title_too_long(
    new_title: str | None,
    current_title: str,
    *,
    lang: str = "zh",
) -> None:
    if new_title is not None and new_title != current_title and len(new_title) > MAX_FILE_TITLE_LENGTH:
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR,
            status_code=422,
            detail=get_message("file_title_too_long", lang).format(max_length=MAX_FILE_TITLE_LENGTH),
        )


@router.put("/files/{file_id}", response_model=FileResponse)
def update_file(
    file_id: str,
    file_data: FileUpdate,
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
    accept_language: Annotated[str | None, Header(alias="Accept-Language")] = None,
    include_content: Annotated[
        bool,
        Query(description="Whether to include full file content in the response (default: true)"),
    ] = True,
):
    """Update an existing file."""
    # 请求参数校验必须先于任何写入：change_type/change_source 非法时若等到正文
    # commit 之后才抛 400，就又是一次「内容其实已保存却提示失败」的误导性失败。
    change_type = _resolve_change_type(file_data.change_type)
    # 这是带 Bearer token 的用户侧 PUT；客户端可以描述 AI 审阅意图，但不能决定
    # 持久化版本的可信来源。否则伪造 ai/system 会同时绕过配额闸门和 user 行计数。
    # AI 审阅语义由 change_type=ai_edit 保留，版本来源与 POST /versions 一样钉死 user。
    change_source = CHANGE_SOURCE_USER
    change_summary = file_data.change_summary or "File updated"

    content_changed = False
    version_quota_exceeded = False

    if "parent_id" in file_data.model_fields_set:
        # Structural writers lock Project before File.
        target = session.exec(
            select(File).options(defer(File.content)).where(File.id == file_id)
        ).first()
        if not target or target.is_deleted:
            raise APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404)
        verify_project_ownership(target.project_id, current_user, session)
        lock_project_for_files(session, target.project_id, exclusive=True)

    # PostgreSQL FOR NO KEY UPDATE row lock in _load_file_for_write serializes with agent edits.
    with contextlib.nullcontext():
        defer_content = not include_content and file_data.content is None
        file = _load_file_for_write(session, file_id, defer_content=defer_content)
        if not file or file.is_deleted:
            raise APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404)

        # Check project ownership
        verify_project_ownership(file.project_id, current_user, session)

        # 陈旧写入检测：必须在拿到锁、读到最新行之后做，否则校验的是过期快照。
        _assert_not_stale_write(
            file,
            file_data.base_updated_at,
            base_revision=file_data.base_revision,
            change_type=change_type,
        )

        if file_data.title is not None and file_data.title != file.title and len(file_data.title) > MAX_FILE_TITLE_LENGTH:
            resolved_lang = resolve_user_language(session, current_user.id, accept_language)
            _reject_renamed_title_too_long(file_data.title, file.title, lang=resolved_lang)
        prospective_title = file_data.title if file_data.title is not None else file.title
        if file_data.content is not None:
            pre_save_content = file.content
            prospective_content = file_data.content
            content_changed = file_data.content != pre_save_content
        else:
            pre_save_content = ""
            prospective_content = ""
            content_changed = False
        prospective_parent_id = file.parent_id
        if "parent_id" in file_data.model_fields_set:
            prospective_parent_id = _validate_parent_assignment(
                session,
                file.project_id,
                file_data.parent_id,
                moving_file_id=file.id,
                refresh_parent=True,
            )

        existing_metadata: dict[str, Any] = {}
        if file.file_metadata:
            try:
                parsed = json.loads(file.file_metadata)
                if isinstance(parsed, dict):
                    existing_metadata = parsed
            except Exception:
                existing_metadata = {}

        updated_metadata: dict[str, Any] | None = None

        if file_data.metadata is not None:
            updated_metadata = {**existing_metadata, **file_data.metadata}

        computed_word_count: int | None = None
        if content_changed:
            computed_word_count = count_words(prospective_content)

        if content_changed and file.file_type in {"draft", "script"}:
            if updated_metadata is None:
                updated_metadata = dict(existing_metadata)

            # Don't override explicit user-provided metadata payload.
            user_supplied_word_count = (
                file_data.metadata is not None
                and "word_count" in file_data.metadata
            )
            if not user_supplied_word_count:
                resolved_word_count = (
                    int(file_data.word_count)
                    if file_data.word_count is not None
                    else computed_word_count
                )
                assert resolved_word_count is not None
                updated_metadata["word_count"] = max(0, resolved_word_count)

        prospective_metadata = json.dumps(updated_metadata) if updated_metadata is not None else file.file_metadata
        prospective_order = file.order

        if (
            file_data.order is not None
            or file_data.title is not None
            or file_data.metadata is not None
        ):
            effective_metadata = updated_metadata if updated_metadata is not None else existing_metadata
            effective_raw_order = file_data.order if file_data.order is not None else file.order
            try:
                prospective_order = resolve_persisted_sequence_order(
                    effective_raw_order,
                    title=prospective_title,
                    metadata=effective_metadata,
                    file_type=file.file_type,
                )
            except ValueError as exc:
                raise APIException(
                    error_code=ErrorCode.VALIDATION_ERROR, status_code=400, message=str(exc),
                ) from exc

        if prospective_title != file.title:
            file.title = prospective_title
        if content_changed:
            file.content = prospective_content
        if computed_word_count is not None:
            file._precomputed_word_count = (prospective_content, computed_word_count)  # type: ignore[attr-defined]
        file.parent_id = prospective_parent_id
        file.file_metadata = prospective_metadata
        file.order = prospective_order

        file.updated_at = advance_timestamp(file.updated_at, now=utcnow())

        # per-file 版本额度限制的是历史深度，不该把用户的正文保存整体判负：额度满时
        # create_version 删掉一个最旧的用户版本腾位；腾不出来才跳过版本快照，正文照存，
        # 并在响应里显式告诉前端（version_quota_exceeded）。
        file_version_service = get_file_version_service()
        # skip_version 只为兼容旧客户端保留：正文有变化时一律「合并或新建」版本。
        # 旧编辑器对 ≤10 字的改动发 skip_version，结果这些小改动永远进不了历史，
        # 下一次恢复就会把它们冲掉。现在连续的手动编辑在时间窗内合并进同一个版本，
        # 历史不会被小改动刷屏，也不会漏掉任何一次保存。
        create_version_needed = content_changed
        if content_changed and change_type == CHANGE_TYPE_EDIT:
            coalesce_target, prev_content = (
                file_version_service.find_coalescible_user_version_with_prev(
                    session, file, pre_save_content=pre_save_content
                )
            )
            if coalesce_target is not None:
                try:
                    # 合并改写已有版本，不占新额度，额度已满也照常进行。
                    with session.begin_nested():
                        file_version_service.amend_latest_user_version(
                            session,
                            coalesce_target,
                            file.content,
                            previous_content=prev_content,
                            word_count=computed_word_count,
                            verified_latest=True,
                        )
                    create_version_needed = False
                except Exception as e:
                    log_with_context(
                        logger,
                        logging.WARNING,
                        "Failed to coalesce save into latest user version; creating a new version",
                        error=str(e),
                        file_id=file.id,
                        version_number=coalesce_target.version_number,
                        operation="update_file_coalesce_version",
                    )

        if create_version_needed:
            try:
                # A savepoint preserves the product contract that snapshot
                # failures do not block content saves, while the outer locked
                # transaction still commits content and a successful snapshot
                # atomically.
                with session.begin_nested():
                    file_version_service.create_version(
                        session=session,
                        file_id=file.id,
                        new_content=file.content,
                        change_type=change_type,
                        change_source=change_source,
                        change_summary=change_summary,
                        user_id=current_user.id,
                        quota_source=CHANGE_SOURCE_USER,
                        commit=False,
                        precomputed_word_count=computed_word_count,
                    )
            except Exception as e:
                version_quota_exceeded = is_version_quota_exceeded(e)
                log_with_context(
                    logger,
                    logging.INFO if version_quota_exceeded else logging.WARNING,
                    "File version quota reached, saving content without a version snapshot"
                    if version_quota_exceeded
                    else "Failed to create file version after content update",
                    error=str(e),
                    user_id=current_user.id,
                    file_id=file.id,
                    operation="update_file_create_version",
                )

        if content_changed and change_source == CHANGE_SOURCE_USER and change_type != CHANGE_TYPE_AI_EDIT and file.file_type in {"draft", "script"} and file.content.strip():
            from services.first_work_service import record_first_work_action

            record_first_work_action(session, current_user.id, file.project_id, "manual_write")
        session.commit()
        if include_content:
            session.refresh(file)
        else:
            session.refresh(file, attribute_names=_FILE_REFRESH_WITHOUT_CONTENT_ATTRS)
        response = _build_file_response(
            file,
            include_content=include_content,
            version_quota_exceeded=version_quota_exceeded,
        )

    if content_changed:
        if change_source == CHANGE_SOURCE_USER:
            activation_event_service.record_once_best_effort(
                session,
                user_id=current_user.id,
                event_name=ACTIVATION_EVENT_FIRST_FILE_SAVED,
                project_id=response.project_id,
                event_metadata={
                    "file_id": response.id,
                    "file_type": response.file_type,
                },
            )

        if change_type == CHANGE_TYPE_AI_EDIT:
            activation_event_service.record_once_best_effort(
                session,
                user_id=current_user.id,
                event_name=ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED,
                project_id=response.project_id,
                event_metadata={
                    "file_id": response.id,
                    "file_type": response.file_type,
                },
            )

    return response


@router.delete("/files/{file_id}")
def delete_file(
    file_id: str,
    recursive: bool = Query(False, description="Delete children recursively"),
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session)
):
    """Delete a file."""
    log_with_context(
        logger,
        logging.INFO,
        "Deleting file",
        user_id=current_user.id,
        file_id=file_id,
        recursive=recursive,
    )

    file = session.exec(
        select(File).options(defer(File.content)).where(File.id == file_id)
    ).first()
    if not file:
        log_with_context(
            logger,
            logging.WARNING,
            "Attempted to delete non-existent file",
            user_id=current_user.id,
            file_id=file_id,
        )
        raise APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404)

    # Check project ownership
    verify_project_ownership(file.project_id, current_user, session)

    lock_project_for_files(session, file.project_id, exclusive=True)
    with contextlib.nullcontext():
        file = _load_file_for_write(session, file_id, defer_content=True)
        if not file:
            raise APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404)
        verify_project_ownership(file.project_id, current_user, session)

        deleted_files: list[File] = []

        if recursive:
            # Delete all children recursively
            deleted_files = _delete_recursive(session, file)
        else:
            now = utcnow()
            deleted_files = [file]
            # Soft delete: mark as deleted instead of removing from database
            file.is_deleted = True
            file.deleted_at = now
            file.updated_at = advance_timestamp(file.updated_at, now=now)

        # Commit expires ORM rows in the production Session. Capture index data
        # while loaded; enqueue only after commit succeeds.
        deleted_count = len(deleted_files)
        user_id = current_user.id
        session.commit()

    log_with_context(
        logger,
        logging.INFO,
        "File deleted successfully",
        user_id=user_id,
        file_id=file_id,
        deleted_count=deleted_count,
        recursive=recursive,
    )

    return {"message": "File deleted successfully"}


class RestoreFileRequest(BaseModel):
    chat_message_id: str | None = Field(default=None, max_length=128)
    tool_use_id: str | None = Field(default=None, max_length=128)


@router.post("/files/{file_id}/restore")
def restore_file(
    file_id: str,
    request: RestoreFileRequest | None = Body(default=None),
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Restore a soft-deleted file (and descendants deleted in the same folder action)."""
    try:
        return restore_deleted_file(
            session,
            file_id=file_id,
            user_id=current_user.id,
            verify_ownership=lambda project_id: verify_project_ownership(
                project_id, current_user, session
            ),
            chat_message_id=request.chat_message_id if request else None,
            tool_use_id=request.tool_use_id if request else None,
        )
    except FileRestoreNotFoundError as exc:
        raise APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404) from exc
    except FileRestoreConflictError as exc:
        raise APIException(
            error_code=ErrorCode.RESOURCE_CONFLICT,
            status_code=409,
            detail=str(exc),
        ) from exc


@router.post("/files/{file_id}/move", response_model=FileResponse)
def move_file(
    file_id: str,
    request: MoveFileRequest,
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
    include_content: Annotated[
        bool,
        Query(description="Whether to include full file content in the response (default: true)"),
    ] = True,
):
    """
    Move a file to a new parent folder.

    - Validates that the new parent exists and is a folder
    - Prevents moving a folder into its own descendants
    - Updates parent_id and timestamps
    """
    file = session.exec(
        select(File).options(defer(File.content)).where(File.id == file_id)
    ).first()
    if not file or file.is_deleted:
        raise APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404)

    # Check project ownership
    verify_project_ownership(file.project_id, current_user, session)

    lock_project_for_files(session, file.project_id, exclusive=True)
    with contextlib.nullcontext():
        file = _load_file_for_write(session, file_id, defer_content=not include_content)
        if not file or file.is_deleted:
            raise APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404)
        verify_project_ownership(file.project_id, current_user, session)

        file.parent_id = _validate_parent_assignment(
            session,
            file.project_id,
            request.target_parent_id,
            moving_file_id=file.id,
            refresh_parent=True,
        )
        file.updated_at = advance_timestamp(file.updated_at, now=utcnow())

        session.add(file)
        session.commit()
        if include_content:
            session.refresh(file)
        else:
            session.refresh(file, attribute_names=_FILE_REFRESH_WITHOUT_CONTENT_ATTRS)
        response = _build_file_response(file, include_content=include_content)

    log_with_context(
        logger,
        logging.INFO,
        "File moved successfully",
        user_id=current_user.id,
        file_id=file_id,
        new_parent_id=response.parent_id,
    )

    return response


@router.post("/projects/{project_id}/files/reorder")
def reorder_files(
    project_id: str,
    request: ReorderFilesRequest,
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session)
):
    """
    Reorder files within a parent folder.

    Updates the 'order' field of files based on the provided ordered_ids list.
    All files must belong to the same project and have the same parent.
    """
    # Check project ownership
    verify_project_ownership(project_id, current_user, session)

    if not request.ordered_ids:
        return {"message": "No files to reorder"}

    if len(set(request.ordered_ids)) != len(request.ordered_ids):
        raise APIException(error_code=ErrorCode.VALIDATION_ERROR, status_code=400)

    lock_project_for_files(session, project_id)
    verify_project_ownership(project_id, current_user, session)
    # Lock order is independent of request order; omitted siblings stay untouched.
    query = (
        select(File)
        .options(defer(File.content))
        .where(File.project_id == project_id, File.id.in_(request.ordered_ids))
        .order_by(File.id)
        .with_for_update(key_share=True)
    )
    requested_files = {
        file.id: file
        for file in session.exec(query.execution_options(populate_existing=True)).all()
    }

    # Get all files and validate
    files_to_update = []
    parent_id = None

    # Zero is the legacy unset order; an explicit reorder uses positive ranks.
    for idx, file_id in enumerate(request.ordered_ids, start=1):
        file = requested_files.get(file_id)
        if file is None:
            # Preserve foreign/missing error distinctions without locking a
            # row outside the authorized project. Happy path stays one SELECT.
            file = session.get(File, file_id, populate_existing=True)
        if not file or file.is_deleted:
            raise APIException(
                error_code=ErrorCode.FILE_NOT_FOUND,
                status_code=400
            )

        if file.project_id != project_id:
            raise APIException(
                error_code=ErrorCode.VALIDATION_ERROR,
                status_code=400
            )

        # All files should have the same parent
        if not files_to_update:
            parent_id = file.parent_id
        elif file.parent_id != parent_id:
            raise APIException(
                error_code=ErrorCode.VALIDATION_ERROR,
                status_code=400
            )

        files_to_update.append((file, idx))

    # Resolve the complete batch before changing any attached row.
    resolved_orders = []
    for file, new_order in files_to_update:
        try:
            resolved_order = resolve_persisted_sequence_order(
                new_order,
                title=file.title,
                metadata=file.get_metadata(),
                file_type=file.file_type,
            )
        except ValueError as exc:
            raise APIException(
                error_code=ErrorCode.VALIDATION_ERROR, status_code=400, message=str(exc),
            ) from exc
        resolved_orders.append((file, resolved_order))

    for file, resolved_order in resolved_orders:
        file.order = resolved_order
        file.updated_at = advance_timestamp(file.updated_at, now=utcnow())
        session.add(file)

    session.commit()

    log_with_context(
        logger,
        logging.INFO,
        "Files reordered successfully",
        user_id=current_user.id,
        project_id=project_id,
        parent_id=parent_id,
        file_count=len(files_to_update),
    )

    return {"message": "Files reordered successfully", "count": len(files_to_update)}


def _delete_recursive(session: Session, file: File) -> list[File]:
    """Soft-delete the loaded subtree once each, children before parents."""
    now = utcnow()
    deleted = load_live_subtree_postorder(session, file)
    for item in deleted:
        item.is_deleted = True
        item.deleted_at = now
        item.updated_at = advance_timestamp(item.updated_at, now=now)
    return deleted


# 成环检测原先在这里另写了一份 `_is_descendant`，与 agent 侧的实现同语义不同代码。
# 现已统一到 services/file_tree_rules.is_descendant_of，由
# _validate_parent_assignment 间接调用，本文件不再保留副本。


# ==================== File Tree ====================

def serialize_file_tree_array_json(root_items: list[dict[str, Any]]) -> str:
    """Encode a list of file-tree nodes as a JSON array without recursing through children."""
    chunks = ["["]
    stack: list[tuple[Iterator[dict[str, Any]], bool]] = [(iter(root_items), False)]
    while stack:
        siblings, has_previous = stack[-1]
        try:
            node = next(siblings)
        except StopIteration:
            stack.pop()
            chunks.append("]" if not stack else "]}")
            continue
        if has_previous:
            chunks.append(",")
        stack[-1] = (siblings, True)
        shallow = {key: value for key, value in node.items() if key != "children"}
        chunks.append(json.dumps(
            shallow, ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":"),
        )[:-1])
        chunks.append(',"children":[')
        stack.append((iter(node["children"]), False))
    return "".join(chunks)


def _serialize_file_tree_json(root_items: list[dict[str, Any]]) -> str:
    """Encode the existing tree shape without recursing through children."""
    return f'{{"tree":{serialize_file_tree_array_json(root_items)}}}'


def _build_project_file_tree_with_etag(
    session: Session,
    project_id: str,
    *,
    include_content: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """Build the sorted hierarchical file tree and its matching weak ETag."""

    def sort_key(item: dict):
        """
        Sort key: first by effective order, then by sequence number, then by created_at.

        `order` historically defaulted to 0 for many agent-created files. In that
        case, we treat `order == 0` as "unset" and fall back to parsing the
        episode/chapter sequence from the title for a more intuitive ordering.
        Explicit nonzero order wins. With unset order, compatible metadata wins
        a leading title ordinal; subtitles never determine chapter identity.
        """
        effective_order, seq_num = build_sequence_sort_key(
            item.get("order", 0),
            title=item.get("title", ""),
            metadata=item.get("metadata"),
            file_type=item.get("file_type"),
        )
        created_at = item.get("created_at", "")
        return (effective_order, seq_num, created_at)

    # Get all files for the project (exclude soft-deleted)
    file_query = select(File).where(
        File.project_id == project_id, File.is_deleted.is_(False)
    )
    if not include_content:
        file_query = file_query.options(
            load_only(
                File.id,
                File.title,
                File.file_type,
                File.parent_id,
                File.order,
                File.file_metadata,
                File.revision,
                File.created_at,
                File.updated_at,
            )
        )

    files = session.exec(file_query).all()

    file_count = len(files)
    max_revision = 0
    sum_revision = 0
    max_updated_at: datetime | None = None

    # Build tree structure
    # Optimize: Use explicit loop to avoid repeated method calls
    file_dict: dict[str, dict[str, Any]] = {}
    for f in files:
        rev = int(f.revision or 0)
        if rev > max_revision:
            max_revision = rev
        sum_revision += rev
        if f.updated_at is not None:
            normalized_ts = normalize_datetime_to_utc(f.updated_at)
            if max_updated_at is None or normalized_ts > max_updated_at:
                max_updated_at = normalized_ts

        # Parse metadata inline to avoid method call overhead
        metadata = None
        if f.file_metadata:
            try:
                metadata = json.loads(f.file_metadata)
            except Exception:
                metadata = {}

        node_data = {
            "id": f.id,
            "title": f.title,
            "file_type": f.file_type,
            "parent_id": f.parent_id,
            "order": f.order,
            "revision": f.revision,
            "created_at": f.created_at.isoformat() if f.created_at else "",
            "content": f.content if include_content else "",
            "metadata": metadata,
            "children": []
        }

        file_dict[f.id] = node_data

    # Build hierarchy
    root_items = []
    for _file_id, file_data in file_dict.items():
        parent_id = file_data["parent_id"]
        if parent_id and parent_id in file_dict:
            file_dict[parent_id]["children"].append(file_data)
        else:
            root_items.append(file_data)

    # Sort children of each folder
    for file_data in file_dict.values():
        if file_data["children"]:
            file_data["children"].sort(key=sort_key)

    # Sort root items
    root_items.sort(key=sort_key)

    etag = _build_file_tree_etag(
        project_id=project_id,
        include_content=include_content,
        file_count=file_count,
        max_revision=max_revision,
        sum_revision=sum_revision,
        max_updated_at=max_updated_at,
    )
    return root_items, etag


def build_project_file_tree(
    session: Session,
    project_id: str,
    *,
    include_content: bool = False,
) -> list[dict[str, Any]]:
    """Build the sorted hierarchical file tree for a project (without loading file bodies by default)."""
    root_items, _etag = _build_project_file_tree_with_etag(
        session, project_id, include_content=include_content
    )
    return root_items


@router.get("/projects/{project_id}/file-tree")
def get_file_tree(
    project_id: str,
    include_content: bool = Query(
        False,
        description="Whether to include full file content in tree nodes (default: false)",
    ),
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
):
    """
    Get the complete file tree for a project.

    Returns a hierarchical structure with folders and their contents.
    Files are sorted by explicit order, typed sequence fallback, then creation date.
    """
    # Check project ownership
    verify_project_ownership(project_id, current_user, session)

    if if_none_match:
        file_count, max_revision, sum_revision, max_updated_at = _load_file_tree_fingerprint(
            session, project_id
        )
        etag = _build_file_tree_etag(
            project_id=project_id,
            include_content=include_content,
            file_count=file_count,
            max_revision=max_revision,
            sum_revision=sum_revision,
            max_updated_at=max_updated_at,
        )
        if if_none_match_matches(if_none_match, etag):
            return build_not_modified_response(etag)

    root_items, etag = _build_project_file_tree_with_etag(
        session, project_id, include_content=include_content
    )

    return Response(
        content=_serialize_file_tree_json(root_items),
        media_type="application/json",
        headers=build_conditional_headers(etag),
    )


# ==================== Material Upload ====================

@router.post("/projects/{project_id}/files/upload", response_model=FileResponse)
def upload_material(
    project_id: str,
    file: UploadFile = FastAPIFile(...),
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
    accept_language: Annotated[str | None, Header(alias="Accept-Language")] = None,
):
    """
    Upload a .txt / .md file as a material (snippet) in the project.

    Constraints:
    - Only .txt and .md files allowed (both read as plain text)
    - Maximum 2,000,000 characters (约 200 万字)
    - File will be created as snippet(s) under the material folder
    - Long uploads (>2万字) are auto-split (chapter-aware when possible)
    """
    # 1. Check project ownership
    verify_project_ownership(project_id, current_user, session)

    # 2. Validate file extension
    if not file.filename:
        raise APIException(error_code=ErrorCode.VALIDATION_ERROR, status_code=400)

    _, ext = os.path.splitext(file.filename)
    if ext.lower() not in ALLOWED_EXTENSIONS:
        raise APIException(
            error_code=ErrorCode.FILE_TYPE_INVALID,
            status_code=400
        )

    # 3. Read file content with a hard byte cap (streaming)
    try:
        content_bytes = bytearray()
        total_bytes = 0
        while True:
            chunk = file.file.read(8192)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > MATERIAL_MAX_BYTES:
                raise APIException(
                    error_code=ErrorCode.FILE_TOO_LARGE,
                    status_code=400
                )
            content_bytes.extend(chunk)

        content = _decode_uploaded_text(bytes(content_bytes))
        if content is None:
            raise APIException(error_code=ErrorCode.FILE_ENCODING_UNSUPPORTED, status_code=400)
    except APIException:
        raise
    except ValueError as e:
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR,
            status_code=400,
        ) from e
    except Exception:
        logger.exception(
            "Unexpected error reading uploaded material file",
            extra={"project_id": project_id, "upload_filename": file.filename},
        )
        raise

    # 4. Validate content length
    char_count = len(content)
    if char_count > MATERIAL_MAX_CHARS:
        raise APIException(
            error_code=ErrorCode.FILE_CONTENT_TOO_LONG,
            status_code=400,
            detail={"char_count": char_count, "limit": MATERIAL_MAX_CHARS},
        )

    # Validate every persisted text value before staging the folder or files.
    resolved_lang = resolve_user_language(session, current_user.id, accept_language)
    base_title = os.path.splitext(file.filename)[0]
    snippets = _build_upload_snippets(base_title, content, lang=resolved_lang)
    try:
        for snippet_title, snippet_content in snippets:
            _reject_embedded_nul(snippet_title)
            _reject_embedded_nul(snippet_content)
    except ValueError as exc:
        raise APIException(error_code=ErrorCode.VALIDATION_ERROR, status_code=400) from exc

    # 5. Ensure material folder exists (legacy non-novel projects may miss it)
    lock_project_for_files(session, project_id)
    verify_project_ownership(project_id, current_user, session)
    material_folder = _ensure_material_folder(
        session,
        project_id,
        commit=False,
        fallback_lang=resolved_lang,
    )

    split_total = len(snippets)
    # After what is already there, so the parts of two books do not interleave.
    max_order = session.exec(
        select(func.max(File.order)).where(
            File.project_id == project_id,
            File.parent_id == material_folder.id,
            File.is_deleted.is_(False),
        )
    ).one()
    # An order of 0 means "unset": the first part would be sorted by a number in its title.
    first_order = 1 if max_order is None else max(max_order + 1, 1)

    created_files: list[File] = []
    for index, (snippet_title, snippet_content) in enumerate(snippets, start=1):
        metadata = {
            "source": "upload",
            "original_filename": file.filename,
            "char_count": len(snippet_content),
        }
        if split_total > 1:
            metadata["split"] = {
                "index": index,
                "total": split_total,
                "trigger_chars": MATERIAL_AUTO_SPLIT_TRIGGER_CHARS,
            }

        created_file = File(
            project_id=project_id,
            title=snippet_title,
            content=snippet_content,
            file_type="snippet",
            parent_id=material_folder.id,
            order=validate_persisted_file_order(first_order + index - 1),
            file_metadata=json.dumps(metadata),
        )
        session.add(created_file)
        get_file_version_service().create_initial_version(session, created_file)
        created_files.append(created_file)

    # Keep backward-compatible response model: return the first created snippet.
    session.flush()
    response = FileResponse.model_validate(created_files[0])
    session.commit()
    return response


class UploadDraftLimitError(BaseModel):
    """A file refused for its size: what was counted (characters or chapters) and the limit."""

    filename: str
    code: str
    count: int
    limit: int


class UploadDraftsResponse(BaseModel):
    files: list[FileResponse]
    total: int
    errors: list[str]  # "filename: ERR_CODE"
    limit_errors: list[UploadDraftLimitError] = Field(default_factory=list)
    # Chapters whose number changed because the manuscript's numbers repeat or go back.
    renumbered: int = 0


def _draft_split_limit_error(
    chapters: list[DraftChapter],
    already_created: int,
) -> tuple[str, int, int] | None:
    """(code, count, limit) when the split result may not be stored, else None."""
    chapter_count = already_created + len(chapters)
    if chapter_count > DRAFT_MAX_CHAPTERS:
        return ErrorCode.FILE_TOO_MANY_CHAPTERS, chapter_count, DRAFT_MAX_CHAPTERS
    longest = max((len(chapter.content) for chapter in chapters), default=0)
    if longest > DRAFT_CHAPTER_MAX_CHARS:
        return ErrorCode.FILE_CHAPTER_TOO_LONG, longest, DRAFT_CHAPTER_MAX_CHARS
    return None


@router.post("/projects/{project_id}/files/upload-drafts", response_model=UploadDraftsResponse)
def upload_drafts(
    project_id: str,
    files: list[UploadFile] = FastAPIFile(...),
    parent_id: str | None = Form(None),
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
    accept_language: str | None = Header(default=None),
    include_content: Annotated[
        bool,
        Query(description="Whether to include full file content in returned file objects (default: true)"),
    ] = True,
):
    """
    Upload .txt/.md files as draft(s) in the project.
    Auto-splits by chapter headings. No length-based splitting: a chapter that is
    still too long after the split refuses the file.
    """
    # 1. Check project ownership
    verify_project_ownership(project_id, current_user, session)

    # 2. Validate file count
    if len(files) > DRAFT_MAX_FILES:
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR,
            status_code=400,
        )

    # 3. Resolve target folder
    resolved_lang = resolve_user_language(session, current_user.id, accept_language)
    lock_project_for_files(session, project_id)
    verify_project_ownership(project_id, current_user, session)
    if parent_id:
        try:
            validate_parent_assignment(session, project_id, parent_id, refresh_parent=True)
        except ValueError:
            raise APIException(error_code=ErrorCode.VALIDATION_ERROR, status_code=400) from None
        target_folder = session.get(File, parent_id)
    else:
        target_folder = _ensure_draft_folder(
            session,
            project_id,
            commit=False,
            fallback_lang=resolved_lang,
        )

    created_files: list[File] = []
    errors: list[str] = []
    limit_errors: list[UploadDraftLimitError] = []

    def refuse_over_limit(filename: str, code: str, count: int, limit: int) -> None:
        errors.append(f"{filename}: {code}")
        limit_errors.append(UploadDraftLimitError(filename=filename, code=code, count=count, limit=limit))

    # Determine max existing order under target folder
    max_order = session.exec(
        select(func.max(File.order)).where(
            File.project_id == project_id,
            File.parent_id == target_folder.id,
            File.is_deleted.is_(False),
        )
    ).one()
    next_order = max_order + 1 if max_order is not None else 0
    existing = ExistingChapters(session, project_id, target_folder.id)
    renumbered = 0

    for upload_file in files:
        try:
            # 4a. Validate filename
            if not upload_file.filename:
                errors.append(f"filename_missing: {ErrorCode.VALIDATION_ERROR}")
                continue

            # 4b. Validate file extension
            _, ext = os.path.splitext(upload_file.filename)
            if ext.lower() not in ALLOWED_DRAFT_EXTENSIONS:
                errors.append(f"{upload_file.filename}: {ErrorCode.FILE_TYPE_INVALID}")
                continue

            # 4c. Read file content with hard byte cap (streaming)
            content_bytes = bytearray()
            total_bytes = 0
            oversized = False
            while True:
                chunk = upload_file.file.read(8192)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > DRAFT_MAX_BYTES:
                    oversized = True
                    break
                content_bytes.extend(chunk)

            if oversized:
                # Drain remaining bytes for proper multipart parsing
                while upload_file.file.read(65536):
                    pass
                errors.append(f"{upload_file.filename}: {ErrorCode.FILE_TOO_LARGE}")
                continue

            # 4d. Decode content
            decoded = _decode_uploaded_text(bytes(content_bytes))
            if decoded is None:
                errors.append(f"{upload_file.filename}: {ErrorCode.FILE_ENCODING_UNSUPPORTED}")
                continue
            content = decoded.lstrip('\ufeff')

            # 4e. Validate content length
            char_count = len(content)
            if char_count > DRAFT_MAX_CHARS:
                refuse_over_limit(
                    upload_file.filename, ErrorCode.FILE_CONTENT_TOO_LONG, char_count, DRAFT_MAX_CHARS
                )
                continue

            # 4f. Build chapters and create files
            base_title = os.path.splitext(upload_file.filename)[0]
            with session.no_autoflush:
                chapters = _build_draft_chapters(base_title, content, lang=resolved_lang, existing=existing)
            split_error = _draft_split_limit_error(chapters, len(created_files))
            if split_error is not None:
                refuse_over_limit(upload_file.filename, *split_error)
                continue
            pending_drafts: list[File] = []
            numbers = [chapter.number for chapter in chapters]
            if any(number is not None for number in numbers):
                with session.no_autoflush:
                    siblings, after_drafts = existing.numbered_siblings(), existing.next_order()
                orders = place_uploaded_chapters(
                    numbers,
                    siblings,
                    append_order=max([next_order, *(order + 1 for order, _ in siblings)]),
                    after_drafts=after_drafts,
                )
            else:
                orders = place_uploaded_chapters(numbers, [], append_order=next_order)

            for chapter, resolved_order in zip(chapters, orders, strict=True):
                _reject_embedded_nul(chapter.title)
                _reject_embedded_nul(chapter.content)
                word_count = count_words(chapter.content)

                metadata: dict[str, Any] = {
                    "source": "upload",
                    "original_filename": upload_file.filename,
                    "char_count": len(chapter.content),
                    "word_count": word_count,
                }
                if chapter.chapter_number is not None:
                    metadata["chapter_number"] = chapter.chapter_number
                if chapter.original_heading is not None:
                    metadata["original_heading"] = chapter.original_heading

                draft = File(
                    project_id=project_id,
                    title=chapter.title,
                    content=chapter.content,
                    file_type="draft",
                    parent_id=target_folder.id,
                    order=resolved_order,
                    file_metadata=json.dumps(metadata),
                )
                pending_drafts.append(draft)

        except (UnicodeDecodeError, ValueError) as e:
            logger.warning(f"Validation error processing upload file {getattr(upload_file, 'filename', '?')}: {e}")
            unknown_label = get_message("unknown_file", resolved_lang)
            errors.append(
                f"{getattr(upload_file, 'filename', None) or unknown_label}: {ErrorCode.VALIDATION_ERROR}"
            )
            continue
        except Exception:
            session.rollback()
            logger.exception(
                "Unexpected error processing uploaded draft file",
                extra={"project_id": project_id, "upload_filename": getattr(upload_file, "filename", None)},
            )
            raise

        # One input is accepted only after all its chapters pass validation.
        # Unexpected ORM failures must abort the request, not look like bad input.
        session.add_all(pending_drafts)
        created_files.extend(pending_drafts)
        # Only an accepted file's chapters guide where the following files go.
        for draft, chapter in zip(pending_drafts, chapters, strict=True):
            existing.add(draft, chapter.number)
        renumbered += sum(chapter.original_heading is not None for chapter in chapters)
        next_order = max([next_order, *(order + 1 for order in orders)])

    # 5. Commit the folder repair and all successfully decoded content together.
    file_responses: list[FileResponse] = []
    if created_files:
        # Keep structural baseline failures outside the per-upload validation
        # handler: no populated draft may be committed without its initial v1.
        version_service = get_file_version_service()
        for created_file in created_files:
            version_service.create_initial_version(session, created_file)
        session.flush()
        file_responses = [
            _build_file_response(f, include_content=include_content)
            for f in created_files
        ]
    session.commit()

    record_draft_import_friction(
        current_user,
        sizes={upload.filename: upload.size for upload in files},
        errors=errors,
        limit_errors=limit_errors,
        accepted_metadata=[file.file_metadata for file in file_responses],
    )
    return UploadDraftsResponse(
        files=file_responses,
        total=len(file_responses),
        errors=errors,
        limit_errors=limit_errors,
        renumbered=renumbered,
    )
