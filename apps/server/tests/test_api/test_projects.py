"""Tests for Projects API (CRUD, folder init, validation, notes optimistic concurrency, templates)."""

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from config.project_status import PROJECT_STATUS_MAX_LENGTHS
from models import File, Project, User
from tests._factories import make_authed_user, make_project, make_user, make_user_project


@pytest.mark.integration
async def test_project_crud_and_admin_access(client: AsyncClient, db_session):
    user, headers = make_authed_user(db_session)
    assert (await client.get("/api/v1/projects")).status_code == 401
    assert (await client.post("/api/v1/projects", json={"name": "No Auth"})).status_code == 401
    assert (await client.get("/api/v1/projects", headers=headers)).json() == []
    assert (await client.get("/api/v1/projects/00000000-0000-0000-0000-000000000000", headers=headers)).status_code == 404

    created = (await client.post("/api/v1/projects", json={"name": "My Novel", "project_type": "novel"}, headers=headers)).json()
    assert (created["name"], created["project_type"], created["owner_id"]) == ("My Novel", "novel", user.id)
    p2 = make_project(db_session, user.id, name="Project 2")

    listed = (await client.get("/api/v1/projects", headers=headers)).json()
    assert {p["name"] for p in listed} == {"My Novel", "Project 2"}
    assert (await client.get(f"/api/v1/projects/{p2.id}", headers=headers)).json()["name"] == "Project 2"

    # Admin can access another user's project
    _, admin_h = make_authed_user(db_session, is_superuser=True)
    assert (await client.get(f"/api/v1/projects/{p2.id}", headers=admin_h)).json()["id"] == p2.id

    # Update + reject invalid type & protected fields
    upd = (await client.put(f"/api/v1/projects/{p2.id}", json={"name": "New Name", "description": "Desc"}, headers=headers)).json()
    assert (upd["name"], upd["description"]) == ("New Name", "Desc")
    assert (await client.put(f"/api/v1/projects/{p2.id}", json={"project_type": "essay"}, headers=headers)).status_code == 422

    other = make_user(db_session)
    assert (
        await client.put(
            f"/api/v1/projects/{p2.id}",
            json={"name": "Hack", "owner_id": other.id, "is_deleted": True, "deleted_at": "2026-02-20T00:00:00Z"},
            headers=headers,
        )
    ).status_code == 422
    db_session.refresh(p2)
    assert (p2.name, p2.owner_id, p2.is_deleted) == ("New Name", user.id, False)

    # Soft delete
    assert (await client.delete(f"/api/v1/projects/{p2.id}", headers=headers)).status_code == 200
    db_session.refresh(p2)
    assert p2.is_deleted is True and p2.deleted_at is not None


@pytest.mark.integration
@pytest.mark.parametrize(
    ("project_type", "expected_folders"),
    [
        ("screenplay", ["角色", "设定", "素材", "分集大纲", "剧本"]),
        ("short", ["人物", "构思", "素材", "正文"]),
    ],
)
async def test_create_project_initializes_folders_by_type(client: AsyncClient, db_session, project_type, expected_folders):
    _, headers = make_authed_user(db_session)
    resp = await client.post("/api/v1/projects", json={"name": f"My {project_type}", "project_type": project_type}, headers=headers)
    assert resp.status_code == 200
    folders = db_session.exec(
        select(File).where(File.project_id == resp.json()["id"], File.file_type == "folder").order_by(File.order)
    ).all()
    assert [f.title for f in folders] == expected_folders


@pytest.mark.integration
async def test_create_project_invalid_type_and_folder_init_rollback(client: AsyncClient, db_session, monkeypatch):
    user, headers = make_authed_user(db_session)
    assert (await client.post("/api/v1/projects", json={"name": "Bad", "project_type": "essay"}, headers=headers)).status_code == 422

    monkeypatch.setattr("services.project_service.get_folders_for_type", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert (await client.post("/api/v1/projects", json={"name": "Rollback", "project_type": "novel"}, headers=headers)).status_code == 500
    assert db_session.exec(select(Project).where(Project.owner_id == user.id, Project.name == "Rollback")).all() == []


@pytest.mark.integration
async def test_patch_project_metadata_trim_clear_and_validation(client: AsyncClient, db_session):
    _, headers, project = make_user_project(db_session, project_name="Meta Test")

    r1 = await client.patch(
        f"/api/v1/projects/{project.id}",
        json={"summary": "  A summary  ", "current_phase": "Outline", "writing_style": "Poetic", "notes": "   "},
        headers=headers,
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert (d1["summary"], d1["current_phase"], d1["writing_style"], d1["notes"], d1["name"]) == (
        "A summary", "Outline", "Poetic", "", "Meta Test",
    )

    assert (await client.patch(f"/api/v1/projects/{project.id}", json={"name": "Rejected"}, headers=headers)).status_code == 422
    too_long = "a" * (PROJECT_STATUS_MAX_LENGTHS["summary"] + 1)
    assert (await client.patch(f"/api/v1/projects/{project.id}", json={"summary": too_long}, headers=headers)).status_code == 422


def test_notes_patch_concurrency_and_baseline_guards(db_session):
    """A stale manual draft cannot erase another writer's edit; notes baseline ignores non-notes patches."""
    from api.projects import PatchProjectRequest, patch_project
    from config.project_notes import CONFIRMED_HEADER
    from core.error_codes import ErrorCode
    from core.error_handler import APIException

    owner = make_user(db_session)
    baseline = f"{CONFIRMED_HEADER}\n旧事实"
    project = make_project(
        db_session, owner.id, name="Notes race", notes=baseline,
        summary="Original summary", current_phase="Original phase", writing_style="Original style",
    )
    req = PatchProjectRequest(
        expected_notes=baseline, notes=f"{CONFIRMED_HEADER}\n旧事实\n我的草稿",
        summary="Stale summary", current_phase="Stale phase", writing_style="Stale style",
    )

    with Session(db_session.get_bind()) as competing:
        patch_project(project.id, PatchProjectRequest(expected_notes=baseline, notes="另一端保存的约定"), current_user=competing.get(User, owner.id), session=competing)
        winner = competing.get(Project, project.id)
        winner_notes, winner_updated = winner.notes, winner.updated_at

    assert project.notes == baseline
    with pytest.raises(APIException) as exc:
        patch_project(project.id, req, current_user=owner, session=db_session)
    assert (exc.value.status_code, exc.value.error_code) == (409, ErrorCode.RESOURCE_CONFLICT)

    with Session(db_session.get_bind()) as reader:
        persisted = reader.get(Project, project.id)
        assert (persisted.notes, persisted.summary, persisted.updated_at) == (winner_notes, "Original summary", winner_updated)
    assert (project.notes, project.summary) == (winner_notes, "Original summary")

    # Notes baseline has no effect when request does not write notes
    res = patch_project(project.id, PatchProjectRequest(expected_notes="Stale", summary="New summary"), current_user=owner, session=db_session)
    assert (res.summary, res.notes) == ("New summary", winner_notes) and not hasattr(res, "expected_notes")


@pytest.mark.parametrize("expected_notes", ["", None, "  Current memory  "])
def test_notes_patch_empty_or_trimmed_baseline_rejects_nonempty_notes(db_session, expected_notes):
    from api.projects import PatchProjectRequest, patch_project
    from core.error_handler import APIException

    owner = make_user(db_session)
    project = make_project(db_session, owner.id, name="Nonempty", notes="Current memory", summary="Before")
    with pytest.raises(APIException) as exc:
        patch_project(project.id, PatchProjectRequest(expected_notes=expected_notes, notes="", summary="After"), current_user=owner, session=db_session)
    assert exc.value.status_code == 409
    db_session.refresh(project)
    assert (project.notes, project.summary) == ("Current memory", "Before")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("stored_notes", "expected_notes", "next_notes", "saved_notes"),
    [
        (None, "", "New memory", "New memory"),
        ("", None, "New memory", "New memory"),
        ("Old memory", "Old memory", "", ""),
        ("Old memory", "Old memory", None, None),
        ("  Legacy memory  ", "  Legacy memory  ", "  New memory  ", "New memory"),
    ],
)
async def test_notes_patch_matching_baseline_saves_and_rejects_stale_replay(
    client: AsyncClient, db_session, stored_notes, expected_notes, next_notes, saved_notes
):
    owner, headers = make_authed_user(db_session)
    project = make_project(db_session, owner.id, name="Matching notes", notes=stored_notes)

    r1 = await client.patch(
        f"/api/v1/projects/{project.id}",
        json={"notes": next_notes, "expected_notes": expected_notes, "summary": "  New summary  "},
        headers=headers,
    )
    assert r1.status_code == 200
    assert (r1.json()["notes"], r1.json()["summary"]) == (saved_notes, "New summary") and "expected_notes" not in r1.json()

    r2 = await client.patch(
        f"/api/v1/projects/{project.id}",
        json={"notes": "Stale", "expected_notes": expected_notes, "summary": "Stale"},
        headers=headers,
    )
    assert r2.status_code == 409 and r2.json()["error_code"] == "ERR_RESOURCE_CONFLICT"
    db_session.refresh(project)
    assert (project.notes, project.summary) == (saved_notes, "New summary")


@pytest.mark.integration
async def test_notes_patch_legacy_proposal_block_and_foreign_ownership(client: AsyncClient, db_session):
    owner, headers = make_authed_user(db_session)
    _, other_h = make_authed_user(db_session)
    author_part = "作者旧约定\n【作者确认】\n作者事实"
    legacy_block = "【AI 提议·待作者确认】\n沈度是关键配角；北境封印"
    project = make_project(db_session, owner.id, name="Legacy", notes=f"{author_part}\n\n{legacy_block}")

    assert (await client.get(f"/api/v1/projects/{project.id}", headers=headers)).json()["notes"] == author_part
    assert [r["notes"] for r in (await client.get("/api/v1/projects", headers=headers)).json() if r["id"] == project.id] == [author_part]

    # Foreign user gets 403 before any conflict check
    assert (await client.patch(f"/api/v1/projects/{project.id}", json={"notes": "Foreign", "expected_notes": ""}, headers=other_h)).status_code == 403

    r_ok = await client.patch(f"/api/v1/projects/{project.id}", json={"notes": f"{author_part}\n新增", "expected_notes": author_part}, headers=headers)
    assert r_ok.status_code == 200 and r_ok.json()["notes"] == f"{author_part}\n新增"

    # Old client carrying raw legacy block cannot write it back either
    project.notes = f"{author_part}\n\n{legacy_block}"
    db_session.add(project)
    db_session.commit()
    r_old = await client.patch(
        f"/api/v1/projects/{project.id}",
        json={"notes": f"作者改过\n\n{legacy_block}", "expected_notes": f"{author_part}\n\n{legacy_block}"},
        headers=headers,
    )
    assert r_old.status_code == 200
    db_session.refresh(project)
    assert project.notes == "作者改过"
    assert (await client.patch(f"/api/v1/projects/{project.id}", json={"notes": "过期", "expected_notes": author_part}, headers=headers)).status_code == 409


@pytest.mark.integration
async def test_project_templates_and_update_omission_schema(client: AsyncClient):
    from api.projects import UpdateProjectRequest

    resp = await client.get("/api/v1/project-templates")
    assert resp.status_code == 200 and set(resp.json().keys()) == {"novel", "short", "screenplay"}

    req = UpdateProjectRequest()
    assert req.name is None and req.project_type is None and req.model_dump(exclude_unset=True) == {}
    assert UpdateProjectRequest(description=None).model_dump(exclude_unset=True) == {"description": None}
