"""Add free account lifetime AI conversation quota (12 messages) with historical backfill.

Revision ID: 20261129_000000
Revises: 20261126_000000
Create Date: 2026-11-29 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261129_000000"
down_revision: str | Sequence[str] | None = "20261126_000000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FREE_LIFETIME_LIMIT = 12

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


def _backfill_lifetime_usage(bind: sa.Connection) -> None:
    if not _table_exists(bind, "usage_quota"):
        return
    has_chat_message = _table_exists(bind, "chat_message")
    has_chat_session = _table_exists(bind, "chat_session")
    has_archive = _table_exists(bind, "chat_message_archive")

    counts_by_user: dict[str, int] = {}
    if has_chat_message and has_chat_session:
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
            if user_id:
                counts_by_user[str(user_id)] = int(cnt or 0)

    # First ensure every row's lifetime_used is at least its current daily used count.
    bind.execute(
        sa.text(
            """
            UPDATE usage_quota
            SET ai_conversations_lifetime_used = ai_conversations_used
            WHERE ai_conversations_used > ai_conversations_lifetime_used
            """
        )
    )

    if counts_by_user:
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


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("SET LOCAL lock_timeout = '5s'"))

    added_column = False
    if _table_exists(bind, "usage_quota") and not _column_exists(
        bind, "usage_quota", "ai_conversations_lifetime_used"
    ):
        op.add_column(
            "usage_quota",
            sa.Column(
                "ai_conversations_lifetime_used",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        )
        added_column = True

    if added_column:
        _backfill_lifetime_usage(bind)

    _set_free_lifetime_limit(FREE_LIFETIME_LIMIT)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("SET LOCAL lock_timeout = '5s'"))

    _set_free_lifetime_limit(None, expected=FREE_LIFETIME_LIMIT)
    if _column_exists(bind, "usage_quota", "ai_conversations_lifetime_used"):
        op.drop_column("usage_quota", "ai_conversations_lifetime_used")
