"""Regression tests for free-account lifetime AI message cap (12) and migration backfill."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlmodel import Session, create_engine

from models.entities import User
from models.subscription import SubscriptionPlan, UserSubscription
from services.quota_service import LifetimeAiQuotaExceeded, QuotaService
from services.subscription.defaults import (
    DEFAULT_FREE_PLAN_FEATURES,
    DEFAULT_PRO_PLAN_FEATURES,
    plan_feature_default,
)
from tests.test_models.test_payment_order_migration import _alembic, _version


def _create_user(session: Session, user_id: str) -> User:
    user = User(
        id=user_id,
        username=f"u_{user_id}",
        email=f"{user_id}@example.com",
        hashed_password="x",
        email_verified=True,
    )
    session.add(user)
    session.commit()
    return user


def _create_plan(session: Session, name: str, features: dict) -> SubscriptionPlan:
    plan = SubscriptionPlan(
        id=f"plan-{name}",
        name=name,
        display_name=name.title(),
        display_name_en=name.title(),
        price_monthly_cents=0 if name == "free" else 4900,
        price_yearly_cents=0 if name == "free" else 49000,
        features=features,
        is_active=True,
    )
    session.add(plan)
    session.commit()
    return plan


def _subscribe(
    session: Session, user_id: str, plan: SubscriptionPlan, *, expired: bool = False
) -> UserSubscription:
    now = datetime.utcnow()
    end = now - timedelta(days=1) if expired else now + timedelta(days=30)
    sub = UserSubscription(
        id=f"sub-{user_id}-{plan.name}",
        user_id=user_id,
        plan_id=plan.id,
        status="active",
        current_period_start=now - timedelta(days=31),
        current_period_end=end,
    )
    session.add(sub)
    session.commit()
    return sub


def test_plan_feature_defaults_preserve_custom_plans_and_fix_free_lifetime() -> None:
    assert DEFAULT_FREE_PLAN_FEATURES["ai_conversations_per_day"] == 3
    assert DEFAULT_FREE_PLAN_FEATURES["ai_conversations_lifetime"] == 12
    assert DEFAULT_PRO_PLAN_FEATURES["ai_conversations_lifetime"] == -1
    assert plan_feature_default("custom_enterprise", "ai_conversations_per_day") == 10
    assert plan_feature_default("custom_enterprise", "ai_conversations_lifetime") == -1


def test_free_lifetime_quota_survives_daily_reset_and_blocks_at_twelve(db_session: Session) -> None:
    qs = QuotaService()
    _create_plan(db_session, "free", {"ai_conversations_per_day": 3})
    user = _create_user(db_session, "free-12")

    # Simulate 4 days × 3 messages = 12 lifetime messages
    for day_idx in range(4):
        for msg_idx in range(3):
            period = qs.reserve_ai_conversation(
                db_session,
                user.id,
                reservation_id=f"res-{day_idx}-{msg_idx}",
            )
            assert period is not None

        # 4th message on the same day is blocked by daily limit (days 0..2) or lifetime limit (day 3)
        if day_idx < 3:
            assert qs.reserve_ai_conversation(db_session, user.id, reservation_id=f"extra-{day_idx}") is None
            # Advance past Beijing midnight so daily counter resets to 0
            db_session.expire_all()
            quota = qs.get_user_quota(db_session, user.id)
            assert quota is not None
            quota.last_reset_at = quota.last_reset_at - timedelta(days=2)
            quota.period_start = quota.period_start - timedelta(days=2)
            quota.period_end = quota.period_end - timedelta(days=2)
            db_session.add(quota)
            db_session.commit()
        else:
            with pytest.raises(LifetimeAiQuotaExceeded) as exc_info:
                qs.reserve_ai_conversation(db_session, user.id, reservation_id="extra-day-3")
            assert exc_info.value.used == 12
            assert exc_info.value.limit == 12

    # Even after a new Beijing day resets daily used to 0, lifetime 12/12 stays blocked
    db_session.expire_all()
    quota = qs.get_user_quota(db_session, user.id)
    assert quota is not None
    quota.last_reset_at = quota.last_reset_at - timedelta(days=2)
    quota.period_start = quota.period_start - timedelta(days=2)
    quota.period_end = quota.period_end - timedelta(days=2)
    db_session.add(quota)
    db_session.commit()

    detail = qs.check_ai_conversation_quota_detail(db_session, user.id)
    assert detail.allowed is False
    assert detail.reason == "lifetime"
    assert detail.used == 0
    assert detail.limit == 3
    assert detail.lifetime_used == 12
    assert detail.lifetime_limit == 12

    allowed, used, limit = qs.check_ai_conversation_quota(db_session, user.id)
    assert (allowed, used, limit) == (False, 12, 12)

    snap = qs.get_quota_snapshot(db_session, user.id)
    assert snap["ai_conversations"]["used"] == 0
    assert snap["ai_conversations"]["limit"] == 3
    assert snap["ai_conversations"]["lifetime_used"] == 12
    assert snap["ai_conversations"]["lifetime_limit"] == 12

    with pytest.raises(LifetimeAiQuotaExceeded):
        qs.reserve_ai_conversation(db_session, user.id, reservation_id="next-day-attempt")


def test_refund_decrements_lifetime_same_day_and_cross_midnight_idempotently(db_session: Session) -> None:
    qs = QuotaService()
    _create_plan(db_session, "free", dict(DEFAULT_FREE_PLAN_FEATURES))
    user = _create_user(db_session, "free-refund")

    # Same-day reserve + refund
    p1 = qs.reserve_ai_conversation(db_session, user.id, client_ip="8.8.8.8", reservation_id="r-same")
    assert p1 is not None
    quota = qs.get_user_quota(db_session, user.id)
    assert quota is not None
    assert quota.ai_conversations_used == 1
    assert quota.ai_conversations_lifetime_used == 1

    assert qs.release_ai_conversation(db_session, user.id, period_start=p1, reservation_id="r-same") is True
    db_session.refresh(quota)
    assert quota.ai_conversations_used == 0
    assert quota.ai_conversations_lifetime_used == 0

    # Reserve on day 1, then simulate midnight rollover before refund arrives
    p2 = qs.reserve_ai_conversation(db_session, user.id, client_ip="8.8.8.8", reservation_id="r-mid")
    assert p2 is not None
    db_session.refresh(quota)
    assert quota.ai_conversations_lifetime_used == 1

    # Simulate the reservation having occurred on yesterday's period before Beijing midnight
    yesterday_period = p2 - timedelta(days=1)
    quota.last_reset_at = quota.last_reset_at - timedelta(days=1)
    quota.period_start = quota.period_start - timedelta(days=1)
    quota.period_end = quota.period_end - timedelta(days=1)
    db_session.add(quota)
    db_session.commit()

    # Cross-midnight refund returns False (today's daily count untouched) but returns the lifetime slot
    assert qs.release_ai_conversation(db_session, user.id, period_start=yesterday_period, reservation_id="r-mid") is False
    db_session.refresh(quota)
    assert quota.ai_conversations_used == 0
    assert quota.ai_conversations_lifetime_used == 0

    # Second call with same reservation_id is idempotent (no negative or double decrement)
    assert qs.release_ai_conversation(db_session, user.id, period_start=yesterday_period, reservation_id="r-mid") is False
    db_session.refresh(quota)
    assert quota.ai_conversations_lifetime_used == 0


def test_pro_usage_does_not_burn_free_lifetime_counter(db_session: Session) -> None:
    qs = QuotaService()
    _create_plan(db_session, "free", dict(DEFAULT_FREE_PLAN_FEATURES))
    pro = _create_plan(db_session, "pro", dict(DEFAULT_PRO_PLAN_FEATURES))
    user = _create_user(db_session, "pro-user")

    # Use 2 free messages first
    for i in range(2):
        assert qs.reserve_ai_conversation(db_session, user.id, reservation_id=f"f-{i}") is not None
    quota = qs.get_user_quota(db_session, user.id)
    assert quota is not None and quota.ai_conversations_lifetime_used == 2

    # Upgrade to Pro and send 5 messages: lifetime_used stays 2
    _subscribe(db_session, user.id, pro, expired=False)
    for i in range(5):
        assert qs.reserve_ai_conversation(db_session, user.id, reservation_id=f"p-{i}") is not None
    db_session.refresh(quota)
    assert quota.ai_conversations_lifetime_used == 2
    snap = qs.get_quota_snapshot(db_session, user.id)
    assert snap["ai_conversations"]["limit"] == -1
    assert snap["ai_conversations"]["lifetime_limit"] == -1


def test_release_midstream_plan_change_preserves_lifetime_accounting(db_session: Session) -> None:
    qs = QuotaService()
    _create_plan(db_session, "free", dict(DEFAULT_FREE_PLAN_FEATURES))
    pro = _create_plan(db_session, "pro", dict(DEFAULT_PRO_PLAN_FEATURES))

    # Case 1: Free user reserves, then upgrades to Pro mid-stream before failure -> MUST refund lifetime slot.
    u1 = _create_user(db_session, "free-to-pro")
    period1 = qs.reserve_ai_conversation(db_session, u1.id, reservation_id="res-f2p")
    assert period1 is not None
    assert qs.get_user_quota(db_session, u1.id).ai_conversations_lifetime_used == 1
    _subscribe(db_session, u1.id, pro, expired=False)
    assert qs.release_ai_conversation(db_session, u1.id, period_start=period1, reservation_id="res-f2p") is True
    assert qs.get_user_quota(db_session, u1.id).ai_conversations_lifetime_used == 0

    # Case 2: Pro user (who had 3 historical free msgs) reserves as Pro, then Pro expires mid-stream
    # before failure -> MUST NOT decrement prior lifetime count.
    u2 = _create_user(db_session, "pro-to-free")
    for i in range(3):
        assert qs.reserve_ai_conversation(db_session, u2.id, reservation_id=f"hist-{i}") is not None
    sub2 = _subscribe(db_session, u2.id, pro, expired=False)
    period2 = qs.reserve_ai_conversation(db_session, u2.id, reservation_id="res-p2f")
    assert period2 is not None
    assert qs.get_user_quota(db_session, u2.id).ai_conversations_lifetime_used == 3
    sub2.status = "past_due"
    sub2.current_period_end = datetime(2020, 1, 1)
    db_session.add(sub2)
    db_session.commit()
    assert qs.release_ai_conversation(db_session, u2.id, period_start=period2, reservation_id="res-p2f") is True
    assert qs.get_user_quota(db_session, u2.id).ai_conversations_lifetime_used == 3


def test_migration_20261129_backfills_messages_and_archive_and_downgrades() -> None:
    from tests._pg_test_utils import isolated_pg_database_url, to_psycopg_sqlalchemy_url

    with isolated_pg_database_url() as db_url:
        engine = create_engine(to_psycopg_sqlalchemy_url(db_url))
        try:
            with engine.begin() as conn:
                conn.execute(sa.text('CREATE TABLE "user" (id TEXT PRIMARY KEY)'))
                conn.execute(
                    sa.text(
                        """
                        CREATE TABLE subscription_plan (
                            id TEXT PRIMARY KEY,
                            name TEXT NOT NULL,
                            features JSON,
                            updated_at TIMESTAMP
                        )
                        """
                    )
                )
                conn.execute(
                    sa.text(
                        """
                        CREATE TABLE usage_quota (
                            id TEXT PRIMARY KEY,
                            user_id TEXT NOT NULL UNIQUE,
                            period_start TIMESTAMP,
                            period_end TIMESTAMP,
                            ai_conversations_used INTEGER NOT NULL DEFAULT 0,
                            last_reset_at TIMESTAMP,
                            material_uploads_used INTEGER NOT NULL DEFAULT 0,
                            material_decompositions_used INTEGER NOT NULL DEFAULT 0,
                            skill_creates_used INTEGER NOT NULL DEFAULT 0,
                            inspiration_copies_used INTEGER NOT NULL DEFAULT 0,
                            material_trial_charged_units INTEGER NOT NULL DEFAULT 0,
                            monthly_period_start TIMESTAMP,
                            monthly_period_end TIMESTAMP,
                            created_at TIMESTAMP,
                            updated_at TIMESTAMP
                        )
                        """
                    )
                )
                conn.execute(
                    sa.text("CREATE TABLE chat_session (id TEXT PRIMARY KEY, user_id TEXT NOT NULL)")
                )
                conn.execute(
                    sa.text("CREATE TABLE chat_message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL)")
                )
                conn.execute(
                    sa.text("CREATE TABLE chat_message_archive (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL)")
                )
                conn.execute(
                    sa.text("INSERT INTO subscription_plan VALUES ('p-free', 'free', '{\"ai_conversations_per_day\": 3}', CURRENT_TIMESTAMP)")
                )
                conn.execute(
                    sa.text("INSERT INTO subscription_plan VALUES ('p-pro', 'pro', '{\"ai_conversations_per_day\": -1}', CURRENT_TIMESTAMP)")
                )
                for uid in ("u-heavy", "u-inflight", "u-legacy-no-quota"):
                    conn.execute(sa.text('INSERT INTO "user" VALUES (:uid)'), {"uid": uid})
                conn.execute(
                    sa.text(
                        "INSERT INTO usage_quota (id, user_id, ai_conversations_used) VALUES ('q1', 'u-heavy', 2)"
                    )
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO usage_quota (id, user_id, ai_conversations_used) VALUES ('q2', 'u-inflight', 3)"
                    )
                )
                conn.execute(sa.text("INSERT INTO chat_session VALUES ('s1', 'u-heavy')"))
                for i in range(10):
                    conn.execute(sa.text(f"INSERT INTO chat_message VALUES ('m{i}', 's1', 'user')"))
                conn.execute(sa.text("INSERT INTO chat_message VALUES ('ma', 's1', 'assistant')"))
                for i in range(5):
                    conn.execute(sa.text(f"INSERT INTO chat_message_archive VALUES ('a{i}', 's1', 'user')"))
                # Legacy user who sent 14 messages before usage_quota row existed
                conn.execute(sa.text("INSERT INTO chat_session VALUES ('s-legacy', 'u-legacy-no-quota')"))
                for i in range(14):
                    conn.execute(sa.text(f"INSERT INTO chat_message VALUES ('ml{i}', 's-legacy', 'user')"))

            _alembic(db_url, "stamp", "20261126_000000")
            _alembic(db_url, "upgrade", "20261129_000000")

            with engine.connect() as conn:
                assert _version(engine) == "20261129_000000"
                heavy_used = conn.execute(
                    sa.text("SELECT ai_conversations_lifetime_used FROM usage_quota WHERE user_id = 'u-heavy'")
                ).scalar_one()
                inflight_used = conn.execute(
                    sa.text("SELECT ai_conversations_lifetime_used FROM usage_quota WHERE user_id = 'u-inflight'")
                ).scalar_one()
                legacy_row = conn.execute(
                    sa.text(
                        "SELECT ai_conversations_lifetime_used, ai_conversations_used, period_start, period_end "
                        "FROM usage_quota WHERE user_id = 'u-legacy-no-quota'"
                    )
                ).one()
                free_features = conn.execute(
                    sa.text("SELECT features FROM subscription_plan WHERE name = 'free'")
                ).scalar_one()
                pro_features = conn.execute(
                    sa.text("SELECT features FROM subscription_plan WHERE name = 'pro'")
                ).scalar_one()

                # 10 active + 5 archived user msgs = 15 (assistant msg ignored)
                assert heavy_used == 15
                # No chat rows yet, so falls back to current daily ai_conversations_used = 3
                assert inflight_used == 3
                # Legacy user without prior usage_quota row is backfilled with 14 lifetime msgs & valid bounds
                assert legacy_row[0] == 14
                assert legacy_row[1] == 0
                assert legacy_row[2] is not None and legacy_row[3] is not None
                assert '"ai_conversations_lifetime": 12' in str(free_features) or (
                    isinstance(free_features, dict) and free_features["ai_conversations_lifetime"] == 12
                )
                assert "ai_conversations_lifetime" not in str(pro_features)

            _alembic(db_url, "downgrade", "20261126_000000")
            with engine.connect() as conn:
                assert _version(engine) == "20261126_000000"
                cols = [c["name"] for c in sa.inspect(conn).get_columns("usage_quota")]
                assert "ai_conversations_lifetime_used" not in cols
                free_after = conn.execute(
                    sa.text("SELECT features FROM subscription_plan WHERE name = 'free'")
                ).scalar_one()
                assert "ai_conversations_lifetime" not in str(free_after)
        finally:
            engine.dispose()
