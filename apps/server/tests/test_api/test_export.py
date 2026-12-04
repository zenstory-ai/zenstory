"""Tests for Export API (GET /api/v1/projects/{project_id}/export/drafts)."""

import logging
from datetime import datetime, timedelta
from urllib.parse import quote, unquote

import pytest
from httpx import AsyncClient

from core.error_codes import ErrorCode
from models.subscription import UserSubscription
from tests._factories import ensure_plan, make_authed_user


async def _create_project_with_files(
    client: AsyncClient,
    db_session,
    *,
    project_name: str = "测试项目",
    project_type: str | None = None,
    files: list[dict] | None = None,
) -> tuple[dict[str, str], str]:
    _, headers = make_authed_user(db_session)
    body = {"name": project_name, "description": ""}
    if project_type:
        body["project_type"] = project_type
    resp = await client.post("/api/v1/projects", json=body, headers=headers)
    assert resp.status_code == 200
    pid = resp.json()["id"]
    for f in files or []:
        payload = {"file_type": "draft", **f}
        if payload.get("parent_id") == "__script_folder__":
            payload["parent_id"] = f"{pid}-script-folder"
        await client.post(f"/api/v1/projects/{pid}/files", json=payload, headers=headers)
    return headers, pid


@pytest.mark.integration
async def test_export_drafts_success_bom_filename_and_draft_only(client: AsyncClient, db_session):
    headers, pid = await _create_project_with_files(
        client,
        db_session,
        project_name="中文项目名",
        files=[
            {"title": "大纲", "content": "这是大纲内容", "file_type": "outline"},
            {"title": "第一章 开始", "content": "这是第一章的内容"},
            {"title": "第二章 发展", "content": "这是第二章的内容"},
        ],
    )
    resp = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers=headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/plain; charset=utf-8"
    assert resp.content[:3] == b"\xef\xbb\xbf"  # UTF-8 BOM

    cd = resp.headers.get("content-disposition", "")
    assert "attachment" in cd and "UTF-8''" in cd
    decoded_name = unquote(cd.split("UTF-8''")[1].split(";")[0].strip())
    assert "_正文.txt" in decoded_name

    content = resp.content.decode("utf-8-sig")
    assert all(s in content for s in ("第一章 开始", "这是第一章的内容", "第二章 发展", "这是第二章的内容", "---"))
    assert "这是大纲内容" not in content and "大纲" not in content


@pytest.mark.integration
async def test_export_filename_header_is_readable_cross_origin(client: AsyncClient, db_session):
    from main import all_origins

    assert all_origins
    origin = all_origins[0]
    headers, pid = await _create_project_with_files(
        client, db_session, project_name="雨夜", files=[{"title": "第一章", "content": "正文"}],
    )
    resp = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers={**headers, "Origin": origin})
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == origin
    exposed = [h.strip().lower() for h in resp.headers["access-control-expose-headers"].split(",")]
    assert exposed.count("content-disposition") == 1
    assert resp.headers["content-disposition"] == f"attachment; filename*=UTF-8''{quote('雨夜_正文.txt')}"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("project_type", "files", "expected_order"),
    [
        (
            "screenplay",
            [
                {"title": "第10集：测试", "content": "第十集", "file_type": "script", "parent_id": "__script_folder__"},
                {"title": "第1集：测试", "content": "第一集", "file_type": "script", "parent_id": "__script_folder__"},
                {"title": "第9集：旧数据", "content": "第九集", "file_type": "draft", "parent_id": "__script_folder__"},
            ],
            ["第1集：测试", "第9集：旧数据", "第10集：测试"],
        ),
        (
            None,
            [
                {"title": "第三章 后续", "content": "三"},
                {"title": "第一章 开始", "content": "一"},
                {"title": "第二章 中间", "content": "二"},
            ],
            ["第一章 开始", "第二章 中间", "第三章 后续"],
        ),
        (
            None,
            [
                {"title": "第3章 结尾", "content": "3"},
                {"title": "第1章 开头", "content": "1"},
                {"title": "第2章 中间", "content": "2"},
            ],
            ["第1章 开头", "第2章 中间", "第3章 结尾"],
        ),
        (
            None,
            [
                {"title": "第二章", "content": "二", "order": 2},
                {"title": "第一章", "content": "一", "order": 1},
            ],
            ["第一章", "第二章"],
        ),
    ],
)
async def test_export_drafts_ordering_and_screenplay_scripts(
    client: AsyncClient, db_session, project_type, files, expected_order
):
    headers, pid = await _create_project_with_files(client, db_session, project_type=project_type, files=files)
    resp = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers=headers)
    assert resp.status_code == 200
    content = resp.content.decode("utf-8-sig")
    positions = [content.find(title) for title in expected_order]
    assert all(p >= 0 for p in positions) and positions == sorted(positions)


@pytest.mark.integration
async def test_export_drafts_special_characters(client: AsyncClient, db_session):
    special = '换行符测试\n\n制表符\t测试\n引号"测试"\n中文标点：，。！？\n英文标点:,.!?\n123456\n@#$%^&*()'
    headers, pid = await _create_project_with_files(
        client, db_session, files=[{"title": "特殊章节", "content": special}],
    )
    resp = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers=headers)
    assert resp.status_code == 200
    content = resp.content.decode("utf-8-sig")
    for token in ("换行符测试", "制表符\t测试", '引号"测试"', "中文标点：，。！？", "英文标点:,.!?", "123456", "@#$%^&*()"):
        assert token in content


@pytest.mark.integration
async def test_export_drafts_error_and_access_guards(client: AsyncClient, db_session, caplog):
    # Unauthenticated
    assert (await client.get("/api/v1/projects/some-id/export/drafts")).status_code == 401

    headers, pid = await _create_project_with_files(client, db_session, project_name="空项目")
    _, other_headers = make_authed_user(db_session)

    # No drafts -> 404 + INFO log
    with caplog.at_level(logging.INFO, logger="api.export"):
        empty = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers=headers)
    assert empty.status_code == 404 and empty.json()["error_code"] == ErrorCode.EXPORT_NO_DRAFTS
    empty_logs = [r for r in caplog.records if r.name == "api.export" and r.message == "export_project_drafts: No drafts found"]
    assert len(empty_logs) == 1 and empty_logs[0].levelno == logging.INFO

    # Nonexistent & unauthorized & soft-deleted
    r_404 = await client.get("/api/v1/projects/nonexistent-id/export/drafts", headers=headers)
    assert r_404.status_code == 404 and r_404.json()["error_code"] == ErrorCode.PROJECT_NOT_FOUND
    r_403 = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers=other_headers)
    assert r_403.status_code == 403 and r_403.json()["error_code"] == ErrorCode.NOT_AUTHORIZED_TO_EXPORT

    await client.delete(f"/api/v1/projects/{pid}", headers=headers)
    r_del = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers=headers)
    assert r_del.status_code == 404 and r_del.json()["error_code"] == ErrorCode.PROJECT_NOT_FOUND


@pytest.mark.integration
async def test_export_drafts_format_restricted_by_plan(client: AsyncClient, db_session):
    user, headers = make_authed_user(db_session)
    plan = ensure_plan(db_session, f"export-restricted-{user.id[:8]}", features={"export_formats": ["md"]})
    now = datetime.utcnow()
    db_session.add(
        UserSubscription(
            user_id=user.id,
            plan_id=plan.id,
            status="active",
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=30),
            cancel_at_period_end=False,
        )
    )
    db_session.commit()

    pid = (await client.post("/api/v1/projects", json={"name": "受限"}, headers=headers)).json()["id"]
    await client.post(f"/api/v1/projects/{pid}/files", json={"title": "第一章", "content": "内容", "file_type": "draft"}, headers=headers)
    resp = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers=headers)
    assert resp.status_code == 402 and resp.json()["error_code"] == ErrorCode.QUOTA_EXPORT_FORMAT_RESTRICTED
