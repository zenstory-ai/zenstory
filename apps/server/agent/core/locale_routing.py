"""Non-Chinese locale DeepSeek provider routing with plan/currency gate and session stickiness.

Routes all 7 non-Chinese UI locales (``en``, ``id``, ``pt``, ``es``, ``ja``, ``ko``, ``vi`` —
which also covers unsupported foreign locales normalized to ``en`` by ``resolve_user_language``)
to DeepSeek (when configured as a provider, e.g. backup ``deepseek-flash``) ONLY for:
- Free accounts (already capped by daily/lifetime message limits, IP limits, and the ¥5 daily cost backstop)
- Active paid accounts whose latest entitlement came from USD checkout (Creem)

Chinese locales (``zh``, ``zh-TW``) and non-USD Pro accounts (Zpay CNY Alipay,
redemption codes, admin manual grants) always remain on the default primary provider (MiniMax),
preventing CNY Pro arbitrage while keeping prompt-cache stickiness per session.
"""

from __future__ import annotations

import json
import os
from typing import Any

from sqlmodel import Session, select

from agent.core import llm_providers
from core.i18n import canonical_language
from models.entities import ChatMessage
from models.payment import PaymentOrder
from models.subscription import SubscriptionHistory
from services.subscription.subscription_service import subscription_service

MINOR_LOCALE_DEEPSEEK_LANGUAGES: frozenset[str] = frozenset({"en", "id", "pt", "es", "ja", "ko", "vi"})
DEEPSEEK_PROVIDER_NAME = "deepseek"
LLM_PROVIDER_ROUTE_METADATA_KEY = "llm_provider_route"
_GRANT_ACTIONS: tuple[str, ...] = ("created", "upgraded", "renewed")
_VALID_PINNED_ROUTES: frozenset[str] = frozenset({"deepseek", "minimax"})
_DISABLED_ENV_VALUES: frozenset[str] = frozenset({"0", "false", "no", "off"})


def is_minor_locale_deepseek_enabled() -> bool:
    """Kill switch for minor-locale DeepSeek routing (default enabled when DeepSeek is configured)."""
    raw = (os.getenv("LLM_MINOR_LOCALE_DEEPSEEK_ENABLED") or "true").strip().lower()
    return raw not in _DISABLED_ENV_VALUES


def is_minor_locale_for_deepseek(language: str | None) -> bool:
    """True for the 7 non-Chinese UI locales (including ``en``); ``zh``, ``zh-TW``, empty and unknown tags return False."""
    resolved = canonical_language(language)
    return resolved in MINOR_LOCALE_DEEPSEEK_LANGUAGES


def is_user_eligible_for_minor_locale_deepseek(session: Session, user_id: str | None) -> bool:
    """Return True iff the user is Free or an active USD (Creem) Pro subscriber.

    Non-USD paid plans (Zpay CNY, redemption code, admin grant, unknown source) fail closed
    to False so CNY Pro accounts cannot switch UI locale to arbitrage DeepSeek usage.
    """
    if not user_id:
        return False

    paid_plan = subscription_service.get_effective_paid_plan(session, user_id)
    if paid_plan is None:
        return True

    latest_grant = session.exec(
        select(SubscriptionHistory)
        .where(
            SubscriptionHistory.user_id == user_id,
            SubscriptionHistory.plan_name != "free",
            SubscriptionHistory.action.in_(_GRANT_ACTIONS),
        )
        .order_by(
            SubscriptionHistory.created_at.desc(),
            SubscriptionHistory.id.desc(),
        )
    ).first()

    if latest_grant is not None:
        meta = latest_grant.event_metadata if isinstance(latest_grant.event_metadata, dict) else {}
        source = str(meta.get("source") or "").strip().lower()
        currency = str(meta.get("currency") or "").strip().upper()
        if source:
            if source != "creem" or (currency and currency != "USD"):
                return False
            order_id = str(meta.get("payment_order_id") or "").strip()
            if order_id:
                order = session.get(PaymentOrder, order_id)
                if order is not None and str(order.status or "").lower() in {"refunded", "disputed"}:
                    return False
            return True
        return currency == "USD"

    latest_order = session.exec(
        select(PaymentOrder)
        .where(
            PaymentOrder.user_id == user_id,
            PaymentOrder.status == "paid",
            PaymentOrder.fulfillment_status == "succeeded",
        )
        .order_by(
            PaymentOrder.paid_at.desc().nulls_last(),
            PaymentOrder.created_at.desc(),
            PaymentOrder.id.desc(),
        )
    ).first()
    if latest_order is None:
        return False
    return (
        str(latest_order.provider or "").strip().lower() == "creem"
        or str(latest_order.currency or "").strip().upper() == "USD"
    )


def _extract_route_from_metadata(raw_metadata: Any) -> str | None:
    if isinstance(raw_metadata, str) and raw_metadata.strip():
        try:
            parsed = json.loads(raw_metadata)
        except Exception:
            return None
    elif isinstance(raw_metadata, dict):
        parsed = raw_metadata
    else:
        return None
    if not isinstance(parsed, dict):
        return None
    route = parsed.get(LLM_PROVIDER_ROUTE_METADATA_KEY)
    if isinstance(route, str):
        clean = route.strip().lower()
        if clean in _VALID_PINNED_ROUTES:
            return clean
    return None


def read_session_provider_route(session: Session, session_id: str | None) -> str | None:
    """Read the durable session-level provider route pinned in recent assistant message metadata."""
    if not session_id:
        return None
    rows = session.exec(
        select(ChatMessage.message_metadata)
        .where(
            ChatMessage.session_id == session_id,
            ChatMessage.role == "assistant",
        )
        .order_by(
            ChatMessage.created_at.desc(),
            ChatMessage.id.desc(),
        )
        .limit(5)
    ).all()
    for raw_meta in rows:
        route = _extract_route_from_metadata(raw_meta)
        if route is not None:
            return route
    return None


def resolve_session_provider_route(
    session: Session,
    *,
    session_id: str | None,
    user_id: str | None,
    language: str | None,
) -> tuple[str | None, str | None]:
    """Resolve ``(preferred_provider, route_to_persist)`` for a writing-agent turn.

    - ``preferred_provider``: passed to ``llm_failover.aordered_providers`` (``"deepseek"`` or ``None`` for default).
    - ``route_to_persist``: written into assistant ``message_metadata["llm_provider_route"]`` for session stickiness.
    """
    if not is_minor_locale_deepseek_enabled() or not user_id:
        return None, None

    try:
        providers = llm_providers.configured_providers(routing_key=session_id)
    except Exception:
        return None, None

    if not providers:
        return None, None

    primary_name = providers[0].name.strip().lower()
    has_deepseek = any(p.name.strip().lower() == DEEPSEEK_PROVIDER_NAME for p in providers)
    if not has_deepseek or primary_name == DEEPSEEK_PROVIDER_NAME:
        return None, None

    # Eligibility gate runs on every turn so upgrading from Free -> CNY Pro revokes DeepSeek immediately.
    if not is_user_eligible_for_minor_locale_deepseek(session, user_id):
        return None, primary_name

    pinned = read_session_provider_route(session, session_id)
    if pinned == DEEPSEEK_PROVIDER_NAME:
        return DEEPSEEK_PROVIDER_NAME, DEEPSEEK_PROVIDER_NAME
    if pinned == primary_name:
        return None, primary_name

    if is_minor_locale_for_deepseek(language):
        return DEEPSEEK_PROVIDER_NAME, DEEPSEEK_PROVIDER_NAME
    return None, primary_name
