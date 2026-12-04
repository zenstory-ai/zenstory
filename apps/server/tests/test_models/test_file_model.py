"""Tests for unified File model (types, hierarchy/ordering, JSON metadata, cached word count)."""

import pytest
from sqlalchemy import select
from sqlmodel import Session

from models.file_model import (
    FILE_TYPE_CHARACTER,
    FILE_TYPE_DRAFT,
    FILE_TYPE_FOLDER,
    FILE_TYPE_LORE,
    FILE_TYPE_OUTLINE,
    FILE_TYPE_SCRIPT,
    FILE_TYPE_SNIPPET,
    File,
    cached_word_count,
)
from tests._factories import make_file, make_project, make_user


@pytest.mark.unit
def test_file_type_constants():
    assert (FILE_TYPE_OUTLINE, FILE_TYPE_DRAFT, FILE_TYPE_CHARACTER, FILE_TYPE_LORE, FILE_TYPE_SNIPPET, FILE_TYPE_SCRIPT, FILE_TYPE_FOLDER) == (
        "outline", "draft", "character", "lore", "snippet", "script", "folder",
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("file_type", "project_type", "metadata"),
    [
        (FILE_TYPE_OUTLINE, "novel", {"chapter_number": 1, "status": "draft", "word_count_target": 3000}),
        (FILE_TYPE_DRAFT, "novel", {"version": 2, "is_current": True, "word_count": 1500}),
        (FILE_TYPE_CHARACTER, "novel", {"age": 25, "role": "protagonist", "personality": "brave, curious"}),
        (FILE_TYPE_LORE, "novel", {"category": "magic", "importance": "high", "tags": ["magic", "rules"]}),
        (FILE_TYPE_SNIPPET, "novel", {"source": "inspiration", "tags": ["dialogue"]}),
        (FILE_TYPE_SCRIPT, "screenplay", {"episode_number": 1, "scene_count": 5, "duration": "45min"}),
        (FILE_TYPE_FOLDER, "novel", None),
    ],
)
def test_file_types_and_metadata_roundtrip(db_session: Session, file_type, project_type, metadata):
    user = make_user(db_session)
    project = make_project(db_session, user.id, project_type=project_type)
    file = File(project_id=project.id, title=f"Sample {file_type}", content="" if file_type == FILE_TYPE_FOLDER else "body", file_type=file_type)
    if metadata is not None:
        file.set_metadata(metadata)
    db_session.add(file)
    db_session.commit()
    db_session.refresh(file)

    assert file.file_type == file_type
    assert file.get_metadata() == (metadata or {})


@pytest.mark.unit
def test_file_parent_ordering_and_complex_or_invalid_metadata(db_session: Session):
    user = make_user(db_session)
    project = make_project(db_session, user.id)
    parent = make_file(db_session, project.id, title="Chapter 1", file_type=FILE_TYPE_OUTLINE)

    db_session.add_all([
        File(project_id=project.id, title="Scene 3", file_type=FILE_TYPE_DRAFT, parent_id=parent.id, order=3),
        File(project_id=project.id, title="Scene 1", file_type=FILE_TYPE_DRAFT, parent_id=parent.id, order=1),
        File(project_id=project.id, title="Scene 2", file_type=FILE_TYPE_DRAFT, parent_id=parent.id, order=2),
    ])
    db_session.commit()
    children = db_session.execute(select(File).where(File.parent_id == parent.id).order_by(File.order)).scalars().all()
    assert [c.title for c in children] == ["Scene 1", "Scene 2", "Scene 3"]

    complex_meta = {"age": 30, "attributes": {"strength": 8}, "skills": ["sword"], "history": [{"year": 1000}]}
    f_meta = File(project_id=project.id, title="Hero", file_type=FILE_TYPE_CHARACTER)
    f_meta.set_metadata(complex_meta)
    db_session.add(f_meta)
    db_session.commit()
    db_session.refresh(f_meta)
    assert f_meta.get_metadata() == complex_meta

    f_bad = File(project_id="p", title="Bad", file_type=FILE_TYPE_DRAFT)
    f_bad.file_metadata = "invalid json {"
    assert f_bad.get_metadata() == {}


@pytest.mark.unit
def test_draft_word_count_tracks_content_writes_only(db_session: Session):
    """AI 编辑/流式写入只改 content 时缓存字数随之更新；非正文或仅改标题不写缓存。"""
    user = make_user(db_session)
    project = make_project(db_session, user.id, name="字数")

    draft = File(project_id=project.id, title="第一章", content="山风", file_type=FILE_TYPE_DRAFT)
    draft.set_metadata({"word_count": 2, "chapter_number": 1})
    db_session.add(draft)
    db_session.commit()
    assert cached_word_count(draft.file_metadata) is None

    draft.content = "山风吹过断崖，他回头看了一眼 village。"
    db_session.add(draft)
    db_session.commit()
    db_session.refresh(draft)
    assert cached_word_count(draft.file_metadata) == 14 and draft.get_metadata()["chapter_number"] == 1

    # Non-prose content update & draft title-only update keep file_metadata untouched
    outline = make_file(db_session, project.id, title="总纲", content="开端", file_type=FILE_TYPE_OUTLINE)
    outline.content = "开端、发展"
    draft2 = make_file(db_session, project.id, title="第二章", content="山风", file_type=FILE_TYPE_DRAFT)
    draft2.title = "第二章 断崖"
    db_session.add_all([outline, draft2])
    db_session.commit()
    assert outline.file_metadata is None and draft2.file_metadata is None
