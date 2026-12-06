"""
File CRUD operations for agent tools.

This module provides Create, Read, Update, Delete operations on the File model:
- create_file: Create any type of file
- update_file: Update existing file
- delete_file: Delete a file (with optional recursive deletion)
- query_files: Query and search files (unified)
"""

import contextlib
import json
import re
import unicodedata
from collections.abc import Sequence
from typing import Any, cast

from sqlalchemy import case, func, literal
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer
from sqlalchemy.orm.attributes import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from agent.constants import coerce_bool
from agent.tools.permissions import (
    check_file_access_in_tool_context,
    check_project_ownership,
)
from config.datetime_utils import advance_timestamp, normalize_datetime_to_utc, utcnow
from models import File
from models.file_model import FILE_TYPE_FOLDER, validate_file_title
from models.file_version import (
    CHANGE_SOURCE_AI,
    CHANGE_TYPE_AI_EDIT,
    CHANGE_TYPE_CREATE,
)
from services.features.activation_event_service import activation_event_service
from services.features.file_version_service import FileVersionService
from services.file_tree_rules import (
    # 文件树结构不变量的唯一实现放在 services/file_tree_rules.py：
    # REST 层 api/files.py 与本模块共用同一份，避免两边各写一遍再慢慢漂移
    # （历史上 agent 侧就漏了「parent 必须是 folder」这一条）。
    # 这里保留同名再导出，既有调用方与测试的 `crud.validate_parent_assignment`
    # 依旧可用。
    begin_file_creation_savepoint,
    is_descendant_of,
    load_live_subtree_postorder,
    lock_project_for_files,
    resolve_new_file_order,
    validate_parent_assignment,
)
from utils.cjk_quotes import normalize_double_quotes
from utils.logger import get_logger, log_with_context
from utils.text_metrics import has_cjk_or_kana
from utils.title_sequence import (
    extract_sequence_number,
    extract_sequence_number_with_metadata,
    prefixed_chapter_heading,
    resolve_persisted_sequence_order,
)

from .edit import (
    EDIT_ERROR_INVALID_PARENT_ID,
    NORMALIZED_QUOTE_FILE_TYPES,
    EditFileError,
    acquire_file_write_lock,
    normalize_ai_body_first_indent,
    previous_chapter_content,
    resolve_write_quote_style,
    stage_pre_ai_write_backup,
    written_snapshot_for_commit,
)
from .serialization import (
    QUERY_FILES_MAX_BATCH_IDS,
    _summary_projection_preview_length,
    normalize_query_file_ids,
    resolve_query_files_response_mode,
    resolve_summary_preview_chars_for_listing,
    serialize_file,
    serialize_query_file,
)

logger = get_logger(__name__)

_MD_HEADING_PREFIX_RE = re.compile(r"^#{1,6}[ \t]+")
_TITLE_SEPARATOR_FOLD_RE = re.compile(r"[ \t\u3000:：·\-—–_]+")
_CHAPTER_HEADING_PREFIX_RE = re.compile(
    r"(?:"
    r"第[ \t]*[0-9０-９零〇一二两三四五六七八九十百千万]+[ \t]*章"
    r"|(?i:chapter|bab|cap[íi]tulo|chương|chuong|глава|chapitre|rozdzia[łl]|الفصل)[ \t]+\d+"
    r"|제[ \t]*\d+[ \t]*장"
    r")(?=$|[ \t\u3000:：·.、\-—–])"
)
_PROSE_SENTENCE_END_CHARS = frozenset("。！？!?…")
_PROSE_DIALOGUE_QUOTES = frozenset('“”「」『』"')
_SUBTITLE_CLAUSE_PUNCT = frozenset("，,;；")
_MAX_DUPLICATE_TITLE_SUBTITLE_CHARS = 30
_BLANK_LINE_MIN_PARAGRAPHS = 4
_BLANK_LINE_UNIFORM_SHARE = 0.8


def _normalize_heading_for_compare(raw: str) -> str:
    text = unicodedata.normalize("NFC", raw).strip(" \t\u3000\r\n")
    text = _MD_HEADING_PREFIX_RE.sub("", text, count=1).strip(" \t\u3000")
    for left, right in (("**", "**"), ("《", "》"), ("【", "】")):
        if text.startswith(left) and text.endswith(right) and len(text) > len(left) + len(right):
            text = text[len(left) : -len(right)].strip(" \t\u3000")
    return text


def _fold_title_separators(text: str) -> str:
    return _TITLE_SEPARATOR_FOLD_RE.sub(" ", text).strip().casefold()


def _split_chapter_heading(text: str) -> tuple[int, str] | None:
    prefixed = prefixed_chapter_heading(text, "章")
    if prefixed is not None:
        text = prefixed[1]
    num = extract_sequence_number(text, unit="章")
    if num is None:
        return None
    match = _CHAPTER_HEADING_PREFIX_RE.match(text)
    if match is None:
        return None
    subtitle = text[match.end() :].strip(" \t\u3000:：·.、-—–")
    return num, subtitle


def _is_duplicate_chapter_title_line(line: str, title: str) -> bool:
    candidate = _normalize_heading_for_compare(line)
    target = _normalize_heading_for_compare(title)
    if not candidate or not target:
        return False

    target_variants = {_fold_title_separators(target)}
    prefixed = prefixed_chapter_heading(target, "章")
    if prefixed is not None:
        target_variants.add(_fold_title_separators(prefixed[1]))

    if len(candidate) >= 2 and _fold_title_separators(candidate) in target_variants:
        return True

    cand_split = _split_chapter_heading(candidate)
    target_split = _split_chapter_heading(target)
    if cand_split is None or target_split is None or cand_split[0] != target_split[0]:
        return False

    extra_prose_marks = (_PROSE_SENTENCE_END_CHARS | _PROSE_DIALOGUE_QUOTES) - set(target)
    if any(ch in extra_prose_marks for ch in candidate):
        return False

    cand_sub = cand_split[1]
    target_sub = target_split[1]
    if not cand_sub:
        return True
    if target_sub and _fold_title_separators(cand_sub) == _fold_title_separators(target_sub):
        return True
    return (
        len(cand_sub) <= _MAX_DUPLICATE_TITLE_SUBTITLE_CHARS
        and not any(ch in _SUBTITLE_CLAUSE_PUNCT for ch in cand_sub)
    )


def strip_duplicate_leading_chapter_title(
    content: str,
    title: str | None,
    file_type: str | None,
) -> str:
    """Strip an unambiguous duplicate chapter title on line 1 of an AI-written draft body.

    Pure structural presentation guard: only runs for ``file_type == "draft"``, requires at least
    one body paragraph after the leading title line, matches either the normalized file title or
    a heading line carrying the exact same chapter number without prose punctuation, and is
    idempotent.
    """
    if file_type != "draft" or not isinstance(content, str) or not content or not isinstance(title, str):
        return content
    if not title.strip():
        return content
    lines = content.splitlines(keepends=True)
    non_empty_indices = [idx for idx, line in enumerate(lines) if line.strip()]
    if len(non_empty_indices) < 2:
        return content
    first_idx = non_empty_indices[0]
    if not _is_duplicate_chapter_title_line(lines[first_idx], title):
        return content
    return "".join(lines[non_empty_indices[1] :])


def _is_strict_single_newline_cjk_draft(text: str | None) -> bool:
    """Return True when ``text`` is CJK prose with >=4 paragraphs and zero blank lines between them."""
    if not isinstance(text, str) or not text or not has_cjk_or_kana(text):
        return False
    lines = text.splitlines()
    non_empty = [idx for idx, line in enumerate(lines) if line.strip()]
    if len(non_empty) < _BLANK_LINE_MIN_PARAGRAPHS:
        return False
    return all(b - a == 1 for a, b in zip(non_empty, non_empty[1:], strict=False))


def _has_uniform_blank_lines(text: str | None) -> bool:
    """Return True when ``text`` has >=4 CJK paragraphs and >=80% of transitions contain blank lines."""
    if not isinstance(text, str) or not text or not has_cjk_or_kana(text):
        return False
    lines = text.split("\n")
    non_empty = [idx for idx, line in enumerate(lines) if line.strip()]
    if len(non_empty) < _BLANK_LINE_MIN_PARAGRAPHS:
        return False
    total_gaps = len(non_empty) - 1
    blank_gaps = sum(1 for a, b in zip(non_empty, non_empty[1:], strict=False) if b - a > 1)
    return blank_gaps >= _BLANK_LINE_UNIFORM_SHARE * total_gaps


def _paragraph_count(text: str | None) -> int:
    if not isinstance(text, str) or not text:
        return 0
    return sum(1 for line in text.splitlines() if line.strip())


def normalize_ai_draft_blank_lines(
    content: str,
    file_type: str | None,
    *,
    reference: str | None = None,
) -> str:
    """Collapse uniform inter-paragraph blank lines when the project's draft style is strictly single-newline.

    Preserves sparse scene-break blank lines (<80% of gaps), double-spaced or English manuscripts,
    non-draft files, and CRLF line endings. Word count is unchanged and the transform is idempotent.
    """
    if file_type != "draft" or not _has_uniform_blank_lines(content):
        return content
    if not _is_strict_single_newline_cjk_draft(reference):
        return content
    lines = content.split("\n")
    non_empty = [idx for idx, line in enumerate(lines) if line.strip()]
    first_idx, last_idx = non_empty[0], non_empty[-1]
    collapsed = (
        lines[:first_idx]
        + [line for line in lines[first_idx : last_idx + 1] if line.strip()]
        + lines[last_idx + 1 :]
    )
    return "\n".join(collapsed)


def _resolve_draft_blank_line_reference(
    session: Session,
    *,
    project_id: str,
    existing_content: str,
    exclude_file_id: str | None = None,
    parent_id: str | None = None,
    order: int | None = None,
) -> str:
    if _paragraph_count(existing_content) >= _BLANK_LINE_MIN_PARAGRAPHS:
        return existing_content
    return previous_chapter_content(
        session,
        project_id,
        exclude_file_id=exclude_file_id,
        parent_id=parent_id,
        order=order,
    )


def prepare_ai_chapter_replacement_body(
    session: Session,
    file_id: str,
    content: str,
    *,
    title: str | None = None,
    project_id: str | None = None,
) -> str:
    """Apply deterministic draft-only leading-title and single-newline guards before replace_body."""
    if not isinstance(content, str) or not content:
        return content
    file = session.get(File, file_id, populate_existing=True)
    if file is None or file.is_deleted or file.file_type != "draft":
        return content
    if project_id is not None and file.project_id != project_id:
        return content
    effective_title = title.strip() if isinstance(title, str) and title.strip() else (file.title or "")
    cleaned = strip_duplicate_leading_chapter_title(content, effective_title, file.file_type)
    if cleaned == content and file.title and file.title.strip() != effective_title:
        cleaned = strip_duplicate_leading_chapter_title(content, file.title, file.file_type)
    if _has_uniform_blank_lines(cleaned):
        reference = _resolve_draft_blank_line_reference(
            session,
            project_id=file.project_id,
            existing_content=file.content or "",
            exclude_file_id=file.id,
            parent_id=file.parent_id,
            order=file.order,
        )
        cleaned = normalize_ai_draft_blank_lines(cleaned, file.file_type, reference=reference)
    return cleaned




LOGICAL_FOLDER_ALIASES: dict[str, str] = {
    "draft": "draft-folder",
    "outline": "outline-folder",
    "character": "character-folder",
    "lore": "lore-folder",
    "material": "material-folder",
    "script": "script-folder",
}
_LOGICAL_ALIAS_FILE_TYPES: dict[str, str] = {
    "draft": "draft",
    "outline": "outline",
    "character": "character",
    "lore": "lore",
    "material": "snippet",
    "script": "script",
}


def resolve_logical_folder_alias(
    session: Session,
    project_id: str,
    project_type: str | None,
    raw_parent_id: str | None,
) -> str | None:
    """Resolve a deterministic logical folder alias (draft/outline/character/lore/material/script).

    Resolves ONLY when there is a single unambiguous matching top-level folder in the
    current project (or the single expected template root folder when none exists yet).
    Returns None when ``raw_parent_id`` is not a logical alias or when matching is ambiguous.
    """
    if not isinstance(raw_parent_id, str):
        return None
    alias = raw_parent_id.strip().lower()
    suffix = LOGICAL_FOLDER_ALIASES.get(alias)
    if suffix is None:
        return None

    from config.project_templates import (
        PROJECT_TEMPLATES_BY_LANG,
        get_file_type_mapping,
        get_folders_for_type,
    )

    effective_type = project_type or "novel"
    expected_id = f"{project_id}-{suffix}"
    expected_file_type = _LOGICAL_ALIAS_FILE_TYPES[alias]
    matching_titles = {
        title
        for lang in PROJECT_TEMPLATES_BY_LANG
        for title, mapped_type in get_file_type_mapping(effective_type, lang).items()
        if mapped_type == expected_file_type
    }

    top_folders = list(
        session.exec(
            select(File.id, File.title).where(
                File.project_id == project_id,
                File.is_deleted.is_(False),
                File.file_type == FILE_TYPE_FOLDER,
                col(File.parent_id).is_(None),
            )
        ).all()
    )
    matched_ids: list[str] = []
    for folder_id, folder_title in top_folders:
        if (
            folder_id == expected_id or (folder_title or "").strip() in matching_titles
        ) and folder_id not in matched_ids:
            matched_ids.append(folder_id)

    if len(matched_ids) == 1:
        return matched_ids[0]
    if len(matched_ids) > 1:
        # Multiple top-level folders match this logical type -> refuse to guess.
        return None

    expected_suffixes = {
        str(cfg.get("id"))
        for cfg in get_folders_for_type(effective_type, "zh")
        if isinstance(cfg, dict) and isinstance(cfg.get("id"), str)
    }
    if suffix in expected_suffixes:
        return expected_id
    return None


def _invalid_parent_message(
    parent_id: str, project_id: str, root_folders: dict[str, dict[str, Any]]
) -> str:
    """parent_id 不是本项目里的文件夹时给模型的说明：错在哪、本项目有哪些根目录可用。

    不替模型改成某个目录：放在哪个目录由模型按文件类型决定，重新调用即可。
    """
    reason = (
        "这是项目 id，不是文件夹 id"
        if parent_id == project_id
        else "本项目里没有这个文件夹，或它已被删除"
    )
    folders = "、".join(
        f"{cfg.get('title') or folder_id}（{folder_id}）" for folder_id, cfg in root_folders.items()
    )
    hint = f"本项目的根目录有：{folders}。" if folders else ""
    return (
        f"parent_id「{parent_id}」不能用：{reason}。parent_id 要填文件夹的 id。{hint}"
        "按要建的文件类型选对应的目录（章节正文放正文目录），用正确的 parent_id 重新调用 create_file。"
    )

class ConcurrentFileWriteError(RuntimeError):
    """The file changed after a full-body write captured its baseline."""


def find_nearest_folder_ancestor(
    session: Session,
    project_id: str,
    file_id: str | None,
    *,
    refresh_nodes: bool = False,
) -> str | None:
    """从 file_id 起沿 parent_id 向上，返回最近的「同项目、未删除的 folder」。

    file_id 自身若已经是合法 folder 则直接返回它；一路走到根都没有 folder
    （或中途遇到跨项目/已删除节点）时返回 None，表示应挂到根层。
    visited 集合同样用于抵御历史脏数据里的环。
    """
    if not file_id:
        return None

    visited: set[str] = set()
    current_id: str | None = file_id

    while current_id:
        if current_id in visited:
            return None
        visited.add(current_id)

        node = session.get(File, current_id, populate_existing=refresh_nodes)
        if node is None or node.project_id != project_id:
            return None
        if node.file_type == FILE_TYPE_FOLDER and not node.is_deleted:
            return node.id
        current_id = node.parent_id

    return None


def looks_like_screenplay_episode(
    project_type: str | None,
    project_id: str,
    parent_id: str | None,
    title: str,
    seq_num: int | None,
) -> bool:
    """剧本项目里挂在分集目录下、标题带集号的文件：create_file 把它当分集（file_type 归一成 script）。"""
    return (
        project_type == "screenplay"
        and parent_id == f"{project_id}-script-folder"
        and seq_num is not None
        and ("集" in title or "episode" in title.lower())
    )


def resolve_create_target(
    session: Session,
    project_id: str,
    project_type: str | None,
    parent_id: str | None,
    *,
    title: str,
    file_type: str,
    metadata: dict[str, Any] | None = None,
) -> tuple[str | None, str]:
    """不写库地算出 create_file 实际会用的 (parent_id, file_type)。

    与 FileCRUD.create_file 同一套归一：剧本项目里不存在的「-draft-folder」退到分集目录，
    非 folder 的父节点上挂到最近的 folder 祖先，分集目录下带集号的 draft / document 当作 script。
    根目录修复、父节点合法性校验仍由 create_file 负责（这里遇到不存在的父节点原样返回）。
    """
    resolved = parent_id or None
    if resolved is not None:
        if file_type == FILE_TYPE_FOLDER and resolved == project_id:
            resolved = None
        else:
            parent = session.get(File, resolved)
            if parent is None or parent.is_deleted or parent.project_id != project_id:
                alias_target = resolve_logical_folder_alias(session, project_id, project_type, resolved)
                if alias_target is not None:
                    resolved = alias_target
                elif (
                    project_type == "screenplay"
                    and resolved == f"{project_id}-draft-folder"
                    and file_type in ("draft", "script", "document")
                ):
                    resolved = f"{project_id}-script-folder"
            elif parent.file_type != FILE_TYPE_FOLDER:
                resolved = find_nearest_folder_ancestor(session, project_id, resolved)
    seq_num = extract_sequence_number_with_metadata(
        (title or "").strip(),
        metadata,
        file_type="script" if project_type == "screenplay" else file_type,
    )
    effective_type = file_type
    if file_type in {"draft", "document"} and looks_like_screenplay_episode(
        project_type, project_id, resolved, (title or "").strip(), seq_num
    ):
        effective_type = "script"
    return resolved, effective_type


class FileCRUD:
    """
    CRUD operations for File model.

    This class provides simple, unified CRUD operations on the File model
    with permission checking and version history support.
    """

    def __init__(
        self,
        session: Session,
        user_id: str | None = None,
        *,
        request_context: Any | None = None,
    ):
        """
        Initialize file CRUD operations.

        Args:
            session: Database session
            user_id: Current user ID (UUID string, for permission checks)
            request_context: Optional request-scoped ``AgentRequestContext``
        """
        self.session = session
        self.user_id = user_id
        self.request_context = request_context

    def create_file(
        self,
        project_id: str,
        title: str,
        file_type: str = "document",
        content: str = "",
        parent_id: str | None = None,
        order: int | None = None,
        metadata: dict[str, Any] | None = None,
        normalize_quotes: bool = False,
    ) -> dict[str, Any]:
        """
        Create a new file.

        Args:
            project_id: Project ID
            title: File title/name
            file_type: File type (outline, character, lore, etc.)
            content: File content
            parent_id: Parent file ID (for folders)
            order: Sort order
            metadata: Type-specific metadata (JSON)
            normalize_quotes: In-app agent writes only. For draft/script files,
                normalize double quotes in ``content`` to the previous chapter's
                style (default “”); for draft files also restore a first
                paragraph indent the rest of the body uses.

        Returns:
            Created file data

        Raises:
            PermissionError: If user doesn't have permission
        """
        if "\x00" in title:
            title = title.replace("\x00", "")
        if content and "\x00" in content:
            content = content.replace("\x00", "")
        validate_file_title(title)
        log_with_context(
            logger,
            20,  # INFO
            "create_file started",
            project_id=project_id,
            user_id=self.user_id,
            file_type=file_type,
            title=title,
            content_length=len(content),
            parent_id=parent_id,
        )

        # Check project permission
        project = check_project_ownership(self.session, project_id, self.user_id)
        lock_project_for_files(self.session, project_id)
        project = check_project_ownership(self.session, project_id, self.user_id)

        # Root folder repair (best-effort): some projects may have their root folders
        # soft-deleted or missing due to historical bugs/admin actions. Since agents
        # rely on predictable root folder ids (e.g. "{project_id}-draft-folder"),
        # we auto-restore/recreate expected root folders when referenced using the
        # project's detected locale across all 9 supported languages.
        expected_root_folders_cache: dict[str, dict[str, Any]] | None = None

        def _get_expected_root_folders() -> dict[str, dict[str, Any]]:
            nonlocal expected_root_folders_cache
            if expected_root_folders_cache is not None:
                return expected_root_folders_cache

            from config.project_templates import (
                detect_project_language_from_folders,
                get_folders_for_type,
            )
            from core.i18n import canonical_language, resolve_user_language

            req_lang = getattr(self.request_context, "language", None)
            if isinstance(req_lang, str) and req_lang.strip():
                fallback_lang = canonical_language(req_lang) or "en"
            elif self.user_id:
                fallback_lang = resolve_user_language(self.session, self.user_id, None)
            else:
                fallback_lang = "zh"

            existing_root_titles = list(
                self.session.exec(
                    select(File.title).where(
                        File.project_id == project_id,
                        File.file_type == FILE_TYPE_FOLDER,
                        col(File.parent_id).is_(None),
                        File.is_deleted.is_(False),
                    )
                ).all()
            )
            project_lang = (
                detect_project_language_from_folders(
                    existing_root_titles,
                    project_type=project.project_type,
                    fallback_lang=fallback_lang,
                )
                or fallback_lang
            )

            resolved_folders: dict[str, dict[str, Any]] = {}
            for cfg in get_folders_for_type(project.project_type, project_lang):
                cfg_id = (cfg or {}).get("id")
                if isinstance(cfg_id, str) and cfg_id:
                    resolved_folders[f"{project_id}-{cfg_id}"] = cfg
            expected_root_folders_cache = resolved_folders
            return resolved_folders

        def _repair_root_folder(folder_id: str) -> File | None:
            cfg = _get_expected_root_folders().get(folder_id)
            if not cfg:
                return None

            existing = self.session.get(File, folder_id, populate_existing=True)
            if existing:
                if existing.project_id != project_id:
                    return None
                if existing.file_type != "folder":
                    return None

                if existing.is_deleted or existing.parent_id is not None:
                    # The creator already holds Project SHARE. Lock only this
                    # recovery row, then revalidate after any concurrent writer.
                    from database import is_postgres

                    query = select(File).where(File.id == folder_id)
                    if is_postgres:
                        query = query.with_for_update(key_share=True)
                    existing = self.session.exec(
                        query.execution_options(populate_existing=True)
                    ).first()
                    if not existing or existing.project_id != project_id or existing.file_type != "folder":
                        return None

                changed = False
                if existing.is_deleted:
                    existing.is_deleted = False
                    existing.deleted_at = None
                    changed = True

                if existing.parent_id is not None:
                    existing.parent_id = None
                    changed = True

                if changed:
                    existing.updated_at = advance_timestamp(existing.updated_at, now=utcnow())
                    self.session.add(existing)
                    self.session.flush()
                    self.session.refresh(existing)

                    log_with_context(
                        logger,
                        30,  # WARNING
                        "Repaired missing/deleted root folder",
                        project_id=project_id,
                        user_id=self.user_id,
                        folder_id=folder_id,
                        folder_title=existing.title,
                        project_type=project.project_type,
                    )

                return existing

            folder = File(
                id=folder_id,
                project_id=project_id,
                title=str(cfg.get("title") or "folder"),
                file_type="folder",
                order=int(cfg.get("order") or 0),
                parent_id=None,
            )
            try:
                with begin_file_creation_savepoint(self.session):
                    self.session.add(folder)
                    self.session.flush()
            except IntegrityError:
                existing = self.session.get(File, folder_id, populate_existing=True)
                if not existing:
                    raise
                return _repair_root_folder(folder_id)
            self.session.refresh(folder)

            log_with_context(
                logger,
                30,  # WARNING
                "Created missing root folder on-demand",
                project_id=project_id,
                user_id=self.user_id,
                folder_id=folder_id,
                folder_title=folder.title,
                project_type=project.project_type,
            )

            return folder

        # Normalize root-folder creation when parent_id == project_id, and resolve deterministic
        # logical folder aliases (draft/outline/character/lore/material/script) when unambiguous.
        if parent_id is not None:
            if file_type == FILE_TYPE_FOLDER and parent_id == project_id:
                log_with_context(
                    logger,
                    20,  # INFO
                    "Normalized project_id parent_id to root for folder creation",
                    project_id=project_id,
                    user_id=self.user_id,
                    title=title,
                )
                parent_id = None
            else:
                existing_parent = self.session.get(File, parent_id, populate_existing=True)
                if not existing_parent or existing_parent.is_deleted or existing_parent.project_id != project_id:
                    alias_target = resolve_logical_folder_alias(
                        self.session, project_id, project.project_type, parent_id
                    )
                    if alias_target is not None:
                        log_with_context(
                            logger,
                            20,  # INFO
                            "Resolved logical folder alias for create_file parent_id",
                            project_id=project_id,
                            user_id=self.user_id,
                            alias=parent_id,
                            resolved_parent_id=alias_target,
                        )
                        parent_id = alias_target

        # Validate parent_id exists and belongs to project
        if parent_id is not None:
            parent = self.session.get(File, parent_id, populate_existing=True)
            if not parent or parent.is_deleted or parent.project_id != project_id:
                # Best-effort repair for missing/deleted root folders (novel/short/screenplay)
                repaired_parent = _repair_root_folder(parent_id)
                if repaired_parent is not None:
                    parent = repaired_parent
                else:
                    # Recovery: screenplay projects do not have a "draft-folder".
                    # Some LLM calls may still pass "{project_id}-draft-folder" as the parent_id,
                    # which would otherwise hard-fail this tool call and interrupt the user flow.
                    should_fallback = (
                        project.project_type == "screenplay"
                        and parent_id == f"{project_id}-draft-folder"
                        and file_type in ("draft", "script", "document")
                    )
                    if should_fallback:
                        fallback_parent_id = f"{project_id}-script-folder"
                        fallback_parent = self.session.get(File, fallback_parent_id, populate_existing=True)
                        if not fallback_parent or fallback_parent.is_deleted:
                            fallback_parent = _repair_root_folder(fallback_parent_id)
                        if (
                            fallback_parent
                            and not fallback_parent.is_deleted
                            and fallback_parent.project_id == project_id
                        ):
                            log_with_context(
                                logger,
                                30,  # WARNING
                                "Parent file validation failed; falling back to screenplay script folder",
                                project_id=project_id,
                                user_id=self.user_id,
                                parent_id=parent_id,
                                fallback_parent_id=fallback_parent_id,
                                file_type=file_type,
                            )
                            parent_id = fallback_parent_id
                        else:
                            log_with_context(
                                logger,
                                30,  # WARNING: the model gets the folder ids and retries
                                "Parent file validation failed (fallback target missing)",
                                project_id=project_id,
                                user_id=self.user_id,
                                parent_id=parent_id,
                                fallback_parent_id=fallback_parent_id,
                            )
                            raise EditFileError(
                                _invalid_parent_message(parent_id, project_id, _get_expected_root_folders()),
                                error_type=EDIT_ERROR_INVALID_PARENT_ID,
                            )
                    else:
                        log_with_context(
                            logger,
                            30,  # WARNING: the model gets the folder ids and retries
                            "Parent file validation failed",
                            project_id=project_id,
                            user_id=self.user_id,
                            parent_id=parent_id,
                            file_type=file_type,
                        )
                        raise EditFileError(
                            _invalid_parent_message(parent_id, project_id, _get_expected_root_folders()),
                            error_type=EDIT_ERROR_INVALID_PARENT_ID,
                        )

        # 父节点必须是 folder（与 REST 层同一不变量，见 validate_parent_assignment）。
        # parent_id 直接来自 LLM，模型经常把「上一章的文件 id」当成 parent 传进来。
        # 这里不硬失败打断写作流（那会让本轮建档整体失败），而是就近上挂到最近的
        # folder 祖先并告警，保证「写出来的文件一定在文件树里可见」。
        parent_id = self._normalize_parent_to_folder(
            project_id,
            parent_id,
            title=title,
            file_type=file_type,
        )
        validate_parent_assignment(self.session, project_id, parent_id, refresh_parent=True)

        normalized_title = (title or "").strip()
        if normalized_title and normalized_title != title:
            title = normalized_title

        # Pre-compute sequence number for ordering + screenplay episode safeguards.
        seq_num = extract_sequence_number_with_metadata(
            title,
            metadata,
            file_type="script" if project.project_type == "screenplay" else file_type,
        )

        looks_like_episode = looks_like_screenplay_episode(
            project.project_type, project_id, parent_id, title, seq_num
        )

        # Guardrail: if the agent is writing an episode under the screenplay script folder,
        # normalize accidental draft/document file types to "script" to keep query/search stable.
        if looks_like_episode and file_type in {"draft", "document"}:
            log_with_context(
                logger,
                30,  # WARNING
                "Normalizing screenplay episode file_type to script",
                project_id=project_id,
                user_id=self.user_id,
                parent_id=parent_id,
                title=title,
                original_file_type=file_type,
            )
            file_type = "script"

        requested_order = int(order) if order is not None else None
        resolved_order = resolve_new_file_order(
            self.session,
            project_id,
            parent_id,
            title=title,
            metadata=metadata,
            file_type=file_type,
            requested_order=requested_order,
        )
        if requested_order is not None and resolved_order != requested_order:
            log_with_context(
                logger,
                30,  # WARNING
                "Resolved unset file order from structured sequence evidence",
                project_id=project_id,
                user_id=self.user_id,
                parent_id=parent_id,
                title=title,
                requested_order=requested_order,
                normalized_order=resolved_order,
                sequence_number=seq_num,
            )

        # Idempotency for screenplay episode streaming:
        # If an agent tries to create the same episode twice (often due to earlier
        # mismatched file_type/order), reuse the existing file to prevent duplicates.
        #
        # 复用分支的返回契约（不要再用 content="" 当协议信号）：
        # 这里返回**真实 content**，并附加显式字段 reused_existing / original_content_length。
        # 历史写法是把 content 谎报成 ""，只为让 StreamAdapter 进入 <file> 捕获模式；
        # 正常路径能跑通，但模型漏写 </file> 触发截断补全时，适配器以为目标文件本来
        # 就是空的，于是把残稿整体覆盖回去——整集正文被残稿吃掉且不可逆。
        # 现在由 StreamAdapter 依据 reused_existing 决定是否进入捕获，并据
        # original_content_length 判断「目标文件原本非空」以拒绝整体覆盖。
        if looks_like_episode and file_type == "script" and not content:
            from database import is_postgres

            existing_stmt = (
                select(File)
                .where(
                    File.project_id == project_id,
                    File.parent_id == parent_id,
                    File.title == title,
                    File.is_deleted.is_(False),
                )
                .order_by(
                    col(File.updated_at).desc(),  # type: ignore[attr-defined]
                    col(File.created_at).desc(),  # type: ignore[attr-defined]
                    col(File.id).desc(),  # type: ignore[attr-defined]
                )
            )
            if is_postgres:
                existing_stmt = existing_stmt.with_for_update(key_share=True)
            existing_files = list(self.session.exec(
                existing_stmt.execution_options(populate_existing=True)
            ).all())

            if existing_files:
                # Reuse the newest matching file; promote legacy draft/document into script.
                candidate = next(
                    (f for f in existing_files if f.file_type in {"script", "draft", "document"}),
                    None,
                )
                if candidate is not None:
                    lock_ctx = (
                        contextlib.nullcontext()
                        if is_postgres
                        else acquire_file_write_lock(candidate.id)
                    )
                    with lock_ctx:
                        if not is_postgres:
                            candidate = self.session.get(
                                File, candidate.id, populate_existing=True
                            )
                            if candidate is None or candidate.is_deleted:
                                raise ValueError("文件不存在或已删除")

                        changed = False
                        promoted = False

                        if candidate.file_type != "script":
                            candidate.file_type = "script"
                            promoted = True
                            changed = True

                        # Keep episode ordering stable: only fill order when it's unset (0).
                        if (candidate.order or 0) == 0 and resolved_order > 0:
                            candidate.order = resolved_order
                            changed = True

                        if changed:
                            candidate.updated_at = advance_timestamp(candidate.updated_at, now=utcnow())
                            self.session.add(candidate)
                            self.session.commit()
                            self.session.refresh(candidate)

                    log_with_context(
                        logger,
                        20,  # INFO
                        "Reusing existing screenplay episode file to prevent duplicates",
                        project_id=project_id,
                        user_id=self.user_id,
                        file_id=candidate.id,
                        title=title,
                        file_type=candidate.file_type,
                        promoted=promoted,
                        total_matches=len(existing_files),
                        original_content_length=len(candidate.content or ""),
                    )

                    reused = serialize_file(candidate)
                    original_content = candidate.content or ""
                    reused["content"] = original_content
                    reused["reused_existing"] = True
                    reused["original_content_length"] = len(original_content)
                    reused["mutation_applied"] = changed
                    return reused

        if normalize_quotes and content:
            content = strip_duplicate_leading_chapter_title(content, title, file_type)
        if normalize_quotes and content and file_type in NORMALIZED_QUOTE_FILE_TYPES:
            content = normalize_double_quotes(
                content,
                resolve_write_quote_style(
                    self.session,
                    project_id=project_id,
                    existing_content="",
                    incoming_text=content,
                    parent_id=parent_id,
                    order=resolved_order,
                ),
            )
        if normalize_quotes and content:
            if file_type == "draft" and _has_uniform_blank_lines(content):
                content = normalize_ai_draft_blank_lines(
                    content,
                    file_type,
                    reference=_resolve_draft_blank_line_reference(
                        self.session,
                        project_id=project_id,
                        existing_content="",
                        parent_id=parent_id,
                        order=resolved_order,
                    ),
                )
            content = normalize_ai_body_first_indent(content, file_type)

        file = File(
            project_id=project_id,
            title=title,
            content=content,
            file_type=file_type,
            parent_id=parent_id,
            order=resolved_order,
            file_metadata=self._serialize_metadata(metadata),
        )

        self.session.add(file)
        if content and file_type != FILE_TYPE_FOLDER:
            try:
                with self.session.begin_nested():
                    self.session.flush()
                    self._create_version(
                        file.id,
                        content,
                        change_type=CHANGE_TYPE_CREATE,
                        change_summary="创建文件",
                    )
            except Exception as exc:
                logger.warning(
                    "Failed to create initial file version; file will persist",
                    exc_info=True,
                    extra={"file_id": file.id, "error": str(exc)},
                )

        if file.file_type != FILE_TYPE_FOLDER:
            # 记这次自己写下的正文（提交前记、失败还原），不记 refresh 后的（提交后作者可能已经又存了一版）。
            with written_snapshot_for_commit(
                file.id, content or "", full=True, request_context=self.request_context
            ):
                self.session.commit()
        else:
            self.session.commit()
        self.session.refresh(file)

        if content and file.file_type != FILE_TYPE_FOLDER:
            activation_event_service.record_ai_write_accepted(
                self.session,
                user_id=self.user_id,
                project_id=file.project_id,
                file_id=file.id,
                file_type=file.file_type,
                tool="create_file",
            )


        log_with_context(
            logger,
            20,  # INFO
            "create_file completed",
            project_id=project_id,
            user_id=self.user_id,
            file_id=file.id,
            file_type=file.file_type,
            title=file.title,
            content_length=len(file.content or ""),
        )

        result = serialize_file(file)
        result["mutation_applied"] = True
        return result

    def update_file(
        self,
        id: str,
        title: str | None = None,
        content: str | None = None,
        parent_id: str | None = None,
        order: int | None = None,
        metadata: dict[str, Any] | None = None,
        normalize_quotes: bool = False,
        expected_updated_at: str | None = None,
    ) -> dict[str, Any]:
        """
        Update an existing file.

        Args:
            id: File ID to update
            title: New title
            content: New content
            parent_id: New parent ID
            order: New order
            metadata: New metadata (overwrites existing)
            normalize_quotes: In-app agent writes only. For draft/script files,
                normalize double quotes in the whole new ``content`` to the
                style of the body it replaces (or the previous chapter's);
                for draft files also restore a first paragraph indent the
                rest of the body uses (``normalize_ai_body_first_indent``).

        Returns:
            Updated file data

        Raises:
            PermissionError: If user doesn't have permission
            ValueError: If file not found
        """
        if title is not None:
            if "\x00" in title:
                title = title.replace("\x00", "")
            validate_file_title(title)
        if content is not None and "\x00" in content:
            content = content.replace("\x00", "")

        from database import is_postgres

        if parent_id is not None:
            target = self.session.get(File, id)
            if not target or target.is_deleted:
                raise ValueError("文件不存在或已删除")
            check_file_access_in_tool_context(
                self.session, target, self.user_id, request_context=self.request_context
            )
            lock_project_for_files(self.session, target.project_id, exclusive=True)

        if is_postgres:
            return self._update_file_impl(
                id, title, content, parent_id, order, metadata, normalize_quotes,
                expected_updated_at,
            )
        # SQLite has no row locks: serialize same-file writes with the
        # in-process per-file lock (shared with edit_file) so concurrent
        # tasks cannot interleave between our read, commit and version
        # snapshot.
        #
        # 必须走 acquire_file_write_lock 而不是裸 `with file_write_lock(id)`：
        # 这把条带锁与 edit_file 共用，裸阻塞获取一旦发生在事件循环线程上，
        # 整个进程会陪着等到对方释放（最坏是 SQLite busy_timeout 的 30 秒）。
        # acquire 版本在工作线程里语义完全不变，只在事件循环线程上改为有界等待。
        with acquire_file_write_lock(id):
            return self._update_file_impl(
                id, title, content, parent_id, order, metadata, normalize_quotes,
                expected_updated_at,
            )

    def _update_file_impl(
        self,
        id: str,
        title: str | None,
        content: str | None,
        parent_id: str | None,
        order: int | None,
        metadata: dict[str, Any] | None,
        normalize_quotes: bool = False,
        expected_updated_at: str | None = None,
    ) -> dict[str, Any]:
        log_with_context(
            logger,
            20,  # INFO
            "update_file started",
            file_id=id,
            user_id=self.user_id,
            has_title=title is not None,
            has_content=content is not None,
            content_length=len(content) if content else 0,
        )

        # Get file. Same locking/read discipline as FileEditor.edit_file: on
        # PostgreSQL hold a row lock (FOR NO KEY UPDATE, so the version
        # snapshot's FK insert from its independent session is not blocked)
        # until both content and snapshot are written; on SQLite force a
        # re-SELECT past the shared session's identity map so the update is
        # based on current DB state instead of a stale cached instance.
        from database import is_postgres

        if is_postgres:
            file = self.session.exec(
                select(File).where(File.id == id).with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            ).first()
        else:
            file = self.session.get(File, id, populate_existing=True)

        if not file or file.is_deleted:
            # Do not leak internal IDs to end users
            log_with_context(
                logger,
                40,  # ERROR
                "File not found",
                file_id=id,
                user_id=self.user_id,
            )
            raise ValueError("文件不存在或已删除")

        # Check permission (target must belong to the current tool-context project)
        check_file_access_in_tool_context(
            self.session, file, self.user_id, request_context=self.request_context
        )

        if expected_updated_at is not None:
            current_updated_at = file.updated_at.isoformat() if file.updated_at else None
            if current_updated_at != expected_updated_at:
                raise ConcurrentFileWriteError(
                    "文件在流式写入期间已被修改，本次整篇内容未保存"
                )

        # Store old content for version history
        old_content = file.content
        prospective_title_for_strip = title if title is not None else file.title

        if normalize_quotes and content:
            stripped_content = strip_duplicate_leading_chapter_title(
                content, prospective_title_for_strip, file.file_type
            )
            if stripped_content == content and file.title and file.title != prospective_title_for_strip:
                stripped_content = strip_duplicate_leading_chapter_title(
                    content, file.title, file.file_type
                )
            content = stripped_content
        if normalize_quotes and content and file.file_type in NORMALIZED_QUOTE_FILE_TYPES:
            content = normalize_double_quotes(
                content,
                resolve_write_quote_style(
                    self.session,
                    project_id=file.project_id,
                    existing_content=old_content or "",
                    incoming_text=content,
                    exclude_file_id=file.id,
                    parent_id=file.parent_id,
                    order=file.order,
                ),
            )
        if normalize_quotes and content:
            if file.file_type == "draft" and _has_uniform_blank_lines(content):
                content = normalize_ai_draft_blank_lines(
                    content,
                    file.file_type,
                    reference=_resolve_draft_blank_line_reference(
                        self.session,
                        project_id=file.project_id,
                        existing_content=old_content or "",
                        exclude_file_id=file.id,
                        parent_id=file.parent_id,
                        order=file.order,
                    ),
                )
            content = normalize_ai_body_first_indent(content, file.file_type, previous=old_content)

        prospective_title = title if title is not None else file.title
        prospective_content = content if content is not None else file.content
        prospective_parent_id = file.parent_id

        if parent_id is not None:
            # Empty string or "null" means move to root (no parent)
            if parent_id == "" or parent_id == "null":
                prospective_parent_id = None
            else:
                # Validate parent exists
                parent = self.session.get(File, parent_id, populate_existing=True)
                if not parent or parent.is_deleted or parent.project_id != file.project_id:
                    raise ValueError(f"Parent file {parent_id} not found in same project")
                # 与 create_file 走同一套「必须挂在 folder 下」的不变量：先就近
                # 归一到最近的 folder 祖先，再做完整校验（含自引用/成环拒绝）。
                normalized_parent_id = self._normalize_parent_to_folder(
                    file.project_id,
                    parent_id,
                    title=prospective_title,
                    file_type=file.file_type,
                    file_id=file.id,
                    refresh_nodes=True,
                )
                validate_parent_assignment(
                    self.session,
                    file.project_id,
                    normalized_parent_id,
                    moving_file_id=file.id,
                    refresh_parent=True,
                )
                prospective_parent_id = normalized_parent_id

        prospective_metadata = self._serialize_metadata(metadata) if metadata is not None else file.file_metadata
        prospective_order = file.order

        if order is not None or title is not None or metadata is not None:
            prospective_order = resolve_persisted_sequence_order(
                order if order is not None else file.order,
                title=prospective_title,
                metadata=metadata if metadata is not None else file.get_metadata(),
                file_type=file.file_type,
            )

        # AI 整篇覆盖前，先把还没进历史的当前正文（例如作者手动改过、没生成
        # 版本）备份成系统版本；在任何字段改动之前做，savepoint 失败也不会
        # 牵连本次写入。
        if content is not None and content != old_content:
            stage_pre_ai_write_backup(self.session, id, old_content or "")

        file.title = prospective_title
        file.content = prospective_content
        file.parent_id = prospective_parent_id
        file.file_metadata = prospective_metadata
        file.order = prospective_order

        # Update timestamp
        file.updated_at = advance_timestamp(file.updated_at, now=utcnow())

        # Check if content changed
        content_changed = content is not None and content != old_content

        # Stage content and snapshot in one locked transaction. The savepoint
        # lets content persist even if version generation itself fails.
        if content_changed:
            try:
                with self.session.begin_nested():
                    self._create_version(id, content)
            except Exception as exc:
                logger.warning(
                    "Failed to create file version; content will persist",
                    exc_info=True,
                    extra={"file_id": id, "error": str(exc)},
                )

        if content_changed:
            # 记这次自己写下的整份正文（提交前记、失败还原），不记 refresh 后的（提交后作者可能已经又存了一版）。
            with written_snapshot_for_commit(
                file.id, prospective_content or "", full=True, request_context=self.request_context
            ):
                self.session.commit()
        else:
            self.session.commit()
        self.session.refresh(file)

        if content_changed:
            activation_event_service.record_ai_write_accepted(
                self.session,
                user_id=self.user_id,
                project_id=file.project_id,
                file_id=file.id,
                file_type=file.file_type,
                tool="update_file",
            )


        log_with_context(
            logger,
            20,  # INFO
            "update_file completed",
            file_id=id,
            user_id=self.user_id,
            project_id=file.project_id,
            content_changed=content_changed,
        )

        result = serialize_file(file)
        result["content_changed"] = content_changed
        return result

    def delete_file_with_meta(
        self,
        id: str,
        recursive: bool = False,
    ) -> dict[str, Any]:
        """Soft-delete a file (and optionally its live subtree) and return deletion metadata."""
        # recursive 直接来自 LLM 的工具参数。工具调用走 strict_json_schema=False，
        # schema 里的 "type": "boolean" 在运行时没有约束力，模型完全可能发来
        # 字符串 "false"/"0"，而朴素的 `if recursive:` 会把它判成真——
        # 「只删这一个文件」当场变成「递归软删整棵子树」。
        # 这里先用 coerce_bool 收敛成真 bool，下面再用 `is True` 判断：
        # 即便上游某条入口漏了强转，也不会误触发级联删除。
        recursive = coerce_bool(recursive)

        log_with_context(
            logger,
            20,  # INFO
            "delete_file started",
            file_id=id,
            user_id=self.user_id,
            recursive=recursive,
        )

        # Get file
        file = self.session.get(File, id)

        if not file or file.is_deleted:
            # Do not leak internal IDs to end users
            log_with_context(
                logger,
                40,  # ERROR
                "File not found",
                file_id=id,
                user_id=self.user_id,
            )
            raise ValueError("文件不存在或已删除")

        # Check permission (target must belong to the current tool-context project)
        check_file_access_in_tool_context(
            self.session, file, self.user_id, request_context=self.request_context
        )

        lock_project_for_files(self.session, file.project_id, exclusive=True)
        from database import is_postgres

        lock_ctx = contextlib.nullcontext() if is_postgres else acquire_file_write_lock(id)
        with lock_ctx:
            query = select(File).where(File.id == id)
            if is_postgres:
                query = query.with_for_update(key_share=True)
            file = self.session.exec(query.execution_options(populate_existing=True)).first()
            if not file or file.is_deleted:
                raise ValueError("文件不存在或已删除")
            check_file_access_in_tool_context(
                self.session, file, self.user_id, request_context=self.request_context
            )

            now = utcnow()
            if recursive is True:
                deleted = load_live_subtree_postorder(self.session, file)
                for item in deleted:
                    item.is_deleted = True
                    item.deleted_at = now
                    item.updated_at = advance_timestamp(item.updated_at, now=now)
            else:
                file.is_deleted = True
                file.deleted_at = now
                file.updated_at = advance_timestamp(file.updated_at, now=now)
                deleted = [file]
                self.session.add(file)

            # Keep postcommit logging and returned metadata independent of expired rows.
            project_id = file.project_id
            deleted_count = len(deleted)
            deleted_meta = {
                "id": file.id,
                "title": file.title,
                "file_type": file.file_type,
                "deleted_at": normalize_datetime_to_utc(now).isoformat(),
            }
            self.session.commit()

        log_with_context(
            logger,
            20,  # INFO
            "delete_file completed",
            file_id=id,
            user_id=self.user_id,
            project_id=project_id,
            deleted_count=deleted_count,
            recursive=recursive,
        )

        return deleted_meta

    def delete_file(
        self,
        id: str,
        recursive: bool = False,
    ) -> bool:
        """Delete a file (soft delete); returns True on success."""
        self.delete_file_with_meta(id=id, recursive=recursive)
        return True

    def query_files(
        self,
        project_id: str,
        id: str | None = None,
        ids: Sequence[str] | None = None,
        query: str | None = None,
        file_type: str | None = None,
        file_types: list[str] | None = None,
        parent_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        response_mode: str | None = None,
        content_preview_chars: int | None = None,
        include_content: bool | None = None,
    ) -> list[dict[str, Any]]:
        """
        Query and search files (unified method).

        Supports exact single/batch ID lookup, keyword search, type filtering and parent filtering.

        Args:
            project_id: Project ID
            id: Exact file ID lookup (optional, overrides keyword search)
            ids: Batch exact file ID lookup (optional, deduplicated and capped at 5, preserves order)
            query: Search keyword for title/content (optional)
            file_type: Single file type filter (optional)
            file_types: Multiple file types filter (optional, use this OR file_type)
            parent_id: Parent file ID filter (optional)
            limit: Maximum results
            offset: Offset for pagination
            response_mode: Response format mode ("summary" or "full"). None =
                auto: full when ``id`` or ``ids`` is given, summary otherwise (see
                ``resolve_query_files_response_mode``)
            content_preview_chars: Preview length in summary mode (None = default 200)
            include_content: Backward-compatible override; True forces full content

        Returns:
            List of file data

        Raises:
            PermissionError: If user doesn't have permission
        """
        # include_content 是三值语义：None=未指定（按 response_mode 走），
        # True=强制返回全文。它同样来自 LLM 参数，字符串 "false" 会被下游的
        # `include_content is True` 之外的真值判断带偏，也会让日志里的取值失真，
        # 因此在入口就收敛成真 bool（None 保持 None，不丢「未指定」语义）。
        if include_content is not None:
            include_content = coerce_bool(include_content)
        target_ids, _ = normalize_query_file_ids(
            file_id=id,
            file_ids=ids,
            max_ids=QUERY_FILES_MAX_BATCH_IDS,
        )
        explicit_full = (
            include_content is True
            or (isinstance(response_mode, str) and response_mode.strip().lower() == "full")
        )
        normalized_query = query.strip() if isinstance(query, str) and query.strip() else None
        response_mode = resolve_query_files_response_mode(
            response_mode,
            file_id=id,
            file_ids=target_ids or None,
            include_content=include_content,
            content_preview_chars=content_preview_chars,
            query=normalized_query,
        )

        # Check project permission
        check_project_ownership(self.session, project_id, self.user_id)

        # Fast path: exact single/batch ID lookup (single SQL IN query scoped to project_id + is_deleted=False).
        if target_ids:
            id_filter = File.id == target_ids[0] if len(target_ids) == 1 else File.id.in_(target_ids)
            stmt = select(File).where(
                id_filter,
                File.project_id == project_id,
                File.is_deleted.is_(False),
            )
            if file_types:
                stmt = stmt.where(File.file_type.in_(file_types))  # type: ignore[attr-defined]
            if file_type:
                stmt = stmt.where(File.file_type == file_type)
            if parent_id is not None:
                stmt = stmt.where(File.parent_id == parent_id)
            if normalized_query and not explicit_full:
                stmt = stmt.where(
                    (File.title.contains(normalized_query, autoescape=True))  # type: ignore[attr-defined]
                    | (File.content.contains(normalized_query, autoescape=True))  # type: ignore[attr-defined]
                )
        else:
            # limit/offset apply to the MERGED type set, as on the full path.
            target_types = file_types or ([file_type] if file_type else None)
            stmt = self._query_files_page(
                project_id=project_id,
                file_types=target_types,
                query=query,
                parent_id=parent_id,
                limit=limit,
                offset=offset,
            )

        preview_length = _summary_projection_preview_length(
            response_mode, content_preview_chars, include_content
        )
        rows = self._execute_query_files(stmt, preview_length)
        if len(target_ids) > 1 and rows:
            order_index = {fid: idx for idx, fid in enumerate(target_ids)}
            rows.sort(key=lambda row: order_index.get(str(row[0].id), len(target_ids)))
        files = [file for file, _, _ in rows]
        previews = {file.id: preview for file, preview, _ in rows}
        content_lengths = {file.id: content_length for file, _, content_length in rows}

        row_count = len(files)
        serialized = [
            serialize_query_file(
                file,
                response_mode=response_mode,
                content_preview_chars=resolve_summary_preview_chars_for_listing(
                    file.file_type,
                    row_count=row_count,
                    has_query=bool(normalized_query),
                    has_exact_ids=bool(target_ids),
                    explicit_preview_chars=content_preview_chars,
                ),
                include_content=include_content,
                preloaded_content_preview=previews[file.id],
                preloaded_content_length=content_lengths[file.id],
            )
            for file in files
        ]
        return serialized

    def _execute_query_files(
        self,
        stmt: SelectOfScalar[File],
        preview_length: int | None,
    ) -> list[tuple[File, str | None, int | None]]:
        """返回 (File, SQL 投影的预览, SQL 计算的正文长度)；不走投影时后两者为 None。"""
        dialect = self.session.get_bind().dialect.name
        if preview_length is None or dialect not in {"postgresql", "sqlite"}:
            return [(file, None, None) for file in self.session.exec(stmt).all()]

        content_column = cast(InstrumentedAttribute[str], File.content)
        preview: ColumnElement[Any]
        if preview_length == 0:
            preview = literal("")
        else:
            preview = func.substr(content_column, 1, preview_length)
            if dialect == "sqlite":
                # SQLite text substr stops at NUL. Preserve Python slicing by
                # loading the separate full value ONLY for legacy NUL rows.
                preview = case(
                    (func.instr(content_column, func.char(0)) > 0, content_column),
                    else_=preview,
                )
        # summary 也要告诉模型全文多长（content_length / content_truncated），
        # 长度同样在 SQL 里算，不把正文拉进 Python。PostgreSQL 与 SQLite 的 length()
        # 都按字符计数，与 Python len() 一致；SQLite 的 length() 遇 NUL 截止，含 NUL
        # 的旧行返回 NULL，由序列化层用（此时完整的）预览值自行计算。
        content_length: ColumnElement[Any] = func.length(content_column)
        if dialect == "sqlite":
            nul_free = func.instr(content_column, func.char(0)) == 0
            content_length = case((nul_free, content_length), else_=literal(None))
            if preview_length == 0:
                # 预览为 0 时含 NUL 的旧行同样取完整值，长度才算得出来。
                preview = case((nul_free, preview), else_=content_column)
        projected_stmt = stmt.options(defer(content_column)).add_columns(
            preview.label("_query_content_preview"),
            content_length.label("_query_content_length"),
        )
        # exec() scalarizes SelectOfScalar even after add_columns; execute()
        # retains both the real File and the separate, non-hydrating preview.
        return [
            (file, preview, length)
            for file, preview, length in self.session.execute(projected_stmt).all()
        ]


    # ========== Helper Methods ==========

    def _normalize_parent_to_folder(
        self,
        project_id: str,
        parent_id: str | None,
        *,
        title: str,
        file_type: str,
        file_id: str | None = None,
        refresh_nodes: bool = False,
    ) -> str | None:
        """把「挂到非 folder 节点下」的父节点就近归一到最近的 folder 祖先。

        为什么要归一而不是直接报错：parent_id 来自 LLM，模型高频把「上一章的
        文件 id」当作 parent 传进来。硬失败会打断整轮写作（模型往往原样重试），
        而归一后的结果恰好就是用户期望的位置（同一个章节文件夹）。
        真正非法、归一也救不了的情况（跨项目 / 已删除 / 成环）由随后的
        validate_parent_assignment 拒绝。

        Returns:
            归一后的 parent_id；一路向上都没有 folder 时返回 None（挂到根层）。
        """
        if parent_id is None:
            return None

        parent = self.session.get(File, parent_id, populate_existing=refresh_nodes)
        if parent is None or parent.is_deleted or parent.project_id != project_id:
            # 交给 validate_parent_assignment 统一报错，这里不做猜测
            return parent_id
        if parent.file_type == FILE_TYPE_FOLDER:
            return parent_id

        fallback_parent_id = find_nearest_folder_ancestor(
            self.session, project_id, parent_id, refresh_nodes=refresh_nodes,
        )

        log_with_context(
            logger,
            30,  # WARNING
            "Parent is not a folder; re-anchoring to nearest folder ancestor",
            project_id=project_id,
            user_id=self.user_id,
            file_id=file_id,
            requested_parent_id=parent_id,
            requested_parent_type=parent.file_type,
            resolved_parent_id=fallback_parent_id,
            title=title,
            file_type=file_type,
        )

        return fallback_parent_id

    def _query_files_page(
        self,
        project_id: str,
        file_types: list[str] | None,
        query: str | None,
        parent_id: str | None,
        limit: int,
        offset: int,
    ) -> SelectOfScalar[File]:
        """
        Query one page of files, optionally filtered to the given types.

        limit/offset are applied to the single combined statement, so they
        keep their declared semantics regardless of how many types are given.

        Args:
            project_id: Project ID
            file_types: File type filter (None for all types)
            query: Search keyword (optional)
            parent_id: Parent ID filter (optional)
            limit: Max results
            offset: Offset for pagination

        Returns:
            Statement for one page of File objects
        """
        # Build base query
        stmt = select(File).where(
            File.project_id == project_id,
            File.is_deleted.is_(False)
        )

        # Apply file type filter
        if file_types:
            stmt = stmt.where(File.file_type.in_(file_types))  # type: ignore[attr-defined]

        # Apply keyword search
        if query:
            stmt = stmt.where(
                (File.title.contains(query, autoescape=True))  # type: ignore[attr-defined]
                | (File.content.contains(query, autoescape=True))  # type: ignore[attr-defined]
            )

        # Apply parent filter
        if parent_id is not None:
            stmt = stmt.where(File.parent_id == parent_id)

        # Order and paginate. The id tiebreaker makes the total order
        # deterministic so pagination cannot duplicate/skip rows when
        # order/created_at tie across types.
        stmt = stmt.order_by(
            File.order.asc(),  # type: ignore[attr-defined]
            col(File.created_at).desc(),
            col(File.id).asc(),
        )
        stmt = stmt.offset(offset).limit(limit)

        return stmt

    def _serialize_metadata(self, metadata: dict[str, Any] | None) -> str | None:
        """Serialize metadata dict to JSON string."""
        if metadata is None:
            return None
        return json.dumps(metadata)

    def _create_version(
        self,
        file_id: str,
        content: str,
        *,
        change_type: str = CHANGE_TYPE_AI_EDIT,
        change_summary: str = "AI 更新文件内容",
    ) -> None:
        """Stage version history in the caller's content transaction."""
        FileVersionService().create_version(
            session=self.session,
            file_id=file_id,
            new_content=content,
            change_type=change_type,
            change_source=CHANGE_SOURCE_AI,
            change_summary=change_summary,
            commit=False,
        )


__all__ = [
    "FileCRUD",
    "find_nearest_folder_ancestor",
    "is_descendant_of",
    "looks_like_screenplay_episode",
    "normalize_ai_draft_blank_lines",
    "prepare_ai_chapter_replacement_body",
    "resolve_create_target",
    "strip_duplicate_leading_chapter_title",
    "validate_parent_assignment",
]
