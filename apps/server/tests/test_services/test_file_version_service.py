"""Unit tests for FileVersionService: creation, delta reconstruction, diffing, rollback, and diff-replay edge cases."""

import random

import pytest
from sqlmodel import Session

from models.file_version import (
    CHANGE_TYPE_AI_EDIT,
    CHANGE_TYPE_AUTO_SAVE,
    CHANGE_TYPE_EDIT,
    CHANGE_TYPE_RESTORE,
    VERSION_BASE_INTERVAL,
)
from services.features.file_version_service import FileVersionService
from tests._factories import make_file, make_project, make_user


@pytest.fixture
def svc() -> FileVersionService:
    return FileVersionService()


@pytest.fixture
def target_file(db_session: Session):
    user = make_user(db_session, "testuser", email="test@example.com")
    project = make_project(db_session, user.id, name="Test Project")
    return make_file(db_session, project.id, title="Test File", content="Initial content", user_id=user.id)


@pytest.mark.unit
def test_create_versions_base_delta_interval_force_metadata_and_guards(db_session: Session, svc: FileVersionService, target_file):
    v1 = svc.create_version(session=db_session, file_id=target_file.id, new_content="First version content")
    assert (v1.version_number, v1.is_base_version, v1.content) == (1, True, "First version content")
    assert (v1.word_count, v1.char_count, v1.change_type) == (3, len("First version content"), CHANGE_TYPE_EDIT)

    v2 = svc.create_version(session=db_session, file_id=target_file.id, new_content="First version content\nSecond line")
    assert (v2.version_number, v2.is_base_version) == (2, False)
    assert v2.content != "First version content\nSecond line" and v2.lines_added > 0

    v3 = svc.create_version(
        session=db_session,
        file_id=target_file.id,
        new_content="AI edited",
        force_base=True,
        change_type=CHANGE_TYPE_AI_EDIT,
        change_source="ai",
        change_summary="AI improved",
    )
    assert (v3.version_number, v3.is_base_version, v3.change_type, v3.change_source, v3.change_summary) == (
        3,
        True,
        CHANGE_TYPE_AI_EDIT,
        "ai",
        "AI improved",
    )

    for i in range(4, VERSION_BASE_INTERVAL):
        svc.create_version(session=db_session, file_id=target_file.id, new_content=f"Version {i}")
    v_interval = svc.create_version(session=db_session, file_id=target_file.id, new_content=f"Version {VERSION_BASE_INTERVAL}")
    assert (v_interval.version_number, v_interval.is_base_version) == (VERSION_BASE_INTERVAL, True)

    with pytest.raises(ValueError, match="File .* not found"):
        svc.create_version(session=db_session, file_id="non-existent-file-id", new_content="x")

    target_file.is_deleted = True
    db_session.add(target_file)
    db_session.commit()
    with pytest.raises(ValueError, match="File .* not found"):
        svc.create_version(session=db_session, file_id=target_file.id, new_content="x")


@pytest.mark.unit
def test_listing_pagination_auto_save_filter_and_lookup_helpers(db_session: Session, svc: FileVersionService, target_file):
    assert svc.get_versions(session=db_session, file_id=target_file.id) == []
    assert svc.get_latest_version(session=db_session, file_id=target_file.id) is None
    assert svc.get_version_count(session=db_session, file_id=target_file.id) == 0

    created = [
        svc.create_version(
            session=db_session,
            file_id=target_file.id,
            new_content=f"Version {i}",
            change_type=CHANGE_TYPE_AUTO_SAVE if i == 9 else CHANGE_TYPE_EDIT,
        )
        for i in range(10)
    ]
    assert svc.get_version_count(session=db_session, file_id=target_file.id) == 10
    assert svc.get_latest_version(session=db_session, file_id=target_file.id).version_number == 10
    fetched = svc.get_version(session=db_session, version_id=created[0].id)
    assert fetched is not None and (fetched.id, fetched.version_number) == (created[0].id, 1)

    p1 = svc.get_versions(session=db_session, file_id=target_file.id, limit=5, offset=0, include_auto_save=True)
    p2 = svc.get_versions(session=db_session, file_id=target_file.id, limit=5, offset=5, include_auto_save=True)
    assert [v.version_number for v in p1] == [10, 9, 8, 7, 6]
    assert [v.version_number for v in p2] == [5, 4, 3, 2, 1]

    without_auto = svc.get_versions(session=db_session, file_id=target_file.id, include_auto_save=False)
    assert len(without_auto) == 9 and all(v.change_type != CHANGE_TYPE_AUTO_SAVE for v in without_auto)


@pytest.mark.unit
def test_content_reconstruction_and_version_comparison(db_session: Session, svc: FileVersionService, target_file):
    v1 = svc.create_version(session=db_session, file_id=target_file.id, new_content="Line 1\nLine 2\nLine 3")
    v2 = svc.create_version(session=db_session, file_id=target_file.id, new_content="Line 1\nLine 2 modified\nLine 3")
    v3 = svc.create_version(session=db_session, file_id=target_file.id, new_content="Line 1\nLine 2 modified\nLine 3 added")
    db_session.flush()
    db_session.refresh(v2)

    assert v2.is_base_version is False and v2.content.startswith("[")
    assert v2.word_count == 4 and v2.lines_added >= 0 and v2.lines_removed >= 0
    assert svc.get_content_at_version(session=db_session, file_id=target_file.id, version_number=v1.version_number) == "Line 1\nLine 2\nLine 3"
    assert svc.get_content_at_version(session=db_session, file_id=target_file.id, version_number=v2.version_number) == "Line 1\nLine 2 modified\nLine 3"
    assert svc.get_content_at_version(session=db_session, file_id=target_file.id, version_number=v3.version_number) == "Line 1\nLine 2 modified\nLine 3 added"

    with pytest.raises(ValueError, match="Version .* not found"):
        svc.get_content_at_version(session=db_session, file_id=target_file.id, version_number=999)

    cmp = svc.compare_versions(session=db_session, file_id=target_file.id, version1=v1.version_number, version2=v3.version_number)
    assert {"file_id", "version1", "version2", "unified_diff", "html_diff", "stats"} <= set(cmp)
    assert (cmp["version1"]["number"], cmp["version2"]["number"]) == (1, 3)
    assert "added" in cmp["unified_diff"] or "Line" in cmp["unified_diff"]
    assert {"lines_added", "lines_removed", "word_diff"} <= set(cmp["stats"]) and cmp["stats"]["lines_added"] >= 0


@pytest.mark.unit
def test_rollback_history_snapshot_failure_and_missing_guards(db_session: Session, svc: FileVersionService, target_file, monkeypatch):
    v1 = svc.create_version(session=db_session, file_id=target_file.id, new_content="Version 1")
    v2 = svc.create_version(session=db_session, file_id=target_file.id, new_content="Version 2")
    target_file.content = "Version 2"
    db_session.add(target_file)
    db_session.commit()

    restored, new_ver, quota_exceeded = svc.rollback_to_version(
        session=db_session, file_id=target_file.id, version_number=v1.version_number, user_id="test-user"
    )
    assert restored.content == "Version 1" and quota_exceeded is False
    assert (new_ver.version_number, new_ver.change_type, new_ver.is_base_version) == (v2.version_number + 1, CHANGE_TYPE_RESTORE, True)
    assert "Restored to version" in new_ver.change_summary
    assert len(svc.get_versions(session=db_session, file_id=target_file.id, include_auto_save=True)) == 3

    with pytest.raises(ValueError, match="File non-existent-file-id not found"):
        svc.rollback_to_version(session=db_session, file_id="non-existent-file-id", version_number=1, user_id="u")
    with pytest.raises(ValueError, match="Version .* not found"):
        svc.rollback_to_version(session=db_session, file_id=target_file.id, version_number=999, user_id="u")

    monkeypatch.setattr(svc, "create_version", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("storage down")))
    restored2, new_ver2, quota_exceeded2 = svc.rollback_to_version(
        session=db_session, file_id=target_file.id, version_number=v2.version_number, user_id="test-user"
    )
    assert (restored2.content, new_ver2, quota_exceeded2) == ("Version 2", None, False)


@pytest.mark.unit
@pytest.mark.parametrize(
    "contents",
    [
        ["章节开头\n---\n结尾\n", "章节开头\n***\n结尾\n"],
        ["第一行\n第二行\n", "第一行\n++重点标记\n第二行\n"],
        ["---\ntitle: 第一章\ntags: 修仙\n---\n\n正文开始\n", "正文开始\n", "---\ntitle: 第一章（修订）\n---\n\n正文开始\n"],
    ],
)
def test_diff_replay_handles_diff_header_like_lines_and_rollback(db_session: Session, svc: FileVersionService, target_file, contents):
    versions = [svc.create_version(session=db_session, file_id=target_file.id, new_content=c) for c in contents]
    assert all(not v.is_base_version for v in versions[1:])
    for v, expected in zip(versions, contents, strict=True):
        assert svc.get_content_at_version(session=db_session, file_id=target_file.id, version_number=v.version_number) == expected
    restored, _, _ = svc.rollback_to_version(session=db_session, file_id=target_file.id, version_number=versions[-1].version_number, user_id="u")
    assert restored.content == contents[-1]


@pytest.mark.unit
def test_create_apply_diff_fuzz_roundtrip(svc: FileVersionService):
    rng = random.Random(20260726)
    pool = ["---", "----", "+++", "++++", "--", "++", "-", "+", "-- 注释风格", "++重点", "@@ -1,2 +1,2 @@", "@@", "普通的一行", "plain", "", "  缩进行", "***"]
    for _ in range(100):
        old_lines = [rng.choice(pool) for _ in range(rng.randint(0, 15))]
        new_lines = list(old_lines)
        for _ in range(rng.randint(0, 6)):
            op = rng.choice(["insert", "delete", "replace"])
            if op == "insert":
                new_lines.insert(rng.randint(0, len(new_lines)), rng.choice(pool))
            elif op == "delete" and new_lines:
                new_lines.pop(rng.randrange(len(new_lines)))
            elif op == "replace" and new_lines:
                new_lines[rng.randrange(len(new_lines))] = rng.choice(pool)
        old = "\n".join(old_lines) + ("\n" if rng.random() < 0.7 else "")
        new = "\n".join(new_lines) + ("\n" if rng.random() < 0.7 else "")
        assert svc._apply_diff(old, svc._create_diff(old, new)) == new
