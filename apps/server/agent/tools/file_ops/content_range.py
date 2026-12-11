"""Range reads of one file's body for query_files (#274).

A long collection should not be pulled whole to read the previous chapter's
ending or one episode. The model asks for a heading (``section``), the last N
characters (``tail_chars``) or a character window (``start_char`` +
``max_chars``); the result says exactly which range it holds, so a partial
body is never mistaken for the whole file.
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from utils.text_metrics import count_words, has_cjk_or_kana
from utils.title_sequence import parse_chinese_number

DEFAULT_RANGE_CHARS = 6000
MAX_RANGE_CHARS = 20000
INVALID_READ_RANGE_ERROR_TYPE = "invalid_read_range"
# 短文件（或 start_char 之后剩余字符不超过该阈值）不切片分页：直接返回全文（或余下全文），
# 避免模型用 start_char 把几千字的小文件拆成 2–10 步逐块翻读。
SHORT_FILE_FULL_RETURN_MAX_CHARS = 12000
_HEADING_MAX_CHARS = 60
_BRACKET_NON_UNIT_MAX_CHARS = 20
_MAX_LISTED_HEADINGS = 40
_BRACKET_PAIRS: tuple[tuple[str, str], ...] = (
    ("【", "】"),
    ("[", "]"),
    ("（", "）"),
    ("(", ")"),
    ("「", "」"),
    ("『", "』"),
)
_HIGHER_UNITS = frozenset({"卷", "部", "篇", "part"})
_CHAPTER_UNITS = frozenset(
    {
        "章",
        "集",
        "回",
        "chapter",
        "episode",
        "bab",
        "capítulo",
        "capitulo",
        "episodio",
        "episódio",
        "chương",
        "chuong",
        "tập",
        "tap",
        "глава",
        "эпизод",
        "серия",
        "chapitre",
        "épisode",
        "rozdział",
        "rozdzial",
        "odcinek",
        "الفصل",
        "الحلقة",
        "장",
        "화",
    }
)
_SUB_UNITS = frozenset({"节", "幕"})
_MD_PREFIX_RE = re.compile(r"^\s*(?:#{1,6}\s+)?(?:\*{1,2})?\s*")
_MD_BOLD_SUFFIX_RE = re.compile(r"\*{1,2}\s*$")
_UNIT_BOUNDARY = r"(?=$|[ \t\u3000:：·.、—\-–|*（(【\[《「『])"
# Sentence/clause punctuation inside wrapped delimiters indicates dialogue or
# parenthetical prose rather than a structural heading.
_WRAPPED_PROSE_PUNCT_RE = re.compile(r"[。！？!?…，,；;]|\.\s*$")
_UNIT_HEADING_RE = re.compile(
    r"^\s*(?:"
    rf"第\s*(?P<num>[零〇一二两三四五六七八九十百千万\d]+)\s*(?P<unit>[章集回节幕卷部篇]){_UNIT_BOUNDARY}"
    rf"|(?P<vol_unit>卷)\s*(?P<vol_num>[零〇一二两三四五六七八九十百千万\d]+){_UNIT_BOUNDARY}"
    rf"|(?P<en_unit>chapter|episode|part|bab|cap[íi]tulo|epis[óo]dio|chương|chuong|t[ậa]p|глава|эпизод|серия|chapitre|épisode|rozdzia[łl]|odcinek|الفصل|الحلقة)\s+(?P<en_num>\d+){_UNIT_BOUNDARY}"
    rf"|제\s*(?P<ko_num>\d+)\s*(?P<ko_unit>[장화]){_UNIT_BOUNDARY}"
    r")",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(
    r"^\s*(?:(?P<hashes>#{1,6})\s+)?(?:\*{1,2})?\s*(?:"
    rf"第\s*(?P<num>[零〇一二两三四五六七八九十百千万\d]+)\s*(?P<unit>[章集回节幕卷部篇]){_UNIT_BOUNDARY}"
    rf"|(?P<vol_unit>卷)\s*(?P<vol_num>[零〇一二两三四五六七八九十百千万\d]+){_UNIT_BOUNDARY}"
    rf"|(?P<en_unit>chapter|episode|part|bab|cap[íi]tulo|epis[óo]dio|chương|chuong|t[ậa]p|глава|эпизод|серия|chapitre|épisode|rozdzia[łl]|odcinek|الفصل|الحلقة)\s+(?P<en_num>\d+){_UNIT_BOUNDARY}"
    rf"|제\s*(?P<ko_num>\d+)\s*(?P<ko_unit>[장화]){_UNIT_BOUNDARY}"
    r"|(?:【(?P<bracketed>[^】]+)】"
    r"|\[(?P<sq_bracketed>[^\]]+)\]"
    r"|（(?P<fw_paren>[^）]+)）"
    r"|\((?P<hw_paren>[^)]+)\)"
    r"|「(?P<corner_quote>[^」]+)」"
    r"|『(?P<white_corner_quote>[^』]+)』)(?:\*{1,2})?\s*$"
    r"|(?P<cn_section>[零〇一二两三四五六七八九十]+、\s*\S+)"
    r")",
    re.IGNORECASE,
)
_MD_GENERIC_HEADING_RE = re.compile(r"^\s*(?P<hashes>#{1,6})\s+\S+")


class ContentRangeError(ValueError):
    """The requested range cannot be read as asked; the message lists what exists."""

    def __init__(self, message: str, *, reason: str = "invalid") -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class _Heading:
    offset: int
    text: str
    plain: str
    bracket_inner: str | None
    unit: str | None
    number: int | None
    md_level: int | None
    rank: int


def _strip_heading_markup(text: str) -> str:
    cleaned = _MD_PREFIX_RE.sub("", text.strip())
    if text.strip().startswith("*") or cleaned.endswith("*"):
        cleaned = _MD_BOLD_SUFFIX_RE.sub("", cleaned)
    return cleaned.strip()


def _unbracket(text: str) -> str:
    stripped = text.strip()
    if len(stripped) > 2:
        for opener, closer in _BRACKET_PAIRS:
            if stripped.startswith(opener) and stripped.endswith(closer):
                return stripped[len(opener) : -len(closer)].strip()
    return stripped


def _norm_section_key(text: str) -> str:
    """Collapse internal whitespace and lowercase for fallback section matching."""
    return " ".join(text.split()).lower()


def _number(value: str | None) -> int | None:
    if not value:
        return None
    return int(value) if value.isdigit() else parse_chinese_number(value)


def _heading_rank(
    *,
    unit: str | None,
    cn_section: bool,
    bracket_inner: str | None,
    md_level: int | None,
) -> int:
    """Structural hierarchy rank (smaller = higher level) for section stop rules."""
    if unit in _HIGHER_UNITS:
        return 1
    if cn_section:
        return 2
    if unit in _CHAPTER_UNITS:
        return 3
    if unit in _SUB_UNITS:
        return 4
    if bracket_inner is not None:
        return 5
    return md_level if md_level is not None else 6


def _stops_section(start: _Heading, candidate: _Heading) -> bool:
    """Whether ``candidate`` (after ``start``) terminates the section begun by ``start``."""
    if start.unit in _HIGHER_UNITS:
        if candidate.unit in _HIGHER_UNITS:
            return True
        if candidate.unit is not None:
            return False
        if start.md_level is not None and candidate.md_level is not None:
            return candidate.md_level <= start.md_level
        return candidate.rank <= start.rank
    if start.md_level is not None and candidate.md_level is not None:
        return candidate.md_level <= start.md_level
    if (
        start.unit in _CHAPTER_UNITS
        and candidate.unit in _CHAPTER_UNITS
        and candidate.unit != start.unit
    ):
        return False
    return candidate.rank <= start.rank


_CANONICAL_UNIT_MAP: dict[str, str] = {
    "capitulo": "capítulo",
    "chuong": "chương",
    "rozdzial": "rozdział",
    "tap": "tập",
    "episódio": "episodio",
    "épisode": "episode",
}


def _canonicalize_unit(raw_unit: str | None) -> str | None:
    if not raw_unit:
        return None
    lowered = unicodedata.normalize("NFC", raw_unit).lower()
    return _CANONICAL_UNIT_MAP.get(lowered, lowered)


def _extract_unit_and_number_from_match(match: re.Match[str]) -> tuple[str | None, int | None]:
    unit = _canonicalize_unit(
        match.group("unit")
        or match.group("vol_unit")
        or match.group("en_unit")
        or match.group("ko_unit")
        or ""
    )
    number = _number(
        match.group("num")
        or match.group("vol_num")
        or match.group("en_num")
        or match.group("ko_num")
    )
    return unit, number


def _extract_unit_and_number(text: str) -> tuple[str | None, int | None]:
    match = _UNIT_HEADING_RE.match(text)
    if not match:
        return None, None
    return _extract_unit_and_number_from_match(match)


def _extract_wrapped_inner(match: re.Match[str]) -> tuple[str | None, bool]:
    """Return ``(inner_text, is_lens_bracket)`` from a ``_HEADING_RE`` match."""
    lens_inner = match.group("bracketed")
    if lens_inner is not None:
        return lens_inner, True
    for group_name in (
        "sq_bracketed",
        "fw_paren",
        "hw_paren",
        "corner_quote",
        "white_corner_quote",
    ):
        value = match.group(group_name)
        if value is not None:
            return value, False
    return None, False


def _headings(content: str) -> list[_Heading]:
    found: list[_Heading] = []
    offset = 0
    for line in content.split("\n"):
        stripped = line.strip()
        if stripped and len(stripped) <= _HEADING_MAX_CHARS:
            stripped_nfc = unicodedata.normalize("NFC", stripped)
            match = _HEADING_RE.match(stripped_nfc)
            if match:
                hashes = match.group("hashes")
                md_level = len(hashes) if hashes else None
                unit, number = _extract_unit_and_number_from_match(match)
                raw_wrapped, is_lens_bracket = _extract_wrapped_inner(match)
                bracket_cleaned = raw_wrapped.strip() if raw_wrapped else None
                wrapped_looks_like_prose = bool(
                    bracket_cleaned is not None and _WRAPPED_PROSE_PUNCT_RE.search(bracket_cleaned)
                )
                if (
                    bracket_cleaned is not None
                    and not wrapped_looks_like_prose
                    and (unit is None or number is None)
                ):
                    inner_unit, inner_number = _extract_unit_and_number(bracket_cleaned)
                    if inner_unit is not None and inner_number is not None:
                        unit, number = inner_unit, inner_number
                # Non-chapter wrappers ([], （）, (), 「」, 『』, or >20-char 【】) only count as
                # headings when their inner text is a recognized chapter/episode/volume heading;
                # sentence-like dialogue or stage directions fall through without truncating sections.
                valid_heading = True
                if raw_wrapped is not None:
                    if wrapped_looks_like_prose:
                        valid_heading = False
                    elif unit is None or number is None:
                        valid_heading = is_lens_bracket and len(raw_wrapped) <= _BRACKET_NON_UNIT_MAX_CHARS
                if valid_heading:
                    cn_section = bool(match.group("cn_section"))
                    found.append(
                        _Heading(
                            offset,
                            stripped_nfc,
                            _strip_heading_markup(stripped_nfc),
                            bracket_cleaned,
                            unit,
                            number,
                            md_level,
                            _heading_rank(
                                unit=unit,
                                cn_section=cn_section,
                                bracket_inner=bracket_cleaned,
                                md_level=md_level,
                            ),
                        )
                    )
                    offset += len(line) + 1
                    continue
            generic = _MD_GENERIC_HEADING_RE.match(stripped_nfc)
            if generic:
                md_level = len(generic.group("hashes"))
                plain = _strip_heading_markup(stripped_nfc)
                if plain:
                    found.append(
                        _Heading(
                            offset,
                            stripped_nfc,
                            plain,
                            None,
                            None,
                            None,
                            md_level,
                            md_level,
                        )
                    )
        offset += len(line) + 1
    return found


def _section_bounds(content: str, section: str) -> tuple[int, int, str]:
    headings = _headings(content)
    wanted = unicodedata.normalize("NFC", section.strip())
    wanted_match = _HEADING_RE.match(wanted)
    wanted_unit: str | None = None
    wanted_number: int | None = None
    if wanted_match:
        wanted_unit, wanted_number = _extract_unit_and_number_from_match(wanted_match)
        if wanted_unit is None or wanted_number is None:
            raw_wrapped, _ = _extract_wrapped_inner(wanted_match)
            if raw_wrapped:
                wanted_unit, wanted_number = _extract_unit_and_number(raw_wrapped.strip())

    if wanted_unit and wanted_number is not None:
        # 「第3章」按章号比较：不会匹配「第13章」或「第3集」；「卷四」与「第4卷」统一按卷号比较。
        matches = [h for h in headings if h.unit == wanted_unit and h.number == wanted_number]
        if len(matches) > 1:
            wanted_plain = _strip_heading_markup(wanted)
            wanted_unbracketed = _unbracket(wanted_plain)
            exact = [
                h
                for h in matches
                if (
                    h.text == wanted
                    or (wanted_plain and h.plain == wanted_plain)
                    or (
                        h.bracket_inner is not None
                        and wanted_unbracketed
                        and h.bracket_inner == wanted_unbracketed
                    )
                )
            ]
            if len(exact) == 1:
                matches = exact
    else:
        wanted_plain = _strip_heading_markup(wanted)
        wanted_unbracketed = _unbracket(wanted_plain)
        # Prefer exact heading matches before startswith prefix matches so
        # `### 人物` is not treated as ambiguous alongside `### 人物关系`.
        exact_matches = [
            h
            for h in headings
            if (
                h.text == wanted
                or (wanted_plain and h.plain == wanted_plain)
                or (
                    h.bracket_inner is not None
                    and wanted_unbracketed
                    and h.bracket_inner == wanted_unbracketed
                )
            )
        ]
        if exact_matches:
            matches = exact_matches
        else:
            matches = [
                h
                for h in headings
                if (
                    h.text.startswith(wanted)
                    or (wanted_plain and h.plain.startswith(wanted_plain))
                    or (
                        h.bracket_inner is not None
                        and wanted_unbracketed
                        and h.bracket_inner.startswith(wanted_unbracketed)
                    )
                )
            ]
        if not matches and wanted_unbracketed:
            wanted_key = _norm_section_key(wanted_unbracketed)
            if wanted_key:
                ci_exact = [
                    h
                    for h in headings
                    if _norm_section_key(h.plain) == wanted_key
                    or (h.bracket_inner is not None and _norm_section_key(h.bracket_inner) == wanted_key)
                ]
                if ci_exact:
                    matches = ci_exact
                else:
                    ci_prefix = [
                        h
                        for h in headings
                        if _norm_section_key(h.plain).startswith(wanted_key)
                        or (
                            h.bracket_inner is not None
                            and _norm_section_key(h.bracket_inner).startswith(wanted_key)
                        )
                    ]
                    if ci_prefix:
                        matches = ci_prefix
                    elif len(wanted_key) >= 2:
                        # Unique substring fallback (e.g. subtitle "暴雨夜的决裂" matching "## 第三幕：暴雨夜的决裂").
                        # Multiple hits stay ambiguous so we never guess between sections.
                        matches = [
                            h
                            for h in headings
                            if wanted_key in _norm_section_key(h.plain)
                            or (
                                h.bracket_inner is not None
                                and wanted_key in _norm_section_key(h.bracket_inner)
                            )
                        ]
    if len(matches) != 1:
        listed = "、".join(h.text for h in headings[:_MAX_LISTED_HEADINGS]) or "（没有识别出章节标题）"
        reason_code = "ambiguous" if matches else "not_found"
        reason_text = "匹配到多个标题" if matches else "没有找到这个标题"
        raise ContentRangeError(
            f"section「{wanted}」{reason_text}。文件里识别到的标题：{listed}。"
            "可以换成准确的标题，或改用 start_char / tail_chars 读取。",
            reason=reason_code,
        )
    start = matches[0]
    later = [h for h in headings if h.offset > start.offset and _stops_section(start, h)]
    end = later[0].offset if later else len(content)
    return start.offset, end, start.text


def apply_content_range(row: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Cut ``row["content"]`` to the requested range and describe it. ``row`` is one by-id result."""
    content = row.get("content")
    if not isinstance(content, str):
        return row
    total = len(content)
    section = args.get("section")
    tail = args.get("tail_chars")
    start_char = args.get("start_char")
    limit = args.get("max_chars")

    picked = [name for name, value in (("section", section), ("tail_chars", tail), ("start_char", start_char))
              if value not in (None, "")]
    if len(picked) > 1:
        raise ContentRangeError("section、tail_chars、start_char 一次只能用一个")

    label: str | None = None
    fallback_note: str | None = None
    if section not in (None, ""):
        if not isinstance(section, str):
            raise ContentRangeError("section 必须是标题文字，例如「第3章」")
        try:
            start, end, label = _section_bounds(content, section)
            if end - start > MAX_RANGE_CHARS:
                end = start + MAX_RANGE_CHARS
        except ContentRangeError as exc:
            # 短文件上按 section 未命中（常见于对单章正文传 section 或场景关键词）：
            # 直接返回全文并附简明说明，不再硬报错浪费一轮往返；多义匹配与超长文件仍报错。
            if total <= SHORT_FILE_FULL_RETURN_MAX_CHARS and exc.reason == "not_found":
                start, end = 0, total
                fallback_note = (
                    f"未找到 section「{section.strip()}」，但该文件较短（{total} 字符），已直接返回全文；"
                    "单章正文文件可直接按 id 读取全文，无需传 section。"
                )
            else:
                raise
    elif tail not in (None, ""):
        count = _positive_int(tail, "tail_chars")
        start, end = max(0, total - min(count, MAX_RANGE_CHARS)), total
    else:
        start = _non_negative_int(start_char, "start_char")
        count = _positive_int(limit, "max_chars") if limit not in (None, "") else DEFAULT_RANGE_CHARS
        if total <= SHORT_FILE_FULL_RETURN_MAX_CHARS:
            if start > total:
                fallback_note = (
                    f"start_char={start} 超出该文件长度（{total} 字符），但该文件较短，已直接返回全文；"
                    "常规长度文件可直接按 id 读取全文，无需传 start_char。"
                )
            start, end = 0, total
        elif start > total:
            raise ContentRangeError(f"start_char={start} 超出正文长度 {total}")
        elif total - start <= SHORT_FILE_FULL_RETURN_MAX_CHARS:
            end = total
        else:
            end = min(total, start + min(count, MAX_RANGE_CHARS))

    sliced = dict(row)
    sliced["content"] = content[start:end]
    sliced["content_length"] = total
    sliced["content_range"] = {"start": start, "end": end}
    sliced["content_partial"] = (start, end) != (0, total)
    # 这一段的编辑器字数（#277）：核对单章篇幅不必再自己数，也不必为一个数字读全文。
    sliced["range_word_count"] = count_words(sliced["content"])
    if label is not None:
        sliced["section"] = label
    if sliced["content_partial"]:
        sliced["note"] = (
            f"只包含正文第 {start}–{end} 个字符（全文 {total} 字符）；范围外的内容没有读到，"
            "不要当成全文。word_count 是整个文件的字数，range_word_count 是这一段的字数。"
        )
    elif fallback_note is not None:
        sliced["note"] = fallback_note
    return sliced


def wants_range(args: dict[str, Any]) -> bool:
    return any(args.get(key) not in (None, "") for key in ("section", "tail_chars", "start_char"))


def _positive_int(value: Any, name: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ContentRangeError(f"{name} 必须是正整数") from None
    if number <= 0:
        raise ContentRangeError(f"{name} 必须是正整数")
    return number


def _non_negative_int(value: Any, name: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ContentRangeError(f"{name} 必须是非负整数") from None
    if number < 0:
        raise ContentRangeError(f"{name} 必须是非负整数")
    return number


def count_paragraphs(content: str) -> int:
    """Count non-empty paragraphs (non-blank lines) in a manuscript body."""
    if not content:
        return 0
    return sum(1 for line in content.split("\n") if line.strip())


def format_paragraph_stats(
    content: str,
    *,
    start_paragraph: int = 1,
    language: str | None = None,
) -> tuple[str, int]:
    """Annotate each non-empty paragraph with ``[P01 · 84字] `` or ``[P01 · 84w] `` while preserving blank lines.

    Blank lines stay verbatim and do not advance the 1-based paragraph counter.
    The returned ``paragraph_count`` is the number of non-empty paragraphs inside
    ``content``. Uses ``字`` for Chinese/CJK content and ``w`` for non-CJK content
    (or when ``language`` explicitly requests English/non-Chinese).
    """
    if not content:
        return "", 0
    if language is not None:
        unit_label = "字" if language.strip().lower().startswith("zh") else "w"
    else:
        unit_label = "字" if has_cjk_or_kana(content) else "w"
    p_num = max(1, start_paragraph) - 1
    annotated: list[str] = []
    count = 0
    for line in content.split("\n"):
        if line.strip():
            p_num += 1
            count += 1
            words = count_words(line)
            annotated.append(f"[P{p_num:02d} · {words}{unit_label}] {line}")
        else:
            annotated.append(line)
    return "\n".join(annotated), count


def paragraph_index_at_offset(content: str, offset: int) -> int:
    """Return the 1-based paragraph number for ``offset`` inside ``content``."""
    if not content or offset <= 0:
        return 1
    prefix = content[:offset]
    prior = count_paragraphs(prefix)
    # If offset lands inside an already-started non-blank line AND the remaining
    # slice before the next newline still has non-whitespace text, keep that line's
    # paragraph number; if only `\r` or trailing spaces remain before `\n`,
    # format_paragraph_stats skips that blank fragment so the next paragraph is prior + 1.
    last_nl = prefix.rfind("\n")
    current_line_prefix = prefix[last_nl + 1 :]
    if current_line_prefix.strip():
        next_nl = content.find("\n", offset)
        rest = content[offset:] if next_nl < 0 else content[offset:next_nl]
        if rest.strip():
            return max(1, prior)
    return prior + 1


def format_match_snippets(
    content: str,
    positions: Sequence[int],
    needle: str,
    *,
    max_matches: int = 8,
    context_chars: int = 40,
) -> list[dict[str, Any]]:
    """Build structured ``{paragraph, line, snippet}`` entries for literal match positions."""
    if not content or not needle or not positions:
        return []

    step = len(needle)
    lines = content.split("\n")
    line_starts: list[int] = []
    line_paragraphs: list[int] = []
    offset = 0
    p_num = 0
    for line in lines:
        line_starts.append(offset)
        if line.strip():
            p_num += 1
            line_paragraphs.append(p_num)
        else:
            line_paragraphs.append(0)
        offset += len(line) + 1

    multiline = "\n" in needle
    matches: list[dict[str, Any]] = []
    for match_pos in positions[:max_matches]:
        line_idx = bisect.bisect_right(line_starts, match_pos) - 1
        line_idx = max(0, min(line_idx, len(lines) - 1))
        line_num = line_idx + 1
        paragraph_num = line_paragraphs[line_idx]
        if paragraph_num == 0:
            # Blank-line match (only possible if needle starts with newline): map to next non-blank paragraph if any.
            for probe in range(line_idx + 1, len(line_paragraphs)):
                if line_paragraphs[probe] > 0:
                    paragraph_num = line_paragraphs[probe]
                    break
        if multiline:
            snippet = content[
                max(0, match_pos - context_chars) : match_pos + step + context_chars
            ].strip("\r")
        else:
            line_text = lines[line_idx].rstrip("\r")
            col = match_pos - line_starts[line_idx]
            snippet = line_text[max(0, col - context_chars) : col + step + context_chars]
        matches.append(
            {
                "paragraph": paragraph_num,
                "line": line_num,
                "snippet": snippet,
            }
        )
    return matches


def find_literal_matches(
    content: str,
    needle: str,
    *,
    max_matches: int = 8,
    context_chars: int = 40,
) -> tuple[int, list[dict[str, Any]]]:
    """Pure literal substring search returning ``(total_count, structured_matches)``.

    Never compiles ``needle`` as a regex (zero ReDoS risk). Works for single-character
    punctuation such as ``"?"``. Each match entry includes 1-based ``paragraph`` (non-blank
    line index), 1-based ``line`` (physical line index), and a compact verbatim ``snippet``.
    """
    if not content or not needle:
        return 0, []

    positions: list[int] = []
    pos = content.find(needle)
    step = len(needle)
    while pos >= 0:
        positions.append(pos)
        pos = content.find(needle, pos + step)

    total = len(positions)
    if total == 0:
        return 0, []

    return total, format_match_snippets(
        content,
        positions,
        needle,
        max_matches=max_matches,
        context_chars=context_chars,
    )


# ---------------------------------------------------------------------------
# 段落号（#584）：一段 = 一个非空行，从 1 开始，与 format_paragraph_stats 的 [Pxx · N字] 一致。
# ---------------------------------------------------------------------------

PARAGRAPH_OUT_OF_RANGE_ERROR_TYPE = "paragraph_out_of_range"
_PARAGRAPH_RANGE_SPLIT_RE = re.compile(r"[-–—~～]")
_PARAGRAPH_LIST_SPLIT_RE = re.compile(r"[,，、]")
MAX_PARAGRAPH_SEGMENTS = 10
_PARAGRAPHS_FORMAT_HINT = (
    'paragraphs 必须是段落号、段落号范围或用逗号分隔的多段，例如 "12"、"12-18"、"35,39"、"3-5,12"'
    f"（单文件；一次最多 {MAX_PARAGRAPH_SEGMENTS} 段）。"
)


def paragraph_line_spans(content: str) -> list[tuple[int, int]]:
    """``content[start:end]`` of paragraph N is ``spans[N - 1]``: the line with its indent, without ``\r\n``."""
    spans: list[tuple[int, int]] = []
    pos = 0
    for line in content.split("\n") if content else []:
        if line.strip():
            spans.append((pos, pos + len(line) - (1 if line.endswith("\r") else 0)))
        pos += len(line) + 1
    return spans


def parse_paragraph_segments(value: Any) -> list[tuple[int, int]]:
    """Parse ``paragraphs`` into sorted, merged 1-based inclusive segments.

    Accepts one number or range (``"12"``, ``"12-18"``, ``"P12"``, ``12``) or a comma-separated
    list of them (``"35,39"``, ``"3-5,12"``; ``，`` / ``、`` also separate). Overlapping or adjacent
    segments are merged; at most ``MAX_PARAGRAPH_SEGMENTS`` remain after merging.
    """
    text = str(value).strip() if isinstance(value, int | str) and not isinstance(value, bool) else ""
    raw: list[tuple[int, int]] = []
    for item in _PARAGRAPH_LIST_SPLIT_RE.split(text):
        if not item.strip():
            continue
        parts = [part.strip().lstrip("Pp").strip() for part in _PARAGRAPH_RANGE_SPLIT_RE.split(item)]
        if len(parts) not in (1, 2) or not all(part.isdecimal() for part in parts):
            raise ContentRangeError(_PARAGRAPHS_FORMAT_HINT)
        first, last = int(parts[0]), int(parts[-1])
        if first < 1 or last < first:
            raise ContentRangeError(
                f"paragraphs 范围无效（{value}）：段落号从 1 开始，且结束段不能小于起始段。{_PARAGRAPHS_FORMAT_HINT}"
            )
        raw.append((first, last))
    if not raw:
        raise ContentRangeError(_PARAGRAPHS_FORMAT_HINT)
    merged: list[tuple[int, int]] = []
    for first, last in sorted(raw):
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    if len(merged) > MAX_PARAGRAPH_SEGMENTS:
        raise ContentRangeError(
            f"paragraphs 一次最多 {MAX_PARAGRAPH_SEGMENTS} 段（合并相邻段后共 {len(merged)} 段）；"
            "请分几次读，或改用一个连续范围。"
        )
    return merged


def format_paragraph_segments(segments: Sequence[tuple[int, int]]) -> str:
    """``[(3, 5), (12, 12)]`` -> ``"3-5,12-12"``: the value to pass back as ``paragraphs``."""
    return ",".join(f"{first}-{last}" for first, last in segments)


def _paragraph_gap_line(first: int, last: int) -> str:
    label = f"P{first:02d}" if first == last else f"P{first:02d}–P{last:02d}"
    return f"……（{label} 未读取）……"


def apply_paragraph_segments(
    row: dict[str, Any], segments: Sequence[tuple[int, int]]
) -> tuple[dict[str, Any], list[tuple[int, int]]] | None:
    """Cut ``row["content"]`` to paragraph ``segments`` with ``[Pxx · N字]`` markers.

    Returns ``(row, char_spans)`` where ``char_spans`` holds each returned segment's own
    ``content[start:end]`` (never the hull between segments), or None when every segment
    starts past the last paragraph. Skipped paragraphs between segments are marked
    explicitly; ``MAX_RANGE_CHARS`` applies across all segments.
    """
    content: str = row["content"]
    spans = paragraph_line_spans(content)
    total = len(spans)
    wanted = [(first, min(last, total)) for first, last in segments if first <= total]
    if not wanted:
        return None
    notes: list[str] = []
    if wanted[-1][1] < segments[-1][1]:
        notes.append(f"这个文件只有 {total} 段（到 P{total:02d}），超出的段落号已忽略。")
    kept: list[tuple[int, int]] = []
    used = 0
    for index, (first, last) in enumerate(wanted):
        start = spans[first - 1][0]
        capped = last
        while capped >= first and spans[capped - 1][1] - start > MAX_RANGE_CHARS - used:
            if capped == first and not kept:
                break  # 第一段即使超过上限也照常返回（与单段范围一致）。
            capped -= 1
        if capped >= first:
            kept.append((first, capped))
            used += spans[capped - 1][1] - start
        if capped < last:
            rest = ([(capped + 1, last)] if capped >= first else [(first, last)]) + list(wanted[index + 1 :])
            notes.append(
                f"超过单次读取上限（{MAX_RANGE_CHARS} 字符），只读到 P{kept[-1][1]:02d}；"
                f'剩下的段落请接着用 paragraphs="{format_paragraph_segments(rest)}" 读取。'
            )
            break
    char_spans = [(spans[first - 1][0], spans[last - 1][1]) for first, last in kept]
    pieces = [content[start:end] for start, end in char_spans]
    language = "zh" if has_cjk_or_kana("".join(pieces)) else "en"
    blocks: list[str] = []
    for index, ((first, _last), piece) in enumerate(zip(kept, pieces, strict=True)):
        if index:
            blocks.append(_paragraph_gap_line(kept[index - 1][1] + 1, first - 1))
        blocks.append(format_paragraph_stats(piece, start_paragraph=first, language=language)[0])
    whole = kept == [(1, total)]
    out = dict(row)
    out["content"] = "\n\n".join(blocks)
    out.update(paragraph_stats_annotated=True, paragraph_count=total, content_partial=not whole)
    if len(kept) == 1:
        out["paragraph_range"] = {"from": kept[0][0], "to": kept[0][1]}
    else:
        out["paragraph_ranges"] = [{"from": first, "to": last} for first, last in kept]
    if not whole:
        if len(char_spans) == 1:
            out["content_range"] = {"start": char_spans[0][0], "end": char_spans[0][1]}
        out["content_length"] = len(content)
        out["range_word_count"] = sum(count_words(piece) for piece in pieces)
        listed = "、".join(f"第 {first}–{last} 段" if first != last else f"第 {first} 段" for first, last in kept)
        notes.insert(
            0,
            f"只包含{listed}（全文共 {total} 段）；其余段落没有读到，不要当成不存在或全文。"
            "每段前的 [Pxx · N字] 不是原文，edit_file 可直接用 paragraph=段落号定位。",
        )
    if notes:
        out["note"] = "".join(notes)
    return out, char_spans
