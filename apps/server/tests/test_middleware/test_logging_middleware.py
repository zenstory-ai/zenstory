"""Tests for LoggingMiddleware (request/response logging, request IDs, timing, body logging, sanitization, errors)."""

import asyncio
import logging
import re

import pytest
from fastapi import APIRouter
from httpx import AsyncClient

from tests._factories import make_authed_user, make_file, make_project, temp_routes

REQUEST_ID_PATTERN = r"^[a-f0-9]{8}$"


@pytest.mark.asyncio
async def test_request_response_timing_and_request_id_logging(client: AsyncClient, db_session, caplog):
    _, headers = make_authed_user(db_session)

    with caplog.at_level(logging.INFO):
        r1 = await client.get(
            "/api/v1/projects",
            headers={**headers, "X-Forwarded-For": "203.0.113.1, 70.41.3.18", "User-Agent": "TestClient/1.0"},
            params={"limit": "10", "offset": "0"},
        )
        r2 = await client.get("/api/v1/projects", headers=headers)
        r404 = await client.get("/api/v1/nonexistent", headers=headers)

    assert r1.status_code == 200 and r2.status_code == 200 and r404.status_code == 404
    rid1, rid2 = r1.headers.get("X-Request-ID"), r2.headers.get("X-Request-ID")
    assert rid1 and rid2 and rid1 != rid2
    assert re.match(REQUEST_ID_PATTERN, rid1) and re.match(REQUEST_ID_PATTERN, rid2)

    assert any("GET /api/v1/projects" in r.message for r in caplog.records)
    assert any("duration_ms" in str(getattr(r, "custom_fields", "")) for r in caplog.records)
    assert any("404" in r.message or "404" in str(getattr(r, "custom_fields", "")) for r in caplog.records)


@pytest.mark.asyncio
async def test_slow_request_and_exception_logging_with_cors(client: AsyncClient, db_session, caplog):
    _, headers = make_authed_user(db_session)
    router = APIRouter()

    @router.get("/api/test/slow")
    async def _slow():
        await asyncio.sleep(0.6)
        return {"status": "done"}

    @router.get("/api/test/exception")
    async def _boom():
        raise ValueError("Test exception")

    @router.get("/api/test/simple")
    async def _simple():
        return {"status": "ok"}

    with temp_routes(*router.routes):
        with caplog.at_level(logging.WARNING):
            await client.get("/api/test/slow", headers=headers)
        assert any(
            r.levelno == logging.WARNING and "is_slow" in str(getattr(r, "custom_fields", ""))
            for r in caplog.records
        )

        with caplog.at_level(logging.ERROR):
            r_err = await client.get("/api/test/exception", headers={**headers, "Origin": "http://localhost:5173"})
        assert r_err.status_code == 500
        rid = r_err.headers.get("x-request-id")
        assert rid and re.match(REQUEST_ID_PATTERN, rid)
        assert r_err.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert "Test exception" not in r_err.text and r_err.json()["request_id"] == rid
        err_recs = [
            r for r in caplog.records
            if r.levelno == logging.ERROR and getattr(r, "custom_fields", {}).get("request_id") == rid
        ]
        assert err_recs and any(r.exc_info for r in err_recs)

        rids = await asyncio.gather(*[client.get("/api/test/simple") for _ in range(10)])
        assert len({r.headers.get("X-Request-ID") for r in rids}) == 10


@pytest.mark.asyncio
async def test_request_body_logging_truncation_multipart_skip_and_password_sanitization(
    client: AsyncClient, db_session, caplog, monkeypatch
):
    from middleware import logging_middleware

    monkeypatch.setenv("AUTH_REGISTER_INVITE_CODE_OPTIONAL", "true")
    user, headers = make_authed_user(db_session)

    # Large body (>4KB) succeeds without crashing
    assert (
        await client.post("/api/v1/projects", headers=headers, json={"name": "Large", "description": "x" * 5000})
    ).status_code == 200

    # Password is never leaked in logs
    with caplog.at_level(logging.INFO):
        await client.post(
            "/api/auth/register",
            json={"email": "sanitize_test@example.com", "username": "sanitizetest", "password": "PlainTextPassword123!"},
        )
    for rec in caplog.records:
        assert "plaintextpassword123" not in rec.message.lower()
        assert "plaintextpassword123" not in str(getattr(rec, "custom_fields", "")).lower()

    # JSON body logged & multipart skipped when LOG_REQUEST_BODY=True
    monkeypatch.setattr(logging_middleware, "LOG_REQUEST_BODY", True)
    project = make_project(db_session, user.id, name="Upload Middleware Project")
    make_file(db_session, project.id, title="素材", file_type="folder", order=0, id=f"{project.id}-material-folder")

    with caplog.at_level(logging.INFO):
        r_json = await client.post("/api/v1/projects", headers=headers, json={"name": "BodyLog Project", "description": "d"})
        r_mp = await client.post(
            f"/api/v1/projects/{project.id}/files/upload",
            files={"file": ("middleware_upload.txt", b"hello middleware", "text/plain")},
            headers=headers,
        )
    assert r_json.status_code == 200 and r_mp.status_code == 200
    assert any("BodyLog Project" in str(getattr(r, "custom_fields", "")) for r in caplog.records)
    assert any("Skipped body logging for content type: multipart/form-data" in str(getattr(r, "custom_fields", "")) for r in caplog.records)
