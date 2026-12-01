"""Widen project.current_phase and project.writing_style from VARCHAR(1000) to VARCHAR(2000).

Revision ID: 20261201_000000
Revises: 20261129_000000
Create Date: 2026-12-01 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261201_000000"
down_revision: str | Sequence[str] | None = "20261129_000000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_WIDENED_COLUMNS = ("current_phase", "writing_style")
_OLD_LENGTH = 1000
_NEW_LENGTH = 2000


def _existing_columns(bind: sa.Connection, table_name: str) -> set[str]:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table_name):
        return set()
    return {col["name"] for col in inspector.get_columns(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    cols = _existing_columns(bind, "project")
    targets = [col for col in _WIDENED_COLUMNS if col in cols]
    if not targets:
        return
    with op.batch_alter_table("project") as batch_op:
        for col in targets:
            batch_op.alter_column(
                col,
                existing_type=sa.String(length=_OLD_LENGTH),
                type_=sa.String(length=_NEW_LENGTH),
                existing_nullable=True,
            )


def downgrade() -> None:
    bind = op.get_bind()
    cols = _existing_columns(bind, "project")
    targets = [col for col in _WIDENED_COLUMNS if col in cols]
    if not targets:
        return
    with op.batch_alter_table("project") as batch_op:
        for col in targets:
            batch_op.alter_column(
                col,
                existing_type=sa.String(length=_NEW_LENGTH),
                type_=sa.String(length=_OLD_LENGTH),
                existing_nullable=True,
            )
