"""Engine-scoped invalidation hooks for short-TTL process-local read caches.

Tracks DML/DDL writes (ORM, Core SQL, writable CTEs, and raw SQL such as
test-suite cleanup ``DELETE FROM <table>``) against registered table names so
cached read-mostly catalogs (subscription plans, official skill metadata,
announcements, monotonic activation events) stay consistent per SQLAlchemy
Engine without leaking across test runs, wiping caches on unrelated savepoints,
or suffering from pre-commit stale re-caching under READ COMMITTED.
"""

from __future__ import annotations

import re
import threading
import weakref
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import event as sa_event
from sqlalchemy.engine import Engine
from sqlmodel import Session


@dataclass(frozen=True)
class _InvalidatorRegistration:
    callback: Callable[[int], None]
    destructive_only: bool = False


_lock = threading.Lock()
_table_invalidators: dict[str, list[_InvalidatorRegistration]] = {}
_all_invalidators: list[Callable[[int], None]] = []
_tracked_engines: weakref.WeakSet[Engine] = weakref.WeakSet()

_DIRTY_INFO_KEY = "_process_table_cache_dirty"
_SESSION_DIRTY_INFO_KEY = "_process_table_cache_session_dirty"

_LEADING_SQL_COMMENTS_RE = re.compile(
    r"^(?:\s+|--[^\n]*(?:\n|$)|/\*[\s\S]*?\*/)+",
)
_FIRST_WORD_RE = re.compile(r"^([a-z]+)\b")
_CTE_DML_RE = re.compile(r"\b(insert|update|delete|merge)\b")
_DESTRUCTIVE_VERBS = frozenset({"delete", "truncate", "drop"})
_WRITE_VERBS = frozenset({"insert", "update", "delete", "replace", "merge", "truncate", "drop", "alter"})


def _evict_engine_caches(engine_id: int) -> None:
    with _lock:
        callbacks = tuple(_all_invalidators)
    for cb in callbacks:
        cb(engine_id)


def engine_cache_key(session: Session) -> int:
    """Stable per-Engine key whether ``session.get_bind()`` is an Engine or Connection.

    Attaches a one-time ``weakref.finalize`` hook to evict all cached entries
    when the Engine is garbage-collected, preventing ``id(engine)`` reuse bugs.
    """
    bind = session.get_bind()
    engine = getattr(bind, "engine", bind)
    engine_id = id(engine)
    if isinstance(engine, Engine):
        with _lock:
            if engine not in _tracked_engines:
                _tracked_engines.add(engine)
                weakref.finalize(engine, _evict_engine_caches, engine_id)
    return engine_id


def register_table_cache_invalidator(
    table_name: str,
    invalidate_for_engine: Callable[[int], None],
    *,
    destructive_only: bool = False,
) -> None:
    """Register ``invalidate_for_engine(engine_id)`` for writes to ``table_name``.

    Pass ``destructive_only=True`` for monotonic caches (e.g. ``activation_event``)
    where ``INSERT``/``UPDATE`` never invalidates already-recorded facts and only
    ``DELETE``/``TRUNCATE``/``DROP`` should clear the cache.
    """
    lowered = table_name.lower()
    reg = _InvalidatorRegistration(
        callback=invalidate_for_engine,
        destructive_only=destructive_only,
    )
    with _lock:
        _table_invalidators.setdefault(lowered, []).append(reg)
        if invalidate_for_engine not in _all_invalidators:
            _all_invalidators.append(invalidate_for_engine)


def _classify_write_statement(statement: str) -> tuple[bool, bool, bool, str]:
    """Return ``(is_write, is_destructive, is_global_ddl, stmt_lower)``."""
    stripped = _LEADING_SQL_COMMENTS_RE.sub("", statement)
    if not stripped:
        return False, False, False, ""
    stmt_lower = stripped.lower()
    match = _FIRST_WORD_RE.match(stmt_lower)
    if not match:
        return False, False, False, ""
    verb = match.group(1)
    if verb == "with":
        dml_matches = list(_CTE_DML_RE.finditer(stmt_lower))
        if not dml_matches:
            return False, False, False, ""
        is_destructive = any(m.group(1) in _DESTRUCTIVE_VERBS for m in dml_matches)
        return True, is_destructive, False, stmt_lower
    if verb not in _WRITE_VERBS:
        return False, False, False, ""
    is_global_ddl = verb in ("drop", "truncate")
    return True, verb in _DESTRUCTIVE_VERBS, is_global_ddl, stmt_lower


def _on_after_cursor_execute(conn, _cursor, statement, _parameters, _context, _executemany) -> None:
    if not statement:
        return
    is_write, is_destructive, is_global_ddl, stmt_lower = _classify_write_statement(statement)
    if not is_write:
        return

    engine_id = id(conn.engine)
    matched: list[Callable[[int], None]] = []
    if is_global_ddl:
        with _lock:
            matched = list(_all_invalidators)
    else:
        with _lock:
            items = tuple(_table_invalidators.items())
        for table_name, regs in items:
            if table_name in stmt_lower:
                for reg in regs:
                    if reg.destructive_only and not is_destructive:
                        continue
                    matched.append(reg.callback)

    if not matched:
        return

    if conn.in_transaction():
        dirty: set[Callable[[int], None]] = conn.info.setdefault(_DIRTY_INFO_KEY, set())
        dirty.update(matched)
    for cb in matched:
        cb(engine_id)


def _flush_dirty_on_tx_end(conn, *, clear: bool) -> None:
    dirty: set[Callable[[int], None]] | None = (
        conn.info.pop(_DIRTY_INFO_KEY, None) if clear else conn.info.get(_DIRTY_INFO_KEY)
    )
    if not dirty:
        return
    engine_id = id(conn.engine)
    for cb in tuple(dirty):
        cb(engine_id)


def _on_engine_commit(conn) -> None:
    # Flush raw Connection commits (Engine.commit runs right before DBAPI do_commit;
    # Session.after_commit below provides the true post-DBAPI-commit flush for ORM sessions).
    _flush_dirty_on_tx_end(conn, clear=True)


def _on_engine_rollback(conn) -> None:
    # Only invalidate tables actually written in the rolled-back transaction.
    _flush_dirty_on_tx_end(conn, clear=True)


def _on_engine_rollback_savepoint(conn, _name, _context) -> None:
    # Re-invalidate only tables already dirtied in this connection (never global!).
    _flush_dirty_on_tx_end(conn, clear=False)


def _on_session_before_commit(session) -> None:
    # Snapshot dirty callbacks from the bound connection(s) before Engine.commit pops them,
    # so Session.after_commit can re-invalidate strictly AFTER DBAPI do_commit() returns.
    tx = session.get_transaction()
    if tx is None:
        return
    collected: list[tuple[int, set[Callable[[int], None]]]] = []
    for conn in getattr(tx, "_connections", {}).values():
        real_conn = conn[0] if isinstance(conn, tuple) else conn
        dirty = getattr(real_conn, "info", {}).get(_DIRTY_INFO_KEY)
        if dirty:
            collected.append((id(real_conn.engine), set(dirty)))
    if collected:
        session.info[_SESSION_DIRTY_INFO_KEY] = collected


def _on_session_after_commit(session) -> None:
    pending = session.info.pop(_SESSION_DIRTY_INFO_KEY, None)
    if not pending:
        return
    for engine_id, callbacks in pending:
        for cb in tuple(callbacks):
            cb(engine_id)


def _on_session_after_soft_rollback(session, _previous_transaction=None) -> None:
    session.info.pop(_SESSION_DIRTY_INFO_KEY, None)


sa_event.listen(Engine, "after_cursor_execute", _on_after_cursor_execute)
sa_event.listen(Engine, "commit", _on_engine_commit)
sa_event.listen(Engine, "rollback", _on_engine_rollback)
sa_event.listen(Engine, "rollback_savepoint", _on_engine_rollback_savepoint)
sa_event.listen(Session, "before_commit", _on_session_before_commit)
sa_event.listen(Session, "after_commit", _on_session_after_commit)
sa_event.listen(Session, "after_soft_rollback", _on_session_after_soft_rollback)
