"""
Novel text decoding and chapter splitting shared by the upload API and the
ingestion worker.

The upload endpoint pre-checks a file with exactly the same functions the
Prefect worker later uses in stage0, so a file the API accepts is a file the
worker can decode and split into the same chapters.
"""
from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

UTF8_BOM = b"\xef\xbb\xbf"
UTF16_LE_BOM = b"\xff\xfe"
UTF16_BE_BOM = b"\xfe\xff"
ENCODING_DETECTION_SAMPLE_SIZE = 10_000
ENCODING_CONFIDENCE_THRESHOLD = 0.7

# Detector guesses that are never preferred over strict utf-8 / gb18030 for
# Chinese novels: they accept any byte sequence and would yield mojibake.
_PERMISSIVE_SINGLE_BYTE_ENCODINGS = {
    "ascii",
    "iso-8859-1",
    "latin-1",
    "windows-1252",
    "cp1252",
}
_ENCODING_ALIASES = {
    "utf8": "utf-8",
    "gbk": "gb18030",
    "gb2312": "gb18030",
    "gb-2312": "gb18030",
}

# Chapters shorter than this are merged into a neighbour instead of being
# sent to the LLM on their own (e.g. "请假条" or "上架感言" notes).
MIN_CHAPTER_LENGTH = 100
# Oversized chapters (e.g. books whose non-standard headings were missed or
# mega-chapters) are split into balanced sub-chapters in split_novel_text so
# downstream LLM prompts stay within budget. Free-trial truncation never
# sub-splits chapters (chapters over the trial limit are refused, never cut).
MAX_CHAPTER_CHARACTERS = 20_000
TARGET_SUBCHAPTER_CHARACTERS = 6_000
# Headingless short-story texts up to this length are accepted as a single
# piece ("全文") instead of failing with ERR_MATERIAL_NO_CHAPTERS. Longer
# headingless files (broken long-novel dumps) are still rejected.
SINGLE_PIECE_MAX_CHARACTERS = 30_000
SINGLE_PIECE_TITLE = "全文"
# A heading is a short line; longer lines are body text even if they start
# with "1、" or "第三章". Allow room for decorative prefixes/wrappers before
# normalization while still rejecting body paragraphs in O(1).
MAX_HEADING_LENGTH = 40
MAX_RAW_HEADING_LENGTH = 60
# Headings never end like a sentence.
_SENTENCE_ENDINGS = ("。", "，", ",", "；", ";")

# Matching outer decorative wrappers stripped iteratively from heading lines.
# Never include dialogue quotation marks (“”‘’"') or U+FEFF.
_DECORATIVE_WRAPPER_PAIRS: tuple[tuple[str, str], ...] = (
    ("**", "**"),
    ("__", "__"),
    ("【", "】"),
    ("《", "》"),
    ("「", "」"),
    ("『", "』"),
    ("[", "]"),
)
_BRACKET_PAIRS: dict[str, str] = {
    "【": "】",
    "《": "》",
    "「": "」",
    "『": "』",
    "[": "]",
}
# Leading decorative prefixes commonly emitted by Chinese TXT/e-book exporters
# and Markdown (§§§, ###, ☆、, ◆, ***, ---, etc.). Never strips U+FEFF or quotes.
_LEADING_DECORATIVE_RE = re.compile(
    r"^(?:§+|#+|[*☆★◆◇●○■□▲△▼▽▶▸※•·\-—_=~>]+(?:[、.．])?)\s*"
)
# Trailing decorative markers (e.g. ###, ***, §§§, ===, ---, " ☆", "§").
# Preserves single trailing characters like "~" or "#" when attached to a word
# (e.g. "喵~", "C#").
_TRAILING_DECORATIVE_RE = re.compile(
    r"(?:\s*[§#*☆★◆◇●○■□▲△▼▽▶▸※•·\-—_=~>]{2,}"
    r"|\s+[§#*☆★◆◇●○■□▲△▼▽▶▸※•·=]+"
    r"|\s*[§☆★◆◇●○■□▲△▼▽▶▸※•·]+)$"
)
# Optional "正文" volume-label prefix before a chapter/volume heading
# (e.g. "正文 第一章 标题", "正文 第12章").
_ZHENGWEN_PREFIX_RE = re.compile(r"^正文[\s:：、.．·\-—]+")
_SENTENCE_UNIT_RE = re.compile(r"[^。！？!?；;]*[。！？!?；;]|[^。！？!?；;]+$")

_NUM = r"[零〇一二两兩三四五六七八九十百千万萬0-9０-９]+"
_VOLUME_PREFIX = rf"(?:第{_NUM}[卷部集篇]|卷{_NUM})"

# 第X章 / 第X节 / 第X回 (optionally prefixed by 第X卷 on the same line, or
# wrapped in matching decorative brackets like 【第五章】标题 / 《第一章》标题).
# "第 1 章" with spaces is the same heading; "第一回合" is body text.
_CHINESE_CHAPTER_RE = re.compile(
    rf"^(?:{_VOLUME_PREFIX}[^第]{{0,20}}?\s*)?"
    rf"([【《「『\[])?第\s*({_NUM})\s*(?:[章节節话話場场巻]|回(?!合))([】》」』\]])?"
    r"\s*[:：、.．]?\s*(.*)$"
)
# A volume line without a chapter on it ("第一卷 风起云涌") separates
# chapters; it is not chapter content.
_VOLUME_ONLY_RE = re.compile(rf"^{_VOLUME_PREFIX}(?:\s*[:：·\-—]?\s*[^第。，,]{{0,30}})?$")
# Episode lines of a screenplay ("第1集 重逢", "第 1 集", "第一部 第3集：归来").
# They are volumes as long as the text has any other heading; see
# episode_headings. Unlike on a volume line the title must be set off from 集,
# so that "第三集团军" and "第1集完" stay body text. A line that names a second
# episode or a scene ("第1集-第3集") is not an episode heading. A title with a
# comma or full stop needs proof from the episodes around it, see
# _proven_episodes.
_PART_PREFIX = rf"(?:第{_NUM}[卷部篇]|卷{_NUM})"
_PART_ONLY_RE = re.compile(rf"^{_PART_PREFIX}(?:\s*[:：·\-—]?\s*[^第。，,]{{0,30}})?$")
_EPISODE_RE = re.compile(
    rf"^(?:{_PART_PREFIX}[^第]{{0,20}}?\s*)?第\s*({_NUM})\s*集"
    rf"(?=$|[\s:：、.．·\-—（(【《「『\[])(?!.*第\s*{_NUM}\s*[集场場])"
    r"[\s:：、.．·\-—]*(.{0,30})$"
)

_ENGLISH_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20,
}
_ROMAN_RE = r"[ivxlcdm]+"
_MULTILINGUAL_CHAPTER_HEADING_ALT = (
    r"chapter|episode|bab|bagian|cap[íi]tulo|epis[óo]dio|capitolo|kapitel"
    r"|chương|chuong|t[ậa]p|глава|эпизод|серия|chapitre|[ée]pisode|rozdzia[łl]"
    r"|الفصل|فصل|الحلقة|حلقة|অধ্যায়|পর্ব|باب|قسط"
)
_ENGLISH_CHAPTER_RE = re.compile(
    rf"^(?:{_MULTILINGUAL_CHAPTER_HEADING_ALT})\s+([\d٠-٩۰-۹০-৯]{{1,4}}|{_ROMAN_RE}|{'|'.join(_ENGLISH_NUMBER_WORDS)})\b"
    r"\s*[:：.\-—]?\s*(.*)$",
    re.IGNORECASE,
)
_KOREAN_CHAPTER_RE = re.compile(r"^제?\s*(\d{1,4})\s*[장화회]\s*[:：.\-—]?\s*(.*)$")
# "12. 标题" / "12、标题". The title must not start with a digit so that
# "3.5亿年前" or "2023.10.01 晴" stay body text.
_NUMBERED_RE = re.compile(r"^(\d{1,4})[.、．]\s*([^\d.．].*)?$")
# Chinese numeral section headings used in short stories ("一、", "二、真相", "十二、终局").
_CN_NUMBERED_RE = re.compile(
    r"^((?:[一二三四五六七八九]百(?:零[一二三四五六七八九]|[一二三四五六七八九]十[一二三四五六七八九]?)?"
    r"|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九]))[、.．]\s*(.*)$"
)
# Bare numeric section lines ("1", "01", "2") — only activated when the text
# has no standard headings and contains a sequential numeric run.
_BARE_NUMERIC_RE = re.compile(r"^([0-9]{1,3})$")
# Commercial short-story POV switch headers ("【男主视角】", "【陆沉视角（番外）】").
_POV_HEADER_RE = re.compile(
    r"^【[^】]{1,20}视角(?:[（(][^）)】]{1,16}[）)])?】$"
)

_PROLOGUE_WORDS = ("楔子", "序章", "序言", "序幕", "引子", "引言", "前言", "序")
_EPILOGUE_WORDS = ("尾声", "尾聲", "后记", "後記", "终章", "終章", "番外")
_SPECIAL_RE = re.compile(
    r"^(" + "|".join(_PROLOGUE_WORDS + _EPILOGUE_WORDS) + r")"
    r"(?:$|(?=[\s:：·\-—篇零一二三四五六七八九十0-9]))\s*[:：·\-—]?\s*(.*)$"
)

_FULLWIDTH_DIGITS = str.maketrans(
    "０１２３４５６７８９٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸৯০১২৩৪৫৬৭৮৯",
    "0123456789012345678901234567890123456789",
)
_TRADITIONAL_NUMERALS = str.maketrans({"兩": "两", "萬": "万"})


class NovelDecodeError(ValueError):
    """Raised when uploaded bytes are not text in a supported encoding."""


@dataclass(frozen=True)
class NovelTextAnalysis:
    """Result of decoding and splitting an uploaded novel."""

    encoding: str
    char_count: int
    chapter_count: int


def decode_novel_bytes(data: bytes) -> tuple[str, str]:
    """
    Decode novel bytes strictly and return ``(text, encoding)``.

    Order: BOM, a confident non-latin detector guess, utf-8, gb18030. Nothing
    is decoded with ``errors="ignore"``; undecodable input raises
    :class:`NovelDecodeError`.
    """
    if not data:
        return "", "utf-8"
    if data.startswith(UTF8_BOM):
        return data.decode("utf-8-sig"), "utf-8-sig"
    if data.startswith(UTF16_LE_BOM) or data.startswith(UTF16_BE_BOM):
        try:
            return data.decode("utf-16"), "utf-16"
        except UnicodeDecodeError as exc:
            raise NovelDecodeError("invalid utf-16 content") from exc

    import chardet

    candidates: list[str] = []
    detected = chardet.detect(data[:ENCODING_DETECTION_SAMPLE_SIZE])
    detected_encoding = detected.get("encoding")
    detected_confidence = float(detected.get("confidence") or 0.0)
    if (
        isinstance(detected_encoding, str)
        and detected_encoding
        and detected_confidence >= ENCODING_CONFIDENCE_THRESHOLD
    ):
        normalized = detected_encoding.lower().replace("_", "-")
        normalized = _ENCODING_ALIASES.get(normalized, normalized)
        if normalized not in _PERMISSIVE_SINGLE_BYTE_ENCODINGS:
            candidates.append(normalized)
    candidates.extend(["utf-8", "gb18030"])

    seen: set[str] = set()
    for encoding in candidates:
        if encoding in seen:
            continue
        seen.add(encoding)
        try:
            return data.decode(encoding), encoding
        except (UnicodeDecodeError, LookupError):
            continue

    raise NovelDecodeError("unsupported text encoding")


def chinese_num_to_int(token: str) -> int | None:
    """Convert a Chinese or Arabic numeral to int; None when unparsable."""
    normalized = (token or "").strip().translate(_FULLWIDTH_DIGITS)
    normalized = normalized.translate(_TRADITIONAL_NUMERALS)
    if not normalized:
        return None
    if normalized.isdigit():
        return int(normalized)
    import cn2an

    try:
        return int(cn2an.cn2an(normalized, "smart"))
    except Exception:
        return None


def _roman_to_int(token: str) -> int | None:
    values = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    total = 0
    previous = 0
    for char in reversed(token.lower()):
        value = values.get(char)
        if value is None:
            return None
        if value < previous:
            total -= value
        else:
            total += value
            previous = value
    return total or None


def _english_number(token: str) -> int | None:
    lowered = token.lower()
    if lowered.isdigit():
        return int(lowered)
    if lowered in _ENGLISH_NUMBER_WORDS:
        return _ENGLISH_NUMBER_WORDS[lowered]
    return _roman_to_int(lowered)


@dataclass(frozen=True)
class _Heading:
    number: int | None  # None: continue the sequence
    title: str
    prologue: bool = False


def normalize_heading_line(line: str) -> str:
    """Strip decorative prefixes, outer wrappers, and trailing markers from a stripped line."""
    current = line
    while current:
        before = current
        for open_tok, close_tok in _DECORATIVE_WRAPPER_PAIRS:
            if (
                current.startswith(open_tok)
                and current.endswith(close_tok)
                and len(current) > len(open_tok) + len(close_tok)
            ):
                inner = current[len(open_tok) : -len(close_tok)]
                if close_tok not in inner:
                    current = inner.strip()
                    break
        if current != before:
            continue

        stripped = _LEADING_DECORATIVE_RE.sub("", current, count=1).strip()
        if stripped != current:
            current = stripped
            continue

        stripped = _TRAILING_DECORATIVE_RE.sub("", current, count=1).strip()
        if stripped != current:
            current = stripped
            continue

        stripped = _ZHENGWEN_PREFIX_RE.sub("", current, count=1).strip()
        if stripped != current:
            current = stripped
            continue

        break
    return current


def _heading_candidate(line: str) -> str | None:
    """Return normalized heading candidate for ``line`` (already stripped), or None."""
    if not line or len(line) > MAX_RAW_HEADING_LENGTH or line.endswith(_SENTENCE_ENDINGS):
        return None
    normalized = normalize_heading_line(line)
    if (
        not normalized
        or len(normalized) > MAX_HEADING_LENGTH
        or normalized.endswith(_SENTENCE_ENDINGS)
    ):
        return None
    return normalized


def _parse_heading(line: str) -> _Heading | None:
    """Return the heading on ``line`` (already stripped), or None for body text."""
    if _POV_HEADER_RE.match(line):
        return _Heading(None, line.strip("【】"))

    candidate = _heading_candidate(line)
    if candidate is None:
        return None

    match = _CHINESE_CHAPTER_RE.match(candidate)
    if match:
        open_br, num_token, close_br, title = match.groups()
        if (open_br is None and close_br is None) or (
            open_br is not None and _BRACKET_PAIRS.get(open_br) == close_br
        ):
            return _Heading(chinese_num_to_int(num_token), title.strip())

    match = _ENGLISH_CHAPTER_RE.match(candidate)
    if match:
        return _Heading(_english_number(match.group(1).translate(_FULLWIDTH_DIGITS)), match.group(2).strip())

    match = _KOREAN_CHAPTER_RE.match(candidate)
    if match:
        return _Heading(int(match.group(1)), match.group(2).strip())

    match = _NUMBERED_RE.match(candidate)
    if match:
        return _Heading(int(match.group(1)), (match.group(2) or "").strip())

    match = _CN_NUMBERED_RE.match(candidate)
    if match:
        number = chinese_num_to_int(match.group(1))
        if number is not None:
            return _Heading(number, (match.group(2) or "").strip())

    match = _SPECIAL_RE.match(candidate)
    if match:
        keyword = match.group(1)
        title = candidate if match.group(2) else keyword
        return _Heading(None, title, prologue=keyword in _PROLOGUE_WORDS)

    return None


def _is_sequential_numeric(numbers: list[int]) -> bool:
    """True when bare numeric lines form a sequential section series (e.g. 1, 2, 3)."""
    if len(numbers) < 2:
        return False
    if len(numbers) == 2:
        return numbers[0] <= 2 and numbers[1] == numbers[0] + 1
    if numbers[0] > 2:
        return False
    prev = numbers[0]
    hits = 0
    for num in numbers[1:]:
        if num == prev + 1:
            hits += 1
            prev = num
        elif prev < num <= prev + 2:
            prev = num
    return hits >= max(2, int((len(numbers) - 1) * 0.6))


def _bare_number(line: str) -> int | None:
    match = _BARE_NUMERIC_RE.match(_heading_candidate(line) or "")
    return int(match.group(1)) if match else None


def _bare_numeric_headings(lines: list[str]) -> dict[int, tuple[int, str]]:
    """Section lines of short stories that use bare numbers only (1 / 01 / 2)."""
    numbers = {
        index: number
        for index, line in enumerate(lines)
        if (number := _bare_number(line.strip())) is not None
    }
    if not _is_sequential_numeric(list(numbers.values())):
        return {}
    return {index: (number, f"第{number}节") for index, number in numbers.items()}


@dataclass
class _EpisodeLine:
    """A "第N集" line; ``proven`` ones are episode lines, the others may be sentences."""

    index: int
    token: str
    number: int | None
    title: str
    proven: bool
    has_text: bool = False

    @property
    def key(self) -> int | str:
        """The episode named, however its number is written (1 / 01 / １ / 一)."""
        return self.token if self.number is None else self.number


def _episode_line(index: int, line: str) -> _EpisodeLine | None:
    if "集" not in line or len(line) > MAX_RAW_HEADING_LENGTH:
        return None
    normalized = normalize_heading_line(line)
    match = _EPISODE_RE.match(normalized) if len(normalized) <= MAX_HEADING_LENGTH else None
    if match is None:
        return None
    token, title = match.group(1), match.group(2).strip()
    proven = _heading_candidate(line) is not None and not any(mark in title for mark in "。，,")
    return _EpisodeLine(index, token, chinese_num_to_int(token), title, proven)


def _proven_episodes(episodes: list[_EpisodeLine]) -> list[_EpisodeLine]:
    """
    Drop the lines with a comma or full stop that may just as well be sentences.

    Such a line is an episode when, together with others like it, it supplies
    exactly the numbers missing between two episodes (or before the first one,
    also after a table of contents). Nothing follows the last episode, so there
    the next number is not enough: the text must also have another proven title
    of this kind, or name the same episode with the same title earlier.
    """
    if not any(episode.proven for episode in episodes):
        return []
    previous: int | None = 0
    in_list = False  # The previous proven line has no text of its own.
    unproven: list[_EpisodeLine] = []
    filled = False
    for episode in episodes:
        if not episode.proven:
            unproven.append(episode)
            continue
        number = episode.number
        if number is not None and previous is not None and (number != previous or in_list):
            first = previous + 1 if number > previous else 1
            # "第2集 完" with no text of its own may close the episode it names.
            for last in (number - 1,) if episode.has_text else (number, number - 1):
                gap = [line for line in unproven if line.number is not None and first <= line.number <= last]
                if gap and _count_up([line.number for line in gap], first) and len(gap) == last - first + 1:
                    for line in gap:
                        line.proven = filled = True
                    break
        previous, in_list = number, not episode.has_text
        unproven = []

    if unproven and previous is not None and _count_up([line.number for line in unproven], previous + 1):
        named = {(line.key, line.title) for line in episodes[: -len(unproven)]}
        if filled or any((line.key, line.title) in named for line in unproven):
            for line in unproven:
                line.proven = True

    kept: list[_EpisodeLine] = []
    for episode in episodes:
        if episode.proven:
            kept.append(episode)
        elif kept:
            kept[-1].has_text = True
    return kept


def _count_up(numbers: list[int | None], first: int) -> bool:
    return numbers == list(range(first, first + len(numbers)))


def episode_headings(lines: list[str]) -> dict[int, tuple[int, str]]:
    """
    Episode lines of screenplays that have no other heading.

    An episode starts at a line with text under it. Episode lines that follow
    each other directly (a table of contents, "第1集 完" before the next episode)
    start nothing and stay in the text. Neither does the last line of such a list
    when other text follows it and the next episode is one the list already named.
    """
    episodes: list[_EpisodeLine] = []
    for index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line:
            continue
        episode = _episode_line(index, line)
        if episode:
            episodes.append(episode)
        elif episodes and not _is_part_line(line):
            episodes[-1].has_text = True
    episodes = _proven_episodes(episodes)

    starts: list[_EpisodeLine] = []
    listed: list[int | str] = []
    for position, episode in enumerate(episodes):
        if not episode.has_text:
            listed.append(episode.key)
            continue
        following = episodes[position + 1].key if position + 1 < len(episodes) else None
        if episode.key in listed or following not in listed:
            starts.append(episode)
        listed = []
    return _numbered_episodes(starts)


def _numbered_episodes(episodes: Iterable[_EpisodeLine]) -> dict[int, tuple[int, str]]:
    headings: dict[int, tuple[int, str]] = {}
    last_number = 0
    for episode in episodes:
        number = last_number + 1 if episode.number is None else episode.number
        last_number = max(last_number, number)
        headings[episode.index] = (number, episode.title or f"第{number}集")
    return headings


def _is_part_line(line: str) -> bool:
    return bool(_PART_ONLY_RE.match(_heading_candidate(line) or ""))


def _recorded_headings(lines: list[str], heading_lines: Collection[int]) -> dict[int, tuple[int, str]]:
    """The headings on the given lines; empty when a line is not in this text or holds none."""
    if any(type(index) is not int or not 0 <= index < len(lines) for index in heading_lines):
        return {}
    numbers = {index: _bare_number(lines[index].strip()) for index in heading_lines}
    if None not in numbers.values():
        return {index: (number, f"第{number}节") for index, number in numbers.items() if number is not None}
    episodes = [_episode_line(index, lines[index].strip()) for index in heading_lines]
    if None in episodes:
        return {}
    return _numbered_episodes(episode for episode in episodes if episode)


def _fallback_headings(
    lines: list[str], heading_lines: Collection[int]
) -> Iterator[dict[int, tuple[int, str]]]:
    """What may divide a text without ordinary headings, best first."""
    yield _recorded_headings(lines, heading_lines)
    yield _bare_numeric_headings(lines)
    yield episode_headings(lines)


def _split_at_headings(
    lines: list[str],
    headings: dict[int, tuple[int, str]],
    min_chapter_length: int,
) -> list[dict[str, Any]]:
    """Split at the given ``{line index: (number, title)}``; between episodes, leave out part lines."""
    by_episode = any(_bare_number(lines[index].strip()) is None for index in headings)
    preamble: list[str] = []
    raw_chapters: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line:
            target = current["lines"] if current else preamble
            if target:
                target.append("")
            continue
        if index in headings:
            number, title = headings[index]
            current = {
                "chapter_number": number,
                "title": title,
                "original_title_line": line,
                "lines": [],
                "start_line": index,
            }
            raw_chapters.append(current)
            continue
        if by_episode and _is_part_line(line):
            continue
        (current["lines"] if current else preamble).append(line)

    return _finalize_raw_chapters(raw_chapters, preamble, min_chapter_length)


def _finalize_raw_chapters(
    raw_chapters: list[dict[str, Any]],
    preamble: list[str],
    min_chapter_length: int,
) -> list[dict[str, Any]]:
    preamble_text = "\n".join(preamble).strip()
    if preamble_text:
        raw_chapters.insert(
            0,
            {
                "chapter_number": 0,
                "title": "序章",
                "original_title_line": "",
                "lines": [preamble_text],
                "start_line": 0,
            },
        )

    chapters: list[dict[str, Any]] = []
    carry = ""
    carry_start: int | None = None
    for raw in raw_chapters:
        content = "\n".join(raw["lines"]).strip()
        start_line = raw["start_line"] if carry_start is None else carry_start
        if carry:
            content = f"{carry}\n\n{content}".strip()
            carry = ""
            carry_start = None
        if len(content) < min_chapter_length:
            fragment = "\n".join(
                part for part in (raw["original_title_line"], content) if part
            )
            if chapters:
                chapters[-1]["content"] = f"{chapters[-1]['content']}\n\n{fragment}".strip()
            else:
                carry = fragment
                carry_start = start_line
            continue
        chapters.append(
            {
                "chapter_number": raw["chapter_number"],
                "title": raw["title"],
                "original_title_line": raw["original_title_line"],
                "content": content,
                "start_line": start_line,
            }
        )

    return chapters


def extract_chapter_number(title_line: str) -> tuple[int, str]:
    """
    Return ``(chapter_number, title)`` for a heading line, ``(0, line)`` otherwise.

    Kept for callers that only need the number; headings without a number
    (楔子、尾声) report 0 here, the splitter numbers them by position.
    """
    stripped = (title_line or "").strip()
    heading = _parse_heading(stripped)
    if heading is None or heading.number is None:
        return 0, stripped
    return heading.number, heading.title


def _split_lines(
    lines: list[str],
    min_chapter_length: int,
    heading_lines: Collection[int] = (),
) -> tuple[list[dict[str, Any]], list[int]]:
    """
    Split normalized lines into chapters; each chapter also records
    ``start_line``, the index of the line where it begins in ``lines``.

    Bare numbers and episode lines are headings only because of the text around
    them. The second value lists the lines chosen that way (else it is empty);
    pass it as ``heading_lines`` to split a part of the same text alike.
    """
    preamble: list[str] = []
    raw_chapters: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    last_number = 0

    for index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line:
            target = current["lines"] if current else preamble
            if target:
                target.append("")
            continue

        candidate = _heading_candidate(line)
        if candidate is not None and _VOLUME_ONLY_RE.match(candidate):
            continue

        heading = _parse_heading(line)
        if heading is None:
            (current["lines"] if current else preamble).append(line)
            continue

        if heading.prologue and not raw_chapters and current is None:
            number = 0
        elif heading.number is not None:
            number = heading.number
        else:
            number = last_number + 1
        last_number = max(last_number, number)

        current = {
            "chapter_number": number,
            "title": heading.title or f"第{number}章",
            "original_title_line": line,
            "lines": [],
            "start_line": index,
        }
        raw_chapters.append(current)

    if not raw_chapters:
        for headings in _fallback_headings(lines, heading_lines):
            chapters = _split_at_headings(lines, headings, min_chapter_length) if headings else []
            if chapters:
                return chapters, list(headings)
        whole_text = "\n".join(preamble).strip()
        if min_chapter_length <= len(whole_text) <= SINGLE_PIECE_MAX_CHARACTERS:
            return [
                {
                    "chapter_number": 1,
                    "title": SINGLE_PIECE_TITLE,
                    "original_title_line": "",
                    "content": whole_text,
                    "start_line": 0,
                }
            ], []
        return [], []

    return _finalize_raw_chapters(raw_chapters, preamble, min_chapter_length), []


def _normalized_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _hard_split_text(text: str, chunk_size: int) -> list[str]:
    return [text[i : i + chunk_size] for i in range(0, len(text), chunk_size)]


def _pack_segments(
    units: list[str],
    *,
    joiner: str,
    max_characters: int,
    target_characters: int,
    min_segment_length: int = MIN_CHAPTER_LENGTH,
) -> list[str]:
    """Pack atomic units into balanced non-empty segments each <= ``max_characters``."""
    non_empty = [u for u in units if u] if not joiner else units
    if not non_empty:
        return []

    joiner_len = len(joiner)
    unit_lengths = [len(u) for u in non_empty]
    total_len = sum(unit_lengths) + joiner_len * max(0, len(non_empty) - 1)
    if total_len <= max_characters:
        joined = joiner.join(non_empty).strip()
        return [joined] if joined else []

    remaining_parts = max(2, math.ceil(total_len / target_characters))
    remaining_chars = total_len

    segments: list[str] = []
    current: list[str] = []
    current_len = 0
    seg_target = remaining_chars / remaining_parts

    for idx, unit in enumerate(non_empty):
        unit_len = unit_lengths[idx]
        step_chars = unit_len + (joiner_len if idx < len(non_empty) - 1 else 0)

        if not current:
            if not unit.strip():
                remaining_chars -= step_chars
                continue
            seg_target = remaining_chars / remaining_parts
            current.append(unit)
            current_len = unit_len
            remaining_chars -= step_chars
            continue

        candidate_len = current_len + joiner_len + unit_len
        should_flush = candidate_len > max_characters or (
            remaining_parts > 1
            and current_len >= min_segment_length
            and candidate_len > seg_target
            and (candidate_len - seg_target) > (seg_target - current_len)
        )
        if should_flush:
            segment = joiner.join(current).strip()
            if segment:
                segments.append(segment)
                remaining_parts = max(1, remaining_parts - 1)
            if unit.strip():
                seg_target = remaining_chars / remaining_parts
                current = [unit]
                current_len = unit_len
            else:
                current = []
                current_len = 0
            remaining_chars -= step_chars
            continue

        current.append(unit)
        current_len = candidate_len
        remaining_chars -= step_chars

    if current:
        segment = joiner.join(current).strip()
        if segment:
            segments.append(segment)

    if (
        len(segments) >= 2
        and len(segments[-1]) < min_segment_length
        and len(segments[-2]) + joiner_len + len(segments[-1]) <= max_characters
    ):
        tail = segments.pop()
        segments[-1] = f"{segments[-1]}{joiner}{tail}".strip()

    return segments


def _split_oversized_line(
    line: str,
    *,
    max_characters: int,
    target_characters: int,
) -> list[str]:
    """Split a single line longer than ``max_characters`` at sentence boundaries, then hard chunks."""
    part_count = max(2, math.ceil(len(line) / target_characters))
    hard_chunk = min(max_characters, max(1, math.ceil(len(line) / part_count)))

    units: list[str] = []
    for sentence in _SENTENCE_UNIT_RE.findall(line):
        if len(sentence) <= max_characters:
            units.append(sentence)
        else:
            units.extend(_hard_split_text(sentence, hard_chunk))
    return _pack_segments(
        units,
        joiner="",
        max_characters=max_characters,
        target_characters=target_characters,
    )


def _split_oversized_content(
    content: str,
    *,
    max_characters: int,
    target_characters: int,
) -> list[str]:
    if len(content) <= max_characters:
        return [content]

    units: list[str] = []
    for line in content.split("\n"):
        if len(line) <= max_characters:
            units.append(line)
        else:
            units.extend(
                _split_oversized_line(
                    line,
                    max_characters=max_characters,
                    target_characters=target_characters,
                )
            )
    segments = _pack_segments(
        units,
        joiner="\n",
        max_characters=max_characters,
        target_characters=target_characters,
    )
    return segments or [content]


def _split_oversized_chapters(
    chapters: list[dict[str, Any]],
    *,
    max_characters: int,
    target_characters: int,
) -> list[dict[str, Any]]:
    if not any(len(ch["content"]) > max_characters for ch in chapters):
        return chapters

    result: list[dict[str, Any]] = []
    prev_number: int | None = None
    for chapter in chapters:
        segments = _split_oversized_content(
            chapter["content"],
            max_characters=max_characters,
            target_characters=target_characters,
        )
        base_number = chapter["chapter_number"]
        if len(segments) == 1:
            number = base_number if prev_number is None else max(base_number, prev_number + 1)
            prev_number = number
            result.append({**chapter, "chapter_number": number})
            continue

        total_parts = len(segments)
        base_title = chapter["title"]
        for part_idx, segment in enumerate(segments, start=1):
            candidate_number = base_number + part_idx - 1
            number = (
                candidate_number
                if prev_number is None
                else max(candidate_number, prev_number + 1)
            )
            prev_number = number
            result.append(
                {
                    "chapter_number": number,
                    "title": f"{base_title}（{part_idx}/{total_parts}）",
                    "original_title_line": chapter["original_title_line"],
                    "content": segment,
                }
            )
    return result


def split_novel_text(
    text: str,
    min_chapter_length: int = MIN_CHAPTER_LENGTH,
    *,
    max_chapter_characters: int = MAX_CHAPTER_CHARACTERS,
    target_subchapter_characters: int = TARGET_SUBCHAPTER_CHARACTERS,
    heading_lines: Collection[int] = (),
) -> list[dict[str, Any]]:
    """
    Split novel text into chapters.

    - Recognises 第X章/节/回 (also after 第X卷 on the same line, or in matching
      brackets/decorative wrappers/prefixes), Chapter N, "N. 标题", and
      楔子/序章/尾声/番外 style headings.
    - Volume-only lines are separators, not content. Episode lines (第X集) are
      volumes too, unless the text has no other heading: then each episode is a
      chapter.
    - Text before the first heading becomes a prologue chapter when it is long
      enough; a text without any heading becomes a single chapter (``全文``) when
      its length is within ``[min_chapter_length, SINGLE_PIECE_MAX_CHARACTERS]``
      and otherwise yields no chapters.
    - Chapters shorter than ``min_chapter_length`` are merged into the previous
      chapter (or the next one when they come first) instead of being dropped.
    - Chapters longer than ``max_chapter_characters`` are split into balanced
      segments targeting ``target_subchapter_characters`` with strictly
      monotonic ``chapter_number``s.
    - ``heading_lines`` are those of the :class:`NovelTruncation` that ``text``
      comes from; a text cut from a longer one may not show them by itself.
    """
    chapters, _ = _split_lines(_normalized_lines(text), min_chapter_length, heading_lines)
    for chapter in chapters:
        chapter.pop("start_line", None)
    return _split_oversized_chapters(
        chapters,
        max_characters=max_chapter_characters,
        target_characters=target_subchapter_characters,
    )


def front_matter_entries(chapters: list[dict[str, Any]]) -> int:
    """
    How many leading entries of a split hold only the text before the first heading.

    Such an entry (title, author, blurb) has no heading line of its own. It stays
    in the split but is not a chapter, so a chapter limit does not count it. A
    book without any headed entry is one piece, which does count.
    """
    for index, chapter in enumerate(chapters):
        if chapter.get("original_title_line"):
            return index
    return 0


@dataclass(frozen=True)
class NovelTruncation:
    """
    The first chapters of a novel, cut at a chapter-heading boundary.

    Both counts leave out untitled front matter (``front_matter_entries``),
    which ``text`` still holds. ``heading_lines`` are the lines of ``text`` that
    are headings only by the structure of the whole novel (bare numbers, episode
    lines); empty when the novel has ordinary chapter headings.
    """

    text: str
    total_chapters: int
    kept_chapters: int
    heading_lines: tuple[int, ...] = ()

    @property
    def truncated(self) -> bool:
        return self.kept_chapters < self.total_chapters


def truncate_novel_text(
    text: str,
    max_chapters: int,
    min_chapter_length: int = MIN_CHAPTER_LENGTH,
) -> NovelTruncation:
    """
    Keep only the first ``max_chapters`` chapters of ``text``.

    Front matter before the first heading is kept and does not use up a chapter.
    The cut is made on the line where chapter ``max_chapters + 1`` begins, so
    ``split_novel_text`` on the result and its ``heading_lines`` yields exactly
    the same first chapters as on the whole text (short chapters merged into
    chapter N stay with it).
    Line endings are normalized to ``\\n``, so ``len(text)`` of the result is
    the number of characters that are stored and processed.
    """
    if max_chapters < 1:
        raise ValueError("max_chapters must be positive")
    lines = _normalized_lines(text)
    chapters, heading_lines = _split_lines(lines, min_chapter_length)
    front_matter = front_matter_entries(chapters)
    total = len(chapters) - front_matter
    cut_line = chapters[front_matter + max_chapters]["start_line"] if total > max_chapters else len(lines)
    kept_text = "\n".join(lines[:cut_line]).rstrip()
    return NovelTruncation(
        text=kept_text,
        total_chapters=total,
        kept_chapters=min(total, max_chapters),
        heading_lines=tuple(index for index in heading_lines if index < cut_line),
    )


def analyze_novel_bytes(data: bytes) -> NovelTextAnalysis:
    """Decode and split uploaded bytes exactly like the ingestion worker does."""
    text, encoding = decode_novel_bytes(data)
    chapters = split_novel_text(text)
    return NovelTextAnalysis(
        encoding=encoding,
        char_count=len(text),
        chapter_count=len(chapters),
    )


__all__ = [
    "MAX_CHAPTER_CHARACTERS",
    "MIN_CHAPTER_LENGTH",
    "SINGLE_PIECE_MAX_CHARACTERS",
    "SINGLE_PIECE_TITLE",
    "TARGET_SUBCHAPTER_CHARACTERS",
    "NovelDecodeError",
    "NovelTextAnalysis",
    "NovelTruncation",
    "analyze_novel_bytes",
    "chinese_num_to_int",
    "decode_novel_bytes",
    "extract_chapter_number",
    "front_matter_entries",
    "split_novel_text",
    "truncate_novel_text",
]
