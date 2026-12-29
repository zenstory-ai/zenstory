"""Chapter headings of uploaded manuscripts: which lines divide the text, and that no text is lost."""

import pytest

from services.manuscript_split import renumber_chapters, split_lone_heading, split_manuscript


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


def _numbered(*headings: str) -> str:
    return "".join(f"{heading}\n{'海上起雾，灯塔熄了。' * 5}\n" for heading in headings)


CHAPTERS = _numbered("第一章 甲", "第二章 乙", "第三章 丙")
CHAPTER_TITLES = ["第一章 甲", "第二章 乙", "第三章 丙"]
LIST = "1. 米\n2. 面\n3. 油\n"


def _titles_after_import(text: str) -> list[str]:
    headings = [section.heading for section in split_manuscript(text)]
    return [heading.label for heading in renumber_chapters(headings, ()) if heading]


@pytest.mark.parametrize(
    "marker",
    ["——第{}章完——", "【第{}章 完】", "*** 第{}章 完 ***", "《第{}章》完", "第{}章 完", "第{}章完", "第{}章（完）", "（第{}章 完）"],
)
def test_a_line_that_closes_a_chapter_is_not_the_next_one(marker):
    text = "".join(_numbered(title) + marker.format(title[1]) + "\n" for title in CHAPTER_TITLES)
    assert _titles_after_import(text) == CHAPTER_TITLES
    assert marker.format("二") in split_manuscript(text)[1].text


@pytest.mark.parametrize(
    "stray",
    [
        "第三章晚上八点更新",
        "- 第1章 改了错字\n- 第2章 补了伏笔",
        "——第一章写得真好！",
        "《第一章》",
        "Chapter 1 is where it all began, she said.",
    ],
)
def test_a_line_about_a_chapter_does_not_shift_the_numbers(stray):
    text = CHAPTERS.replace("第三章 丙", f"{stray}\n第三章 丙")
    assert _titles_after_import(text) == CHAPTER_TITLES
    assert split_manuscript(text)[1].text.endswith(stray)


@pytest.mark.parametrize(
    ("headings", "strays"),
    [
        (["1. 甲", "2. 乙", "3. 丙"], ["第一节课下课了", "第二节课是数学"]),
        (["1. 甲", "2. 乙", "3. 丙"], ["第一场雪落下时", "第二场雪落下时"]),
        (["第一回 甲", "第二回 乙", "第三回 丙"], ["第一章 总纲", "第二章 心法"]),
        (["1. 시작", "2. 결승", "3. 끝"], ["9회 말 투아웃 만루였다.", "3장 남았다."]),
        (["1. A", "2. B", "3. C"], ["Chapter 3 was the hardest to write.", "Chapter 4 never came."]),
    ],
)
def test_a_few_lines_of_another_kind_do_not_replace_the_books_headings(headings, strays):
    first, second, third = (_numbered(heading) for heading in headings)
    text = f"{first}{strays[0]}\n后文\n{second}{strays[1]}\n后文\n{third}"
    assert _titles_after_import(text) == headings


@pytest.mark.parametrize(
    "text",
    [
        _numbered("第12章 决赛", "第一场比赛开始了！", "第二场比赛开始了！"),
        _numbered("第一场雪下了整整一夜。", "第二场雪来得更早。"),
        _numbered("第一节课上完了", "第二节课开始了"),
    ],
)
def test_a_single_chapter_is_not_cut_at_its_sentences(text):
    assert split_manuscript(text) == []


@pytest.mark.parametrize(
    "contents",
    [
        "目录\n第一章 甲\n第二章 乙\n第三章 丙\n第四章 丁\n第五章 戊\n",
        "目录\n第一章 甲\n第一节 a\n第二节 b\n第二章 乙\n第一节 c\n第三章 丙\n",
        "大纲\n第一章 甲\n起雾。\n第二章 乙\n灯灭。\n第三章 丙\n天亮。\n",
        "目录\n第一章\t3\n第二章\t9\n第三章\t20\n",
        "目录\n第一章 甲\n第二章 乙\n第三章 丙\n作者的话：" + "谢谢各位。" * 60 + "\n",
    ],
)
def test_contents_that_differ_from_the_book_do_not_shift_the_numbers(contents):
    sections = split_manuscript(contents + CHAPTERS)
    assert sections[0].heading is None and sections[0].text == contents.strip()
    assert _titles_after_import(contents + CHAPTERS) == CHAPTER_TITLES


def test_contents_with_a_prologue_and_page_numbers():
    text = "目录\n序章\t1\n第一章 甲\t3\n第二章 乙\t9\n后记\t30\n" + _numbered("序章", "第一章 甲", "第二章 乙", "后记")
    assert _titles_after_import(text) == ["序章", "第一章 甲", "第二章 乙", "后记"]


@pytest.mark.parametrize("again", ["{0}\n{0}", "{0}\n\n　　{0}", "第{1}章\n{0}"])
def test_a_title_repeated_below_itself_is_one_chapter(again):
    text = "".join(again.format(title, title[1]) + "\n正文\n" for title in CHAPTER_TITLES)
    assert _titles_after_import(text) == CHAPTER_TITLES


@pytest.mark.parametrize(
    "headings",
    [
        ["第1章（上）", "第1章（下）", "第2章 乙"],
        ["第1章 甲（1/2）", "第1章 甲（2/2）", "第2章 乙"],
        ["第1章 甲", "第2章 乙", "第2章 丙", "第4章 丁"],
        ["第1章 甲", "第2章 乙", "第13章 丙", "第4章 丁"],
        ["第1章 甲", "第2节 乙", "第3节 丙", "第4章 丁"],
        ["第1章 甲", "番外之长安旧事", "番外上", "番外 他后来怎么样了。", "第2章 乙"],
        ["1. The Long Journey Home", "2. The Night the Lighthouse Keeper Lost His Name", "Epilogue: Ten Years Later, in the House by the Sea"],
        ["Chapter 1开端", "Chapter 2重逢"],
        ["第1集重逢", "第2集离别"],
        ["第5集重逢", "第6集离散"],
        ["第一章陨落的天才", "第二章斗之气"],
        # The style changes on the way, and a number is missing or mistyped.
        ["第1章 甲", "第2章 乙", "第3章 丙", "第4章 丁", "第5章灯塔", "第7章渡口", "第8章归舟", "第9章雾散"],
        ["第1章 甲", "第2章 乙", "第3章 丙", "第4章 丁", "第5章灯塔", "第61章渡口", "第7章归舟"],
        ["Chapter 1: A", "Chapter 2: B", "Chapter 3: C", "Chapter 4: D", "Chapter 5 The Sea", "Chapter 7 The Tide"],
        ["第一章初见", "第二章重逢（上）", "第二章重逢（下）", "第三章离别"],
        ["Chapter 1 Home", "Chapter 2 The Harbor Part 1", "Chapter 2 The Harbor Part 2", "Chapter 3 Away"],
        ["第一章初见", "第二章重逢", "第三章不，我不要", "第四章归来"],
        ["第一章他来了，她走了", "第二章天亮了，雾散了", "第三章风起，云涌"],
        ["第1章 甲", "第2章 乙", "第3节 丙", "第4节 丁"],
        ["第1回 甲", "第2回 乙", "第3章 丙", "第4章 丁", "第5章 戊"],
        ["序章陨落", "第一章 甲", "第二章 乙", "番外婚礼"],
        ["1、他来了", "2、她走了", "3、雾散了。", "4、灯亮了"],
        ["Chapter 1", "Chapter 2", "Chapter 3"],
        ["第一章初见", "第二章女人，你在玩火", "第三章离别"],
    ],
)
def test_the_authors_own_numbers_stay(headings):
    assert _titles_after_import(_numbered(*headings)) == headings


@pytest.mark.parametrize(
    "text",
    [
        "目录\n1. 甲\n2. 乙\n3. 丙\n\n" + _numbered("1. 甲", "2. 乙", "3. 丙"),
        _numbered("1. 甲") + LIST + "\n" + _numbered("2. 乙", "3. 丙"),
        _numbered("1. 甲", "2. 乙") + "3. 丙\n1、米\n2、面\n后文",
    ],
)
def test_a_list_next_to_a_numbered_heading_leaves_the_heading(text):
    assert _titles_after_import(text) == ["1. 甲", "2. 乙", "3. 丙"]


def test_a_quoted_heading_does_not_shift_the_numbers():
    text = CHAPTERS.replace("第三章 丙", "他念道：\n第一章 总纲\n天地玄黄。\n第三章 丙") + _numbered("第四章 丁")
    assert _titles_after_import(text) == ["第一章 甲", "第二章 乙", "第一章 总纲", "第三章 丙", "第四章 丁"]


@pytest.mark.parametrize("titles", [["第一章", "第二章", "第三章"], ["第一章 海边", "第二章 守灯人", "第三章 熄灭"]])
def test_an_outline_with_other_titles_stays_before_the_first_chapter(titles):
    outline = "大纲\n第一章 甲\n主角来到海边。\n第二章 乙\n遇见守灯人。\n第三章 丙\n灯塔熄灭。\n"
    text = outline + "".join(f"{title}\n{'海上起雾，灯塔熄了。' * 40}\n" for title in titles)
    assert _titles_after_import(text) == titles


def test_a_short_first_volume_is_not_a_table_of_contents():
    def volume(name: str, *lengths: int) -> str:
        return f"{name}\n" + "".join(f"第{n}章\n{'雾' * size}\n" for n, size in zip("一二", lengths, strict=True))

    text = volume("第一卷 风起", 800, 900) + volume("第二卷 云涌", 4000, 3500) + volume("第三卷 潮落", 3000, 3700)
    assert _titles_after_import(text) == [f"第{n}章" for n in "一二三四五六"]


def test_a_volume_in_another_heading_style_is_numbered_on():
    text = _numbered("第1章 甲", "第2章 乙", "第3章 丙", "第4章 丁", "第1章灯塔", "第2章渡口")
    assert _titles_after_import(text)[4:] == ["第5章灯塔", "第6章渡口"]


def test_titles_with_a_comma_below_a_table_of_contents_or_in_volumes():
    titles = ["第一章初见", "第二章女人，你在玩火", "第三章离别", "第四章他来了，她走了"]
    assert _titles_after_import("目录\n" + "\n".join(titles) + "\n\n" + _numbered(*titles)) == titles
    volumes = "第一卷 风起\n" + _numbered(*titles) + "第二卷 云涌\n" + _numbered("第一章天亮了，雾散了", "第二章旧信")
    assert _titles_after_import(volumes) == [*titles, "第五章天亮了，雾散了", "第六章旧信"]


NUMBERED_BOOK = [f"{n}. 渡口{n}" for n in range(1, 9)]


@pytest.mark.parametrize("line", ["第一回见面时她就这样笑。", "第一章 总纲"])
@pytest.mark.parametrize(
    "headings",
    [
        NUMBERED_BOOK,
        [*NUMBERED_BOOK, "8. 归舟", "9. 雾散"],
        ["第一节 甲", "第二节 乙", "第三节 丙", "第四节 丁", "第五节 戊", "第一节 己", "第二节 庚"],
        ["第一节 甲", "第二节 乙", "第三节 丙（上）", "第三节 丙（下）", "第四节 丁"],
    ],
)
def test_a_quoted_line_of_an_outer_kind_does_not_divide_the_book(line, headings):
    text = _numbered(*headings).replace(headings[2], f"{line}\n后文\n{headings[2]}")
    assert _titles_after_import(text) == headings


def test_a_sentence_before_the_first_numbered_chapter_does_not_divide_the_book():
    text = f"简介\n第一回见面时她就这样笑。\n{_numbered(*NUMBERED_BOOK)}"
    assert _titles_after_import(text) == NUMBERED_BOOK


def test_most_quoted_lines_decide_when_one_stands_between_two_volumes():
    volume = _numbered(*NUMBERED_BOOK[:4])
    text = (volume + "第一章已修改，请刷新。\n" + volume).replace("3. 渡口3", "第二章已修改，请刷新。\n3. 渡口3")
    assert len(split_manuscript(text)) == 8


PROFILES = "《雾港》\n人物小传\n" + "".join(f"{n}. 人物{n}\n二十六岁，灯塔看守人，沉默寡言。\n" for n in range(1, 8))


@pytest.mark.parametrize(
    "titles",
    [["第1章 甲", "第2章 乙", "第3章 丙"], ["第1章 甲", "第2章 乙", "第4章 丁"], ["第1集 重逢", "第2集 离别", "第3集 归来"]],
)
def test_a_numbered_list_before_the_first_chapter_does_not_hide_the_chapters(titles):
    sections = split_manuscript(PROFILES + _numbered(*titles))
    assert [section.heading and section.heading.label for section in sections] == [None, *titles]


@pytest.mark.parametrize("synopsis", ["", "故事梗概\n" + "海上起雾，灯塔熄了。" * 25 + "\n"])
def test_the_only_chapter_so_far_is_not_put_into_the_list_or_cut_into_scenes(synopsis):
    assert split_manuscript(f"{PROFILES}{synopsis}第1章 雾起\n{'海上起雾，灯塔熄了。' * 30}") == []
    detailed = PROFILES.replace("沉默寡言。", "沉默寡言。" + "他守着灯塔。" * 40)
    assert split_manuscript(f"{detailed}{synopsis}第1章 雾起\n{'海上起雾，灯塔熄了。' * 240}") == []
    scenes = _numbered("第1场 码头 夜", "第2场 灯塔 日", "第3场 船舱 夜")
    for heading in ("第1集 重逢", "第1集重逢", "第2集离散", "第1章重逢", "第1集你来了，他走了", "第5章你来了，他走了"):
        assert split_manuscript(f"《雾港》\n{synopsis}{heading}\n{scenes}") == []
        assert split_manuscript(f"{synopsis}{heading}\n{scenes}") == []


@pytest.mark.parametrize("space", [" ", ""])
@pytest.mark.parametrize("mark", ["", "——第{}章完——", "第{}章完", "第{}章 完", "（本章完）"])
@pytest.mark.parametrize("note", ["第{}章晚上八点更新", "第{}章明天中午更新，求月票。"])
def test_notes_at_the_end_of_a_chapter_are_not_chapters(space, mark, note):
    text = ""
    titles = [f"第一章{space}渡口", f"第二章{space}归舟", f"第三章{space}灯塔"]
    for number, following, title in zip("一二三", "二三四", titles, strict=True):
        text += f"{title}\n{'海上起雾，灯塔熄了。' * 6}\n{mark.format(number)}\n"
        text += f"{note.format(following)}\n" if number != "三" else ""
    sections = split_manuscript(text)
    assert [section.heading.label for section in sections] == titles
    headings = [section.heading for section in sections]
    assert renumber_chapters(headings, []) == headings


@pytest.mark.parametrize("parts", [("第一章（上）", "第一章（下）"), ("第一章 上", "第一章 下")])
def test_a_table_of_contents_may_begin_with_a_chapter_in_parts(parts):
    titles = [*parts, "第二章 归舟", "第三章 灯塔"]
    prose = "海上起雾，灯塔熄了。" * 200
    text = "目录\n" + "\n".join(titles) + "\n\n" + "".join(f"{title}\n{prose}\n" for title in titles)
    sections = split_manuscript(text)
    assert [section.heading.label for section in sections if section.heading] == titles
    assert [section.text for section in sections if section.heading] == [prose] * 4


def test_a_second_title_in_another_language_stays_in_the_text():
    text = "".join(
        f"第{number}章 {title}\nChapter {at}: {english}\n{'海上起雾，灯塔熄了。' * 30}\n"
        for at, (number, title, english) in enumerate(
            [("一", "渡口", "The Ferry"), ("二", "归舟", "The Boat Returns"), ("三", "灯塔", "The Lighthouse")], start=1
        )
    )
    sections = split_manuscript(text)
    assert len(sections) == 3
    kept = "\n".join(f"{section.heading.label}\n{section.text}" for section in sections)
    assert all(line in kept for line in text.splitlines())


def test_a_chapter_named_the_end_is_kept_in_every_volume():
    volume = _numbered("第一章 渡口", "第二章 归舟", "第三章 终")
    assert [section.heading.label for section in split_manuscript(volume * 2)] == ["第一章 渡口", "第二章 归舟", "第三章 终"] * 2


def test_a_note_at_the_end_of_the_text_stays_in_the_last_chapter():
    text = _numbered("第一章 渡口", "第二章 归舟") + "第二章 完\n第三章晚上八点更新\n（本章完）\n"
    assert [section.heading.label for section in split_manuscript(text)] == ["第一章 渡口", "第二章 归舟"]


def test_a_sentence_naming_a_chapter_in_a_long_last_chapter_does_not_keep_the_book_whole():
    prose = "海上起雾，灯塔熄了。" * 40
    text = "".join(f"{title}\n{prose}\n" for title in NUMBERED_BOOK) + f"第三章她读了两遍，没看懂。\n{prose * 4}"
    assert len(split_manuscript(text)) == len(NUMBERED_BOOK)


def test_a_heading_quoted_in_the_last_chapter_does_not_divide_a_numbered_book():
    prose = "海上起雾，灯塔熄了。" * 40
    text = "".join(f"{title}\n{prose}\n" for title in NUMBERED_BOOK) + f"第一章 总纲\n{prose}"
    assert len(split_manuscript(text)) == len(NUMBERED_BOOK)


@pytest.mark.parametrize(
    "titles", [["第1章 甲", "第2章 乙", "第4章 丁", "第5章 戊"], ["第1章 甲", "第2章 乙", "第1章 丙", "第2章 丁"]]
)
def test_numbered_rules_inside_the_first_chapter_do_not_hide_the_others(titles):
    first, *others = titles
    assert len(split_manuscript(_numbered(first) + PROFILES + _numbered(*others))) == len(titles)


@pytest.mark.parametrize("numbers", [(1, 2, 3, 1, 2, 3), (1, 2, 2, 3), (1, 2, 4)])
def test_sections_that_run_on_through_the_chapters_do_not_divide_them(numbers):
    text = ""
    section = 0
    for at, number in enumerate(numbers):
        section = 0 if number == 1 else section
        text += f"第{number}章 题{at}\n" + _numbered(*(f"{section + n}. 段" for n in (1, 2, 3)))
        section += 3
    assert len(split_manuscript(text)) == len(numbers)


def test_scenes_of_one_episode_below_a_title_line_stay_together():
    scenes = _numbered("第1场 码头 夜", "第2场 灯塔 日", "第3场 船舱 夜")
    assert split_manuscript(f"《雾港》\n第1集 重逢\n{scenes}") == []


def test_volumes_as_chapters_may_have_a_comma_in_the_title():
    titles = ["卷一 初见", "卷二 归来，或者离开", "卷三 重逢"]
    assert _titles_after_import(_numbered(*titles)) == titles


def test_chapters_with_numbered_sections_are_split_at_the_chapters():
    sections = _numbered("1. 晨", "2. 午", "3. 夜")
    assert _titles_after_import(f"第一章初见\n{sections}第二章重逢\n{sections}") == ["第一章初见", "第二章重逢"]
    run_on = _numbered("4. 晨", "5. 午", "6. 夜")
    assert _titles_after_import(f"第一章 初见\n{sections}第二章 重逢\n{run_on}") == ["第一章 初见", "第二章 重逢"]


def test_a_number_used_twice_is_two_chapters():
    titles = ["第1章初见", "第2章重逢", "第3章离别", "第3章雨夜", "第4章旧信"]
    assert _titles_after_import("".join(f"{title}\n{'海上起雾，灯塔熄了。' * 40}\n" for title in titles)) == titles


def test_scenes_keep_their_numbers():
    text = _numbered("第1场 夜", "第2场 日") * 2
    assert _titles_after_import(text) == ["第1场 夜", "第2场 日"] * 2


def test_a_lone_chapter_below_its_volume_line():
    heading, text = split_lone_heading("第三卷 潮落\n\n第12章 起\n正文")
    assert (heading.number, text) == (12, "第三卷 潮落\n\n正文")
    heading, text = split_lone_heading("第一卷 风起 第3章 开端\n正文")
    assert (heading.label, text) == ("第3章 开端", "第一卷 风起\n\n正文")


def test_a_numbered_book_keeps_the_lists_inside_its_chapters():
    text = "".join(_numbered(heading) + LIST + "后文\n" for heading in ("1. 甲", "2. 乙", "3. 丙"))
    assert _titles_after_import(text) == ["1. 甲", "2. 乙", "3. 丙"]


def test_volumes_that_start_again_are_numbered_on():
    volume = _numbered("第一章陨落的天才", "第二章斗之气", "第三章客人")
    assert _titles_after_import(volume * 2)[3:] == ["第四章陨落的天才", "第五章斗之气", "第六章客人"]
    parts = _numbered("第1章（上）", "第1章（下）", "第2章")
    assert _titles_after_import(parts * 2) == ["第1章（上）", "第1章（下）", "第2章", "第3章（上）", "第3章（下）", "第4章"]
