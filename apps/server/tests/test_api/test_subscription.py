"""Tests for Subscription API (/me, /quota, /redeem, /history, /upgrade-funnel-events)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from models import UpgradeFunnelEvent
from models.subscription import RedemptionCode, SubscriptionHistory, UsageQuota, UserSubscription
from tests._factories import ensure_plan, make_authed_user, make_user


@pytest.fixture(autouse=True)
def redemption_hmac_secret(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("REDEMPTION_CODE_HMAC_SECRET", "test-secret-key-must-be-at-least-32-characters-long")


@pytest.fixture
def free_plan(db_session: Session):
    return ensure_plan(
        db_session,
        "free",
        price_monthly_cents=0,
        price_yearly_cents=0,
        features={
            "ai_conversations_per_day": 20,  # Legacy value; runtime normalizes to 3.
            "max_projects": 3,
            "materials_library_access": False,
            "material_uploads": 0,
            "material_decompositions": 0,
            "custom_skills": 3,
            "inspiration_copies_monthly": 10,
        },
    )


@pytest.fixture
def pro_plan(db_session: Session):
    return ensure_plan(
        db_session,
        "pro",
        price_monthly_cents=2900,
        price_yearly_cents=29000,
        features={
            "ai_conversations_per_day": -1,
            "max_projects": -1,
            "materials_library_access": True,
            "material_uploads": 5,
            "material_decompositions": 5,
            "custom_skills": -1,
            "inspiration_copies_monthly": -1,
        },
    )


def _add_sub(db_session: Session, user_id: str, plan_id: str, *, status: str = "active", start_delta: int = 0, end_delta: int = 30) -> UserSubscription:
    now = datetime.utcnow().replace(microsecond=0)
    sub = UserSubscription(
        user_id=user_id,
        plan_id=plan_id,
        status=status,
        current_period_start=now + timedelta(days=start_delta),
        current_period_end=now + timedelta(days=end_delta),
    )
    db_session.add(sub)
    db_session.commit()
    db_session.refresh(sub)
    return sub


@pytest.mark.integration
async def test_subscription_endpoints_require_auth(client: AsyncClient):
    assert (await client.get("/api/v1/subscription/me")).status_code == 401
    assert (await client.get("/api/v1/subscription/quota")).status_code == 401
    assert (await client.get("/api/v1/subscription/history")).status_code == 401
    assert (await client.post("/api/v1/subscription/redeem", json={"code": "ERG-PRO7M-XXXX-12345678"})).status_code == 401
    assert (
        await client.post("/api/v1/subscription/upgrade-funnel-events", json={"action": "expose", "source": "chat_quota_blocked", "surface": "modal"})
    ).status_code == 401


@pytest.mark.integration
async def test_subscription_status_free_pro_expired_recently_expired_and_cancelled(
    client: AsyncClient, db_session: Session, free_plan, pro_plan
):
    # Free user (no subscription row)
    _, free_h = make_authed_user(db_session)
    d_free = (await client.get("/api/v1/subscription/me", headers=free_h)).json()
    assert (d_free["tier"], d_free["status"], d_free["display_name"], d_free["days_remaining"]) == ("free", "none", "Free", None)
    assert "features" in d_free

    # Active Pro
    u_pro, pro_h = make_authed_user(db_session)
    _add_sub(db_session, u_pro.id, pro_plan.id, start_delta=0, end_delta=30)
    d_pro = (await client.get("/api/v1/subscription/me", headers=pro_h)).json()
    assert (d_pro["tier"], d_pro["status"], d_pro["display_name"]) == ("pro", "active", "Pro")
    assert d_pro["days_remaining"] and d_pro["days_remaining"] > 0 and d_pro["current_period_end"]

    # Long-expired Pro (>30d ago): transitions to expired, no post-expiry prompt fields
    u_old, old_h = make_authed_user(db_session)
    sub_old = _add_sub(db_session, u_old.id, pro_plan.id, start_delta=-60, end_delta=-30)
    d_old1 = (await client.get("/api/v1/subscription/me", headers=old_h)).json()
    assert (d_old1["tier"], d_old1["status"], d_old1["current_period_end"], d_old1["days_remaining"]) == ("free", "active", None, None)
    db_session.refresh(sub_old)
    assert sub_old.status == "expired"
    d_old2 = (await client.get("/api/v1/subscription/me", headers=old_h)).json()
    assert (d_old2["tier"], d_old2["status"], d_old2["last_expired_plan"], d_old2["expired_at"]) == ("free", "active", None, None)

    # Recently expired Pro (<=30d): exposes last_expired_plan & expired_at on both first and subsequent calls
    u_rec, rec_h = make_authed_user(db_session)
    sub_rec = _add_sub(db_session, u_rec.id, pro_plan.id, start_delta=-35, end_delta=-5)
    for _ in range(2):
        d_rec = (await client.get("/api/v1/subscription/me", headers=rec_h)).json()
        assert (d_rec["tier"], d_rec["status"], d_rec["last_expired_plan"], d_rec["expired_at"]) == (
            "free", "active", "pro", sub_rec.current_period_end.isoformat(),
        )

    # Cancelled Pro does not expose expired prompt fields
    u_can, can_h = make_authed_user(db_session)
    _add_sub(db_session, u_can.id, pro_plan.id, status="cancelled", start_delta=-10, end_delta=-2)
    d_can = (await client.get("/api/v1/subscription/me", headers=can_h)).json()
    assert (d_can["tier"], d_can["status"], d_can["last_expired_plan"], d_can["expired_at"]) == ("free", "active", None, None)


@pytest.mark.integration
async def test_quota_free_and_paid_limits(client: AsyncClient, db_session: Session, free_plan, pro_plan):
    _, free_h = make_authed_user(db_session)
    q_free = (await client.get("/api/v1/subscription/quota", headers=free_h)).json()
    assert {"used", "limit", "reset_at"} <= set(q_free["ai_conversations"])
    # Stored legacy free limit (20) normalizes to 3.
    assert (q_free["ai_conversations"]["limit"], q_free["projects"]["limit"], q_free["material_decompositions"]["limit"]) == (3, 3, 0)

    u_pro, pro_h = make_authed_user(db_session)
    _add_sub(db_session, u_pro.id, pro_plan.id)
    now = datetime.utcnow()
    db_session.add(UsageQuota(user_id=u_pro.id, period_start=now, period_end=now + timedelta(days=30), ai_conversations_used=100, last_reset_at=now))
    db_session.commit()
    q_pro = (await client.get("/api/v1/subscription/quota", headers=pro_h)).json()
    assert (q_pro["ai_conversations"]["limit"], q_pro["projects"]["limit"], q_pro["material_decompositions"]["limit"]) == (-1, -1, 5)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("now", "last_reset", "expected_daily_used", "expected_monthly_used", "daily_end", "monthly_end"),
    [
        (datetime(2026, 10, 5, 16), datetime(2026, 10, 5, 15, 59), 0, 4, datetime(2026, 10, 6, 16), datetime(2026, 10, 31, 16)),
        (datetime(2026, 10, 31, 16), datetime(2026, 10, 31, 16), 7, 0, datetime(2026, 11, 1, 16), datetime(2026, 11, 30, 16)),
    ],
)
async def test_quota_api_returns_beijing_reset_boundaries_with_timezone(
    client, free_plan, db_session, monkeypatch, now, last_reset, expected_daily_used, expected_monthly_used, daily_end, monthly_end
):
    monkeypatch.setattr("services.quota_service.utcnow", lambda: now.replace(tzinfo=UTC))
    user, headers = make_authed_user(db_session)
    db_session.add(
        UsageQuota(
            user_id=user.id,
            period_start=last_reset,
            period_end=last_reset + timedelta(hours=24),
            last_reset_at=last_reset,
            ai_conversations_used=7,
            material_decompositions_used=4,
            monthly_period_start=datetime(2026, 10, 1),
            monthly_period_end=datetime(2026, 11, 1),
        )
    )
    db_session.commit()

    data = (await client.get("/api/v1/subscription/quota", headers=headers)).json()
    assert (data["ai_conversations"]["used"], data["material_decompositions"]["used"]) == (expected_daily_used, expected_monthly_used)
    assert datetime.fromisoformat(data["ai_conversations"]["reset_at"]) == daily_end.replace(tzinfo=UTC)
    assert datetime.fromisoformat(data["material_decompositions"]["reset_at"]) == monthly_end.replace(tzinfo=UTC)


@pytest.mark.integration
async def test_redeem_code_validation_attribution_and_error_codes(
    client: AsyncClient, db_session: Session, free_plan, pro_plan, monkeypatch: pytest.MonkeyPatch
):
    user, headers = make_authed_user(db_session)

    assert (await client.post("/api/v1/subscription/redeem", headers=headers, json={"code": "INVALID-CODE"})).status_code == 422
    assert (await client.post("/api/v1/subscription/redeem", headers=headers, json={"code": "ERG-PRO7M-ABCD-12345678", "source": "bad source"})).status_code == 422

    # Not found / checksum failure / disabled code -> 400
    r_miss = await client.post("/api/v1/subscription/redeem", headers=headers, json={"code": "ERG-PRO7M-ABCD-12345678"})
    assert r_miss.status_code == 400 and r_miss.json()["error_code"] in {"ERR_REDEMPTION_CODE_INVALID", "ERR_REDEMPTION_CODE_CHECKSUM_FAILED"}

    db_session.add(RedemptionCode(code="ERG-PRO7M-ABCD-12345678", code_type="single_use", tier="pro", duration_days=30, max_uses=1, current_uses=0, created_by=user.id, is_active=False))
    db_session.commit()
    assert (await client.post("/api/v1/subscription/redeem", headers=headers, json={"code": "ERG-PRO7M-ABCD-12345678"})).status_code == 400

    # Refused code returns ERR_REDEMPTION_* code
    monkeypatch.setattr("api.subscription.redemption_service.redeem_code", lambda *_a, **_kw: (False, "ERR_REDEMPTION_CODE_USED", None))
    r_used = await client.post("/api/v1/subscription/redeem", headers=headers, json={"code": "ERG-PRO7M-ABCD-12345678"})
    assert r_used.status_code == 400 and r_used.json()["error_code"] == "ERR_REDEMPTION_CODE_USED" and r_used.json()["detail"] == "ERR_REDEMPTION_CODE_USED"

    # Valid source forwarded to redemption_service
    captured: dict[str, str | None] = {}

    def _fake_redeem(_s, _c, _u, *, attribution_source=None):
        captured["source"] = attribution_source
        return (True, "ok", {"tier": "pro", "duration_days": 30, "subscription_id": "sub_test"})

    monkeypatch.setattr("api.subscription.redemption_service.redeem_code", _fake_redeem)
    r_ok = await client.post("/api/v1/subscription/redeem", headers=headers, json={"code": "ERG-PRO7M-ABCD-12345678", "source": "chat_quota_blocked"})
    assert r_ok.status_code == 200 and r_ok.json()["success"] is True and captured["source"] == "chat_quota_blocked"


@pytest.mark.integration
async def test_subscription_history_ordering_limits_and_isolation(client: AsyncClient, db_session: Session, free_plan):
    user, headers = make_authed_user(db_session)
    other = make_user(db_session)

    for bad_limit in (0, -1, 101, 1000):
        assert (await client.get(f"/api/v1/subscription/history?limit={bad_limit}", headers=headers)).status_code == 422
    assert (await client.get("/api/v1/subscription/history", headers=headers)).json() == []

    now = datetime.utcnow()
    other_h = SubscriptionHistory(user_id=other.id, action="created", plan_name="pro", start_date=now, end_date=now + timedelta(days=30))
    db_session.add_all([
        other_h,
        SubscriptionHistory(user_id=user.id, action="created", plan_name="free", start_date=now - timedelta(days=60), end_date=None),
        SubscriptionHistory(user_id=user.id, action="upgraded", plan_name="pro", start_date=now - timedelta(days=30), end_date=now + timedelta(days=30)),
    ])
    db_session.commit()

    rows = (await client.get("/api/v1/subscription/history", headers=headers)).json()
    assert [r["action"] for r in rows] == ["upgraded", "created"]
    assert all({"id", "action", "plan_name", "start_date", "created_at"} <= set(r) and r["id"] != other_h.id for r in rows)

    db_session.add_all([
        SubscriptionHistory(user_id=user.id, action="renewed", plan_name="pro", start_date=now - timedelta(days=i), end_date=now + timedelta(days=30 - i))
        for i in range(60)
    ])
    db_session.commit()
    assert len((await client.get("/api/v1/subscription/history", headers=headers)).json()) == 50
    assert len((await client.get("/api/v1/subscription/history?limit=10", headers=headers)).json()) == 10


@pytest.mark.integration
async def test_upgrade_funnel_events_tracking_validation_surfaces_and_rate_limit(
    client: AsyncClient, db_session: Session, free_plan, monkeypatch: pytest.MonkeyPatch
):
    _, headers = make_authed_user(db_session)
    source = f"chat_quota_blocked_{uuid4().hex}"
    r_ok = await client.post(
        "/api/v1/subscription/upgrade-funnel-events",
        headers=headers,
        json={"action": "click", "source": source, "surface": "modal", "cta": "primary", "destination": "billing", "meta": {"entry": "chat", "attempt": 1}, "occurred_at": "2026-03-08T00:00:00Z"},
    )
    assert r_ok.status_code == 201 and r_ok.json() == {"success": True}
    [ev] = db_session.exec(select(UpgradeFunnelEvent).where(UpgradeFunnelEvent.source == source)).all()
    assert (ev.action, ev.event_name, ev.surface, ev.cta, ev.destination, ev.event_metadata.get("entry")) == (
        "click", "upgrade_entry_click", "modal", "primary", "billing", "chat",
    )

    for surface in ("badge", "card", "toast"):
        assert (
            await client.post("/api/v1/subscription/upgrade-funnel-events", headers=headers, json={"action": "expose", "source": "quota_surface", "surface": surface})
        ).status_code == 201

    assert (
        await client.post("/api/v1/subscription/upgrade-funnel-events", headers=headers, json={"action": "expose", "source": "invalid source", "surface": "modal"})
    ).status_code == 422

    monkeypatch.setattr("api.subscription.check_rate_limit", lambda *_a, **_kw: (False, {}))
    r_429 = await client.post("/api/v1/subscription/upgrade-funnel-events", headers=headers, json={"action": "expose", "source": "chat_quota_blocked", "surface": "modal"})
    assert r_429.status_code == 429 and r_429.json()["error_code"] == "ERR_AUTH_RATE_LIMIT_EXCEEDED"
