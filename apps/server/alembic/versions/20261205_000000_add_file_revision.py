"""Add monotonic integer revision column to file table for optimistic concurrency.

Revision ID: 20261205_000000
Revises: 20261201_000000
Create Date: 2026-12-05 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261205_000000"
down_revision: str | Sequence[str] | None = "20261201_000000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _existing_columns(bind: sa.Connection, table_name: str) -> set[str]:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table_name):
        return set()
    return {col["name"] for col in inspector.get_columns(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    cols = _existing_columns(bind, "file")
    if not cols or "revision" in cols:
        return
    # PostgreSQL 11+ executes ADD COLUMN ... NOT NULL DEFAULT 1 as an instant
    # metadata-only operation without rewriting existing rows.
    op.add_column(
        "file",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    cols = _existing_columns(bind, "file")
    if "revision" not in cols:
        return
    op.drop_column("file", "revision")
