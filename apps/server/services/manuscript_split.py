"""Chapter headings of a manuscript or reference text the author uploads.

The author's text is kept whole: a line that does not become a title stays in the text, in its
place. Material analysis has its own splitter (``services.material.novel_text``), which merges
short chapters and cuts long ones; the two share how a decorated line is read.
"""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from services.material.novel_text import (
    chinese_num_to_int,
    episode_headings,
    normalize_heading_line,
)
from utils.title_sequence import extract_sequence_number

_NUM = r"[零〇一二两兩三四五六七八九十百千万萬0-9０-９]+"
_VOLUME = rf"(?:第\s*{_NUM}\s*[卷巻部篇]|[卷巻]\s*{_NUM})"
# What sets a title off from its number: "第1章 开端", "第1章：开端", "第1章（上）".
_SET_OFF = r"[\s:：、.．·\-—（(【《「『\[]"
_CLOSING = {"【": "】", "《": "》", "「": "」", "『": "』", "[": "]"}

_UNIT_RE = re.compile(
    rf"^(?P<volume>{_VOLUME}[^第]{{0,20}}?)?\s*(?P<open>[【《「『\[])?"
    rf"(?P<label>第\s*(?P<number>{_NUM})\s*(?P<unit>[章回话話集节節场場]))"
    r"(?P<close>[】》」』\]])?(?P<title>.*)$"
)
_CHAPTER_WORD_RE = re.compile(
    r"^(?:chapter|bab|bagian|cap[íi]tulo|capitolo|kapitel|chương|chuong|глава|chapitre|rozdzia[łl])"
    r"\s+(?P<number>\d+)\b(?P<title>.*)$",
    re.IGNORECASE,
)
_KOREAN_RE = re.compile(
    rf"^(?:제\s*(?P<number>\d{{1,4}})\s*[장화회]|(?P<bare>\d{{1,4}})\s*[장화회](?=$|{_SET_OFF}))(?P<title>.*)$"
)
# The title must not start with a digit: "3.5亿年前" and "2023.10.01 晴" are text.
_NUMBERED_RE = re.compile(r"^(?P<number>\d{1,4})[.、．]\s*[^\d\s.．].*$")
_SPECIAL_RE = re.compile(
    r"^(?:楔子|序章|序言|序幕|引子|引言|前言|序|尾声|尾聲|后记|後記|终章|終章|番外"
    r"|prologue|epilogue|prólogo|prologo|epílogo|epilogo|プロローグ|エピローグ|프롤로그|에필로그)"
    rf"(?:$|(?={_SET_OFF}|[篇零一二三四五六七八九十0-9]))",
    re.IGNORECASE,
)
# "第一卷 完" closes the volume it names: it stays with the chapter before it.
_VOLUME_RE = re.compile(rf"^{_VOLUME}(?!\s*[（(]?(?:全?[完终終]|完结|完結|结束|結束)[）)]?$)(?:$|{_SET_OFF}[^。，,]*$)")

_MAX_HEADING_CHARS = 100
# Without anything setting the title off, only a short line that does not end like a sentence is a heading.
_MAX_PLAIN_HEADING_CHARS = 40
_SENTENCE_ENDINGS = ("。", "，", ",", "；", ";")

# Best first: a text is divided by the first kind of heading it has at least twice. The kinds after
# it ("第一节", or a "1. …" list inside a chapter) stay in the text.
_KINDS = ("章", "回", "话", "集", "节", "场", "numbered", "volume")
_UNIT_KIND = {"話": "话", "節": "节", "場": "场"}


@dataclass(frozen=True)
class ChapterHeading:
    kind: str
    label: str  # As the title shows it: without decoration, and without a volume on the same line.
    number: int | None = None
    number_text: str = ""  # How ``label`` writes the number.
    volume: str = ""  # "第一卷 风起" of "第一卷 风起 第3章 开端"
    certain: bool = True

    @property
    def chapter_number(self) -> int | None:
        return self.number if self.kind == "章" else None

    @property
    def key(self) -> tuple[str, int | str]:
        return self.kind, self.label if self.number is None else self.number

    def renumbered(self, number: int) -> "ChapterHeading":
        """The same heading with another number, written the way the author writes numbers."""
        if number == self.number or not self.number_text:
            return self
        if self.number_text.isdecimal():
            padded = len(self.number_text) if self.number_text[0] in "0０" else 0
            text = str(number).zfill(padded)
        else:
            import cn2an

            text = cn2an.an2cn(number)
        return replace(self, label=self.label.replace(self.number_text, text, 1), number=number, number_text=text)


@dataclass(frozen=True)
class ManuscriptSection:
    """One piece of the text, in its order."""

    heading: ChapterHeading | None  # None for text before the first heading.
    text: str  # Without the heading line. A volume line above the heading leads it.
    raw: str  # The lines as they were, heading included.


def _is_short_title(text: str) -> bool:
    return len(text) <= _MAX_PLAIN_HEADING_CHARS and not text.endswith(_SENTENCE_ENDINGS)


def _read_heading(line: str) -> ChapterHeading | None:
    """The heading a stripped line may be. Whether it divides the text depends on the other headings."""
    if not line or len(line) > _MAX_HEADING_CHARS:
        return None
    text = normalize_heading_line(line)
    match = _UNIT_RE.match(text)
    if match and not (match["unit"] == "回" and match["title"].startswith("合")):
        closed, title = match["close"], match["title"]
        if closed == _CLOSING.get(match["open"] or ""):
            return ChapterHeading(
                _UNIT_KIND.get(match["unit"], match["unit"]),
                f"{match['label']} {title.strip()}".strip() if closed else match["label"] + title,
                chinese_num_to_int(match["number"]),
                match["number"],
                volume=(match["volume"] or "").strip(),
                certain=bool(closed or not title or re.match(_SET_OFF, title)) or _is_short_title(text),
            )
    match = _CHAPTER_WORD_RE.match(text) or _KOREAN_RE.match(text)
    if match:
        number = match["number"] or match["bare"]
        return ChapterHeading("章", text, int(number), number)
    if _VOLUME_RE.match(text):
        return ChapterHeading("volume", text, extract_sequence_number(text))
    if not _is_short_title(text):
        return None
    if _SPECIAL_RE.match(text):
        return ChapterHeading("special", text)
    match = _NUMBERED_RE.match(text)
    return ChapterHeading("numbered", text, int(match["number"]), match["number"]) if match else None


def _choose_headings(lines: list[str], read: dict[int, ChapterHeading]) -> dict[int, ChapterHeading]:
    """The lines that start a chapter; empty when fewer than two do."""
    by_kind: dict[str, dict[int, ChapterHeading]] = {kind: {} for kind in _KINDS}
    specials: dict[int, ChapterHeading] = {}
    last_number: dict[str, int] = {}
    for index, heading in read.items():
        if heading.kind == "special":
            specials[index] = heading
        elif heading.certain or (
            heading.number == last_number.get(heading.kind, 0) + 1
            and len(heading.label) <= _MAX_PLAIN_HEADING_CHARS
            and not re.search("[，,；;]", heading.label)
        ):
            # "第12章他来了。" may be a sentence; it is a heading where that number is due.
            by_kind[heading.kind][index] = heading
            last_number[heading.kind] = heading.number or last_number.get(heading.kind, 0)

    for minimum in (2, 1):
        for kind in _KINDS:
            chosen = by_kind[kind]
            if kind == "集" and chosen:
                starts = episode_headings(lines)
                chosen = {index: heading for index, heading in chosen.items() if index in starts}
            if kind == "numbered" and not _head_texts(lines, [*chosen], [*specials]):
                continue
            if len(chosen) >= minimum and len(chosen) + len(specials) >= 2:
                return dict(sorted({**chosen, **specials}.items()))
    return specials if len(specials) >= 2 else {}


def _head_texts(lines: list[str], numbered: list[int], specials: list[int]) -> bool:
    """Whether numbered lines head texts of their own; otherwise they are the items of a list."""
    starts = sorted([*numbered, *specials])
    with_text = {
        start
        for start, end in pairwise([*starts, len(lines)])
        if any(line.strip() for line in lines[start + 1 : end])
    }
    return bool(numbered) and len(with_text.intersection(numbered)) * 2 >= len(numbered)


def _drop_contents(
    lines: list[str], headings: dict[int, ChapterHeading], volume_lines: set[int]
) -> dict[int, ChapterHeading]:
    """Leave a table of contents in the text: headings in a row that all come again later with text."""
    starts = list(headings)
    has_text = [
        any(lines[index].strip() and index not in volume_lines for index in range(start + 1, end))
        for start, end in pairwise([*starts, len(lines)])
    ]
    last_with_text = {headings[start].key: at for at, start in enumerate(starts) if has_text[at]}
    comes_again = [last_with_text.get(headings[start].key, -1) > at for at, start in enumerate(starts)]

    listed: set[int] = set()
    at = 0
    while at < len(starts):
        end = at
        while end < len(starts) and comes_again[end] and not has_text[end]:
            end += 1
        # A blurb may follow the last entry, which then looks like a chapter with text.
        blurb = at < end < len(starts) and comes_again[end] and _follows(headings[starts[end - 1]], headings[starts[end]])
        stop = end + 1 if blurb else end
        if stop - at >= 3:
            listed.update(starts[at:stop])
        at = max(stop, at + 1)
    return {index: heading for index, heading in headings.items() if index not in listed}


def _follows(before: ChapterHeading, after: ChapterHeading) -> bool:
    return after.number is None or before.number is None or after.number == before.number + 1


def _trim(lines: Sequence[str]) -> str:
    """Join the lines without the blank ones around them; the first paragraph keeps its indent."""
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    return "\n".join(lines[start:]).rstrip()


def split_manuscript(content: str) -> list[ManuscriptSection]:
    """Divide a text at its chapter headings; empty when it has fewer than two."""
    lines = content.splitlines()
    read = {index: heading for index, line in enumerate(lines) if (heading := _read_heading(line.strip()))}
    headings = _choose_headings(lines, read)
    volume_lines = {index for index, heading in read.items() if heading.kind == "volume" and index not in headings}
    headings = _drop_contents(lines, headings, volume_lines)
    if len(headings) < 2:
        return []

    sections: list[ManuscriptSection] = []
    starts = list(headings)
    begin = 0
    volume = ""
    for at, start in enumerate([*starts, len(lines)]):
        # A volume line right above a heading belongs to the chapter it opens, not to the one before.
        top = start
        if start < len(lines):
            above = start - 1
            while above >= begin and (not lines[above].strip() or above in volume_lines):
                top = above if above in volume_lines else top
                above -= 1
        if at == 0:
            if preface := _trim(lines[:top]):
                sections.append(ManuscriptSection(None, preface, preface))
        else:
            heading = headings[starts[at - 1]]
            lead = [line for line in lines[begin : starts[at - 1]] if line.strip()]
            if heading.volume and heading.volume != volume:
                lead.append(volume := heading.volume)
            body = _trim(lines[starts[at - 1] + 1 : top])
            sections.append(
                ManuscriptSection(
                    heading,
                    "\n\n".join(part for part in ("\n".join(lead), body) if part),
                    _trim(lines[begin:top]),
                )
            )
        begin = top
    return sections


def split_lone_heading(content: str) -> tuple[ChapterHeading, str] | None:
    """The heading of a text that is one chapter, and the text without it."""
    first, *rest = content.split("\n")
    heading = _read_heading(first.strip())
    if heading is None or not heading.certain or heading.kind in ("numbered", "volume"):
        return None
    text = _trim(rest)
    return (heading, text) if text else None


def renumber_chapters(headings: Sequence[ChapterHeading | None], taken: Collection[int]) -> list[ChapterHeading | None]:
    """
    Give each chapter a number of its own, in the order of the manuscript.

    The author's numbers stay when they only go up and most are free in the folder. Volumes that
    start again at 1, in one file or in one file each, are counted on instead; a chapter number
    then names one chapter for the author, the export and the AI.
    """
    numbers = [heading.number for heading in headings if heading is not None and heading.number is not None]
    if len(numbers) < 2:
        return list(headings)
    goes_up = all(before < after for before, after in pairwise(numbers))
    follows_on = sum(number in taken for number in numbers) * 2 >= len(numbers)
    if goes_up and not follows_on:
        return list(headings)
    upcoming = max(taken) + 1 if follows_on else numbers[0]
    result: list[ChapterHeading | None] = []
    for heading in headings:
        if heading is not None and heading.number is not None:
            heading = heading.renumbered(upcoming)
            upcoming += 1
        result.append(heading)
    return result
