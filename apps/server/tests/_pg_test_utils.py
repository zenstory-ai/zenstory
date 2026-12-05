"""PostgreSQL test database & schema isolation utilities for pytest workers."""

from __future__ import annotations

import os
import re
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

import psycopg
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

_SAFE_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def to_libpq_url(url: str) -> str:
    """Strip SQLAlchemy driver suffixes (+psycopg / +asyncpg) for raw psycopg.connect()."""
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://") :]
    if url.startswith("postgresql+asyncpg://"):
        return "postgresql://" + url[len("postgresql+asyncpg://") :]
    if url.startswith("postgresql+psycopg2://"):
        return "postgresql://" + url[len("postgresql+psycopg2://") :]
    return url


def to_psycopg_sqlalchemy_url(url: str) -> str:
    """Ensure SQLAlchemy URL uses the psycopg3 sync driver."""
    raw = to_libpq_url(url)
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://") :]
    return raw


def _replace_db_name(url: str, db_name: str) -> str:
    parsed = urlparse(to_libpq_url(url))
    return urlunparse(parsed._replace(path=f"/{db_name}"))


def resolve_test_postgres_admin_url() -> str:
    """Resolve the PostgreSQL URL used to create/drop isolated test databases."""
    explicit = os.getenv("ZENSTORY_TEST_POSTGRES_ADMIN_URL")
    if explicit and explicit.startswith("postgresql"):
        return to_libpq_url(explicit)
    env_db = os.getenv("DATABASE_URL")
    if env_db and env_db.startswith("postgresql"):
        return to_libpq_url(env_db)
    # Local macOS/Linux Postgres default (trust/peer auth on localhost:5432).
    return "postgresql://localhost:5432/postgres"


def create_worker_postgres_db() -> tuple[str, str | None, str | None]:
    """Create an isolated PostgreSQL database for the current pytest worker process.

    Returns ``(worker_db_url, admin_url, db_name)``. When running inside the serial
    PostgreSQL integration lane (``ZENSTORY_TEST_POSTGRES_URL == DATABASE_URL``),
    reuses that explicitly owned database without creating/dropping a second one.
    """
    serial_url = os.getenv("ZENSTORY_TEST_POSTGRES_URL")
    env_db = os.getenv("DATABASE_URL")
    if (
        serial_url
        and serial_url == env_db
        and make_url(serial_url).get_backend_name() == "postgresql"
    ):
        return to_libpq_url(serial_url), None, None

    admin_url = resolve_test_postgres_admin_url()
    worker_id = re.sub(r"[^a-zA-Z0-9]", "", os.getenv("PYTEST_XDIST_WORKER", "master"))
    db_name = f"zs_pytest_{worker_id}_{os.getpid()}_{uuid4().hex[:6]}".lower()
    assert _SAFE_IDENT_RE.match(db_name)

    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{db_name}" ENCODING \'UTF8\' TEMPLATE template0')

    return _replace_db_name(admin_url, db_name), admin_url, db_name


def drop_postgres_db(admin_url: str | None, db_name: str | None) -> None:
    """Terminate lingering connections and drop a temporary test PostgreSQL database."""
    if not admin_url or not db_name or not _SAFE_IDENT_RE.match(db_name):
        return
    try:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (db_name,),
            )
            conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
    except Exception:
        pass


@contextmanager
def isolated_pg_schema_engine(
    *,
    base_url: str | None = None,
    use_null_pool: bool = True,
) -> Iterator[Engine]:
    """Yield a PostgreSQL Engine isolated inside a dedicated temporary schema (<1ms).

    Drops the schema with CASCADE on exit so standalone unit tests never collide
    with the primary ``db_session`` schema or with sibling xdist workers.
    """
    raw_url = to_libpq_url(base_url or os.environ["DATABASE_URL"])
    schema_name = f"t_{uuid4().hex[:16]}"
    assert _SAFE_IDENT_RE.match(schema_name)

    with psycopg.connect(raw_url, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema_name}"')

    kwargs: dict[str, object] = {
        "connect_args": {"options": f"-c search_path={schema_name} -c timezone=UTC"},
        "pool_pre_ping": True,
    }
    if use_null_pool:
        kwargs["poolclass"] = NullPool

    engine = create_engine(to_psycopg_sqlalchemy_url(raw_url), **kwargs)
    try:
        yield engine
    finally:
        engine.dispose()
        try:
            with psycopg.connect(raw_url, autocommit=True) as conn:
                conn.execute(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        except Exception:
            pass


def create_isolated_pg_schema_engine(
    *,
    base_url: str | None = None,
    use_null_pool: bool = True,
) -> Engine:
    """Create a PostgreSQL Engine isolated inside a dedicated temporary schema.

    Useful for test helpers that return an Engine directly instead of using a
    context manager. Registers a weakref finalizer to dispose the engine and
    drop its temporary schema when garbage-collected.
    """
    raw_url = to_libpq_url(base_url or os.environ["DATABASE_URL"])
    schema_name = f"t_{uuid4().hex[:16]}"
    assert _SAFE_IDENT_RE.match(schema_name)

    with psycopg.connect(raw_url, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema_name}"')

    kwargs: dict[str, object] = {
        "connect_args": {"options": f"-c search_path={schema_name} -c timezone=UTC"},
        "pool_pre_ping": True,
    }
    if use_null_pool:
        kwargs["poolclass"] = NullPool

    engine = create_engine(to_psycopg_sqlalchemy_url(raw_url), **kwargs)

    def _cleanup(url: str = raw_url, schema: str = schema_name) -> None:
        try:
            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        except Exception:
            pass

    weakref.finalize(engine, _cleanup)
    return engine


@contextmanager
def isolated_pg_database_url(*, admin_url: str | None = None) -> Iterator[str]:
    """Yield a brand-new temporary PostgreSQL database URL (ideal for Alembic tests)."""
    resolved_admin = to_libpq_url(admin_url or resolve_test_postgres_admin_url())
    db_name = f"zs_mig_{os.getpid()}_{uuid4().hex[:8]}".lower()
    assert _SAFE_IDENT_RE.match(db_name)

    with psycopg.connect(resolved_admin, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{db_name}" ENCODING \'UTF8\' TEMPLATE template0')

    db_url = _replace_db_name(resolved_admin, db_name)
    try:
        yield db_url
    finally:
        drop_postgres_db(resolved_admin, db_name)


def truncate_all_tables(engine: Engine, table_names: list[str]) -> None:
    """Fast PostgreSQL TRUNCATE ... RESTART IDENTITY CASCADE across all app tables."""
    if not table_names:
        return
    quoted = ", ".join(f'"{name}"' for name in table_names)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))
