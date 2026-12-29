"""
Title sequence helpers.

This module centralizes "chapter / episode / section" number extraction from
file titles, so different features (file tree sorting, auto-order inference,
export, stats) can share consistent behavior.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Mapping
from typing import Any, Final

MIN_FILE_ORDER: Final[int] = -2_147_483_648
MAX_FILE_ORDER: Final[int] = 2_147_483_647


def validate_persisted_file_order(order: int) -> int:
    """Bound the final order to the signed INTEGER storage domain."""
    if not MIN_FILE_ORDER <= order <= MAX_FILE_ORDER:
        raise ValueError(f"File order must be between {MIN_FILE_ORDER} and {MAX_FILE_ORDER}")
    return order


# Chinese number mapping (supports up to 千)
_CHINESE_NUMS: Final[dict[str, int]] = {
    "零": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
    "百": 100,
    "千": 1000,
}

# Common "第X{unit}" units we want to support (Simplified + Traditional + Japanese).
_SEQ_UNITS: Final[str] = "章集回节節话話幕场場卷巻"
_SEQ_UNIT_VALUES: Final[frozenset[str]] = frozenset(_SEQ_UNITS)

# Normalize Eastern Arabic-Indic (٠-٩), Extended Arabic-Indic (۰-۹), Bengali (০-৯),
# and fullwidth digits (０-９) to ASCII digits for chapter/episode sequence parsing.
_NON_ASCII_DIGITS: Final[dict[int, str]] = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸৯০১২৩৪৫৬৭৮৯０１２３４５６７８９",
    "0123456789012345678901234567890123456789",
)


def _normalize_digits(text: str) -> str:
    return text.translate(_NON_ASCII_DIGITS)


def _canonical_unit(unit: str) -> str:
    """Fold Traditional/Japanese unit variants onto the canonical unit letter."""
    return {"節": "节", "話": "话", "場": "场", "巻": "卷"}.get(unit, unit)


def _unit_matches(found: str, expected: str | None) -> bool:
    if expected is None:
        return True
    canon_found = _canonical_unit(found)
    canon_expected = _canonical_unit(expected)
    # Japanese/Traditional screenplays often use 第N話 (话) for episodes (集).
    if canon_expected == "集" and canon_found == "话":
        return True
    return canon_found == canon_expected

# Heading patterns are deliberately anchored.  A subtitle such as
# ``第12章 第一节课`` must not let ``第一节`` replace the chapter ordinal.
_RE_CN_SEQ: Final[re.Pattern[str]] = re.compile(
    rf"^\s*第\s*([零一二三四五六七八九十百千]+)\s*([{_SEQ_UNITS}])"
)
_RE_ARABIC_SEQ: Final[re.Pattern[str]] = re.compile(
    rf"^\s*第\s*(\d+)\s*([{_SEQ_UNITS}])"
)
_RE_PREFIX_VOLUME: Final[re.Pattern[str]] = re.compile(
    r"^\s*[卷巻]\s*([零一二三四五六七八九十百千\d]+)"
)
_MULTILINGUAL_CHAPTER_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "chapter",
        "bab",
        "bagian",
        "capítulo",
        "capitulo",
        "capitolo",
        "kapitel",
        "chương",
        "chuong",
        "глава",
        "chapitre",
        "rozdział",
        "rozdzial",
        "الفصل",
        "অধ্যায়",
        "পর্ব",
        "باب",
    }
)
_MULTILINGUAL_EPISODE_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "episode",
        "ep",
        "ep.",
        "episodio",
        "episódio",
        "épisode",
        "tập",
        "tap",
        "эпизод",
        "серия",
        "odcinek",
        "الحلقة",
        "قسط",
    }
)
_MULTILINGUAL_KEYWORD_ALT: Final[str] = (
    r"chapter|episode|ep\.?"
    r"|bab|bagian"
    r"|cap[íi]tulo|capitolo|kapitel|epis[óo]dio"
    r"|chương|chuong|t[ậa]p"
    r"|глава|эпизод|серия"
    r"|chapitre|épisode"
    r"|rozdzia[łl]|odcinek"
    r"|الفصل|الحلقة|باب|قسط"
    r"|অধ্যায়|পর্ব"
)
_RE_EN_CHAPTER: Final[re.Pattern[str]] = re.compile(
    rf"^\s*({_MULTILINGUAL_KEYWORD_ALT})\s+(\d+)\b(?!\s*[-–—~～]\s*\d)",
    re.IGNORECASE,
)
_RE_KO_SEQ: Final[re.Pattern[str]] = re.compile(
    r"^\s*제?\s*(\d+)\s*([장화회])(?!\s*[-–—~～]\s*\d)"
)
_RE_EMBEDDED_CN_CHAPTER: Final[re.Pattern[str]] = re.compile(
    r"第\s*([零一二三四五六七八九十百千\d]+)\s*[章集话話]"
)
_RE_EMBEDDED_EN_CHAPTER: Final[re.Pattern[str]] = re.compile(
    rf"(?<!\w)(?:{_MULTILINGUAL_KEYWORD_ALT})\s+(\d+)\b",
    re.IGNORECASE,
)
_RE_EMBEDDED_KO_CHAPTER: Final[re.Pattern[str]] = re.compile(
    r"제?\s*(\d+)\s*[장화회]"
)
_RE_LEADING_NUM: Final[re.Pattern[str]] = re.compile(r"^\s*(\d+)\b")
_SEQUENCE_METADATA_KEYS: Final[tuple[str, ...]] = (
    "chapter_number",
    "episode_number",
    "section_number",
)
_METADATA_KEYS_BY_FILE_TYPE: Final[dict[str, tuple[str, ...]]] = {
    # chapter_number exists on historical draft rows even though the current
    # draft schema no longer advertises it.
    "draft": ("chapter_number",),
    "outline": ("chapter_number", "episode_number", "section_number"),
    "script": ("episode_number", "section_number"),
}


def _coerce_positive_int(value: Any) -> int | None:
    """Coerce common numeric-like values into a positive int."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        token = value.strip()
        if token.isdigit():
            parsed = int(token)
            return parsed if parsed > 0 else None
    return None


def parse_chinese_number(value: str | None) -> int | None:
    """Parse a Chinese number (e.g. 十一 / 二十 / 一百零二) to int."""
    token = (value or "").strip()
    if not token:
        return None

    result = 0
    temp = 0
    for char in token:
        num = _CHINESE_NUMS.get(char)
        if num is None:
            continue
        if num in {10, 100, 1000}:
            if temp == 0:
                temp = 1
            result += temp * num
            temp = 0
        else:
            temp = num
    result += temp

    return result if result > 0 else None


def extract_sequence_number(title: str | None, *, unit: str | None = None) -> int | None:
    """
    Extract a sequence number from a title.

    Supported examples:
    - 第1章 / 第十章 / 第十一章
    - 第1集 / 第10集
    - 第一卷 / 卷一
    - Chapter 12
    - 12. Something / 12 Something

    When ``unit`` is supplied, only an exact compatible heading is accepted;
    generic leading numbers are ordering hints, not typed unit evidence.
    """
    text = _normalize_digits(unicodedata.normalize("NFC", (title or "").strip()))
    if not text:
        return None
    if unit is not None and unit not in _SEQ_UNIT_VALUES:
        return None

    match = _RE_CN_SEQ.match(text)
    if match and _unit_matches(match.group(2), unit):
        parsed = parse_chinese_number(match.group(1))
        if parsed:
            return parsed

    match = _RE_ARABIC_SEQ.match(text)
    if match and _unit_matches(match.group(2), unit):
        try:
            parsed = int(match.group(1))
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None

    match = _RE_PREFIX_VOLUME.match(text)
    if match and _unit_matches("卷", unit):
        token = match.group(1)
        parsed = int(token) if token.isdigit() else parse_chinese_number(token)
        return parsed if parsed and parsed > 0 else None

    match = _RE_EN_CHAPTER.match(text)
    if match:
        heading = match.group(1).lower()
        # Bengali "পর্ব" is used for both novel parts/chapters and drama episodes.
        if heading == "পর্ব":
            if unit is not None and unit not in {"章", "集"}:
                return None
        else:
            compatible_unit = "章" if heading in _MULTILINGUAL_CHAPTER_KEYWORDS else "集"
            if unit is not None and unit != compatible_unit:
                return None
        try:
            parsed = int(match.group(2))
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None

    match = _RE_KO_SEQ.match(text)
    if match:
        compatible_unit = "章" if match.group(2) == "장" else "集"
        if unit is not None and unit != compatible_unit:
            return None
        try:
            parsed = int(match.group(1))
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None

    match = _RE_LEADING_NUM.match(text) if unit is None else None
    if match:
        try:
            parsed = int(match.group(1))
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None

    return None


def extract_sequence_number_from_metadata(
    metadata: Mapping[str, Any] | None,
    *,
    file_type: str | None = None,
) -> int | None:
    """
    Extract a sequence number from file metadata.

    Supported keys:
    - chapter_number
    - episode_number
    - section_number
    """
    if not isinstance(metadata, Mapping):
        return None

    keys = (
        _METADATA_KEYS_BY_FILE_TYPE.get(file_type, ())
        if file_type is not None
        else _SEQUENCE_METADATA_KEYS
    )
    for key in keys:
        if (parsed := _coerce_positive_int(metadata.get(key))) is not None:
            return parsed

    return None


def _title_without_file_name(title: str | None, metadata: Mapping[str, Any] | None) -> str | None:
    """
    The heading of a chapter split from an uploaded file ("番外" of "第二卷 - 番外").

    The file's name leads the title of each of its chapters, so a number in the name says
    nothing about the order of the chapters.
    """
    file_name = metadata.get("original_filename") if isinstance(metadata, Mapping) else None
    if not title or not isinstance(file_name, str):
        return title
    return title.removeprefix(" ".join(os.path.splitext(file_name)[0].split()) + " - ")


def extract_sequence_number_with_metadata(
    title: str | None,
    metadata: Mapping[str, Any] | None = None,
    *,
    file_type: str | None = None,
) -> int | None:
    """Prefer metadata sequence hints, then fall back to title parsing."""
    return (
        extract_sequence_number_from_metadata(metadata, file_type=file_type)
        or extract_sequence_number(_title_without_file_name(title, metadata))
    )


def build_sequence_sort_key(
    raw_order: Any,
    *,
    title: str | None,
    metadata: Mapping[str, Any] | None = None,
    file_type: str | None = None,
) -> tuple[int, int]:
    """
    Build a stable sequence-aware sort key.

    Returns:
    - effective order
    - parsed sequence number fallback (or 999999 when unavailable)
    """
    if isinstance(raw_order, bool):
        order_value = 0
    else:
        try:
            order_value = int(raw_order or 0)
        except (TypeError, ValueError):
            order_value = 0

    metadata_sequence = extract_sequence_number_from_metadata(
        metadata, file_type=file_type,
    )
    title_sequence = extract_sequence_number(_title_without_file_name(title, metadata))
    sequence_number = metadata_sequence or title_sequence
    effective_order = order_value if order_value != 0 else (sequence_number or 0)
    return effective_order, sequence_number or 999999


def resolve_persisted_sequence_order(
    raw_order: Any,
    *,
    title: str | None,
    metadata: Mapping[str, Any] | None = None,
    file_type: str | None = None,
) -> int:
    """
    Resolve the order value that should be persisted for a file.

    A validated non-zero explicit/stored order is authoritative.  Zero is the
    legacy unset value, so compatible metadata and then the leading title
    ordinal may fill it.
    """
    effective_order, _ = build_sequence_sort_key(
        raw_order,
        title=title,
        metadata=metadata,
        file_type=file_type,
    )
    return validate_persisted_file_order(int(effective_order))


def extract_chapter_like_sequence_number(title: str | None) -> int | None:
    """
    Extract chapter-like sequence numbers only.

    Supported examples:
    - 第1章 / 第十章 / 第11集
    - Chapter 12

    Intentionally excludes generic leading-number fallback to avoid
    over-inferring from non-chapter titles such as dates.
    """
    text = _normalize_digits(unicodedata.normalize("NFC", (title or "").strip()))
    if not text:
        return None

    match = _RE_CN_SEQ.match(text)
    if match:
        parsed = parse_chinese_number(match.group(1))
        if parsed:
            return parsed

    match = _RE_ARABIC_SEQ.match(text)
    if match:
        try:
            parsed = int(match.group(1))
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None

    match = _RE_EN_CHAPTER.match(text)
    if match:
        try:
            parsed = int(match.group(2))
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None

    match = _RE_KO_SEQ.match(text)
    if match:
        try:
            parsed = int(match.group(1))
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None

    return None


def extract_chapter_sequence_in_text(text: str | None) -> int | None:
    """Extract a chapter/episode sequence number embedded in free-form phase text.

    Matches Chinese ``第N章`` / ``第N集`` (Arabic or Chinese numerals), Korean
    ``제N장`` / ``제N화``, and multilingual chapter/episode headings anywhere in ``text``.
    """
    normalized = _normalize_digits(unicodedata.normalize("NFC", (text or "").strip()))
    if not normalized:
        return None

    cn_match = _RE_EMBEDDED_CN_CHAPTER.search(normalized)
    if cn_match:
        token = cn_match.group(1).strip()
        if token.isdigit():
            parsed = int(token)
            return parsed if parsed > 0 else None
        parsed = parse_chinese_number(token)
        return parsed if parsed and parsed > 0 else None

    en_match = _RE_EMBEDDED_EN_CHAPTER.search(normalized)
    if en_match:
        try:
            parsed = int(en_match.group(1))
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None

    ko_match = _RE_EMBEDDED_KO_CHAPTER.search(normalized)
    if ko_match:
        try:
            parsed = int(ko_match.group(1))
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None

    return None


def split_prefixed_chapter_title(raw_title: str, unit: str) -> tuple[str, int, str] | None:
    """识别导入拆章形如「{书名} - 第N章 …」的标题：返回 (书名前缀, 章/集号, 章号所在半段 heading)，不匹配返回 None。"""
    text = raw_title.replace("\x00", "").strip()
    if " - " not in text:
        return None
    parts = text.split(" - ")
    for idx in range(1, len(parts)):
        prefix = " - ".join(parts[:idx]).strip()
        heading = " - ".join(parts[idx:]).strip()
        if not prefix or not heading:
            continue
        seq = extract_sequence_number(heading, unit=unit)
        if seq is not None:
            return prefix, seq, heading
    return None


def prefixed_chapter_heading(raw_title: str, unit: str) -> tuple[int, str] | None:
    """识别导入拆章形如「{书名} - 第N章 …」的标题：返回 (标题里的章/集号, 章号所在半段 heading)，不匹配返回 None。"""
    parsed = split_prefixed_chapter_title(raw_title, unit)
    return (parsed[1], parsed[2]) if parsed is not None else None


def chapter_title_has_subtitle(raw_title: str, unit: str) -> bool:
    """判断传入的章节标题是否带有章名（而非仅传入空串或「第N章 / Chapter N」这类裸编号）。"""
    text = _normalize_digits(unicodedata.normalize("NFC", raw_title.replace("\x00", "").strip()))
    if not text:
        return False
    prefixed = prefixed_chapter_heading(text, unit)
    if prefixed is not None:
        text = prefixed[1]
    if extract_sequence_number(text, unit=unit) is None:
        return True
    for pattern in (_RE_CN_SEQ, _RE_ARABIC_SEQ, _RE_EN_CHAPTER, _RE_KO_SEQ):
        match = pattern.match(text)
        if match:
            remainder = text[match.end() :].lstrip(" \t\u3000:：·—-–")
            return bool(remainder)
    return True
