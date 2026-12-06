"""Regression tests for include_content=false bandwidth/egress slimming on Files REST mutations."""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from httpx import AsyncClient
from sqlalchemy import event
from sqlmodel import Session, select

from core.error_codes import ErrorCode
from models import File, FileVersion
from services.features.file_version_service import get_file_version_service
from tests._factories import auth_headers_for, make_file, make_project, make_user
from utils.text_metrics import count_words


@contextmanager
def _capture_sql(session: Session):
    statements: list[tuple[str, object]] = []
    engine = session.get_bind()

    def _on_execute(_conn, _cursor, statement, parameters, _context, _executemany):
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", _on_execute)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _on_execute)


def _selects_file_content(sql: str) -> bool:
    upper = sql.lstrip().upper()
    if not upper.startswith("SELECT"):
        return False
    if "FROM FILE" not in upper:
        return False
    projection = upper.split("FROM FILE", 1)[0]
    return "FILE.CONTENT" in projection or ", CONTENT" in projection or "SELECT CONTENT" in projection


@pytest.mark.integration
async def test_update_file_include_content_false_preserves_invariants_and_409_current_content(
    client: AsyncClient, db_session: Session
):
    user = make_user(db_session, "files_slim_put")
    project = make_project(db_session, user.id, name="Slim PUT Project")
    headers = auth_headers_for(user)

    large_v1 = "第一章正文内容，测试带宽与数据库回读优化。" * 1_000  # ~20k chars
    large_v2 = "第二稿修改后的正文内容，确保保存成功且版本号递增。" * 1_000
    large_v3 = "第三稿连续编辑的正文内容，验证合并版本与无回传。" * 1_000

    draft = make_file(db_session, project.id, title="第一章", file_type="draft", content=large_v1)
    assert draft.revision == 1

    # 1. Default include_content=True preserves full backward compatibility.
    default_resp = await client.put(
        f"/api/v1/files/{draft.id}",
        json={"content": large_v2, "base_revision": 1},
        headers=headers,
    )
    assert default_resp.status_code == 200
    default_body = default_resp.json()
    assert default_body["content"] == large_v2
    assert default_body["revision"] == 2
    assert default_body["version_quota_exceeded"] is False

    # 2. Content update with include_content=false omits body echo and skips content on post-commit refresh.
    with _capture_sql(db_session) as statements:
        slim_resp = await client.put(
            f"/api/v1/files/{draft.id}?include_content=false",
            json={"content": large_v3, "base_revision": 2},
            headers=headers,
        )
    assert slim_resp.status_code == 200
    slim_body = slim_resp.json()
    assert slim_body["content"] == ""
    assert slim_body["revision"] == 3
    assert slim_body["version_quota_exceeded"] is False
    assert json.loads(slim_body["file_metadata"])["word_count"] == count_words(large_v3)
    assert len(slim_resp.content) < len(default_resp.content) // 20

    # After UPDATE file, no SELECT should re-read file.content.
    update_indices = [
        i for i, (sql, _params) in enumerate(statements) if sql.lstrip().upper().startswith("UPDATE FILE")
    ]
    assert update_indices, f"Expected UPDATE file statement, got: {statements}"
    post_update_content_selects = [
        sql for sql, _params in statements[update_indices[-1] + 1 :] if _selects_file_content(sql)
    ]
    assert post_update_content_selects == []

    # Persisted body in DB and version coalescing stay intact.
    db_session.expire_all()
    persisted = db_session.get(File, draft.id)
    assert persisted is not None and persisted.content == large_v3 and persisted.revision == 3
    versions = db_session.exec(
        select(FileVersion).where(FileVersion.file_id == draft.id).order_by(FileVersion.version_number)
    ).all()
    assert len(versions) >= 1 and versions[-1].content == large_v3

    # 3. Title-only rename with include_content=false never selects File.content at all.
    with _capture_sql(db_session) as rename_statements:
        rename_resp = await client.put(
            f"/api/v1/files/{draft.id}?include_content=false",
            json={"title": "第一章 重命名", "base_revision": 3},
            headers=headers,
        )
    assert rename_resp.status_code == 200
    assert rename_resp.json()["title"] == "第一章 重命名"
    assert rename_resp.json()["content"] == ""
    assert rename_resp.json()["revision"] == 4
    assert [sql for sql, _params in rename_statements if _selects_file_content(sql)] == []

    # 4. 409 stale_write conflict with include_content=false MUST still return full current_content
    #    for both content writes and metadata/title writes (base_revision & base_updated_at).
    for payload in (
        {"content": "陈旧正文", "base_revision": 2},
        {"title": "陈旧标题", "base_revision": 2},
        {"content": "旧客户端陈旧正文", "base_updated_at": "2020-01-01T00:00:00+00:00"},
    ):
        conflict = await client.put(
            f"/api/v1/files/{draft.id}?include_content=false",
            json=payload,
            headers=headers,
        )
        assert conflict.status_code == 409
        detail = conflict.json()["error_detail"]
        assert conflict.json()["error_code"] == ErrorCode.RESOURCE_CONFLICT
        assert detail["reason"] == "stale_write"
        assert detail["current_revision"] == 4
        assert detail["current_content"] == large_v3


@pytest.mark.integration
async def test_update_file_include_content_false_preserves_version_quota_exceeded(
    client: AsyncClient, db_session: Session, monkeypatch
):
    user = make_user(db_session, "files_slim_quota")
    project = make_project(db_session, user.id, name="Quota Project")
    headers = auth_headers_for(user)
    draft = make_file(db_session, project.id, title="配额测试", file_type="draft", content="初始内容")

    svc = get_file_version_service()
    monkeypatch.setattr(svc, "find_coalescible_user_version_with_prev", lambda *_a, **_kw: (None, None))
    monkeypatch.setattr(svc, "check_user_version_quota", lambda *_a, **_kw: (False, 10, 10))

    resp = await client.put(
        f"/api/v1/files/{draft.id}?include_content=false",
        json={"content": "新内容保存但版本超限", "base_revision": 1},
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["content"] == ""
    assert body["revision"] == 2
    assert body["version_quota_exceeded"] is True

    db_session.expire_all()
    assert db_session.get(File, draft.id).content == "新内容保存但版本超限"


@pytest.mark.integration
async def test_move_file_include_content_false_defers_content_select_and_omits_body(
    client: AsyncClient, db_session: Session
):
    user = make_user(db_session, "files_slim_move")
    project = make_project(db_session, user.id, name="Slim Move Project")
    headers = auth_headers_for(user)

    folder_a = make_file(db_session, project.id, title="卷一", file_type="folder")
    folder_b = make_file(db_session, project.id, title="卷二", file_type="folder")
    large_body = "移动章节正文不应被查询或回传。" * 1_000
    draft = make_file(db_session, project.id, title="第一章", file_type="draft", content=large_body)

    # Default include_content=True echoes full content.
    default_move = await client.post(
        f"/api/v1/files/{draft.id}/move",
        json={"target_parent_id": folder_a.id},
        headers=headers,
    )
    assert default_move.status_code == 200
    assert default_move.json()["parent_id"] == folder_a.id
    assert default_move.json()["content"] == large_body

    # include_content=false never selects File.content and returns empty content string.
    with _capture_sql(db_session) as statements:
        slim_move = await client.post(
            f"/api/v1/files/{draft.id}/move?include_content=false",
            json={"target_parent_id": folder_b.id},
            headers=headers,
        )
    assert slim_move.status_code == 200
    assert slim_move.json()["parent_id"] == folder_b.id
    assert slim_move.json()["content"] == ""
    assert len(slim_move.content) < len(default_move.content) // 20
    draft_content_selects = [
        (sql, params)
        for sql, params in statements
        if _selects_file_content(sql) and draft.id in str(params)
    ]
    assert draft_content_selects == []

    db_session.expire_all()
    persisted = db_session.get(File, draft.id)
    assert persisted is not None and persisted.parent_id == folder_b.id and persisted.content == large_body


@pytest.mark.integration
async def test_upload_drafts_include_content_false_omits_body_echo_while_persisting(
    client: AsyncClient, db_session: Session
):
    user = make_user(db_session, "files_slim_upload")
    project = make_project(db_session, user.id, name="Slim Upload Project")
    headers = auth_headers_for(user)

    ch1_body = "风雪夜归人，万字草稿正文内容。" * 500
    ch2_body = "山雨欲来风满楼，续篇草稿正文内容。" * 500
    novel_bytes = f"第一章 起风\n{ch1_body}\n\n第二章 落雪\n{ch2_body}".encode()

    # Default include_content=True echoes chapter bodies.
    default_resp = await client.post(
        f"/api/v1/projects/{project.id}/files/upload-drafts",
        files=[("files", ("book_full.txt", novel_bytes, "text/plain"))],
        headers=headers,
    )
    assert default_resp.status_code == 200
    default_data = default_resp.json()
    assert default_data["total"] == 2
    assert default_data["files"][0]["content"] == ch1_body
    assert default_data["files"][1]["content"] == ch2_body

    # include_content=false returns metadata only without echoing chapter bodies.
    slim_resp = await client.post(
        f"/api/v1/projects/{project.id}/files/upload-drafts?include_content=false",
        files=[("files", ("book_slim.txt", novel_bytes, "text/plain"))],
        headers=headers,
    )
    assert slim_resp.status_code == 200
    slim_data = slim_resp.json()
    assert slim_data["total"] == 2
    assert slim_data["errors"] == []
    assert [f["content"] for f in slim_data["files"]] == ["", ""]
    assert len(slim_resp.content) < len(default_resp.content) // 20

    # Persisted files and initial v1 versions have full content.
    db_session.expire_all()
    for item, expected_body in zip(slim_data["files"], (ch1_body, ch2_body), strict=True):
        persisted = db_session.get(File, item["id"])
        assert persisted is not None and persisted.content == expected_body
        meta = json.loads(item["file_metadata"])
        assert meta["char_count"] == len(expected_body)
        assert meta["word_count"] == count_words(expected_body)
        v1 = db_session.exec(
            select(FileVersion).where(FileVersion.file_id == item["id"])
        ).first()
        assert v1 is not None and v1.content == expected_body
