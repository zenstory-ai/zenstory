"""Append-only intra-run context safety valve (pure-Python wire-item trimmer).

No-op below ``max_input_chars`` (default 1.5M chars, excluding opaque ``encrypted_content``) so
KV prefix caches stay hot. Above budget, folds oldest read/skill outputs and succeeded write
payloads in quantized hysteresis steps (falling back to half-step quantization when un-trimmable
content dominates), leaving user messages, control-flow tools, and failed writes untouched.
"""

from __future__ import annotations

import json
import math
from typing import Any

from utils.logger import get_logger

logger = get_logger(__name__)

SKILL_TRIMMABLE_TOOLS: frozenset[str] = frozenset({"load_skill", "read_skill_resource"})
DEFAULT_TRIMMABLE_TOOLS: frozenset[str] = frozenset(
    {"query_files", "read_files", "search_files", *SKILL_TRIMMABLE_TOOLS}
)
DEFAULT_WRITE_TOOLS: frozenset[str] = frozenset(
    {"create_file", "write_chapter", "edit_file", "batch_replace_files"}
)
MAX_TRACE_VALUES = 40

# Opaque Responses API ciphertext: excluded from character budget and never rewritten.
_OPAQUE_BUDGET_KEY = "encrypted_content"

DEFAULT_MAX_INPUT_CHARS = 1_500_000
DEFAULT_TARGET_RATIO = 0.7
DEFAULT_MIN_COMPACT_CHARS = 2_000
DEFAULT_PREVIEW_CHARS = 400

COMPACTION_REASON = "context_budget_compaction"
READ_COMPACTION_NOTE = (
    "该结果已在本轮更早时完整返回，因上下文接近上限被折叠。不要整篇重读；"
    "只在确实需要原文细节时，用 read_files(ids=[…]) 读取该文件一次。"
)
SKILL_LOAD_COMPACTION_NOTE = (
    "该技能正文已在本轮更早时完整返回，因上下文接近上限被折叠。不要重复加载；"
    "只在确实需要核对原文方法时，用 load_skill(name=…) 读取一次。"
)
SKILL_RESOURCE_COMPACTION_NOTE = (
    "该技能参考资料已在本轮更早时完整返回，因上下文接近上限被折叠。不要重复读取；"
    "只在确实需要原文细节时，用 read_skill_resource(name=…, path=…) 读取一次。"
)
WRITE_RECEIPT_COMPACTION_NOTE = (
    "该写入已成功落库，回执因上下文接近上限被折叠。不要重复写入；"
    "需要核对当前正文时，用 read_files(ids=[…]) 读取该文件一次。"
)
WRITE_ARGUMENTS_COMPACTION_NOTE = "该写入参数已执行成功并落库，因上下文接近上限被折叠；不要重复执行。"

_FAILED_WRITE_STATUSES = frozenset({"error", "failed", "failure", "partial", "cancelled", "canceled"})

_TRACE_KEYS = frozenset({
    "id",
    "file_id",
    "fileId",
    "pending_file_id",
    "entity_id",
    "entity_type",
    "line_start",
    "artifact_ref",
    "artifact_refs",
    "title",
    "file_type",
    "status",
    "type",
    "task_type",
    "tool_name",
    "completed",
    "failed",
    "total_tasks",
    "edits_applied",
    "reused_existing",
    "original_content_length",
    "skill_id",
    "skill_name",
    "path",
    "offset",
})


class IntraRunToolOutputTrimmer:
    """Append-only context safety valve applied before each model call."""

    def __init__(
        self,
        *,
        max_input_chars: int = DEFAULT_MAX_INPUT_CHARS,
        target_ratio: float = DEFAULT_TARGET_RATIO,
        min_compact_chars: int = DEFAULT_MIN_COMPACT_CHARS,
        preview_chars: int = DEFAULT_PREVIEW_CHARS,
        trimmable_tools: frozenset[str] | None = None,
    ) -> None:
        if max_input_chars < 1:
            raise ValueError(f"max_input_chars must be >= 1, got {max_input_chars}")
        if not 0 < target_ratio < 1:
            raise ValueError(f"target_ratio must be in (0, 1), got {target_ratio}")
        if min_compact_chars < 1:
            raise ValueError(f"min_compact_chars must be >= 1, got {min_compact_chars}")
        if preview_chars < 0:
            raise ValueError(f"preview_chars must be >= 0, got {preview_chars}")
        self.max_input_chars = max_input_chars
        self.target_ratio = target_ratio
        self.min_compact_chars = min_compact_chars
        self.preview_chars = preview_chars
        self.trimmable_tools = (
            DEFAULT_TRIMMABLE_TOOLS if trimmable_tools is None else frozenset(trimmable_tools)
        )

    @property
    def target_chars(self) -> int:
        return int(self.max_input_chars * self.target_ratio)

    def trim_items(self, items: list[Any], *, instructions_chars: int = 0) -> list[Any]:
        """Fold oldest oversized tool payloads over budget; returns ``items`` unchanged below budget."""
        if not items:
            return items

        chars_before = self._input_chars(items) + max(0, instructions_chars)
        if chars_before <= self.max_input_chars:
            return items

        # Quantize required savings in steps of (max - target) to keep the fold boundary stable.
        step = max(1, self.max_input_chars - self.target_chars)
        required = math.ceil((chars_before - self.max_input_chars) / step) * step

        call_id_to_info = self._build_call_id_to_info(items)
        planned: list[tuple[int, dict[str, Any], int]] = []
        total_savable = 0
        for item_index, kind, info in self._candidates_oldest_first(items, call_id_to_info):
            if total_savable >= required:
                break
            original = items[item_index]
            replacement = (
                self._summarize_arguments(original, info["name"])
                if kind == "arguments"
                else self._summarize_output(original, tool_name=info["name"], kind=kind)
            )
            if replacement is None:
                continue
            saved = self._item_chars(original) - self._item_chars(replacement)
            if saved > 0:
                planned.append((item_index, replacement, saved))
                total_savable += saved

        if not planned:
            return items

        # Half-step hysteresis fallback when un-trimmable content prevents saving a full step.
        if total_savable < required:
            effective_required = ((2 * total_savable) // step) * step // 2
            if effective_required <= 0:
                return items
        else:
            effective_required = required

        new_items: list[Any] = list(items)
        trimmed_count = chars_saved = 0
        for item_index, replacement, saved in planned:
            if chars_saved >= effective_required:
                break
            new_items[item_index] = replacement
            trimmed_count += 1
            chars_saved += saved

        if not trimmed_count:
            return items

        logger.info(
            "IntraRunToolOutputTrimmer over budget: compacted %d payload(s), saved ~%d chars (%d -> %d, max %d)",
            trimmed_count,
            chars_saved,
            chars_before,
            chars_before - chars_saved,
            self.max_input_chars,
        )
        return new_items

    def __call__(self, data: Any) -> Any:
        model_data = data.model_data
        items = model_data.input
        if not items:
            return model_data
        instructions = model_data.instructions
        trimmed = self.trim_items(
            items, instructions_chars=len(instructions) if isinstance(instructions, str) else 0
        )
        return model_data if trimmed is items else type(model_data)(input=trimmed, instructions=instructions)

    def _candidates_oldest_first(
        self, items: list[Any], call_id_to_info: dict[str, dict[str, Any]]
    ) -> list[tuple[int, str, dict[str, Any]]]:
        candidates: list[tuple[int, str, dict[str, Any]]] = []
        for info in call_id_to_info.values():
            categories = info["categories"]
            output_index = info.get("output_index")
            if not categories or not isinstance(output_index, int):
                continue
            if "write" in categories:
                if not self._write_output_succeeded(items[output_index]):
                    continue
                candidates.append((info["index"], "arguments", info))
                candidates.append((output_index, "write_output", info))
            else:
                candidates.append((output_index, "read_output", info))
        candidates.sort(key=lambda c: c[0])
        return candidates

    def _build_call_id_to_info(self, items: list[Any]) -> dict[str, dict[str, Any]]:
        mapping: dict[str, dict[str, Any]] = {}
        for index, it in enumerate(items):
            if not isinstance(it, dict):
                continue
            if it.get("type") == "function_call":
                call_id = it.get("call_id") or it.get("id")
                name = it.get("name")
                if call_id and name:
                    normalized = str(name)
                    mapping[str(call_id)] = {
                        "name": normalized,
                        "index": index,
                        "categories": self._tool_categories(normalized),
                    }
        for index, it in enumerate(items):
            if isinstance(it, dict) and it.get("type") == "function_call_output":
                info = mapping.get(str(it.get("call_id") or it.get("id") or ""))
                if info is not None:
                    info["output_index"] = index
        return mapping

    def _tool_categories(self, name: str) -> frozenset[str]:
        if name in self.trimmable_tools:
            return frozenset({"read"})
        if name in DEFAULT_WRITE_TOOLS:
            return frozenset({"write"})
        return frozenset()

    def _write_output_succeeded(self, item: Any) -> bool:
        if not isinstance(item, dict) or item.get("type") != "function_call_output":
            return False
        parsed = self._parse_json(item.get("output"))
        if not isinstance(parsed, dict):
            return False

        statuses: list[str] = []

        def visit(node: Any) -> None:
            if isinstance(node, dict):
                if isinstance(status := node.get("status"), str):
                    statuses.append(status.lower())
                for child in node.values():
                    visit(child)
            elif isinstance(node, list):
                for child in node:
                    visit(child)

        visit(parsed)
        return bool(statuses) and not any(s in _FAILED_WRITE_STATUSES for s in statuses)

    def _compact_field(
        self,
        item: Any,
        *,
        field_key: str,
        tool_name: str,
        note: str,
        extra: dict[str, Any] | None = None,
        parsed: Any = None,
        has_parsed: bool = False,
    ) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        raw = item.get(field_key, "")
        raw_str = raw if isinstance(raw, str) else str(raw)
        if len(raw_str) <= self.min_compact_chars:
            return None
        payload: dict[str, Any] = {
            "_zenstory_context_summary": COMPACTION_REASON,
            "tool": tool_name,
            "original_chars": len(raw_str),
            "note": note,
        }
        if trace := self._collect_trace(parsed if has_parsed else self._parse_json(raw_str)):
            payload["trace"] = trace
        if extra:
            payload.update(extra)
        summary = json.dumps(payload, ensure_ascii=False)
        if len(summary) >= len(raw_str):
            return None
        return {**item, field_key: summary}

    def _summarize_output(self, item: Any, *, tool_name: str, kind: str) -> dict[str, Any] | None:
        note = (
            WRITE_RECEIPT_COMPACTION_NOTE
            if kind == "write_output"
            else SKILL_LOAD_COMPACTION_NOTE
            if tool_name == "load_skill"
            else SKILL_RESOURCE_COMPACTION_NOTE
            if tool_name == "read_skill_resource"
            else READ_COMPACTION_NOTE
        )
        extra: dict[str, Any] | None = None
        # Never expose content previews for skill tools (safe metadata trace only).
        if isinstance(item, dict) and tool_name not in SKILL_TRIMMABLE_TOOLS:
            raw = item.get("output", "")
            raw_str = raw if isinstance(raw, str) else str(raw)
            if preview := raw_str[: self.preview_chars]:
                extra = {"preview": preview}
        return self._compact_field(item, field_key="output", tool_name=tool_name, note=note, extra=extra)

    def _summarize_arguments(self, item: Any, tool_name: str) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        raw = item.get("arguments", "")
        raw_str = raw if isinstance(raw, str) else str(raw)
        if len(raw_str) <= self.min_compact_chars:
            return None
        parsed = self._parse_json(raw_str)
        extra: dict[str, Any] = {}
        if isinstance(parsed, dict):
            if isinstance(parsed.get("content"), str):
                extra["content_chars"] = len(parsed["content"])
            if isinstance(parsed.get("edits"), list):
                extra["edit_count"] = len(parsed["edits"])
        return self._compact_field(
            item,
            field_key="arguments",
            tool_name=tool_name,
            note=WRITE_ARGUMENTS_COMPACTION_NOTE,
            extra=extra or None,
            parsed=parsed,
            has_parsed=True,
        )

    def _collect_trace(self, value: Any) -> dict[str, list[Any]]:
        found: dict[str, list[Any]] = {}

        def record(key: str, val: Any) -> None:
            if isinstance(val, (str, int, float, bool)):
                bucket = found.setdefault(key, [])
                if val not in bucket and len(bucket) < MAX_TRACE_VALUES:
                    bucket.append(val)

        def visit(node: Any) -> None:
            if isinstance(node, dict):
                for key, child in node.items():
                    if key in _TRACE_KEYS:
                        if isinstance(child, list):
                            for entry in self._bounded_entries(child):
                                record(key, entry)
                        else:
                            record(key, child)
                    visit(child)
            elif isinstance(node, list):
                for child in self._bounded_entries(node):
                    visit(child)

        visit(value)
        return found

    @staticmethod
    def _bounded_entries(values: list[Any]) -> list[Any]:
        if len(values) <= MAX_TRACE_VALUES:
            return values
        half = MAX_TRACE_VALUES // 2
        return [*values[:half], *values[-half:]]

    @staticmethod
    def _parse_json(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _item_chars(item: Any) -> int:
        if isinstance(item, dict) and _OPAQUE_BUDGET_KEY in item:
            item = {k: v for k, v in item.items() if k != _OPAQUE_BUDGET_KEY}
        try:
            return len(json.dumps(item, ensure_ascii=False, default=str))
        except (TypeError, ValueError):
            return len(str(item))

    @classmethod
    def _input_chars(cls, items: list[Any]) -> int:
        return sum(cls._item_chars(item) for item in items) + 2 * len(items) if items else 2
