"""edit_file 按段落号定位（#584）。

段落号与 ``[Pxx · N字]`` 相同（一个非空行算一段，从 1 开始），一律按调用前的正文计算。同一段上的修改
合成一条精确 ``replace``（old 是这一段的原文），交给 ``FileEditor`` 现有的逐字提交路径；执行前由
FileEditor 按前面已执行的修改平移位置并重算 ``occurrence``。只做位置与版式的确定性计算，不跨段猜测。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent.tools.tool_inputs import _EDIT_OP_INSERT_ALIASES
from utils.cjk_quotes import QUOTE_STYLE_CURLY, normalize_inserted_spans
from utils.text_metrics import count_words

from .closing_tags import closing_tag_only_message
from .content_range import (
    PARAGRAPH_OUT_OF_RANGE_ERROR_TYPE,
    format_paragraph_stats,
    paragraph_line_spans,
)
from .paragraph_layout import INLINE_SPACE, _heading_indent, _is_heading_line, is_sentence_boundary
from .text_matching import (
    _edge_punct_class,
    edge_punct_run,
    extend_span_over_edge_punct,
    find_approximate_match,
    find_fuzzy_spans,
    fold_double_quotes,
    locate_exact_or_quote_equivalent,
)

OLD_NOT_IN_PARAGRAPH_ERROR_TYPE = "old_not_in_paragraph"
PARAGRAPH_NOT_READ_ERROR_TYPE = "paragraph_not_read"
_ERROR_TEXT_MAX_CHARS = 2000
_BARE_LF_RE = re.compile(r"(?<!\r)\n")
_PARAGRAPH_APPROX_MAX_ERROR_RATE = 0.18
_PARAGRAPH_APPROX_DELETE_MAX_ERROR_RATE = 0.12
_PARAGRAPH_APPROX_MIN_LEN = 8
_PARAGRAPH_APPROX_DELETE_MIN_LEN = 15

_OLD_KEYS = ("old", "old_text", "oldText", "from")
_INSERT_TEXT_KEYS = ("text", "content", "new", "new_text", "newText", "replacement")
_REPLACE_NEW_KEYS = ("new", "new_text", "newText", "to", "text", "content", "replacement")


class _Failure(Exception):
    def __init__(self, item: dict[str, Any]) -> None:
        super().__init__(item["error"])
        self.item = item


def _fail(index: int, op: str, message: str, *, error_type: str = "invalid_edit", **extra: Any) -> _Failure:
    item = {"index": index, "error": f"Edit {index}: {message}", "error_type": error_type, "op": op}
    item.update({k: v for k, v in extra.items() if v is not None})
    return _Failure(item)


def _first_str(edit: dict[str, Any], keys: Sequence[str], *, non_blank: bool = False) -> str | None:
    for key in keys:
        value = edit.get(key)
        if isinstance(value, str) and (value.strip() if non_blank else True):
            return value
    return None


@dataclass
class _ParaOp:
    index: int
    kind: str  # sub / whole / delete / insert_before / insert_after
    number: int
    op: str
    old: str | None = None
    new: str = ""
    occurrence: int | None = None
    anchor: str | None = None
    sub_start: int = 0  # sub：段内命中区间
    sub_end: int = 0
    match_mode: str = "exact"
    explicit_exact: bool = False
    closing_tag_stripped: bool = False


@dataclass
class _Region:
    start: int
    end: int
    new_text: str
    numbers: list[int]
    guard_edits: list[dict[str, Any]]
    details: list[dict[str, Any]] = field(default_factory=list)


def _parse_op(raw: dict[str, Any], index: int, clean_write_text: Callable[[str], tuple[str, bool]] | None) -> _ParaOp:
    edit = {k: (v.replace("\x00", "") if isinstance(v, str) else v) for k, v in raw.items()}
    op_raw = edit.get("op")
    if op_raw is None:
        op_raw = edit.get("operation") or edit.get("action") or edit.get("type")
    op = op_raw.strip().lower().replace("-", "_") if isinstance(op_raw, str) else ""
    op = _EDIT_OP_INSERT_ALIASES.get(op, op)
    if op in ("none", "null", "nil"):
        op = ""
    has_new = _first_str(edit, ("new", "new_text", "newText", "to")) is not None
    if not op and has_new and edit.get("anchor") is None and edit.get("text") is None:
        op = "replace"
    if op == "replace_all":
        raise _fail(
            index, "replace", "paragraph 只定位一段，不能与 replace_all 同时使用；全文统一替换请去掉 paragraph。"
        )
    if not op:
        raise _fail(
            index,
            "",
            "missing op。按段落号修改时 op 用 replace（改/删这一段或段内文字）或 insert_after / insert_before（在这一段后/前另起一段）。",
        )
    number = edit.get("paragraph")
    if isinstance(number, str):
        digits = number.strip().lstrip("Pp").strip()  # 允许照抄 [P12] 里的 P12
        number = int(digits) if digits.isdigit() else None
    if isinstance(number, bool) or not isinstance(number, int):
        raise _fail(index, op, "paragraph 必须是段落号整数（与 [Pxx] 编号相同，从 1 开始）。")
    if op in ("append", "prepend"):
        raise _fail(
            index,
            op,
            f"{op} 不按段落定位；在第 {number} 段之后另起一段用 insert_after（paragraph={number}），文末续写去掉 paragraph。",
        )
    if op not in ("replace", "delete", "insert_after", "insert_before"):
        raise _fail(index, op, f"unknown operation '{op}'. Valid ops: replace, insert_after, insert_before")
    occurrence = edit.get("occurrence")
    if isinstance(occurrence, str) and not occurrence.strip():
        occurrence = None
    if occurrence is not None:
        try:
            occurrence = 0 if isinstance(occurrence, bool) else int(occurrence)
        except (TypeError, ValueError):
            occurrence = 0
        if occurrence <= 0:
            raise _fail(index, op, "occurrence 必须是正整数（1-based）。")

    def _clean(value: str, name: str) -> str:
        if clean_write_text is None or not value:
            return value
        cleaned, changed = clean_write_text(value)
        if changed and not cleaned.strip():
            raise _fail(index, op, f"{name} 仅包含段落统计前缀 [Pxx · N字]，没有可写入的正文内容。")
        return cleaned

    match_mode_raw = edit.get("match_mode")
    explicit_exact = isinstance(match_mode_raw, str) and match_mode_raw.strip().lower() in (
        "exact",
        "exact_normalized",
    )

    if op in ("insert_after", "insert_before"):
        text = _first_str(edit, _INSERT_TEXT_KEYS, non_blank=True)
        if text is None:
            raise _fail(index, op, f"{op} 的 text 为空，没有可写入的内容。要另起的新段落写在 text 字段里。")
        anchor = _first_str(edit, ("anchor", *_OLD_KEYS), non_blank=True)
        return _ParaOp(
            index,
            op,
            number,
            op,
            new=_clean(text, "text"),
            anchor=anchor,
            occurrence=occurrence,
            explicit_exact=explicit_exact,
        )

    old = _first_str(edit, _OLD_KEYS, non_blank=True)
    if op == "delete":
        kind = "sub" if old is not None else "delete"
        return _ParaOp(index, kind, number, op, old=old, occurrence=occurrence, explicit_exact=explicit_exact)
    new = _first_str(edit, _REPLACE_NEW_KEYS)
    if new is None:
        raise _fail(
            index, op, 'replace 缺少 new 字段。整段改写传 new，只删这一段传 new=""，只改段内几个字同时传 old 与 new。'
        )
    new = _clean(new, "new")
    if old is not None:
        return _ParaOp(
            index, "sub", number, op, old=old, new=new, occurrence=occurrence, explicit_exact=explicit_exact
        )
    if new == "":
        return _ParaOp(index, "delete", number, op)
    if not new.strip():
        raise _fail(index, op, 'new 只有空白；整段改写请给出新段落，删除这一段请传 new=""。')
    return _ParaOp(index, "whole", number, op, new=new)


def hit_positions(haystack: str, needle: str) -> list[int]:
    """从左到右不重叠的命中起点（与精确 replace 的 occurrence 计数一致）。"""
    positions: list[int] = []
    pos = haystack.find(needle) if needle else -1
    while pos >= 0:
        positions.append(pos)
        pos = haystack.find(needle, pos + len(needle))
    return positions


def _extend_paragraph_fuzzy_span(
    paragraph_text: str,
    start: int,
    end: int,
    pattern: str,
    *,
    replacement: str | None = None,
) -> tuple[int, int]:
    """模糊/近似命中后并入边缘同类标点，与 FileEditor._extend_fuzzy_span 同口径。"""
    lead_ref = edge_punct_run(pattern, leading=True)
    trail_ref = edge_punct_run(pattern, leading=False)
    if replacement:
        if not lead_ref:
            lead_ref = edge_punct_run(replacement, leading=True)
        if not trail_ref:
            trail_ref = edge_punct_run(replacement, leading=False)
    return extend_span_over_edge_punct(
        paragraph_text, start, end, leading_ref=lead_ref, trailing_ref=trail_ref
    )


def _approximate_edges_safe(
    paragraph_text: str,
    start: int,
    end: int,
    pattern: str,
    *,
    require_sentence_boundaries: bool,
) -> bool:
    """近似命中起止不能停在半句话中间（与 FileEditor._check_approximate_edges 同边界）。"""
    stripped = pattern.strip()
    if not stripped or start >= end:
        return True
    if (
        _edge_punct_class(stripped[-1]) is not None
        and _edge_punct_class(paragraph_text[end - 1]) is None
        and end < len(paragraph_text)
        and paragraph_text[end] not in "\r\n"
    ) or (require_sentence_boundaries and not is_sentence_boundary(paragraph_text, end)):
        return False
    return not (
        (
            _edge_punct_class(stripped[0]) is not None
            and _edge_punct_class(paragraph_text[start]) is None
            and start > 0
            and paragraph_text[start - 1] not in "\r\n"
        )
        or (require_sentence_boundaries and not is_sentence_boundary(paragraph_text, start))
    )


def _locate_in_paragraph(
    paragraph_text: str,
    needle: str,
    candidates: Callable[[str], list[str]],
    *,
    allow_fuzzy: bool = False,
    is_deletion: bool = False,
    replacement: str | None = None,
) -> tuple[list[tuple[int, int]], str, str]:
    """段内命中区间列表、命中的写法与匹配模式（exact / fuzzy / approximate）；找不到时为 ([], "", "exact")。"""
    candidate_list = candidates(needle)
    for candidate in candidate_list:
        located = locate_exact_or_quote_equivalent(paragraph_text, candidate)
        if located is not None:
            _mode, hay, pattern = located
            spans = [(pos, pos + len(pattern)) for pos in hit_positions(hay, pattern)]
            if spans:
                return spans, candidate, "exact"

    if not allow_fuzzy:
        return [], "", "exact"

    # 仅在已读单段内做标点模糊与小幅近似兜底（绝不跨段；含换行的跨段 old 不走段内兜底）。
    for candidate in candidate_list:
        if "\n" in candidate or "\r" in candidate:
            continue
        fuzzy_spans = find_fuzzy_spans(
            paragraph_text,
            candidate,
            ignore_punct_whitespace=True,
            max_matches=20,
            keep_line_breaks=True,
        )
        if fuzzy_spans:
            extended = [
                _extend_paragraph_fuzzy_span(paragraph_text, s, e, candidate, replacement=replacement)
                for s, e in fuzzy_spans
            ]
            return extended, candidate, "fuzzy"

    max_err = _PARAGRAPH_APPROX_DELETE_MAX_ERROR_RATE if is_deletion else _PARAGRAPH_APPROX_MAX_ERROR_RATE
    min_len = _PARAGRAPH_APPROX_DELETE_MIN_LEN if is_deletion else _PARAGRAPH_APPROX_MIN_LEN
    for candidate in candidate_list:
        if "\n" in candidate or "\r" in candidate:
            continue
        approx = find_approximate_match(
            paragraph_text,
            candidate,
            max_error_rate=max_err,
            min_pattern_len=min_len,
            keep_line_breaks=True,
        )
        if approx is not None:
            s, e, _sim, _matched = approx
            s, e = _extend_paragraph_fuzzy_span(paragraph_text, s, e, candidate, replacement=replacement)
            if _approximate_edges_safe(
                paragraph_text, s, e, candidate, require_sentence_boundaries=is_deletion
            ):
                return [(s, e)], candidate, "approximate"

    return [], "", "exact"


def _adapt_new_line_breaks(text: str, content: str) -> str:
    """CRLF 文件里，段内修改 new 中的裸 LF 换成 CRLF（与不带 paragraph 的 replace 同口径）。"""
    is_crlf = "\r\n" in content and "\n" not in content.replace("\r\n", "")
    if is_crlf and "\n" in text and "\r\n" not in text:
        return _BARE_LF_RE.sub("\r\n", text)
    return text


def _sibling_failure_item(
    sib: _ParaOp, number: int, cause: dict[str, Any]
) -> dict[str, Any]:
    cause_index = cause.get("index")
    cause_reason = str(cause.get("error") or "").removeprefix(f"Edit {cause_index}: ")
    return {
        "index": sib.index,
        "op": sib.op,
        "error_type": cause.get("error_type") or "invalid_edit",
        "error": f"Edit {sib.index}: 与 edit {cause_index} 改的是同一段（第 {number} 段），一并未执行：{cause_reason}",
        "paragraph": number,
    }


def plan_paragraph_edits(
    content: str,
    edits: list[Any],
    *,
    quote_style: str | None,
    clean_write_text: Callable[[str], tuple[str, bool]] | None,
    old_candidates: Callable[[str], list[str]],
    is_seen: Callable[[int, int], bool] | None,
    continue_on_error: bool = False,
    strip_closing_tag: Callable[..., tuple[str, str | None]] | None = None,
) -> tuple[list[tuple[int, Any]], list[dict[str, Any]], dict[int, dict[str, Any]]]:
    """按调用前的 ``content`` 解析带 ``paragraph`` 的修改。

    返回 ``(按数组顺序的执行项, 失败项, 合成修改的执行信息)``。执行信息按合成修改在执行项里的下标给出
    （段落号、body_guards 视图、改动明细、调用前的区间 ``span`` 与段落正文区间 ``core``），不放在修改本身的
    字段里：模型传来的修改不能冒充合成修改。

    ``clean_write_text`` 去掉写入文字里误带的 ``[Pxx · N字]``（文件本身含这种标记时为 None）；
    ``old_candidates`` 给出 old / anchor 依次尝试的写法；``is_seen(start, end)`` 为 None 表示不限制，
    否则这一段本请求没看过时：不抄原文的整段改写、删段、插段以 ``paragraph_not_read`` 拒绝，带 old / anchor
    的修改只允许逐字/引号等价且要求它们在全文唯一（与不带 paragraph 时同一条唯一性守卫；段落号可能来自更早的轮次）。
    ``strip_closing_tag`` 去掉写入文字末尾多出来的字段结束标签（见 ``closing_tags``）。
    ``continue_on_error=True`` 时仅跳过失败段落（及其同段兄弟修改），其余合法段落与普通修改照常返回执行。
    """
    spans = paragraph_line_spans(content)
    total = len(spans)
    remaining: list[tuple[int, Any]] = []
    failures: list[dict[str, Any]] = []
    failed_numbers: dict[int, dict[str, Any]] = {}
    ops_by_number: dict[int, list[_ParaOp]] = {}

    for index, raw in enumerate(edits):
        if not (isinstance(raw, dict) and raw.get("paragraph") not in (None, "")):
            remaining.append((index, raw))
            continue
        parsed_number: int | None = None
        try:
            p = _parse_op(raw, index, clean_write_text)
            parsed_number = p.number
            if p.number < 1 or p.number > total:
                raise _fail(
                    index,
                    p.op,
                    f"paragraph={p.number} 超出范围：这个文件（调用前的正文）共 {total} 段（P01–P{total:02d}，"
                    '一个非空行算一段）。请按 [Pxx] 编号重新指定，或用 read_files(paragraphs="a-b") 查看。',
                    error_type=PARAGRAPH_OUT_OF_RANGE_ERROR_TYPE,
                    paragraph=p.number,
                    paragraph_count=total,
                )
            start, end = spans[p.number - 1]
            paragraph_text = content[start:end]
            if strip_closing_tag is not None and p.new:
                is_insert = p.kind.startswith("insert")
                p.new, closing_tag = strip_closing_tag(
                    p.new,
                    edit=raw,
                    field="text" if is_insert else "new",
                    op=p.op,
                    target="" if is_insert else (p.old or paragraph_text),
                )
                if closing_tag and not p.new.strip():
                    raise _fail(index, p.op, closing_tag_only_message(p.op, closing_tag), paragraph=p.number)
                p.closing_tag_stripped = closing_tag is not None
            paragraph_seen = is_seen is None or is_seen(start, end)
            needle = p.old if p.kind == "sub" else p.anchor
            if needle is not None:
                is_sub_deletion = p.kind == "sub" and (p.op == "delete" or p.new == "")
                hit_spans, matched, match_mode = _locate_in_paragraph(
                    paragraph_text,
                    needle,
                    old_candidates,
                    allow_fuzzy=paragraph_seen and not p.explicit_exact,
                    is_deletion=is_sub_deletion,
                    replacement=p.new if p.kind == "sub" else None,
                )
                label = "old" if p.kind == "sub" else "anchor"
                if not hit_spans:
                    shown = paragraph_text[:_ERROR_TEXT_MAX_CHARS]
                    cut = len(paragraph_text) > _ERROR_TEXT_MAX_CHARS
                    multiline_hint = (
                        f"{label} 包含换行（跨越多段），而 paragraph 只在单一段内匹配；跨段修改请去掉 paragraph，或拆成逐段修改。"
                        if ("\n" in needle or "\r" in needle)
                        else f"{label} 不在第 {p.number} 段里（只在这一段内查找，不跨段猜测）。"
                    )
                    raise _fail(
                        index,
                        p.op,
                        f"{multiline_hint}"
                        f"第 {p.number} 段当前原文：「{shown}」{'（已截断）' if cut else ''}。"
                        f"请从这段原文里复制要改的几个字作为 {label}，或去掉 {label} 整段改写。",
                        error_type=OLD_NOT_IN_PARAGRAPH_ERROR_TYPE,
                        paragraph=p.number,
                        paragraph_text=shown,
                        paragraph_text_truncated=True if cut else None,
                    )
                if not paragraph_seen:
                    file_hits = len(hit_positions(fold_double_quotes(content), fold_double_quotes(matched)))
                    if file_hits > 1:
                        raise _fail(
                            index,
                            p.op,
                            f"本请求还没看过第 {p.number} 段的原文，{label} 在全文出现 {file_hits} 处，"
                            "只凭段落号无法确认位置（段落号可能来自更早的轮次，之后作者增删过段落）。"
                            f'先用 read_files(ids=[...], paragraphs="{p.number}-{p.number}") 读这一段，'
                            f"或写一段在全文唯一的 {label}。",
                            error_type="anchor_ambiguous",
                            paragraph=p.number,
                        )
                if p.kind == "sub":
                    if p.occurrence is None and len(hit_spans) > 1:
                        raise _fail(
                            index,
                            p.op,
                            f"old 在第 {p.number} 段里出现 {len(hit_spans)} 处，为避免改错位置已中止。"
                            "加上 occurrence=N 指定是这一段里的第几处（1-based），或写更长、在这一段里唯一的 old。",
                            error_type="anchor_ambiguous",
                            paragraph=p.number,
                        )
                    if (p.occurrence or 1) > len(hit_spans):
                        raise _fail(
                            index,
                            p.op,
                            f"occurrence out of range：old 在第 {p.number} 段里只有 {len(hit_spans)} 处（1..{len(hit_spans)}）。",
                            paragraph=p.number,
                        )
                    p.sub_start, p.sub_end = hit_spans[(p.occurrence or 1) - 1]
                    p.match_mode = match_mode
            elif not paragraph_seen:
                raise _fail(
                    index,
                    p.op,
                    f"本请求还没看过第 {p.number} 段的原文，不能只凭段落号整段改写、删除或在旁边插入。"
                    f'先用 read_files(ids=[...], paragraphs="{p.number}-{p.number}") 读这一段，'
                    "或同时给出这一段里的 old / anchor 原文核对。",
                    error_type=PARAGRAPH_NOT_READ_ERROR_TYPE,
                    paragraph=p.number,
                )
        except _Failure as failure:
            failures.append(failure.item)
            if parsed_number is not None and 1 <= parsed_number <= total:
                failed_numbers.setdefault(parsed_number, failure.item)
            continue
        ops_by_number.setdefault(p.number, []).append(p)
    if failures and not continue_on_error:
        return [], failures, {}
    if failed_numbers:
        for number, cause in failed_numbers.items():
            for sib in ops_by_number.pop(number, ()):
                failures.append(_sibling_failure_item(sib, number, cause))

    delete_only = {
        n
        for n, ops in ops_by_number.items()
        if any(op.kind == "delete" for op in ops) and not any(op.kind.startswith("insert") for op in ops)
    }
    regions: list[_Region] = []
    for number in sorted(ops_by_number):
        try:
            regions.append(_compose_region(content, spans, number, ops_by_number[number], delete_only, quote_style))
        except _Failure as failure:
            failures.append(failure.item)
            if continue_on_error:
                for sib in ops_by_number[number]:
                    if sib.index != failure.item.get("index"):
                        failures.append(_sibling_failure_item(sib, number, failure.item))
    if failures and not continue_on_error:
        return [], failures, {}

    # 只有删到文末的连续几段的删除区间会重叠（都从最后保留段的段尾删起）：合并成一处。
    merged: list[_Region] = []
    for region in sorted(regions, key=lambda r: (r.start, r.end)):
        if merged and region.start < merged[-1].end:
            last = merged[-1]
            last.end = max(last.end, region.end)
            last.numbers += region.numbers
            last.guard_edits += region.guard_edits
            last.details += region.details
        else:
            merged.append(region)

    work_items = list(remaining)
    targets: dict[int, dict[str, Any]] = {}
    for region in merged:
        synthesized = {
            "op": "replace",
            "old": content[region.start : region.end],
            "new": region.new_text,
            "match_mode": "exact",
        }
        # 排在这一段第一条原始修改的位置，其余修改原位不动。这个下标原本是一条带 paragraph 的修改，
        # 不会与 remaining 里的修改重号。
        position = min(d["edit_indices"][0] for d in region.details)
        numbers = sorted(set(region.numbers))
        targets[position] = {
            "paragraphs": numbers,
            "guard_edits": region.guard_edits,
            "details": region.details,
            "span": (region.start, region.end),
            # 段落正文本身（不含删段时一并处理的分隔空行）：前面的修改紧贴它写入也算碰到这一段。
            "core": (spans[numbers[0] - 1][0], spans[numbers[-1] - 1][1]),
        }
        work_items.append((position, synthesized))
    failures.sort(key=lambda item: int(item.get("index", 0)))
    return sorted(work_items, key=lambda pair: pair[0]), failures, targets


def _indent_of(line: str) -> str:
    return line[: len(line) - len(line.lstrip(INLINE_SPACE))]


def _detail(op: _ParaOp, number: int, kind: str, **texts: str) -> dict[str, Any]:
    """改动明细按模型原本的每条修改展开（段内几个字、整段、删段、插段），不是合成的整段替换。"""
    detail: dict[str, Any] = {"op": kind, "match_mode": op.match_mode}
    if kind.startswith("insert"):
        text = texts["text"]
        detail.update(
            anchor_preview=_preview(texts["anchor"]),
            text_len=len(text),
            text_words=count_words(text),
            text_preview=_preview(text),
        )
    else:
        detail.update(old_preview=_preview(texts["old"]), new_preview=_preview(texts["new"]))
    detail.update(paragraphs=[number], edit_indices=[op.index], paragraph_ops=[op.op])
    if op.closing_tag_stripped:
        detail["protocol_tag_stripped"] = True
    return detail


def _preview(text: str, max_len: int = 200) -> str:
    return text[:max_len] + ("..." if len(text) > max_len else "")


def _compose_region(
    content: str,
    spans: Sequence[tuple[int, int]],
    number: int,
    ops: list[_ParaOp],
    delete_only: set[int],
    quote_style: str | None,
) -> _Region:
    start, end = spans[number - 1]
    paragraph_text = content[start:end]
    total = len(spans)
    wholes = [op for op in ops if op.kind == "whole"]
    deletes = [op for op in ops if op.kind == "delete"]
    subs = sorted((op for op in ops if op.kind == "sub"), key=lambda op: op.sub_start)

    if len(wholes) + len(deletes) > 1 or ((wholes or deletes) and subs):
        raise _fail(
            ops[0].index,
            ops[0].op,
            f"第 {number} 段同时有整段改写/删除和其他改写，互相冲突。同一段只保留一种：整段改写（不给 old），"
            "或段内改几处（每处给 old），或删除整段。",
            paragraph=number,
        )
    for prev, nxt in zip(subs, subs[1:], strict=False):
        if nxt.sub_start < prev.sub_end:
            raise _fail(
                nxt.index,
                nxt.op,
                f"第 {number} 段里两处 old 的范围重叠（edits[{prev.index}] 与 edits[{nxt.index}]），请合并成一处修改。",
                paragraph=number,
            )

    if number in delete_only:
        # 删掉这一段连同后面的分隔空行；删到文末时改删前面的分隔，不在文末留空行。
        later_kept = any(n not in delete_only for n in range(number + 1, total + 1))
        survivor = next((n for n in range(number - 1, 0, -1) if n not in delete_only), None)
        if later_kept or (survivor is None and number < total):
            region_start, region_end = start, spans[number][0]
        elif survivor is not None:
            region_start, region_end = spans[survivor - 1][1], end
        else:
            region_start, region_end = start, end
        return _Region(
            region_start,
            region_end,
            "",
            [number],
            [{"op": "replace", "old": paragraph_text, "new": ""}],
            [_detail(op, number, "replace", old=paragraph_text, new="") for op in ops],
        )

    indent = _indent_of(paragraph_text)
    heading_indent = _heading_indent(content)
    body_indent = _neighbor_body_indent(content, spans, number) if _is_heading_line(paragraph_text) else indent
    # 新段落的分段符跟原文：优先取这一段后面的分隔，最后一段取前面的。
    gap_after = content[end : spans[number][0]] if number < total else ""
    gap_before = content[spans[number - 2][1] : start] if number > 1 else ""
    separator = gap_after or gap_before or ("\r\n" if "\r\n" in content else "\n")

    def _render_block(text: str, first_line_indent: str | None = None) -> str:
        lines = [
            line.strip(INLINE_SPACE).rstrip()
            for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            if line.strip()
        ]
        return separator.join(
            (
                first_line_indent
                if n == 0 and first_line_indent is not None
                else heading_indent
                if _is_heading_line(line)
                else body_indent
            )
            + line
            for n, line in enumerate(lines)
        )

    guard_edits: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []
    # (片段, 是否新写入, 被替换的原文——只用于判断是否只改了引号写法)
    pieces: list[tuple[str, bool, str | None]] = []

    def _add_block(op: _ParaOp) -> None:
        block = _render_block(op.new)
        if pieces:
            pieces.append((separator, False, None))
        pieces.append((block, True, None))
        guard_edits.append({"op": op.kind, "anchor": paragraph_text, "text": block})
        details.append(_detail(op, number, op.kind, anchor=paragraph_text, text=block))

    for op in ops:
        if op.kind == "insert_before":
            _add_block(op)
    if deletes:
        # 删除这一段、同时在它前后另起新段：新段落直接占这一段的位置。
        guard_edits.append({"op": "replace", "old": paragraph_text, "new": ""})
        details.append(_detail(deletes[0], number, "replace", old=paragraph_text, new=""))
    else:
        if pieces:
            pieces.append((separator, False, None))
        if wholes:
            # 整段改写保留原段的段首缩进（标题段保留标题自己的缩进）。
            rendered = _render_block(wholes[0].new, first_line_indent=indent)
            pieces.append((rendered, True, paragraph_text))
            guard_edits.append({"op": "replace", "old": paragraph_text, "new": rendered})
            details.append(_detail(wholes[0], number, "replace", old=paragraph_text, new=rendered))
        else:
            cursor = 0
            for op in subs:
                original = paragraph_text[op.sub_start : op.sub_end]
                new_text = _adapt_new_line_breaks(op.new, content)
                pieces.extend([(paragraph_text[cursor : op.sub_start], False, None), (new_text, True, original)])
                guard_edits.append({"op": "replace", "old": original, "new": new_text})
                details.append(_detail(op, number, "replace", old=original, new=new_text))
                cursor = op.sub_end
            pieces.append((paragraph_text[cursor:], False, None))
    for op in ops:
        if op.kind == "insert_after":
            _add_block(op)

    composed = "".join(piece for piece, _is_new, _orig in pieces)
    if quote_style is not None:
        composed = _normalize_new_piece_quotes(composed, pieces, quote_style)
    details.sort(key=lambda d: d["edit_indices"][0])
    return _Region(start, end, composed, [number], guard_edits, details)


def _neighbor_body_indent(content: str, spans: Sequence[tuple[int, int]], number: int) -> str:
    """标题段旁边新插入正文段时用的缩进：取最近的非标题段落的缩进。"""
    for idx in [*range(number, len(spans)), *range(number - 2, -1, -1)]:
        line = content[spans[idx][0] : spans[idx][1]]
        if not _is_heading_line(line):
            return _indent_of(line)
    return ""


def _normalize_new_piece_quotes(composed: str, pieces: list[tuple[str, bool, str | None]], quote_style: str) -> str:
    """只规范新写入片段的双引号（与 FileEditor._place_new_text 同口径），原段落其余文字不动。"""
    by_style: dict[str, list[tuple[int, int]]] = {}
    offset = 0
    for text, is_new, original in pieces:
        if is_new and text:
            style = quote_style
            if original is not None and text != original and fold_double_quotes(text) == fold_double_quotes(original):
                style = QUOTE_STYLE_CURLY  # 只改引号写法就是要换体例：与 _apply_replace 一样写 “”
            by_style.setdefault(style, []).append((offset, offset + len(text)))
        offset += len(text)
    for style, style_spans in by_style.items():
        composed = normalize_inserted_spans(composed, style_spans, style)
    return composed


def updated_paragraph_windows(
    content: str,
    touched_spans: Sequence[tuple[int, int]],
    *,
    context: int = 1,
    max_paragraphs: int = 24,
    max_chars: int = 6000,
) -> tuple[dict[str, Any], list[tuple[int, int]]]:
    """改动处前后各 ``context`` 段的新编号原文，以及这些段落在 ``content`` 里的字符区间。"""
    spans = paragraph_line_spans(content)
    total = len(spans)
    ranges: list[list[int]] = []
    for t_start, t_end in touched_spans:
        hit = [n for n, (s, e) in enumerate(spans, start=1) if s < max(t_end, t_start + 1) and e > t_start]
        if hit:
            lo, hi = hit[0], hit[-1]
        else:  # 删掉的位置：取它前后两段
            following = next((n for n, (s, _e) in enumerate(spans, start=1) if s >= t_start), total + 1)
            lo, hi = following - 1, following
        lo, hi = max(1, lo - context), min(total, hi + context)
        if lo <= hi:
            ranges.append([lo, hi])
    merged: list[list[int]] = []
    for lo, hi in sorted(ranges):
        if merged and lo <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])

    windows: list[dict[str, Any]] = []
    shown_spans: list[tuple[int, int]] = []
    shown_paragraphs = shown_chars = 0
    truncated = False
    for lo, hi in merged:
        capped = min(hi, lo + max_paragraphs - shown_paragraphs - 1)
        if capped < lo:
            truncated = True
            break
        start, end = spans[lo - 1][0], spans[capped - 1][1]
        text, _count = format_paragraph_stats(content[start:end], start_paragraph=lo)
        if windows and shown_chars + len(text) > max_chars:
            truncated = True
            break
        truncated = truncated or capped < hi
        windows.append({"from": lo, "to": capped, "text": text})
        shown_spans.append((start, end))
        shown_paragraphs += capped - lo + 1
        shown_chars += len(text)
    result: dict[str, Any] = {"paragraph_count": total, "windows": windows}
    if truncated:
        result["truncated"] = True
    return result, shown_spans


__all__ = [
    "OLD_NOT_IN_PARAGRAPH_ERROR_TYPE",
    "PARAGRAPH_NOT_READ_ERROR_TYPE",
    "hit_positions",
    "plan_paragraph_edits",
    "updated_paragraph_windows",
]
