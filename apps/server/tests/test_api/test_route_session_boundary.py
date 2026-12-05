"""Architectural guardrail: prevent new async FastAPI routes from injecting sync Depends(get_session)."""

from __future__ import annotations

import inspect

from fastapi.routing import APIRoute

from database import get_session
from main import app

# Audited legacy async routes that still receive Depends(get_session) across async I/O
# (email SMTP, Google OAuth, Prefect dispatch, Agent SSE). This set may ONLY shrink;
# adding a new async route with sync Depends(get_session) fails this test immediately.
# Use either a plain `def` route (FastAPI runs it in the worker threadpool) or an
# `async def` route with short-lived `database.session_scope()` inside `run_in_threadpool`.
_LEGACY_ASYNC_SYNC_SESSION_ALLOWLIST: frozenset[tuple[str, str]] = frozenset(
    {
        ("api.agent", "stream_request"),
        ("api.agent", "suggest_next_action"),
        ("api.auth", "register"),
        ("api.auth", "change_registration_email"),
        ("api.auth", "request_password_reset"),
        ("api.auth", "confirm_password_reset"),
        ("api.materials.upload", "upload_material"),
        ("api.materials.upload", "retry_material_job"),
        ("api.oauth", "google_oauth_callback"),
        ("api.verification", "verify_email"),
        ("api.verification", "resend_verification"),
    }
)


def _route_uses_sync_get_session(route: APIRoute) -> bool:
    return any(dep.call is get_session for dep in route.dependant.dependencies)


def test_no_new_async_routes_inject_sync_get_session() -> None:
    """Block async def routes from injecting sync Depends(get_session) outside the shrinking allowlist."""
    async_routes_with_sync_session: set[tuple[str, str]] = set()

    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        endpoint = route.endpoint
        if not inspect.iscoroutinefunction(endpoint):
            continue
        if _route_uses_sync_get_session(route):
            async_routes_with_sync_session.add((endpoint.__module__, endpoint.__name__))

    unexpected = sorted(async_routes_with_sync_session - _LEGACY_ASYNC_SYNC_SESSION_ALLOWLIST)
    assert not unexpected, (
        "Async FastAPI routes must not inject sync Depends(get_session) "
        "(either declare `def` so FastAPI uses the threadpool, or open short-lived "
        "`database.session_scope()` inside `run_in_threadpool`). Unexpected routes: "
        f"{unexpected}"
    )

    stale_allowlist = sorted(_LEGACY_ASYNC_SYNC_SESSION_ALLOWLIST - async_routes_with_sync_session)
    assert not stale_allowlist, (
        "Remove migrated routes from _LEGACY_ASYNC_SYNC_SESSION_ALLOWLIST so the boundary stays tight: "
        f"{stale_allowlist}"
    )
