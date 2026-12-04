"""Tests for Admin API (auth/superuser permissions, user management CRUD/pagination, system prompt CRUD)."""

import pytest
from httpx import AsyncClient
from sqlmodel import Session

from models import SystemPromptConfig, User
from tests._factories import _DEFAULT_PASSWORD_HASH, make_authed_user, make_user


@pytest.mark.integration
async def test_admin_endpoints_enforce_auth_and_superuser(client: AsyncClient, db_session: Session):
    _, normal_h = make_authed_user(db_session, "normaluser")
    target = make_user(db_session, "targetuser")

    endpoints = [
        ("GET", "/api/admin/users", None),
        ("GET", f"/api/admin/users/{target.id}", None),
        ("PUT", f"/api/admin/users/{target.id}", {"username": "updated"}),
        ("DELETE", f"/api/admin/users/{target.id}", None),
        ("GET", "/api/admin/prompts", None),
        ("GET", "/api/admin/prompts/novel", None),
        ("PUT", "/api/admin/prompts/novel", {"role_definition": "R", "capabilities": "C"}),
        ("DELETE", "/api/admin/prompts/novel", None),
    ]
    for method, url, payload in endpoints:
        kw = {"json": payload} if payload is not None else {}
        assert (await client.request(method, url, **kw)).status_code == 401
        assert (await client.request(method, url, headers=normal_h, **kw)).status_code == 403


@pytest.mark.integration
async def test_admin_users_crud_search_pagination_and_self_delete_guard(client: AsyncClient, db_session: Session):
    admin, headers = make_authed_user(db_session, "admin", is_superuser=True)
    for i in range(24):
        prefix = "reader" if i < 7 else "writer"
        db_session.add(User(username=f"{prefix}{i:02d}", email=f"{prefix}{i:02d}@example.com", hashed_password=_DEFAULT_PASSWORD_HASH, email_verified=True))
    db_session.commit()

    # Full pagination stability & filtered search total
    pages = [(await client.get(f"/api/admin/users?skip={s}&limit=10", headers=headers)).json() for s in (0, 10, 20)]
    assert [p["total"] for p in pages] == [25, 25, 25]
    assert [len(p["items"]) for p in pages] == [10, 10, 5]
    assert len({i["id"] for p in pages for i in p["items"]}) == 25

    filtered = [(await client.get(f"/api/admin/users?skip={s}&limit=5&search=reader", headers=headers)).json() for s in (0, 5)]
    assert [p["total"] for p in filtered] == [7, 7] and [len(p["items"]) for p in filtered] == [5, 2]
    assert {i["username"] for p in filtered for i in p["items"]} == {f"reader{i:02d}" for i in range(7)}

    # Detail, update, soft-delete, 404s, self-delete guard
    target = make_user(db_session, "target_crud")
    missing = "00000000-0000-0000-0000-000000000000"
    assert (await client.get(f"/api/admin/users/{target.id}", headers=headers)).json()["email"] == target.email
    assert (await client.get(f"/api/admin/users/{missing}", headers=headers)).status_code == 404

    upd = (await client.put(f"/api/admin/users/{target.id}", headers=headers, json={"username": "updateduser", "is_active": False})).json()
    assert (upd["username"], upd["is_active"]) == ("updateduser", False)
    assert (await client.put(f"/api/admin/users/{missing}", headers=headers, json={"username": "missing_user"})).status_code == 404

    assert (await client.delete(f"/api/admin/users/{target.id}", headers=headers)).json()["is_active"] is False
    assert (await client.delete(f"/api/admin/users/{missing}", headers=headers)).status_code == 404
    assert (await client.delete(f"/api/admin/users/{admin.id}", headers=headers)).status_code == 400


@pytest.mark.integration
async def test_admin_system_prompts_crud_and_versioning(client: AsyncClient, db_session: Session):
    admin, headers = make_authed_user(db_session, "admin_p", is_superuser=True)
    assert (await client.get("/api/admin/prompts", headers=headers)).json() == []
    assert (await client.get("/api/admin/prompts/nonexistent", headers=headers)).status_code == 404
    assert (await client.delete("/api/admin/prompts/nonexistent", headers=headers)).status_code == 404

    # Create
    created = (
        await client.put(
            "/api/admin/prompts/novel",
            headers=headers,
            json={
                "role_definition": "Novel assistant",
                "capabilities": "Plot & characters",
                "directory_structure": "chapters/",
                "content_structure": "Acts",
                "file_types": "outline, draft",
                "writing_guidelines": "Show don't tell",
                "include_dialogue_guidelines": True,
                "primary_content_type": "prose",
                "is_active": True,
            },
        )
    ).json()
    assert (created["project_type"], created["version"], created["created_by"]) == ("novel", 1, admin.id)
    assert len((await client.get("/api/admin/prompts", headers=headers)).json()) == 1
    assert (await client.get("/api/admin/prompts/novel", headers=headers)).json()["role_definition"] == "Novel assistant"

    # Update increments version
    updated = (
        await client.put(
            "/api/admin/prompts/novel",
            headers=headers,
            json={"role_definition": "Updated role", "capabilities": "Updated cap", "expected_version": 1},
        )
    ).json()
    assert (updated["role_definition"], updated["version"]) == ("Updated role", 2)

    # Delete
    deleted = await client.delete("/api/admin/prompts/novel", headers=headers)
    assert deleted.status_code == 200 and "message" in deleted.json()
    assert db_session.query(SystemPromptConfig).filter(SystemPromptConfig.project_type == "novel").first() is None
