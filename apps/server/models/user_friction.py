"""Daily counts of what each account was refused or failed at.

One row per Beijing day, account, surface and code, so a retry storm raises a count
instead of adding rows. ``detail`` holds only the latest numbers of that refusal (sizes,
limits, HTTP status, file extension), never file names, titles, text or addresses.
See feature/2026-12-29-user-friction-daily.md.
"""

from datetime import date, datetime

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


class UserFrictionDaily(SQLModel, table=True):
    """The primary key leads with ``day``: the admin report reads a range of days."""

    __tablename__ = "user_friction_daily"

    day: date = Field(primary_key=True)
    user_id: str = Field(foreign_key="user.id", primary_key=True)
    # "METHOD /route/{template}", never the concrete path.
    surface: str = Field(primary_key=True, max_length=200)
    code: str = Field(primary_key=True, max_length=64)
    occurrences: int = Field(default=1)
    # Naive UTC, matching every other timestamp column in this codebase.
    first_at: datetime
    last_at: datetime
    detail: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
