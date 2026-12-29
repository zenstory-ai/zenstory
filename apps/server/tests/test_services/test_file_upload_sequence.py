"""SQLite regressions for draft-upload sequence inference and fallback order."""

import json
from io import BytesIO

import pytest
from fastapi import UploadFile
from sqlmodel import select

from api import files as files_api
from core.error_codes import ErrorCode
from models import File, Project, User
from services.features import export_service
from utils.title_sequence import extract_sequence_number

MAX_ORDER = 2_147_483_647


def _upload(filename: str, content: str) -> UploadFile:
    return UploadFile(filename=filename, file=BytesIO(content.encode("utf-8")))


def _owned_project(db_session, suffix: str) -> tuple[User, Project]:
    user = User(
        username=f"upload-sequence-{suffix}",
        email=f"upload-sequence-{suffix}@example.test",
        hashed_password="unused",
        email_verified=True,
    )
    db_session.add(user)
    db_session.flush()
    project = Project(name="Upload sequence", owner_id=user.id)
    db_session.add(project)
    db_session.commit()
    return user, project


def _chapter_folder(db_session, project: Project, chapters: list[tuple[int, int]]) -> File:
    """A folder holding existing chapters given as (number, stored order)."""
    folder = File(project_id=project.id, title="Drafts", file_type="folder")
    db_session.add(folder)
    db_session.flush()
    for number, order in chapters:
        db_session.add(
            File(
                project_id=project.id,
                parent_id=folder.id,
                title=f"Chapter {number}",
                file_type="draft",
                content="existing",
                order=order,
            )
        )
    db_session.commit()
    return folder


@pytest.mark.parametrize("overflow_source", ["filename", "second-chapter"])
def test_oversized_inferred_order_rejects_whole_input_without_consuming_append_slot(
    db_session,
    overflow_source,
):
    user, project = _owned_project(db_session, overflow_source)
    invalid = (
        _upload("Chapter 2147483648.txt", "invalid body")
        if overflow_source == "filename"
        else _upload(
            "novel.txt",
            "Chapter 1 Valid\nfirst body\n\n"
            "Chapter 2147483648 Invalid\nsecond body",
        )
    )

    result = files_api.upload_drafts(
        project.id,
        [_upload("before.txt", "before"), invalid, _upload("after.txt", "after")],
        parent_id=None,
        current_user=user,
        session=db_session,
    )

    assert len(result.errors) == 1
    assert str(ErrorCode.VALIDATION_ERROR) in result.errors[0]
    assert [(row.content, row.order) for row in result.files] == [
        ("before", 0),
        ("after", 1),
    ]
    stored = db_session.exec(
        select(File)
        .where(File.project_id == project.id, File.file_type == "draft")
        .order_by(File.order)
    ).all()
    assert [(row.content, row.order) for row in stored] == [("before", 0), ("after", 1)]


def test_append_overflow_does_not_hide_valid_inferred_heading_boundary(db_session):
    user, project = _owned_project(db_session, "boundary")
    folder = File(
        id=f"{project.id}-draft-folder",
        project_id=project.id,
        title="Drafts",
        file_type="folder",
    )
    db_session.add(folder)
    db_session.flush()
    db_session.add(
        File(
            project_id=project.id,
            parent_id=folder.id,
            title="Existing",
            file_type="draft",
            content="existing",
            order=MAX_ORDER,
        )
    )
    db_session.commit()

    result = files_api.upload_drafts(
        project.id,
        [_upload("unnumbered.txt", "rejected"), _upload(f"Chapter {MAX_ORDER}.txt", "boundary")],
        parent_id=None,
        current_user=user,
        session=db_session,
    )

    assert result.total == 1
    assert len(result.errors) == 1
    assert (result.files[0].content, result.files[0].order) == ("boundary", MAX_ORDER)


def test_split_upload_keeps_heading_sequence_as_typed_metadata(db_session):
    user, project = _owned_project(db_session, "split-metadata")

    result = files_api.upload_drafts(
        project.id,
        [
            _upload(
                "novel.txt",
                "Chapter 1 Opening\nfirst body\n\nChapter 12 Return\ntwelfth body",
            )
        ],
        parent_id=None,
        current_user=user,
        session=db_session,
    )

    assert result.errors == []
    assert [(row.title, row.order) for row in result.files] == [
        ("novel - Chapter 1 Opening", 1),
        ("novel - Chapter 12 Return", 12),
    ]
    stored = db_session.exec(
        select(File)
        .where(File.project_id == project.id, File.file_type == "draft")
        .order_by(File.order)
    ).all()
    assert [json.loads(row.file_metadata)["chapter_number"] for row in stored] == [1, 12]
    assert [row.get_metadata()["chapter_number"] for row in stored] == [1, 12]


@pytest.mark.parametrize(
    ("filename", "content", "expected_orders"),
    [
        ("2026-03-20日志.txt", "daily notes", [2026]),
        ("第12集分镜.txt", "episode notes", [12]),
        ("第一卷.txt", "volume notes", [1]),
        ("卷一.txt", "volume notes", [1]),
        ("novel.txt", "第1节 开端\nfirst\n\n第2节 发展\nsecond", [1, 2]),
    ],
)
def test_nonchapter_ordinals_sort_without_claiming_chapter_evidence(
    db_session,
    filename,
    content,
    expected_orders,
):
    user, project = _owned_project(db_session, str(expected_orders[-1]))

    result = files_api.upload_drafts(
        project.id,
        [_upload(filename, content)],
        parent_id=None,
        current_user=user,
        session=db_session,
    )

    assert result.errors == []
    assert [row.order for row in result.files] == expected_orders
    stored = db_session.exec(
        select(File).where(File.project_id == project.id, File.file_type == "draft")
    ).all()
    assert all("chapter_number" not in row.get_metadata() for row in stored)


def test_upload_into_a_shifted_folder_follows_the_existing_chapters(db_session):
    user, project = _owned_project(db_session, "shifted")
    folder = _chapter_folder(db_session, project, [(92, 96), (93, 97), (94, 98)])

    result = files_api.upload_drafts(
        project.id,
        [_upload("novel.txt", "".join(f"Chapter {n} Part\nbody {n}\n\n" for n in range(95, 101)))],
        parent_id=folder.id,
        current_user=user,
        session=db_session,
    )

    assert result.errors == []
    assert [row.order for row in result.files] == [99, 100, 101, 102, 103, 104]


@pytest.mark.parametrize("split_into_files", [False, True], ids=["one-file", "one-file-per-chapter"])
def test_uploaded_chapters_stay_in_order_when_an_existing_chapter_is_misplaced(
    db_session, split_into_files
):
    user, project = _owned_project(db_session, f"misplaced-{split_into_files}")
    folder = _chapter_folder(
        db_session, project, [(90, 94), (91, 95), (95, 95), (92, 96), (93, 97), (94, 98)]
    )
    numbers = list(range(96, 103))
    uploads = (
        [_upload(f"Chapter {n}.txt", f"body {n}") for n in numbers]
        if split_into_files
        else [_upload("novel.txt", "".join(f"Chapter {n} Part\nbody {n}\n\n" for n in numbers))]
    )

    result = files_api.upload_drafts(
        project.id, uploads, parent_id=folder.id, current_user=user, session=db_session,
    )

    assert result.errors == []
    assert [row.order for row in result.files] == list(range(100, 107))
    tree, _ = files_api._build_project_file_tree_with_etag(db_session, project.id)
    shown = next(node for node in tree if node["id"] == folder.id)["children"]
    assert [node["id"] for node in shown[-len(numbers):]] == [row.id for row in result.files]


def test_rejected_input_does_not_influence_where_later_chapters_go(db_session):
    user, project = _owned_project(db_session, "rejected-trace")
    folder = _chapter_folder(db_session, project, [(10, 10), (20, 12)])

    result = files_api.upload_drafts(
        project.id,
        [
            _upload("rejected.txt", f"Chapter 15 Valid\nbody\n\nChapter {MAX_ORDER + 1} Invalid\nbody"),
            _upload("Chapter 16.txt", "accepted"),
        ],
        parent_id=folder.id,
        current_user=user,
        session=db_session,
    )

    assert len(result.errors) == 1
    # The only free slot between chapters 10 and 20 is still available.
    assert [(row.content, row.order) for row in result.files] == [("accepted", 11)]


def _shown_bodies(db_session, project: Project) -> list[str]:
    """Bodies in the order the file tree shows them, which must also be the export order."""
    tree, _ = files_api._build_project_file_tree_with_etag(
        db_session, project.id, include_content=True
    )
    shown = [
        child["content"].strip()
        for folder in tree
        for child in folder["children"]
        if child["file_type"] == "draft"
    ]
    exported = export_service.get_sorted_drafts(db_session, project.id)
    assert [(draft.content or "").strip() for draft in exported] == shown
    return shown


def _import(db_session, user, project, *uploads: UploadFile) -> None:
    result = files_api.upload_drafts(
        project.id, list(uploads), parent_id=None, current_user=user, session=db_session,
    )
    assert result.errors == []


@pytest.mark.parametrize(
    ("headings", "titles"),
    [
        (
            ["第1章 a", "第2章 b", "第3章 c", "第1章 d", "第2章 e", "第1章 f"],
            ["第1章 a", "第2章 b", "第3章 c", "第4章 d", "第5章 e", "第6章 f"],
        ),
        (["第5章 a", "第6章 b", "第5章 c"], ["第5章 a", "第6章 b", "第7章 c"]),
        (["序章 a", "第1章 b", "第2章 c", "番外 d", "番外 e", "第3章 f"], None),
        (["第1章 a", "第2章 b", "第20章 误写", "第4章 d"], None),
        (["第一回 a", "第二回 b", "番外 c", "第一回 d"], ["第一回 a", "第二回 b", "番外 c", "第三回 d"]),
        (["第1章 a", "第2章 b", "第5章 c"], None),
    ],
    ids=["volumes", "starts-late", "unnumbered", "typo", "other-unit", "gap"],
)
def test_a_manuscript_keeps_its_own_chapter_order(db_session, headings, titles):
    user, project = _owned_project(db_session, "source-order")
    bodies = [f"正文{index}" for index in range(len(headings))]
    text = "".join(f"{heading}\n{body}\n" for heading, body in zip(headings, bodies, strict=True))

    _import(db_session, user, project, _upload("novel.txt", text))
    assert _shown_bodies(db_session, project) == bodies
    exported = export_service.get_sorted_drafts(db_session, project.id)
    assert [draft.title for draft in exported] == [f"novel - {title}" for title in titles or headings]

    # The chapter written next goes to the end.
    unit = headings[1][2]
    last = max(number for draft in exported if (number := extract_sequence_number(draft.title[8:])))
    _import(db_session, user, project, _upload(f"第{last + 1}{unit}.txt", "后来写的"))
    assert _shown_bodies(db_session, project) == [*bodies, "后来写的"]


@pytest.mark.parametrize("one_request", [True, False])
def test_volumes_in_separate_files_follow_each_other(db_session, one_request):
    user, project = _owned_project(db_session, f"volumes-{one_request}")
    volumes = [
        _upload(f"卷{v}.txt", "".join(f"第{c}章 标题\n{v}-{c}\n" for c in range(1, 4)))
        for v in range(1, 4)
    ]
    for batch in [volumes] if one_request else [[volume] for volume in volumes]:
        _import(db_session, user, project, *batch)

    assert _shown_bodies(db_session, project) == [f"{v}-{c}" for v in range(1, 4) for c in range(1, 4)]
    drafts = export_service.get_sorted_drafts(db_session, project.id)
    assert [draft.title for draft in drafts] == [f"卷{(n - 1) // 3 + 1} - 第{n}章 标题" for n in range(1, 10)]
    assert [draft.get_metadata()["chapter_number"] for draft in drafts] == list(range(1, 10))
    assert drafts[3].get_metadata()["original_heading"] == "第1章 标题"


def test_the_number_in_a_file_name_does_not_move_its_unnumbered_chapters(db_session):
    user, project = _owned_project(db_session, "file-name-number")
    _import(db_session, user, project, _upload("第一卷.txt", "第1章 a\n一\n第2章 b\n二\n第3章 c\n三\n"))
    _import(db_session, user, project, _upload("第二卷.txt", "序章\n前\n第4章 d\n四\n第5章 e\n五\n番外\n外\n"))
    assert _shown_bodies(db_session, project) == ["一", "二", "三", "前", "四", "五", "外"]


def test_the_same_manuscript_imported_again_keeps_its_numbers(db_session):
    user, project = _owned_project(db_session, "again")
    text = "第1章 a\n一\n第2章 b\n二\n第1章 c\n三\n第2章 d\n四\n"
    for _ in range(2):
        _import(db_session, user, project, _upload("novel.txt", text))
    drafts = export_service.get_sorted_drafts(db_session, project.id)
    assert [draft.title[8:] for draft in drafts] == ["第1章 a", "第2章 b", "第3章 c", "第4章 d"] * 2


BODY = "海上起雾，灯塔熄了。" * 30


def _volume(*headings: str, tag: str) -> str:
    return "".join(f"{heading}\n{tag}{heading}{BODY}\n" for heading in headings)


def _own_titles(db_session, project) -> list[str]:
    return [draft.title.split(" - ")[-1] for draft in export_service.get_sorted_drafts(db_session, project.id)]


@pytest.mark.parametrize("one_request", [True, False])
def test_side_chapters_at_the_end_of_a_volume_stay_before_the_next_one(db_session, one_request):
    user, project = _owned_project(db_session, f"volume-ends-{one_request}")
    files = [
        _upload("卷1.txt", _volume("序章", "第1章", "第2章", "番外一", "番外二", tag="一")),
        _upload("卷2.txt", _volume("序章", "第1章", "第2章", "第3章", "第4章", "第5章", "第6章", tag="二")),
    ]
    for batch in [files] if one_request else [[file] for file in files]:
        _import(db_session, user, project, *batch)
    first = ["序章", "第1章", "第2章", "番外一", "番外二", "序章"]
    assert _own_titles(db_session, project) == [*first, *(f"第{n}章" for n in range(3, 9))]

    for number in (9, 10):
        _import(db_session, user, project, _upload(f"第{number}章.txt", f"后来{number}"))
    assert _own_titles(db_session, project)[-2:] == ["第9章", "第10章"]


def test_a_dated_note_does_not_count_as_a_chapter_number(db_session):
    user, project = _owned_project(db_session, "dated-note")
    _import(db_session, user, project, _upload("2026-03-20 修改记录.txt", "改了开头"))
    _import(db_session, user, project, _upload("卷1.txt", _volume("第1章", "第2章", tag="一")))
    _import(db_session, user, project, _upload("卷2.txt", _volume("第1章", "第2章", tag="二")))
    titles = _own_titles(db_session, project)
    assert [title for title in titles if title.startswith("第")] == ["第1章", "第2章", "第3章", "第4章"]


def test_volumes_with_the_same_file_name_and_bare_headings_are_not_one_manuscript(db_session):
    user, project = _owned_project(db_session, "same-name")
    for tag in ("一", "二"):
        _import(db_session, user, project, _upload("正文.txt", _volume("第1章", "第2章", tag=tag)))
    assert _own_titles(db_session, project) == ["第1章", "第2章", "第3章", "第4章"]


def test_an_edited_manuscript_under_another_name_keeps_its_numbers(db_session):
    user, project = _owned_project(db_session, "edited-again")
    text = _volume("第1章 a", "第2章 b", "第3章 c", tag="一")
    _import(db_session, user, project, _upload("初稿.txt", text))
    _import(db_session, user, project, _upload("二稿.txt", text.replace("一第1章", "改过的第1章") + _volume("第4章 d", tag="一")))
    assert _own_titles(db_session, project) == ["第1章 a", "第2章 b", "第3章 c", "第1章 a", "第2章 b", "第3章 c", "第4章 d"]


@pytest.mark.parametrize(
    ("filename", "first_line", "title"),
    [
        ("新建文本.txt", "第3章 归来", "新建文本 - 第3章 归来"),
        ("第3章.txt", "第3章 归来", "第3章 归来"),
        ("第3章.txt", "第三章 归来", "第三章 归来"),
        ("第3章 归来.txt", "【第3章】归来", "第3章 归来"),
        ("归来.txt", "第3章归来的人", "归来 - 第3章归来的人"),
        ("第三卷 第3章.txt", "第3章 转", "第三卷 第3章 转"),
    ],
)
def test_the_heading_of_a_single_chapter_moves_to_its_title(db_session, filename, first_line, title):
    user, project = _owned_project(db_session, title)
    _import(db_session, user, project, _upload(filename, f"{first_line}\n正文"))
    draft = export_service.get_sorted_drafts(db_session, project.id)[0]
    assert (draft.title, draft.content, draft.get_metadata()["chapter_number"]) == (title, "正文", 3)


@pytest.mark.parametrize(
    ("first", "again", "expected"),
    [
        # Revised, with the same titles; later chapters unchanged.
        (range(1, 21), range(1, 21), [*range(1, 21), *range(1, 21)]),
        # A revised later part with new chapters.
        (range(1, 11), range(6, 14), sorted([*range(1, 11), *range(6, 14)])),
        # A revised chapter and the one missing after it.
        ([1, 2, 3, 6, 7], [3, 4], None),
        ([10], range(10, 14), None),
    ],
)
def test_a_revised_manuscript_keeps_its_numbers(db_session, first, again, expected):
    user, project = _owned_project(db_session, f"revised-{list(first)}-{list(again)}")
    _import(db_session, user, project, _upload("书.txt", _volume(*(f"第{n}章 标题{n}" for n in first), tag="一")))
    _import(db_session, user, project, _upload("书2.txt", _volume(*(f"第{n}章 标题{n}" for n in again), tag="二")))
    numbers = [int(title[1:].split("章")[0]) for title in _own_titles(db_session, project)]
    assert sorted(numbers) == sorted([*first, *again])
    if expected:
        assert numbers == expected


@pytest.mark.parametrize(
    ("first", "later"),
    [
        (["第5章", "第6章"], ["第1章", "第2章 乙（上）", "第2章 乙（下）", "第3章", "第4章"]),
        (["第1章", "第7章", "第8章"], ["第4章（上）", "第4章（下）", "第5章", "第6章"]),
        (["第7章", "第8章"], ["第1章", "第2章", "第30章", "第4章", "第5章", "第6章"]),
    ],
)
def test_a_missing_part_finds_its_place(db_session, first, later):
    user, project = _owned_project(db_session, f"missing-{later[1]}-{later[2]}")
    _import(db_session, user, project, _upload("下.txt", _volume(*first, tag="下")))
    _import(db_session, user, project, _upload("上.txt", _volume(*later, tag="上")))
    before = [title for title in first if title == "第1章"]
    assert _own_titles(db_session, project) == [*before, *later, *(title for title in first if title not in before)]


@pytest.mark.parametrize(
    ("names", "inside"),
    [
        (["第1集", "第2集"], ["第一场 咖啡厅", "第二场 街道"]),
        (["第1章", "第2章"], ["第一节", "第二节", "第三节"]),
    ],
)
def test_a_file_named_after_its_chapter_is_that_chapter(db_session, names, inside):
    user, project = _owned_project(db_session, names[0])
    _import(db_session, user, project, *(_upload(f"{name}.txt", _volume(*inside, tag=name)) for name in names))
    _import(db_session, user, project, _upload(names[0].replace("1", "3") + ".txt", "后来"))
    assert _own_titles(db_session, project) == [*names, names[0].replace("1", "3")]


def test_revised_chapters_take_the_place_of_the_old_ones(db_session):
    user, project = _owned_project(db_session, "replace-middle")
    _import(db_session, user, project, _upload("书.txt", _volume(*(f"第{n}章 标题{n}" for n in range(1, 13)), tag="一")))
    old = export_service.get_sorted_drafts(db_session, project.id)[4:8]
    _import(db_session, user, project, _upload("改.txt", _volume(*(f"第{n}章 标题{n}" for n in range(5, 9)), tag="二")))
    for draft in old:
        draft.is_deleted = True
    db_session.commit()
    assert _own_titles(db_session, project) == [f"第{n}章 标题{n}" for n in range(1, 13)]


def test_revised_chapters_and_new_ones_around_side_chapters(db_session):
    user, project = _owned_project(db_session, "revised-with-extras")
    book = _volume(*(f"第{n}章" for n in range(1, 6)), "番外一", "番外二", tag="一")
    _import(db_session, user, project, _upload("书.txt", book))
    _import(db_session, user, project, _upload("改.txt", _volume(*(f"第{n}章" for n in range(4, 9)), tag="二")))
    numbers = [1, 2, 3, 4, 4, 5, 5]
    assert _own_titles(db_session, project) == [
        *(f"第{n}章" for n in numbers), "番外一", "番外二", "第6章", "第7章", "第8章",
    ]


def test_an_earlier_part_that_overlaps_goes_before_the_later_one(db_session):
    user, project = _owned_project(db_session, "overlapping-first-part")
    _import(db_session, user, project, _upload("后.txt", _volume(*(f"第{n}章" for n in range(3, 7)), tag="后")))
    _import(db_session, user, project, _upload("前.txt", _volume(*(f"第{n}章" for n in range(1, 5)), tag="前")))
    assert _own_titles(db_session, project) == [f"第{n}章" for n in (1, 2, 3, 3, 4, 4, 5, 6)]


@pytest.mark.parametrize("lengths", [(4, 6), (5, 4, 6), (4, 4)])
@pytest.mark.parametrize("title", [" 标题", ""])
def test_the_same_volumes_once_more_keep_their_numbers(db_session, lengths, title):
    user, project = _owned_project(db_session, f"again-{lengths}-{title}")
    text = "".join(
        _volume(*(f"第{n}章{title and f'{title}{volume}{n}'}" for n in range(1, length + 1)), tag=f"卷{volume}")
        for volume, length in enumerate(lengths)
    )
    for _ in range(2):
        _import(db_session, user, project, _upload("书.txt", text))
    numbers = [int(own[1:].split("章")[0]) for own in _own_titles(db_session, project)]
    assert numbers == [*range(1, sum(lengths) + 1)] * 2


def test_single_chapters_with_a_trailing_newline_are_the_same_text(db_session):
    user, project = _owned_project(db_session, "trailing-newline")
    for n in (1, 2):
        _import(db_session, user, project, _upload(f"第{n}章.txt", f"第{n}章的字{BODY}\r\n"))
    book = "".join(f"第{n}章 标题{n}\n第{n}章的字{BODY}\n" for n in range(1, 6))
    _import(db_session, user, project, _upload("书.txt", book))
    numbers = sorted(int(own[1:].split("章")[0]) for own in _own_titles(db_session, project))
    assert numbers == [1, 1, 2, 2, 3, 4, 5]


def test_episodes_in_separate_files_are_not_cut_into_scenes(db_session):
    user, project = _owned_project(db_session, "episode-files")
    scenes = ["第1场 码头 夜", "第2场 灯塔 日", "第3场 船舱 夜"]
    for name, title in (("雾港一", "第1集重逢"), ("雾港二", "第2集离散")):
        _import(db_session, user, project, _upload(f"{name}.txt", f"{title}\n{_volume(*scenes, tag=name)}"))
    assert _own_titles(db_session, project) == ["第1集重逢", "第2集离散"]


def test_stories_with_numbered_parts_keep_their_numbers(db_session):
    user, project = _owned_project(db_session, "stories")
    for name in ("雨夜", "灯塔"):
        _import(db_session, user, project, _upload(f"{name}.txt", _volume("1、相遇", "2、别离", tag=name)))
    titles = [draft.title for draft in export_service.get_sorted_drafts(db_session, project.id)]
    assert titles == ["雨夜 - 1、相遇", "雨夜 - 2、别离", "灯塔 - 1、相遇", "灯塔 - 2、别离"]


def test_the_first_sentence_and_a_long_heading_stay_in_the_text(db_session):
    user, project = _owned_project(db_session, "nothing-lost")
    long_title = "Chapter 1: In Which Mr. Pickwick Undertakes a Perilous Journey and Meets an Unexpected Friend"
    _import(db_session, user, project, _upload("雪.txt", "第一场雪，终于来了！\n他推开门。"))
    _import(db_session, user, project, _upload("p.txt", f"{long_title}\nA\nChapter 2: B\nB"))
    contents = [draft.content for draft in export_service.get_sorted_drafts(db_session, project.id)]
    assert "第一场雪，终于来了！\n他推开门。" in contents
    assert f"{long_title}\n\nA" in contents


def test_a_part_that_overlaps_by_a_chapter_still_fills_its_gap(db_session):
    user, project = _owned_project(db_session, "overlap")
    folder = _chapter_folder(db_session, project, [(n, n) for n in (1, 2, 3, 7, 8)])
    result = files_api.upload_drafts(
        project.id,
        [_upload("补.txt", "".join(f"第{n}章 补\n正文\n" for n in (3, 4, 5, 6)))],
        parent_id=folder.id, current_user=user, session=db_session,
    )
    assert result.renumbered == 0
    drafts = export_service.get_sorted_drafts(db_session, project.id)
    assert [extract_sequence_number(draft.title.removeprefix("补 - ")) for draft in drafts] == [1, 2, 3, 3, 4, 5, 6, 7, 8]


def test_an_earlier_part_uploaded_later_goes_first_with_its_unnumbered_chapters(db_session):
    user, project = _owned_project(db_session, "earlier-part")
    _import(db_session, user, project, _upload("下.txt", "第3章 c\n三\n第4章 d\n四\n番外 e\n外\n"))
    _import(db_session, user, project, _upload("上.txt", "序章 a\n开场\n第1章 b\n一\n番外 c\n插\n第2章 d\n二\n"))

    assert _shown_bodies(db_session, project) == ["开场", "一", "插", "二", "三", "四", "外"]


def test_an_unnumbered_file_follows_the_numbered_ones_of_the_same_request(db_session):
    user, project = _owned_project(db_session, "unnumbered-last")
    _import(
        db_session, user, project,
        _upload("中.txt", "第51章 a\n五十一\n第52章 b\n五十二\n"), _upload("后记.txt", "后记"),
    )
    assert _shown_bodies(db_session, project) == ["五十一", "五十二", "后记"]


def test_two_reference_books_do_not_interleave(db_session):
    user, project = _owned_project(db_session, "two-references")
    for name in ("甲", "乙"):
        text = "".join(f"第{c}章 标题\n{name}{c}{'海' * 9000}\n" for c in range(1, 4))
        files_api.upload_material(
            project.id, _upload(f"{name}.txt", text), current_user=user, session=db_session,
        )
    tree, _ = files_api._build_project_file_tree_with_etag(db_session, project.id)
    titles = [
        child["title"][0]
        for folder in tree
        for child in folder["children"]
        if child["file_type"] == "snippet"
    ]
    assert titles == ["甲"] * 3 + ["乙"] * 3
