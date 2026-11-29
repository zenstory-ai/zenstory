"""Add free account lifetime AI conversation quota (12 messages) with historical backfill.

Revision ID: 20261129_000000
Revises: 20261126_000000
Create Date: 2026-11-29 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import sqlalchemy as sa

from alembic import op

revision: str = "20261129_000000"
down_revision: str | Sequence[str] | None = "20261126_000000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FREE_LIFETIME_LIMIT = 12
BEIJING_TZ = timezone(timedelta(hours=8))

subscription_plan = sa.table(
    "subscription_plan",
    sa.column("id", sa.String()),
    sa.column("name", sa.String()),
    sa.column("features", sa.JSON()),
    sa.column("updated_at", sa.DateTime()),
)


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return sa.inspect(bind).has_table(table_name)


def _column_exists(bind: sa.Connection, table_name: str, column_name: str) -> bool:
    if not _table_exists(bind, table_name):
        return False
    return any(col["name"] == column_name for col in sa.inspect(bind).get_columns(table_name))


def _set_free_lifetime_limit(limit: int | None, *, expected: int | None = None) -> None:
    bind = op.get_bind()
    if not _table_exists(bind, "subscription_plan"):
        return
    stmt = sa.select(subscription_plan.c.id, subscription_plan.c.features).where(
        subscription_plan.c.name == "free"
    )
    if bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    rows = bind.execute(stmt).all()
    for plan_id, features in rows:
        current = dict(features or {})
        previous = current.get("ai_conversations_lifetime")
        if limit is None:
            if "ai_conversations_lifetime" not in current:
                continue
            if expected is not None and previous != expected:
                continue
            updated = {k: v for k, v in current.items() if k != "ai_conversations_lifetime"}
        else:
            if previous == limit or (expected is not None and previous != expected):
                continue
            updated = {**current, "ai_conversations_lifetime": limit}
        bind.execute(
            subscription_plan.update()
            .where(subscription_plan.c.id == plan_id)
            .values(
                features=updated,
                updated_at=sa.func.current_timestamp(),
            )
        )


def _collect_historical_user_message_counts(bind: sa.Connection) -> dict[str, int]:
    """Pre-aggregate historical user chat messages before taking DDL locks on usage_quota."""
    has_chat_message = _table_exists(bind, "chat_message")
    has_chat_session = _table_exists(bind, "chat_session")
    has_archive = _table_exists(bind, "chat_message_archive")
    counts_by_user: dict[str, int] = {}
    if not (has_chat_message and has_chat_session):
        return counts_by_user

    if has_archive:
        sql = sa.text(
            """
            SELECT cs.user_id, COUNT(*) AS cnt
            FROM (
                SELECT session_id FROM chat_message WHERE role = 'user'
                UNION ALL
                SELECT session_id FROM chat_message_archive WHERE role = 'user'
            ) msgs
            JOIN chat_session cs ON cs.id = msgs.session_id
            GROUP BY cs.user_id
            """
        )
    else:
        sql = sa.text(
            """
            SELECT cs.user_id, COUNT(*) AS cnt
            FROM chat_message cm
            JOIN chat_session cs ON cs.id = cm.session_id
            WHERE cm.role = 'user'
            GROUP BY cs.user_id
            """
        )
    for user_id, cnt in bind.execute(sql).all():
        if user_id and int(cnt or 0) > 0:
            counts_by_user[str(user_id)] = int(cnt)
    return counts_by_user


def _current_beijing_bounds() -> tuple[datetime, datetime, datetime, datetime, datetime]:
    now_utc = datetime.now(UTC)
    now_bj = now_utc.astimezone(BEIJING_TZ)
    day_start = now_bj.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC).replace(tzinfo=None)
    day_end = (now_bj.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).astimezone(UTC).replace(tzinfo=None)
    month_start_bj = now_bj.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if month_start_bj.month == 12:
        next_month_bj = month_start_bj.replace(year=month_start_bj.year + 1, month=1)
    else:
        next_month_bj = month_start_bj.replace(month=month_start_bj.month + 1)
    month_start = month_start_bj.astimezone(UTC).replace(tzinfo=None)
    month_end = next_month_bj.astimezone(UTC).replace(tzinfo=None)
    return day_start, day_end, month_start, month_end, now_utc.replace(tzinfo=None)


def _backfill_lifetime_usage(bind: sa.Connection, counts_by_user: dict[str, int]) -> None:
    if not _table_exists(bind, "usage_quota"):
        return

    # First ensure every existing row's lifetime_used is at least its current daily used count.
    bind.execute(
        sa.text(
            """
            UPDATE usage_quota
            SET ai_conversations_lifetime_used = ai_conversations_used
            WHERE ai_conversations_used > ai_conversations_lifetime_used
            """
        )
    )

    if not counts_by_user:
        return

    # Update existing usage_quota rows in bulk.
    if bind.dialect.name == "postgresql":
        user_ids = list(counts_by_user.keys())
        counts = [counts_by_user[uid] for uid in user_ids]
        bind.execute(
            sa.text(
                """
                UPDATE usage_quota uq
                SET ai_conversations_lifetime_used = GREATEST(uq.ai_conversations_lifetime_used, v.cnt)
                FROM unnest(CAST(:user_ids AS text[]), CAST(:counts AS integer[])) AS v(user_id, cnt)
                WHERE uq.user_id = v.user_id
                  AND v.cnt > uq.ai_conversations_lifetime_used
                """
            ),
            {"user_ids": user_ids, "counts": counts},
        )
    else:
        update_stmt = sa.text(
            """
            UPDATE usage_quota
            SET ai_conversations_lifetime_used = CASE
                WHEN :cnt > ai_conversations_lifetime_used THEN :cnt
                ELSE ai_conversations_lifetime_used
            END
            WHERE user_id = :user_id
            """
        )
        bind.execute(
            update_stmt,
            [{"user_id": uid, "cnt": cnt} for uid, cnt in counts_by_user.items()],
        )

    # Also backfill users with historical chat messages who do not have a usage_quota row yet
    # (for example, pre-subscription accounts), scoped to valid rows in "user" when present.
    existing_quota_users = {
        str(row[0])
        for row in bind.execute(sa.text("SELECT user_id FROM usage_quota")).all()
        if row[0]
    }
    missing_user_ids = [uid for uid in counts_by_user if uid not in existing_quota_users]
    if not missing_user_ids:
        return

    if _table_exists(bind, "user"):
        valid_users = {
            str(row[0])
            for row in bind.execute(sa.text('SELECT id FROM "user"')).all()
            if row[0]
        }
        missing_user_ids = [uid for uid in missing_user_ids if uid in valid_users]
    if not missing_user_ids:
        return

    col_names = {col["name"] for col in sa.inspect(bind).get_columns("usage_quota")}
    day_start, day_end, month_start, month_end, now_naive = _current_beijing_bounds()
    defaults_by_col: dict[str, object] = {
        "period_start": day_start,
        "period_end": day_end,
        "ai_conversations_used": 0,
        "last_reset_at": now_naive,
        "material_uploads_used": 0,
        "material_decompositions_used": 0,
        "skill_creates_used": 0,
        "inspiration_copies_used": 0,
        "material_trial_charged_units": 0,
        "monthly_period_start": month_start,
        "monthly_period_end": month_end,
        "created_at": now_naive,
        "updated_at": now_naive,
    }
    insert_cols = ["id", "user_id", "ai_conversations_lifetime_used"] + [
        c for c in defaults_by_col if c in col_names
    ]
    placeholders = ", ".join(f":{c}" for c in insert_cols)
    col_sql = ", ".join(insert_cols)
    conflict_clause = " ON CONFLICT (user_id) DO NOTHING" if bind.dialect.name == "postgresql" else ""
    insert_stmt = sa.text(
        f"INSERT INTO usage_quota ({col_sql}) VALUES ({placeholders}){conflict_clause}"
    )
    rows_to_insert = []
    for uid in missing_user_ids:
        row: dict[str, object] = {
            "id": str(uuid4()),
            "user_id": uid,
            "ai_conversations_lifetime_used": counts_by_user[uid],
        }
        for c in insert_cols[3:]:
            row[c] = defaults_by_col[c]
        rows_to_insert.append(row)
    bind.execute(insert_stmt, rows_to_insert)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("SET LOCAL lock_timeout = '5s'"))

    needs_column = _table_exists(bind, "usage_quota") and not _column_exists(
        bind, "usage_quota", "ai_conversations_lifetime_used"
    )
    # Pre-aggregate historical messages BEFORE acquiring ACCESS EXCLUSIVE lock on usage_quota.
    counts_by_user = _collect_historical_user_message_counts(bind) if needs_column else {}

    if needs_column:
        op.add_column(
            "usage_quota",
            sa.Column(
                "ai_conversations_lifetime_used",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        )
        _backfill_lifetime_usage(bind, counts_by_user)

    _set_free_lifetime_limit(FREE_LIFETIME_LIMIT)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("SET LOCAL lock_timeout = '5s'"))

    _set_free_lifetime_limit(None, expected=FREE_LIFETIME_LIMIT)
    if _column_exists(bind, "usage_quota", "ai_conversations_lifetime_used"):
        op.drop_column("usage_quota", "ai_conversations_lifetime_used")
