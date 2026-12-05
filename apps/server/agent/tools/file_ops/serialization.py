"""
File serialization utilities for converting File models to JSON-safe dicts.

This module provides serialization functions that convert SQLModel File objects
into JSON-serializable dictionaries, handling special types like datetime objects.
"""

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal, cast

from agent.constants import CONTENT_FILE_TYPES
from models import File
from utils.text_metrics import count_words

QUERY_FILES_RESPONSE_MODE_SUMMARY = "summary"
QUERY_FILES_RESPONSE_MODE_FULL = "full"
QUERY_FILES_DEFAULT_RESPONSE_MODE = QUERY_FILES_RESPONSE_MODE_SUMMARY
QUERY_FILES_DEFAULT_CONTENT_PREVIEW_CHARS = 200
QUERY_FILES_DEFAULT_LIMIT = 50
# 不按 id 的全文列表查询，未显式给 limit 时的默认条数（见 mcp_tools._query_files_sync）。
QUERY_FILES_FULL_MODE_DEFAULT_LIMIT = 10
# 不按 id/ids、不带 query 的全文列表总正文上限：保留小体量人物卡/设定集一枪读完，超出则自动降级为 summary。
QUERY_FILES_LIST_FULL_MAX_TOTAL_CHARS = 25_000
# 纯目录列表（无 id/ids、无 query）行数超过阈值时收紧默认预览长度：正文缩至 60 字，设定/大纲/人物保 100 字。
QUERY_FILES_LARGE_LISTING_ROW_THRESHOLD = 20
QUERY_FILES_LARGE_LISTING_CONTENT_PREVIEW_CHARS = 60
QUERY_FILES_LARGE_LISTING_REFERENCE_PREVIEW_CHARS = 100
# query_files(ids=[...]) 单次批量读取的最大文件数。
QUERY_FILES_MAX_BATCH_IDS = 5

# query_files 返回行省略模型与前端均不读取的数据库元字段；
# create_file / write_chapter 保留 updated_at（StreamAdapter 用作 baseline_updated_at）。
QUERY_FILES_OMITTED_FIELDS: frozenset[str] = frozenset(
    {"project_id", "created_at", "updated_at", "is_deleted", "deleted_at", "revision"}
)
WRITE_FILE_OMITTED_FIELDS: frozenset[str] = frozenset(
    {"project_id", "created_at", "is_deleted", "deleted_at", "revision"}
)
_REDUNDANT_METADATA_KEYS: frozenset[str] = frozenset({"word_count", "word_count_rev"})

QueryFilesResponseMode = Literal["summary", "full"]


def normalize_query_file_ids(
    *,
    file_id: Any = None,
    file_ids: Any = None,
    max_ids: int = QUERY_FILES_MAX_BATCH_IDS,
) -> tuple[list[str], list[str]]:
    """校验、去重并截断 query_files 的 id / ids 参数，返回 (待查 ids, 超出上限被截掉的 ids)。

    规则：
    - 两者都未传或为 None 时返回 ([], [])；
    - 显式传了 ids 时必须是 list/tuple，且每个元素必须是字符串，空列表报错；
    - 同时传 id 和 ids 时合并（id 在前）并按首次出现顺序去重；
    - 去重后超过 max_ids（默认 5）时截断到前 max_ids 个，并在第二项返回剩余 id。
    """
    ordered: list[str] = []
    if file_id is not None:
        if not isinstance(file_id, str):
            raise ValueError("id 必须是字符串文件 ID")
        cleaned_single = file_id.strip()
        if cleaned_single:
            ordered.append(cleaned_single)

    has_batch_arg = file_ids is not None
    if has_batch_arg:
        if isinstance(file_ids, str | bytes) or not isinstance(file_ids, Sequence):
            raise ValueError(f"ids 必须是文件 ID 列表（最多 {max_ids} 个）")
        batch_cleaned: list[str] = []
        for item in file_ids:
            if not isinstance(item, str):
                raise ValueError("ids 里的每一项都必须是字符串文件 ID")
            cleaned = item.strip()
            if cleaned:
                batch_cleaned.append(cleaned)
        if not batch_cleaned and not ordered:
            raise ValueError(f"ids 不能为空，请传入 1–{max_ids} 个有效文件 ID")
        ordered.extend(batch_cleaned)

    deduped = list(dict.fromkeys(ordered))
    return deduped[:max_ids], deduped[max_ids:]


def serialize_file(
    file: File,
    *,
    include_content: bool = True,
    content_preview_chars: int | None = None,
    preloaded_content_preview: str | None = None,
    preloaded_content_length: int | None = None,
    omit_fields: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Serialize a File model to a JSON-safe dict.

    This function converts a File model instance into a dictionary that can be
    safely serialized to JSON. It handles datetime objects by converting them
    to ISO format strings. In summary mode (`include_content=False`), it strips
    full content and returns a preview.

    Args:
        file: A File model instance to serialize
        include_content: Whether to include full `content` field
        content_preview_chars: Preview length used when `include_content=False`
        preloaded_content_preview: SQL-projected preview (summary fast path)
        preloaded_content_length: SQL-projected full content length (summary fast path)
        omit_fields: Optional set of DB column names to exclude from the returned dict

    Summary mode also returns ``content_length`` (full content length in chars)
    and ``content_truncated`` (preview shorter than the content), so the model can
    tell a preview apart from a genuinely short file and knows when to read full.

    ``word_count`` uses ``utils.text_metrics.count_words`` — the same definition as
    the editor's word count (frontend ``countWords``). Full mode always returns it;
    summary mode only when the preview is the whole content (``content_truncated``
    is false), because a word count derived from a preview would be wrong.
    ``content_length`` stays a character count and is not what the author calls
    「字数」. Redundant ``word_count`` / ``word_count_rev`` keys inside
    ``file_metadata`` are stripped (and ``file_metadata`` is omitted when null or
    empty); the database row is untouched.

    Returns:
        A dictionary representation of the file with datetime fields converted
        to ISO format strings
    """
    exclude: set[str] = set(omit_fields) if omit_fields else set()
    if not include_content and preloaded_content_preview is not None:
        exclude.add("content")
    data = file.model_dump(exclude=exclude) if exclude else file.model_dump()
    # Convert datetime fields to ISO strings
    if isinstance(data.get("created_at"), datetime):
        data["created_at"] = data["created_at"].isoformat()
    if isinstance(data.get("updated_at"), datetime):
        data["updated_at"] = data["updated_at"].isoformat()

    if include_content:
        word_count = count_words(data.get("content") or "")
        data["word_count"] = word_count
        _clean_file_metadata(data)
        return data

    preview_length = _normalize_content_preview_chars(content_preview_chars)
    content = data.pop("content", None) or ""
    if preloaded_content_preview is not None:
        content = preloaded_content_preview
    if preloaded_content_preview is not None and isinstance(preloaded_content_length, int):
        content_length = preloaded_content_length
    else:
        # 未走 SQL 投影（或 SQLite 含 NUL 的旧行，投影直接给了完整正文）时，content 就是全文。
        content_length = len(content)
    preview = content[:preview_length]
    data["content_preview"] = preview
    data["content_length"] = content_length
    data["content_truncated"] = content_length > len(preview)
    if not data["content_truncated"]:
        word_count = count_words(preview)
        data["word_count"] = word_count
    _clean_file_metadata(data)
    return data


def _clean_file_metadata(data: dict[str, Any]) -> None:
    """去掉 file_metadata 里与顶层 word_count 重复的缓存字段，并在为空 / null 时省略整个键。

    file_metadata 里缓存的 word_count / word_count_rev 既可能过时，又与顶层 word_count 重复；
    只改序列化副本，不写库。非 JSON 字符串保持原样。
    """
    raw = data.get("file_metadata")
    if raw is None or raw == "":
        data.pop("file_metadata", None)
        return
    if not isinstance(raw, str):
        return
    try:
        metadata = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return
    if not isinstance(metadata, dict):
        return
    cleaned = {key: value for key, value in metadata.items() if key not in _REDUNDANT_METADATA_KEYS}
    if not cleaned:
        data.pop("file_metadata", None)
        return
    data["file_metadata"] = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))


def serialize_query_file(
    file: File,
    *,
    response_mode: QueryFilesResponseMode | str = QUERY_FILES_DEFAULT_RESPONSE_MODE,
    content_preview_chars: int | None = QUERY_FILES_DEFAULT_CONTENT_PREVIEW_CHARS,
    include_content: bool | None = None,
    preloaded_content_preview: str | None = None,
    preloaded_content_length: int | None = None,
) -> dict[str, Any]:
    """Serialize File for query_files output mode.

    Args:
        file: File model
        response_mode: "summary" or "full"
        content_preview_chars: Preview length for summary mode
        include_content: Backward-compatible override. `True` forces full mode.

    Returns:
        Serialized file payload based on selected mode.
    """
    normalized_mode = _normalize_response_mode(response_mode)
    should_include_content = (
        include_content is True or normalized_mode == QUERY_FILES_RESPONSE_MODE_FULL
    )
    return serialize_file(
        file,
        include_content=should_include_content,
        content_preview_chars=content_preview_chars,
        preloaded_content_preview=preloaded_content_preview,
        preloaded_content_length=preloaded_content_length,
        omit_fields=QUERY_FILES_OMITTED_FIELDS,
    )


def resolve_query_files_response_mode(
    response_mode: str | None,
    *,
    file_id: str | None,
    file_ids: Sequence[str] | None = None,
    include_content: bool | None,
    content_preview_chars: int | None,
    query: str | None = None,
) -> str:
    """决定 query_files 未显式给 response_mode 时用哪种模式。

    按 id / ids 精确读取（不带 query）默认返回全文：模型按 id 读已知文件，几乎总是要读正文；
    同时传 id / ids 与 query 时默认走 summary 搜索（返回命中片段，不整篇灌入正文），除非显式
    要求 response_mode="full" 或 include_content=True。
    显式参数优先：include_content=True → full；给了 response_mode → 原样使用
    （非法值留给序列化时报错，保持「空结果不报错」的既有时序）；include_content=False
    或显式给了 content_preview_chars（想要预览）→ summary。其余（列表/搜索）默认 summary。
    """
    if include_content is True:
        return QUERY_FILES_RESPONSE_MODE_FULL
    if isinstance(response_mode, str) and response_mode.strip():
        return response_mode
    if response_mode is not None and not isinstance(response_mode, str):
        return response_mode  # 非法类型：交给 _normalize_response_mode 报错
    if include_content is False or content_preview_chars is not None:
        return QUERY_FILES_RESPONSE_MODE_SUMMARY
    if isinstance(query, str) and query.strip():
        return QUERY_FILES_RESPONSE_MODE_SUMMARY
    if (file_id or "").strip() or (
        isinstance(file_ids, Sequence)
        and not isinstance(file_ids, str | bytes)
        and any(isinstance(item, str) and item.strip() for item in file_ids)
    ):
        return QUERY_FILES_RESPONSE_MODE_FULL
    return QUERY_FILES_DEFAULT_RESPONSE_MODE


def _summary_projection_preview_length(
    response_mode: str,
    content_preview_chars: int | None,
    include_content: bool | None,
) -> int | None:
    """Return an eligible summary length without changing per-row error timing."""
    try:
        if (
            include_content is True
            or _normalize_response_mode(response_mode) != QUERY_FILES_RESPONSE_MODE_SUMMARY
        ):
            return None
        return _normalize_content_preview_chars(content_preview_chars)
    except (ValueError, TypeError, AttributeError):
        # Invalid options must still succeed on empty results and fail only when
        # the existing serializer visits a row. Full mode ignores preview errors.
        return None


def _normalize_response_mode(response_mode: str) -> QueryFilesResponseMode:
    mode = (response_mode or QUERY_FILES_DEFAULT_RESPONSE_MODE).strip().lower()
    if mode not in {QUERY_FILES_RESPONSE_MODE_SUMMARY, QUERY_FILES_RESPONSE_MODE_FULL}:
        raise ValueError("response_mode must be 'summary' or 'full'")
    return cast(QueryFilesResponseMode, mode)


def _normalize_content_preview_chars(content_preview_chars: int | None) -> int:
    if content_preview_chars is None:
        return QUERY_FILES_DEFAULT_CONTENT_PREVIEW_CHARS
    if isinstance(content_preview_chars, bool) or not isinstance(content_preview_chars, int):
        raise ValueError("content_preview_chars must be a non-negative integer")
    if content_preview_chars < 0:
        raise ValueError("content_preview_chars must be a non-negative integer")
    return content_preview_chars


def resolve_summary_preview_chars_for_listing(
    file_type: str | None,
    *,
    row_count: int,
    has_query: bool,
    has_exact_ids: bool,
    explicit_preview_chars: int | None,
) -> int | None:
    """Resolve effective summary preview length for pure directory listings over 20 rows.

    Explicit caller overrides, exact-ID reads, keyword searches, and small listings
    (``<= 20`` rows) keep their existing preview length. On large pure directory listings
    (``> 20`` rows, no ``query`` and no ``id``/``ids``), ``draft``/``script`` rows shrink
    to 60 chars while ``outline``/``character``/``lore`` and other reference rows keep
    100 chars so project discovery quality stays intact.
    """
    if explicit_preview_chars is not None:
        return explicit_preview_chars
    if has_exact_ids or has_query or row_count <= QUERY_FILES_LARGE_LISTING_ROW_THRESHOLD:
        return None
    if file_type in CONTENT_FILE_TYPES:
        return QUERY_FILES_LARGE_LISTING_CONTENT_PREVIEW_CHARS
    return QUERY_FILES_LARGE_LISTING_REFERENCE_PREVIEW_CHARS


def downgrade_full_row_to_summary(
    row: dict[str, Any],
    *,
    content_preview_chars: int | None = None,
) -> dict[str, Any]:
    """Convert a full-serialized query_files row dict into summary shape without DB re-query."""
    preview_length = _normalize_content_preview_chars(content_preview_chars)
    summary = dict(row)
    raw_content = summary.pop("content", None)
    content = raw_content if isinstance(raw_content, str) else ""
    content_length = len(content)
    preview = content[:preview_length]
    summary["content_preview"] = preview
    summary["content_length"] = content_length
    summary["content_truncated"] = content_length > len(preview)
    if summary["content_truncated"]:
        summary.pop("word_count", None)
    else:
        summary["word_count"] = count_words(preview)
    return summary


__all__ = [
    "serialize_file",
    "serialize_query_file",
    "downgrade_full_row_to_summary",
    "resolve_summary_preview_chars_for_listing",
    "QUERY_FILES_RESPONSE_MODE_SUMMARY",
    "QUERY_FILES_RESPONSE_MODE_FULL",
    "QUERY_FILES_DEFAULT_RESPONSE_MODE",
    "QUERY_FILES_DEFAULT_CONTENT_PREVIEW_CHARS",
    "QUERY_FILES_DEFAULT_LIMIT",
    "QUERY_FILES_FULL_MODE_DEFAULT_LIMIT",
    "QUERY_FILES_LIST_FULL_MAX_TOTAL_CHARS",
    "QUERY_FILES_LARGE_LISTING_ROW_THRESHOLD",
    "QUERY_FILES_LARGE_LISTING_CONTENT_PREVIEW_CHARS",
    "QUERY_FILES_LARGE_LISTING_REFERENCE_PREVIEW_CHARS",
    "QUERY_FILES_MAX_BATCH_IDS",
    "QUERY_FILES_OMITTED_FIELDS",
    "WRITE_FILE_OMITTED_FIELDS",
    "normalize_query_file_ids",
    "resolve_query_files_response_mode",
]
