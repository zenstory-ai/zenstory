"""Chapter headings of a manuscript or reference text the author uploads.

The author's text is kept whole: a line that does not become a title stays in the text, in its
place. Material analysis has its own splitter (``services.material.novel_text``), which merges
short chapters and cuts long ones; the two share how a decorated line is read.
"""

import re
from collections.abc import Collection, Iterable, Sequence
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
    r"\s+(?P<number>\d+)(?!\d|\.\d)(?P<title>.*)$",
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
    rf"(?:$|(?P<set_off>{_SET_OFF})|(?=[篇之上中下卷集合特零一二三四五六七八九十0-9]))",
    re.IGNORECASE,
)
_END = r"[（(]?(?:全?[完终終]|完结|完結|结束|結束|end)[）)]?"
# "第一卷 完" closes the volume it names: it stays with the chapter before it.
_VOLUME_RE = re.compile(rf"^{_VOLUME}(?!\s*{_END}$)(?:$|{_SET_OFF}[^。，,]*$)")

_CLOSES_RE = re.compile(rf"^\s*{_END}\W*$", re.IGNORECASE)
_PAGE_RE = re.compile(r"[\s.．。·…‥_\-—]+\d*$")  # " …… 12" after a title in a table of contents

_MAX_HEADING_CHARS = 100
_MAX_LISTED_VOLUMES = 50
# Without anything setting the title off, only a short line that does not end like a sentence is a heading.
_MAX_PLAIN_HEADING_CHARS = 40
_SENTENCE_ENDINGS = ("。", "，", ",", "；", ";")

# Outermost first: a text is divided by the outermost kind of heading it has, unless another kind was
# there before it (see ``_choose_headings``). Kinds inside it ("第一节", a "1. …" list) stay in the text.
_KINDS = ("章", "回", "话", "集", "节", "场", "numbered", "volume")
_UNIT_KIND = {"話": "话", "節": "节", "場": "场"}
# "第一节课下课了" and "第一场雪" are ordinary phrases: these units need the title set off.
_SET_OFF_KINDS = ("话", "节", "场")


@dataclass(frozen=True)
class ChapterHeading:
    kind: str
    label: str  # As the title shows it: without decoration, and without a volume on the same line.
    number: int | None = None
    number_text: str = ""  # How ``label`` writes the number.
    volume: str = ""  # "第一卷 风起" of "第一卷 风起 第3章 开端"
    # Weak: nothing sets the title off, or the line looks like a list item, a quote or a sentence.
    strong: bool = True
    is_sentence: bool = False
    closes: bool = False  # "第三章 完"

    @property
    def chapter_number(self) -> int | None:
        return self.number if self.kind == "章" else None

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
    limit = _MAX_HEADING_CHARS if text.isascii() else _MAX_PLAIN_HEADING_CHARS
    return len(text) <= limit and not text.endswith(_SENTENCE_ENDINGS)


def _read_heading(line: str) -> ChapterHeading | None:
    """The heading a stripped line may be. Whether it divides the text depends on the other headings."""
    if not line or len(line) > _MAX_HEADING_CHARS:
        return None
    text = normalize_heading_line(line)
    quoted = line.startswith(("-", "—", "《", "「", "『"))
    match = _UNIT_RE.match(text)
    if match and not (match["unit"] == "回" and match["title"].startswith("合")):
        closed, title = match["close"], match["title"]
        kind = _UNIT_KIND.get(match["unit"], match["unit"])
        set_off = bool(closed or not title or re.match(_SET_OFF, title))
        if closed != _CLOSING.get(match["open"] or "") or (
            not set_off and (kind in _SET_OFF_KINDS or len(text) > _MAX_PLAIN_HEADING_CHARS)
        ):
            return None
        return ChapterHeading(
            kind,
            f"{match['label']} {title.strip()}".strip() if closed else match["label"] + title,
            chinese_num_to_int(match["number"]),
            match["number"],
            volume=(match["volume"] or "").strip(),
            strong=set_off and not quoted,
            is_sentence=not set_off and re.search("[，,；;。]", title) is not None,
            closes=_CLOSES_RE.match(title) is not None,
        )
    match = _CHAPTER_WORD_RE.match(text) or _KOREAN_RE.match(text)
    if match:
        number = match["number"] or match.groupdict().get("bare")
        set_off = not match["title"] or re.match(r"\s*[:：.\-—(（]", match["title"]) is not None
        return ChapterHeading("章", text, int(number), number, strong=set_off and not quoted)
    if _VOLUME_RE.match(text):
        return ChapterHeading("volume", text, extract_sequence_number(text))
    match = _SPECIAL_RE.match(text)
    if match and (match["set_off"] or _is_short_title(text)):
        return ChapterHeading("special", text)
    match = _NUMBERED_RE.match(text) if _is_short_title(text) else None
    return ChapterHeading("numbered", text, int(match["number"]), match["number"]) if match else None


class _Text:
    """The lines, and how much text stands between two of them."""

    def __init__(self, lines: list[str], read: dict[int, ChapterHeading]) -> None:
        self.lines = lines
        self._upto = [0]
        self._prose_upto = [0]
        for index, line in enumerate(lines):
            length = len(line.strip())
            self._upto.append(self._upto[-1] + length)
            self._prose_upto.append(self._prose_upto[-1] + (0 if index in read else length))

    def between(self, start: int, end: int) -> int:
        return self._upto[end] - self._upto[start + 1]

    def prose_between(self, start: int, end: int) -> int:
        """Leaves out lines that may be headings of any kind, as in a table of contents."""
        return self._prose_upto[end] - self._prose_upto[start + 1]


def _choose_headings(text: _Text, read: dict[int, ChapterHeading]) -> dict[int, ChapterHeading]:
    """The lines that start a chapter; empty when fewer than two do."""
    by_kind: dict[str, dict[int, ChapterHeading]] = {}
    for kind in _KINDS:
        found = {index: heading for index, heading in read.items() if heading.kind == kind}
        if kind == "集" and found:
            episodes = episode_headings(text.lines)
            # Titles that run on ("第1集重逢") count when they are numbered 1, 2, 3 …
            if episodes or [heading.number for heading in found.values()] != list(range(1, len(found) + 1)):
                found = {index: heading for index, heading in found.items() if index in episodes}
        found = _without_lists(text, found) if kind == "numbered" else _without_strays(text, found)
        if found:
            by_kind[kind] = found
    specials = {index: heading for index, heading in read.items() if heading.kind == "special"}
    if not by_kind:
        return specials if len(specials) >= 2 else {}

    outermost, *others = by_kind
    chosen = by_kind[outermost]
    for kind in others:
        # A few lines like "第一章 总纲" quoted in the middle do not divide a book headed 第一回, 第二回 …
        found = by_kind[kind]
        if min(found) < min(chosen) < max(found) and len(found) > len(chosen) and _goes_up(found.values()):
            chosen = found
            break
    chosen = _with_other_units(chosen, by_kind)
    return dict(sorted({**chosen, **specials}.items())) if len(chosen) + len(specials) >= 2 else {}


def _goes_up(headings: Iterable[ChapterHeading]) -> bool:
    return all(a < b for a, b in pairwise(heading.number or 0 for heading in headings))


def _without_lists(text: _Text, numbered: dict[int, ChapterHeading]) -> dict[int, ChapterHeading]:
    """Numbered lines directly below each other are the items of a list."""
    run: list[int] = []
    listed: set[int] = set()
    for index, following in pairwise([*numbered, len(text.lines)]):
        run.append(index)
        if following == len(text.lines) or text.between(index, following):
            listed.update(run if len(run) > 1 else ())
            run = []
    return {index: heading for index, heading in numbered.items() if index not in listed}


def _without_strays(text: _Text, found: dict[int, ChapterHeading]) -> dict[int, ChapterHeading]:
    """Leave lines in the text that name a chapter without starting it."""
    kept: list[tuple[int, ChapterHeading]] = []
    for index, heading in found.items():
        before = kept[-1] if kept else None
        if before and heading.number is not None and heading.number == before[1].number:
            if heading.closes:
                continue
            if heading.strong != before[1].strong or not text.between(before[0], index):
                # The title again, in a line of its own ("第一章 甲" twice), or a sentence about the chapter.
                if heading.strong and not before[1].strong:
                    kept[-1] = (index, heading)
                elif heading.strong and len(heading.label) > len(before[1].label):
                    kept[-1] = (before[0], heading)
                continue
        kept.append((index, heading))

    mostly_strong = sum(heading.strong for _, heading in kept) * 2 > len(kept)
    upcoming: list[int | None] = [None] * len(kept)
    for at in range(len(kept) - 1, 0, -1):
        after = kept[at][1]
        upcoming[at - 1] = after.number if after.strong or not mostly_strong else upcoming[at]

    result: dict[int, ChapterHeading] = {}
    previous = 0
    for (index, heading), following in zip(kept, upcoming, strict=True):
        number = heading.number
        if number is None:
            result[index] = heading
            continue
        due = number == previous + 1
        if not due:
            if heading.is_sentence or (
                not heading.strong and (following == previous + 1 or (mostly_strong and following != number + 1))
            ):
                continue
        elif heading.is_sentence and re.search("[，,；;]", heading.label):
            continue
        result[index] = heading
        previous = number
    return result


def _with_other_units(
    chosen: dict[int, ChapterHeading], by_kind: dict[str, dict[int, ChapterHeading]]
) -> dict[int, ChapterHeading]:
    """Add "第3节" between 第2章 and 第4章: the author changed the unit by mistake."""
    others = sorted(
        (index, heading)
        for kind in ("章", "回", "话", "节")
        for index, heading in by_kind.get(kind, {}).items()
        if index not in chosen and heading.strong
    ) if any((b.number or 0) > (a.number or 0) + 1 for a, b in pairwise(chosen.values())) else []
    added: dict[int, ChapterHeading] = {}
    position = 0
    for (start, before), (end, after) in pairwise(chosen.items()):
        while position < len(others) and others[position][0] < start:
            position += 1
        between = []
        while position < len(others) and others[position][0] < end:
            between.append(others[position])
            position += 1
        missing = range((before.number or 0) + 1, after.number or 0)
        if between and [heading.number for _, heading in between] == list(missing):
            added.update(between)
    return {**chosen, **added}


def _without_contents(text: _Text, headings: dict[int, ChapterHeading]) -> dict[int, ChapterHeading]:
    """
    Leave a table of contents (or a synopsis by chapter) before the first chapter in the text.

    Its entries come again further on, and there is little text under them compared with the chapters.
    """
    starts = list(headings)
    length = {start: text.prose_between(start, end) for start, end in pairwise([*starts, len(text.lines)])}
    title = {start: _PAGE_RE.sub("", heading.label).replace(" ", "") for start, heading in headings.items()}
    number = {start: heading.number or title[start] for start, heading in headings.items()}
    # Once more for each volume that a table of contents lists with numbers of its own.
    for _ in range(_MAX_LISTED_VOLUMES):
        end = _contents_end(starts, length, title) or _contents_end(starts, length, number, bare=True)
        if not end:
            break
        starts = starts[end:]
    return {start: headings[start] for start in starts}


def _contents_end(
    starts: list[int], length: dict[int, int], key: dict[int, str | int], *, bare: bool = False
) -> int | None:
    """How many of the first headings are a table of contents. ``bare``: its titles may differ from the chapters'."""
    for first in range(min(3, len(starts))):
        end = next((at for at in range(first + 1, len(starts)) if key[starts[at]] == key[starts[first]]), None)
        if end is None:
            continue
        # A preface may follow the last entry.
        own = sum(length[start] for start in starts[: end - 1 if end > 1 else end])
        chapters: dict[str | int, int] = {}
        for start in starts[end:]:
            chapters[key[start]] = max(length[start], chapters.get(key[start], 0))
        named = {key[start] for start in starts[:end]}.intersection(chapters)
        written = sum(chapters[name] for name in named)
        if bare and (own or end < 3):
            return None
        if written and own * 4 <= written and len(named) * 2 >= min(end, len(starts) - end):
            return end
        return None
    return None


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
    text = _Text(lines, read)
    headings = _choose_headings(text, read)
    volume_lines = {index for index, heading in read.items() if heading.kind == "volume" and index not in headings}
    headings = _without_contents(text, headings)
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
    if heading is None or not heading.strong or heading.kind not in ("章", "回", "话", "集", "节", "special"):
        return None
    text = _trim(rest)
    return (heading, text) if text else None


def heading_number(title: str, kind: str) -> int | None:
    """The number a chapter title carries, when it counts in the given kind."""
    heading = _read_heading(title.strip())
    return heading.number if heading is not None and heading.kind == kind else None


def renumber_chapters(headings: Sequence[ChapterHeading | None], taken: Collection[int]) -> list[ChapterHeading | None]:
    """
    Number the chapters on, in the order of the manuscript, when its numbering starts again.

    That is so for volumes that each begin at chapter 1, in one file or in one file each (then the
    numbers are ``taken`` by the chapters already there). A chapter number then names one chapter
    for the author, the export and the AI. A single wrong number is left as the author wrote it.
    """
    numbers = [heading.number for heading in headings if heading is not None and heading.number is not None]
    if not numbers:
        return list(headings)
    seen: set[int] = set()
    repeated: list[int] = []
    for before, number in pairwise([None, *numbers]):
        # The same number twice in a row is one chapter in parts ("第1章（上）", "第1章（下）").
        if number != before and number in seen:
            repeated.append(number)
        seen.add(number)
    starts_again = len(repeated) > 1 or numbers[0] in repeated
    follows_on = len(numbers) > 1 and bool(taken) and (
        sum(number in taken for number in numbers) * 2 >= len(numbers)
        or (numbers[0] in taken and numbers[0] <= min(taken))
    )
    if not starts_again and not follows_on:
        return list(headings)

    upcoming = max(taken) + 1 if follows_on else numbers[0]
    result: list[ChapterHeading | None] = []
    before = None
    for heading in headings:
        if heading is None or heading.number is None:
            result.append(heading)
            continue
        if before is not None and heading.number != before:
            upcoming += 1
        before = heading.number
        result.append(heading.renumbered(upcoming))
    return result
