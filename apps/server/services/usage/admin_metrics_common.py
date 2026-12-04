"""Shared windowing, dialect, and summary math primitives for admin analytics services."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_
from sqlmodel import Session

from config.datetime_utils import (
    BEIJING_TIMEZONE,
    beijing_day_bounds,
    normalize_datetime_to_utc,
)


@dataclass(frozen=True)
class WindowPeriod:
    start: datetime
    end: datetime

    @property
    def naive_bounds(self) -> tuple[datetime, datetime]:
        return self.start.replace(tzinfo=None), self.end.replace(tzinfo=None)


def is_postgres(session: Session) -> bool:
    bind = session.get_bind() if hasattr(session, "get_bind") else None
    return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"


def window_periods(days: int, now: datetime) -> tuple[WindowPeriod, WindowPeriod]:
    current_start = beijing_day_bounds(now - timedelta(days=days - 1))[0]
    current = WindowPeriod(current_start, normalize_datetime_to_utc(now))
    previous = WindowPeriod(
        current.start - timedelta(days=days),
        current.end - timedelta(days=days),
    )
    return current, previous


def two_period_condition(
    column: Any,
    curr_start: datetime,
    curr_end: datetime,
    prev_start: datetime,
    prev_end: datetime,
) -> Any:
    return or_(
        and_(column >= prev_start, column < prev_end),
        and_(column >= curr_start, column < curr_end),
    )


def period_key_for_ts(
    ts: datetime,
    curr_start: datetime,
    curr_end: datetime,
    prev_start: datetime,
    prev_end: datetime,
) -> str | None:
    naive = ts.replace(tzinfo=None) if ts.tzinfo is not None else ts
    if curr_start <= naive < curr_end:
        return "current"
    if prev_start <= naive < prev_end:
        return "previous"
    return None


def beijing_day_iso(ts: datetime) -> str:
    return normalize_datetime_to_utc(ts).astimezone(BEIJING_TIMEZONE).date().isoformat()


def beijing_window_days(period: WindowPeriod, days: int, *, clip_end: bool = True) -> list[date]:
    first_day = normalize_datetime_to_utc(period.start).astimezone(BEIJING_TIMEZONE).date()
    return [
        first_day + timedelta(days=offset)
        for offset in range(days)
        if not clip_end or period.start + timedelta(days=offset) < period.end
    ]


def rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator > 0 else None


def percentile(values: list[int], fraction: float, *, presorted: bool = False) -> int | None:
    if not values:
        return None
    ordered = values if presorted else sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


def basic_distribution(values: list[int]) -> dict[str, int | None]:
    ordered = sorted(values)
    return {
        "p50": percentile(ordered, 0.50, presorted=True),
        "p95": percentile(ordered, 0.95, presorted=True),
        "samples": len(ordered),
    }


def delta_float(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None:
        return None
    return round(current - previous, 4)


def delta_int(current: int | None, previous: int | None) -> int | None:
    if current is None or previous is None:
        return None
    return current - previous
