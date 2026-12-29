"""Chapter headings of uploaded manuscripts: which lines divide the text, and that no text is lost."""

import pytest

from services.manuscript_split import split_lone_heading, split_manuscript


def _headings(text: str) -> list[str]:
    return [section.heading.label if section.heading else "" for section in split_manuscript(text)]


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["第 1 章 开端", "第 2 章 发展"], None),
        (["【第1章】开端", "【第2章 发展】"], ["第1章 开端", "第2章 发展"]),
        (["## 第1章 开端", "**第2章 发展**"], ["第1章 开端", "第2章 发展"]),
        (["正文 第1章 开端", "正文 第2章"], ["第1章 开端", "第2章"]),
        (["第1集 开端", "第2集 发展"], None),
        (["第一章陨落的天才", "第二章斗之气"], None),
        (["第1章 他来了。", "第2章 真的吗？"], None),
        (["第一章他来了。", "第二章她走了。"], None),
        (["第１章　开端", "第２章　发展"], None),
        (["第一回 甲", "第二回 乙"], None),
        (["第1節", "第2節"], None),
        (["1. First", "2. Second"], None),
        (["卷一 风起", "卷二 云涌"], None),
        (["Chapter 1 A", "CHAPTER 2: B", "Epilogue"], None),
        (["제1화 시작", "제2화 끝"], None),
        (["Chương 1", "Chương 2: B"], None),
        (["楔子", "第一章 甲", "番外一 乙", "后记"], None),
    ],
)
def test_common_ways_to_write_a_heading_divide_the_text(lines, expected):
    text = "\n".join(f"{line}\n\n　　海上起雾。\n　　灯塔熄了。\n" for line in lines)
    sections = split_manuscript(text)
    assert [section.heading.label for section in sections] == (expected or lines)
    assert {section.text for section in sections} == {"　　海上起雾。\n　　灯塔熄了。"}


@pytest.mark.parametrize(
    "line",
    [
        "1. 买菜",
        "第一节课上，老师没有来。",
        "第三章的内容他还没想好，于是停笔。",
        "第二回合开始了",
        "番外的事以后再说",
        "第一卷录像带",
        "第2集",
    ],
)
def test_a_line_inside_a_chapter_stays_in_it(line):
    text = f"第1章 甲\n前文\n{line}\n后文\n第2章 乙\n正文"
    assert [section.text for section in split_manuscript(text)] == [f"前文\n{line}\n后文", "正文"]


def test_a_list_is_not_a_book():
    assert split_manuscript("要买的东西\n1. 米\n2. 面\n3. 油\n") == []


def test_a_table_of_contents_is_text_not_chapters():
    contents = "目录\n第一卷 风起\n第一章 甲 …… 1\n第二章 乙 …… 9\n第二卷 云涌\n第三章 丙 …… 20"
    text = f"书名\n{contents}\n\n第一卷 风起\n第一章 甲\n一\n第二章 乙\n二\n第二卷 云涌\n第三章 丙\n三"
    sections = split_manuscript(text)
    assert _headings(text) == ["", "第一章 甲", "第二章 乙", "第三章 丙"]
    assert [section.text for section in sections] == [
        f"书名\n{contents}", "第一卷 风起\n\n一", "二", "第二卷 云涌\n\n三",
    ]


def test_a_contents_list_does_not_swallow_the_first_chapter_of_volumes_that_restart():
    volumes = "第一卷 A\n第1章\n{}第2章\n{}第二卷 B\n第1章\n{}第2章\n{}"
    text = volumes.format("", "", "", "") + "\n" + volumes.format("一\n", "二\n", "三\n", "四\n")
    assert [section.text for section in split_manuscript(text)][1:] == [
        "第一卷 A\n\n一", "二", "第二卷 B\n\n三", "四",
    ]


def test_a_volume_line_opens_the_chapter_below_it():
    text = "第一卷 风起\n第1章\n一\n第一卷 完\n\n第二卷 云涌\n\n第2章\n二\n第三卷 潮落 第3章 丙\n三\n第三卷 潮落 第4章\n四"
    assert [section.text for section in split_manuscript(text)] == [
        "第一卷 风起\n\n一\n第一卷 完", "第二卷 云涌\n\n二", "第三卷 潮落\n\n三", "四",
    ]


def test_every_line_is_kept_once_and_in_order():
    text = (
        "书名：灯塔\n内容简介\n目录\n第1章 甲\n第2章 乙\n第3章 丙\n\n第一卷 风起\n\n【第1章】甲\n　　一\n\n1. 清单\n"
        "第一节\n二\n第二卷\n卷首语\n## 第2章 乙\n第1集\n三\n第 3 章 丙\n番外 丁\n四\n第二卷 完"
    )
    lines = [line for line in text.splitlines() if line.strip()]
    raw = "\n".join(section.raw for section in split_manuscript(text))
    assert [line for line in raw.splitlines() if line.strip()] == lines


def test_a_lone_heading_is_taken_off_only_a_chapter():
    heading, text = split_lone_heading("第3章 归来\n\n　　正文")
    assert (heading.number, text) == (3, "　　正文")
    assert split_lone_heading("后记") is None
    assert split_lone_heading("1. 买菜\n2. 做饭") is None


@pytest.mark.parametrize(
    ("label", "expected"),
    [("第1章 1号楼", "第12章 1号楼"), ("第一章 一", "第十二章 一"), ("第001章", "第012章"), ("Chapter 1: 1", "Chapter 12: 1")],
)
def test_a_new_number_is_written_the_way_the_author_writes_numbers(label, expected):
    heading = split_manuscript(f"{label}\na\n{label}\nb")[0].heading
    assert heading.renumbered(12).label == expected
