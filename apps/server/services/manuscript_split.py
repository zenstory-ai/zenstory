"""Chapter headings of a manuscript or reference text the author uploads.

The author's text is kept whole: a line that does not become a title stays in the text, in its
place. Material analysis has its own splitter (``services.material.novel_text``), which merges
short chapters and cuts long ones; the two share how a decorated line is read.
"""

import re
from bisect import bisect
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from os.path import commonprefix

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
# "番外婚礼" is a heading only outside the numbered chapters.
_RUN_ON_SPECIAL_RE = re.compile(r"^(?:番外|序章|楔子|尾声|尾聲)\w{1,5}$")
_END = r"[（(]?(?:全?[完终終]|完结|完結|结束|結束|end)[）)]?"
# "第一卷 完" closes the volume it names: it stays with the chapter before it.
_VOLUME_RE = re.compile(rf"^{_VOLUME}(?!\s*{_END}$)(?:$|{_SET_OFF}[^。]{{0,40}}$)")

_CLOSES_RE = re.compile(rf"^\s*{_END}\W*$", re.IGNORECASE)
_CLOSING_LINE_RE = re.compile(rf"^\W*(?:本|第\s*{_NUM}\s*)[章回话話集節节]\s*{_END}\W*$", re.IGNORECASE)
_PAGE_RE = re.compile(r"[\s.．。·…‥_\-—]+\d*$")  # " …… 12" after a title in a table of contents

_MAX_HEADING_CHARS = 100
_MAX_LISTED_VOLUMES = 50
_MAX_DETOUR = 10
_MIN_CHAPTER_CHARS = 200
# Without anything setting the title off, only a short line that does not end like a sentence is a heading.
_MAX_PLAIN_HEADING_CHARS = 40
_SENTENCE_ENDINGS = ("。", "，", ",", "；", ";")

# Outermost first: a text is divided by the outermost kind of heading it has, unless another kind was
# there before it (see ``_choose_headings``). Kinds inside it ("第一节", a "1. …" list) stay in the text.
_KINDS = ("章", "回", "话", "集", "节", "场", "numbered", "volume")
_UNIT_KIND = {"話": "话", "節": "节", "場": "场"}
# "第一节课下课了" and "第一场雪" are ordinary phrases: these units need the title set off.
_SET_OFF_KINDS = ("话", "节", "场")
# Scenes and sections start again in every chapter: they are not numbered on.
_CHAPTER_KINDS = ("章", "回", "话", "集")
_INNER_KINDS = ("节", "场", "numbered")
_FILE_IS_CHAPTER_RE = re.compile(rf"第\s*{_NUM}\s*[章回话話集]|\bchapter\s+\d+", re.IGNORECASE)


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

    @property
    def title(self) -> str:
        """The words after the number, without a page number."""
        words = self.label.partition(self.number_text)[2] if self.number_text else self.label
        return re.sub(rf"^\s*[章回话話集节節场場장화회]?{_SET_OFF}*|\s", "", _PAGE_RE.sub("", words))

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
    if _RUN_ON_SPECIAL_RE.match(text):
        return ChapterHeading("special", text, strong=False)
    match = _NUMBERED_RE.match(text) if len(text) <= _MAX_PLAIN_HEADING_CHARS or _is_short_title(text) else None
    if match:
        is_sentence = not _is_short_title(text)
        return ChapterHeading("numbered", text, int(match["number"]), match["number"], is_sentence=is_sentence)
    return None


class _Text:
    """The lines, and how much text stands between two of them."""

    def __init__(self, lines: list[str], read: dict[int, ChapterHeading]) -> None:
        self.lines = lines
        self._upto = [0]
        self._prose_upto = [0]
        for index, line in enumerate(lines):
            length = len(line.strip())
            self._upto.append(self._upto[-1] + length)
            is_prose = index not in read and not _CLOSING_LINE_RE.match(line)
            self._prose_upto.append(self._prose_upto[-1] + (length if is_prose else 0))

    def between(self, start: int, end: int) -> int:
        return self._upto[end] - self._upto[start + 1]

    def prose_between(self, start: int, end: int) -> int:
        """Leaves out lines that may be headings of any kind, as in a table of contents, and "（本章完）"."""
        return self._prose_upto[end] - self._prose_upto[start + 1]


def _choose_headings(text: _Text, read: dict[int, ChapterHeading]) -> dict[int, ChapterHeading]:
    """The lines that start a chapter; empty when fewer than two do."""
    by_kind: dict[str, dict[int, ChapterHeading]] = {}
    for kind in _KINDS:
        found = {index: heading for index, heading in read.items() if heading.kind == kind}
        if kind == "集" and found:
            episodes = episode_headings(text.lines)
            # Titles that run on ("第5集重逢", "第6集离散") count when the numbers follow each other.
            if episodes or any(b.number != (a.number or 0) + 1 for a, b in pairwise(found.values())):
                found = {index: heading for index, heading in found.items() if index in episodes}
        found = _without_lists(text, found) if kind == "numbered" else _without_strays(text, found)
        if found:
            by_kind[kind] = found
    specials = {index: heading for index, heading in read.items() if heading.kind == "special"}
    if not by_kind:
        specials = {index: heading for index, heading in specials.items() if heading.strong}
        return specials if len(specials) >= 2 else {}

    outermost, *others = by_kind
    chosen = by_kind[outermost]
    for kind in others:
        if _runs_past(text, by_kind[kind], chosen):
            chosen = by_kind[kind]
            break
    chosen = _with_other_units(chosen, by_kind)
    first, last = min(chosen), max(chosen)
    specials = {
        index: heading for index, heading in specials.items() if heading.strong or not first < index < last
    }
    return dict(sorted({**chosen, **specials}.items())) if len(chosen) + len(specials) >= 2 else {}


def _runs_past(text: _Text, found: dict[int, ChapterHeading], lines: dict[int, ChapterHeading]) -> bool:
    """
    Whether the numbers of ``found`` go on across at least half of these lines of an outer kind: a few lines
    like "第一章 总纲" quoted in the text do not divide a book headed 第一回, 第二回 …

    Sections inside chapters start again in each chapter, or come after the first chapter heading.
    """
    starts = list(found)
    numbers = [heading.number or 0 for heading in found.values()]
    first, heading = next(iter(lines.items()))
    if len(found) <= len(lines):
        return False
    if len(lines) == 1:
        if first > starts[-1]:
            # The only chapter so far is much longer than the entries of a character list above it.
            # A line quoted in the last chapter is not followed by more than that chapter.
            average = text.between(starts[0], first) / len(starts)
            return heading.label.endswith(_SENTENCE_ENDINGS) or text.between(first, len(text.lines)) < max(_MIN_CHAPTER_CHARS, 1.5 * average)
        if first < starts[0] and found[starts[0]].kind in ("节", "场"):
            # Scenes and sections always belong to the episode or chapter above them.
            return not heading.strong and heading.label.endswith(_SENTENCE_ENDINGS)
        if heading.is_sentence or (not heading.strong and first > starts[0]):
            return True
        if first < starts[0]:
            # Quoted in a preface, not the title of the whole text.
            return text.between(-1, first) >= _MIN_CHAPTER_CHARS
    if first < starts[0]:
        counts = pairwise(line.number or 0 for line in lines.values())
        if all(after == 1 or 0 <= after - before <= 3 for before, after in counts):
            return False
    across = 0
    for index in lines:
        at = bisect(starts, index)
        across += 0 < at < len(starts) and numbers[at] - numbers[at - 1] in (0, 1)
    return across * 2 >= len(lines)


def _without_lists(text: _Text, numbered: dict[int, ChapterHeading]) -> dict[int, ChapterHeading]:
    """Numbered lines that count up directly below each other are the items of a list."""
    run: list[int] = []
    kept: list[int] = []
    for index, following in pairwise([*numbered, None]):
        assert index is not None
        run.append(index)
        if (
            following is None
            or text.between(index, following)
            or (numbered[following].number or 0) <= (numbered[index].number or 0)
        ):
            kept.extend(run if len(run) == 1 else ())
            run = []
    # "3、雾散了。" reads like an item or a sentence, unless it is what 2 and 4 leave open.
    numbers = [0, *(numbered[index].number or 0 for index in kept), 0]
    return {
        index: numbered[index]
        for at, index in enumerate(kept, start=1)
        if not numbered[index].is_sentence or numbers[at - 1] + 1 == numbers[at] == numbers[at + 1] - 1
    }


def _without_strays(text: _Text, found: dict[int, ChapterHeading]) -> dict[int, ChapterHeading]:
    """Leave lines in the text that name a chapter without starting it."""
    kept: list[tuple[int, ChapterHeading]] = []
    for index, heading in found.items():
        before = kept[-1] if kept else None
        if (
            heading.closes
            and len(kept) > 1
            and heading.number == kept[-2][1].number
            and not text.prose_between(kept[-1][0], index)
        ):
            continue  # "第一章完" below "第二章晚上八点更新"
        if before and heading.number is not None and heading.number == before[1].number:
            if heading.closes:
                continue
            if (
                not text.prose_between(before[0], index)
                # A note follows the text of the chapter before it; an entry of a table of contents does not.
                and len(kept) > 1
                and text.prose_between(kept[-2][0], before[0])
                and heading.strong == before[1].strong
                and before[1].title
                and heading.title
                and not commonprefix([heading.title, before[1].title])
            ):
                # "第二章晚上八点更新" at the end of chapter 1, then "第二章归舟".
                kept[-1] = (index, heading)
                continue
            if heading.strong != before[1].strong or not text.between(before[0], index):
                # The title again, in a line of its own ("第一章 甲" twice), or a sentence about the chapter.
                if heading.strong and not before[1].strong:
                    kept[-1] = (index, heading)
                elif (
                    heading.strong
                    and len(heading.label) > len(before[1].label)
                    and heading.title.startswith(before[1].title)
                ):
                    kept[-1] = (before[0], heading)
                continue
        kept.append((index, heading))

    if len(kept) == 1:
        return dict(kept)  # Nothing to compare it with; see ``_runs_past``.
    mostly_strong = sum(heading.strong for _, heading in kept) * 2 > len(kept)
    next_strong: list[int | None] = [None] * len(kept)
    for at in range(len(kept) - 1, 0, -1):
        next_strong[at - 1] = kept[at][1].number if kept[at][1].strong else next_strong[at]

    result: dict[int, ChapterHeading] = {}
    previous = 0
    last: ChapterHeading | None = None
    last_index = 0
    for at, (index, heading) in enumerate(kept):
        number = heading.number
        if number is None:
            result[index] = heading
            continue
        after_index, after = kept[at + 1] if at + 1 < len(kept) else (None, None)
        following = after.number if after else None
        if (
            last is not None
            and after_index is None
            and (heading.is_sentence or (last.strong and not heading.strong))
            and not text.prose_between(index, len(text.lines))
        ):
            starts = False  # "第三章晚上八点更新" at the end of the text.
        elif number == previous + 1:
            # "第三章晚上更新，别急" right before the heading of chapter 3 is no title.
            starts = not (
                heading.is_sentence and after and following == number and not commonprefix([heading.title, after.title])
            )
        elif heading.strong:
            starts = True
        elif previous + 1 in (following, next_strong[at] if mostly_strong else None):
            # The chapters around it follow each other. It may still be the second part of one,
            # or a number the author used twice.
            starts = number == previous and last is not None and (
                bool(commonprefix([heading.title, last.title]))
                or min(text.between(last_index, index), text.between(index, after_index or len(text.lines)))
                >= _MIN_CHAPTER_CHARS
            )
        elif after_index is not None and following == number + 1 and text.between(index, after_index):
            starts = True  # The numbers go on from here: after a gap, or in a new volume.
        else:
            # On its own, it has to look like the chapters around it.
            starts = not heading.is_sentence and (not mostly_strong or (last is not None and not last.strong))
        if not starts:
            continue
        result[index] = heading
        # A mistyped number ("第51章" between 14 and 16) takes the place of the missing one.
        previous = previous + 1 if following == previous + 2 else number
        last, last_index = heading, index
    return result


def _with_other_units(
    chosen: dict[int, ChapterHeading], by_kind: dict[str, dict[int, ChapterHeading]]
) -> dict[int, ChapterHeading]:
    """
    Add chapters the author counted in another unit: "第3节" between 第2章 and 第4章, or 第4节, 第5节
    after 第3章. They have to continue the numbers exactly.
    """
    others = sorted(
        (index, heading.number or 0, heading)
        for kind in ("章", "回", "话", "节")
        for index, heading in by_kind.get(kind, {}).items()
        if index not in chosen and heading.strong
    )
    if not others:
        return chosen
    added: dict[int, ChapterHeading] = {}
    position = 0
    numbers = [(index, heading.number or 0) for index, heading in chosen.items()]
    for (_, before), (end, after) in pairwise([(-1, 0), *numbers, (None, 0)]):
        between = []
        while position < len(others) and (end is None or others[position][0] < end):
            between.append(others[position])
            position += 1
        missing = range(before + 1, after if end is not None else before + 1 + len(between))
        if between and [number for _, number, _ in between] == list(missing):
            added.update((index, heading) for index, _, heading in between)
    return {**chosen, **added}


def _without_contents(text: _Text, headings: dict[int, ChapterHeading]) -> dict[int, ChapterHeading]:
    """
    Leave a table of contents (or a synopsis by chapter) before the first chapter in the text.

    Its entries come again further on, and there is little text under them compared with the chapters.
    """
    starts = list(headings)
    length = {start: text.prose_between(start, end) for start, end in pairwise([*starts, len(text.lines)])}
    titled: dict[int, object] = {}
    numbered: dict[int, object] = {}
    for start, heading in headings.items():
        numbered[start] = heading.number or heading.title
        # Bare numbers come again in every volume, so they are no title.
        titled[start] = (heading.number, heading.title) if heading.title else start
    # Once more for each volume that a table of contents lists with numbers of its own.
    for _ in range(_MAX_LISTED_VOLUMES):
        end = _contents_end(starts, length, titled, 500, 4) or _contents_end(starts, length, numbered, 100, 10)
        if not end:
            break
        starts = starts[end:]
    return {start: headings[start] for start in starts}


def _contents_end(
    starts: list[int], length: dict[int, int], key: dict[int, object], most: int, times: int
) -> int | None:
    """
    How many of the first headings are a table of contents: at most ``most`` characters under each
    entry on average, and ``times`` as many in the chapters.
    """
    for first in range(min(3, len(starts))):
        end = next((at for at in range(first + 1, len(starts)) if key[starts[at]] == key[starts[first]]), None)
        if end is None:
            continue
        # A preface may follow the last entry.
        own = sum(length[start] for start in starts[: end - 1 if end > 1 else end])
        chapters: dict[object, int] = {}
        for start in starts[end:]:
            chapters[key[start]] = max(length[start], chapters.get(key[start], 0))
        named = {key[start] for start in starts[:end]}.intersection(chapters)
        written = sum(chapters[name] for name in named)
        is_contents = written and own <= most * end and own * times <= written
        return end if is_contents and len(named) * 2 >= min(end, len(starts) - end) else None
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
    lines = content.split("\n")
    at, heading = 0, _read_heading(lines[0].strip())
    while at + 1 < len(lines) and (not lines[at].strip() or (heading and heading.kind == "volume")):
        at += 1
        heading = _read_heading(lines[at].strip())
    if heading is None or heading.kind not in (*_CHAPTER_KINDS, "节", "special"):
        return None
    if heading.is_sentence or not (heading.strong or _is_short_title(heading.label)):
        return None
    # A volume line above the heading leads the text.
    volume = "\n".join(line for line in (*lines[:at], heading.volume) if line.strip())
    text = _trim(lines[at + 1 :])
    return (heading, f"{volume}\n\n{text}" if volume else text) if text else None


def read_title(title: str) -> ChapterHeading | None:
    """The heading a chapter title shows."""
    return _read_heading(title.strip())


def is_inside_one_chapter(sections: Sequence[ManuscriptSection], file_name: str) -> bool:
    """The file name says which chapter this is ("第2集"), and the headings are only its scenes or sections."""
    return len(_FILE_IS_CHAPTER_RE.findall(file_name)) == 1 and all(
        section.heading is None or section.heading.kind in _INNER_KINDS for section in sections
    )


def renumber_chapters(headings: Sequence[ChapterHeading | None], taken: Collection[int]) -> list[ChapterHeading | None]:
    """
    Number the chapters on, in the order of the manuscript, when its numbering starts again.

    That is so for volumes that each begin at chapter 1, in one file or in one file each (then the
    numbers are ``taken`` by the chapters already there). A chapter number then names one chapter
    for the author, the export and the AI. A single wrong number is left as the author wrote it,
    and so are scenes and sections.
    """
    result = list(headings)
    counted = [(at, heading, heading.number) for at, heading in enumerate(headings) if heading and heading.number]
    if not counted or counted[0][1].kind in ("节", "场"):
        return result
    counted = _without_detours(counted)
    numbers = [number for _, _, number in counted]
    seen: set[int] = set()
    repeated: list[int] = []
    for before, number in pairwise([None, *numbers]):
        # The same number twice in a row is one chapter in parts ("第1章（上）", "第1章（下）").
        if number != before and number in seen:
            repeated.append(number)
        seen.add(number)
    starts_again = len(repeated) > 1 or numbers[0] in repeated
    # A revised part ("第15章" to "第24章") also has numbers in use, but does not start at 1.
    follows_on = len(numbers) > 1 and numbers[0] == 1 and 1 in taken and counted[0][1].kind in _CHAPTER_KINDS
    if not starts_again and not follows_on:
        return result

    upcoming = max(taken) + 1 if follows_on else numbers[0]
    before = numbers[0]
    for at, heading, number in counted:
        if number != before:
            upcoming += 1
        before = number
        result[at] = heading.renumbered(upcoming)
    return result


_Counted = tuple[int, ChapterHeading, int]


def _without_detours(counted: list[_Counted]) -> list[_Counted]:
    """
    Leave out lines after which the numbers go on as before: 1, 2, 3, (1, 2,) 4.

    They are quoted headings or list items with text of their own, not a new volume.
    """
    kept: list[_Counted] = []
    at = 0
    while at < len(counted):
        number = counted[at][2]
        if kept and number < kept[-1][2]:
            due = kept[-1][2] + 1
            window = [other for _, _, other in counted[at : at + _MAX_DETOUR + 1]]
            if due in window and window[window.index(due) - 1] != due - 1:
                at += window.index(due)
                continue
        kept.append(counted[at])
        at += 1
    return kept
