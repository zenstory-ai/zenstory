"""Pro renewal reminders: who gets one, on which Beijing day, and only once."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
from sqlmodel import Session, select

from models import User
from models.payment import PaymentOrder
from models.subscription import SubscriptionHistory, SubscriptionPlan, UsageQuota, UserSubscription
from models.user_preference import UserPreference
from services.core.auth_service import hash_password
from services.infra import email_client
from services.subscription.renewal_reminder_service import (
    RENEWAL_REMINDER_ACTION,
    send_due_renewal_reminders,
)

# 11:00 on 2026-11-04 in Beijing: reminders go to Pro ending on 11-07 and Pro
# that ended on 11-03 (Beijing dates).
NOW = datetime(2026, 11, 4, 3, 0)
APP = "https://app.example.com"


@pytest.fixture
def sender(monkeypatch):
    monkeypatch.setattr(email_client, "RESEND_API_KEY", "mock-only")
    send = MagicMock(return_value={"id": "mock-delivery"})
    monkeypatch.setattr(email_client.resend.Emails, "send", send)
    return send


@pytest.fixture
def pro(db_session: Session) -> SubscriptionPlan:
    plan = SubscriptionPlan(name="pro", display_name="Pro", price_monthly_cents=4900, features={})
    db_session.add(plan)
    db_session.commit()
    return plan


def author(
    db_session: Session,
    plan: SubscriptionPlan,
    name: str,
    period_end: datetime,
    *,
    status: str = "active",
    paid: bool = True,
    superuser: bool = False,
    language: str | None = None,
    lifetime_used: int | None = None,
    email: str | None = None,
) -> User:
    user = User(
        username=name,
        email=email or f"{name}@example.com",
        hashed_password=hash_password("password123"),
        email_verified=True,
        is_superuser=superuser,
    )
    db_session.add(user)
    db_session.commit()
    db_session.add(
        UserSubscription(
            user_id=user.id,
            plan_id=plan.id,
            status=status,
            current_period_start=datetime(2026, 10, 1),
            current_period_end=period_end,
        )
    )
    if paid:
        db_session.add(
            PaymentOrder(
                out_trade_no=f"order-{name}"[:32],
                user_id=user.id,
                plan_name="pro",
                plan_display_name="Pro",
                product_name="ZenStory Pro",
                cycle="month",
                amount_cents=4900,
                duration_days=30,
                payment_method="alipay",
                status="paid",
            )
        )
    if language:
        db_session.add(UserPreference(user_id=user.id, ui_language=language))
    if lifetime_used is not None:
        db_session.add(
            UsageQuota(
                user_id=user.id,
                period_start=datetime(2026, 10, 1),
                period_end=datetime(2026, 11, 1),
                ai_conversations_used=0,
                ai_conversations_lifetime_used=lifetime_used,
            )
        )
    db_session.commit()
    return user


def recipients(send: MagicMock) -> dict[str, dict]:
    return {call.args[0]["to"][0]: call.args[0] for call in send.call_args_list}


def run(db_session: Session, **kwargs):
    return send_due_renewal_reminders(db_session, frontend_url=APP, now=NOW, **kwargs)


def test_reminds_paying_authors_three_days_before_and_one_day_after_expiry(db_session, pro, sender):
    # 00:30 on 11-07 in Beijing is still 11-06 in UTC.
    author(db_session, pro, "ends_soon", datetime(2026, 11, 6, 16, 30))
    author(db_session, pro, "ended", datetime(2026, 11, 3, 4, 0), status="expired")
    author(db_session, pro, "ended_not_yet_marked", datetime(2026, 11, 3, 10, 0))
    author(db_session, pro, "ends_later", datetime(2026, 11, 8, 4, 0))
    author(db_session, pro, "code_only", datetime(2026, 11, 7, 4, 0), paid=False)
    author(db_session, pro, "staff", datetime(2026, 11, 7, 4, 0), superuser=True)
    author(db_session, pro, "revoked", datetime(2026, 11, 3, 4, 0), status="cancelled")

    result = run(db_session)

    sent = recipients(sender)
    assert set(sent) == {
        "ends_soon@example.com",
        "ended@example.com",
        "ended_not_yet_marked@example.com",
    }
    assert result.stages["before_expiry"].sent == 1
    assert result.stages["after_expiry"].sent == 2
    before = sent["ends_soon@example.com"]
    assert before["subject"] == "你的 ZenStory Pro 将在11月7日到期"
    assert f"{APP}/dashboard/billing?plan=pro&amp;source=renewal_email" in before["html"]
    assert before["reply_to"] == email_client.RENEWAL_REPLY_TO


def test_each_reminder_is_sent_once_and_a_renewal_cancels_it(db_session, pro, sender):
    author(db_session, pro, "ends_soon", datetime(2026, 11, 7, 4, 0))
    renewed = author(db_session, pro, "renewed", datetime(2026, 11, 7, 4, 0))
    subscription = db_session.exec(
        select(UserSubscription).where(UserSubscription.user_id == renewed.id)
    ).one()
    subscription.current_period_end = datetime(2026, 12, 7, 4, 0)
    db_session.add(subscription)
    db_session.commit()

    run(db_session)
    second = run(db_session)

    assert list(recipients(sender)) == ["ends_soon@example.com"]
    assert sender.call_count == 1
    assert second.stages["before_expiry"].already_sent == 1


def test_failed_delivery_is_recorded_and_not_retried(db_session, pro, sender):
    sender.side_effect = RuntimeError("provider down")
    user = author(db_session, pro, "ends_soon", datetime(2026, 11, 7, 4, 0))

    first = run(db_session)
    second = run(db_session)

    assert first.stages["before_expiry"].failed == 1
    assert second.stages["before_expiry"].already_sent == 1
    assert sender.call_count == 1
    claim = db_session.exec(
        select(SubscriptionHistory).where(
            SubscriptionHistory.user_id == user.id,
            SubscriptionHistory.action == RENEWAL_REMINDER_ACTION,
        )
    ).one()
    assert claim.event_metadata == {"stage": "before_expiry", "delivered": False}


def test_dry_run_counts_without_sending_or_claiming(db_session, pro, sender):
    author(db_session, pro, "ends_soon", datetime(2026, 11, 7, 4, 0))

    result = run(db_session, dry_run=True)

    assert result.stages["before_expiry"].due == 1
    sender.assert_not_called()
    assert db_session.exec(
        select(SubscriptionHistory).where(SubscriptionHistory.action == RENEWAL_REMINDER_ACTION)
    ).all() == []


def test_english_readers_get_the_english_email(db_session, pro, sender):
    author(db_session, pro, "reader", datetime(2026, 11, 7, 4, 0), language="en")

    run(db_session)

    assert sender.call_args.args[0]["subject"] == "Your ZenStory Pro ends on November 7"


def test_null_ui_language_infers_english_for_usd_creem_orders_and_keeps_zh_for_cny(db_session, pro, sender):
    usd_user = author(db_session, pro, "usd_buyer", datetime(2026, 11, 7, 4, 0), paid=False, language=None)
    db_session.add(
        PaymentOrder(
            out_trade_no="order-usd-creem-1",
            user_id=usd_user.id,
            plan_name="pro",
            plan_display_name="Pro",
            product_name="ZenStory Pro",
            cycle="month",
            amount_cents=999,
            currency="USD",
            provider="creem",
            duration_days=30,
            payment_method="card",
            status="paid",
        )
    )
    zh_pref_usd = author(db_session, pro, "zh_pref_usd", datetime(2026, 11, 7, 4, 0), paid=False, language="zh")
    db_session.add(
        PaymentOrder(
            out_trade_no="order-usd-creem-2",
            user_id=zh_pref_usd.id,
            plan_name="pro",
            plan_display_name="Pro",
            product_name="ZenStory Pro",
            cycle="month",
            amount_cents=999,
            currency="USD",
            provider="creem",
            duration_days=30,
            payment_method="card",
            status="paid",
        )
    )
    author(db_session, pro, "legacy_cny", datetime(2026, 11, 7, 4, 0), paid=True, language=None)
    db_session.commit()

    run(db_session)

    sent = recipients(sender)
    assert sent["usd_buyer@example.com"]["subject"] == "Your ZenStory Pro ends on November 7"
    # Saved ui_language takes priority over order currency.
    assert sent["zh_pref_usd@example.com"]["subject"] == "你的 ZenStory Pro 将在11月7日到期"
    # Legacy CNY/Alipay orders with NULL ui_language stay Chinese.
    assert sent["legacy_cny@example.com"]["subject"] == "你的 ZenStory Pro 将在11月7日到期"


def test_exhausted_lifetime_cap_copy_never_promises_three_free_messages_per_day(db_session, pro, sender):
    author(db_session, pro, "zh_before", datetime(2026, 11, 7, 4, 0), language="zh", lifetime_used=64)
    author(db_session, pro, "zh_after", datetime(2026, 11, 3, 4, 0), status="expired", language="zh", lifetime_used=12)
    author(db_session, pro, "en_before", datetime(2026, 11, 7, 4, 0), language="en", lifetime_used=20)
    author(db_session, pro, "en_after", datetime(2026, 11, 3, 4, 0), status="expired", language="en", lifetime_used=12)

    run(db_session)

    sent = recipients(sender)
    for key in ("zh_before@example.com", "zh_after@example.com"):
        html = sent[key]["html"]
        assert "每天可以发 3 条" not in html
        assert "¥5" not in html and "5 元" not in html
        assert "免费 AI 消息体验额度" in html
        assert "打开和编辑" in html
        assert "不限条数" in html

    for key in ("en_before@example.com", "en_after@example.com"):
        html = sent[key]["html"]
        assert "3 AI messages a day" not in html
        assert "¥5" not in html and "backstop" not in html.lower()
        assert "Free AI message trial" in html
        assert "open and edit" in html
        assert "unlimited AI messages" in html


def test_remaining_lifetime_cap_copy_states_remaining_trial_and_cap(db_session, pro, sender):
    author(db_session, pro, "zh_mid", datetime(2026, 11, 7, 4, 0), language="zh", lifetime_used=5)
    author(db_session, pro, "zh_low", datetime(2026, 11, 3, 4, 0), status="expired", language="zh", lifetime_used=11)
    author(db_session, pro, "en_mid", datetime(2026, 11, 7, 4, 0), language="en", lifetime_used=5)
    author(db_session, pro, "en_one", datetime(2026, 11, 3, 4, 0), status="expired", language="en", lifetime_used=11)

    run(db_session)

    sent = recipients(sender)
    assert "还剩 7 条免费 AI 体验消息（每天最多 3 条，免费版共 12 条上限）" in sent["zh_mid@example.com"]["html"]
    assert "仅剩 1 条免费 AI 体验消息（免费版共 12 条上限）" in sent["zh_low@example.com"]["html"]
    assert "7 free trial AI messages left (up to 3 a day, 12 total)" in sent["en_mid@example.com"]["html"]
    assert "1 free trial AI message left (12 total)" in sent["en_one@example.com"]["html"]


def test_bounded_catchup_window_catches_missed_days_without_duplicating_or_spamming_old_cohorts(db_session, pro, sender):
    # Today is 2026-11-04 BJT.
    # before_expiry window: 11-05 (D-1), 11-06 (D-2), 11-07 (D-3). Excluded: 11-04 (D-0), 11-08 (D-4).
    author(db_session, pro, "d_minus_4", datetime(2026, 11, 8, 4, 0))
    author(db_session, pro, "d_minus_3", datetime(2026, 11, 7, 4, 0))
    author(db_session, pro, "d_minus_2", datetime(2026, 11, 6, 4, 0))
    author(db_session, pro, "d_minus_1", datetime(2026, 11, 5, 4, 0))
    author(db_session, pro, "d_zero", datetime(2026, 11, 4, 4, 0))
    # after_expiry window: 11-01 (D+3), 11-02 (D+2), 11-03 (D+1). Excluded: 10-31 (D+4).
    author(db_session, pro, "d_plus_1", datetime(2026, 11, 3, 4, 0), status="expired")
    author(db_session, pro, "d_plus_2", datetime(2026, 11, 2, 4, 0), status="expired")
    author(db_session, pro, "d_plus_3", datetime(2026, 11, 1, 4, 0), status="expired")
    author(db_session, pro, "d_plus_4", datetime(2026, 10, 31, 4, 0), status="expired")

    first = run(db_session)

    sent = recipients(sender)
    assert set(sent) == {
        "d_minus_3@example.com",
        "d_minus_2@example.com",
        "d_minus_1@example.com",
        "d_plus_1@example.com",
        "d_plus_2@example.com",
        "d_plus_3@example.com",
    }
    assert first.stages["before_expiry"].sent == 3
    assert first.stages["after_expiry"].sent == 3

    # Next Beijing day (2026-11-05): d_minus_3 and d_minus_2 are still inside the
    # 1..3 day before_expiry window, but their per-period claims prevent resends.
    # d_minus_4 enters at D-3 and d_zero enters after_expiry at D+1.
    sender.reset_mock()
    next_day = send_due_renewal_reminders(db_session, frontend_url=APP, now=NOW + timedelta(days=1))
    next_sent = recipients(sender)
    assert set(next_sent) == {"d_minus_4@example.com", "d_zero@example.com"}
    assert next_day.stages["before_expiry"].sent == 1
    assert next_day.stages["before_expiry"].already_sent == 2
    assert next_day.stages["after_expiry"].sent == 1
    assert next_day.stages["after_expiry"].already_sent == 2


def test_invalid_recipient_email_fails_cleanly_without_aborting_remaining_batch(db_session, pro, sender):
    author(db_session, pro, "bad_addr", datetime(2026, 11, 7, 2, 0), email="not-an-email")
    author(db_session, pro, "good_addr", datetime(2026, 11, 7, 4, 0))

    result = run(db_session)

    assert result.stages["before_expiry"].failed == 1
    assert result.stages["before_expiry"].sent == 1
    assert list(recipients(sender)) == ["good_addr@example.com"]
