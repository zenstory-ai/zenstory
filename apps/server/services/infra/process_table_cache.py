"""Engine-scoped invalidation hooks for short-TTL process-local read caches.

Tracks DML/DDL writes (ORM, Core SQL, and raw SQL such as test-suite cleanup
``DELETE FROM <table>``) against registered table names so cached read-mostly
catalogs (subscription plans, official skill metadata, announcements, monotonic
activation events) stay consistent per SQLAlchemy Engine without leaking across
test runs or holding stale data after direct writes.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from sqlalchemy import event as sa_event
from sqlalchemy.engine import Engine
from sqlmodel import Session

_lock = threading.Lock()
_table_invalidators: dict[str, list[Callable[[int], None]]] = {}
_all_invalidators: list[Callable[[int], None]] = []


def engine_cache_key(session: Session) -> int:
    """Stable per-Engine key whether ``session.get_bind()`` is an Engine or Connection."""
    bind = session.get_bind()
    return id(getattr(bind, "engine", bind))


def register_table_cache_invalidator(
    table_name: str,
    invalidate_for_engine: Callable[[int], None],
) -> None:
    """Register ``invalidate_for_engine(engine_id)`` for writes to ``table_name``."""
    lowered = table_name.lower()
    with _lock:
        _table_invalidators.setdefault(lowered, []).append(invalidate_for_engine)
        if invalidate_for_engine not in _all_invalidators:
            _all_invalidators.append(invalidate_for_engine)


def _on_after_cursor_execute(conn, _cursor, statement, _parameters, _context, _executemany) -> None:
    if not statement:
        return
    # Fast-path skip for read-only statements (SELECT / WITH / PRAGMA / EXPLAIN / SET / BEGIN / SAVEPOINT)
    first = statement.lstrip()[:1]
    if first in ("S", "s", "W", "w", "P", "p", "E", "e", "B", "b", "C", "c"):
        return
    stmt_lower = statement.lower()
    engine_id = id(conn.engine)
    if "drop " in stmt_lower or "truncate " in stmt_lower:
        with _lock:
            callbacks = tuple(_all_invalidators)
        for cb in callbacks:
            cb(engine_id)
        return
    with _lock:
        items = tuple(_table_invalidators.items())
    for table_name, callbacks in items:
        if table_name in stmt_lower:
            for cb in callbacks:
                cb(engine_id)


def _on_session_rollback(session, _previous_transaction=None) -> None:
    try:
        engine_id = engine_cache_key(session)
    except Exception:
        return
    with _lock:
        callbacks = tuple(_all_invalidators)
    for cb in callbacks:
        cb(engine_id)


sa_event.listen(Engine, "after_cursor_execute", _on_after_cursor_execute)
sa_event.listen(Session, "after_soft_rollback", _on_session_rollback)
