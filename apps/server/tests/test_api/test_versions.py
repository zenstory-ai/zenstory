"""Tests for file version history API (list, create, compare, rollback, quota, access control)."""

from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient

from models.subscription import UserSubscription
from tests._factories import ensure_plan, make_authed_user, make_file


async def _create_versioned_draft(
    client: AsyncClient,
    db_session,
    *,
    title: str = "Test File",
    content: str = "Content",
) -> tuple[dict[str, str], str, str]:
    _, headers = make_authed_user(db_session)
    project_id = (await client.post("/api/v1/projects", json={"name": "Test Project"}, headers=headers)).json()["id"]
    file_id = (
        await client.post(
            f"/api/v1/projects/{project_id}/files",
            json={"title": title, "content": content, "file_type": "draft"},
            headers=headers,
        )
    ).json()["id"]
    return headers, project_id, file_id


async def _add_version(client: AsyncClient, file_id: str, headers: dict[str, str], content: str, **extra):
    payload = {"content": content, "change_type": "edit", **extra}
    resp = await client.post(f"/api/v1/files/{file_id}/versions", json=payload, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.integration
async def test_get_version_list_creation_baseline_and_legacy_empty(client: AsyncClient, db_session):
    """新建正文有系统基线；旧的未版本化文件仍可返回空历史。"""
    headers, project_id, file_id = await _create_versioned_draft(client, db_session, content="Initial content")

    resp = await client.get(f"/api/v1/files/{file_id}/versions", headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert (data["file_id"], data["file_title"], data["total"]) == (file_id, "Test File", 1)
    baseline = data["versions"][0]
    assert (baseline["version_number"], baseline["is_base_version"], baseline["change_type"], baseline["change_source"]) == (
        1, True, "create", "system",
    )
    assert (await client.get(f"/api/v1/files/{file_id}/versions/1/content", headers=headers)).json()["content"] == "Initial content"

    legacy = make_file(db_session, project_id, title="Legacy unversioned", file_type="draft", content="Legacy content")
    empty = await client.get(f"/api/v1/files/{legacy.id}/versions", headers=headers)
    assert empty.status_code == 200 and empty.json()["total"] == 0 and empty.json()["versions"] == []


@pytest.mark.integration
async def test_create_list_paginate_and_latest_versions(client: AsyncClient, db_session):
    headers, _, file_id = await _create_versioned_draft(client, db_session)

    v2 = await _add_version(client, file_id, headers, "First version content", change_source="user", change_summary="Initial version")
    assert (v2["version_number"], v2["is_base_version"], v2["change_type"], v2["change_source"]) == (2, False, "edit", "user")
    assert (v2["change_summary"], v2["word_count"], v2["char_count"]) == ("Initial version", 3, 21)

    nums = [v2["version_number"]]
    for idx in range(2, 6):
        nums.append((await _add_version(client, file_id, headers, f"Version {idx}", change_source="user"))["version_number"])
    assert nums == [2, 3, 4, 5, 6]

    listed = (await client.get(f"/api/v1/files/{file_id}/versions", headers=headers)).json()
    assert listed["total"] == 6 and [v["version_number"] for v in listed["versions"]] == [6, 5, 4, 3, 2, 1]
    assert listed["versions"][-1]["change_source"] == "system"

    p1 = (await client.get(f"/api/v1/files/{file_id}/versions?limit=2&offset=0", headers=headers)).json()["versions"]
    p2 = (await client.get(f"/api/v1/files/{file_id}/versions?limit=2&offset=2", headers=headers)).json()["versions"]
    assert [v["version_number"] for v in p1] == [6, 5]
    assert [v["version_number"] for v in p2] == [4, 3]

    latest = (await client.get(f"/api/v1/files/{file_id}/versions/latest", headers=headers)).json()
    assert latest["version_number"] == 6


@pytest.mark.integration
async def test_get_version_content_and_special_character_integrity(client: AsyncClient, db_session):
    headers, _, file_id = await _create_versioned_draft(client, db_session, content="Initial content")

    c1 = "First version with some content"
    v2 = await _add_version(client, file_id, headers, c1)
    assert v2["version_number"] == 2
    await client.put(f"/api/v1/files/{file_id}", json={"content": c1}, headers=headers)

    c2 = 'Line 1\nLine 2 with 特殊字符\nLine 3 with "quotes"\nLine 4\twith\ttabs'
    v3 = await _add_version(client, file_id, headers, c2)
    assert v3["version_number"] == 3  # Web save in coalescing window merges into v2.
    await client.put(f"/api/v1/files/{file_id}", json={"content": c2}, headers=headers)

    r1 = (await client.get(f"/api/v1/files/{file_id}/versions/2/content", headers=headers)).json()
    assert (r1["version_number"], r1["content"], r1["word_count"]) == (2, c1, 5)
    r2 = (await client.get(f"/api/v1/files/{file_id}/versions/3/content", headers=headers)).json()
    assert (r2["version_number"], r2["content"]) == (3, c2)


@pytest.mark.integration
async def test_compare_and_rollback_versions(client: AsyncClient, db_session):
    headers, _, file_id = await _create_versioned_draft(client, db_session)

    v2 = await _add_version(client, file_id, headers, "Line 1\nLine 2\nLine 3")
    v3 = await _add_version(client, file_id, headers, "Line 1\nLine 2 modified\nLine 3\nLine 4")
    await _add_version(client, file_id, headers, "Version 3 content")
    assert (v2["version_number"], v3["version_number"]) == (2, 3)

    cmp_data = (await client.get(f"/api/v1/files/{file_id}/versions/compare?v1=2&v2=3", headers=headers)).json()
    assert (cmp_data["file_id"], cmp_data["version1"]["number"], cmp_data["version2"]["number"]) == (file_id, 2, 3)
    assert {"unified_diff", "html_diff", "stats"} <= set(cmp_data)
    assert "+Line 4" in cmp_data["unified_diff"]

    rb = (await client.post(f"/api/v1/files/{file_id}/versions/2/rollback", headers=headers)).json()
    assert (rb["success"], rb["restored_version"], rb["new_version_number"], rb["file_id"]) == (True, 2, 6, file_id)
    assert (await client.get(f"/api/v1/files/{file_id}/versions/5/content", headers=headers)).json()["content"] == "Content"
    assert (await client.get(f"/api/v1/files/{file_id}", headers=headers)).json()["content"] == "Line 1\nLine 2\nLine 3"
    assert (await client.get(f"/api/v1/files/{file_id}/versions/6/content", headers=headers)).json()["content"] == "Line 1\nLine 2\nLine 3"


@pytest.mark.integration
async def test_rollback_is_not_blocked_by_file_version_quota(client: AsyncClient, db_session):
    """额度满时回滚照常恢复正文，并由最旧的用户版本给恢复记录腾位。"""
    user, headers = make_authed_user(db_session, "user8_quota")
    plan = ensure_plan(db_session, f"rollback-limit-{user.id[:8]}", features={"file_versions_per_file": 1})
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

    project_id = (await client.post("/api/v1/projects", json={"name": "P"}, headers=headers)).json()["id"]
    file_id = (
        await client.post(f"/api/v1/projects/{project_id}/files", json={"title": "F", "content": "Content", "file_type": "draft"}, headers=headers)
    ).json()["id"]
    v2 = await _add_version(client, file_id, headers, "Version 1 content")

    rb = await client.post(f"/api/v1/files/{file_id}/versions/{v2['version_number']}/rollback", headers=headers)
    assert rb.status_code == 200, rb.text
    payload = rb.json()
    assert (payload["success"], payload["restored_version"], payload["snapshot_created"], payload["version_quota_exceeded"], payload["new_version_number"]) == (
        True, 2, True, False, 4,
    )
    # v2 made room; the system backup of the replaced text (v3) stays.
    assert [v["version_number"] for v in (await client.get(f"/api/v1/files/{file_id}/versions", headers=headers)).json()["versions"]] == [4, 3, 1]
    assert (await client.get(f"/api/v1/files/{file_id}/versions/2/content", headers=headers)).status_code == 404
    assert (await client.get(f"/api/v1/files/{file_id}/versions/4/content", headers=headers)).json()["content"] == "Version 1 content"
    assert (await client.get(f"/api/v1/files/{file_id}", headers=headers)).json()["content"] == "Version 1 content"


@pytest.mark.integration
async def test_base_version_interval_and_auto_save_filter(client: AsyncClient, db_session):
    headers, _, file_id = await _create_versioned_draft(client, db_session)
    for i in range(10):
        await _add_version(client, file_id, headers, f"Version {i + 1}")
    versions = (await client.get(f"/api/v1/files/{file_id}/versions?limit=100", headers=headers)).json()["versions"]
    base_nums = {v["version_number"] for v in versions if v["is_base_version"]}
    assert {1, 10} <= base_nums

    # Auto-save filter
    headers2, _, file_id2 = await _create_versioned_draft(client, db_session)
    await _add_version(client, file_id2, headers2, "Normal edit", change_type="edit")
    await _add_version(client, file_id2, headers2, "Auto save", change_type="auto_save")
    r_default = (await client.get(f"/api/v1/files/{file_id2}/versions", headers=headers2)).json()["versions"]
    r_all = (await client.get(f"/api/v1/files/{file_id2}/versions?include_auto_save=true", headers=headers2)).json()["versions"]
    assert {v["change_type"] for v in r_default} == {"create", "edit"}
    assert {v["change_type"] for v in r_all} == {"create", "edit", "auto_save"}


@pytest.mark.integration
async def test_version_errors_and_access_control(client: AsyncClient, db_session, monkeypatch):
    headers, _, file_id = await _create_versioned_draft(client, db_session)
    _, other_headers = make_authed_user(db_session)

    assert (await client.get("/api/v1/files/nonexistent/versions")).status_code == 401
    assert (await client.get(f"/api/v1/files/{file_id}/versions", headers=other_headers)).status_code == 403
    assert (await client.get(f"/api/v1/files/{file_id}/versions/999/content", headers=headers)).status_code == 404

    # Unexpected ValueError must return 500 without leaking raw message
    from services.features.file_version_service import get_file_version_service

    monkeypatch.setattr(
        get_file_version_service(),
        "get_content_at_version",
        lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("internal secret diff failure")),
    )
    for resp in (
        await client.get(f"/api/v1/files/{file_id}/versions/1/content", headers=headers),
        await client.post(f"/api/v1/files/{file_id}/versions/1/rollback", headers=headers),
    ):
        assert resp.status_code == 500 and "internal secret diff failure" not in resp.text
