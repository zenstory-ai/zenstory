"""Pydantic v2 tool input models and compact JSON Schema export.

Single source of truth for:
1. Provider-neutral tool JSON Schemas (``tool_schemas.py`` exports ``TOOL_SCHEMAS``
   directly from these models via ``export_tool_schema`` with zero Pydantic v2
   ``title`` / ``$defs`` / ``anyOf[..., null]`` token bloat).
2. Runtime argument validation, alias resolution (``AliasChoices``), loose-bool
   coercion (``BeforeValidator(coerce_bool)``), strict non-bool integer checks,
   and uniform structured Chinese validation errors for ``mcp_tools.py`` and
   ``agent/runtime/tool_executor.py``.

Important invariants:
- ``strict=False`` + ``json_repair`` in ``agent/runtime/tool_executor.py`` remain
  intact for DeepSeek / MiniMax Chat Completions compatibility.
- Open ``metadata: dict[str, Any]`` and ``minimum`` / ``maxLength`` constraints
  are preserved without strict-mode rejection.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    WithJsonSchema,
    field_validator,
    model_validator,
)

from agent.constants import coerce_bool
from config.project_status import PROJECT_STATUS_MAX_LENGTHS, PROJECT_STATUS_RECOMMENDED_TARGETS

TOOL_INPUT_VALIDATION_ERROR_TYPE = "invalid_tool_input"

_FILE_TYPE_SCHEMA_VALUES = ("outline", "character", "lore", "snippet", "document", "folder")
_ALL_FILE_TYPE_VALUES = ("outline", "character", "lore", "draft", "script", "snippet", "document", "folder")
_EDIT_OP_SCHEMA_VALUES = ("replace", "append", "insert_after", "insert_before")

AllFileType = Literal["outline", "character", "lore", "draft", "script", "snippet", "document", "folder"]
CreateSchemaFileType = Literal["outline", "character", "lore", "snippet", "document", "folder"]
ChapterFileType = Literal["draft", "script"]
EditOpType = Literal["replace", "insert_after", "insert_before", "append", "prepend", "delete"]
EditMatchMode = Literal["auto", "exact"]
ArtifactFileType = Literal["outline", "draft", "script", "character", "lore", "snippet", "document"]


# ---------------------------------------------------------------------------
# Shared validators & annotated types
# ---------------------------------------------------------------------------


def _coerce_bool_false(value: Any) -> bool:
    return coerce_bool(value, default=False)


def _coerce_bool_true(value: Any) -> bool:
    if value is None:
        return True
    return coerce_bool(value, default=True)


def _coerce_optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    return coerce_bool(value, default=False)


def _parse_non_bool_int(value: Any) -> int:
    """Parse an integer while explicitly rejecting Python ``bool`` values."""
    if isinstance(value, bool):
        raise ValueError("必须为整数，不能是布尔值")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise ValueError("必须为整数")
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            try:
                return int(stripped)
            except ValueError:
                pass
        raise ValueError("必须为整数")
    raise ValueError("必须为整数")


def _parse_optional_non_bool_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return _parse_non_bool_int(value)


def _strict_str(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("必须为字符串")
    return value


def _strict_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("必须为字符串")
    return value


def _resolve_id_aliases(data: Any) -> Any:
    """Preserve fallback order ``id`` -> ``file_id`` -> ``fileId`` when earlier aliases are empty."""
    if not isinstance(data, Mapping):
        return data
    if "id" in data and data["id"] not in (None, ""):
        return data
    for alias in ("file_id", "fileId"):
        if alias in data and data[alias] not in (None, ""):
            normalized = dict(data)
            normalized["id"] = data[alias]
            return normalized
    return data


CoercedBool = Annotated[bool, BeforeValidator(_coerce_bool_false), WithJsonSchema({"type": "boolean"})]
CoercedBoolDefaultTrue = Annotated[bool, BeforeValidator(_coerce_bool_true), WithJsonSchema({"type": "boolean"})]
CoercedOptionalBool = Annotated[
    bool | None, BeforeValidator(_coerce_optional_bool), WithJsonSchema({"type": "boolean"})
]
NonBoolInt = Annotated[int, BeforeValidator(_parse_non_bool_int)]
OptionalNonBoolInt = Annotated[int | None, BeforeValidator(_parse_optional_non_bool_int)]
StrictStr = Annotated[str, BeforeValidator(_strict_str), WithJsonSchema({"type": "string"})]
StrictOptionalStr = Annotated[str | None, BeforeValidator(_strict_optional_str)]


# ---------------------------------------------------------------------------
# Compact JSON Schema exporter (zero Pydantic v2 token bloat)
# ---------------------------------------------------------------------------


def _normalize_schema_node(node: Any, defs: dict[str, Any]) -> Any:
    """Inline ``$defs``, strip ``title`` & redundant ``default: null``, flatten optional ``anyOf``."""
    if isinstance(node, list):
        return [_normalize_schema_node(item, defs) for item in node]
    if not isinstance(node, dict):
        return node

    working = dict(node)

    # Inline $ref from $defs
    ref = working.pop("$ref", None)
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        def_name = ref[len("#/$defs/") :]
        resolved = _normalize_schema_node(defs.get(def_name, {}), defs)
        if isinstance(resolved, dict):
            # Drop model-class docstring description from referenced sub-models;
            # field-level descriptions live on `working` and override below.
            merged = dict(resolved)
            merged.pop("description", None)
            merged.update(working)
            working = merged

    working.pop("title", None)
    working.pop("$defs", None)

    # Flatten Pydantic v2 optional union: {"anyOf": [T, {"type": "null"}]} -> T
    any_of = working.get("anyOf")
    if isinstance(any_of, list):
        non_null = [branch for branch in any_of if branch != {"type": "null"}]
        if len(non_null) == 1 and len(non_null) < len(any_of):
            working.pop("anyOf")
            branch_resolved = _normalize_schema_node(non_null[0], defs)
            if isinstance(branch_resolved, dict):
                merged = dict(branch_resolved)
                merged.update(working)
                working = merged

    # Drop redundant `"default": null` emitted by Pydantic v2 for optional fields
    if "default" in working and working["default"] is None:
        working.pop("default")

    # Drop redundant `"additionalProperties": true` on open dict[str, Any] fields;
    # keep explicit `"additionalProperties": false` where required.
    if working.get("additionalProperties") is True:
        working.pop("additionalProperties")

    result: dict[str, Any] = {}
    for key, value in working.items():
        if key == "properties" and isinstance(value, dict):
            result[key] = {prop_name: _normalize_schema_node(prop_schema, defs) for prop_name, prop_schema in value.items()}
        elif key in ("items", "additionalProperties") and isinstance(value, dict):
            result[key] = _normalize_schema_node(value, defs)
        elif key == "anyOf" and isinstance(value, list):
            result[key] = [_normalize_schema_node(item, defs) for item in value]
        else:
            result[key] = value
    return result


def export_tool_schema(model_cls: type[BaseModel]) -> dict[str, Any]:
    """Export a clean, prompt-token-efficient JSON Schema from a Pydantic v2 input model."""
    raw = model_cls.model_json_schema(by_alias=False)
    defs = raw.get("$defs") if isinstance(raw.get("$defs"), dict) else {}
    normalized = _normalize_schema_node(raw, defs)
    # Never leak Python class docstrings into LLM input_schema objects.
    normalized.pop("description", None)

    excluded: frozenset[str] = getattr(model_cls, "_schema_excluded_fields", frozenset())
    if excluded and isinstance(normalized.get("properties"), dict):
        for field_name in excluded:
            normalized["properties"].pop(field_name, None)
        if isinstance(normalized.get("required"), list):
            normalized["required"] = [name for name in normalized["required"] if name not in excluded]

    if "required" not in normalized:
        normalized["required"] = []
    return normalized


def build_tool_schema(
    tool_name: str,
    *,
    description: str,
    model_cls: type[BaseModel],
) -> dict[str, Any]:
    """Build a provider-neutral tool schema entry from a Pydantic v2 input model."""
    return {
        "name": tool_name,
        "description": description,
        "input_schema": export_tool_schema(model_cls),
    }


# ---------------------------------------------------------------------------
# Tool input models (single source of truth for schema + validation)
# ---------------------------------------------------------------------------


class _ToolInputModel(BaseModel):
    """Base class for ZenStory agent tool input schemas."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    _schema_excluded_fields: ClassVar[frozenset[str]] = frozenset()


class CreateFileInput(_ToolInputModel):
    """Input model for ``create_file``."""

    _schema_excluded_fields: ClassVar[frozenset[str]] = frozenset({"content", "order"})

    title: StrictStr = Field(
        description="文件标题/名称，最多 255 字；不要把正文放在标题中，工具返回后用 <file> 流式输出正文",
        json_schema_extra={"maxLength": 255},
    )
    # Schema advertises only non-body file types (draft/script go through write_chapter).
    # Runtime accepts draft/script too so _loop_body_create_refusal / _source_copy_content /
    # _write_chapter_create can emit their exact domain error_types or create chapters.
    file_type: Annotated[
        str,
        WithJsonSchema({"type": "string", "enum": list(_FILE_TYPE_SCHEMA_VALUES)}),
    ] = Field(
        description="文件类型：outline(大纲)、character(角色)、lore(设定)、snippet(素材)、document(其他文档)、folder(文件夹)",
    )
    parent_id: StrictOptionalStr = Field(
        default=None,
        description="父文件夹 ID（建顶级文件夹时省略；绝不要填项目 ID；也支持逻辑目录名 outline/character/lore/material/draft/script）",
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="文件元数据（JSON对象）",
    )
    # Kept open as Any at runtime so _source_copy_content preserves exact
    # SOURCE_TEXT_INVALID_ERROR_TYPE / SOURCE_TEXT_CONFLICT_ERROR_TYPE contracts.
    source_text: Annotated[Any, WithJsonSchema({"type": "string"})] = Field(
        default=None,
        description=(
            "仅用于把作者本轮最新一条消息中的一段完整连续原文逐字归档为单个文件（含原有标题与分隔行，勿改写或补字段）。"
            "拆分/整理/提炼为多张卡片、处理更早轮次资料或 AI 自写内容时务必省略 source_text，"
            "逐个建空文件后用 <file> 写入（勿并行调用多个无 source_text 的 create_file）。不能与 content 同用。"
        ),
    )
    # Internal-only fields (used by write_chapter & tests; hidden from LLM JSON Schema)
    content: str | None = None
    order: Any = None

    @model_validator(mode="before")
    @classmethod
    def _default_missing_file_type(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and ("file_type" not in data or data["file_type"] is None):
            normalized = dict(data)
            normalized["file_type"] = "draft"
            return normalized
        return data

    @field_validator("file_type", mode="before")
    @classmethod
    def _validate_file_type(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("file_type 必须是字符串")
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("file_type 不能为空")
        return cleaned

    @field_validator("order", mode="before")
    @classmethod
    def _validate_order(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("order 必须为整数，不能是布尔值")
        try:
            return int(value)
        except (TypeError, ValueError):
            return None


class WriteChapterInput(_ToolInputModel):
    """Input model for ``write_chapter``."""

    _schema_excluded_fields: ClassVar[frozenset[str]] = frozenset({"metadata"})

    chapter: NonBoolInt = Field(
        ge=1,
        description="章号（剧本是集号），从 1 开始；调用前先读完大纲/前一章/角色卡，调用后立即输出 <file> 正文",
    )
    title: StrictStr = Field(
        json_schema_extra={"maxLength": 255},
        description=(
            "章节标题，如「第三章 雨夜」或只写「雨夜」（系统补上章号）；"
            "替换已有章节时传入新章名会在保存时一并更新标题，只传章号（如「第三章」）则沿用原标题"
        ),
    )
    file_type: ChapterFileType = Field(
        description="draft：小说章节；script：剧本分集",
    )
    parent_id: StrictOptionalStr = Field(
        default=None,
        description="可选；默认省略，系统自动放入正文目录。仅分卷写作需指明某一卷目录时传入文件夹 ID（也可传逻辑目录名如 draft / script）",
    )
    # Internal pass-through for _write_chapter_create; hidden from LLM schema
    metadata: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def _default_missing_fields(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        normalized = dict(data)
        raw_ft = normalized.get("file_type")
        if raw_ft is None or (isinstance(raw_ft, str) and not raw_ft.strip()):
            normalized["file_type"] = "draft"
        if normalized.get("title") is None:
            normalized["title"] = ""
        return normalized

    @field_validator("chapter", mode="before")
    @classmethod
    def _validate_chapter(cls, value: Any) -> int:
        try:
            parsed = _parse_non_bool_int(value)
        except ValueError:
            raise ValueError("write_chapter 需要 chapter（正整数章号；剧本是集号），没有写入。") from None
        if parsed < 1:
            raise ValueError("write_chapter 需要 chapter（正整数章号；剧本是集号），没有写入。")
        return parsed

    @field_validator("file_type", mode="before")
    @classmethod
    def _validate_chapter_file_type(cls, value: Any) -> str:
        cleaned = str(value).strip().lower() if isinstance(value, str) else ""
        if cleaned not in ("draft", "script"):
            raise ValueError(
                "write_chapter 只写正文：file_type 是 draft（小说章节）或 script（剧本分集），没有写入。"
                "大纲、人物、设定等资料文件用 create_file。"
            )
        return cleaned

    @field_validator("title", mode="after")
    @classmethod
    def _strip_title(cls, value: str) -> str:
        return value.strip()


_EDIT_OP_INSERT_ALIASES: dict[str, str] = {
    "insertafter": "insert_after",
    "after": "insert_after",
    "insertbefore": "insert_before",
    "before": "insert_before",
    "insert": "insert_after",
    "add_after": "insert_after",
    "add_before": "insert_before",
}
_TOP_LEVEL_EDIT_OPTIONAL_KEYS: tuple[str, ...] = (
    "replace_all",
    "match_mode",
    "occurrence",
    "ignore_punct_whitespace",
    # 段落号（#584）：顶层单条修改带 paragraph 时必须跟进折叠后的修改，否则短 old 会在全文里找。
    "paragraph",
)


def _first_str_value(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> str | None:
    """Return the first ``isinstance(..., str)`` value for ``keys`` (preserving ``""``)."""
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str):
            return value
    return None


def _join_str_list(value: Any) -> str | None:
    """Join a non-empty list whose elements are all ``str`` with newlines; otherwise return None."""
    if isinstance(value, list) and value and all(isinstance(elem, str) for elem in value):
        return "\n".join(value)
    return None


def _normalize_edit_item(item: Any) -> Any:
    """Apply bounded structural alias normalization to a single edit item dict.

    - Supports camelCase aliases ``oldText`` -> ``old`` and ``newText`` -> ``new``
      when the canonical key ``is None`` (preserving explicit ``new=""`` deletions).
    - Unwraps exact 2-key XML-to-JSON nested wrappers ``new: {"$text": str, "old": str}``
      (when ``old is None``) or ``old: {"$text": str, "new": str}`` (when ``new is None``).
    - Joins non-empty ``list[str]`` values for ``new`` / ``text`` with ``"\\n"``.
    - After resolving ``op`` aliases (without touching omitted ``op`` so ``{old, new}``
      replace inference stays intact), maps ``anchor`` from ``old`` / ``old_text`` /
      ``oldText`` / ``target`` for ``insert_after`` and ``insert_before`` when
      ``anchor is None``.
    """
    if not isinstance(item, Mapping):
        return item
    updated = dict(item)
    if updated.get("old") is None and isinstance(updated.get("oldText"), str):
        updated["old"] = updated["oldText"]
    if updated.get("new") is None and isinstance(updated.get("newText"), str):
        updated["new"] = updated["newText"]

    # Exact 2-key XML-to-JSON gateway glitch recovery:
    # e.g. {"op": "replace", "new": {"$text": "<new>", "old": "<old>"}}
    raw_new = updated.get("new")
    if (
        updated.get("old") is None
        and isinstance(raw_new, Mapping)
        and set(raw_new.keys()) == {"$text", "old"}
        and isinstance(raw_new.get("$text"), str)
        and isinstance(raw_new.get("old"), str)
    ):
        updated["old"] = raw_new["old"]
        updated["new"] = raw_new["$text"]
    else:
        raw_old = updated.get("old")
        if (
            updated.get("new") is None
            and isinstance(raw_old, Mapping)
            and set(raw_old.keys()) == {"$text", "new"}
            and isinstance(raw_old.get("$text"), str)
            and isinstance(raw_old.get("new"), str)
        ):
            updated["new"] = raw_old["new"]
            updated["old"] = raw_old["$text"]

    op_raw = updated.get("op")
    if op_raw is None:
        op_raw = updated.get("operation") or updated.get("action") or updated.get("type")
    norm_op = op_raw.strip().lower().replace("-", "_") if isinstance(op_raw, str) else ""
    norm_op = _EDIT_OP_INSERT_ALIASES.get(norm_op, norm_op)

    # Losslessly join non-empty list[str] paragraphs passed for new/text.
    if norm_op in ("", "replace"):
        joined_new = _join_str_list(updated.get("new"))
        if joined_new is not None:
            updated["new"] = joined_new
    if norm_op in ("append", "prepend", "insert_after", "insert_before"):
        joined_text = _join_str_list(updated.get("text"))
        if joined_text is not None:
            updated["text"] = joined_text

    if norm_op in ("insert_after", "insert_before") and updated.get("anchor") is None:
        anchor_val = _first_str_value(updated, ("old", "old_text", "oldText", "target"))
        if anchor_val is not None:
            updated["anchor"] = anchor_val
    return updated


def _unpack_edits_value(raw_edits: Any) -> Any:
    """Unpack JSON-stringified ``edits`` (list[dict] or single dict) or a raw dict into ``list[dict]``.

    Malformed JSON strings or non-object JSON values are returned untouched so Pydantic
    validation rejects them with the standard Chinese error message.
    """
    if isinstance(raw_edits, Mapping):
        return [dict(raw_edits)]
    if isinstance(raw_edits, str):
        try:
            decoded = json.loads(raw_edits)
        except ValueError:
            return raw_edits
        if isinstance(decoded, list) and all(isinstance(elem, dict) for elem in decoded):
            return decoded
        if isinstance(decoded, dict):
            return [decoded]
        return raw_edits
    return raw_edits


def _fold_top_level_single_edit(data: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Fold top-level ``old``/``new`` (or ``old_text``/``new_text`` or ``oldText``/``newText``)
    into a 1-element replace ``edits`` list when ``edits`` is omitted/``None``."""
    top_old = _first_str_value(data, ("old", "old_text", "oldText"))
    top_new = _first_str_value(data, ("new", "new_text", "newText"))
    if top_old is None or top_new is None:
        return None
    folded: dict[str, Any] = {
        "op": "replace",
        "old": top_old,
        "new": top_new,
    }
    for opt_key in _TOP_LEVEL_EDIT_OPTIONAL_KEYS:
        if opt_key in data and data[opt_key] is not None:
            folded[opt_key] = data[opt_key]
    return [folded]


_EDIT_INSERT_OPS = frozenset({"insert_after", "insert_before", "append", "prepend"})
# Keep full parity with FileEditor (edit.py:1510-1516 & _INSERT_TEXT_ALIASES / _REPLACE_NEW_ALIASES).
_EDIT_REPLACE_OLD_ALIASES = ("old", "old_text", "oldText", "from")
_EDIT_INSERT_TEXT_ALIASES = ("content", "new", "new_text", "newText", "replacement")
_EDIT_REPLACE_NEW_ALIASES = ("text", "content", "to", "new_text", "newText", "replacement")
_TOP_LEVEL_NEW_KEYS = ("new", "new_text", "newText")


def _edit_item_effective_op(item: Mapping[str, Any]) -> str:
    """Resolve an edit item's normalized op (matching FileEditor inference rules)."""
    op_raw = item.get("op")
    if op_raw is None:
        op_raw = item.get("operation") or item.get("action") or item.get("type")
    norm_op = op_raw.strip().lower().replace("-", "_") if isinstance(op_raw, str) else ""
    norm_op = _EDIT_OP_INSERT_ALIASES.get(norm_op, norm_op)
    if norm_op == "replace_all":
        norm_op = "replace"
    # 段落号（#584）整段改写 / 删段只给 new：同样推断为 replace。
    by_paragraph = (
        item.get("paragraph") not in (None, "") and isinstance(item.get("new"), str) and item.get("text") is None
    )
    if not norm_op and item.get("anchor") is None and (isinstance(item.get("old"), str) or by_paragraph):
        return "replace"
    return norm_op


def _incomplete_edit_indices(edits: list[Any]) -> tuple[list[int], list[int]]:
    """Return ``(missing_insert_text_indices, missing_replace_new_indices)``."""
    missing_insert: list[int] = []
    missing_replace: list[int] = []
    for idx, item in enumerate(edits):
        if not isinstance(item, Mapping):
            continue
        op = _edit_item_effective_op(item)
        if op in _EDIT_INSERT_OPS:
            has_text = isinstance(item.get("text"), str) and item["text"] != ""
            has_alias = any(isinstance(item.get(k), str) and item[k] != "" for k in _EDIT_INSERT_TEXT_ALIASES)
            if not has_text and not has_alias:
                missing_insert.append(idx)
        elif op == "replace":
            has_new = item.get("new") is not None
            has_alias = any(isinstance(item.get(k), str) for k in _EDIT_REPLACE_NEW_ALIASES)
            if not has_new and not has_alias:
                missing_replace.append(idx)
    return missing_insert, missing_replace


def _present_top_level_payload_keys(normalized: Mapping[str, Any]) -> list[str]:
    """Return top-level misplaced payload keys (``text`` and ``new``/``new_text``/``newText``)."""
    present: list[str] = []
    if isinstance(normalized.get("text"), str) and normalized["text"] != "":
        present.append("text")
    for key in _TOP_LEVEL_NEW_KEYS:
        if isinstance(normalized.get(key), str):
            present.append(key)
    return present


def _is_complete_edit_item(item: Any) -> bool:
    """Whether a normalized edit item carries all required fields for its operation."""
    if not isinstance(item, Mapping):
        return False
    op = _edit_item_effective_op(item)
    has_paragraph = item.get("paragraph") not in (None, "")
    if op == "replace":
        has_old = has_paragraph or any(
            isinstance(item.get(k), str) and item[k] != "" for k in _EDIT_REPLACE_OLD_ALIASES
        )
        has_new = isinstance(item.get("new"), str) or any(
            isinstance(item.get(k), str) for k in _EDIT_REPLACE_NEW_ALIASES
        )
        return has_old and has_new
    if op in ("insert_after", "insert_before"):
        has_anchor = has_paragraph or (isinstance(item.get("anchor"), str) and item["anchor"] != "")
        has_text = (isinstance(item.get("text"), str) and item["text"] != "") or any(
            isinstance(item.get(k), str) and item[k] != "" for k in _EDIT_INSERT_TEXT_ALIASES
        )
        return has_anchor and has_text
    if op in ("append", "prepend"):
        return (isinstance(item.get("text"), str) and item["text"] != "") or any(
            isinstance(item.get(k), str) and item[k] != "" for k in _EDIT_INSERT_TEXT_ALIASES
        )
    if op == "delete":
        return has_paragraph or any(
            isinstance(item.get(k), str) and item[k] != "" for k in _EDIT_REPLACE_OLD_ALIASES
        )
    return False


def _fold_misplaced_top_level_item(normalized: dict[str, Any]) -> None:
    """Fold a complete top-level ``item`` (dict or list of dicts) into non-empty complete ``edits``.

    MiniMax's XML-to-JSON tool parser occasionally closes ``edits`` after the first element and
    spills subsequent complete edit element(s) into a sibling top-level ``item`` key. Only folds
    when ALL of the following hold:
    - ``edits`` is a non-empty list where every entry is already a complete edit operation,
    - no conflicting top-level ``text`` / ``new`` payload keys are present,
    - ``item`` is a mapping or non-empty list of mappings, and
    - every normalized candidate entry in ``item`` is a complete, self-contained edit operation.
    Otherwise leaves ``item`` untouched so ``_check_misplaced_top_level_edit_keys`` raises a clear error.
    """
    raw_item = normalized.get("item")
    if raw_item is None:
        return
    edits = normalized.get("edits")
    if not isinstance(edits, list) or not edits:
        return
    if _present_top_level_payload_keys(normalized):
        return
    if not all(_is_complete_edit_item(elem) for elem in edits):
        return

    if isinstance(raw_item, Mapping):
        candidates = [raw_item]
    elif isinstance(raw_item, list) and raw_item and all(isinstance(elem, Mapping) for elem in raw_item):
        candidates = raw_item
    else:
        return

    normalized_candidates = [_normalize_edit_item(elem) for elem in candidates]
    if not all(_is_complete_edit_item(elem) for elem in normalized_candidates):
        return

    edits.extend(normalized_candidates)
    normalized.pop("item", None)


def _fold_misplaced_top_level_payload(normalized: dict[str, Any]) -> None:
    """Fold a single unambiguous top-level ``text``/``new`` into the sole incomplete edit item.

    Only folds when ALL of the following hold:
    - ``edits`` is a non-empty list,
    - no top-level ``item`` key is present (which signals multi-item XML-bridge bleed),
    - total incomplete items ``len(missing_insert) + len(missing_replace) == 1``, and
    - exactly ONE top-level payload key (``text`` / ``new`` / ``new_text`` / ``newText``) is present.
    When multiple incomplete items or multiple conflicting top-level keys exist, leaves keys
    untouched so ``_check_misplaced_top_level_edit_keys`` raises a clear structural error.
    """
    edits = normalized.get("edits")
    if not isinstance(edits, list) or not edits:
        return
    if normalized.get("item") is not None:
        return

    missing_insert, missing_replace = _incomplete_edit_indices(edits)
    if len(missing_insert) + len(missing_replace) != 1:
        return

    top_keys = _present_top_level_payload_keys(normalized)
    if len(top_keys) != 1:
        return

    top_key = top_keys[0]
    top_val = normalized[top_key]
    if len(missing_insert) == 1 and top_val != "":
        target_idx = missing_insert[0]
        edits[target_idx] = {**edits[target_idx], "text": top_val}
        normalized.pop(top_key, None)
    elif len(missing_replace) == 1 and top_key in _TOP_LEVEL_NEW_KEYS:
        target_idx = missing_replace[0]
        edits[target_idx] = {**edits[target_idx], "new": top_val}
        normalized.pop(top_key, None)


def _check_misplaced_top_level_edit_keys(normalized: Mapping[str, Any]) -> str | None:
    """Return a clear Chinese error when unconsumed top-level ``item``/``text``/``new``
    correlate with incomplete items in ``edits`` (or when top-level ``item`` is present)."""
    edits = normalized.get("edits")
    if not isinstance(edits, list):
        return None
    has_top_item = normalized.get("item") is not None
    top_payload_keys = _present_top_level_payload_keys(normalized)

    misplaced: list[str] = []
    if has_top_item:
        misplaced.append("item")
    misplaced.extend(top_payload_keys)
    if not misplaced:
        return None

    if has_top_item:
        return (
            f"edit_file 参数结构错位：检测到外层包含 {', '.join(misplaced)}，"
            "请不要把 text/new/item 写在 edits 数组外层；"
            "每条修改的完整字段（{op, old, new} 或 {op, anchor, text}）必须放在 edits 数组元素内部。"
        )
    if not edits:
        return None
    missing_insert, missing_replace = _incomplete_edit_indices(edits)
    if missing_insert or missing_replace:
        return (
            f"edit_file 参数结构错位：检测到外层包含 {', '.join(misplaced)}，"
            "请不要把 text/new/item 写在 edits 数组外层；"
            "每条修改的完整字段（{op, old, new} 或 {op, anchor, text}）必须放在 edits 数组元素内部。"
        )
    return None


def normalize_edit_file_args(data: Any) -> Any:
    """Pre-normalize structural ``edit_file`` argument shapes (id, JSON-stringified/dict edits,
    top-level single-edit folding, unique misplaced top-level payload folding, and per-item aliases)."""
    if not isinstance(data, Mapping):
        return data
    normalized = dict(_resolve_id_aliases(data))
    if "id" not in normalized:
        normalized["id"] = None

    has_edits_key = "edits" in normalized
    has_ops_key = "operations" in normalized
    raw_edits = normalized.get("edits")
    if raw_edits is None and has_ops_key:
        raw_edits = normalized["operations"]

    if raw_edits is None:
        folded = _fold_top_level_single_edit(normalized)
        if folded is not None:
            normalized["edits"] = folded
            for key in ("old", "old_text", "oldText", "new", "new_text", "newText"):
                normalized.pop(key, None)
        elif not has_edits_key and not has_ops_key:
            normalized["edits"] = []
        else:
            normalized["edits"] = None
    else:
        normalized["edits"] = _unpack_edits_value(raw_edits)

    if isinstance(normalized.get("edits"), list):
        normalized["edits"] = [_normalize_edit_item(item) for item in normalized["edits"]]
        _fold_misplaced_top_level_item(normalized)
        _fold_misplaced_top_level_payload(normalized)
    return normalized


class EditOperationInput(_ToolInputModel):
    """Schema model for a single edit item inside ``edit_file.edits``.

    Public LLM schema exposes the 4 core ops (``replace``, ``append``, ``insert_after``,
    ``insert_before``) with ``replace(new="")`` for deletion, while runtime validation
    keeps backward compatibility with ``delete``, ``prepend``, ``replace_all``,
    ``match_mode``, and ``ignore_punct_whitespace``.
    """

    _schema_excluded_fields: ClassVar[frozenset[str]] = frozenset(
        {"match_mode", "ignore_punct_whitespace", "replace_all"}
    )

    op: Annotated[
        EditOpType,
        WithJsonSchema({"type": "string", "enum": list(_EDIT_OP_SCHEMA_VALUES)}),
    ] = Field(
        description='操作类型：replace(改/删；new=""即删除) / append(文末续写) / insert_after / insert_before',
    )
    old: StrictOptionalStr = Field(
        default=None,
        description="replace 原文（跨段保留原文换行与缩进）",
    )
    new: StrictOptionalStr = Field(
        default=None,
        description='replace 新文本（空串 "" 即删除原文）',
    )
    anchor: StrictOptionalStr = Field(
        default=None,
        description="insert_after / insert_before 锚点",
    )
    text: StrictOptionalStr = Field(
        default=None,
        description="append / insert_* 写入文本（另起一段时 insert_after 以换行开头、insert_before 以换行结尾；不带换行接在段尾/段首）",
    )
    occurrence: OptionalNonBoolInt = Field(
        default=None,
        ge=1,
        description="命中多处时指定第几处（1-based）",
    )
    paragraph: OptionalNonBoolInt = Field(
        default=None,
        ge=1,
        description=(
            '段落号（同 [Pxx]，按调用前正文计）：给了只在该段找 old（几个字即可）；'
            '不给 old 时 replace 整段改写、new="" 删段，insert_* 在该段后/前另起一段'
        ),
    )
    replace_all: CoercedBool = Field(
        default=False,
        description="是否替换所有匹配项（仅用于 replace 操作）",
    )
    match_mode: EditMatchMode = Field(
        default="auto",
        description="匹配模式：auto（默认）或 exact",
    )
    ignore_punct_whitespace: CoercedBoolDefaultTrue = Field(
        default=True,
        description="模糊匹配时是否忽略标点与空白差异（默认 true）",
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_item_aliases(cls, data: Any) -> Any:
        return _normalize_edit_item(data)


_EDIT_OPERATION_ITEM_SCHEMA = export_tool_schema(EditOperationInput)


class EditFileInput(_ToolInputModel):
    """Input model for ``edit_file``.

    Individual items inside ``edits`` are intentionally kept as raw entries at the
    top-level boundary so ``FileEditor.edit_file(..., continue_on_error=True)`` can
    report per-item 0-based ``failed_edits`` (e.g. missing ``op``) without aborting
    valid sibling edits. Boolean flags present on dict items are safely coerced.
    """

    id: StrictStr = Field(
        validation_alias=AliasChoices("id", "file_id", "fileId"),
        description="文件 ID",
    )
    edits: Annotated[
        list[Any],
        WithJsonSchema({"type": "array", "items": _EDIT_OPERATION_ITEM_SCHEMA}),
    ] = Field(
        validation_alias=AliasChoices("edits", "operations"),
        description="编辑列表（单次≤30处）；同文件多处独立修改合并进一次调用，勿对同一 id 并列多次调用",
    )
    continue_on_error: CoercedBool = Field(
        default=False,
        json_schema_extra=lambda schema: schema.pop("default", None),
        description="多条独立修改默认 true（部分失败返回 failed_edits），删+插搬移默认 false；显式 false 时任一失败整批回滚",
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        normalized = normalize_edit_file_args(data)
        misplaced_err = _check_misplaced_top_level_edit_keys(normalized)
        if misplaced_err is not None:
            raise ValueError(misplaced_err)
        if (
            ("continue_on_error" not in normalized or normalized.get("continue_on_error") is None)
            and isinstance(normalized.get("edits"), list)
            and len(normalized["edits"]) > 1
        ):
            ops = {
                str(item.get("op") or "").strip().lower()
                for item in normalized["edits"]
                if isinstance(item, Mapping)
            }
            has_delete_like = any(
                isinstance(item, Mapping)
                and (
                    str(item.get("op") or "").strip().lower() == "delete"
                    or (
                        str(item.get("op") or "").strip().lower() in ("", "replace")
                        and item.get("new") == ""
                    )
                )
                for item in normalized["edits"]
            )
            has_coupled_move = has_delete_like and bool(
                ops & {"insert_after", "insert_before", "append", "prepend"}
            )
            normalized["continue_on_error"] = not has_coupled_move
        return normalized

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, value: Any) -> str:
        if value is None:
            raise ValueError("edit_file 缺少必填参数 id（别名 file_id），请先用 search_files 获取准确的文件 ID。")
        if not isinstance(value, str):
            raise ValueError("edit_file 参数 id 必须是字符串。")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("edit_file 缺少必填参数 id（别名 file_id），请先用 search_files 获取准确的文件 ID。")
        return cleaned

    @field_validator("edits", mode="before")
    @classmethod
    def _validate_edits(cls, value: Any) -> list[Any]:
        if not isinstance(value, list):
            raise ValueError("edit_file 参数 edits 必须是数组。")
        coerced: list[Any] = []
        for item in value:
            if isinstance(item, dict) and ("replace_all" in item or "ignore_punct_whitespace" in item):
                updated = dict(item)
                if "replace_all" in updated:
                    updated["replace_all"] = _coerce_bool_false(updated["replace_all"])
                if "ignore_punct_whitespace" in updated:
                    updated["ignore_punct_whitespace"] = _coerce_bool_true(updated["ignore_punct_whitespace"])
                coerced.append(updated)
            else:
                coerced.append(item)
        return coerced


class DeleteFileInput(_ToolInputModel):
    """Input model for ``delete_file``."""

    id: StrictStr = Field(
        validation_alias=AliasChoices("id", "file_id", "fileId"),
        description="要删除的文件ID",
    )
    recursive: CoercedBool = Field(
        default=False,
        description="是否递归删除所有子文件",
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        normalized = dict(_resolve_id_aliases(data))
        if "id" not in normalized:
            normalized["id"] = None
        return normalized

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("delete_file 需要非空的字符串文件 id")
        return value.strip()


class RenameFileInput(_ToolInputModel):
    """Input model for ``rename_file``."""

    id: StrictStr = Field(
        validation_alias=AliasChoices("id", "file_id", "fileId"),
        description="要改名的文件 ID",
    )
    title: StrictStr = Field(
        description="新标题，最多 255 字；只写标题，不要把正文放进来",
        json_schema_extra={"maxLength": 255},
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        normalized = dict(_resolve_id_aliases(data))
        if "id" not in normalized:
            normalized["id"] = None
        if "title" not in normalized:
            normalized["title"] = None
        return normalized

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("rename_file 需要文件 id")
        return value.strip()

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("rename_file 需要非空的新标题")
        return value.strip()


class QueryFilesInput(_ToolInputModel):
    """Input model for legacy ``query_files`` (kept for compatibility and rollback)."""

    _schema_excluded_fields: ClassVar[frozenset[str]] = frozenset({"include_content", "content_preview_chars"})

    id: StrictOptionalStr = Field(
        default=None,
        validation_alias=AliasChoices("id", "file_id", "fileId"),
        description="按文件 ID 读取单个文件全文",
    )
    ids: list[StrictStr] | None = Field(
        default=None,
        json_schema_extra={"maxItems": 5},
        description="按 2–5 个文件 ID 批量读取全文",
    )
    query: StrictOptionalStr = Field(
        default=None,
        description="搜索关键词（标题和正文），返回命中片段",
    )
    file_type: AllFileType | None = Field(
        default=None,
        description="文件类型过滤（单个类型）",
    )
    file_types: list[AllFileType] | None = Field(
        default=None,
        description="文件类型过滤（多个类型）",
    )
    parent_id: StrictOptionalStr = Field(
        default=None,
        description="父目录 ID 过滤",
    )
    limit: OptionalNonBoolInt = Field(
        default=None,
        json_schema_extra={"default": 50},
        description="最大返回数量",
    )
    offset: OptionalNonBoolInt = Field(
        default=None,
        json_schema_extra={"default": 0},
        description="分页偏移量",
    )
    # Deferred to serialization.py so empty results & full-mode ignore keep exact legacy timing.
    response_mode: Annotated[
        Any,
        WithJsonSchema({"type": "string", "enum": ["summary", "full", "matches"]}),
    ] = Field(
        default=None,
        description="返回模式：full / summary / matches（按 id/ids 默认 full，其余默认 summary）",
    )
    content_preview_chars: Annotated[
        Any,
        WithJsonSchema({"type": "integer", "minimum": 0}),
    ] = Field(
        default=None,
        json_schema_extra={"default": 200},
        description="summary 模式下预览最大字符数",
    )
    section: StrictOptionalStr = Field(
        default=None,
        description="仅多章合集/大纲文件按标题段读（单章 draft 正文勿用，如「第3章」）",
    )
    tail_chars: OptionalNonBoolInt = Field(
        default=None,
        ge=1,
        description="单文件仅读结尾 N 字符（上限 20000）",
    )
    start_char: OptionalNonBoolInt = Field(
        default=None,
        ge=0,
        description="仅 >25000 字超长单文件分段起点（从 0 起）",
    )
    max_chars: OptionalNonBoolInt = Field(
        default=None,
        ge=1,
        description="配合 start_char（默认 6000，上限 20000）",
    )
    include_content: CoercedOptionalBool = Field(
        default=None,
        json_schema_extra={"default": False},
        description="兼容参数：true 等同于 response_mode=full",
    )
    show_paragraph_stats: CoercedBool = Field(
        default=False,
        description="true 时每段标 [P01 · N字]（edit_file 仍传原文，勿抄前缀）",
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        return _resolve_id_aliases(data)

    @field_validator("file_type", mode="before")
    @classmethod
    def _normalize_file_type(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip().lower()
            return cleaned or None
        return value

    @field_validator("ids", mode="before")
    @classmethod
    def _validate_ids(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str | bytes) or not isinstance(value, list | tuple):
            raise ValueError("ids 必须是文件 ID 列表（最多 5 个）")
        for item in value:
            if not isinstance(item, str):
                raise ValueError("ids 里的每一项都必须是字符串文件 ID")
        return list(value)


class ReadFilesInput(_ToolInputModel):
    """Input model for ``read_files`` (exact-ID full or range reads)."""

    ids: list[StrictStr] = Field(
        json_schema_extra={"minItems": 1, "maxItems": 5},
        description="1-5 个文件 ID",
    )
    section: StrictOptionalStr = Field(
        default=None,
        description="仅单个多章合集/大纲文件按标题段读（不支持多文件批量；单章 draft 正文勿用，如「第3章」）",
    )
    tail_chars: OptionalNonBoolInt = Field(
        default=None,
        ge=1,
        description="仅读结尾 N 字符（支持单文件或批量 ids，上限20000）",
    )
    start_char: OptionalNonBoolInt = Field(
        default=None,
        ge=0,
        description="分段起点（从0起；支持单文件或批量 ids；仅 >25000 字超长文件建议分段，短文件会直接返回全文）",
    )
    max_chars: OptionalNonBoolInt = Field(
        default=None,
        ge=1,
        description="配合 start_char（支持单文件或批量 ids，默认6000，上限20000）",
    )
    show_paragraph_stats: CoercedBool = Field(
        default=False,
        description="true 时每段标 [P01 · N字]（edit_file 仍传原文，勿抄前缀）",
    )
    paragraphs: Annotated[Any, WithJsonSchema({"type": "string"})] = Field(
        default=None,
        description='仅单文件按段落号读局部，如 "12-18"，多段用逗号如 "35,39"、"3-5,12"（同 [Pxx] 编号，结果带段落号）',
    )

    @field_validator("paragraphs", mode="before")
    @classmethod
    def _blank_paragraphs_to_none(cls, value: Any) -> Any:
        # 取值由 content_range.parse_paragraph_segments 校验（错误为 invalid_read_range）。
        return (value.strip() or None) if isinstance(value, str) else value

    @model_validator(mode="before")
    @classmethod
    def _normalize_single_id_alias(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        normalized = dict(_resolve_id_aliases(data))
        single_id = normalized.pop("id", None)
        if single_id is not None:
            if not isinstance(single_id, str):
                raise ValueError("read_files 的 id 必须是字符串文件 ID")
            cleaned_single = single_id.strip()
            existing = normalized.get("ids")
            if existing is None:
                normalized["ids"] = [cleaned_single] if cleaned_single else []
            elif isinstance(existing, list | tuple) and cleaned_single:
                normalized["ids"] = [cleaned_single, *existing]
        return normalized

    @field_validator("ids", mode="before")
    @classmethod
    def _validate_ids(cls, value: Any) -> list[str]:
        if value is None:
            raise ValueError("read_files 缺少必填参数 ids（1-5 个文件 ID）")
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                raise ValueError("read_files 的 ids 不能为空，请传入 1-5 个文件 ID")
            return [cleaned]
        if isinstance(value, bytes) or not isinstance(value, list | tuple):
            raise ValueError("read_files 的 ids 必须是文件 ID 列表（1-5 个）")
        cleaned_list: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("read_files 的 ids 每一项都必须是字符串文件 ID")
            stripped = item.strip()
            if stripped:
                cleaned_list.append(stripped)
        if not cleaned_list:
            raise ValueError("read_files 的 ids 不能为空，请传入 1-5 个文件 ID")
        return cleaned_list


class SearchFilesInput(_ToolInputModel):
    """Input model for ``search_files`` (cross-file keyword grep or filtered summary listing)."""

    _schema_excluded_fields: ClassVar[frozenset[str]] = frozenset({"file_type", "id", "offset"})

    query: StrictOptionalStr = Field(
        default=None,
        description="字面关键词（标题与正文）；不传则按条件列出文件摘要",
    )
    file_types: list[AllFileType] | None = Field(
        default=None,
        description="文件类型过滤",
    )
    parent_id: StrictOptionalStr = Field(
        default=None,
        description="父目录 ID 过滤",
    )
    ids: list[StrictStr] | None = Field(
        default=None,
        json_schema_extra={"maxItems": 30},
        description="限定在这些文件 ID 内搜索",
    )
    limit: OptionalNonBoolInt = Field(
        default=None,
        ge=1,
        json_schema_extra={"default": 30},
        description="最大返回文件数",
    )
    # Runtime-compatible aliases / pagination hidden from public LLM schema.
    file_type: AllFileType | None = None
    id: StrictOptionalStr = None
    offset: OptionalNonBoolInt = Field(default=None, ge=0)

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        normalized = dict(_resolve_id_aliases(data))
        raw_ft = normalized.get("file_type")
        if isinstance(raw_ft, str):
            cleaned_ft = raw_ft.strip().lower()
            normalized["file_type"] = cleaned_ft or None
            if cleaned_ft and not normalized.get("file_types"):
                normalized["file_types"] = [cleaned_ft]
        raw_fts = normalized.get("file_types")
        if isinstance(raw_fts, str):
            cleaned_ft = raw_fts.strip().lower()
            normalized["file_types"] = [cleaned_ft] if cleaned_ft else None
        elif isinstance(raw_fts, list | tuple):
            cleaned_fts = [
                item.strip().lower() if isinstance(item, str) else item
                for item in raw_fts
                if not (isinstance(item, str) and not item.strip())
            ]
            normalized["file_types"] = cleaned_fts or None
        single_id = normalized.get("id")
        if isinstance(single_id, str) and single_id.strip():
            existing_ids = normalized.get("ids")
            if existing_ids is None:
                normalized["ids"] = [single_id.strip()]
            elif isinstance(existing_ids, list | tuple):
                normalized["ids"] = [single_id.strip(), *existing_ids]
        return normalized

    @field_validator("ids", mode="before")
    @classmethod
    def _validate_ids(cls, value: Any) -> list[str] | None:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            return [cleaned] if cleaned else None
        if isinstance(value, bytes) or not isinstance(value, list | tuple):
            raise ValueError("search_files 的 ids 必须是文件 ID 列表（最多 30 个）")
        cleaned_list: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("search_files 的 ids 每一项都必须是字符串文件 ID")
            stripped = item.strip()
            if stripped:
                cleaned_list.append(stripped)
        return cleaned_list or None


class UpdateProjectInput(_ToolInputModel):
    """Input model for ``update_project``.

    Length bounds on ``title`` / status fields are exported in the JSON Schema while
    runtime enforcement stays in ``ProjectOperations`` so overlong titles yield
    ``title_skipped="invalid_title"`` and notes overflow yields ``notes_note`` without
    discarding valid sibling fields in the same call.
    """

    title: StrictOptionalStr = Field(
        default=None,
        json_schema_extra={"maxLength": 30},
        description="作品名（≤30字，无书名号）；仅默认名或AI起名时生效，冲突按返回 title_note 处理",
    )
    summary: StrictOptionalStr = Field(
        default=None,
        validation_alias=AliasChoices("summary", "projectSummary"),
        json_schema_extra={"maxLength": PROJECT_STATUS_MAX_LENGTHS["summary"]},
        description=(
            f"作品简介（整体覆写，先合并现有内容；硬上限{PROJECT_STATUS_MAX_LENGTHS['summary']}字，"
            f"建议精炼控制在{PROJECT_STATUS_RECOMMENDED_TARGETS['summary']}字以内，"
            "接近时压缩/淘汰旧细节而非不断叠加；不含AI建议）"
        ),
    )
    current_phase: StrictOptionalStr = Field(
        default=None,
        validation_alias=AliasChoices("current_phase", "currentPhase"),
        json_schema_extra={"maxLength": PROJECT_STATUS_MAX_LENGTHS["current_phase"]},
        description=(
            f"当前进度（用作者使用的语言写；硬上限{PROJECT_STATUS_MAX_LENGTHS['current_phase']}字，"
            f"建议控制在{PROJECT_STATUS_RECOMMENDED_TARGETS['current_phase']}字以内，"
            "只保留当前阶段与关键进度）"
        ),
    )
    writing_style: StrictOptionalStr = Field(
        default=None,
        validation_alias=AliasChoices("writing_style", "writingStyle"),
        json_schema_extra={"maxLength": PROJECT_STATUS_MAX_LENGTHS["writing_style"]},
        description=(
            f"作者确认的长期风格要求（整体覆写，先合并现有内容；硬上限{PROJECT_STATUS_MAX_LENGTHS['writing_style']}字，"
            f"建议精炼控制在{PROJECT_STATUS_RECOMMENDED_TARGETS['writing_style']}字以内，"
            "合并同类规则而非重复叠加）"
        ),
    )
    notes: StrictOptionalStr = Field(
        default=None,
        json_schema_extra={"maxLength": PROJECT_STATUS_MAX_LENGTHS["notes"]},
        description=(
            f"作者明确要求记住的原话（仅传新条目，自动追加；一条一件事；硬上限{PROJECT_STATUS_MAX_LENGTHS['notes']}字）"
        ),
    )


class LoadSkillInput(_ToolInputModel):
    """Input model for ``load_skill``."""

    name: StrictStr = Field(
        description="技能名称（与技能目录中的名称一致），也可以传技能 ID；目录里标注了 id 的同名技能必须传 id",
    )

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("load_skill 需要非空的技能名称或 ID（name）")
        return value.strip()


class ReadSkillResourceInput(_ToolInputModel):
    """Input model for ``read_skill_resource``."""

    name: StrictStr = Field(
        description="技能名称（与 load_skill 使用的名称一致），也可以传技能 ID；同名技能必须传 id",
    )
    path: StrictStr = Field(
        description="资源文件路径（以 references/、assets/、examples/ 或 templates/ 开头），或 SKILL.md 表示技能正文",
    )
    offset: OptionalNonBoolInt = Field(
        default=None,
        ge=0,
        description="从第几个字符开始读取，默认 0（默认返回完整内容）",
    )

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("read_skill_resource 需要非空的技能名称或 ID（name）")
        return value.strip()

    @field_validator("path", mode="before")
    @classmethod
    def _validate_path(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("read_skill_resource 需要非空的资源路径（path）")
        return value


class BatchReplaceFilesInput(_ToolInputModel):
    """Input model for ``batch_replace_files``."""

    _schema_excluded_fields: ClassVar[frozenset[str]] = frozenset({"file_type"})

    old_text: StrictStr = Field(
        description="要精确替换的原文（逐字匹配，非正则，不能为空）",
    )
    new_text: StrictStr = Field(
        description="替换后的新文本（可为空串表示删除，不能与 old_text 相同）",
    )
    file_ids: list[StrictStr] | None = Field(
        default=None,
        description="限定只处理这些文件 ID（单文件全部替换或仅改指定文件时必传，切勿省略；仅全书统一替换时省略以扫描整个项目）",
    )
    file_types: list[ArtifactFileType] | None = Field(
        default=None,
        description='可选：限定文件类型列表（如 ["draft"]、["draft", "script"]、["outline", "character"]）',
    )
    dry_run: CoercedBool = Field(
        default=False,
        description="设为 true 时只预览各文件命中次数与示例片段，不写入数据库",
    )
    # Runtime-compatible singular alias hidden from public LLM schema.
    file_type: ArtifactFileType | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_file_types(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        normalized = dict(data)
        merged: list[Any] = []

        if "file_type" in normalized:
            raw_ft = normalized.get("file_type")
            if raw_ft is None:
                normalized["file_type"] = None
            elif isinstance(raw_ft, str):
                cleaned_ft = raw_ft.strip().lower()
                if cleaned_ft == "folder":
                    raise ValueError("batch_replace_files 不支持 folder 类型")
                normalized["file_type"] = cleaned_ft or None
                if cleaned_ft:
                    merged.append(cleaned_ft)
            else:
                merged.append(raw_ft)

        if "file_types" in normalized:
            raw_fts = normalized.get("file_types")
            if raw_fts is None:
                pass
            elif isinstance(raw_fts, str):
                cleaned_ft = raw_fts.strip().lower()
                if cleaned_ft == "folder":
                    raise ValueError("batch_replace_files 不支持 folder 类型")
                if not cleaned_ft:
                    raise ValueError("batch_replace_files 的 file_types 不能为空；省略此参数可扫描所有文件类型")
                merged.append(cleaned_ft)
            elif isinstance(raw_fts, list | tuple):
                cleaned_items: list[Any] = []
                for item in raw_fts:
                    if isinstance(item, str):
                        cleaned = item.strip().lower()
                        if cleaned == "folder":
                            raise ValueError("batch_replace_files 不支持 folder 类型")
                        if not cleaned:
                            raise ValueError("batch_replace_files 的 file_types 每一项都必须是非空文件类型")
                        cleaned_items.append(cleaned)
                    else:
                        cleaned_items.append(item)
                if not cleaned_items:
                    raise ValueError("batch_replace_files 的 file_types 不能为空列表；省略此参数可扫描所有文件类型")
                merged.extend(cleaned_items)
            else:
                raise ValueError("batch_replace_files 的 file_types 必须是文件类型列表")

        if merged:
            deduped: list[Any] = []
            for item in merged:
                if item not in deduped:
                    deduped.append(item)
            normalized["file_types"] = deduped
        elif "file_types" in normalized and normalized.get("file_types") is None:
            normalized["file_types"] = None

        return normalized

    @field_validator("old_text", mode="before")
    @classmethod
    def _validate_old_text(cls, value: Any) -> str:
        if not isinstance(value, str) or not value:
            raise ValueError("batch_replace_files 的 old_text 必须是非空字符串")
        return value

    @field_validator("file_ids", mode="before")
    @classmethod
    def _validate_file_ids(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str | bytes) or not isinstance(value, list | tuple):
            raise ValueError("batch_replace_files 的 file_ids 必须是文件 ID 字符串列表")
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("batch_replace_files 的 file_ids 每一项都必须是非空字符串文件 ID")
            cleaned.append(item.strip())
        if not cleaned:
            raise ValueError("batch_replace_files 的 file_ids 不能为空列表；省略此参数可扫描整个项目")
        return cleaned


TOOL_INPUT_MODELS: dict[str, type[BaseModel]] = {
    "create_file": CreateFileInput,
    "write_chapter": WriteChapterInput,
    "edit_file": EditFileInput,
    "delete_file": DeleteFileInput,
    "rename_file": RenameFileInput,
    "query_files": QueryFilesInput,
    "read_files": ReadFilesInput,
    "search_files": SearchFilesInput,
    "update_project": UpdateProjectInput,
    "load_skill": LoadSkillInput,
    "read_skill_resource": ReadSkillResourceInput,
    "batch_replace_files": BatchReplaceFilesInput,
}


# ---------------------------------------------------------------------------
# Uniform structured Chinese validation error formatting
# ---------------------------------------------------------------------------


def _clean_pydantic_value_error(msg: str) -> str:
    for prefix in ("Value error, ", "Assertion failed, "):
        if msg.startswith(prefix):
            return msg[len(prefix) :]
    return msg


def _format_single_error(err: Mapping[str, Any]) -> tuple[str, bool]:
    """Translate one Pydantic v2 error dict to Chinese.

    Returns ``(text, is_complete_sentence)`` where ``is_complete_sentence=True``
    indicates a domain validator already supplied a self-contained message.
    """
    loc = ".".join(str(part) for part in (err.get("loc") or ()))
    err_type = str(err.get("type") or "")
    ctx = err.get("ctx") if isinstance(err.get("ctx"), Mapping) else {}
    raw_msg = str(err.get("msg") or "")

    if err_type == "value_error":
        cleaned = _clean_pydantic_value_error(raw_msg)
        if loc and not cleaned.startswith((
            loc,
            "write_chapter",
            "edit_file",
            "delete_file",
            "rename_file",
            "read_files",
            "search_files",
            "load_skill",
            "read_skill_resource",
            "batch_replace_files",
        )):
            return f"参数 {loc} {cleaned}", False
        return cleaned, True

    if err_type == "missing":
        return f"缺少必填参数 {loc}" if loc else "缺少必填参数", False
    if err_type in ("int_type", "int_parsing", "int_from_float"):
        return f"参数 {loc} 必须是整数" if loc else "参数必须是整数", False
    if err_type == "bool_type":
        return f"参数 {loc} 必须是布尔值" if loc else "参数必须是布尔值", False
    if err_type == "string_type":
        return f"参数 {loc} 必须是字符串" if loc else "参数必须是字符串", False
    if err_type == "list_type":
        return f"参数 {loc} 必须是数组" if loc else "参数必须是数组", False
    if err_type == "dict_type":
        return f"参数 {loc} 必须是 JSON 对象" if loc else "参数必须是 JSON 对象", False
    if err_type == "greater_than_equal":
        ge = ctx.get("ge")
        return f"参数 {loc} 必须为不小于 {ge} 的整数" if loc else f"参数不能小于 {ge}", False
    if err_type == "less_than_equal":
        le = ctx.get("le")
        return f"参数 {loc} 不能大于 {le}" if loc else f"参数不能大于 {le}", False
    if err_type == "string_too_short":
        min_len = ctx.get("min_length")
        return f"参数 {loc} 长度不能少于 {min_len} 个字符" if loc else f"参数长度不能少于 {min_len} 个字符", False
    if err_type == "string_too_long":
        max_len = ctx.get("max_length")
        return f"参数 {loc} 长度不能超过 {max_len} 个字符" if loc else f"参数长度不能超过 {max_len} 个字符", False
    if err_type == "too_short":
        min_len = ctx.get("min_length")
        return f"参数 {loc} 元素数量不能少于 {min_len} 个" if loc else f"参数元素数量不能少于 {min_len} 个", False
    if err_type == "too_long":
        max_len = ctx.get("max_length")
        return f"参数 {loc} 元素数量不能超过 {max_len} 个" if loc else f"参数元素数量不能超过 {max_len} 个", False
    if err_type == "extra_forbidden":
        return f"参数 {loc} 不被支持（多余字段）" if loc else "包含不支持的多余字段", False
    if err_type == "literal_error":
        expected = ctx.get("expected")
        if expected:
            expected_cn = str(expected).replace(", or ", " 或 ").replace(" or ", " 或 ").replace(", ", "、")
            return f"参数 {loc} 取值无效（允许值：{expected_cn}）" if loc else f"参数取值无效（允许值：{expected_cn}）", False
        return f"参数 {loc} 取值无效" if loc else "参数取值无效", False

    cleaned = _clean_pydantic_value_error(raw_msg)
    return (f"参数 {loc} 无效：{cleaned}" if loc else cleaned), False


def format_validation_error(
    tool_name: str,
    exc: ValidationError,
    *,
    error_type: str = TOOL_INPUT_VALIDATION_ERROR_TYPE,
    extra_fields: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Format a Pydantic ``ValidationError`` into ZenStory's structured Chinese error dict.

    Returns a payload carrying ``status="error"``, ``error_type``, ``message`` and
    ``error`` (kept identical so ``ToolFailureBreaker``, UI cards, and tests all see
    the same Chinese message), plus ``mutation_applied=False``.
    """
    errors = exc.errors(include_url=False)
    parts: list[str] = []
    all_complete = bool(errors)
    for err in errors:
        text, complete = _format_single_error(err)
        if text and text not in parts:
            parts.append(text)
        if not complete:
            all_complete = False

    if not parts:
        message = f"{tool_name} 参数格式无效。"
    elif len(parts) == 1 and all_complete:
        message = parts[0]
    else:
        message = f"{tool_name} 参数错误：{'；'.join(parts)}"

    payload: dict[str, Any] = {
        "status": "error",
        "error_type": error_type,
        "error": message,
        "message": message,
        "mutation_applied": False,
    }
    if extra_fields:
        payload.update(extra_fields)
    return payload


def validate_tool_input[ModelT: BaseModel](
    model_cls: type[ModelT],
    raw_args: Any,
    *,
    tool_name: str,
    error_type: str = TOOL_INPUT_VALIDATION_ERROR_TYPE,
    extra_fields: Mapping[str, Any] | None = None,
) -> tuple[ModelT | None, dict[str, Any] | None]:
    """Validate raw tool arguments against ``model_cls``.

    Returns ``(validated_model, None)`` on success or ``(None, error_payload)`` on failure.
    """
    if raw_args is None:
        raw_args = {}
    if not isinstance(raw_args, Mapping):
        message = f"{tool_name} 参数错误：输入必须是 JSON 对象"
        payload: dict[str, Any] = {
            "status": "error",
            "error_type": error_type,
            "error": message,
            "message": message,
            "mutation_applied": False,
        }
        if extra_fields:
            payload.update(extra_fields)
        return None, payload

    try:
        return model_cls.model_validate(raw_args), None
    except ValidationError as exc:
        return None, format_validation_error(
            tool_name,
            exc,
            error_type=error_type,
            extra_fields=extra_fields,
        )


__all__ = [
    "TOOL_INPUT_MODELS",
    "TOOL_INPUT_VALIDATION_ERROR_TYPE",
    "BatchReplaceFilesInput",
    "CoercedBool",
    "CoercedBoolDefaultTrue",
    "CoercedOptionalBool",
    "CreateFileInput",
    "DeleteFileInput",
    "EditFileInput",
    "EditOperationInput",
    "LoadSkillInput",
    "NonBoolInt",
    "OptionalNonBoolInt",
    "QueryFilesInput",
    "ReadFilesInput",
    "ReadSkillResourceInput",
    "RenameFileInput",
    "SearchFilesInput",
    "StrictOptionalStr",
    "StrictStr",
    "UpdateProjectInput",
    "WriteChapterInput",
    "build_tool_schema",
    "export_tool_schema",
    "format_validation_error",
    "normalize_edit_file_args",
    "validate_tool_input",
]
