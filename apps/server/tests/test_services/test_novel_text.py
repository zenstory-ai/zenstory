"""Shared novel decoding and chapter splitting (upload pre-check == worker stage0)."""
from __future__ import annotations

import pytest

from flows.utils.helpers.novel_parser import parse_novel_chapters, read_novel_text
from services.material.novel_text import (
    MAX_CHAPTER_CHARACTERS,
    SINGLE_PIECE_MAX_CHARACTERS,
    SINGLE_PIECE_TITLE,
    TARGET_SUBCHAPTER_CHARACTERS,
    NovelDecodeError,
    analyze_novel_bytes,
    decode_novel_bytes,
    extract_chapter_number,
    front_matter_entries,
    split_novel_text,
    truncate_novel_text,
)

BODY = "他推开门，院子里的雪已经积了半尺深，远处传来钟声。" * 6


@pytest.mark.unit
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("第一章 开始", (1, "开始")),
        ("第十回 风雪山神庙", (10, "风雪山神庙")),
        ("第一卷 第三章 少年", (3, "少年")),
        ("第二卷风起 第十二章 归来", (12, "归来")),
        ("【第五章】标题", (5, "标题")),
        ("第十二節 歸來", (12, "歸來")),
        ("Chapter One", (1, "")),
        ("Chapter 12: The Gate", (12, "The Gate")),
        ("12. 新的开始", (12, "新的开始")),
    ],
)
def test_supported_heading_formats(line, expected):
    assert extract_chapter_number(line) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "line",
    [
        "3.5亿年前，这片大陆还是一片汪洋",
        "2023.10.01 晴",
        "第一回合他就输了",
        "前言不搭后语",
        "1、他说道，" + "这件事情没有那么简单" * 6,
        "第三章的内容他早就背熟了，可是考官偏偏问到了最后一节。",
    ],
)
def test_body_text_is_not_a_heading(line):
    assert extract_chapter_number(line)[0] == 0


@pytest.mark.unit
def test_zhanghui_novel_with_prologue_epilogue_and_volumes():
    text = "\n".join(
        [
            "楔子",
            BODY,
            "第一卷 风起云涌",
            "第一回 风起",
            BODY,
            "第二回 云涌",
            BODY,
            "尾声",
            BODY,
        ]
    )

    chapters = split_novel_text(text)

    assert [(c["chapter_number"], c["title"]) for c in chapters] == [
        (0, "楔子"),
        (1, "风起"),
        (2, "云涌"),
        (3, "尾声"),
    ]
    assert all("第一卷" not in c["content"] for c in chapters)


@pytest.mark.unit
def test_volume_and_chapter_on_same_line():
    text = f"第一卷 初入江湖 第一章 下山\n{BODY}\n第一卷 初入江湖 第二章 遇险\n{BODY}"

    chapters = split_novel_text(text)

    assert [(c["chapter_number"], c["title"]) for c in chapters] == [(1, "下山"), (2, "遇险")]


@pytest.mark.unit
def test_text_before_first_heading_becomes_prologue():
    chapters = split_novel_text(f"{BODY}\n第一章 开始\n{BODY}")

    assert [c["title"] for c in chapters] == ["序章", "开始"]
    assert chapters[0]["content"] == BODY


@pytest.mark.unit
def test_short_chapters_are_merged_not_dropped():
    text = f"第一章 开始\n{BODY}\n第二章 请假条\n今天停更一天\n第三章 继续\n{BODY}"

    chapters = split_novel_text(text)

    assert [c["chapter_number"] for c in chapters] == [1, 3]
    assert "第二章 请假条" in chapters[0]["content"]
    assert "今天停更一天" in chapters[0]["content"]


@pytest.mark.unit
def test_short_first_chapter_merges_forward():
    chapters = split_novel_text(f"第一章 短\n很短\n第二章 正文\n{BODY}")

    assert len(chapters) == 1
    assert chapters[0]["chapter_number"] == 2
    assert chapters[0]["content"].startswith("第一章 短\n很短")


@pytest.mark.unit
def test_short_text_without_headings_becomes_single_piece():
    text = BODY * 10
    chapters = split_novel_text(text)
    assert len(chapters) == 1
    assert chapters[0]["chapter_number"] == 1
    assert chapters[0]["title"] == SINGLE_PIECE_TITLE
    assert chapters[0]["content"] == text
    assert analyze_novel_bytes(text.encode("utf-8")).chapter_count == 1
    assert split_novel_text("太短了") == []


@pytest.mark.unit
def test_short_story_chinese_numeral_bare_numeric_and_pov_headings():
    cn_text = f"一、开局\n{BODY}\n二、反转\n{BODY}\n【男主视角】\n{BODY}"
    cn_chapters = split_novel_text(cn_text)
    assert [(c["chapter_number"], c["title"]) for c in cn_chapters] == [
        (1, "开局"),
        (2, "反转"),
        (3, "男主视角"),
    ]

    bare_text = "导语先抛冲突，后面一节一节推进。" * 8 + f"\n1\n{BODY}\n2\n{BODY}\n3\n{BODY}"
    bare_chapters = split_novel_text(bare_text)
    assert [(c["chapter_number"], c["title"]) for c in bare_chapters] == [
        (0, "序章"),
        (1, "第1节"),
        (2, "第2节"),
        (3, "第3节"),
    ]

    # Stray non-sequential numbers inside body text must not trigger bare numeric splitting.
    stray = f"{BODY}\n2026\n{BODY}\n500\n{BODY}"
    stray_chapters = split_novel_text(stray)
    assert len(stray_chapters) == 1
    assert stray_chapters[0]["title"] == SINGLE_PIECE_TITLE


# Episode lines are chapters only when the text has no other heading. The browser
# pins the same cases in apps/web/src/lib/__tests__/novelChapterSplit.test.ts.
# (text, (number, title) of every entry, chapters without front matter)
_CAST = "人物小传：林晚，二十五岁，外冷内热，回城只为查清当年的真相。" * 5
_EPISODES = f"第1集 重逢\n{BODY}\n第2集 真相\n{BODY}\n第3集 远行\n{BODY}\n第4集 归来\n{BODY}"
_EPISODE_TITLES = [(1, "重逢"), (2, "真相"), (3, "远行"), (4, "归来")]
_CONTENTS = "第1集 重逢\n第2集 真相\n第3集 远行\n第4集 归来"
EPISODE_CASES = [
    pytest.param(_EPISODES, _EPISODE_TITLES, 4, id="titled"),
    pytest.param(
        f"第 1 集\n{BODY}\n第　二　集：真相\n{BODY}\n【第3集】\n{BODY}\n### 第４集（上）\n{BODY}",
        [(1, "第1集"), (2, "真相"), (3, "第3集"), (4, "（上）")], 4, id="spaced_and_decorated",
    ),
    pytest.param(f"第 1 章 重逢\n{BODY}\n第　二　章：真相\n{BODY}", [(1, "重逢"), (2, "真相")], 2, id="spaced_chapters"),
    pytest.param(f"第1集 第一次见面\n{BODY}\n第2集 第二天\n{BODY}", [(1, "第一次见面"), (2, "第二天")], 2, id="title_starts_with_ordinal"),
    pytest.param(f"{_CAST}\n{_EPISODES}", [(0, "序章"), *_EPISODE_TITLES], 4, id="front_matter"),
    pytest.param(f"第1集 重逢\n{BODY}\n第2集 预告\n下集更精彩\n第3集 远行\n{BODY}", [(1, "重逢"), (3, "远行")], 2, id="short_episode_merges"),
    pytest.param(f"第1集 重逢\n{BODY}\n第1集 完\n第2集 真相\n{BODY}\n第2集完\n第3集 远行\n{BODY}", _EPISODE_TITLES[:3], 3, id="end_marks"),
    pytest.param(
        f"第一部 旧城\n第1集 重逢\n{BODY}\n第一卷\n第2集 真相\n{BODY}\n第二部 第3集 远行\n{BODY}",
        _EPISODE_TITLES[:3], 3, id="parts_stay_volumes",
    ),
    pytest.param(f"第1集 重逢\n{BODY}\n第1集 重逢\n{BODY}\n第2集 真相\n{BODY}", [(1, "重逢"), (1, "重逢"), (2, "真相")], 3, id="repeated_number"),
    pytest.param(f"目录\n{_CONTENTS}\n\n{_EPISODES}", _EPISODE_TITLES, 4, id="contents"),
    pytest.param(f"{_CONTENTS}\n{_CAST}\n{_EPISODES}", [(0, "序章"), *_EPISODE_TITLES], 4, id="contents_then_cast"),
    pytest.param(
        f"第一集 重逢\n第０２集 真相\n第３集 远行\n第四集 归来\n{_CAST}\n{_EPISODES}",
        [(0, "序章"), *_EPISODE_TITLES], 4, id="contents_with_other_numerals",
    ),
    # A comma or full stop in the title: the other episodes must leave room for it.
    pytest.param(
        f"第1集 重逢\n{BODY}\n第二集 风起，云涌\n{BODY}\n第3集：她走了。\n{BODY}\n第4集 归来\n{BODY}",
        [(1, "重逢"), (2, "风起，云涌"), (3, "她走了。"), (4, "归来")], 4, id="comma_titles",
    ),
    pytest.param(f"第1集 雾港，旧信\n{BODY}\n第2集 真相\n{BODY}", [(1, "雾港，旧信"), (2, "真相")], 2, id="comma_in_first_title"),
    pytest.param(
        f"第1集 雾港，旧信\n{BODY}\n第2集 真相\n{BODY}\n第3集 远行，归来\n{BODY}",
        [(1, "雾港，旧信"), (2, "真相"), (3, "远行，归来")], 3, id="comma_in_last_title_like_another",
    ),
    pytest.param(
        f"第1集 雾港，旧信\n第2集 真相\n第3集 远行，归来\n\n第1集 雾港，旧信\n{BODY}\n第2集 真相\n{BODY}\n第3集 远行，归来\n{BODY}",
        [(1, "雾港，旧信"), (2, "真相"), (3, "远行，归来")], 3, id="comma_titles_with_contents",
    ),
    pytest.param(
        f"第1集 重逢\n第2集 真相\n第3集 远行，归来\n\n第1集 重逢\n{BODY}\n第2集 真相\n{BODY}\n第3集 远行，归来\n{BODY}",
        [(1, "重逢"), (2, "真相"), (3, "远行，归来")], 3, id="comma_in_last_title_named_by_contents",
    ),
    pytest.param(
        f"第1集 重逢\n{BODY}\n第2集 风起，云涌\n{BODY}\n第2集 完\n第3集 远行\n{BODY}",
        [(1, "重逢"), (2, "风起，云涌"), (3, "远行")], 3, id="comma_title_with_end_mark",
    ),
    *[
        pytest.param(
            f"第1集 重逢\n{BODY}\n{line}\n{BODY}\n第2集 真相\n{BODY}\n第4集 归来\n{BODY}",
            [(1, "重逢"), (2, "真相"), (4, "归来")], 3, id=f"between_episodes_{line}",
        )
        for line in ("第一集 他看完了，没有说话", "第2集 他看完了，没有说话", "第3集 他看完了，没有说话。")
    ],
    pytest.param(
        f"第1集 重逢\n{BODY}\n第2集 他看完了，没有说话\n{BODY}\n第2集 风起，云涌\n{BODY}\n第3集 远行\n{BODY}",
        [(1, "重逢"), (3, "远行")], 2, id="two_lines_for_one_gap",
    ),
    pytest.param(
        f"第1集 重逢\n{BODY}\n第2集 真相\n{BODY}\n第3集 他看完了，没有说话\n{BODY}",
        [(1, "重逢"), (2, "真相")], 2, id="nothing_proves_the_last_one",
    ),
    pytest.param(f"第1集 雾港，旧信\n{BODY}\n第2集 风起，云涌\n{BODY}", [(1, "全文")], 1, id="only_comma_titles"),
    # Any other heading keeps the episodes as volumes.
    pytest.param(
        f"第1集 旧城\n第一章 重逢\n{BODY}\n第二章 真相\n{BODY}\n第2集 新城\n第三章 远行\n{BODY}",
        _EPISODE_TITLES[:3], 3, id="chapters_win",
    ),
    pytest.param(f"第1集\n1\n{BODY}\n2\n{BODY}\n第2集\n3\n{BODY}", [(1, "第1节"), (2, "第2节"), (3, "第3节")], 3, id="bare_numeric_wins"),
    # Volumes and parts alone are not chapters, and sentences are not episodes.
    pytest.param(f"第一卷 旧城\n{BODY}\n第二部 新城\n{BODY}", [(1, "全文")], 1, id="volumes_only"),
    *[
        pytest.param(f"{BODY}\n{line}\n{BODY}", [(1, "全文")], 1, id=line)
        for line in (
            "第三集团军连夜出发", "第一集里他始终没有露面", "第一集、第二集他都看过", "第1集-第3集 剧情梗概",
            "第一集 他看完了，没有说话", "“第一集”", "第一集？",
        )
    ],
]


@pytest.mark.unit
@pytest.mark.parametrize(("text", "entries", "total"), EPISODE_CASES)
def test_episode_lines_are_chapters_only_without_other_headings(text, entries, total):
    whole = split_novel_text(text)
    assert [(c["chapter_number"], c["title"]) for c in whole] == entries

    kept = truncate_novel_text(text, 3)
    assert (kept.total_chapters, kept.kept_chapters) == (total, min(total, 3))
    assert split_novel_text(kept.text, heading_lines=kept.heading_lines) == whole[
        : len(entries) - total + kept.kept_chapters
    ]


def _with_scenes(*scenes_per_episode: int) -> str:
    """Episodes whose scenes are bare numbers starting again at 1."""
    return "\n".join(
        f"第{episode}集\n" + "\n".join(f"{scene}\n{BODY}" for scene in range(1, scenes + 1))
        for episode, scenes in enumerate(scenes_per_episode, start=1)
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("text", "titles"),
    [
        # The whole script restarts too often to be split by scene, its first three episodes do not.
        pytest.param(_with_scenes(3, 1, 1, 1, 1), ["第1集", "第2集", "第3集"], id="episodes"),
        # The whole text counts on, its first three sections do not.
        pytest.param(_with_scenes(1, 1, 6), ["第1节", "第1节", "第1节"], id="bare_numeric"),
    ],
)
def test_a_cut_text_keeps_the_split_of_the_whole(text, titles):
    kept = truncate_novel_text(text, 3)

    chapters = split_novel_text(kept.text, heading_lines=kept.heading_lines)

    assert [chapter["title"] for chapter in chapters] == titles
    assert chapters == split_novel_text(text)[:3]
    assert split_novel_text(kept.text) != chapters


@pytest.mark.unit
@pytest.mark.parametrize("recorded", [(), [999], [-1], ["0"], [True], [[0]], [0, 1, 2]])
def test_unusable_recorded_heading_lines_are_ignored(recorded):
    text = truncate_novel_text(_with_scenes(3, 1, 1, 1, 1), 3).text

    assert split_novel_text(text, heading_lines=recorded) == split_novel_text(text)
    assert split_novel_text(f"第一章 甲\n{text}", heading_lines=recorded) == split_novel_text(f"第一章 甲\n{text}")


@pytest.mark.unit
def test_long_screenplay_is_accepted_and_oversized_episodes_are_split():
    scene = "\n".join("1-1 日 内 客厅\n林晚推门进来，屋里没有人。" * 40 for _ in range(40))
    assert len(scene) > SINGLE_PIECE_MAX_CHARACTERS

    chapters = split_novel_text(f"第1集 重逢\n{scene}\n第2集\n{BODY}")

    parts = len(chapters) - 1
    assert parts > 1
    assert [c["title"] for c in chapters[:-1]] == [f"重逢（{i}/{parts}）" for i in range(1, parts + 1)]
    assert all(len(c["content"]) <= MAX_CHAPTER_CHARACTERS for c in chapters)
    assert [c["chapter_number"] for c in chapters] == list(range(1, parts + 2))
    assert chapters[-1]["title"] == "第2集"


@pytest.mark.unit
def test_undecodable_bytes_raise():
    with pytest.raises(NovelDecodeError):
        decode_novel_bytes(bytes([0x81, 0x30, 0xFF, 0xFF]) * 20)


@pytest.mark.unit
def test_worker_decodes_every_file_the_upload_accepts(tmp_path):
    """Short, repetitive GBK text gets a low-confidence guess; both sides must agree."""
    text = f"第一章 开始\n{BODY}\n第二章 继续\n{BODY}"
    data = text.encode("gbk")
    path = tmp_path / "short_gbk.txt"
    path.write_bytes(data)

    analysis = analyze_novel_bytes(data)
    worker_text, worker_encoding = read_novel_text(str(path))
    parsed = parse_novel_chapters(str(path))
    # Stage0 passes the encoding it decoded with back into the parser.
    parsed_with_encoding = parse_novel_chapters(str(path), worker_encoding)

    assert worker_text == text
    assert worker_encoding == analysis.encoding
    assert analysis.chapter_count == parsed["total_chapters"] == 2
    assert parsed_with_encoding["chapters"] == parsed["chapters"]


@pytest.mark.unit
def test_truncation_keeps_exactly_the_first_chapters_the_worker_would_split():
    """免费试拆在章节标题处截断：截断后的文本重新切分，前 N 章与整本切分完全一致。"""
    text = "\r\n".join(
        [
            BODY,  # front matter: becomes 序章, not counted
            "第一卷 风起",
            "第一章 开始",
            BODY,
            "第二章 请假条",
            "今天停更一天",  # short: merged into 第一章
            "第三章 继续",
            BODY,
            "第四章 远行",
            BODY,
            "第二卷 云涌",  # volume line right before the cut
            "第五章 归来",
            BODY,
        ]
    )
    whole = split_novel_text(text)
    assert len(whole) == 5

    kept = truncate_novel_text(text, 3)

    assert kept.truncated
    assert (kept.total_chapters, kept.kept_chapters) == (4, 3)
    assert split_novel_text(kept.text) == whole[:4]
    assert "第五章" not in kept.text


# Untitled text before the first heading is not a chapter. The browser pins the
# same cases in apps/web/src/lib/__tests__/novelChapterSplit.test.ts.
# (text, total chapters, kept chapters under a limit of 3, entries in the kept split)
_THREE = f"第一章 甲\n{BODY}\n第二章 乙\n{BODY}\n第三章 丙\n{BODY}"
FRONT_MATTER_CASES = [
    pytest.param(f"{BODY}\n{_THREE}\n第四章 丁\n{BODY}", 4, 3, 4, id="front_matter"),
    pytest.param(f"{BODY}\n{_THREE}", 3, 3, 4, id="front_matter_and_exactly_three"),
    pytest.param(f"{BODY}\n第一章 甲\n{BODY}", 1, 1, 2, id="front_matter_and_short_book"),
    pytest.param(f"书名\n作者\n{_THREE}\n第四章 丁\n{BODY}", 4, 3, 3, id="short_front_matter_merges_forward"),
    pytest.param(f"序章\n{BODY}\n{_THREE}", 4, 3, 3, id="written_prologue_counts"),
    pytest.param(f"Prologue\n{BODY}\nChapter 1\n{BODY}\nChapter 2\n{BODY}", 2, 2, 3, id="unrecognised_heading_is_front_matter"),
    pytest.param(f"{BODY}\n楔子\n{BODY}\n{_THREE}", 4, 3, 4, id="front_matter_before_written_prologue"),
    pytest.param(f"{BODY}\n1\n{BODY}\n2\n{BODY}\n3\n{BODY}\n4\n{BODY}", 4, 3, 4, id="bare_numeric"),
    pytest.param(BODY, 1, 1, 1, id="no_headings"),
    pytest.param(f"{BODY}\n第一章 请假条\n今天停更一天", 1, 1, 1, id="only_front_matter_is_long_enough"),
]


@pytest.mark.unit
@pytest.mark.parametrize(("text", "total", "kept_chapters", "entries"), FRONT_MATTER_CASES)
def test_front_matter_does_not_use_up_a_chapter(text, total, kept_chapters, entries):
    kept = truncate_novel_text(text, 3)

    assert (kept.total_chapters, kept.kept_chapters) == (total, kept_chapters)
    split = split_novel_text(kept.text)
    assert split == split_novel_text(text)[:entries]
    assert len(split) == entries
    assert len(split) - front_matter_entries(split) == kept_chapters


@pytest.mark.unit
def test_front_matter_entries_covers_oversized_parts_but_not_a_book_without_headings():
    oversized = "\n".join("超长的正文内容测试。" * 20 for _ in range(130))
    assert len(oversized) > MAX_CHAPTER_CHARACTERS

    with_heading = split_novel_text(f"{oversized}\n第一章 甲\n{BODY}")
    assert front_matter_entries(with_heading) == len(with_heading) - 1 > 1

    one_piece = split_novel_text(oversized)
    assert len(one_piece) > 1
    assert front_matter_entries(one_piece) == 0
    assert front_matter_entries([]) == 0


@pytest.mark.unit
def test_truncation_leaves_short_books_untouched():
    text = f"第一章 开始\n{BODY}\n第二章 继续\n{BODY}"

    kept = truncate_novel_text(text, 20)

    assert not kept.truncated
    assert kept.text == text
    assert (kept.total_chapters, kept.kept_chapters) == (2, 2)
    assert truncate_novel_text(BODY, 20).total_chapters == 1
    assert truncate_novel_text("太短了", 20).total_chapters == 0


# Whitespace where Python and JavaScript differ (str.strip vs trim, re "." vs
# JS "."). apps/web/src/lib/__tests__/novelChapterSplit.test.ts pins the same
# cases, so the browser pre-check counts the chapters the server will split.
@pytest.mark.unit
@pytest.mark.parametrize(
    ("middle", "expected"),
    [
        ("﻿第二章 继续", 1),  # str.strip keeps U+FEFF: body text
        ("第二章 标 题", 2),  # Python "." matches U+2028
        ("2. 标 题", 2),
        ("\x1c第二章 继续\x1f", 2),  # str.strip removes \x1c-\x1f
        ("\x85第二章 继续", 2),
        ("第二章\x85继续", 2),
    ],
)
def test_heading_whitespace_parity_cases(middle, expected):
    text = f"第一章 开始\n{BODY}\n{middle}\n{BODY}"

    assert len(split_novel_text(text)) == expected


@pytest.mark.unit
def test_stripped_control_characters_do_not_count_toward_chapter_length():
    text = f"第一章 开始\n{BODY}\n第二章 继续\n{'字' * 99}\x1c\n第三章 末\n{BODY}"

    # 99 characters after strip: merged into 第一章.
    assert len(split_novel_text(text)) == 2


@pytest.mark.unit
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("§§§第一章 标题", (1, "标题")),
        ("§§§第一章 标题 §§§", (1, "标题")),
        ("§第二章 归来§", (2, "归来")),
        ("# 第一章 开始", (1, "开始")),
        ("### 第一章 标题 ###", (1, "标题")),
        ("### Chapter 1", (1, "")),
        ("### Chapter 12: The Gate ###", (12, "The Gate")),
        ("☆、第一章 标题", (1, "标题")),
        ("★. 第十二章 破晓", (12, "破晓")),
        ("◆ 第一章 启程", (1, "启程")),
        ("*** 第一章 标题 ***", (1, "标题")),
        ("--- 第一章 标题 ---", (1, "标题")),
        ("=== 第一章 标题 ===", (1, "标题")),
        ("**第一章 标题**", (1, "标题")),
        ("__第一章 标题__", (1, "标题")),
        ("### **第一章 标题**", (1, "标题")),
        ("正文 第一章 标题", (1, "标题")),
        ("正文 第12章", (12, "")),
        ("正文：第三章 风起", (3, "风起")),
        ("《第一章》标题", (1, "标题")),
        ("《第一章 标题》", (1, "标题")),
        ("【第一章 标题】", (1, "标题")),
        ("「第一章」标题", (1, "标题")),
        ("『第一章』标题", (1, "标题")),
        ("[第一章] 标题", (1, "标题")),
        ("【第一章】【标题】", (1, "【标题】")),
        ("第一卷 《第二章》 少年", (2, "少年")),
        ("第一章 喵~", (1, "喵~")),
        ("第一章 C#", (1, "C#")),
    ],
)
def test_decorative_heading_markers_and_wrappers(line, expected):
    assert extract_chapter_number(line) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "line",
    [
        "“第一章很好看”",
        "‘第一章很好看’",
        '"第一章很好看"',
        "'第一章很好看'",
        "\ufeff第二章 继续",
        "\ufeff§§§第二章 继续",
        "《第一章的秘密",
        "【第一章》标题",
        "**第一章的内容他早就背熟了。**",
        "§§§第一章 标题。",
        "***",
        "===",
        "§§§",
        "正文内容第一章节选，这里超过四十个字" + "继续写下去" * 10,
    ],
)
def test_decorative_heading_negative_cases_stay_body_text(line):
    assert extract_chapter_number(line)[0] == 0


@pytest.mark.unit
def test_section_marker_book_and_decorated_volumes_split_cleanly():
    text = "\n".join(
        [
            "§§§第一卷 初入江湖",
            "§§§第一章 下山",
            BODY,
            "### 第二章 遇险 ###",
            BODY,
            "☆、第三章 破局",
            BODY,
            "正文 第四章 归来",
            BODY,
        ]
    )

    chapters = split_novel_text(text)

    assert [(c["chapter_number"], c["title"]) for c in chapters] == [
        (1, "下山"),
        (2, "遇险"),
        (3, "破局"),
        (4, "归来"),
    ]
    assert all("第一卷" not in c["content"] for c in chapters)


@pytest.mark.unit
def test_oversized_chapter_splits_on_paragraph_boundaries_with_monotonic_numbers():
    paragraph = "他推开门，院子里的雪已经积了半尺深，远处传来钟声，风吹过屋檐发出低沉的呜咽声。" * 5
    # ~25,000 chars across ~125 paragraphs -> should split into balanced ~5k-6k parts.
    oversized_body = "\n".join(f"第{i}段：{paragraph}" for i in range(125))
    assert len(oversized_body) > MAX_CHAPTER_CHARACTERS

    text = f"第一章 开端\n{BODY}\n第二章 巨章\n{oversized_body}\n第三章 尾声\n{BODY}"
    chapters = split_novel_text(text)

    assert len(chapters) > 3
    # First and last normal chapters stay intact.
    assert chapters[0]["title"] == "开端"
    assert chapters[0]["chapter_number"] == 1
    assert chapters[-1]["title"] == "尾声"

    middle = chapters[1:-1]
    total_parts = len(middle)
    assert total_parts >= 4
    assert [c["title"] for c in middle] == [
        f"巨章（{idx}/{total_parts}）" for idx in range(1, total_parts + 1)
    ]
    for seg in middle:
        assert len(seg["content"]) <= MAX_CHAPTER_CHARACTERS
        # Paragraph boundaries preserved: every segment starts with "第" and ends with "。".
        assert seg["content"].startswith("第")
        assert seg["content"].endswith("。")

    # Strictly monotonically increasing chapter numbers across the whole book.
    numbers = [c["chapter_number"] for c in chapters]
    assert numbers == sorted(numbers)
    assert len(set(numbers)) == len(numbers)
    assert chapters[-1]["chapter_number"] > middle[-1]["chapter_number"]


@pytest.mark.unit
def test_oversized_single_line_falls_back_to_sentence_and_hard_boundaries():
    sentence = "风雪压低了屋檐，火塘里的木炭噼啪作响，他没有回头。"
    long_sentence_line = sentence * 1_000  # 25,000 chars, single line with "。"
    assert "\n" not in long_sentence_line
    assert len(long_sentence_line) > MAX_CHAPTER_CHARACTERS

    chapters_sent = split_novel_text(f"第一章 无换行长章\n{long_sentence_line}")
    assert len(chapters_sent) >= 4
    assert all(len(c["content"]) <= MAX_CHAPTER_CHARACTERS for c in chapters_sent)
    assert all(c["content"].endswith("。") for c in chapters_sent)
    assert "".join(c["content"] for c in chapters_sent) == long_sentence_line

    hard_line = "字" * 25_000  # 25,000 chars, no newlines and no punctuation
    chapters_hard = split_novel_text(f"第一章 无标点长章\n{hard_line}")
    assert len(chapters_hard) >= 4
    assert all(len(c["content"]) <= MAX_CHAPTER_CHARACTERS for c in chapters_hard)
    assert "".join(c["content"] for c in chapters_hard) == hard_line
    assert max(len(c["content"]) for c in chapters_hard) <= TARGET_SUBCHAPTER_CHARACTERS


@pytest.mark.unit
def test_chapter_at_exact_max_characters_boundary_is_not_split():
    exact_body = "字" * MAX_CHAPTER_CHARACTERS
    chapters = split_novel_text(f"第一章 边界\n{exact_body}")

    assert len(chapters) == 1
    assert chapters[0]["title"] == "边界"
    assert len(chapters[0]["content"]) == MAX_CHAPTER_CHARACTERS


@pytest.mark.unit
def test_oversized_text_without_headings_still_yields_no_chapters():
    oversized = "正文内容。" * ((SINGLE_PIECE_MAX_CHARACTERS // 5) + 10)
    assert len(oversized) > SINGLE_PIECE_MAX_CHARACTERS
    assert split_novel_text(oversized) == []
    assert truncate_novel_text(oversized, 3).total_chapters == 0

    # Invalid Chinese numerals ("一一、...") and fullwidth bare digits ("１") must not be treated as headings
    invalid_cn = f"一一、不是有效章节\n{BODY}\n百十、也不是\n{BODY}"
    assert len(split_novel_text(invalid_cn)) == 1
    assert split_novel_text(invalid_cn)[0]["title"] == SINGLE_PIECE_TITLE
    fullwidth_bare = f"１\n{BODY}\n２\n{BODY}"
    assert len(split_novel_text(fullwidth_bare)) == 1
    assert split_novel_text(fullwidth_bare)[0]["title"] == SINGLE_PIECE_TITLE


@pytest.mark.unit
def test_truncate_novel_text_does_not_subsplit_oversized_chapters_for_free_trial():
    oversized_body = "\n".join("长章正文内容测试。" * 20 for _ in range(130))
    assert len(oversized_body) > MAX_CHAPTER_CHARACTERS
    text = f"第一章 超长章\n{oversized_body}\n第二章 正常章\n{BODY}"

    # Free-trial truncation keeps whole chapters intact so the API refuses >15k chars.
    kept = truncate_novel_text(text, 3)
    assert kept.total_chapters == 2
    assert kept.kept_chapters == 2
    assert not kept.truncated
    assert len(kept.text) > MAX_CHAPTER_CHARACTERS

    # While paid split_novel_text sub-splits the oversized chapter into balanced segments.
    paid = split_novel_text(text)
    assert len(paid) > 2
    assert all(len(c["content"]) <= MAX_CHAPTER_CHARACTERS for c in paid)


@pytest.mark.unit
def test_importing_novel_text_defers_chardet_and_cn2an():
    import subprocess
    import sys
    from pathlib import Path

    server_root = Path(__file__).resolve().parents[2]
    script = """
import sys
import services.material.novel_text as nt
assert "chardet" not in sys.modules, "chardet must be lazy-imported"
assert "cn2an" not in sys.modules, "cn2an must be lazy-imported"
assert nt.chinese_num_to_int("42") == 42
assert "cn2an" not in sys.modules
assert nt.decode_novel_bytes(b"\\xef\\xbb\\xbfhello") == ("hello", "utf-8-sig")
assert "chardet" not in sys.modules
assert nt.chinese_num_to_int("十二") == 12
assert "cn2an" in sys.modules
text, enc = nt.decode_novel_bytes("第一章 开端\\n".encode("gbk"))
assert "第一章" in text and enc
assert "chardet" in sys.modules
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(server_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
