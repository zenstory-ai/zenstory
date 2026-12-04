"""Shared non-agent backend test factories, auth helpers, and lightweight stubs."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool, StaticPool
from sqlmodel import Session, SQLModel, select

from database import get_session
from models import ChatMessage, ChatSession, File, Project, User
from models.subscription import SubscriptionPlan, UserSubscription
from services.core.auth_service import access_token_claims, create_access_token, hash_password

DEFAULT_TEST_PASSWORD = "password123"
_DEFAULT_PASSWORD_HASH = hash_password(DEFAULT_TEST_PASSWORD)

DEFAULT_PRO_FEATURES: dict[str, Any] = {
    "materials_library_access": True,
    "material_uploads": 5,
    "material_decompositions": 5,
    "ai_conversations_per_day": -1,
    "max_projects": -1,
}


def make_user(
    db_session: Session,
    username: str | None = None,
    *,
    email: str | None = None,
    password: str | None = None,
    is_superuser: bool = False,
    is_active: bool = True,
    email_verified: bool = True,
    **extra: Any,
) -> User:
    """Create and persist a User row (reusing pre-hashed default password for speed)."""
    suffix = uuid4().hex[:8]
    uname = username or f"user_{suffix}"
    hashed = _DEFAULT_PASSWORD_HASH if (password is None or password == DEFAULT_TEST_PASSWORD) else hash_password(password)
    user = User(
        username=uname,
        email=email or f"{uname}@example.com",
        hashed_password=hashed,
        is_superuser=is_superuser,
        is_active=is_active,
        email_verified=email_verified,
        **extra,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def auth_token_for(user: User) -> str:
    """Return a valid JWT bearer token for ``user`` without an HTTP login roundtrip."""
    return create_access_token(data=access_token_claims(user))


def auth_headers_for(user: User) -> dict[str, str]:
    """Return an ``Authorization: Bearer ...`` header dict for ``user``."""
    return {"Authorization": f"Bearer {auth_token_for(user)}"}


def make_authed_user(
    db_session: Session,
    username: str | None = None,
    **kwargs: Any,
) -> tuple[User, dict[str, str]]:
    """Create a persisted user and return ``(user, auth_headers)``."""
    user = make_user(db_session, username, **kwargs)
    return user, auth_headers_for(user)


async def login_token(
    client: AsyncClient,
    username: str,
    password: str = DEFAULT_TEST_PASSWORD,
) -> str:
    """Log in via ``POST /api/auth/login`` and return the access token."""
    resp = await client.post("/api/auth/login", data={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


async def login_headers(
    client: AsyncClient,
    username: str,
    password: str = DEFAULT_TEST_PASSWORD,
) -> dict[str, str]:
    """Log in via ``POST /api/auth/login`` and return bearer headers."""
    return {"Authorization": f"Bearer {await login_token(client, username, password)}"}


def make_project(
    db_session: Session,
    owner_id: str,
    name: str = "Test Project",
    **extra: Any,
) -> Project:
    """Create and persist a Project row."""
    project = Project(name=name, owner_id=owner_id, **extra)
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)
    return project


def make_file(
    db_session: Session,
    project_id: str,
    title: str = "Test File",
    file_type: str = "draft",
    content: str = "",
    **extra: Any,
) -> File:
    """Create and persist a File row."""
    file_obj = File(
        project_id=project_id,
        title=title,
        file_type=file_type,
        content=content,
        **extra,
    )
    db_session.add(file_obj)
    db_session.commit()
    db_session.refresh(file_obj)
    return file_obj


def make_chat_session(
    db_session: Session,
    user_id: str,
    project_id: str,
    title: str = "Test Chat",
    **extra: Any,
) -> ChatSession:
    """Create and persist a ChatSession row."""
    chat = ChatSession(user_id=user_id, project_id=project_id, title=title, **extra)
    db_session.add(chat)
    db_session.commit()
    db_session.refresh(chat)
    return chat


def make_chat_message(
    db_session: Session,
    session_id: str,
    role: str = "user",
    content: str = "hello",
    **extra: Any,
) -> ChatMessage:
    """Create and persist a ChatMessage row."""
    msg = ChatMessage(session_id=session_id, role=role, content=content, **extra)
    db_session.add(msg)
    db_session.commit()
    db_session.refresh(msg)
    return msg


def make_user_project(
    db_session: Session,
    username: str | None = None,
    *,
    project_name: str = "Test Project",
    project_type: str = "novel",
    **user_kwargs: Any,
) -> tuple[User, dict[str, str], Project]:
    """Create an authenticated user and one owned project."""
    user, headers = make_authed_user(db_session, username, **user_kwargs)
    project = make_project(db_session, user.id, name=project_name, project_type=project_type)
    return user, headers, project


def ensure_plan(
    db_session: Session,
    name: str = "pro",
    *,
    display_name: str | None = None,
    price_monthly_cents: int = 4900,
    price_yearly_cents: int = 39900,
    features: dict[str, Any] | None = None,
    **extra: Any,
) -> SubscriptionPlan:
    """Return existing SubscriptionPlan by name or create one."""
    plan = db_session.exec(select(SubscriptionPlan).where(SubscriptionPlan.name == name)).first()
    if plan is not None:
        return plan
    label = display_name or name.capitalize()
    plan = SubscriptionPlan(
        name=name,
        display_name=label,
        display_name_en=label,
        price_monthly_cents=price_monthly_cents,
        price_yearly_cents=price_yearly_cents,
        features=dict(DEFAULT_PRO_FEATURES if features is None else features),
        is_active=True,
        **extra,
    )
    db_session.add(plan)
    db_session.commit()
    db_session.refresh(plan)
    return plan


def make_pro_user(
    db_session: Session,
    username: str | None = None,
    *,
    features: dict[str, Any] | None = None,
    **user_kwargs: Any,
) -> tuple[User, dict[str, str]]:
    """Create an authenticated user with an active Pro subscription."""
    user, headers = make_authed_user(db_session, username, **user_kwargs)
    plan = ensure_plan(db_session, "pro", features=features)
    existing = db_session.exec(select(UserSubscription).where(UserSubscription.user_id == user.id)).first()
    if existing is None:
        now = datetime.utcnow()
        db_session.add(
            UserSubscription(
                user_id=user.id,
                plan_id=plan.id,
                status="active",
                current_period_start=now,
                current_period_end=now + timedelta(days=30),
            )
        )
        db_session.commit()
    return user, headers


def make_sqlite_engine(url: str = "sqlite:///:memory:", *, create_all: bool = True):
    """Create a thread-safe SQLite SQLAlchemy engine for isolated unit tests."""
    kwargs: dict[str, Any] = {"connect_args": {"check_same_thread": False}}
    if url == "sqlite:///:memory:":
        kwargs["poolclass"] = StaticPool
    engine = create_engine(url, **kwargs)
    if create_all:
        SQLModel.metadata.create_all(engine)
    return engine


@contextmanager
def pg_test_engine() -> Iterator[Any]:
    """Yield a clean PostgreSQL engine from ``ZENSTORY_TEST_POSTGRES_URL`` or skip."""
    url = os.getenv("ZENSTORY_TEST_POSTGRES_URL")
    if not url or make_url(url).get_backend_name() != "postgresql":
        pytest.skip("Set ZENSTORY_TEST_POSTGRES_URL to run PostgreSQL integration tests")
    engine = create_engine(url, poolclass=NullPool)
    SQLModel.metadata.drop_all(engine)
    SQLModel.metadata.create_all(engine)
    try:
        yield engine
    finally:
        SQLModel.metadata.drop_all(engine)
        engine.dispose()


@asynccontextmanager
async def async_client_for(
    db_session: Session,
    *,
    overrides: dict[Any, Any] | None = None,
) -> AsyncIterator[AsyncClient]:
    """Yield an AsyncClient wired to ``db_session`` without clobbering prior overrides."""
    from main import app

    previous = dict(app.dependency_overrides)

    def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    if overrides:
        app.dependency_overrides.update(overrides)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


@contextmanager
def temp_routes(*routes: Any) -> Iterator[None]:
    """Temporarily mount FastAPI routes onto ``main.app`` and restore on exit."""
    from main import app

    original = app.routes.copy()
    app.routes.extend(routes)
    try:
        yield
    finally:
        app.routes.clear()
        app.routes.extend(original)


class FakeRedis:
    """Compact in-memory Redis double covering strings, counters, sets, TTLs, and pipelines."""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.ttls: dict[str, int] = {}

    def ping(self) -> bool:
        return True

    def get(self, key: str) -> Any:
        return self.store.get(key)

    def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = ex
        return True

    def setex(self, key: str, ttl: int, value: Any) -> bool:
        self.store[key] = value
        self.ttls[key] = ttl
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                self.ttls.pop(key, None)
                removed += 1
        return removed

    def incr(self, key: str, amount: int = 1) -> int:
        val = int(self.store.get(key, 0)) + amount
        self.store[key] = str(val)
        return val

    def expire(self, key: str, ttl: int) -> bool:
        if key not in self.store:
            return False
        self.ttls[key] = ttl
        return True

    def ttl(self, key: str) -> int:
        if key not in self.store:
            return -2
        return self.ttls.get(key, -1)

    def exists(self, key: str) -> int:
        return 1 if key in self.store else 0

    def sadd(self, key: str, *members: Any) -> int:
        bucket = self.store.setdefault(key, set())
        before = len(bucket)
        bucket.update(members)
        return len(bucket) - before

    def scard(self, key: str) -> int:
        bucket = self.store.get(key)
        return len(bucket) if isinstance(bucket, set) else 0

    def smembers(self, key: str) -> set[Any]:
        bucket = self.store.get(key)
        return set(bucket) if isinstance(bucket, set) else set()

    def pipeline(self) -> FakeRedisPipeline:
        return FakeRedisPipeline(self)


class FakeRedisPipeline:
    """Minimal synchronous pipeline wrapper over ``FakeRedis``."""

    def __init__(self, client: FakeRedis) -> None:
        self._client = client
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __enter__(self) -> FakeRedisPipeline:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def __getattr__(self, name: str):
        def _queue(*args: Any, **kwargs: Any) -> FakeRedisPipeline:
            self._ops.append((name, args, kwargs))
            return self

        return _queue

    def execute(self) -> list[Any]:
        results = [getattr(self._client, name)(*args, **kwargs) for name, args, kwargs in self._ops]
        self._ops.clear()
        return results
