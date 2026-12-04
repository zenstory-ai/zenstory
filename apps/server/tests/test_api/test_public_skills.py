"""Tests for Public Skills API (categories, listing/filtering/pagination, detail, add/remove, i18n, visibility)."""

import json

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from models import PublicSkill, UserAddedSkill
from tests._factories import make_authed_user


def _seed_skill(
    db_session: Session,
    name: str = "Test Skill",
    *,
    category: str = "writing",
    source: str = "official",
    status: str = "approved",
    add_count: int = 0,
    tags: list[str] | str | None = None,
    author_id: str | None = None,
    description: str | None = None,
    instructions: str | None = None,
) -> PublicSkill:
    skill = PublicSkill(
        name=name,
        description=description if description is not None else f"Description for {name}",
        instructions=instructions if instructions is not None else f"Instructions for {name}",
        category=category,
        tags=tags if isinstance(tags, str) else json.dumps(tags or ["test"]),
        source=source,
        status=status,
        add_count=add_count,
        author_id=author_id,
    )
    db_session.add(skill)
    db_session.commit()
    db_session.refresh(skill)
    return skill


@pytest.mark.integration
async def test_public_skills_endpoints_require_auth(client: AsyncClient, db_session: Session):
    skill = _seed_skill(db_session)
    assert (await client.get("/api/v1/public-skills/categories")).status_code == 401
    assert (await client.get("/api/v1/public-skills")).status_code == 401
    assert (await client.get(f"/api/v1/public-skills/{skill.id}")).status_code == 401
    assert (await client.post(f"/api/v1/public-skills/{skill.id}/add")).status_code == 401
    assert (await client.delete(f"/api/v1/public-skills/{skill.id}/remove")).status_code == 401


@pytest.mark.integration
async def test_categories_empty_grouped_and_approved_only(client: AsyncClient, db_session: Session):
    _, headers = make_authed_user(db_session)
    assert (await client.get("/api/v1/public-skills/categories", headers=headers)).json()["categories"] == []

    _seed_skill(db_session, "W1", category="writing")
    _seed_skill(db_session, "W2", category="writing")
    _seed_skill(db_session, "Pending", category="writing", status="pending")
    _seed_skill(db_session, "Rejected", category="writing", status="rejected")
    _seed_skill(db_session, "C1", category="character")
    _seed_skill(db_session, "P1", category="plot")

    cats = (await client.get("/api/v1/public-skills/categories", headers=headers)).json()["categories"]
    assert len(cats) == 3 and cats[0] == {"name": "writing", "count": 2}
    assert {c["name"] for c in cats[1:]} == {"character", "plot"} and all(c["count"] == 1 for c in cats[1:])


@pytest.mark.integration
async def test_list_filtering_search_sorting_and_pagination(client: AsyncClient, db_session: Session):
    author, headers = make_authed_user(db_session)
    empty = (await client.get("/api/v1/public-skills", headers=headers)).json()
    assert (empty["skills"], empty["total"], empty["page"], empty["page_size"]) == ([], 0, 1, 20)

    _seed_skill(db_session, "Writing Helper", category="writing", source="official", add_count=10, description="creative writing prompts")
    _seed_skill(db_session, "CHARACTER Builder", category="character", source="community", add_count=5, author_id=author.id, description="character profiles")
    _seed_skill(db_session, "Writing Guide", category="writing", source="community", add_count=1)
    _seed_skill(db_session, "Pending Skill", status="pending", add_count=99)
    _seed_skill(db_session, "Rejected Skill", status="rejected", add_count=99)

    all_res = (await client.get("/api/v1/public-skills", headers=headers)).json()
    assert all_res["total"] == 3 and [s["name"] for s in all_res["skills"]] == ["Writing Helper", "CHARACTER Builder", "Writing Guide"]
    assert all_res["skills"][1]["author_name"] == author.username

    # Category, source, combined, case-insensitive name & description search
    assert (await client.get("/api/v1/public-skills?category=writing", headers=headers)).json()["total"] == 2
    assert (await client.get("/api/v1/public-skills?source=official", headers=headers)).json()["total"] == 1
    comb = (await client.get("/api/v1/public-skills?category=writing&source=official", headers=headers)).json()
    assert comb["total"] == 1 and comb["skills"][0]["name"] == "Writing Helper"
    assert [s["name"] for s in (await client.get("/api/v1/public-skills?search=character", headers=headers)).json()["skills"]] == ["CHARACTER Builder"]
    assert [s["name"] for s in (await client.get("/api/v1/public-skills?search=creative", headers=headers)).json()["skills"]] == ["Writing Helper"]

    # Invalid pagination params -> 422
    for qs in ("page=0", "page=-1", "page_size=0", "page_size=101"):
        assert (await client.get(f"/api/v1/public-skills?{qs}", headers=headers)).status_code == 422

    # Multi-page pagination
    for i in range(22):
        _seed_skill(db_session, f"Bulk {i:02d}")
    p1 = (await client.get("/api/v1/public-skills?page=1&page_size=10", headers=headers)).json()
    p3 = (await client.get("/api/v1/public-skills?page=3&page_size=10", headers=headers)).json()
    assert (p1["total"], len(p1["skills"]), p1["page"], len(p3["skills"]), p3["page"]) == (25, 10, 1, 5, 3)


@pytest.mark.integration
async def test_detail_fields_malformed_tags_and_404_guards(client: AsyncClient, db_session: Session):
    author, headers = make_authed_user(db_session)
    skill = _seed_skill(db_session, "Complete Skill", category="worldbuilding", tags=["world", "building"], source="community", author_id=author.id)
    pending = _seed_skill(db_session, "Pending", status="pending")
    broken = _seed_skill(db_session, "Broken Tags", tags="{invalid-json")

    assert (await client.get("/api/v1/public-skills/00000000-0000-0000-0000-000000000000", headers=headers)).status_code == 404
    assert (await client.get(f"/api/v1/public-skills/{pending.id}", headers=headers)).status_code == 404

    data = (await client.get(f"/api/v1/public-skills/{skill.id}", headers=headers)).json()
    expected = {"id", "name", "description", "instructions", "instructions_hidden", "category", "tags", "source", "author_id", "author_name", "status", "add_count", "created_at", "is_added"}
    assert expected <= set(data)
    assert (data["tags"], data["author_name"], data["instructions_hidden"], data["is_added"]) == (["world", "building"], author.username, False, False)

    # Malformed tags JSON falls back to []
    listed = (await client.get("/api/v1/public-skills", headers=headers)).json()["skills"]
    assert next(s for s in listed if s["id"] == broken.id)["tags"] == []
    assert (await client.get(f"/api/v1/public-skills/{broken.id}", headers=headers)).json()["tags"] == []


@pytest.mark.integration
async def test_add_reactivate_duplicate_and_remove_collection_flow(client: AsyncClient, db_session: Session):
    user, headers = make_authed_user(db_session)
    skill = _seed_skill(db_session, "Community Skill", source="community", add_count=1)
    inactive_skill = _seed_skill(db_session, "Inactive Link", add_count=5)
    pending = _seed_skill(db_session, "Pending", status="pending")

    inactive_link = UserAddedSkill(user_id=user.id, public_skill_id=inactive_skill.id, is_active=False)
    db_session.add(inactive_link)
    db_session.commit()
    db_session.refresh(inactive_link)

    # Inactive link is not marked is_added in list or detail
    by_id = {s["id"]: s for s in (await client.get("/api/v1/public-skills", headers=headers)).json()["skills"]}
    assert by_id[inactive_skill.id]["is_added"] is False
    assert (await client.get(f"/api/v1/public-skills/{inactive_skill.id}", headers=headers)).json()["is_added"] is False

    # Re-adding inactive link reactivates it without double-counting
    re_add = (await client.post(f"/api/v1/public-skills/{inactive_skill.id}/add", headers=headers)).json()
    assert (re_add["success"], re_add["message"], re_add["added_skill_id"]) == (True, "Skill re-enabled successfully", inactive_link.id)
    db_session.refresh(inactive_link)
    db_session.refresh(inactive_skill)
    assert inactive_link.is_active is True and inactive_skill.add_count == 5

    # Add, duplicate add, remove (clamped at 0), remove missing, add invalid/pending
    add1 = (await client.post(f"/api/v1/public-skills/{skill.id}/add", headers=headers)).json()
    assert add1["success"] is True and add1["added_skill_id"]
    db_session.refresh(skill)
    assert skill.add_count == 2
    assert (await client.get(f"/api/v1/public-skills/{skill.id}", headers=headers)).json()["is_added"] is True

    add2 = (await client.post(f"/api/v1/public-skills/{skill.id}/add", headers=headers)).json()
    assert add2["success"] is False and add2["message"] == "Skill already added"
    db_session.refresh(skill)
    assert skill.add_count == 2

    rem = (await client.delete(f"/api/v1/public-skills/{skill.id}/remove", headers=headers)).json()
    assert rem["success"] is True
    assert db_session.exec(select(UserAddedSkill).where(UserAddedSkill.user_id == user.id, UserAddedSkill.public_skill_id == skill.id)).first() is None
    db_session.refresh(skill)
    assert skill.add_count == 1

    # Remove clamp at zero & 404 when not in collection / not found / pending
    skill.add_count = 0
    db_session.add_all([skill, UserAddedSkill(user_id=user.id, public_skill_id=skill.id)])
    db_session.commit()
    assert (await client.delete(f"/api/v1/public-skills/{skill.id}/remove", headers=headers)).status_code == 200
    db_session.refresh(skill)
    assert skill.add_count == 0
    assert (await client.delete(f"/api/v1/public-skills/{skill.id}/remove", headers=headers)).status_code == 404
    assert (await client.post("/api/v1/public-skills/00000000-0000-0000-0000-000000000000/add", headers=headers)).status_code == 404
    assert (await client.post(f"/api/v1/public-skills/{pending.id}/add", headers=headers)).status_code == 404


@pytest.mark.integration
async def test_instruction_preview_official_hiding_and_english_translation(client: AsyncClient, db_session: Session):
    from api.public_skills import LIST_INSTRUCTIONS_PREVIEW_CHARS

    _, headers = make_authed_user(db_session)
    long_text = "长" * (LIST_INSTRUCTIONS_PREVIEW_CHARS + 100)
    long_comm = _seed_skill(db_session, "Long Skill", source="community", instructions=long_text)
    short_comm = _seed_skill(db_session, "我的短剧节奏表", source="community")
    official = _seed_skill(db_session, "钩子设计", source="official", tags=["悬念"])

    listed = await client.get("/api/v1/public-skills", headers=headers)
    by_id = {s["id"]: s for s in listed.json()["skills"]}
    assert by_id[long_comm.id]["instructions"] == "长" * LIST_INSTRUCTIONS_PREVIEW_CHARS and by_id[long_comm.id]["instructions_truncated"] is True
    assert by_id[short_comm.id]["instructions_truncated"] is False
    detail_long = (await client.get(f"/api/v1/public-skills/{long_comm.id}", headers=headers)).json()
    assert detail_long["instructions"] == long_text and detail_long["instructions_truncated"] is False

    # Official skill hides instructions in both list and detail
    detail_off = await client.get(f"/api/v1/public-skills/{official.id}", headers=headers)
    for item in (by_id[official.id], detail_off.json()):
        assert (item["instructions"], item["instructions_hidden"], item["instructions_truncated"], item["tags"]) == ("", True, False, ["悬念"])
    assert "Instructions for 钩子设计" not in listed.text + detail_off.text

    # English readers see translated official skill names/descriptions & can search in English
    en_headers = {**headers, "Accept-Language": "en-US,en;q=0.9"}
    en_by_id = {s["id"]: s for s in (await client.get("/api/v1/public-skills", headers=en_headers)).json()["skills"]}
    assert en_by_id[official.id]["name"] == "Design Hooks" and "chapter ends" in en_by_id[official.id]["description"]
    assert "我的短剧节奏表" in {s["name"] for s in en_by_id.values()}
    assert [s["id"] for s in (await client.get("/api/v1/public-skills?search=hooks", headers=en_headers)).json()["skills"]] == [official.id]
    assert (await client.get(f"/api/v1/public-skills/{official.id}", headers={**headers, "Accept-Language": "zh-CN"})).json()["name"] == "钩子设计"
