"""Add user_friction_daily: one row per day, account, surface and refusal code.

Revision ID: 20261229_000000
Revises: 20261226_000000
"""

import sqlalchemy as sa

from alembic import op

revision = "20261229_000000"
down_revision = "20261226_000000"
branch_labels = None
depends_on = None


def upgrade():
    # Startup create_all may have created the table before the migration runs.
    if sa.inspect(op.get_bind()).has_table("user_friction_daily"):
        return
    op.create_table(
        "user_friction_daily",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("surface", sa.String(length=200), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("occurrences", sa.Integer(), nullable=False),
        sa.Column("first_at", sa.DateTime(), nullable=False),
        sa.Column("last_at", sa.DateTime(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("day", "user_id", "surface", "code"),
    )


def downgrade():
    if sa.inspect(op.get_bind()).has_table("user_friction_daily"):
        op.drop_table("user_friction_daily")
