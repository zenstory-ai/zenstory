"""Read-only, customer-level growth metrics for the admin dashboard.

All database timestamps are naive UTC. Reporting windows are half-open and use
Beijing calendar boundaries; the prior window is shifted by exactly ``days`` so
it has the same elapsed portion of its final day as the current window.

Query budget: builds current period metrics, prior period metrics, and all
daily rows in 4 bounded SQL statements (down from 8), merging cohort signups /
activation / paid conversions with EXISTS semi-joins and combining daily/period
scans.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import and_, case, exists, literal, text
from sqlmodel import Session, func, select

from config.datetime_utils import (
    normalize_datetime_to_utc,
    utcnow,
)
from models.entities import User
from models.llm_usage import LLM_USAGE_SOURCE_SUGGEST, LLMUsageEvent, has_usage_tokens
from models.payment import PaymentOrder
from models.subscription import SubscriptionHistory
from services.infra.admin_analytics_cache import admin_read_statement_timeout
from services.usage.admin_metrics_common import (
    WindowPeriod as GrowthPeriod,
)
from services.usage.admin_metrics_common import (
    beijing_day_iso,
    beijing_window_days,
)
from services.usage.admin_metrics_common import (
    is_postgres as _is_postgres,
)
from services.usage.admin_metrics_common import (
    rate as _rate,
)
from services.usage.admin_metrics_common import (
    two_period_condition as _two_period_condition,
)
from services.usage.admin_metrics_common import (
    window_periods as _periods,
)
from services.usage.pricing import beijing_day_bucket_case

GROWTH_DAYS = (7, 14, 30)
GRANT_ACTIONS = ("created", "upgraded", "renewed")
PAID_SOURCES = frozenset({"zpay", "creem"})
_PREV_BUCKET = "__previous__"


def _revenue_by_currency_map(cny_cents: int, usd_cents: int) -> dict[str, int]:
    totals: dict[str, int] = {}
    if cny_cents:
        totals["CNY"] = cny_cents
    if usd_cents:
        totals["USD"] = usd_cents
    return totals


def _day_or_prev_bucket(
    column: Any,
    current: GrowthPeriod,
    previous: GrowthPeriod,
    *,
    day_list: list[date],
) -> Any:
    prev_start, prev_end = previous.naive_bounds
    day_expr = beijing_day_bucket_case(column, day_list, end_utc=current.end)
    return case(
        (and_(column >= prev_start, column < prev_end), literal(_PREV_BUCKET)),
        else_=day_expr,
    )


def _empty_daily(day: date) -> dict[str, Any]:
    return {
        "date": day,
        "new_users": 0,
        "ai_active_users": 0,
        "cohort_activated_users": 0,
        "cohort_activation_rate": None,
        "paid_orders": 0,
        "revenue_cents": 0,
        "revenue_usd_cents": 0,
        "revenue_by_currency": {},
        "paid_users": 0,
        "cohort_paid_users": 0,
        "signup_to_paid_rate": None,
        "grant_upgrade_events": 0,
        "grant_upgrade_users": 0,
        "grant_channels": [],
    }


def _sorted_grant_channels(channel_map: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    channels = [
        {"channel": channel, "events": values["events"], "users": len(values["user_ids"])}
        for channel, values in channel_map.items()
    ]
    channels.sort(key=lambda item: (-item["events"], item["channel"]))
    return channels


DEFINITIONS = {
    "new_users": "Non-superuser accounts created in the half-open period.",
    "ai_active_users": "Distinct non-superusers with a non-backfilled LLM usage event in the period.",
    "cohort_activation_rate": "New-user cohort with a non-backfilled LLM usage event after signup, divided by new users; null when there are no signups.",
    "paid": "Payment orders with status=paid and paid_at in the period; pending, refunded, missing paid_at, and plan grants are excluded.",
    "signup_to_paid_rate": "Distinct new-user cohort members with a confirmed payment after signup, divided by new users; null when there are no signups.",
    "grants": "Non-free subscription history events whose source is not a payment provider (zpay/creem); shown separately from revenue.",
}


def get_growth_dashboard(
    session: Session,
    *,
    days: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the growth dashboard payload for a supported window in 8 SQL queries."""
    if days not in GROWTH_DAYS:
        raise ValueError(f"unsupported growth window: {days}")
    report_now = normalize_datetime_to_utc(now or utcnow())
    current, previous = _periods(days, report_now)

    curr_start, curr_end = current.naive_bounds
    prev_start, prev_end = previous.naive_bounds

    day_list = beijing_window_days(current, days)
    entries = [_empty_daily(day) for day in day_list]
    by_day = {entry["date"].isoformat(): entry for entry in entries}

    customer = User.is_superuser.is_(False)
    # 打开空项目时界面自动请求的建议（/agent/suggest）不是作者主动用 AI，不算活跃 / 激活。
    author_initiated = LLMUsageEvent.source != LLM_USAGE_SOURCE_SUGGEST
    signup_bucket = _day_or_prev_bucket(User.created_at, current, previous, day_list=day_list)
    cohort_obs_end = case(
        (and_(User.created_at >= curr_start, User.created_at < curr_end), literal(curr_end)),
        else_=literal(prev_end),
    )

    prev_new_users = 0
    prev_ai_active_users = 0
    curr_ai_active_users = 0
    prev_cohort_activated = 0
    prev_paid_orders = 0
    prev_revenue_cents = 0
    prev_revenue_usd_cents = 0
    prev_paid_users = 0
    curr_paid_users = 0
    prev_cohort_paid = 0

    with admin_read_statement_timeout(session):
        # 1. Combined cohort query: new users + cohort activation (EXISTS) + cohort paid (EXISTS)
        # Eliminates 2 redundant scans of User and event-fanout JOINs on LLMUsageEvent / PaymentOrder.
        has_activated = exists(
            select(literal(1)).where(
                LLMUsageEvent.user_id == User.id,
                author_initiated,
                LLMUsageEvent.is_backfilled.is_(False),
                has_usage_tokens(LLMUsageEvent),
                LLMUsageEvent.occurred_at >= User.created_at,
                LLMUsageEvent.occurred_at < cohort_obs_end,
            )
        )
        has_paid = exists(
            select(literal(1)).where(
                PaymentOrder.user_id == User.id,
                PaymentOrder.status == "paid",
                PaymentOrder.paid_at.is_not(None),
                PaymentOrder.paid_at >= User.created_at,
                PaymentOrder.paid_at < cohort_obs_end,
            )
        )
        cohort_rows = session.exec(
            select(
                signup_bucket.label("bucket"),
                func.count(User.id).label("users"),
                func.coalesce(func.sum(case((has_activated, 1), else_=0)), 0).label("activated"),
                func.coalesce(func.sum(case((has_paid, 1), else_=0)), 0).label("paid"),
            )
            .where(
                customer,
                _two_period_condition(User.created_at, curr_start, curr_end, prev_start, prev_end),
            )
            .group_by(signup_bucket)
        ).all()
        for row in cohort_rows:
            if row.bucket == _PREV_BUCKET:
                prev_new_users = int(row.users or 0)
                prev_cohort_activated = int(row.activated or 0)
                prev_cohort_paid = int(row.paid or 0)
            elif row.bucket in by_day:
                entry = by_day[row.bucket]
                entry["new_users"] = int(row.users or 0)
                entry["cohort_activated_users"] = int(row.activated or 0)
                entry["cohort_paid_users"] = int(row.paid or 0)

        if _is_postgres(session):
            # 2. Combined AI active users (current daily + current/previous period) via GROUPING SETS.
            active_rows = session.execute(
                text(
                    """
                    SELECT
                        GROUPING(period_key, day_bucket) AS grp_id,
                        period_key,
                        day_bucket,
                        COUNT(DISTINCT user_id) AS users
                    FROM (
                        SELECT
                            e.user_id,
                            CASE
                                WHEN e.occurred_at >= :curr_start AND e.occurred_at < :curr_end
                                THEN 'current'
                                ELSE 'previous'
                            END AS period_key,
                            CASE
                                WHEN e.occurred_at >= :curr_start AND e.occurred_at < :curr_end
                                THEN to_char((e.occurred_at + interval '8 hours')::date, 'YYYY-MM-DD')
                                ELSE NULL
                            END AS day_bucket
                        FROM llm_usage_event e
                        JOIN "user" u ON u.id = e.user_id
                        WHERE u.is_superuser IS FALSE
                          AND e.source <> :suggest_source
                          AND e.is_backfilled IS FALSE
                          AND (
                              COALESCE(e.cache_hit_tokens, 0)
                              + COALESCE(e.cache_miss_tokens, 0)
                              + COALESCE(e.output_tokens, 0)
                          ) > 0
                          AND (
                              (e.occurred_at >= :curr_start AND e.occurred_at < :curr_end)
                              OR (e.occurred_at >= :prev_start AND e.occurred_at < :prev_end)
                          )
                    ) scoped
                    GROUP BY GROUPING SETS ((period_key), (day_bucket))
                    """
                ),
                {
                    "curr_start": curr_start,
                    "curr_end": curr_end,
                    "prev_start": prev_start,
                    "prev_end": prev_end,
                    "suggest_source": LLM_USAGE_SOURCE_SUGGEST,
                },
            ).all()
            for row in active_rows:
                if row.grp_id == 1:
                    if row.period_key == "current":
                        curr_ai_active_users = int(row.users or 0)
                    elif row.period_key == "previous":
                        prev_ai_active_users = int(row.users or 0)
                elif row.grp_id == 2 and row.day_bucket in by_day:
                    by_day[row.day_bucket]["ai_active_users"] = int(row.users or 0)

            # 3. Combined paid orders, revenue, & distinct paid users (daily + period) via GROUPING SETS.
            payment_rows = session.execute(
                text(
                    """
                    SELECT
                        GROUPING(period_key, day_bucket) AS grp_id,
                        period_key,
                        day_bucket,
                        COUNT(order_id) AS orders,
                        COALESCE(SUM(cny_cents), 0) AS revenue_cny_cents,
                        COALESCE(SUM(usd_cents), 0) AS revenue_usd_cents,
                        COUNT(DISTINCT user_id) AS users
                    FROM (
                        SELECT
                            po.id AS order_id,
                            po.user_id,
                            CASE WHEN po.currency = 'CNY' THEN po.amount_cents ELSE 0 END AS cny_cents,
                            CASE WHEN po.currency = 'USD' THEN po.amount_cents ELSE 0 END AS usd_cents,
                            CASE
                                WHEN po.paid_at >= :curr_start AND po.paid_at < :curr_end
                                THEN 'current'
                                ELSE 'previous'
                            END AS period_key,
                            CASE
                                WHEN po.paid_at >= :curr_start AND po.paid_at < :curr_end
                                THEN to_char((po.paid_at + interval '8 hours')::date, 'YYYY-MM-DD')
                                ELSE NULL
                            END AS day_bucket
                        FROM payment_order po
                        JOIN "user" u ON u.id = po.user_id
                        WHERE u.is_superuser IS FALSE
                          AND po.status = 'paid'
                          AND po.paid_at IS NOT NULL
                          AND (
                              (po.paid_at >= :curr_start AND po.paid_at < :curr_end)
                              OR (po.paid_at >= :prev_start AND po.paid_at < :prev_end)
                          )
                    ) scoped
                    GROUP BY GROUPING SETS ((period_key), (day_bucket))
                    """
                ),
                {
                    "curr_start": curr_start,
                    "curr_end": curr_end,
                    "prev_start": prev_start,
                    "prev_end": prev_end,
                },
            ).all()
            for row in payment_rows:
                cny_cents = int(row.revenue_cny_cents or 0)
                usd_cents = int(row.revenue_usd_cents or 0)
                if row.grp_id == 1:
                    if row.period_key == "current":
                        curr_paid_users = int(row.users or 0)
                    elif row.period_key == "previous":
                        prev_paid_orders = int(row.orders or 0)
                        prev_revenue_cents = cny_cents
                        prev_revenue_usd_cents = usd_cents
                        prev_paid_users = int(row.users or 0)
                elif row.grp_id == 2 and row.day_bucket in by_day:
                    entry = by_day[row.day_bucket]
                    entry["paid_orders"] = int(row.orders or 0)
                    entry["revenue_cents"] = cny_cents
                    entry["revenue_usd_cents"] = usd_cents
                    entry["revenue_by_currency"] = _revenue_by_currency_map(cny_cents, usd_cents)
                    entry["paid_users"] = int(row.users or 0)

            # 4. Grant upgrades (extract source channel in PG SQL; filter paid sources early).
            grant_pg_rows = session.execute(
                text(
                    """
                    SELECT
                        sh.created_at,
                        sh.user_id,
                        COALESCE(NULLIF(BTRIM(sh.event_metadata->>'source'), ''), 'other') AS channel
                    FROM subscription_history sh
                    JOIN "user" u ON u.id = sh.user_id
                    WHERE u.is_superuser IS FALSE
                      AND (
                          (sh.created_at >= :curr_start AND sh.created_at < :curr_end)
                          OR (sh.created_at >= :prev_start AND sh.created_at < :prev_end)
                      )
                      AND sh.action IN ('created', 'upgraded', 'renewed')
                      AND sh.plan_name <> 'free'
                      AND COALESCE(NULLIF(BTRIM(sh.event_metadata->>'source'), ''), 'other') NOT IN ('zpay', 'creem')
                    """
                ),
                {
                    "curr_start": curr_start,
                    "curr_end": curr_end,
                    "prev_start": prev_start,
                    "prev_end": prev_end,
                },
            ).all()
            grant_rows = [
                (r.created_at, r.user_id, {"source": r.channel})
                for r in grant_pg_rows
            ]
        else:
            # 2. Combined AI active users (current daily + current/previous period) in 1 scan.
            usage_bucket = _day_or_prev_bucket(
                LLMUsageEvent.occurred_at, current, previous, day_list=day_list
            )
            active_pairs = session.exec(
                select(
                    usage_bucket.label("bucket"),
                    LLMUsageEvent.user_id.label("user_id"),
                )
                .join(User, User.id == LLMUsageEvent.user_id)
                .where(
                    customer,
                    author_initiated,
                    LLMUsageEvent.is_backfilled.is_(False),
                    has_usage_tokens(LLMUsageEvent),
                    _two_period_condition(
                        LLMUsageEvent.occurred_at, curr_start, curr_end, prev_start, prev_end
                    ),
                )
                .group_by(usage_bucket, LLMUsageEvent.user_id)
            ).all()
            curr_active_user_ids: set[str] = set()
            prev_active_user_ids: set[str] = set()
            for bucket, uid in active_pairs:
                if bucket == _PREV_BUCKET:
                    prev_active_user_ids.add(uid)
                elif bucket in by_day:
                    by_day[bucket]["ai_active_users"] += 1
                    curr_active_user_ids.add(uid)
            curr_ai_active_users = len(curr_active_user_ids)
            prev_ai_active_users = len(prev_active_user_ids)

            # 3. Combined paid orders, revenue, & distinct paid users (daily + period) in 1 scan.
            paid_bucket = _day_or_prev_bucket(
                PaymentOrder.paid_at, current, previous, day_list=day_list
            )
            cny_amount_expr = case((PaymentOrder.currency == "CNY", PaymentOrder.amount_cents), else_=0)
            usd_amount_expr = case((PaymentOrder.currency == "USD", PaymentOrder.amount_cents), else_=0)
            payment_user_rows = session.exec(
                select(
                    paid_bucket.label("bucket"),
                    PaymentOrder.user_id.label("user_id"),
                    func.count(PaymentOrder.id).label("orders"),
                    func.coalesce(func.sum(cny_amount_expr), 0).label("revenue_cny_cents"),
                    func.coalesce(func.sum(usd_amount_expr), 0).label("revenue_usd_cents"),
                )
                .join(User, User.id == PaymentOrder.user_id)
                .where(
                    customer,
                    PaymentOrder.status == "paid",
                    PaymentOrder.paid_at.is_not(None),
                    _two_period_condition(
                        PaymentOrder.paid_at, curr_start, curr_end, prev_start, prev_end
                    ),
                )
                .group_by(paid_bucket, PaymentOrder.user_id)
            ).all()
            curr_paid_user_ids: set[str] = set()
            prev_paid_user_ids: set[str] = set()
            for row in payment_user_rows:
                cny_cents = int(row.revenue_cny_cents or 0)
                usd_cents = int(row.revenue_usd_cents or 0)
                orders_count = int(row.orders or 0)
                if row.bucket == _PREV_BUCKET:
                    prev_paid_orders += orders_count
                    prev_revenue_cents += cny_cents
                    prev_revenue_usd_cents += usd_cents
                    prev_paid_user_ids.add(row.user_id)
                elif row.bucket in by_day:
                    entry = by_day[row.bucket]
                    entry["paid_orders"] += orders_count
                    entry["revenue_cents"] += cny_cents
                    entry["revenue_usd_cents"] += usd_cents
                    entry["paid_users"] += 1
                    curr_paid_user_ids.add(row.user_id)
            for entry in entries:
                entry["revenue_by_currency"] = _revenue_by_currency_map(
                    entry["revenue_cents"], entry["revenue_usd_cents"]
                )
            curr_paid_users = len(curr_paid_user_ids)
            prev_paid_users = len(prev_paid_user_ids)

            # 4. Grant upgrades (current + previous combined in one query)
            grant_rows = session.exec(
                select(
                    SubscriptionHistory.created_at,
                    SubscriptionHistory.user_id,
                    SubscriptionHistory.event_metadata,
                )
                .join(User, User.id == SubscriptionHistory.user_id)
                .where(
                    customer,
                    _two_period_condition(
                        SubscriptionHistory.created_at, curr_start, curr_end, prev_start, prev_end
                    ),
                    SubscriptionHistory.action.in_(GRANT_ACTIONS),
                    SubscriptionHistory.plan_name != "free",
                )
            ).all()

    curr_grant_events = 0
    curr_grant_users: set[str] = set()
    curr_grant_channels: dict[str, dict[str, Any]] = {}

    prev_grant_events = 0
    prev_grant_users: set[str] = set()
    prev_grant_channels: dict[str, dict[str, Any]] = {}

    daily_grant_users: dict[str, set[str]] = {day: set() for day in by_day}
    daily_grant_channels: dict[str, dict[str, dict[str, Any]]] = {day: {} for day in by_day}

    for created_at, user_id, event_metadata in grant_rows:
        source = event_metadata.get("source") if isinstance(event_metadata, dict) else None
        channel = source.strip() if isinstance(source, str) and source.strip() else "other"
        if channel in PAID_SOURCES:
            continue

        naive_ts = created_at.replace(tzinfo=None) if created_at.tzinfo is not None else created_at
        if curr_start <= naive_ts < curr_end:
            curr_grant_events += 1
            curr_grant_users.add(user_id)
            c_bucket = curr_grant_channels.setdefault(channel, {"events": 0, "user_ids": set()})
            c_bucket["events"] += 1
            c_bucket["user_ids"].add(user_id)

            local_day = beijing_day_iso(created_at)
            entry = by_day.get(local_day)
            if entry is not None:
                entry["grant_upgrade_events"] += 1
                daily_grant_users[local_day].add(user_id)
                d_bucket = daily_grant_channels[local_day].setdefault(
                    channel, {"events": 0, "user_ids": set()}
                )
                d_bucket["events"] += 1
                d_bucket["user_ids"].add(user_id)
        elif prev_start <= naive_ts < prev_end:
            prev_grant_events += 1
            prev_grant_users.add(user_id)
            p_bucket = prev_grant_channels.setdefault(channel, {"events": 0, "user_ids": set()})
            p_bucket["events"] += 1
            p_bucket["user_ids"].add(user_id)

    for day_key, entry in by_day.items():
        entry["grant_upgrade_users"] = len(daily_grant_users[day_key])
        entry["grant_channels"] = _sorted_grant_channels(daily_grant_channels[day_key])
        entry["cohort_activation_rate"] = _rate(entry["cohort_activated_users"], entry["new_users"])
        entry["signup_to_paid_rate"] = _rate(entry["cohort_paid_users"], entry["new_users"])

    curr_new_users = sum(entry["new_users"] for entry in entries)
    curr_cohort_activated = sum(entry["cohort_activated_users"] for entry in entries)
    curr_paid_orders = sum(entry["paid_orders"] for entry in entries)
    curr_revenue_cents = sum(entry["revenue_cents"] for entry in entries)
    curr_revenue_usd_cents = sum(entry["revenue_usd_cents"] for entry in entries)
    curr_cohort_paid = sum(entry["cohort_paid_users"] for entry in entries)

    current_metrics = {
        "new_users": curr_new_users,
        "ai_active_users": curr_ai_active_users,
        "cohort_activated_users": curr_cohort_activated,
        "cohort_activation_rate": _rate(curr_cohort_activated, curr_new_users),
        "paid_orders": curr_paid_orders,
        "revenue_cents": curr_revenue_cents,
        "revenue_usd_cents": curr_revenue_usd_cents,
        "revenue_by_currency": _revenue_by_currency_map(curr_revenue_cents, curr_revenue_usd_cents),
        "paid_users": curr_paid_users,
        "cohort_paid_users": curr_cohort_paid,
        "signup_to_paid_rate": _rate(curr_cohort_paid, curr_new_users),
        "grant_upgrade_events": curr_grant_events,
        "grant_upgrade_users": len(curr_grant_users),
        "grant_channels": _sorted_grant_channels(curr_grant_channels),
    }
    previous_metrics = {
        "new_users": prev_new_users,
        "ai_active_users": prev_ai_active_users,
        "cohort_activated_users": prev_cohort_activated,
        "cohort_activation_rate": _rate(prev_cohort_activated, prev_new_users),
        "paid_orders": prev_paid_orders,
        "revenue_cents": prev_revenue_cents,
        "revenue_usd_cents": prev_revenue_usd_cents,
        "revenue_by_currency": _revenue_by_currency_map(prev_revenue_cents, prev_revenue_usd_cents),
        "paid_users": prev_paid_users,
        "cohort_paid_users": prev_cohort_paid,
        "signup_to_paid_rate": _rate(prev_cohort_paid, prev_new_users),
        "grant_upgrade_events": prev_grant_events,
        "grant_upgrade_users": len(prev_grant_users),
        "grant_channels": _sorted_grant_channels(prev_grant_channels),
    }

    return {
        "days": days,
        "timezone": "Asia/Shanghai",
        "current": {
            "period_start": current.start,
            "period_end": current.end,
            "metrics": current_metrics,
        },
        "previous": {
            "period_start": previous.start,
            "period_end": previous.end,
            "metrics": previous_metrics,
        },
        "daily": entries,
        "definitions": DEFINITIONS,
    }
