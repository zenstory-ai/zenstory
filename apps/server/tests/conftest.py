# Pytest configuration and shared fixtures (PostgreSQL-only per-worker isolated DBs)
import atexit
import os

from tests._pg_test_utils import (
    create_worker_postgres_db,
    drop_postgres_db,
    to_psycopg_sqlalchemy_url,
    truncate_all_tables,
)

# Provision an isolated PostgreSQL database for this pytest worker BEFORE importing
# `database` / `main` so sync_engine, flows, and Alembic all target real PostgreSQL.
_WORKER_DB_URL, _WORKER_ADMIN_URL, _WORKER_DB_NAME = create_worker_postgres_db()
os.environ["DATABASE_URL"] = _WORKER_DB_URL

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy import text as Custom  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402
from sqlmodel import Session, SQLModel  # noqa: E402

import database as _database_module  # noqa: E402
from database import get_session  # noqa: E402
from flows import database_session as flows_database_session  # noqa: E402
from main import app  # noqa: E402
from middleware.rate_limit import _rate_limit_store  # noqa: E402

# Tests should not depend on external Redis availability.
os.environ.setdefault("RATE_LIMIT_BACKEND", "memory")

# `from main import app` and `flows.database_session` ran load_dotenv(), so a
# developer's .env REDIS_URL (often pointing at a Redis that isn't running) is
# now in this process. CI never has one; drop it so local runs match CI.
# Real-Redis lanes use ZENSTORY_TEST_REDIS_URL, and ZENSTORY_TEST_KEEP_REDIS_URL=1
# opts back in explicitly.
if os.getenv("ZENSTORY_TEST_KEEP_REDIS_URL") != "1":
    os.environ.pop("REDIS_URL", None)

TEST_DATABASE_URL = _WORKER_DB_URL

# Create sync PostgreSQL engine for testing (UTC session timezone matching production;
# bounded small pool so 8+ xdist workers stay well under PostgreSQL max_connections).
test_engine = create_engine(
    to_psycopg_sqlalchemy_url(TEST_DATABASE_URL),
    echo=False,
    connect_args={"options": "-c timezone=UTC"},
    pool_size=2,
    max_overflow=3,
    pool_pre_ping=True,
)
# Unify database.sync_engine with test_engine so create_session() / session_scope()
# share the same bounded pool and process_table_cache engine key as db_session.
_database_module.sync_engine.dispose()
_database_module.sync_engine = test_engine


def _cleanup_worker_postgres_db() -> None:
    try:
        test_engine.dispose()
    except Exception:
        pass
    try:
        _database_module.sync_engine.dispose()
    except Exception:
        pass
    try:
        flows_database_session._prefect_engine.dispose()
    except Exception:
        pass
    drop_postgres_db(_WORKER_ADMIN_URL, _WORKER_DB_NAME)


atexit.register(_cleanup_worker_postgres_db)

# Create sync session factory
TestSessionLocal = sessionmaker(
    bind=test_engine,
    autocommit=False,
    autoflush=False,
    class_=Session,
    expire_on_commit=False,
)


@pytest.fixture(scope="module", autouse=True)
def isolated_serial_postgres_schema():
    """Keep the explicitly owned serial-PG lane independent between modules."""
    url = os.getenv("ZENSTORY_TEST_POSTGRES_URL")
    if not url or url != os.getenv("DATABASE_URL") or make_url(url).get_backend_name() != "postgresql":
        yield
        return

    engine = create_engine(url, poolclass=NullPool)
    try:
        SQLModel.metadata.drop_all(engine)
        try:
            yield
        finally:
            SQLModel.metadata.drop_all(engine)
    finally:
        engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def initialized_test_schema():
    # Prompt-only tests read the same isolated primary database as API fixtures.
    SQLModel.metadata.create_all(test_engine)


@pytest.fixture(autouse=True)
def isolated_llm_usage_ledger(monkeypatch):
    """Usage metering writes through its own session; keep it on the test database."""
    from services.usage import admin_stage_latency_service, cost_budget, llm_usage_service

    monkeypatch.setattr(llm_usage_service, "_session_factory", TestSessionLocal)
    monkeypatch.setattr(cost_budget, "_session_factory", TestSessionLocal)
    monkeypatch.setattr(admin_stage_latency_service, "_session_factory", TestSessionLocal)
    # Material flows meter through the Prefect engine's session factory.
    monkeypatch.setattr(flows_database_session, "create_prefect_session", TestSessionLocal)


@pytest.fixture(autouse=True)
def isolated_friction_buffer(monkeypatch):
    """No background writes during tests: they would race the per-test TRUNCATE.
    Tests that read the table call ``flush_pending_friction()`` themselves."""
    from services.features import friction_service

    monkeypatch.setattr(friction_service, "_start_flusher", lambda: None)
    friction_service._flusher_running = False
    friction_service._pending.clear()


@pytest.fixture(autouse=True)
def isolated_runtime_prompt_source(monkeypatch):
    from agent import prompts

    monkeypatch.setattr(prompts, "sync_engine", test_engine)
    monkeypatch.setattr(prompts, "_db_config_cache", None)


@pytest.fixture(scope="function")
def db_session():
    """
    Create a new PostgreSQL database session for a test.
    Truncates all tables cleanly at the end of each test (<2ms on PG).
    """
    SQLModel.metadata.create_all(test_engine)
    _rate_limit_store.clear()

    session = TestSessionLocal()

    yield session

    session.rollback()
    session.close()

    table_names = [table.name for table in SQLModel.metadata.sorted_tables]
    truncate_all_tables(test_engine, table_names)
    _rate_limit_store.clear()


@pytest.fixture
def legacy_db_without_active_chat_index(db_session):
    """A database created before uq_chat_session_user_project_active existed (one user+project
    can still hold several active chats). The model declares the index, so repair paths for that
    legacy state are tested by dropping it here; it is restored after the test."""
    from models import ChatSession

    index = next(
        index for index in ChatSession.__table__.indexes if index.name == "uq_chat_session_user_project_active"
    )
    engine = db_session.get_bind()
    index.drop(engine, checkfirst=True)
    try:
        yield db_session
    finally:
        db_session.rollback()
        with engine.begin() as conn:
            conn.execute(Custom("UPDATE chat_session SET is_active = false"))
        index.create(engine, checkfirst=True)


@pytest.fixture
async def client(db_session: Session):
    """
    Create an async HTTP client for testing the FastAPI app.
    Uses the test database session.
    """
    def override_get_session():
        yield db_session

    # Override the database dependency
    app.dependency_overrides[get_session] = override_get_session

    # Create async HTTP client
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test"
    ) as ac:
        yield ac

    # Clear overrides after the test
    app.dependency_overrides.clear()


@pytest.fixture
async def sync_client(db_session: Session):
    """
    Create an async HTTP client for testing the FastAPI app.
    Alias for client fixture for clarity in sync tests.
    """
    def override_get_session():
        yield db_session

    app.dependency_overrides[get_session] = override_get_session

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test"
    ) as ac:
        yield ac

    app.dependency_overrides.clear()


# Pytest configuration
def pytest_configure(config):
    """
    Configure pytest with custom markers.
    """
    config.addinivalue_line(
        "markers", "unit: Unit tests (fast, isolated)"
    )
    config.addinivalue_line(
        "markers", "integration: Integration tests (slower, may use external services)"
    )
    config.addinivalue_line(
        "markers", "slow: Slow tests (may take > 1 second)"
    )
    config.addinivalue_line(
        "markers", "async: Async tests that require pytest-asyncio"
    )
    config.addinivalue_line(
        "markers", "asyncio: Async tests managed by pytest-asyncio"
    )
    config.addinivalue_line(
        "markers", "e2e: End-to-end tests (full workflow validation)"
    )
    config.addinivalue_line("markers", "real_llm: Tests that call real LLM providers")


_PRIMARY_TEST_MARKERS = {"unit", "integration", "e2e", "real_llm"}


def _has_primary_marker(item: pytest.Item) -> bool:
    return any(marker.name in _PRIMARY_TEST_MARKERS for marker in item.iter_markers())


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Apply stable path-based markers so wave lanes can be selected predictably."""
    del config
    for item in items:
        path = str(item.fspath).replace("\\", "/")
        if '/tests/e2e/' in path:
            if not any(marker.name == 'e2e' for marker in item.iter_markers()):
                item.add_marker(pytest.mark.e2e)
            if not any(marker.name == 'integration' for marker in item.iter_markers()):
                item.add_marker(pytest.mark.integration)
            continue

        if '/tests/real_llm/' in path:
            if not any(marker.name == 'real_llm' for marker in item.iter_markers()):
                item.add_marker(pytest.mark.real_llm)
            if not any(marker.name == 'integration' for marker in item.iter_markers()):
                item.add_marker(pytest.mark.integration)
            continue

        if '/tests/test_flows/unit/' in path and not _has_primary_marker(item):
            item.add_marker(pytest.mark.unit)
            continue

        if '/tests/test_flows/integration/' in path and not _has_primary_marker(item):
            item.add_marker(pytest.mark.integration)


@pytest.fixture
def shell_engine(monkeypatch):
    """AgentService 外壳用例（SSE、停止 / 断线、插话、计费与退还、落库回执）走单循环 agent 的接入路径。

    用例替换 ``agent.service.run_loop_agent_streaming`` 产出工作流事件；外壳照常跑 ``_prepare_loop_turn`` 的
    输入准备、``_loop_events`` 与 loop 形状的落库。外壳行为与引擎内部的再跑逻辑分开测
    （引擎本身见 test_loop_agent.py / test_loop_write_chapter.py / e2e/test_loop_agent_e2e.py）。

    外壳用例给 AgentService 的常是替身 ContextAssembler；本轮上下文用真实组装器的格式化方法，替身不往下传。
    """
    from unittest.mock import Mock

    import agent.service as service_module

    real_build = service_module.build_loop_turn_context

    def _build_with_real_assembler(*args, context_assembler=None, **kwargs):
        if isinstance(context_assembler, Mock):
            context_assembler = None
        return real_build(*args, context_assembler=context_assembler, **kwargs)

    monkeypatch.setattr(service_module, "build_loop_turn_context", _build_with_real_assembler)
    return "loop"


@pytest.fixture(autouse=True)
def _reset_ambient_agent_context():
    """每个用例前后重置进程内残留的轻量 ContextVar（费用归属 user_id 与当前 tool_call_id）。"""
    from agent.tools.tool_context import _current_tool_call_id_var
    from services.usage.cost_budget import set_context_user_id

    _current_tool_call_id_var.set(None)
    set_context_user_id(None)
    try:
        yield
    finally:
        _current_tool_call_id_var.set(None)
        set_context_user_id(None)


@pytest.fixture(autouse=True)
def _reset_steering_redis_health(monkeypatch):
    """每个用例都从「没检查过 Redis 健康」开始，结束后还原模块全局。

    steering 把 Redis 健康结论缓存 30 秒（进程级全局）。fake Redis 夹具把它标成
    健康后，同一 xdist worker 上后面的用例若拿到真实 REDIS_URL，会跳过 ping
    直连一个不存在的 Redis：失败或挂起，且随分组顺序时有时无。
    """
    import agent.core.steering as steering

    monkeypatch.setattr(steering, "_redis_health_checked_at", 0.0)
    monkeypatch.setattr(steering, "_redis_is_healthy", False)
    monkeypatch.setattr(steering, "_redis_health_url", None)


@pytest.fixture
def writing_prompt_configs(db_session):
    """Minimal DB rows for tests exercising writing, not a production seed catalog.

    Authority/missing-configuration tests deliberately do not request this fixture.
    """
    from sqlmodel import select

    from models import SystemPromptConfig

    for project_type in ("novel", "short", "screenplay"):
        if db_session.exec(select(SystemPromptConfig).where(SystemPromptConfig.project_type == project_type)).first() is None:
            db_session.add(SystemPromptConfig(
                project_type=project_type, role_definition=f"Test {project_type} editor",
                capabilities="Test writing capabilities", writing_guidelines="Test scope only",
            ))
    db_session.commit()
