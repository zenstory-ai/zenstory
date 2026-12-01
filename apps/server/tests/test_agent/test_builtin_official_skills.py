"""Regression tests for Option A: built-in default-enabled official skills with opt-out persistence."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from agent.skills.active_skills import (
    find_active_skill,
    load_active_skills,
    resolve_selected_skills,
)
from agent.skills.replay import index_active_skills, rehydrate_skill_tool_result
from agent.tools import mcp_tools
from agent.tools.tool_context import AgentRequestContext
from models import Project, PublicSkill, SkillResource, User, UserAddedSkill, UserSkill
from services.core.auth_service import hash_password


def _payload(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


async def _create_and_login(
    client: AsyncClient,
    db_session: Session,
    *,
    username: str,
    email: str,
) -> tuple[User, dict[str, str]]:
    user = User(
        username=username,
        email=email,
        hashed_password=hash_password("testpassword123"),
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    resp = await client.post(
        "/api/auth/login",
        data={"username": username, "password": "testpassword123"},
    )
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return user, {"Authorization": f"Bearer {token}"}


@pytest.mark.integration
def test_load_active_skills_includes_approved_official_skills_by_default_in_deterministic_order(
    db_session: Session,
):
    user = User(
        username="builtin_order_user",
        email="builtin_order_user@example.com",
        hashed_password=hash_password("pw123456"),
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    # Tier 1: custom UserSkill (inserted out of chronological order)
    user_later = UserSkill(
        user_id=user.id,
        name="自建-后",
        description="d",
        instructions="i",
        created_at=datetime(2026, 2, 2),
    )
    user_earlier = UserSkill(
        user_id=user.id,
        name="自建-先",
        description="d",
        instructions="i",
        created_at=datetime(2026, 2, 1),
    )

    # Tier 2: added community PublicSkill (ordered by UserAddedSkill.added_at, id)
    comm_a = PublicSkill(
        id="comm-a",
        name="社区-先加",
        description="d",
        instructions="i",
        source="community",
        status="approved",
        created_at=datetime(2026, 3, 2),
    )
    comm_b = PublicSkill(
        id="comm-b",
        name="社区-后加",
        description="d",
        instructions="i",
        source="community",
        status="approved",
        created_at=datetime(2026, 3, 1),
    )
    comm_unadded = PublicSkill(
        id="comm-unadded",
        name="社区-未加",
        description="d",
        instructions="i",
        source="community",
        status="approved",
    )

    # Tier 3: approved official PublicSkill (ordered by PublicSkill.created_at, id)
    off_later = PublicSkill(
        id="off-review",
        name="章节审稿",
        description="只读审稿",
        instructions="审稿正文",
        tags=json.dumps(["审稿"]),
        source="official",
        status="approved",
        created_at=datetime(2026, 11, 29),
    )
    off_earlier = PublicSkill(
        id="off-continue",
        name="续写正文",
        description="长篇续写",
        instructions="续写正文指令",
        tags=json.dumps(["续写"]),
        source="official",
        status="approved",
        created_at=datetime(2026, 10, 21),
    )
    off_opted_out = PublicSkill(
        id="off-opted-out",
        name="短剧剧本正文生成",
        description="短剧剧本",
        instructions="短剧正文",
        source="official",
        status="approved",
        created_at=datetime(2026, 10, 22),
    )
    off_pending = PublicSkill(
        id="off-pending",
        name="未发布官方",
        description="d",
        instructions="i",
        source="official",
        status="pending",
    )
    off_unpublished = PublicSkill(
        id="off-unpub",
        name="已下架官方",
        description="d",
        instructions="i",
        source="official",
        status="unpublished",
    )

    db_session.add_all([
        user_later,
        user_earlier,
        comm_a,
        comm_b,
        comm_unadded,
        off_later,
        off_earlier,
        off_opted_out,
        off_pending,
        off_unpublished,
    ])
    db_session.commit()

    # Community links (comm_b added later than comm_a)
    db_session.add(UserAddedSkill(user_id=user.id, public_skill_id=comm_b.id, added_at=datetime(2026, 4, 2)))
    db_session.add(UserAddedSkill(user_id=user.id, public_skill_id=comm_a.id, added_at=datetime(2026, 4, 1)))
    # Legacy custom-renamed link on off_earlier (should keep custom_name + added_id, ordered by PublicSkill.created_at)
    legacy_official_link = UserAddedSkill(
        user_id=user.id,
        public_skill_id=off_earlier.id,
        custom_name="我的续写助手",
        is_active=True,
        added_at=datetime(2026, 12, 1),
    )
    db_session.add(legacy_official_link)
    # Opt-out row on off_opted_out
    db_session.add(UserAddedSkill(user_id=user.id, public_skill_id=off_opted_out.id, is_active=False))
    db_session.commit()
    db_session.refresh(legacy_official_link)

    active = load_active_skills(db_session, user.id)
    assert [s.name for s in active] == [
        "自建-先",
        "自建-后",
        "社区-先加",
        "社区-后加",
        "我的续写助手",
        "章节审稿",
    ]

    by_id = {s.id: s for s in active}
    # Virtual built-in official skill (no UserAddedSkill row)
    review = by_id[off_later.id]
    assert review.added_id is None
    assert review.source == "added"
    assert review.public_source == "official"
    assert review.is_official is True
    assert review.has_custom_name is False
    assert review.triggers == ("审稿",)

    # Legacy linked official skill preserves added_id and custom_name
    cont = by_id[off_earlier.id]
    assert cont.added_id == legacy_official_link.id
    assert cont.has_custom_name is True


@pytest.mark.integration
async def test_virtual_official_skill_works_with_load_skill_read_resource_select_and_replay(
    db_session: Session,
):
    user = User(
        username="virtual_tools_user",
        email="virtual_tools_user@example.com",
        hashed_password=hash_password("pw123456"),
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    project = Project(name="长篇测试", owner_id=user.id, project_type="novel")
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)

    official = PublicSkill(
        name="章节审稿",
        description="只读挑毛病",
        instructions="逐段检查 OOC 与时间线连贯性。",
        tags=json.dumps(["审稿", "挑毛病"]),
        source="official",
        status="approved",
    )
    db_session.add(official)
    db_session.commit()
    db_session.refresh(official)
    db_session.add(
        SkillResource(
            public_skill_id=official.id,
            path="references/题材-都市脑洞.md",
            content="都市脑洞审稿核对清单。",
            size=len("都市脑洞审稿核对清单。".encode()),
        )
    )
    db_session.commit()

    # Zero UserAddedSkill rows exist for this user!
    assert db_session.exec(select(UserAddedSkill).where(UserAddedSkill.user_id == user.id)).all() == []

    # find_active_skill & resolve_selected_skills resolve virtual official skill by PublicSkill.id / ZH / EN name.
    active = load_active_skills(db_session, user.id)
    assert find_active_skill(active, official.id) is not None
    assert find_active_skill(active, "章节审稿") is not None
    assert find_active_skill(active, "Chapter Continuity Review") is not None
    selected = resolve_selected_skills(db_session, user.id, [official.id])
    assert [s.id for s in selected] == [official.id]

    ctx = AgentRequestContext(
        session=db_session,
        user_id=user.id,
        project_id=project.id,
        session_id="sess-virtual-official",
    )
    loaded = _payload(await mcp_tools.load_skill({"name": "章节审稿"}, request_context=ctx))
    assert loaded["status"] == "success"
    assert loaded["data"]["skill_id"] == official.id
    assert loaded["data"]["instructions"] == "逐段检查 OOC 与时间线连贯性。"
    assert loaded["data"]["resources"][0]["path"] == "references/题材-都市脑洞.md"

    res = _payload(
        await mcp_tools.read_skill_resource(
            {"name": official.id, "path": "references/题材-都市脑洞.md"},
            request_context=ctx,
        )
    )
    assert res["status"] == "success"
    assert res["data"]["content"] == "都市脑洞审稿核对清单。"

    # Cold replay rehydrates virtual official skill when active, and refuses after opt-out.
    rehydrated = rehydrate_skill_tool_result(
        index_active_skills(active),
        db_session,
        "load_skill",
        {"skill_id": official.id, "skill_name": "章节审稿"},
    )
    assert rehydrated is not None
    assert rehydrated["instructions"] == "逐段检查 OOC 与时间线连贯性。"

    db_session.add(UserAddedSkill(user_id=user.id, public_skill_id=official.id, is_active=False))
    db_session.commit()
    opted_out_active = index_active_skills(load_active_skills(db_session, user.id))
    assert (
        rehydrate_skill_tool_result(
            opted_out_active,
            db_session,
            "load_skill",
            {"skill_id": official.id, "skill_name": "章节审稿"},
        )
        is None
    )


@pytest.mark.integration
async def test_official_skill_default_visibility_opt_out_reenable_and_add_count_invariants(
    client: AsyncClient,
    db_session: Session,
):
    user, headers = await _create_and_login(
        client, db_session, username="optout_author", email="optout_author@example.com"
    )
    official = PublicSkill(
        name="章节审稿",
        description="只读审稿",
        instructions="绝密官方正文",
        category="style",
        tags=json.dumps(["审稿"]),
        source="official",
        status="approved",
        add_count=3,
    )
    db_session.add(official)
    db_session.commit()
    db_session.refresh(official)
    db_session.add(
        SkillResource(
            public_skill_id=official.id,
            path="references/a.md",
            content="绝密资源",
            size=12,
        )
    )
    db_session.commit()

    # 1. Default visibility with 0 UserAddedSkill rows across all APIs (+ English localization + hidden instructions).
    en_headers = {**headers, "Accept-Language": "en"}
    skills_resp = await client.get("/api/v1/skills", headers=en_headers)
    assert skills_resp.status_code == 200
    assert skills_resp.json()["total"] == 1
    item = skills_resp.json()["skills"][0]
    assert item["id"] == official.id
    assert item["name"] == "Chapter Continuity Review"
    assert item["instructions"] == ""
    assert item["instructions_hidden"] is True
    assert item["resource_count"] == 1
    assert "绝密官方正文" not in skills_resp.text

    # English search on /api/v1/skills finds default official skill.
    en_search = await client.get("/api/v1/skills?search=Continuity", headers=en_headers)
    assert en_search.status_code == 200
    assert en_search.json()["total"] == 1

    my_resp = await client.get("/api/v1/skills/my-skills", headers=headers)
    assert my_resp.status_code == 200
    assert len(my_resp.json()["added_skills"]) == 1
    assert my_resp.json()["added_skills"][0]["id"] == official.id
    assert my_resp.json()["added_skills"][0]["public_skill_id"] == official.id

    pub_list = await client.get("/api/v1/public-skills", headers=headers)
    assert pub_list.status_code == 200
    assert pub_list.json()["skills"][0]["is_added"] is True
    pub_detail = await client.get(f"/api/v1/public-skills/{official.id}", headers=headers)
    assert pub_detail.status_code == 200
    assert pub_detail.json()["is_added"] is True

    # Virtual official skill export & resources still enforce 403 and leak nothing.
    for path in (
        f"/api/v1/skills/{official.id}/export",
        f"/api/v1/skills/{official.id}/resources",
        f"/api/v1/skills/{official.id}/resources/content?path=references/a.md",
    ):
        resp = await client.get(path, headers=headers)
        assert resp.status_code == 403
        assert "绝密" not in resp.text

    # 2. Calling POST /public-skills/{id}/add on already-active built-in official skill is a no-op (no row, no add_count bump).
    add_noop = await client.post(f"/api/v1/public-skills/{official.id}/add", headers=headers)
    assert add_noop.status_code == 200
    assert add_noop.json()["success"] is False
    assert add_noop.json()["message"] == "Skill already added"
    assert db_session.exec(select(UserAddedSkill).where(UserAddedSkill.user_id == user.id)).all() == []
    db_session.refresh(official)
    assert official.add_count == 3

    # 3. DELETE /public-skills/{id}/remove upserts UserAddedSkill(is_active=False) instead of deleting,
    #    keeping opt-out durable and leaving add_count untouched.
    rm_resp = await client.delete(f"/api/v1/public-skills/{official.id}/remove", headers=headers)
    assert rm_resp.status_code == 200
    assert rm_resp.json()["success"] is True

    opt_out_row = db_session.exec(
        select(UserAddedSkill).where(
            UserAddedSkill.user_id == user.id,
            UserAddedSkill.public_skill_id == official.id,
        )
    ).one()
    assert opt_out_row.is_active is False
    db_session.refresh(official)
    assert official.add_count == 3

    # Opt-out persists across all read endpoints and load_active_skills.
    assert (await client.get("/api/v1/skills", headers=headers)).json()["total"] == 0
    assert (await client.get("/api/v1/skills/my-skills", headers=headers)).json()["added_skills"] == []
    assert (await client.get("/api/v1/public-skills", headers=headers)).json()["skills"][0]["is_added"] is False
    assert (await client.get(f"/api/v1/public-skills/{official.id}", headers=headers)).json()["is_added"] is False
    assert load_active_skills(db_session, user.id) == []

    # Second remove returns 404 (already opted out).
    rm_again = await client.delete(f"/api/v1/public-skills/{official.id}/remove", headers=headers)
    assert rm_again.status_code == 404

    # 4. Re-adding flips is_active=True without inflating add_count.
    re_add = await client.post(f"/api/v1/public-skills/{official.id}/add", headers=headers)
    assert re_add.status_code == 200
    assert re_add.json()["success"] is True
    assert re_add.json()["message"] == "Skill re-enabled successfully"
    db_session.refresh(opt_out_row)
    assert opt_out_row.is_active is True
    db_session.refresh(official)
    assert official.add_count == 3
    assert (await client.get("/api/v1/skills", headers=headers)).json()["total"] == 1


@pytest.mark.integration
async def test_official_skill_put_delete_and_batch_update_persist_opt_out(
    client: AsyncClient,
    db_session: Session,
):
    user, headers = await _create_and_login(
        client, db_session, username="toggle_official_user", email="toggle_official_user@example.com"
    )
    off_a = PublicSkill(
        name="续写正文",
        description="长篇续写",
        instructions="官方A",
        source="official",
        status="approved",
        add_count=5,
    )
    off_b = PublicSkill(
        name="章节审稿",
        description="审稿",
        instructions="官方B",
        source="official",
        status="approved",
        add_count=2,
    )
    db_session.add_all([off_a, off_b])
    db_session.commit()
    db_session.refresh(off_a)
    db_session.refresh(off_b)

    # Attempting to edit read-only fields on an official skill returns 403.
    bad_edit = await client.put(
        f"/api/v1/skills/{off_a.id}",
        json={"name": "改名"},
        headers=headers,
    )
    assert bad_edit.status_code == 403

    # PUT is_active=False on virtual PublicSkill.id persists opt-out row without mutating add_count.
    toggle_off = await client.put(
        f"/api/v1/skills/{off_a.id}",
        json={"is_active": False},
        headers=headers,
    )
    assert toggle_off.status_code == 200
    assert toggle_off.json()["is_active"] is False
    assert [s.id for s in load_active_skills(db_session, user.id)] == [off_b.id]
    db_session.refresh(off_a)
    assert off_a.add_count == 5

    # PUT is_active=True re-enables it cleanly.
    toggle_on = await client.put(
        f"/api/v1/skills/{off_a.id}",
        json={"is_active": True},
        headers=headers,
    )
    assert toggle_on.status_code == 200
    assert toggle_on.json()["is_active"] is True
    assert {s.id for s in load_active_skills(db_session, user.id)} == {off_a.id, off_b.id}

    # DELETE /api/v1/skills/{virtual_public_id} persists opt-out (does NOT reappear).
    del_resp = await client.delete(f"/api/v1/skills/{off_b.id}", headers=headers)
    assert del_resp.status_code == 200
    assert [s.id for s in load_active_skills(db_session, user.id)] == [off_a.id]
    db_session.refresh(off_b)
    assert off_b.add_count == 2

    # Batch enable on opted-out off_b (by PublicSkill.id) re-enables it.
    batch_en = await client.post(
        "/api/v1/skills/batch-update",
        json={"skill_ids": [off_b.id], "action": "enable"},
        headers=headers,
    )
    assert batch_en.status_code == 200
    assert batch_en.json()["updated_count"] == 1
    assert {s.id for s in load_active_skills(db_session, user.id)} == {off_a.id, off_b.id}

    # Batch delete on BOTH linked official skill (UserAddedSkill.id) and virtual/public-id official skill
    # persists opt-out (is_active=False) for both without deleting rows or decrementing add_count.
    off_a_link = db_session.exec(
        select(UserAddedSkill).where(
            UserAddedSkill.user_id == user.id,
            UserAddedSkill.public_skill_id == off_a.id,
        )
    ).one()
    batch_del = await client.post(
        "/api/v1/skills/batch-update",
        json={"skill_ids": [off_a_link.id, off_b.id], "action": "delete"},
        headers=headers,
    )
    assert batch_del.status_code == 200
    assert batch_del.json()["updated_count"] == 2
    assert load_active_skills(db_session, user.id) == []
    assert (await client.get("/api/v1/skills", headers=headers)).json()["total"] == 0
    db_session.refresh(off_a)
    db_session.refresh(off_b)
    assert off_a.add_count == 5
    assert off_b.add_count == 2
