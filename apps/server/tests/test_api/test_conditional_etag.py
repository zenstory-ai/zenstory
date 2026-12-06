"""Tests for RFC 9110 conditional GET (ETag / If-None-Match -> 304) across hot endpoints."""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient
from sqlalchemy import event
from sqlmodel import Session

from core.http_etag import (
    PRIVATE_CONDITIONAL_VARY,
    PRIVATE_NO_CACHE,
    format_weak_etag,
    if_none_match_matches,
    weak_etag_from_hash,
)
from models import User, UserSkill
from tests._factories import make_file, make_project, make_user


async def _create_and_login(
    client: AsyncClient,
    db_session: Session,
    *,
    username: str,
) -> tuple[User, dict[str, str]]:
    user = make_user(db_session, username, email=f"{username}@example.com")
    resp = await client.post(
        "/api/auth/login",
        data={"username": username, "password": "password123"},
    )
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return user, {"Authorization": f"Bearer {token}"}


# ==================== Unit tests for core.http_etag ====================


@pytest.mark.unit
def test_http_etag_formatting_and_rfc9110_weak_matching():
    tag = format_weak_etag("r3:2026-12-06T00:00:00+00:00")
    assert tag == 'W/"r3:2026-12-06T00:00:00+00:00"'

    hashed = weak_etag_from_hash("same-payload")
    assert hashed.startswith('W/"') and hashed.endswith('"')
    assert hashed == weak_etag_from_hash(b"same-payload")
    assert hashed != weak_etag_from_hash("other-payload")

    # Exact weak match & RFC 9110 weak comparison against strong tag
    assert if_none_match_matches(tag, tag) is True
    assert if_none_match_matches('"r3:2026-12-06T00:00:00+00:00"', tag) is True
    assert if_none_match_matches(tag, '"r3:2026-12-06T00:00:00+00:00"') is True

    # Wildcard
    assert if_none_match_matches("*", tag) is True
    assert if_none_match_matches("  *  ", tag) is True

    # Comma-separated list and commas inside quoted entity-tags
    comma_tag = format_weak_etag("a,b")
    assert if_none_match_matches(f'W/"x", {comma_tag}, "y"', comma_tag) is True
    assert if_none_match_matches(f'W/"x", "other", {tag}', tag) is True
    assert if_none_match_matches('W/"x", "y"', tag) is False

    # Case-sensitive weak indicator per RFC 9110 §8.8.3 & malformed inputs
    assert if_none_match_matches('w/"r3:2026-12-06T00:00:00+00:00"', tag) is False
    assert if_none_match_matches('W/"unterminated', tag) is False
    assert if_none_match_matches("", tag) is False
    assert if_none_match_matches(None, tag) is False


# ==================== Integration tests: /files/{file_id} ====================


@pytest.mark.integration
async def test_get_file_etag_304_skips_content_column_and_preserves_auth(
    client: AsyncClient,
    db_session: Session,
):
    owner, owner_headers = await _create_and_login(client, db_session, username="etag_file_owner")
    _other, other_headers = await _create_and_login(client, db_session, username="etag_file_other")

    project = make_project(db_session, owner.id, name="ETag Novel", project_type="novel")
    large_body = "雾夜港口的钟声回荡在石阶上。" * 2000  # ~84 KB UTF-8
    file = make_file(db_session, project.id, title="第一章", file_type="draft", content=large_body)

    # Cold 200 returns full body + ETag + Cache-Control + Vary
    r1 = await client.get(f"/api/v1/files/{file.id}", headers=owner_headers)
    assert r1.status_code == 200
    assert r1.json()["content"] == large_body
    etag = r1.headers.get("etag")
    assert etag is not None and etag.startswith('W/"r1:')
    assert r1.headers.get("cache-control") == PRIVATE_NO_CACHE
    vary_tokens = {v.strip().lower() for v in r1.headers.get("vary", "").split(",")}
    assert {"authorization", "accept-language"}.issubset(vary_tokens)

    # Conditional 304 MUST NOT query File.content from the database and returns 0 body bytes
    executed_sql: list[str] = []
    engine = db_session.get_bind()

    def _capture_sql(_conn, _cursor, statement, _params, _ctx, _execmany):
        executed_sql.append(statement)

    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        r2 = await client.get(
            f"/api/v1/files/{file.id}",
            headers={**owner_headers, "If-None-Match": etag},
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    assert r2.status_code == 304
    assert r2.content == b""
    assert r2.headers.get("etag") == etag
    assert r2.headers.get("cache-control") == PRIVATE_NO_CACHE
    assert r2.headers.get("vary") == PRIVATE_CONDITIONAL_VARY
    file_queries = [sql for sql in executed_sql if "FROM file" in sql or 'FROM "file"' in sql]
    assert file_queries, "Expected lightweight metadata query against file table"
    assert all("file.content" not in sql.lower() for sql in file_queries), (
        f"304 path must not load File.content, got SQL: {file_queries}"
    )

    # Weak comparison with strong-quoted tag and comma list also yields 304
    strong_tag = etag.removeprefix("W/")
    r3 = await client.get(
        f"/api/v1/files/{file.id}",
        headers={**owner_headers, "If-None-Match": f'W/"stale", {strong_tag}'},
    )
    assert r3.status_code == 304

    # Ownership & 404 semantics stay identical even with If-None-Match: *
    r_forbidden = await client.get(
        f"/api/v1/files/{file.id}",
        headers={**other_headers, "If-None-Match": "*"},
    )
    assert r_forbidden.status_code == 403

    r_missing = await client.get(
        "/api/v1/files/nonexistent-file-id",
        headers={**owner_headers, "If-None-Match": "*"},
    )
    assert r_missing.status_code == 404

    # Updating the file changes ETag -> stale If-None-Match gets 200 with updated content
    put_res = await client.put(
        f"/api/v1/files/{file.id}",
        headers=owner_headers,
        json={"content": "第一章改写后的新正文。", "base_revision": 1},
    )
    assert put_res.status_code == 200

    r4 = await client.get(
        f"/api/v1/files/{file.id}",
        headers={**owner_headers, "If-None-Match": etag},
    )
    assert r4.status_code == 200
    assert r4.json()["content"] == "第一章改写后的新正文。"
    new_etag = r4.headers.get("etag")
    assert new_etag is not None and new_etag != etag and new_etag.startswith('W/"r2:')


# ==================== Integration tests: /projects/{id}/file-tree ====================


@pytest.mark.integration
async def test_file_tree_etag_304_and_invalidation(
    client: AsyncClient,
    db_session: Session,
):
    owner, owner_headers = await _create_and_login(client, db_session, username="etag_tree_owner")
    _other, other_headers = await _create_and_login(client, db_session, username="etag_tree_other")

    project = make_project(db_session, owner.id, name="Tree ETag Novel", project_type="novel")
    folder = make_file(db_session, project.id, title="正文", file_type="folder", content="", order=1)
    chapter = make_file(
        db_session,
        project.id,
        parent_id=folder.id,
        title="第一章",
        file_type="draft",
        content="正文内容" * 500,
        order=1,
    )

    r1 = await client.get(f"/api/v1/projects/{project.id}/file-tree", headers=owner_headers)
    assert r1.status_code == 200
    etag_no_content = r1.headers.get("etag")
    assert etag_no_content is not None and etag_no_content.startswith('W/"')
    assert r1.headers.get("cache-control") == PRIVATE_NO_CACHE

    # include_content=true gets a distinct ETag
    r1_with_content = await client.get(
        f"/api/v1/projects/{project.id}/file-tree",
        params={"include_content": "true"},
        headers=owner_headers,
    )
    assert r1_with_content.status_code == 200
    etag_with_content = r1_with_content.headers.get("etag")
    assert etag_with_content is not None and etag_with_content != etag_no_content

    # 304 on include_content=true skips loading File.content
    executed_sql: list[str] = []
    engine = db_session.get_bind()

    def _capture_sql(_conn, _cursor, statement, _params, _ctx, _execmany):
        executed_sql.append(statement)

    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        r2 = await client.get(
            f"/api/v1/projects/{project.id}/file-tree",
            params={"include_content": "true"},
            headers={**owner_headers, "If-None-Match": etag_with_content},
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    assert r2.status_code == 304
    assert r2.content == b""
    assert r2.headers.get("etag") == etag_with_content
    assert all("file.content" not in sql.lower() for sql in executed_sql)

    # Foreign user gets 403 even with If-None-Match: *
    r_forbidden = await client.get(
        f"/api/v1/projects/{project.id}/file-tree",
        headers={**other_headers, "If-None-Match": "*"},
    )
    assert r_forbidden.status_code == 403

    # Creating a file invalidates the ETag -> 200 with new ETag
    create_res = await client.post(
        f"/api/v1/projects/{project.id}/files",
        headers=owner_headers,
        json={"title": "第二章", "file_type": "draft", "parent_id": folder.id, "content": "新章节"},
    )
    assert create_res.status_code == 200

    r3 = await client.get(
        f"/api/v1/projects/{project.id}/file-tree",
        headers={**owner_headers, "If-None-Match": etag_no_content},
    )
    assert r3.status_code == 200
    assert r3.headers.get("etag") != etag_no_content
    assert len(r3.json()["tree"][0]["children"]) == 2
    assert chapter.id in [c["id"] for c in r3.json()["tree"][0]["children"]]


# ==================== Integration tests: /skills ====================


@pytest.mark.integration
async def test_list_skills_etag_304_locale_and_invalidation(
    client: AsyncClient,
    db_session: Session,
):
    user, headers = await _create_and_login(client, db_session, username="etag_skills_user")
    skill = UserSkill(
        user_id=user.id,
        name="节奏控制",
        description="控制叙事节奏",
        triggers=json.dumps(["节奏"]),
        instructions="详细的写作方法论正文。" * 400,
    )
    db_session.add(skill)
    db_session.commit()
    db_session.refresh(skill)

    r1 = await client.get(
        "/api/v1/skills",
        headers={**headers, "Accept-Language": "zh"},
    )
    assert r1.status_code == 200
    etag_zh = r1.headers.get("etag")
    assert etag_zh is not None and etag_zh.startswith('W/"')
    assert r1.headers.get("cache-control") == PRIVATE_NO_CACHE
    assert "accept-language" in r1.headers.get("vary", "").lower()

    # 304 skips loading UserSkill.instructions even with include_instructions=true
    executed_sql: list[str] = []
    engine = db_session.get_bind()

    def _capture_sql(_conn, _cursor, statement, _params, _ctx, _execmany):
        executed_sql.append(statement)

    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        r2 = await client.get(
            "/api/v1/skills",
            headers={**headers, "Accept-Language": "zh", "If-None-Match": etag_zh},
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    assert r2.status_code == 304
    assert r2.content == b""
    assert r2.headers.get("etag") == etag_zh
    assert all("user_skill.instructions" not in sql.lower() for sql in executed_sql)

    # Different locale produces a different ETag -> 200
    r_en = await client.get(
        "/api/v1/skills",
        headers={**headers, "Accept-Language": "en", "If-None-Match": etag_zh},
    )
    assert r_en.status_code == 200
    assert r_en.headers.get("etag") != etag_zh

    # include_instructions=false produces a different ETag -> 200
    r_slim = await client.get(
        "/api/v1/skills",
        params={"include_instructions": "false"},
        headers={**headers, "Accept-Language": "zh", "If-None-Match": etag_zh},
    )
    assert r_slim.status_code == 200
    assert r_slim.headers.get("etag") != etag_zh

    # Updating the skill invalidates ETag -> 200
    upd = await client.put(
        f"/api/v1/skills/{skill.id}",
        headers=headers,
        json={"description": "更新后的描述"},
    )
    assert upd.status_code == 200

    r_after = await client.get(
        "/api/v1/skills",
        headers={**headers, "Accept-Language": "zh", "If-None-Match": etag_zh},
    )
    assert r_after.status_code == 200
    assert r_after.headers.get("etag") != etag_zh


# ==================== Integration tests: /subscription/quota & CORS ====================


@pytest.mark.integration
async def test_subscription_quota_etag_304_invalidation_and_cors_expose_headers(
    client: AsyncClient,
    db_session: Session,
):
    user, headers = await _create_and_login(client, db_session, username="etag_quota_user")

    r1 = await client.get(
        "/api/v1/subscription/quota",
        headers={**headers, "Origin": "http://localhost:5173"},
    )
    assert r1.status_code == 200
    etag = r1.headers.get("etag")
    assert etag is not None and etag.startswith('W/"')
    assert r1.headers.get("cache-control") == PRIVATE_NO_CACHE
    vary_tokens = {v.strip().lower() for v in r1.headers.get("vary", "").split(",")}
    assert {"authorization", "accept-language"}.issubset(vary_tokens)
    exposed = {h.strip().lower() for h in r1.headers.get("access-control-expose-headers", "").split(",")}
    assert "etag" in exposed
    assert "x-has-more" in exposed

    # Unchanged quota returns 304
    r2 = await client.get(
        "/api/v1/subscription/quota",
        headers={**headers, "If-None-Match": etag},
    )
    assert r2.status_code == 304
    assert r2.content == b""
    assert r2.headers.get("etag") == etag

    # Creating a project changes projects.used -> invalidates quota ETag
    make_project(db_session, user.id, name="Quota Bump Novel", project_type="novel")
    r3 = await client.get(
        "/api/v1/subscription/quota",
        headers={**headers, "If-None-Match": etag},
    )
    assert r3.status_code == 200
    assert r3.headers.get("etag") != etag
    assert r3.json()["projects"]["used"] == r1.json()["projects"]["used"] + 1
