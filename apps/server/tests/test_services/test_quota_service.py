"""Unit tests for QuotaService: plans, feature access, AI/feature reserve & release, Beijing daily/monthly resets."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlmodel import Session

from config.datetime_utils import normalize_datetime_to_utc
from models.subscription import SubscriptionPlan, UsageQuota, UserSubscription
from services.quota_service import FEATURE_QUOTA_MAP, quota_service
from services.subscription.subscription_service import subscription_service
from tests._factories import ensure_plan, make_user
from tests.quota_periods import current_month_start

_FREE_FEATURES = {
    "ai_conversations_per_day": 3,
    "max_projects": 3,
    "materials_library_access": False,
    "material_uploads": 0,
    "material_decompositions": 0,
    "custom_skills": 3,
    "inspiration_copies_monthly": 10,
}
_PRO_FEATURES = {
    "ai_conversations_per_day": -1,
    "max_projects": -1,
    "materials_library_access": True,
    "material_uploads": 5,
    "material_decompositions": 5,
    "custom_skills": -1,
    "inspiration_copies_monthly": -1,
}


@pytest.fixture
def test_user(db_session: Session):
    return make_user(db_session, "quotauser", email="quota@example.com")


@pytest.fixture
def free_plan(db_session: Session) -> SubscriptionPlan:
    return ensure_plan(db_session, "free", features=dict(_FREE_FEATURES), price_monthly_cents=0, price_yearly_cents=0)


@pytest.fixture
def pro_plan(db_session: Session) -> SubscriptionPlan:
    return ensure_plan(db_session, "pro", features=dict(_PRO_FEATURES), price_monthly_cents=2900, price_yearly_cents=29000)


def _add_sub(db: Session, user_id: str, plan_id: str, *, status: str = "active", start: datetime | None = None, end: datetime | None = None) -> UserSubscription:
    now = datetime.utcnow()
    sub = UserSubscription(
        user_id=user_id,
        plan_id=plan_id,
        status=status,
        current_period_start=start or now,
        current_period_end=end or (now + timedelta(days=30)),
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    return sub


def _add_quota(db: Session, user_id: str, **kw) -> UsageQuota:
    now = datetime.utcnow()
    quota = UsageQuota(
        user_id=user_id,
        period_start=kw.pop("period_start", now),
        period_end=kw.pop("period_end", now + timedelta(days=30)),
        last_reset_at=kw.pop("last_reset_at", now),
        **kw,
    )
    db.add(quota)
    db.commit()
    db.refresh(quota)
    return quota


@pytest.mark.unit
def test_user_quota_plan_resolution_and_feature_access(db_session: Session, test_user, free_plan, pro_plan):
    assert quota_service.get_user_quota(db_session, test_user.id) is None
    q = _add_quota(db_session, test_user.id, ai_conversations_used=5)
    got = quota_service.get_user_quota(db_session, test_user.id)
    assert got is not None and (got.user_id, got.ai_conversations_used) == (test_user.id, 5)
    db_session.delete(q)
    db_session.commit()

    # Default, expired, cancelled -> free; active -> pro.
    assert quota_service.get_user_plan(db_session, test_user.id).name == "free"
    assert quota_service.has_feature_access(db_session, test_user.id, "materials_library_access") is False

    now = datetime.utcnow()
    expired = _add_sub(db_session, test_user.id, pro_plan.id, start=now - timedelta(days=60), end=now - timedelta(days=30))
    assert quota_service.get_user_plan(db_session, test_user.id).name == "free"
    db_session.delete(expired)
    db_session.commit()
    cancelled = _add_sub(db_session, test_user.id, pro_plan.id, status="cancelled")
    assert quota_service.get_user_plan(db_session, test_user.id).name == "free"
    db_session.delete(cancelled)
    db_session.commit()

    active = _add_sub(db_session, test_user.id, pro_plan.id)
    assert quota_service.get_user_plan(db_session, test_user.id).name == "pro"
    assert quota_service.has_feature_access(db_session, test_user.id, "materials_library_access") is True

    # Empty pro features still keep paid materials access.
    pro_plan.features = {}
    db_session.add(pro_plan)
    db_session.commit()
    assert quota_service.has_feature_access(db_session, test_user.id, "materials_library_access") is True
    db_session.delete(active)
    db_session.commit()

    # Custom/legacy plans: missing flag doesn't grant materials access or infer from quantities.
    for name, feats in (("custom-default", {"other_feature": True}), ("legacy-materials", {"material_decompositions": 2})):
        plan = ensure_plan(db_session, name, features=feats, price_monthly_cents=0, price_yearly_cents=0)
        sub = _add_sub(db_session, test_user.id, plan.id)
        assert quota_service.has_feature_access(db_session, test_user.id, "materials_library_access") is False
        assert quota_service.has_feature_access(db_session, test_user.id, "materials_library_access", default=True) is False
        assert quota_service.has_feature_access(db_session, test_user.id, "unknown_feature", default=True) is True
        db_session.delete(sub)
        db_session.commit()


@pytest.mark.unit
def test_ai_conversation_check_reserve_release_and_default_quota(db_session: Session, test_user, free_plan, pro_plan):
    default_q = quota_service.create_default_quota(db_session, test_user.id)
    assert default_q.ai_conversations_used == 0 and (default_q.period_end - default_q.period_start) == timedelta(hours=24)
    assert quota_service.check_ai_conversation_quota(db_session, test_user.id) == (True, 0, 3)

    # Reserve up to limit, deny at limit, release down to 0, noop at 0.
    for expected in (1, 2, 3):
        assert quota_service.reserve_ai_conversation(db_session, test_user.id) is not None
        db_session.refresh(default_q)
        assert default_q.ai_conversations_used == expected
    assert quota_service.check_ai_conversation_quota(db_session, test_user.id) == (False, 3, 3)
    assert quota_service.reserve_ai_conversation(db_session, test_user.id) is None

    assert quota_service.release_ai_conversation(db_session, test_user.id) is True
    db_session.refresh(default_q)
    assert default_q.ai_conversations_used == 2
    default_q.ai_conversations_used = 0
    db_session.add(default_q)
    db_session.commit()
    assert quota_service.release_ai_conversation(db_session, test_user.id) is False

    # Release checks period reset before decrementing expired window.
    now = datetime.utcnow()
    default_q.period_start = now - timedelta(days=1)
    default_q.period_end = now - timedelta(seconds=1)
    default_q.last_reset_at = now - timedelta(days=1)
    default_q.ai_conversations_used = 2
    db_session.add(default_q)
    db_session.commit()
    with patch.object(quota_service, "_reset_quota_if_needed", wraps=quota_service._reset_quota_if_needed) as spy:
        assert quota_service.release_ai_conversation(db_session, test_user.id) is False
    assert spy.call_count == 1

    # Pro unlimited.
    _add_sub(db_session, test_user.id, pro_plan.id)
    default_q.ai_conversations_used = 1000
    db_session.add(default_q)
    db_session.commit()
    allowed, _used, limit = quota_service.check_ai_conversation_quota(db_session, test_user.id)
    assert (allowed, limit) == (True, -1)


@pytest.mark.unit
def test_feature_quota_check_reserve_release_reset_and_map(db_session: Session, test_user, free_plan, pro_plan):
    for name in ("material_upload", "material_decompose", "skill_create", "inspiration_copy"):
        assert name in FEATURE_QUOTA_MAP
    for _limit_field, used_field in FEATURE_QUOTA_MAP.values():
        assert hasattr(UsageQuota, used_field)

    now = datetime.utcnow()
    quota = _add_quota(
        db_session,
        test_user.id,
        monthly_period_start=current_month_start(now),
        monthly_period_end=now + timedelta(days=1),
    )
    assert quota_service.check_feature_quota(db_session, test_user.id, "material_upload") == (False, 0, 0)
    for feature_type in FEATURE_QUOTA_MAP:
        allowed, used, limit = quota_service.check_feature_quota(db_session, test_user.id, feature_type)
        assert allowed is (limit == -1 or limit > used) and used == 0

    for fn in (quota_service.check_feature_quota, quota_service.reserve_feature_quota, quota_service.release_feature_quota):
        with pytest.raises(ValueError, match="Unknown feature type"):
            fn(db_session, test_user.id, "invalid_feature")

    # Pro finite monthly limit: check, reserve, deny at cap, release, noop at 0.
    _add_sub(db_session, test_user.id, pro_plan.id)
    quota.material_decompositions_used = 4
    db_session.add(quota)
    db_session.commit()
    assert quota_service.check_feature_quota(db_session, test_user.id, "material_decompose") == (True, 4, 5)
    assert quota_service.reserve_feature_quota(db_session, test_user.id, "material_decompose") is not None
    db_session.refresh(quota)
    assert quota.material_decompositions_used == 5
    assert quota_service.reserve_feature_quota(db_session, test_user.id, "material_decompose") is None
    assert quota_service.release_feature_quota(db_session, test_user.id, "material_decompose") is True
    db_session.refresh(quota)
    assert quota.material_decompositions_used == 4

    quota.material_decompositions_used = 0
    db_session.add(quota)
    db_session.commit()
    assert quota_service.release_feature_quota(db_session, test_user.id, "material_decompose") is False

    # Same-day no reset vs 25h reset vs monthly period expiry reset.
    quota.ai_conversations_used = 15
    quota.last_reset_at = now
    db_session.add(quota)
    db_session.commit()
    quota_service.check_ai_conversation_quota(db_session, test_user.id)
    db_session.refresh(quota)
    assert quota.ai_conversations_used == 15

    quota.period_start = now - timedelta(days=2)
    quota.last_reset_at = now - timedelta(hours=25)
    quota.material_uploads_used = 10
    quota.material_decompositions_used = 5
    quota.skill_creates_used = 3
    quota.inspiration_copies_used = 10
    quota.monthly_period_start = now - timedelta(days=31)
    quota.monthly_period_end = now - timedelta(days=1)
    db_session.add(quota)
    db_session.commit()
    assert quota_service.check_ai_conversation_quota(db_session, test_user.id)[1] == 0
    quota_service.check_feature_quota(db_session, test_user.id, "material_upload")
    db_session.refresh(quota)
    assert (quota.material_uploads_used, quota.material_decompositions_used, quota.skill_creates_used, quota.inspiration_copies_used) == (0, 0, 0, 0)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("now", "expected_start"),
    [
        (datetime(2026, 10, 5, 15, 59, 59, tzinfo=UTC), datetime(2026, 10, 4, 16, tzinfo=UTC)),
        (datetime(2026, 10, 5, 16, tzinfo=UTC), datetime(2026, 10, 5, 16, tzinfo=UTC)),
        (datetime(2026, 12, 31, 16, tzinfo=UTC), datetime(2026, 12, 31, 16, tzinfo=UTC)),
    ],
)
def test_beijing_daily_new_quota_bounds(db_session, test_user, monkeypatch, now, expected_start):
    monkeypatch.setattr("services.quota_service.utcnow", lambda: now)
    q = quota_service.create_default_quota(db_session, test_user.id)
    assert normalize_datetime_to_utc(q.period_start) == expected_start
    assert normalize_datetime_to_utc(q.period_end) == expected_start + timedelta(days=1)
    assert q.ai_conversations_used == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    ("last_reset", "now", "expected_reset", "expected_start"),
    [
        (datetime(2026, 10, 5, 15, 58), datetime(2026, 10, 5, 15, 59, 59), False, datetime(2026, 10, 4, 16)),
        (datetime(2026, 10, 5, 15, 58), datetime(2026, 10, 5, 16), True, datetime(2026, 10, 5, 16)),
        (datetime(2026, 10, 4, 23, 59), datetime(2026, 10, 5, 0), False, datetime(2026, 10, 4, 16)),
        (datetime(2026, 10, 1, 3), datetime(2026, 10, 5, 7), True, datetime(2026, 10, 4, 16)),
        (datetime(2026, 10, 31, 15, 59), datetime(2026, 10, 31, 16), True, datetime(2026, 10, 31, 16)),
        (datetime(2026, 12, 31, 15, 59), datetime(2026, 12, 31, 16), True, datetime(2026, 12, 31, 16)),
    ],
)
@pytest.mark.parametrize("aware_last_reset", [False, True])
def test_beijing_daily_reset_and_legacy_window_normalization(
    db_session, test_user, monkeypatch, last_reset, now, expected_reset, expected_start, aware_last_reset
):
    monkeypatch.setattr("services.quota_service.utcnow", lambda: now.replace(tzinfo=UTC))
    quota = _add_quota(
        db_session,
        test_user.id,
        period_start=last_reset,
        period_end=last_reset + timedelta(hours=24),
        last_reset_at=last_reset,
        ai_conversations_used=20,
        material_uploads_used=4,
        material_decompositions_used=3,
        monthly_period_start=datetime(2026, 10, 1),
        monthly_period_end=datetime(2027, 2, 1),
    )
    if aware_last_reset:
        quota.last_reset_at = last_reset.replace(tzinfo=UTC)
        db_session.flush()

    assert quota_service._reset_quota_if_needed(db_session, quota) is expected_reset
    db_session.refresh(quota)
    assert quota.ai_conversations_used == (0 if expected_reset else 20)
    assert normalize_datetime_to_utc(quota.period_start) == expected_start.replace(tzinfo=UTC)
    assert normalize_datetime_to_utc(quota.period_end) == expected_start.replace(tzinfo=UTC) + timedelta(days=1)
    if not expected_reset:
        assert normalize_datetime_to_utc(quota.last_reset_at) == last_reset.replace(tzinfo=UTC)
    assert (quota.material_uploads_used, quota.material_decompositions_used) == (4, 3)
    assert (quota.monthly_period_start, quota.monthly_period_end) == (datetime(2026, 10, 1), datetime(2027, 2, 1))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("now", "old_start", "old_end", "expected_reset", "expected_start", "expected_end"),
    [
        (datetime(2026, 10, 31, 15, 59, 59), datetime(2026, 9, 30, 16), datetime(2026, 10, 31, 16), False, datetime(2026, 9, 30, 16), datetime(2026, 10, 31, 16)),
        (datetime(2026, 10, 31, 16), datetime(2026, 9, 30, 16), datetime(2026, 10, 31, 16), True, datetime(2026, 10, 31, 16), datetime(2026, 11, 30, 16)),
        (datetime(2026, 11, 1), datetime(2026, 10, 31, 16), datetime(2026, 11, 30, 16), False, datetime(2026, 10, 31, 16), datetime(2026, 11, 30, 16)),
        (datetime(2026, 10, 31, 16), datetime(2026, 10, 1), datetime(2026, 11, 1), True, datetime(2026, 10, 31, 16), datetime(2026, 11, 30, 16)),
        (datetime(2026, 10, 5, 3), datetime(2026, 10, 1), datetime(2026, 11, 1), False, datetime(2026, 9, 30, 16), datetime(2026, 10, 31, 16)),
        (datetime(2026, 10, 5, 3), datetime(2026, 4, 1), datetime(2026, 5, 1), True, datetime(2026, 9, 30, 16), datetime(2026, 10, 31, 16)),
        (datetime(2026, 12, 31, 16), datetime(2026, 11, 30, 16), datetime(2026, 12, 31, 16), True, datetime(2026, 12, 31, 16), datetime(2027, 1, 31, 16)),
        (datetime(2024, 2, 29, 16), datetime(2024, 1, 31, 16), datetime(2024, 2, 29, 16), True, datetime(2024, 2, 29, 16), datetime(2024, 3, 31, 16)),
    ],
)
def test_beijing_monthly_boundaries_and_legacy_periods(
    db_session, test_user, monkeypatch, now, old_start, old_end, expected_reset, expected_start, expected_end
):
    monkeypatch.setattr("services.quota_service.utcnow", lambda: now.replace(tzinfo=UTC))
    quota = _add_quota(
        db_session,
        test_user.id,
        period_start=now,
        period_end=now + timedelta(days=1),
        last_reset_at=now,
        ai_conversations_used=7,
        material_uploads_used=4,
        material_decompositions_used=3,
        inspiration_copies_used=2,
        monthly_period_start=old_start,
        monthly_period_end=old_end,
    )
    assert quota_service._reset_monthly_quota_if_needed(db_session, quota) is expected_reset
    db_session.refresh(quota)
    assert normalize_datetime_to_utc(quota.monthly_period_start) == expected_start.replace(tzinfo=UTC)
    assert normalize_datetime_to_utc(quota.monthly_period_end) == expected_end.replace(tzinfo=UTC)
    assert (quota.material_uploads_used, quota.material_decompositions_used, quota.inspiration_copies_used, quota.ai_conversations_used) == (
        (0, 0, 0, 7) if expected_reset else (4, 3, 2, 7)
    )
    assert quota_service._reset_monthly_quota_if_needed(db_session, quota) is False


@pytest.mark.unit
def test_beijing_monthly_init_missing_period_snapshot_and_renewal_preservation(db_session, test_user, pro_plan, monkeypatch):
    for now, exp_s, exp_e in (
        (datetime(2026, 10, 31, 15, 59, 59), datetime(2026, 9, 30, 16), datetime(2026, 10, 31, 16)),
        (datetime(2026, 10, 31, 16), datetime(2026, 10, 31, 16), datetime(2026, 11, 30, 16)),
        (datetime(2026, 12, 31, 16), datetime(2026, 12, 31, 16), datetime(2027, 1, 31, 16)),
    ):
        u = make_user(db_session, f"m_{now.month}_{now.hour}")
        monkeypatch.setattr("services.quota_service.utcnow", lambda _n=now: _n.replace(tzinfo=UTC))
        q = quota_service.create_default_quota(db_session, u.id)
        assert (normalize_datetime_to_utc(q.monthly_period_start), normalize_datetime_to_utc(q.monthly_period_end)) == (
            exp_s.replace(tzinfo=UTC),
            exp_e.replace(tzinfo=UTC),
        )

    # Missing monthly_period retains usage.
    now7 = datetime(2026, 10, 5, 7, tzinfo=UTC)
    monkeypatch.setattr("services.quota_service.utcnow", lambda: now7)
    q_missing = _add_quota(db_session, test_user.id, period_start=now7, period_end=now7 + timedelta(days=1), last_reset_at=now7, material_decompositions_used=3)
    quota_service._reset_monthly_quota_if_needed(db_session, q_missing)
    db_session.refresh(q_missing)
    assert q_missing.material_decompositions_used == 3
    assert normalize_datetime_to_utc(q_missing.monthly_period_start) == datetime(2026, 9, 30, 16, tzinfo=UTC)
    assert normalize_datetime_to_utc(q_missing.monthly_period_end) == datetime(2026, 10, 31, 16, tzinfo=UTC)

    # Purchase + renewal preserve monthly usage and extend membership expiry.
    with patch("services.subscription.subscription_service.utcnow", return_value=now7):
        subscription_service.create_user_subscription(db_session, test_user.id, "pro", 30)
        sub = subscription_service.create_user_subscription(db_session, test_user.id, "pro", 30)
    snap = quota_service.get_quota_snapshot(db_session, test_user.id)
    assert snap["material_decompositions"]["used"] == 3
    assert snap["material_decompositions"]["reset_at"] == datetime(2026, 10, 31, 16, tzinfo=UTC)
    assert normalize_datetime_to_utc(sub.current_period_end) == now7 + timedelta(days=60)

    # Daily snapshot reset leaves monthly usage and subscription expiry intact.
    u2 = make_user(db_session, "snap_user")
    now16 = datetime(2026, 10, 5, 16, tzinfo=UTC)
    monkeypatch.setattr("services.quota_service.utcnow", lambda: now16)
    old_reset = datetime(2026, 10, 5, 15, 59)
    sub2 = _add_sub(db_session, u2.id, pro_plan.id, start=datetime(2026, 10, 1), end=datetime(2026, 10, 31, 12))
    _add_quota(
        db_session,
        u2.id,
        period_start=old_reset,
        period_end=old_reset + timedelta(hours=24),
        last_reset_at=old_reset,
        ai_conversations_used=20,
        material_decompositions_used=3,
        monthly_period_start=datetime(2026, 10, 1),
        monthly_period_end=datetime(2026, 11, 1),
    )
    snap2 = quota_service.get_quota_snapshot(db_session, u2.id)
    assert snap2["ai_conversations"]["used"] == 0 and snap2["ai_conversations"]["reset_at"] == datetime(2026, 10, 6, 16, tzinfo=UTC)
    assert snap2["material_decompositions"]["used"] == 3 and snap2["material_decompositions"]["reset_at"] == datetime(2026, 10, 31, 16, tzinfo=UTC)
    db_session.refresh(sub2)
    assert sub2.current_period_end == datetime(2026, 10, 31, 12)


@pytest.mark.unit
def test_stale_second_resets_and_cross_period_refund_guards(db_session, test_user, free_plan, pro_plan, monkeypatch):
    # Stale daily reset preserves new-day consumption.
    old_reset = datetime(2026, 10, 5, 15, 59)
    monkeypatch.setattr("services.quota_service.utcnow", lambda: datetime(2026, 10, 5, 16, tzinfo=UTC))
    quota = _add_quota(db_session, test_user.id, period_start=old_reset, period_end=old_reset + timedelta(hours=24), last_reset_at=old_reset, ai_conversations_used=20)
    with Session(db_session.get_bind(), expire_on_commit=False) as other:
        stale = quota_service.get_user_quota(other, test_user.id)
        assert quota_service.reserve_ai_conversation(db_session, test_user.id) is not None
        assert quota_service._reset_quota_if_needed(other, stale) is False and stale.ai_conversations_used == 1
    db_session.refresh(quota)
    assert quota.ai_conversations_used == 1

    # Stale monthly reset preserves new-month consumption for both upload and decompose.
    for feature in ("material_upload", "material_decompose"):
        u = make_user(db_session, f"stale_{feature}")
        now = datetime(2026, 10, 31, 16, tzinfo=UTC)
        monkeypatch.setattr("services.quota_service.utcnow", lambda _n=now: _n)
        monkeypatch.setattr(quota_service, "get_user_plan", lambda *_, **__: pro_plan)
        q = _add_quota(
            db_session,
            u.id,
            period_start=now,
            period_end=now + timedelta(days=1),
            last_reset_at=now,
            monthly_period_start=datetime(2026, 10, 1),
            monthly_period_end=datetime(2026, 11, 1),
            material_uploads_used=5,
            material_decompositions_used=5,
        )
        _, used_field = FEATURE_QUOTA_MAP[feature]
        with Session(db_session.get_bind(), expire_on_commit=False) as other:
            stale = quota_service.get_user_quota(other, u.id)
            assert quota_service.reserve_feature_quota(db_session, u.id, feature) is not None
            assert quota_service._reset_monthly_quota_if_needed(other, stale) is False
            assert getattr(stale, used_field) == 1
        db_session.refresh(q)
        assert getattr(q, used_field) == 1


@pytest.mark.unit
def test_reservation_period_refund_guards_plan_defaults_and_denied_charge(db_session, test_user, free_plan, pro_plan, monkeypatch):
    # Daily check + reserve share plan defaults (empty -> -1 unlimited; 0 -> denied).
    for features, exp_limit, allowed in (({}, -1, True), ({"ai_conversations_per_day": 0}, 0, False)):
        u = make_user(db_session, f"plan_def_{allowed}")
        now = datetime(2026, 10, 5, 7, tzinfo=UTC)
        monkeypatch.setattr("services.quota_service.utcnow", lambda _n=now: _n)
        pro_plan.features = features
        db_session.add(pro_plan)
        _add_sub(db_session, u.id, pro_plan.id, start=now, end=now + timedelta(days=30))
        q = quota_service.create_default_quota(db_session, u.id)
        q.ai_conversations_used = 10
        db_session.add(q)
        db_session.commit()
        assert quota_service.check_ai_conversation_quota(db_session, u.id) == (allowed, 10, exp_limit)
        assert (quota_service.reserve_ai_conversation(db_session, u.id) is not None) is allowed
        snap = quota_service.get_quota_snapshot(db_session, u.id)
        assert (snap["ai_conversations"]["limit"], snap["ai_conversations"]["used"]) == (exp_limit, 11 if allowed else 10)

    # Denied reservation does not charge.
    u_denied = make_user(db_session, "denied_user")
    monkeypatch.setattr("services.quota_service.utcnow", lambda: datetime(2026, 10, 5, 7, tzinfo=UTC))
    q_d = quota_service.create_default_quota(db_session, u_denied.id)
    q_d.ai_conversations_used = 10
    db_session.add(q_d)
    db_session.commit()
    assert quota_service.reserve_ai_conversation(db_session, u_denied.id) is None
    assert quota_service.reserve_feature_quota(db_session, u_denied.id, "material_decompose") is None
    db_session.refresh(q_d)
    assert (q_d.ai_conversations_used, q_d.material_decompositions_used) == (10, 0)

    # Previous-day reservation cannot refund new day.
    u_day = make_user(db_session, "day_refund_user")
    clock = {"now": datetime(2026, 10, 5, 15, 59, 59, tzinfo=UTC)}
    monkeypatch.setattr("services.quota_service.utcnow", lambda: clock["now"])
    old_p = quota_service.reserve_ai_conversation(db_session, u_day.id)
    assert old_p == datetime(2026, 10, 4, 16, tzinfo=UTC)
    clock["now"] = datetime(2026, 10, 5, 16, tzinfo=UTC)
    new_p = quota_service.reserve_ai_conversation(db_session, u_day.id)
    assert new_p == datetime(2026, 10, 5, 16, tzinfo=UTC)
    assert quota_service.release_ai_conversation(db_session, u_day.id, period_start=old_p) is False
    assert quota_service.get_quota_snapshot(db_session, u_day.id)["ai_conversations"]["used"] == 1
    assert quota_service.release_ai_conversation(db_session, u_day.id, period_start=new_p) is True
    assert quota_service.get_quota_snapshot(db_session, u_day.id)["ai_conversations"]["used"] == 0

    # Previous-month reservation cannot refund new month.
    pro_plan.features = dict(_PRO_FEATURES)
    db_session.add(pro_plan)
    db_session.commit()
    for feature in ("material_upload", "material_decompose"):
        u_m = make_user(db_session, f"month_refund_{feature}")
        clock["now"] = datetime(2026, 10, 31, 15, 59, 59, tzinfo=UTC)
        monkeypatch.setattr(quota_service, "get_user_plan", lambda *_, **__: pro_plan)
        old_m = quota_service.reserve_feature_quota(db_session, u_m.id, feature)
        assert old_m == datetime(2026, 9, 30, 16, tzinfo=UTC)
        clock["now"] = datetime(2026, 10, 31, 16, tzinfo=UTC)
        new_m = quota_service.reserve_feature_quota(db_session, u_m.id, feature)
        assert new_m == datetime(2026, 10, 31, 16, tzinfo=UTC)
        assert quota_service.release_feature_quota(db_session, u_m.id, feature, period_start=old_m) is False
        _, used_field = FEATURE_QUOTA_MAP[feature]
        qm = quota_service.get_user_quota(db_session, u_m.id)
        db_session.refresh(qm)
        assert getattr(qm, used_field) == 1
        assert quota_service.release_feature_quota(db_session, u_m.id, feature, period_start=new_m) is True
        db_session.refresh(qm)
        assert getattr(qm, used_field) == 0
