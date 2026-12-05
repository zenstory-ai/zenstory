import logging
import os
import re
from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import Session, SQLModel

from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

# Database URL configuration
# Supports both SQLite (development) and PostgreSQL (production)
DATABASE_URL: str | None = os.getenv("DATABASE_URL")

# Determine if using PostgreSQL or SQLite
is_postgres = bool(DATABASE_URL and DATABASE_URL.startswith("postgresql"))

# Log database configuration
log_with_context(
    logger,
    logging.INFO,
    "Database configuration loaded",
    database_type="PostgreSQL" if is_postgres else "SQLite",
    database_url="***" if DATABASE_URL else "Using default SQLite",
)

# 同步与异步 PostgreSQL engine 共用的连接池参数。pool_pre_ping：PG 重启、
# 故障切换或网络设备清掉闲置 TCP 后，池里的死连接会在借出前被探测并替换，
# 而不是让拿到它的请求直接 OperationalError。SQLite 分支早已开启。
POSTGRES_POOL_OPTIONS: dict[str, int | bool] = {
    "pool_size": 10,
    "max_overflow": 20,
    "pool_timeout": 30,
    "pool_recycle": 1800,
    "pool_pre_ping": True,
}

if is_postgres:
    # PostgreSQL connection (Railway production)
    # Convert postgresql:// to postgresql+asyncpg:// for async support
    assert DATABASE_URL is not None  # For type checker
    if DATABASE_URL.startswith("postgresql://"):
        DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
    async_engine: AsyncEngine | None = create_async_engine(
        DATABASE_URL,
        echo=False,
        connect_args={"server_settings": {"timezone": "UTC"}},
        **POSTGRES_POOL_OPTIONS,
    )
    AsyncSessionLocal: async_sessionmaker[AsyncSession] | None = async_sessionmaker(
        async_engine, class_=AsyncSession, expire_on_commit=False
    )
    # For sync mode in PostgreSQL, use psycopg3 (psycopg) driver
    sync_url = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
    existing_options = make_url(sync_url).query.get("options", "")
    if isinstance(existing_options, tuple):
        existing_options = " ".join(existing_options)
    sync_options = " ".join(part for part in (existing_options.strip(), "-c timezone=UTC") if part)
    sync_engine = create_engine(
        sync_url,
        connect_args={"options": sync_options},
        **POSTGRES_POOL_OPTIONS,
    )
else:
    # SQLite connection (local development)
    if not DATABASE_URL:
        DATABASE_URL = "sqlite:///./zenstory.db"
    # Add timeout and enable WAL mode for better concurrency
    sync_engine = create_engine(
        DATABASE_URL,
        connect_args={
            "check_same_thread": False,
            "timeout": 30,  # Wait up to 30 seconds for lock
        },
        pool_pre_ping=True,
    )
    # Enable WAL mode for better concurrent access
    from sqlalchemy import event
    @event.listens_for(sync_engine, "connect")
    def set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")  # 30 seconds
        cursor.close()

    async_engine = None
    AsyncSessionLocal = None


COMMON_PERFORMANCE_INDEX_SQL: tuple[str, ...] = (
    # Hot path for full project tree/list refreshes without parent/type filters
    (
        "CREATE INDEX IF NOT EXISTS ix_file_project_active "
        "ON file (project_id) WHERE is_deleted = false"
    ),
)


POSTGRES_PERFORMANCE_INDEX_SQL: tuple[str, ...] = (
    # Common project ownership checks (hot path across APIs)
    "CREATE INDEX IF NOT EXISTS ix_project_owner_active ON project (owner_id) WHERE is_deleted = false",
    # File list / tree endpoints with parent filter + ordering
    (
        'CREATE INDEX IF NOT EXISTS ix_file_project_parent_order_created_active '
        'ON file (project_id, parent_id, "order", created_at DESC) '
        "WHERE is_deleted = false"
    ),
    # File list endpoint with file_type filter + ordering
    (
        'CREATE INDEX IF NOT EXISTS ix_file_project_type_parent_order_created_active '
        'ON file (project_id, file_type, parent_id, "order", created_at DESC) '
        "WHERE is_deleted = false"
    ),
    # Enforce single active chat session per user+project (when data is clean)
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_chat_session_user_project_active "
        "ON chat_session (user_id, project_id) WHERE is_active = true"
    ),
    # Active session lookup (user + project)
    (
        "CREATE INDEX IF NOT EXISTS ix_chat_session_user_project_active "
        "ON chat_session (user_id, project_id) WHERE is_active = true"
    ),
    # Session message pagination by time
    (
        "CREATE INDEX IF NOT EXISTS ix_chat_message_session_created_at_desc "
        "ON chat_message (session_id, created_at DESC)"
    ),
    # Admin UX metrics & chat votes partial indexes on assistant messages
    (
        "CREATE INDEX IF NOT EXISTS ix_chat_message_assistant_feedback_created_at "
        "ON chat_message (created_at) "
        "WHERE role = 'assistant' AND message_metadata IS NOT NULL "
        "AND strpos(message_metadata, '\"feedback\"') > 0"
    ),
    (
        "CREATE INDEX IF NOT EXISTS ix_chat_message_archive_assistant_feedback_created_at "
        "ON chat_message_archive (created_at) "
        "WHERE role = 'assistant' AND message_metadata IS NOT NULL "
        "AND strpos(message_metadata, '\"feedback\"') > 0"
    ),
    (
        "CREATE INDEX IF NOT EXISTS ix_chat_message_assistant_tool_calls_created_at "
        "ON chat_message (created_at) "
        "WHERE role = 'assistant' AND tool_calls IS NOT NULL"
    ),
    # Latest job lookup by novel
    (
        "CREATE INDEX IF NOT EXISTS ix_ingestion_jobs_novel_created_at_desc "
        "ON ingestion_jobs (novel_id, created_at DESC)"
    ),
    # Legacy snapshot rows: the version-coalesce guard looks them up by project and time
    (
        "CREATE INDEX IF NOT EXISTS ix_snapshot_project_created_at_desc "
        "ON snapshot (project_id, created_at DESC)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS ix_snapshot_project_file_created_at_desc "
        "ON snapshot (project_id, file_id, created_at DESC)"
    ),
    # Index-Only Scan for AI draft survival, author-edit checks, and version lookups
    (
        "CREATE INDEX IF NOT EXISTS ix_file_version_file_ver_meta "
        "ON file_version (file_id, version_number) "
        "INCLUDE (change_source, change_type, word_count)"
    ),
    # Index-Only Scan for admin UX output metrics & W1 writer retention
    (
        "CREATE INDEX IF NOT EXISTS ix_file_version_created_file_ver "
        "ON file_version (created_at, file_id) "
        "INCLUDE (version_number, word_count)"
    ),
    # Index-Only Scan for admin growth, usage, and UX dashboards
    (
        "CREATE INDEX IF NOT EXISTS ix_llm_usage_event_occurred_active "
        "ON llm_usage_event (occurred_at, user_id) "
        "INCLUDE (source, cache_hit_tokens, cache_miss_tokens, output_tokens) "
        "WHERE is_backfilled = false"
    ),
    # Bootstrap initial-file lookup & project list latest-edit timestamp without sort
    (
        "CREATE INDEX IF NOT EXISTS ix_file_project_updated_active "
        "ON file (project_id, updated_at DESC, created_at DESC, id DESC) "
        "WHERE is_deleted = false AND file_type <> 'folder'"
    ),
    # Zero-heap anti-join for chat_message_ux_summary backfill check
    (
        "CREATE INDEX IF NOT EXISTS ix_chat_message_role_created_cov "
        "ON chat_message (role, created_at) "
        "INCLUDE (id, session_id)"
    ),
    # Public skill marketplace pagination & official skill listing
    (
        "CREATE INDEX IF NOT EXISTS ix_public_skill_status_source_rank "
        "ON public_skill (status, source, add_count DESC, created_at DESC)"
    ),
    # Growth & acquisition cohort-paid EXISTS semi-joins
    (
        "CREATE INDEX IF NOT EXISTS ix_payment_order_user_status_paid "
        "ON payment_order (user_id, paid_at) "
        "WHERE status = 'paid' AND paid_at IS NOT NULL"
    ),
)

_CREATE_INDEX_PREFIX_RE = re.compile(
    r"^\s*CREATE\s+(UNIQUE\s+)?INDEX\s+(?!CONCURRENTLY\b)",
    re.IGNORECASE,
)
_INDEX_NAME_RE = re.compile(
    r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)\b",
    re.IGNORECASE,
)


def _to_concurrent_postgres_index_sql(sql: str) -> str:
    """Convert ``CREATE [UNIQUE] INDEX`` into ``CREATE [UNIQUE] INDEX CONCURRENTLY``."""
    return _CREATE_INDEX_PREFIX_RE.sub(
        lambda m: f"CREATE {m.group(1) or ''}INDEX CONCURRENTLY ",
        sql,
        count=1,
    )


def _extract_index_name(sql: str) -> str | None:
    match = _INDEX_NAME_RE.match(sql)
    return match.group(1).lower() if match else None


async def _load_postgres_index_states(conn) -> tuple[set[str], set[str]]:
    """Return ``(valid_index_names, invalid_index_names)`` in ``current_schema()``."""
    rows = (
        await conn.execute(
            text(
                "SELECT c.relname, i.indisvalid "
                "FROM pg_class c "
                "JOIN pg_index i ON i.indexrelid = c.oid "
                "WHERE c.relnamespace = current_schema()::regnamespace"
            )
        )
    ).all()
    valid: set[str] = set()
    invalid: set[str] = set()
    for relname, is_valid in rows:
        if is_valid:
            valid.add(relname)
        else:
            invalid.add(relname)
    return valid, invalid


async def _drop_invalid_postgres_index_best_effort(conn, index_name: str) -> None:
    """Drop an ``INVALID`` index left behind by an interrupted concurrent build."""
    try:
        is_invalid = (
            await conn.execute(
                text(
                    "SELECT 1 FROM pg_class c "
                    "JOIN pg_index i ON i.indexrelid = c.oid "
                    "WHERE c.relname = :name "
                    "AND c.relnamespace = current_schema()::regnamespace "
                    "AND NOT i.indisvalid"
                ),
                {"name": index_name},
            )
        ).first()
        if is_invalid:
            await conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}"))
    except Exception:
        # Next startup retries cleanup once the blocking transaction finishes.
        pass


# Startup DDL never waits unboundedly behind a held table lock: a waiting statement also queues every
# later write to that table and keeps startup from reaching the healthcheck (2026-10-20).
# - New tables (create_all) lock the tables they reference: wait a while, then fail startup fast.
# - Optional indexes: run outside any transaction with CREATE INDEX CONCURRENTLY so they never hold
#   SHARE write locks across production tables; give up quickly and skip on timeout so the next start
#   cleans up any INVALID stub and retries.
STARTUP_SCHEMA_LOCK_TIMEOUT_MS = 30000
STARTUP_INDEX_LOCK_TIMEOUT_MS = 3000


async def init_db():
    """Initialize database tables."""
    log_with_context(
        logger,
        logging.INFO,
        "Initializing database",
        database_type="PostgreSQL" if is_postgres else "SQLite",
    )

    try:
        if is_postgres and async_engine:
            async with async_engine.begin() as conn:
                await conn.execute(
                    text(f"SET LOCAL lock_timeout = '{int(STARTUP_SCHEMA_LOCK_TIMEOUT_MS)}ms'")
                )
                await conn.run_sync(SQLModel.metadata.create_all)

            all_index_sql = (*COMMON_PERFORMANCE_INDEX_SQL, *POSTGRES_PERFORMANCE_INDEX_SQL)
            if all_index_sql:
                async with async_engine.connect() as raw_conn:
                    autocommit_conn = await raw_conn.execution_options(
                        isolation_level="AUTOCOMMIT"
                    )
                    await autocommit_conn.execute(
                        text(f"SET lock_timeout = '{int(STARTUP_INDEX_LOCK_TIMEOUT_MS)}ms'")
                    )
                    try:
                        try:
                            valid_indexes, invalid_indexes = await _load_postgres_index_states(
                                autocommit_conn
                            )
                        except Exception:
                            valid_indexes, invalid_indexes = set(), set()

                        for sql in all_index_sql:
                            index_name = _extract_index_name(sql)
                            if index_name and index_name in valid_indexes:
                                continue
                            concurrent_sql = _to_concurrent_postgres_index_sql(sql)
                            try:
                                if index_name and index_name in invalid_indexes:
                                    await autocommit_conn.execute(
                                        text(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}")
                                    )
                                    invalid_indexes.discard(index_name)
                                await autocommit_conn.execute(text(concurrent_sql))
                                if index_name:
                                    valid_indexes.add(index_name)
                            except Exception as index_error:
                                log_with_context(
                                    logger,
                                    logging.WARNING,
                                    "Skipped creating performance index",
                                    sql=concurrent_sql,
                                    error=str(index_error),
                                    error_type=type(index_error).__name__,
                                )
                                if index_name:
                                    await _drop_invalid_postgres_index_best_effort(
                                        autocommit_conn, index_name
                                    )
                    finally:
                        try:
                            await autocommit_conn.execute(text("RESET lock_timeout"))
                        except Exception:
                            # Discard the connection rather than leaking lock_timeout into the
                            # pool or crashing startup after optional index DDL dropped.
                            await autocommit_conn.invalidate()
            log_with_context(
                logger,
                logging.INFO,
                "PostgreSQL database initialized successfully",
            )
        else:
            SQLModel.metadata.create_all(sync_engine)
            with sync_engine.begin() as conn:
                for sql in COMMON_PERFORMANCE_INDEX_SQL:
                    try:
                        conn.execute(text(sql))
                    except Exception as index_error:
                        log_with_context(
                            logger,
                            logging.WARNING,
                            "Skipped creating performance index",
                            sql=sql,
                            error=str(index_error),
                            error_type=type(index_error).__name__,
                        )
            log_with_context(
                logger,
                logging.INFO,
                "SQLite database initialized successfully",
                db_file=DATABASE_URL or "./zenstory.db",
            )
    except Exception as e:
        log_with_context(
            logger,
            logging.ERROR,
            "Failed to initialize database",
            error=str(e),
            error_type=type(e).__name__,
        )
        raise


async def dispose_async_engine() -> None:
    """Release the startup-only async_engine connection pool after init_db().

    Runtime requests exclusively use ``sync_engine``; disposing ``async_engine``
    immediately after startup DDL frees idle asyncpg pool connections and RAM
    on both the API container and PostgreSQL.
    """
    if async_engine is not None:
        dispose = getattr(async_engine, "dispose", None)
        if callable(dispose):
            await dispose()


def get_session() -> Generator[Session, None, None]:
    """Get database session (sync for both SQLite and PostgreSQL)."""
    with Session(sync_engine) as session:
        yield session


def create_session() -> Session:
    """
    创建独立的数据库 session。

    与 get_session() 不同，此函数返回的 session 不会自动关闭，
    调用者负责在使用完毕后调用 session.close()。

    适用场景：
    - 需要跨越多个函数调用的 session
    - 无法使用 context manager 的场景（如 ToolContext）
    """
    return Session(sync_engine)
