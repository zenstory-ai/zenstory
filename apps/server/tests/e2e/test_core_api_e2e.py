"""End-to-end core API workflows (auth, projects/files/versions/export, chat, billing/voice, persona/feedback)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

import api.auth as auth_api
from config.datetime_utils import utcnow
from core.error_codes import ErrorCode
from models import AgentArtifactLedger, ChatMessage, ChatSession, UserFeedback, UserPersonaProfile
from models.subscription import RedemptionCode, SubscriptionHistory, UsageQuota, UserSubscription
from tests._factories import (
    ensure_plan,
    make_authed_user,
    make_project,
    make_user,
)
from tests.quota_periods import current_month_start

pytestmark = pytest.mark.e2e

os.environ.setdefault("ASYNC_VECTOR_INDEX_ENABLED", "false")
os.environ.setdefault("REDEMPTION_CODE_HMAC_SECRET", "test-secret-key-must-be-at-least-32-characters-long")

VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc\xf8\x0f\x00\x01\x01\x01\x00\x18\xdd\x8d\xe1\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _redemption_code(tier_duration: str = "PRO7M", random_part: str = "12345678") -> str:
    sig = hmac.new(
        os.environ["REDEMPTION_CODE_HMAC_SECRET"].encode(),
        f"{tier_duration}-{random_part}".encode(),
        hashlib.sha256,
    ).digest()
    return f"ERG-{tier_duration}-{sig[:4].hex().upper()[:4]}-{random_part}"


def _attach_sub(db_session: Session, user_id: str, plan_id: str, status: str = "active") -> UserSubscription:
    now = datetime.utcnow()
    sub = UserSubscription(
        user_id=user_id,
        plan_id=plan_id,
        status=status,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=30),
        cancel_at_period_end=False,
    )
    db_session.add(sub)
    db_session.commit()
    return sub


@pytest.mark.asyncio
async def test_auth_login_refresh_and_me_roundtrip(client: AsyncClient, db_session: Session, monkeypatch):
    user = make_user(db_session)
    assert (await client.get("/api/auth/me")).status_code == 401

    login_resp = await client.post("/api/auth/login", data={"username": user.username, "password": "password123"})
    assert login_resp.status_code == 200
    tokens = login_resp.json()
    assert tokens["token_type"] == "bearer" and tokens["refresh_token"]

    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert me.status_code == 200 and me.json()["id"] == user.id

    refreshed = await client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200
    r_tokens = refreshed.json()
    assert r_tokens["refresh_token"] != tokens["refresh_token"]

    # Within grace window -> 409; after it, reuse once the successor was used -> replay revokes family (401).
    concurrent = await client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert concurrent.status_code == 409 and "refresh_token" not in concurrent.json()
    r_tokens = (await client.post("/api/auth/refresh", json={"refresh_token": r_tokens["refresh_token"]})).json()

    original_now = utcnow()
    monkeypatch.setattr(auth_api, "utcnow", lambda: original_now + timedelta(seconds=11))
    assert (await client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})).status_code == 401
    assert (await client.post("/api/auth/refresh", json={"refresh_token": r_tokens["refresh_token"]})).status_code == 401

    refreshed_me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {r_tokens['access_token']}"})
    assert refreshed_me.status_code == 200 and refreshed_me.json()["email"] == user.email


@pytest.mark.asyncio
async def test_project_file_version_export_and_isolation_roundtrip(client: AsyncClient, db_session: Session):
    _, owner_h = make_authed_user(db_session)
    _, intruder_h = make_authed_user(db_session)

    proj = (await client.post("/api/v1/projects", json={"name": "Core Flow Project"}, headers=owner_h)).json()
    pid = proj["id"]
    tree = (await client.get(f"/api/v1/projects/{pid}/file-tree", headers=owner_h)).json()["tree"]
    assert len(tree) >= 4

    f1 = (
        await client.post(
            f"/api/v1/projects/{pid}/files",
            json={"title": "第一章 开始", "content": "draft zero", "file_type": "draft"},
            headers=owner_h,
        )
    ).json()
    fid = f1["id"]
    await client.post(
        f"/api/v1/projects/{pid}/files",
        json={"title": "第二章 发展", "content": "这是第二章的内容", "file_type": "draft"},
        headers=owner_h,
    )

    # Baseline + two manual versions + compare + rollback (creates backup v4 + restore v5).
    assert (await client.get(f"/api/v1/files/{fid}/versions/1/content", headers=owner_h)).json()["content"] == "draft zero"
    for num, content in ((2, "Line 1\nLine 2\nLine 3"), (3, "Line 1\nLine 2 revised\nLine 3\nLine 4")):
        vr = await client.post(
            f"/api/v1/files/{fid}/versions",
            json={"content": content, "change_type": "edit", "change_source": "user"},
            headers=owner_h,
        )
        assert vr.status_code == 200 and vr.json()["version_number"] == num

    vlist = (await client.get(f"/api/v1/files/{fid}/versions", headers=owner_h)).json()
    assert vlist["total"] == 3 and [v["version_number"] for v in vlist["versions"]] == [3, 2, 1]

    cmp_data = (await client.get(f"/api/v1/files/{fid}/versions/compare?v1=2&v2=3", headers=owner_h)).json()
    assert cmp_data["stats"]["lines_added"] >= 1 and "Line 4" in cmp_data["unified_diff"]

    rb = (await client.post(f"/api/v1/files/{fid}/versions/2/rollback", headers=owner_h)).json()
    assert (rb["restored_version"], rb["new_version_number"]) == (2, 5)
    assert (await client.get(f"/api/v1/files/{fid}/versions/4/content", headers=owner_h)).json()["content"] == "draft zero"
    assert (await client.get(f"/api/v1/files/{fid}/versions/5/content", headers=owner_h)).json()["content"] == "Line 1\nLine 2\nLine 3"
    top2 = (await client.get(f"/api/v1/files/{fid}/versions?limit=2", headers=owner_h)).json()["versions"]
    assert [(i["version_number"], i["change_source"], i["change_type"]) for i in top2] == [
        (5, "user", "restore"),
        (4, "system", "edit"),
    ]

    # Export drafts & cross-user 403 isolation.
    exp = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers=owner_h)
    assert exp.status_code == 200 and exp.headers["content-type"] == "text/plain; charset=utf-8"
    text = exp.content.decode("utf-8-sig")
    assert all(s in text for s in ("第一章 开始", "第二章 发展", "这是第二章的内容", "---"))

    for path in (f"/api/v1/projects/{pid}", f"/api/v1/files/{fid}/versions", f"/api/v1/projects/{pid}/export/drafts"):
        assert (await client.get(path, headers=intruder_h)).status_code == 403


@pytest.mark.asyncio
async def test_chat_session_lifecycle_and_feedback_roundtrip(client: AsyncClient, db_session: Session):
    user, headers = make_authed_user(db_session)
    project = make_project(db_session, user.id, name="Chat Flow Project")
    pid = project.id

    sid = (await client.get(f"/api/v1/chat/session/{pid}", headers=headers)).json()["id"]
    msgs = [
        ChatMessage(session_id=sid, role="user", content="First prompt"),
        ChatMessage(
            session_id=sid,
            role="assistant",
            content="First answer",
            message_metadata=json.dumps({"source": "e2e"}, ensure_ascii=False),
        ),
        ChatMessage(session_id=sid, role="user", content="Follow-up prompt"),
    ]
    db_session.add_all(msgs)
    chat = db_session.get(ChatSession, sid)
    assert chat is not None
    chat.message_count = len(msgs)
    db_session.add(chat)
    db_session.commit()

    fb = await client.post(
        f"/api/v1/chat/messages/{msgs[1].id}/feedback",
        json={"vote": "up", "preset": "helpful", "comment": "很有帮助"},
        headers=headers,
    )
    assert fb.status_code == 200 and fb.json()["feedback"]["vote"] == "up"

    recent = (await client.get(f"/api/v1/chat/session/{pid}/recent?limit=2", headers=headers)).json()
    assert [m["content"] for m in recent] == ["First answer", "Follow-up prompt"]
    assert json.loads(recent[0]["metadata"])["feedback"]["preset"] == "helpful"

    cleared = await client.delete(f"/api/v1/chat/session/{pid}", headers=headers)
    assert cleared.status_code == 200 and "Cleared 3 messages" in cleared.json()["message"]
    assert db_session.exec(select(ChatMessage).where(ChatMessage.session_id == sid)).all() == []
    assert db_session.exec(select(AgentArtifactLedger).where(AgentArtifactLedger.session_id == sid)).all() == []

    new_s = (await client.post(f"/api/v1/chat/session/{pid}/new?title=Fresh+Session", headers=headers)).json()
    assert new_s["id"] != sid and new_s["title"] == "Fresh Session"
    assert (await client.get(f"/api/v1/chat/session/{pid}", headers=headers)).json()["id"] == new_s["id"]


@pytest.mark.asyncio
async def test_subscription_catalog_quota_redeem_and_voice_contract(
    client: AsyncClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
):
    ensure_plan(
        db_session,
        "free",
        price_monthly_cents=0,
        price_yearly_cents=0,
        features={"ai_conversations_per_day": 10, "max_projects": 1, "export_formats": ["txt", "pdf"]},
    )
    pro_plan = ensure_plan(
        db_session,
        "pro",
        price_monthly_cents=2900,
        price_yearly_cents=29000,
        features={
            "ai_conversations_per_day": 15,
            "max_projects": 8,
            "material_uploads": 12,
            "material_decompositions": 8,
            "custom_skills": 9,
            "inspiration_copies_monthly": 33,
            "export_formats": ["txt", "md", "pdf"],
        },
    )
    ensure_plan(db_session, "max", price_monthly_cents=4900, price_yearly_cents=49000, features={"max_projects": 20})

    user, headers = make_authed_user(db_session)
    _attach_sub(db_session, user.id, pro_plan.id)
    now = datetime.utcnow()
    db_session.add(
        UsageQuota(
            user_id=user.id,
            period_start=now - timedelta(days=2),
            period_end=now + timedelta(days=28),
            ai_conversations_used=7,
            material_decompositions_used=1,
            skill_creates_used=3,
            inspiration_copies_used=4,
            monthly_period_start=current_month_start(now),
            monthly_period_end=now + timedelta(days=28),
        )
    )
    db_session.add(
        SubscriptionHistory(
            user_id=user.id,
            action="created",
            plan_name="pro",
            start_date=now - timedelta(days=1),
            end_date=now + timedelta(days=30),
        )
    )
    db_session.commit()
    make_project(db_session, user.id, name="Quota Project")

    catalog = (await client.get("/api/v1/subscription/catalog", headers=headers)).json()
    assert catalog["version"] == "2026-03" and [t["name"] for t in catalog["tiers"]] == ["free", "pro"]
    assert catalog["tiers"][0]["entitlements"]["export_formats"] == ["txt"]
    assert catalog["tiers"][1]["recommended"] is True and catalog["tiers"][1]["entitlements"]["custom_skills_limit"] == 9

    assert (await client.get("/api/v1/subscription/me", headers=headers)).json()["tier"] == "pro"
    quota = (await client.get("/api/v1/subscription/quota", headers=headers)).json()
    assert (quota["ai_conversations"]["used"], quota["projects"]["used"], quota["projects"]["limit"]) == (7, 1, 8)
    assert (await client.get("/api/v1/subscription/history", headers=headers)).json()[0]["action"] == "created"

    # Redemption code upgrade
    admin = make_user(db_session, is_superuser=True)
    redeemer, r_headers = make_authed_user(db_session)
    code_val = _redemption_code()
    db_session.add(
        RedemptionCode(
            code=code_val,
            code_type="single_use",
            tier="pro",
            duration_days=7,
            max_uses=1,
            current_uses=0,
            created_by=admin.id,
            is_active=True,
        )
    )
    db_session.commit()
    red = await client.post("/api/v1/subscription/redeem", json={"code": code_val, "source": "e2e"}, headers=r_headers)
    assert red.status_code == 200 and red.json()["tier"] == "pro" and red.json()["duration_days"] == 7
    assert (await client.get("/api/v1/subscription/me", headers=r_headers)).json()["tier"] == "pro"

    # Voice status contract (unconfigured vs configured)
    monkeypatch.delenv("TENCENT_SECRET_ID", raising=False)
    monkeypatch.delenv("TENCENT_SECRET_KEY", raising=False)
    unconf = (await client.get("/api/v1/voice/status")).json()
    assert unconf["configured"] is False and "wav" in unconf["supported_formats"] and "webm" not in unconf["supported_formats"]
    monkeypatch.setenv("TENCENT_SECRET_ID", "id")
    monkeypatch.setenv("TENCENT_SECRET_KEY", "key")
    conf = (await client.get("/api/v1/voice/status")).json()
    assert conf["configured"] is True and conf["max_duration_seconds"] == 60


@pytest.mark.asyncio
async def test_persona_onboarding_and_feedback_roundtrip(
    client: AsyncClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    rollout = (utcnow() - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    monkeypatch.setenv("PERSONA_ONBOARDING_ROLLOUT_AT", rollout)
    monkeypatch.setenv("PERSONA_ONBOARDING_NEW_USER_WINDOW_DAYS", "7")
    monkeypatch.setenv("FEEDBACK_UPLOAD_DIR", str(tmp_path))

    new_user, new_h = make_authed_user(db_session, created_at=utcnow() - timedelta(days=1))
    _, old_h = make_authed_user(db_session, created_at=datetime(2026, 2, 20, 0, 0, 0))
    assert (await client.get("/api/v1/persona/onboarding", headers=old_h)).json()["required"] is False
    assert (await client.get("/api/v1/persona/onboarding", headers=new_h)).json()["required"] is True

    saved = await client.put(
        "/api/v1/persona/onboarding",
        headers=new_h,
        json={"selected_personas": ["serial"], "selected_goals": ["monetize"], "experience_level": "advanced", "skipped": False},
    )
    assert saved.status_code == 200 and saved.json()["required"] is False
    assert db_session.exec(select(UserPersonaProfile).where(UserPersonaProfile.user_id == new_user.id)).first() is not None

    fb_ok = await client.post(
        "/api/v1/feedback",
        data={"issue_text": "Toolbar overlap", "source_page": "editor", "source_route": "/project/p1", "trace_id": "t-1"},
        files={"screenshot": ("bug.png", VALID_PNG_BYTES, "image/png")},
        headers=new_h,
    )
    assert fb_ok.status_code == 200
    stored = db_session.get(UserFeedback, fb_ok.json()["id"])
    assert stored is not None and stored.screenshot_path and Path(stored.screenshot_path).exists()

    fb_bad = await client.post(
        "/api/v1/feedback",
        data={"issue_text": "Invalid source page", "source_page": "home"},
        headers=new_h,
    )
    assert fb_bad.status_code == 422 and fb_bad.json()["error_code"] == ErrorCode.VALIDATION_ERROR
