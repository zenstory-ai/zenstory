"""End-to-end admin workflows (users, subscriptions, audit logs, quota, plans, feedback, skills, codes, stats)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from config.datetime_utils import utcnow
from models import PublicSkill, User, UserFeedback
from models.subscription import AdminAuditLog, UserSubscription
from services.quota_service import quota_service
from tests._factories import ensure_plan, make_authed_user, make_project, make_user

pytestmark = pytest.mark.e2e

VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc\xf8\x0f\x00\x01\x01\x01\x00\x18\xdd\x8d\xe1\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.mark.asyncio
async def test_admin_users_subscriptions_audit_and_plans_roundtrip(client: AsyncClient, db_session: Session):
    admin, headers = make_authed_user(db_session, is_superuser=True)
    target = make_user(db_session)

    # Users list / detail / update / soft-delete
    listed = (await client.get(f"/api/admin/users?search={target.username}", headers=headers)).json()
    assert any(i["id"] == target.id for i in listed["items"])
    assert (await client.get(f"/api/admin/users/{target.id}", headers=headers)).json()["email"] == target.email
    updated_name = f"{target.username}_updated"
    assert (await client.put(f"/api/admin/users/{target.id}", json={"username": updated_name}, headers=headers)).json()["username"] == updated_name
    assert (await client.delete(f"/api/admin/users/{target.id}", headers=headers)).json()["is_active"] is False
    refreshed = db_session.get(User, target.id)
    assert refreshed is not None and refreshed.is_active is False

    # Subscriptions list / detail / update + audit log verification
    sub_user = make_user(db_session)
    free_plan = ensure_plan(db_session, "free", price_monthly_cents=0, price_yearly_cents=0, features={"ai_conversations_per_day": 10, "max_projects": 3})
    pro_plan = ensure_plan(db_session, "pro", features={"ai_conversations_per_day": 9999, "max_projects": 10})
    now = utcnow()
    db_session.add(
        UserSubscription(
            user_id=sub_user.id,
            plan_id=free_plan.id,
            status="active",
            current_period_start=now,
            current_period_end=now + timedelta(days=30),
            cancel_at_period_end=False,
        )
    )
    db_session.commit()

    subs = (await client.get("/api/admin/subscriptions?page=1&page_size=100", headers=headers)).json()["items"]
    assert all(i["user_id"] != sub_user.id for i in subs)
    assert (await client.get(f"/api/admin/subscriptions/{sub_user.id}", headers=headers)).json()["plan"]["name"] == "free"

    upd = await client.put(
        f"/api/admin/subscriptions/{sub_user.id}",
        json={"plan_name": "pro", "duration_days": 30, "status": "cancelled"},
        headers=headers,
    )
    assert upd.status_code == 200 and upd.json()["success"] is True
    ref_sub = db_session.exec(select(UserSubscription).where(UserSubscription.user_id == sub_user.id)).first()
    assert ref_sub is not None and ref_sub.plan_id == pro_plan.id and ref_sub.status == "cancelled"
    subs = (await client.get("/api/admin/subscriptions?page=1&page_size=100", headers=headers)).json()["items"]
    upgraded = next(i for i in subs if i["user_id"] == sub_user.id)
    assert (upgraded["plan_name"], upgraded["grant_source"]) == ("pro", "admin")

    logs = (
        await client.get(
            "/api/admin/audit-logs?page=1&page_size=20&resource_type=subscription&action=update_subscription",
            headers=headers,
        )
    ).json()
    assert len(logs["items"]) == 1 and logs["items"][0]["resource_id"] == sub_user.id

    # Plans list / update / audit
    plan = ensure_plan(db_session, f"plan_{uuid4().hex[:6]}", display_name="基础版")
    assert any(p["id"] == plan.id for p in (await client.get("/api/admin/plans", headers=headers)).json())
    p_upd = await client.put(
        f"/api/admin/plans/{plan.id}",
        json={"display_name": "专业版", "display_name_en": "Pro", "price_monthly_cents": 2999, "price_yearly_cents": 29999, "features": {"max_projects": 30}, "is_active": False},
        headers=headers,
    )
    assert p_upd.status_code == 200 and p_upd.json()["is_active"] is False
    assert db_session.exec(
        select(AdminAuditLog).where(AdminAuditLog.resource_type == "plan", AdminAuditLog.resource_id == plan.id, AdminAuditLog.admin_user_id == admin.id)
    ).first() is not None


@pytest.mark.asyncio
async def test_admin_feedback_quota_skills_codes_and_dashboard_roundtrip(
    client: AsyncClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("FEEDBACK_UPLOAD_DIR", str(tmp_path))
    admin, admin_h = make_authed_user(db_session, is_superuser=True)
    reporter, rep_h = make_authed_user(db_session)
    pro_plan = ensure_plan(db_session, "pro", features={"ai_conversations_per_day": 9999, "max_projects": 10})
    make_project(db_session, reporter.id, name="Dashboard Project")

    # Quota + active subscription for dashboard stats and admin quota endpoints
    now = utcnow()
    quota = quota_service.create_default_quota(db_session, reporter.id, commit=False)
    quota.ai_conversations_used = 11
    quota.material_decompositions_used = 1
    quota.skill_creates_used = 3
    quota.inspiration_copies_used = 4
    db_session.add_all([
        UserSubscription(user_id=reporter.id, plan_id=pro_plan.id, status="active", current_period_start=now - timedelta(days=1), current_period_end=now + timedelta(days=30)),
        quota,
    ])
    db_session.commit()

    usage = (await client.get("/api/admin/quota/usage", headers=admin_h)).json()
    assert "material_uploads" not in usage and (usage["material_decompositions"], usage["skills_created"], usage["inspiration_copies"]) == (1, 3, 4)
    q_detail = (await client.get(f"/api/admin/quota/{reporter.username}", headers=admin_h)).json()
    assert q_detail["plan_name"] == "pro" and q_detail["ai_conversations"]["used"] == 11

    # Feedback review + screenshot download
    sub_fb = await client.post(
        "/api/v1/feedback",
        data={"issue_text": "Admin review issue", "source_page": "dashboard", "source_route": "/dashboard", "trace_id": "trace-fb"},
        files={"screenshot": ("fb.png", VALID_PNG_BYTES, "image/png")},
        headers=rep_h,
    )
    fid = sub_fb.json()["id"]
    fb_list = (await client.get("/api/admin/feedback?status=open&source_page=dashboard&has_screenshot=true&search=review", headers=admin_h)).json()
    assert fb_list["total"] == 1 and fb_list["items"][0]["id"] == fid
    assert (await client.patch(f"/api/admin/feedback/{fid}/status", json={"status": "resolved"}, headers=admin_h)).json()["status"] == "resolved"
    shot = await client.get(f"/api/admin/feedback/{fid}/screenshot", headers=admin_h)
    assert shot.status_code == 200 and shot.content == VALID_PNG_BYTES
    assert db_session.get(UserFeedback, fid).status == "resolved"

    # Pending skill approval
    pending = PublicSkill(name="Pending Skill", description="d", instructions="i", category="writing", source="community", status="pending", author_id=reporter.id)
    db_session.add(pending)
    db_session.commit()
    assert any(s["id"] == pending.id for s in (await client.get("/api/admin/skills/pending", headers=admin_h)).json())
    assert (await client.post(f"/api/admin/skills/{pending.id}/approve", headers=admin_h)).status_code == 200
    db_session.refresh(pending)
    assert pending.status == "approved" and pending.reviewed_by == admin.id

    # Redemption codes create/list/update
    code = (await client.post("/api/admin/codes", json={"tier": "pro", "duration_days": 30, "code_type": "single", "max_uses": 99, "notes": "batch"}, headers=admin_h)).json()
    assert (code["code_type"], code["max_uses"]) == ("single_use", 1)
    assert any(c["id"] == code["id"] for c in (await client.get("/api/admin/codes?page=1&page_size=10&tier=pro&is_active=true", headers=admin_h)).json()["items"])
    upd_code = (await client.put(f"/api/admin/codes/{code['id']}", json={"is_active": False, "notes": "disabled"}, headers=admin_h)).json()
    assert upd_code["is_active"] is False and upd_code["notes"] == "disabled"

    # Dashboard stats
    stats = (await client.get("/api/admin/dashboard/stats", headers=admin_h)).json()
    assert stats["total_users"] >= 2 and stats["total_projects"] >= 1 and stats["pro_users"] >= 1
