"""Tests for Skills API (list, CRUD, my-skills, share/atomic rollback, batch-update, official hiding)."""

import json

import pytest
from httpx import AsyncClient

from models import PublicSkill, SkillResource, UserAddedSkill, UserSkill
from tests._factories import make_authed_user


def _seed_user_skill(db_session, user_id: str, name: str = "Skill", **extra) -> UserSkill:
    defaults = {
        "description": f"Desc for {name}",
        "triggers": json.dumps(["trigger"]),
        "instructions": f"Instructions for {name}",
        "is_active": True,
        "is_shared": False,
    }
    defaults.update(extra)
    skill = UserSkill(user_id=user_id, name=name, **defaults)
    db_session.add(skill)
    db_session.commit()
    db_session.refresh(skill)
    return skill


def _seed_public_skill(db_session, name: str = "Public Skill", **extra) -> PublicSkill:
    defaults = {
        "description": f"Desc for {name}",
        "instructions": f"Instructions for {name}",
        "category": "writing",
        "tags": json.dumps(["public"]),
        "source": "official",
        "status": "approved",
        "add_count": 0,
    }
    defaults.update(extra)
    skill = PublicSkill(name=name, **defaults)
    db_session.add(skill)
    db_session.commit()
    db_session.refresh(skill)
    return skill


@pytest.mark.integration
async def test_skills_endpoints_require_auth(client: AsyncClient):
    missing_id = "00000000-0000-0000-0000-000000000000"
    assert (await client.get("/api/v1/skills")).status_code == 401
    assert (await client.get("/api/v1/skills/my-skills")).status_code == 401
    assert (await client.post("/api/v1/skills", json={"name": "NoAuth", "triggers": ["t"], "instructions": "i"})).status_code == 401
    assert (await client.delete(f"/api/v1/skills/{missing_id}")).status_code == 401
    assert (await client.post(f"/api/v1/skills/{missing_id}/share", json={"category": "writing"})).status_code == 401
    assert (await client.post("/api/v1/skills/batch-update", json={"skill_ids": [], "action": "enable"})).status_code == 401


@pytest.mark.integration
async def test_list_my_skills_search_and_malformed_json_fallback(client: AsyncClient, db_session):
    user, headers = make_authed_user(db_session)
    assert (await client.get("/api/v1/skills", headers=headers)).json() == {"skills": [], "total": 0}
    empty_mine = (await client.get("/api/v1/skills/my-skills", headers=headers)).json()
    assert (empty_mine["user_skills"], empty_mine["added_skills"], empty_mine["total"]) == ([], [], 0)
    assert (await client.get("/api/v1/skills/stats/00000000-0000-0000-0000-000000000000", headers=headers)).status_code == 404

    _seed_user_skill(db_session, user.id, "Plot Helper", triggers=json.dumps(["plot", "storyline"]))
    _seed_user_skill(db_session, user.id, "Broken User Skill", triggers="{invalid-json")
    pub_active = _seed_public_skill(db_session, "Writing Style Guide", category="style", tags=json.dumps(["style"]))
    pub_broken = _seed_public_skill(db_session, "Broken Public Skill", tags="{invalid-json")
    pub_inactive = _seed_public_skill(db_session, "Inactive Public Skill")
    db_session.add_all([
        UserAddedSkill(user_id=user.id, public_skill_id=pub_active.id, is_active=True),
        UserAddedSkill(user_id=user.id, public_skill_id=pub_broken.id, is_active=True),
        UserAddedSkill(user_id=user.id, public_skill_id=pub_inactive.id, is_active=False),
    ])
    db_session.commit()

    listed = (await client.get("/api/v1/skills", headers=headers)).json()
    by_name = {s["name"]: s for s in listed["skills"]}
    assert listed["total"] == 4
    assert by_name["Writing Style Guide"]["source"] == "added"
    assert by_name["Broken User Skill"]["triggers"] == [] and by_name["Broken Public Skill"]["triggers"] == []
    assert "Inactive Public Skill" not in by_name

    # Search filter on both /skills and /skills/my-skills
    assert [s["name"] for s in (await client.get("/api/v1/skills?search=plot", headers=headers)).json()["skills"]] == ["Plot Helper"]
    mine = (await client.get("/api/v1/skills/my-skills", headers=headers)).json()
    assert mine["total"] == 4 and len(mine["user_skills"]) == 2 and len(mine["added_skills"]) == 2
    mine_search = (await client.get("/api/v1/skills/my-skills?search=plot", headers=headers)).json()
    assert mine_search["total"] == 1 and mine_search["user_skills"][0]["name"] == "Plot Helper"


@pytest.mark.integration
async def test_create_update_delete_and_ownership_guards(client: AsyncClient, db_session):
    _, headers = make_authed_user(db_session)
    _, other_h = make_authed_user(db_session)

    created = (
        await client.post(
            "/api/v1/skills",
            json={"name": "World Builder", "description": "Worlds", "triggers": ["world", "setting"], "instructions": "Details."},
            headers=headers,
        )
    ).json()
    sid = created["id"]
    assert (created["name"], created["triggers"], created["source"], created["is_active"]) == ("World Builder", ["world", "setting"], "user", True)

    # Full update, partial update, toggle active
    u1 = (await client.put(f"/api/v1/skills/{sid}", json={"name": "New Name", "description": "New desc", "triggers": ["new"], "instructions": "New ins"}, headers=headers)).json()
    assert (u1["name"], u1["description"], u1["triggers"], u1["instructions"]) == ("New Name", "New desc", ["new"], "New ins")
    u2 = (await client.put(f"/api/v1/skills/{sid}", json={"name": "Partial Name"}, headers=headers)).json()
    assert (u2["name"], u2["description"]) == ("Partial Name", "New desc")
    u3 = (await client.put(f"/api/v1/skills/{sid}", json={"is_active": False}, headers=headers)).json()
    assert u3["is_active"] is False

    # Not found & foreign user guards
    missing = "00000000-0000-0000-0000-000000000000"
    assert (await client.put(f"/api/v1/skills/{missing}", json={"name": "X"}, headers=headers)).status_code == 404
    assert (await client.put(f"/api/v1/skills/{sid}", json={"name": "Hack"}, headers=other_h)).status_code == 404
    assert (await client.delete(f"/api/v1/skills/{missing}", headers=headers)).status_code == 404
    assert (await client.delete(f"/api/v1/skills/{sid}", headers=other_h)).status_code == 404
    assert db_session.get(UserSkill, sid) is not None

    # Owner delete succeeds
    assert (await client.delete(f"/api/v1/skills/{sid}", headers=headers)).json()["success"] is True
    assert db_session.get(UserSkill, sid) is None


@pytest.mark.integration
async def test_share_skill_triggers_preservation_duplicate_and_rejected_reshare(client: AsyncClient, db_session):
    author, author_h = make_authed_user(db_session)
    _, reader_h = make_authed_user(db_session)
    skill = _seed_user_skill(db_session, author.id, "Shareable Trigger Skill", triggers=json.dumps(["/share-trigger", "共享触发"]))

    assert (await client.post("/api/v1/skills/00000000-0000-0000-0000-000000000000/share", json={"category": "writing"}, headers=author_h)).status_code == 404

    s1 = (await client.post(f"/api/v1/skills/{skill.id}/share", json={"category": "writing"}, headers=author_h)).json()
    assert (s1["success"], s1["message"]) == (True, "Skill submitted for review")
    pub_id = s1["public_skill_id"]
    db_session.refresh(skill)
    assert skill.is_shared is True and skill.shared_skill_id == pub_id

    # Duplicate share refused while pending
    s_dup = (await client.post(f"/api/v1/skills/{skill.id}/share", json={"category": "writing"}, headers=author_h)).json()
    assert (s_dup["success"], s_dup["message"]) == (False, "Skill already shared")

    # Approve and verify reader inherits triggers
    pub = db_session.get(PublicSkill, pub_id)
    assert pub is not None and json.loads(pub.tags) == ["/share-trigger", "共享触发"]
    pub.status = "approved"
    db_session.add(pub)
    db_session.commit()
    assert (await client.post(f"/api/v1/public-skills/{pub_id}/add", headers=reader_h)).status_code == 200
    listed = (await client.get("/api/v1/skills?search=Shareable", headers=reader_h)).json()["skills"][0]
    assert (listed["source"], listed["triggers"]) == ("added", ["/share-trigger", "共享触发"])

    # Rejected shared skill can be resubmitted
    pub.status = "rejected"
    db_session.add(pub)
    db_session.commit()
    s2 = (await client.post(f"/api/v1/skills/{skill.id}/share", json={"category": "writing"}, headers=author_h)).json()
    assert s2["success"] is True and s2["public_skill_id"] != pub_id
    db_session.refresh(skill)
    assert skill.shared_skill_id == s2["public_skill_id"]


@pytest.mark.integration
async def test_share_skill_rolls_back_public_copy_when_user_link_staging_fails(client: AsyncClient, db_session, monkeypatch):
    user, headers = make_authed_user(db_session)
    skill = _seed_user_skill(db_session, user.id, "Atomic share", triggers="[]")
    db_session.add(SkillResource(user_skill_id=skill.id, path="references/atomic.md", content="atomic", size=6))
    db_session.commit()

    session_type = type(db_session)
    original_add = session_type.add

    def fail_when_link_is_staged(session, instance, *args, **kwargs):
        if isinstance(instance, UserSkill) and instance.id == skill.id and instance.is_shared:
            raise RuntimeError("injected user-skill link failure")
        return original_add(session, instance, *args, **kwargs)

    monkeypatch.setattr(session_type, "add", fail_when_link_is_staged)
    assert (await client.post(f"/api/v1/skills/{skill.id}/share", json={"category": "writing"}, headers=headers)).status_code == 500

    db_session.rollback()
    assert db_session.query(PublicSkill).filter(PublicSkill.author_id == user.id).count() == 0
    assert db_session.query(SkillResource).filter(SkillResource.public_skill_id.is_not(None)).count() == 0
    db_session.refresh(skill)
    assert skill.is_shared is False and skill.shared_skill_id is None

    monkeypatch.undo()
    retry = await client.post(f"/api/v1/skills/{skill.id}/share", json={"category": "writing"}, headers=headers)
    assert retry.status_code == 200
    pub_id = retry.json()["public_skill_id"]
    assert db_session.query(PublicSkill).filter(PublicSkill.author_id == user.id).count() == 1
    assert db_session.query(SkillResource).filter(SkillResource.public_skill_id == pub_id).count() == 1


@pytest.mark.integration
async def test_batch_update_enable_disable_delete_added_and_validation(client: AsyncClient, db_session):
    user, headers = make_authed_user(db_session)
    s1 = _seed_user_skill(db_session, user.id, "S1", is_active=False)
    s2 = _seed_user_skill(db_session, user.id, "S2", is_active=False)
    pub = _seed_public_skill(db_session, "Popular", source="community", add_count=1)
    added = UserAddedSkill(user_id=user.id, public_skill_id=pub.id, is_active=True)
    db_session.add(added)
    db_session.commit()
    db_session.refresh(added)

    empty_batch = (await client.post("/api/v1/skills/batch-update", json={"skill_ids": [], "action": "enable"}, headers=headers)).json()
    assert (empty_batch["success"], empty_batch["updated_count"]) == (True, 0)
    assert (await client.post("/api/v1/skills/batch-update", json={"skill_ids": ["x"], "action": "invalid"}, headers=headers)).status_code == 400

    # Enable, disable (including added public skill), delete (and decrement add_count)
    assert (await client.post("/api/v1/skills/batch-update", json={"skill_ids": [s1.id, s2.id], "action": "enable"}, headers=headers)).json()["updated_count"] == 2
    db_session.refresh(s1)
    db_session.refresh(s2)
    assert s1.is_active is True and s2.is_active is True

    assert (await client.post("/api/v1/skills/batch-update", json={"skill_ids": [s1.id, s2.id, added.id], "action": "disable"}, headers=headers)).json()["updated_count"] == 3
    db_session.refresh(s1)
    db_session.refresh(added)
    assert s1.is_active is False and added.is_active is False

    assert (await client.post("/api/v1/skills/batch-update", json={"skill_ids": [s1.id, s2.id, added.id], "action": "delete"}, headers=headers)).json()["updated_count"] == 3
    assert db_session.get(UserSkill, s1.id) is None and db_session.get(UserAddedSkill, added.id) is None
    db_session.refresh(pub)
    assert pub.add_count == 0


@pytest.mark.integration
async def test_own_skills_stay_visible_while_official_ones_are_hidden(client: AsyncClient, db_session):
    """自建技能与社区投稿照常返回全文、可以编辑；已添加的官方技能只返回名称和描述。"""
    user, headers = make_authed_user(db_session)
    own_id = (
        await client.post(
            "/api/v1/skills",
            json={"name": "我的悬念法", "description": "自己写的", "triggers": ["悬念"], "instructions": "我写的全文"},
            headers=headers,
        )
    ).json()["id"]
    edited = (await client.put(f"/api/v1/skills/{own_id}", json={"instructions": "改过的全文"}, headers=headers)).json()
    assert (edited["instructions"], edited["instructions_hidden"]) == ("改过的全文", False)

    official = _seed_public_skill(db_session, "官方节奏", description="控制节奏", instructions="官方全文", category="plot", tags=json.dumps(["节奏"]), source="official")
    community = _seed_public_skill(db_session, "社区对白", description="对白打磨", instructions="社区全文", category="writing", tags=json.dumps(["对白"]), source="community")
    db_session.add_all([
        UserAddedSkill(user_id=user.id, public_skill_id=official.id, is_active=True),
        UserAddedSkill(user_id=user.id, public_skill_id=community.id, is_active=True),
    ])
    db_session.commit()

    listed = await client.get("/api/v1/skills", headers=headers)
    mine = await client.get("/api/v1/skills/my-skills", headers=headers)
    assert "官方全文" not in listed.text + mine.text

    by_name = {i["name"]: i for i in listed.json()["skills"]}
    assert (by_name["我的悬念法"]["instructions"], by_name["我的悬念法"]["instructions_hidden"]) == ("改过的全文", False)
    assert (by_name["社区对白"]["instructions"], by_name["社区对白"]["instructions_hidden"]) == ("社区全文", False)
    assert (by_name["官方节奏"]["instructions"], by_name["官方节奏"]["instructions_hidden"], by_name["官方节奏"]["triggers"]) == ("", True, ["节奏"])

    added = {i["name"]: i for i in mine.json()["added_skills"]}
    assert (added["社区对白"]["instructions"], added["社区对白"]["instructions_hidden"]) == ("社区全文", False)
    assert (added["官方节奏"]["instructions"], added["官方节奏"]["instructions_hidden"], added["官方节奏"]["category"]) == ("", True, "plot")


@pytest.mark.integration
async def test_skills_list_and_my_skills_include_instructions_false_defers_blobs(
    client: AsyncClient, db_session
):
    from sqlalchemy import event

    user, headers = make_authed_user(db_session)
    large_user_inst = "用户自建技能长指令正文。" * 1_000
    large_community_inst = "社区分享技能长指令正文。" * 1_000
    large_official_inst = "官方机密技能长指令正文。" * 1_000

    _seed_user_skill(db_session, user.id, "长指令自建", instructions=large_user_inst)
    community = _seed_public_skill(
        db_session, "长指令社区", instructions=large_community_inst, source="community"
    )
    official = _seed_public_skill(
        db_session, "长指令官方", instructions=large_official_inst, source="official"
    )
    db_session.add_all([
        UserAddedSkill(user_id=user.id, public_skill_id=community.id, is_active=True),
        UserAddedSkill(user_id=user.id, public_skill_id=official.id, is_active=True),
    ])
    db_session.commit()

    full_list = await client.get("/api/v1/skills", headers=headers)
    full_mine = await client.get("/api/v1/skills/my-skills", headers=headers)
    assert full_list.status_code == 200 and full_mine.status_code == 200

    statements: list[str] = []
    engine = db_session.get_bind()

    def _on_exec(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _on_exec)
    try:
        slim_list = await client.get("/api/v1/skills?include_instructions=false", headers=headers)
        slim_mine = await client.get("/api/v1/skills/my-skills?include_instructions=false", headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", _on_exec)

    assert slim_list.status_code == 200 and slim_mine.status_code == 200
    assert len(slim_list.content) < len(full_list.content) // 20
    assert len(slim_mine.content) < len(full_mine.content) // 20

    # Verify instructions column was never selected from user_skill or public_skill.
    select_instructions = [
        sql
        for sql in statements
        if sql.lstrip().upper().startswith("SELECT")
        and "INSTRUCTIONS" in sql.split("FROM", 1)[0].upper()
    ]
    assert select_instructions == []

    by_name = {item["name"]: item for item in slim_list.json()["skills"]}
    assert (by_name["长指令自建"]["instructions"], by_name["长指令自建"]["instructions_hidden"]) == ("", False)
    assert (by_name["长指令社区"]["instructions"], by_name["长指令社区"]["instructions_hidden"]) == ("", False)
    assert (by_name["长指令官方"]["instructions"], by_name["长指令官方"]["instructions_hidden"]) == ("", True)

    mine_data = slim_mine.json()
    assert mine_data["user_skills"][0]["instructions"] == ""
    assert mine_data["user_skills"][0]["instructions_hidden"] is False
    added_by_name = {item["name"]: item for item in mine_data["added_skills"]}
    assert (added_by_name["长指令社区"]["instructions"], added_by_name["长指令社区"]["instructions_hidden"]) == ("", False)
    assert (added_by_name["长指令官方"]["instructions"], added_by_name["长指令官方"]["instructions_hidden"]) == ("", True)


@pytest.mark.integration
async def test_get_single_skill_returns_instructions_with_auth_and_official_hiding(
    client: AsyncClient, db_session
):
    user, headers = make_authed_user(db_session)
    _, other_headers = make_authed_user(db_session)

    own = _seed_user_skill(
        db_session,
        user.id,
        "我的单条技能",
        instructions="完整自建指令内容",
        triggers=json.dumps(["/mine"]),
    )
    db_session.add(SkillResource(user_skill_id=own.id, path="references/r.md", content="ref", size=3))
    community = _seed_public_skill(
        db_session,
        "社区单条技能",
        instructions="完整社区指令内容",
        source="community",
        tags=json.dumps(["/comm"]),
    )
    official = _seed_public_skill(
        db_session,
        "官方单条技能",
        instructions="绝不能泄露的官方正文",
        source="official",
        tags=json.dumps(["/off"]),
    )
    opted_out_official = _seed_public_skill(
        db_session,
        "已停用官方技能",
        instructions="停用官方正文",
        source="official",
    )
    added_comm = UserAddedSkill(user_id=user.id, public_skill_id=community.id, is_active=True)
    added_opt_out = UserAddedSkill(user_id=user.id, public_skill_id=opted_out_official.id, is_active=False)
    db_session.add_all([added_comm, added_opt_out])
    db_session.commit()
    db_session.refresh(added_comm)

    # Requires auth.
    assert (await client.get(f"/api/v1/skills/{own.id}")).status_code == 401

    # Owner gets full user skill details.
    own_resp = await client.get(f"/api/v1/skills/{own.id}", headers=headers)
    assert own_resp.status_code == 200
    own_data = own_resp.json()
    assert own_data["id"] == own.id
    assert own_data["instructions"] == "完整自建指令内容"
    assert own_data["instructions_hidden"] is False
    assert own_data["resource_count"] == 1
    assert own_data["triggers"] == ["/mine"]

    # Foreign user gets 404 (no existence leak).
    assert (await client.get(f"/api/v1/skills/{own.id}", headers=other_headers)).status_code == 404

    # Added community skill returns visible instructions.
    comm_resp = await client.get(f"/api/v1/skills/{added_comm.id}", headers=headers)
    assert comm_resp.status_code == 200
    comm_data = comm_resp.json()
    assert comm_data["instructions"] == "完整社区指令内容"
    assert comm_data["instructions_hidden"] is False
    assert comm_data["source"] == "added"

    # Official skill hides instructions even on single-skill detail endpoint.
    off_resp = await client.get(f"/api/v1/skills/{official.id}", headers=headers)
    assert off_resp.status_code == 200
    assert "绝不能泄露的官方正文" not in off_resp.text
    assert off_resp.json()["instructions"] == ""
    assert off_resp.json()["instructions_hidden"] is True

    # Opted-out official skill by PublicSkill.id and missing ID return 404.
    assert (await client.get(f"/api/v1/skills/{opted_out_official.id}", headers=headers)).status_code == 404
    assert (await client.get("/api/v1/skills/00000000-0000-0000-0000-000000000000", headers=headers)).status_code == 404

    # Static /my-skills route is not shadowed by /{skill_id}.
    assert (await client.get("/api/v1/skills/my-skills", headers=headers)).status_code == 200
