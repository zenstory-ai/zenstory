"""Retire feedback predicates after the summary reader is deployed.

Revision ID: 20261226_000000
Revises: 20261205_000000
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261226_000000"
down_revision = "20261205_000000"
branch_labels = None
depends_on = None

_TABLES = ("chat_message", "chat_message_archive")
_ARCHIVE_COVER = "ix_chat_message_archive_role_created_cov"


def _ensure_index(name: str, definition: str) -> None:
    # A cancelled concurrent build can leave an invalid same-name stub.
    valid = op.get_bind().scalar(
        sa.text("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"),
        {"name": name},
    )
    if valid is False:
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    if not valid:
        op.execute(f"CREATE INDEX CONCURRENTLY {name} {definition}")


def upgrade() -> None:
    # One concurrent DROP per statement. A retry can safely finish a partial run.
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        try:
            if sa.inspect(op.get_bind()).has_table("chat_message_archive"):
                _ensure_index(
                    _ARCHIVE_COVER,
                    "ON chat_message_archive (role, created_at) INCLUDE (id, session_id)",
                )
            for table in _TABLES:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS ix_{table}_assistant_feedback_created_at")
        finally:
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        inspector = sa.inspect(op.get_bind())
        op.execute("SET lock_timeout = '3s'")
        try:
            for table in _TABLES:
                if not inspector.has_table(table):
                    continue
                _ensure_index(
                    f"ix_{table}_assistant_feedback_created_at",
                    f"ON {table} (created_at) "
                    "WHERE role = 'assistant' AND message_metadata IS NOT NULL "
                    "AND strpos(message_metadata, '\"feedback\"') > 0"
                )
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_ARCHIVE_COVER}")
        finally:
            op.execute("RESET lock_timeout")
