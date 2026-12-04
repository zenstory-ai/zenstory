"""End-to-end contracts for custom skills CRUD/quota/sharing and public skills discovery/collection."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from models import PublicSkill, UserAddedSkill
from models.skill import UserSkill
from models.subscription import UsageQuota, UserSubscription
from services.subscription.defaults import clone_default_free_features
from tests._factories import ensure_plan, make_authed_user, make_user

pytestmark = pytest.mark.e2e


def _attach_free(db_session: Session, user_id: str, custom_skills: int) -> None:
    plan = ensure_plan(
        db_session,
        "free",
        price_monthly_cents=0,
        price_yearly_cents=0,
        features={**clone_default_free_features(), "custom_skills": custom_skills},
    )
    now = datetime.utcnow()
    db_session.add(
        UserSubscription(
            user_id=user_id,
            plan_id=plan.id,
            status="active",
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=30),
        )
    )
    db_session.commit()


@pytest.mark.asyncio
async def test_custom_skill_crud_and_quota_exhaustion(client: AsyncClient, db_session: Session):
    user, headers = make_authed_user(db_session)
    _attach_free(db_session, user.id, custom_skills=3)

    created = (
        await client.post(
            "/api/v1/skills",
            json={"name": "剧情推进器", "description": "推进节奏", "triggers": ["/plot"], "instructions": "Escalate stakes."},
            headers=headers,
        )
    ).json()
    assert created["name"] == "剧情推进器" and created["source"] == "user"
    assert (await client.get("/api/v1/subscription/quota", headers=headers)).json()["skill_creates"]["used"] == 1

    updated = (
        await client.put(
            f"/api/v1/skills/{created['id']}",
            json={"name": "剧情推进器·强化版", "triggers": ["/plot+"], "instructions": "Show cost.", "is_active": False},
            headers=headers,
        )
    ).json()
    assert updated["name"] == "剧情推进器·强化版" and updated["is_active"] is False
    assert (await client.get("/api/v1/skills?search=强化", headers=headers)).json()["total"] == 1

    assert (await client.delete(f"/api/v1/skills/{created['id']}", headers=headers)).json()["success"] is True
    assert (await client.get("/api/v1/skills", headers=headers)).json()["total"] == 0

    # Quota exhaustion (402)
    u2, h2 = make_authed_user(db_session)
    plan = ensure_plan(db_session, "free")
    plan.features = {**clone_default_free_features(), "custom_skills": 1}
    db_session.add(plan)
    now = datetime.utcnow()
    db_session.add_all([
        UserSubscription(user_id=u2.id, plan_id=plan.id, status="active", current_period_start=now - timedelta(days=1), current_period_end=now + timedelta(days=30)),
        UsageQuota(user_id=u2.id, period_start=now - timedelta(days=1), period_end=now + timedelta(days=1), monthly_period_start=now - timedelta(days=1), monthly_period_end=now + timedelta(days=29), last_reset_at=now),
        UserSkill(user_id=u2.id, name="已有技能", instructions="existing"),
    ])
    db_session.commit()
    resp = await client.post("/api/v1/skills", json={"name": "超额", "triggers": ["/x"], "instructions": "fail"}, headers=h2)
    assert resp.status_code == 402
    detail = resp.json().get("error_detail", resp.json().get("detail"))
    assert (detail["feature_type"], detail["used"], detail["limit"]) == ("skill_create", 1, 1)


@pytest.mark.asyncio
async def test_my_skills_aggregation_share_reshare_and_public_discovery(client: AsyncClient, db_session: Session):
    author = make_user(db_session)
    viewer, headers = make_authed_user(db_session)

    official = PublicSkill(name="剧情加速器", description="节奏", instructions="plot", category="plot", tags=json.dumps(["plot"]), source="official", status="approved", add_count=5)
    community = PublicSkill(name="角色心声", description="对白", instructions="voice", category="character", tags=json.dumps(["character", "dialogue"]), source="community", author_id=author.id, status="approved", add_count=2)
    pending = PublicSkill(name="待审", description="hidden", instructions="p", category="plot", tags=json.dumps(["p"]), source="community", author_id=author.id, status="pending", add_count=99)
    db_session.add_all([official, community, pending])
    db_session.commit()
    for s in (official, community, pending):
        db_session.refresh(s)

    # Public discovery + add/remove + pending hidden
    cats = {c["name"]: c["count"] for c in (await client.get("/api/v1/public-skills/categories", headers=headers)).json()["categories"]}
    assert cats["plot"] == 1 and cats["character"] == 1
    listed = (await client.get("/api/v1/public-skills?source=community&search=角色&page=1&page_size=10", headers=headers)).json()
    assert listed["total"] == 1 and listed["skills"][0]["id"] == community.id and listed["skills"][0]["is_added"] is False

    assert (await client.post(f"/api/v1/public-skills/{community.id}/add", headers=headers)).json()["success"] is True
    db_session.refresh(community)
    assert community.add_count == 3
    assert (await client.get(f"/api/v1/public-skills/{community.id}", headers=headers)).json()["is_added"] is True

    # my-skills aggregates user skills + active added public skills (excludes inactive)
    user_skill = UserSkill(user_id=viewer.id, name="我的场景节奏", triggers=json.dumps(["/pace"]), instructions="pace", is_active=True, is_shared=False)
    db_session.add_all([
        user_skill,
        UserAddedSkill(user_id=viewer.id, public_skill_id=official.id, custom_name="已停用", is_active=False),
    ])
    db_session.commit()
    db_session.refresh(user_skill)

    my_skills = (await client.get("/api/v1/skills/my-skills", headers=headers)).json()
    assert my_skills["total"] == 2 and len(my_skills["user_skills"]) == 1 and len(my_skills["added_skills"]) == 1

    # Remove public skill & verify pending returns 404
    assert (await client.delete(f"/api/v1/public-skills/{community.id}/remove", headers=headers)).json()["success"] is True
    assert db_session.exec(select(UserAddedSkill).where(UserAddedSkill.user_id == viewer.id, UserAddedSkill.public_skill_id == community.id, UserAddedSkill.is_active.is_(True))).first() is None
    assert (await client.get(f"/api/v1/public-skills/{pending.id}", headers=headers)).status_code == 404

    # Share -> duplicate rejected -> rejected reshare succeeds
    s1 = (await client.post(f"/api/v1/skills/{user_skill.id}/share", json={"category": "writing"}, headers=headers)).json()
    assert s1["success"] is True and s1["public_skill_id"]
    s2 = (await client.post(f"/api/v1/skills/{user_skill.id}/share", json={"category": "writing"}, headers=headers)).json()
    assert s2["success"] is False

    pub = db_session.get(PublicSkill, s1["public_skill_id"])
    assert pub is not None and pub.status == "pending"
    pub.status = "rejected"
    db_session.add(pub)
    db_session.commit()

    s3 = (await client.post(f"/api/v1/skills/{user_skill.id}/share", json={"category": "plot"}, headers=headers)).json()
    assert s3["success"] is True and s3["public_skill_id"] != s1["public_skill_id"]
