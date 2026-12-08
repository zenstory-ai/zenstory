"""Regression tests for non-Chinese locale DeepSeek routing (7 non-zh locales including ``en``,
Free + Creem USD Pro gate, durable session stickiness in ChatMessage metadata, mid-session
CNY Pro revocation, and symmetric failover).
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlmodel import Session, select

from agent.core import llm_failover, llm_providers
from agent.core.locale_routing import (
    LLM_PROVIDER_ROUTE_METADATA_KEY,
    MINOR_LOCALE_DEEPSEEK_LANGUAGES,
    is_minor_locale_for_deepseek,
    is_user_eligible_for_minor_locale_deepseek,
    resolve_session_provider_route,
)
from config.datetime_utils import utcnow
from core.i18n import resolve_accept_language
from models import ChatMessage, ChatSession, Project, User
from models.payment import PaymentOrder
from models.subscription import SubscriptionHistory, SubscriptionPlan, UserSubscription


def _make_user(db_session: Session, suffix: str) -> User:
    user = User(
        id=str(uuid.uuid4()),
        username=f"route_{suffix}_{uuid.uuid4().hex[:6]}",
        email=f"route-{suffix}-{uuid.uuid4().hex[:6]}@example.com",
        hashed_password="hashed",
        email_verified=True,
    )
    db_session.add(user)
    db_session.flush()
    return user


def _ensure_plan(db_session: Session, name: str) -> SubscriptionPlan:
    plan = db_session.exec(select(SubscriptionPlan).where(SubscriptionPlan.name == name)).first()
    if plan is not None:
        return plan
    plan = SubscriptionPlan(
        name=name,
        display_name=name.upper(),
        display_name_en=name.upper(),
        price_monthly_cents=0 if name == "free" else 3900,
        price_yearly_cents=0 if name == "free" else 39000,
        features={},
        is_active=True,
    )
    db_session.add(plan)
    db_session.flush()
    return plan


def _grant_pro(
    db_session: Session,
    user: User,
    *,
    source: str | None,
    currency: str | None = None,
    order_provider: str | None = None,
    order_status: str = "paid",
    expired: bool = False,
    write_history: bool = True,
    created_offset_s: int = 0,
) -> PaymentOrder | None:
    pro_plan = _ensure_plan(db_session, "pro")
    now = utcnow() + timedelta(seconds=created_offset_s)
    end = now - timedelta(days=1) if expired else now + timedelta(days=30)

    existing = db_session.exec(select(UserSubscription).where(UserSubscription.user_id == user.id)).first()
    if existing is None:
        existing = UserSubscription(
            user_id=user.id,
            plan_id=pro_plan.id,
            status="active",
            current_period_start=now,
            current_period_end=end,
        )
        db_session.add(existing)
    else:
        existing.plan_id = pro_plan.id
        existing.status = "active"
        existing.current_period_start = now
        existing.current_period_end = end
        db_session.add(existing)

    order: PaymentOrder | None = None
    if order_provider is not None:
        order = PaymentOrder(
            out_trade_no=f"order_{uuid.uuid4().hex[:12]}",
            user_id=user.id,
            plan_name="pro",
            plan_display_name="Pro",
            product_name="ZenStory Pro Monthly",
            cycle="monthly",
            duration_days=30,
            amount_cents=1990 if currency == "USD" else 3900,
            currency=currency or ("USD" if order_provider == "creem" else "CNY"),
            provider=order_provider,
            payment_method="card" if order_provider == "creem" else "alipay",
            status=order_status,
            fulfillment_status="succeeded" if order_status == "paid" else "pending",
            paid_at=now if order_status == "paid" else None,
            created_at=now,
        )
        db_session.add(order)
        db_session.flush()

    if write_history:
        meta: dict[str, str] = {}
        if source:
            meta["source"] = source
        if currency:
            meta["currency"] = currency
        if order is not None:
            meta["payment_order_id"] = order.id
        db_session.add(
            SubscriptionHistory(
                user_id=user.id,
                action="upgraded",
                plan_name="pro",
                start_date=now,
                end_date=end,
                event_metadata=meta,
                created_at=now,
            )
        )
    db_session.commit()
    return order


def _configure_minimax_primary_deepseek_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "minimax")
    monkeypatch.setenv("LLM_PRIMARY_MODEL", "MiniMax-M3.1-Flash")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-minimax-test")
    monkeypatch.setenv("LLM_BACKUP_PROVIDER", "deepseek")
    monkeypatch.setenv("LLM_BACKUP_MODEL", "deepseek-flash")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek-test")
    monkeypatch.delenv("MINIMAX_SECONDARY_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MINOR_LOCALE_DEEPSEEK_ENABLED", raising=False)
    llm_failover.reset_failover_state()


@pytest.mark.unit
@pytest.mark.parametrize(
    "lang",
    [*sorted(MINOR_LOCALE_DEEPSEEK_LANGUAGES), "en-US", "en-GB", "vi-VN", "pt-BR", "es-MX", "id-ID"],
)
def test_minor_locales_allowed_for_deepseek(lang: str):
    assert is_minor_locale_for_deepseek(lang) is True


@pytest.mark.unit
@pytest.mark.parametrize("lang", ["zh", "zh-CN", "zh-TW", "zh-HK", "", None, "fr", "ru"])
def test_chinese_and_unknown_locales_excluded_from_deepseek(lang: str | None):
    assert is_minor_locale_for_deepseek(lang) is False


@pytest.mark.unit
@pytest.mark.parametrize("header", ["ru-RU,ru;q=0.9", "fr-FR,fr;q=0.9", "bn-BD,bn;q=0.9", "en-US,en;q=0.9"])
def test_unsupported_foreign_accept_language_fallback_routes_to_deepseek(header: str):
    resolved = resolve_accept_language(header)
    assert resolved == "en"
    assert is_minor_locale_for_deepseek(resolved) is True


@pytest.mark.unit
def test_user_eligibility_matrix_blocks_cny_and_non_usd_pro(db_session: Session):
    # 1. Free user (no subscription row) -> eligible
    free_user = _make_user(db_session, "free")
    db_session.commit()
    assert is_user_eligible_for_minor_locale_deepseek(db_session, free_user.id) is True

    # 2. Creem USD Pro -> eligible
    usd_pro = _make_user(db_session, "usd_pro")
    _grant_pro(db_session, usd_pro, source="creem", currency="USD", order_provider="creem")
    assert is_user_eligible_for_minor_locale_deepseek(db_session, usd_pro.id) is True

    # 3. Zpay CNY Pro -> BLOCKED
    cny_pro = _make_user(db_session, "cny_pro")
    _grant_pro(db_session, cny_pro, source="zpay", currency="CNY", order_provider="zpay")
    assert is_user_eligible_for_minor_locale_deepseek(db_session, cny_pro.id) is False

    # 4. Redemption-code Pro -> BLOCKED
    redeem_pro = _make_user(db_session, "redeem_pro")
    _grant_pro(db_session, redeem_pro, source="redemption_code")
    assert is_user_eligible_for_minor_locale_deepseek(db_session, redeem_pro.id) is False

    # 5. Admin-granted Pro -> BLOCKED
    admin_pro = _make_user(db_session, "admin_pro")
    _grant_pro(db_session, admin_pro, source="admin_update")
    assert is_user_eligible_for_minor_locale_deepseek(db_session, admin_pro.id) is False

    # 6. Historical Creem USD superseded by newer Zpay CNY renewal -> BLOCKED
    switched_to_cny = _make_user(db_session, "usd_to_cny")
    _grant_pro(db_session, switched_to_cny, source="creem", currency="USD", order_provider="creem", created_offset_s=-60)
    _grant_pro(db_session, switched_to_cny, source="zpay", currency="CNY", order_provider="zpay", created_offset_s=60)
    assert is_user_eligible_for_minor_locale_deepseek(db_session, switched_to_cny.id) is False

    # 7. Historical Zpay CNY superseded by newer Creem USD upgrade -> eligible
    switched_to_usd = _make_user(db_session, "cny_to_usd")
    _grant_pro(db_session, switched_to_usd, source="zpay", currency="CNY", order_provider="zpay", created_offset_s=-60)
    _grant_pro(db_session, switched_to_usd, source="creem", currency="USD", order_provider="creem", created_offset_s=60)
    assert is_user_eligible_for_minor_locale_deepseek(db_session, switched_to_usd.id) is True

    # 8. Refunded Creem order -> BLOCKED
    refunded_usd = _make_user(db_session, "refunded_usd")
    _grant_pro(
        db_session,
        refunded_usd,
        source="creem",
        currency="USD",
        order_provider="creem",
        order_status="refunded",
    )
    assert is_user_eligible_for_minor_locale_deepseek(db_session, refunded_usd.id) is False

    # 9. Expired Zpay CNY Pro -> back to Free -> eligible
    expired_cny = _make_user(db_session, "expired_cny")
    _grant_pro(db_session, expired_cny, source="zpay", currency="CNY", order_provider="zpay", expired=True)
    assert is_user_eligible_for_minor_locale_deepseek(db_session, expired_cny.id) is True

    # 10. Legacy Pro without SubscriptionHistory falls back to latest paid PaymentOrder
    legacy_usd = _make_user(db_session, "legacy_usd")
    _grant_pro(db_session, legacy_usd, source=None, currency="USD", order_provider="creem", write_history=False)
    assert is_user_eligible_for_minor_locale_deepseek(db_session, legacy_usd.id) is True

    legacy_cny = _make_user(db_session, "legacy_cny")
    _grant_pro(db_session, legacy_cny, source=None, currency="CNY", order_provider="zpay", write_history=False)
    assert is_user_eligible_for_minor_locale_deepseek(db_session, legacy_cny.id) is False


@pytest.mark.unit
def test_session_stickiness_and_mid_session_cny_pro_revocation(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_minimax_primary_deepseek_backup(monkeypatch)
    user = _make_user(db_session, "sticky")
    project = Project(id=str(uuid.uuid4()), name="Sticky Project", owner_id=user.id)
    db_session.add(project)
    db_session.flush()
    chat_session = ChatSession(id=str(uuid.uuid4()), user_id=user.id, project_id=project.id, title="Chat")
    db_session.add(chat_session)
    db_session.commit()

    # Turn 1 (Free + vi): routes to deepseek
    pref, route = resolve_session_provider_route(
        db_session,
        session_id=chat_session.id,
        user_id=user.id,
        language="vi",
    )
    assert (pref, route) == ("deepseek", "deepseek")

    # Persist Turn 1 assistant metadata
    db_session.add(
        ChatMessage(
            session_id=chat_session.id,
            role="assistant",
            content="Xin chào",
            message_metadata=json.dumps({LLM_PROVIDER_ROUTE_METADATA_KEY: route}),
        )
    )
    db_session.commit()

    # Turn 2 (Free, UI switched to zh mid-session): preserves deepseek pin for prompt cache stickiness
    pref2, route2 = resolve_session_provider_route(
        db_session,
        session_id=chat_session.id,
        user_id=user.id,
        language="zh",
    )
    assert (pref2, route2) == ("deepseek", "deepseek")

    # User upgrades to Zpay CNY Pro mid-session -> DeepSeek is IMMEDIATELY revoked
    _grant_pro(db_session, user, source="zpay", currency="CNY", order_provider="zpay")
    pref3, route3 = resolve_session_provider_route(
        db_session,
        session_id=chat_session.id,
        user_id=user.id,
        language="vi",
    )
    assert (pref3, route3) == (None, "minimax")

    # Separate session started in zh (Free) pins minimax and stays minimax even if UI toggles to vi
    free2 = _make_user(db_session, "sticky_zh")
    proj2 = Project(id=str(uuid.uuid4()), name="ZH Project", owner_id=free2.id)
    db_session.add(proj2)
    db_session.flush()
    sess2 = ChatSession(id=str(uuid.uuid4()), user_id=free2.id, project_id=proj2.id, title="Chat 2")
    db_session.add(sess2)
    db_session.commit()

    assert resolve_session_provider_route(
        db_session, session_id=sess2.id, user_id=free2.id, language="zh"
    ) == (None, "minimax")
    db_session.add(
        ChatMessage(
            session_id=sess2.id,
            role="assistant",
            content="你好",
            message_metadata=json.dumps({LLM_PROVIDER_ROUTE_METADATA_KEY: "minimax"}),
        )
    )
    db_session.commit()
    assert resolve_session_provider_route(
        db_session, session_id=sess2.id, user_id=free2.id, language="vi"
    ) == (None, "minimax")


@pytest.mark.unit
def test_kill_switch_and_single_provider_staging_noop(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_minimax_primary_deepseek_backup(monkeypatch)
    user = _make_user(db_session, "envcheck")
    db_session.commit()

    monkeypatch.setenv("LLM_MINOR_LOCALE_DEEPSEEK_ENABLED", "false")
    assert resolve_session_provider_route(
        db_session, session_id="s-disabled", user_id=user.id, language="vi"
    ) == (None, None)

    monkeypatch.setenv("LLM_MINOR_LOCALE_DEEPSEEK_ENABLED", "true")
    monkeypatch.delenv("LLM_BACKUP_PROVIDER", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert resolve_session_provider_route(
        db_session, session_id="s-single", user_id=user.id, language="vi"
    ) == (None, None)


@pytest.mark.unit
def test_ordered_providers_respects_preferred_provider_and_fails_over_symmetrically(
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_minimax_primary_deepseek_backup(monkeypatch)

    # Default order: minimax primary -> deepseek backup
    default_order = llm_failover.ordered_providers("sess-default")
    assert [p.name for p in default_order] == ["minimax", "deepseek"]

    # Preferred deepseek: deepseek backup first -> minimax primary fallback
    ds_order = llm_failover.ordered_providers("sess-vi", preferred_provider="deepseek")
    assert [p.name for p in ds_order] == ["deepseek", "minimax"]

    # If DeepSeek fails pre-output, record_failure pins transient slot to primary (minimax)
    llm_failover.record_failure(ds_order[0], "sess-vi", RuntimeError("deepseek 503"))
    after_failure = llm_failover.ordered_providers("sess-vi", preferred_provider="deepseek")
    assert [p.name for p in after_failure] == ["minimax", "deepseek"]

    # Fresh session when backup (deepseek) circuit opens also falls back to minimax
    llm_failover.reset_failover_state()
    ds_provider = llm_providers.configured_providers()[1]
    for _ in range(llm_failover.LLM_CIRCUIT_FAILURE_THRESHOLD):
        llm_failover.record_failure(ds_provider, None, RuntimeError("deepseek outage"))
    circuit_order = llm_failover.ordered_providers("sess-fresh-vi", preferred_provider="deepseek")
    assert [p.name for p in circuit_order] == ["minimax", "deepseek"]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.usefixtures("writing_prompt_configs", "shell_engine")
@pytest.mark.parametrize(
    ("is_cny_pro", "lang", "expected_pref", "expected_route"),
    [
        (False, "vi", "deepseek", "deepseek"),
        (False, "en", "deepseek", "deepseek"),
        (False, "zh", None, "minimax"),
        (False, "zh-TW", None, "minimax"),
        (True, "vi", None, "minimax"),
        (True, "en", None, "minimax"),
    ],
)
async def test_process_stream_threads_preferred_provider_and_persists_route(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    is_cny_pro: bool,
    lang: str,
    expected_pref: str | None,
    expected_route: str,
):
    from agent.core.workflow_events import StreamEvent, StreamEventType
    from agent.service import AgentService

    _configure_minimax_primary_deepseek_backup(monkeypatch)
    user = _make_user(db_session, f"stream_{lang}_{int(is_cny_pro)}")
    if is_cny_pro:
        _grant_pro(db_session, user, source="zpay", currency="CNY", order_provider="zpay")
    project = Project(id=str(uuid.uuid4()), name="Routing Stream Project", owner_id=user.id)
    db_session.add(project)
    db_session.commit()

    service = AgentService()
    captured: dict[str, object] = {}

    def _fresh_session() -> Session:
        return Session(db_session.get_bind())

    async def fake_loop_stream(state, *_args, **_kwargs):
        req_ctx = state.get("request_context")
        captured["preferred_provider"] = getattr(req_ctx, "preferred_provider", None)
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": "OK"})
        yield StreamEvent(
            type=StreamEventType.MESSAGE_END,
            data={"stop_reason": "end_turn", "usage": {"input_tokens": 50, "output_tokens": 10}},
        )

    real_aordered = llm_failover.aordered_providers
    aordered_spy = AsyncMock(side_effect=real_aordered)

    with (
        patch("agent.service.run_loop_agent_streaming", side_effect=fake_loop_stream),
        patch("agent.service.create_session", side_effect=_fresh_session),
        patch("agent.service.llm_failover.aordered_providers", aordered_spy),
    ):
        events = [
            ev
            async for ev in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="Xin chào",
                session=db_session,
                language=lang,
            )
        ]

    assert captured["preferred_provider"] == expected_pref
    assert aordered_spy.await_count >= 1
    first_call_kwargs = aordered_spy.await_args_list[0].kwargs
    if expected_pref is None:
        assert "preferred_provider" not in first_call_kwargs
    else:
        assert first_call_kwargs.get("preferred_provider") == expected_pref

    session_started = next(e for e in events if "event: session_started" in e)
    session_id = json.loads(session_started.split("data:", 1)[1].strip())["session_id"]
    db_session.expire_all()
    assistant_row = db_session.exec(
        select(ChatMessage).where(ChatMessage.session_id == session_id, ChatMessage.role == "assistant")
    ).first()
    assert assistant_row is not None
    meta = json.loads(assistant_row.message_metadata or "{}")
    assert meta.get(LLM_PROVIDER_ROUTE_METADATA_KEY) == expected_route
