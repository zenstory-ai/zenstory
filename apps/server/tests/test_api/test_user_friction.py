"""Durable daily record of refusals and failures (user_friction_daily)."""

import json
import logging
import time
from datetime import datetime

import pytest
from fastapi.routing import APIRoute
from sqlmodel import select

from api.files import DRAFT_MAX_CHARS, MATERIAL_MAX_CHARS
from main import app
from models import File, UserFrictionDaily
from services.core.auth_service import create_access_token
from services.features import friction_service
from services.features.friction_service import (
    CODE_IMPORT_NOT_SPLIT,
    SURFACE_AGENT_STREAM,
    SURFACE_DRAFT_IMPORT,
    SURFACE_MATERIAL_BATCH_IMPORT,
    SURFACE_MATERIAL_UPLOAD,
    SURFACE_REFERENCE_UPLOAD,
    UNSEEN_SURFACES,
    flush_pending_friction,
    record_friction,
)
from services.features.friction_service import _start_flusher as real_start_flusher
from tests._factories import make_file, make_project, make_user

pytestmark = pytest.mark.integration

REPORT_URL = "/api/v1/friction/events"
SECRET_NAME = "尚未公开的书名"


def _author(session, name: str = "friction_author"):
    user = make_user(session, name, email=f"{name}@example.com")
    project = make_project(session, user.id, name="作品")
    return user, project, {"Authorization": f"Bearer {create_access_token({'sub': user.id})}"}


def _rows(session) -> list[UserFrictionDaily]:
    flush_pending_friction()
    session.rollback()
    session.expire_all()
    return list(session.exec(select(UserFrictionDaily).order_by(UserFrictionDaily.code)).all())


def test_named_surfaces_are_real_routes():
    routes = {
        f"{method} {route.path}" for route in app.routes if isinstance(route, APIRoute) for method in route.methods
    }
    assert {
        SURFACE_DRAFT_IMPORT,
        SURFACE_REFERENCE_UPLOAD,
        SURFACE_MATERIAL_UPLOAD,
        SURFACE_MATERIAL_BATCH_IMPORT,
        SURFACE_AGENT_STREAM,
        *UNSEEN_SURFACES,
    } <= routes


# ==================== Central capture ====================


async def test_refusals_count_into_one_daily_row_without_the_concrete_path(client, db_session):
    user, _project, headers = _author(db_session)

    for file_id in ("missing-1", "missing-2", "missing-3"):
        response = await client.get(f"/api/v1/files/{file_id}", headers=headers)
        assert response.status_code == 404

    [row] = _rows(db_session)
    assert (row.user_id, row.surface, row.code) == (user.id, "GET /api/v1/files/{file_id}", "ERR_FILE_NOT_FOUND")
    assert row.occurrences == 3
    assert row.first_at <= row.last_at
    assert row.detail == {"http_status": 404}

    # A later flush adds to the same row.
    await client.get("/api/v1/files/missing-4", headers=headers)
    [row] = _rows(db_session)
    assert row.occurrences == 4


async def test_validation_and_conflict_refusals_are_recorded_with_numbers_only(client, db_session):
    _user, project, headers = _author(db_session)
    file = make_file(db_session, project.id, title=SECRET_NAME, file_type="draft", content="旧正文")

    invalid = await client.post(
        f"/api/v1/projects/{project.id}/files", headers=headers, json={"title": SECRET_NAME, "order": "x"}
    )
    conflict = await client.put(
        f"/api/v1/files/{file.id}", headers=headers, json={"content": "新正文", "base_revision": file.revision + 5}
    )
    assert (invalid.status_code, conflict.status_code) == (422, 409)

    conflict_row, invalid_row = _rows(db_session)
    assert (conflict_row.surface, conflict_row.code) == ("PUT /api/v1/files/{file_id}", "ERR_RESOURCE_CONFLICT")
    assert (invalid_row.surface, invalid_row.code) == (
        "POST /api/v1/projects/{project_id}/files", "ERR_VALIDATION_ERROR",
    )
    for row in (conflict_row, invalid_row):
        assert set(row.detail) == {"http_status", "request_bytes"}
        assert all(type(value) is int for value in row.detail.values())


async def test_anonymous_unauthorized_and_unmatched_requests_are_not_recorded(client, db_session):
    _user, _project, headers = _author(db_session)

    answers = [
        await client.get("/api/v1/files/anything"),
        await client.get("/api/v1/files/anything", headers={"Authorization": "Bearer nope"}),
        await client.get("/api/v1/no-such-route", headers=headers),
        await client.patch("/api/v1/projects", headers=headers),
        await client.post("/api/auth/login", data={"username": "nobody", "password": "wrong"}),
    ]

    assert [answer.status_code for answer in answers][:4] == [401, 401, 404, 405]
    assert _rows(db_session) == []


async def test_used_up_ai_messages_stay_with_the_activation_event(client, db_session, monkeypatch):
    from services.quota_service import quota_service

    _user, project, headers = _author(db_session)
    body = {"project_id": project.id, "message": "继续写"}
    monkeypatch.setattr(quota_service, "check_ai_conversation_quota", lambda *_a, **_k: (False, 3, 3))
    refused = await client.post("/api/v1/agent/stream", headers=headers, json=body)
    assert refused.status_code == 402
    assert _rows(db_session) == []

    # Any other refusal of the same entry is still recorded.
    missing = await client.post("/api/v1/agent/stream", headers=headers, json={**body, "project_id": "missing"})
    assert 400 <= missing.status_code < 500
    [row] = _rows(db_session)
    assert row.surface == SURFACE_AGENT_STREAM


async def test_the_answer_does_not_depend_on_recording(client, db_session, monkeypatch):
    _user, _project, headers = _author(db_session)
    expected = await client.get("/api/v1/files/missing", headers=headers)
    friction_service._pending.clear()

    def broken(*_args, **_kwargs):
        raise RuntimeError("recording is broken")

    with monkeypatch.context() as patch:
        patch.setattr(friction_service, "beijing_today", broken)
        answer = await client.get("/api/v1/files/missing", headers=headers)
    assert (answer.status_code, answer.json()) == (expected.status_code, expected.json())

    # The write itself failing is just as invisible.
    monkeypatch.setattr(friction_service, "_upsert", broken)
    answer = await client.get("/api/v1/files/missing", headers=headers)
    assert (answer.status_code, answer.json()) == (expected.status_code, expected.json())
    assert _rows(db_session) == []


def test_record_survives_a_rolled_back_request(db_session):
    user, project, _headers = _author(db_session)

    db_session.add(File(project_id=project.id, title="未提交", file_type="draft", content=""))
    db_session.flush()
    record_friction(user.id, SURFACE_DRAFT_IMPORT, "ERR_FILE_TOO_LARGE", {"bytes": 9})
    db_session.rollback()

    [row] = _rows(db_session)
    assert (row.code, row.occurrences) == ("ERR_FILE_TOO_LARGE", 1)
    assert db_session.exec(select(File).where(File.title == "未提交")).first() is None


def test_one_unwritable_row_does_not_lose_the_others(db_session):
    user, _project, _headers = _author(db_session)
    record_friction("no-such-account", SURFACE_DRAFT_IMPORT, "ERR_FILE_TOO_LARGE")
    record_friction(user.id, SURFACE_DRAFT_IMPORT, "ERR_FILE_TOO_LARGE")

    [row] = _rows(db_session)
    assert row.user_id == user.id


def test_background_flush_writes_a_storm_without_a_shutdown(db_session, monkeypatch):
    user, _project, _headers = _author(db_session)
    writes: list[int] = []
    original = friction_service._upsert

    def counted(session, key, entry):
        writes.append(entry.occurrences)
        original(session, key, entry)

    monkeypatch.setattr(friction_service, "_start_flusher", real_start_flusher)
    monkeypatch.setattr(friction_service, "_upsert", counted)
    monkeypatch.setattr(friction_service, "FLUSH_INTERVAL_SECONDS", 0.05)
    for _ in range(200):
        record_friction(user.id, SURFACE_DRAFT_IMPORT, "ERR_FILE_TOO_LARGE")
    deadline = time.monotonic() + 10
    while friction_service._flusher_running and time.monotonic() < deadline:
        time.sleep(0.01)

    assert not friction_service._flusher_running
    [row] = _rows(db_session)
    assert row.occurrences == 200
    assert sum(writes) == 200
    assert len(writes) < 50


def test_day_is_beijing_and_detail_and_log_hold_numbers_only(db_session, monkeypatch, caplog):
    user, _project, _headers = _author(db_session)
    monkeypatch.setattr(friction_service, "utcnow", lambda: datetime(2026, 12, 28, 16, 30))

    with caplog.at_level(logging.WARNING, logger=friction_service.logger.name):
        record_friction(user.id, SURFACE_DRAFT_IMPORT, "ERR_FILE_TOO_LARGE", {
            "bytes": 10, "count": None, "limit": "8", "filename": SECRET_NAME, "extension": SECRET_NAME,
        })

    [row] = _rows(db_session)
    assert row.day.isoformat() == "2026-12-29"
    assert row.detail == {"bytes": 10}
    [record] = [record for record in caplog.records if record.getMessage() == "User friction"]
    assert record.custom_fields["code"] == "ERR_FILE_TOO_LARGE"
    assert SECRET_NAME not in str(record.custom_fields)


# ==================== Failures inside a 200 answer ====================


async def test_manuscript_import_records_each_refused_file(client, db_session):
    _user, project, headers = _author(db_session)
    too_long = "字" * (DRAFT_MAX_CHARS + 1)

    response = await client.post(
        f"/api/v1/projects/{project.id}/files/upload-drafts",
        headers=headers,
        files=[
            ("files", (f"{SECRET_NAME}: 上.txt", too_long.encode("utf-8"), "text/plain")),
            ("files", (f"{SECRET_NAME}.docx", b"PK", "application/octet-stream")),
            ("files", (f"1.{SECRET_NAME}", b"text", "text/plain")),
            ("files", ("正常.txt", "短短一章".encode(), "text/plain")),
        ],
    )
    assert response.status_code == 200
    assert len(response.json()["errors"]) == 3

    too_long_row, type_row = _rows(db_session)
    assert (too_long_row.surface, too_long_row.code) == (SURFACE_DRAFT_IMPORT, "ERR_FILE_CONTENT_TOO_LONG")
    assert too_long_row.detail == {
        "count": DRAFT_MAX_CHARS + 1,
        "limit": DRAFT_MAX_CHARS,
        "bytes": 3 * (DRAFT_MAX_CHARS + 1),
        "extension": "txt",
    }
    assert (type_row.code, type_row.occurrences) == ("ERR_FILE_TYPE_INVALID", 2)
    assert type_row.detail["extension"] == "other"
    assert SECRET_NAME not in json.dumps([too_long_row.detail, type_row.detail], ensure_ascii=False)


async def test_long_manuscript_without_recognised_headings_is_recorded(client, db_session):
    _user, project, headers = _author(db_session)
    unsplit = "没有章节标题的正文。\n" * 2_000
    split = "\n".join(f"第{number}章 标题\n" + "正文" * 6_000 for number in (1, 2))

    response = await client.post(
        f"/api/v1/projects/{project.id}/files/upload-drafts?include_content=false",
        headers=headers,
        files=[
            ("files", ("整本.md", unsplit.encode("utf-8"), "text/markdown")),
            ("files", ("分好章.txt", split.encode("utf-8"), "text/plain")),
            ("files", ("一章.txt", ("第三章 归来\n" + "正文" * 15_000).encode("utf-8"), "text/plain")),
        ],
    )
    assert response.json()["total"] == 4

    [row] = _rows(db_session)
    assert row.code == CODE_IMPORT_NOT_SPLIT
    assert row.detail == {"count": len(unsplit), "bytes": len(unsplit.encode("utf-8")), "extension": "md"}


async def test_reference_upload_refusal_is_recorded_once_with_its_count(client, db_session):
    _user, project, headers = _author(db_session)

    response = await client.post(
        f"/api/v1/projects/{project.id}/files/upload",
        headers=headers,
        files={"file": ("资料.txt", b"a" * (MATERIAL_MAX_CHARS + 1), "text/plain")},
    )
    assert response.status_code == 400

    [row] = _rows(db_session)
    assert (row.surface, row.code, row.occurrences) == (SURFACE_REFERENCE_UPLOAD, "ERR_FILE_CONTENT_TOO_LONG", 1)
    assert row.detail["count"] == MATERIAL_MAX_CHARS + 1
    assert row.detail["limit"] == MATERIAL_MAX_CHARS


# ==================== Reports from the page ====================


async def test_page_report_counts_with_the_route_it_stands_for(client, db_session):
    user, _project, headers = _author(db_session)

    response = await client.post(REPORT_URL, headers=headers, json={
        "surface": "draft_import", "code": "ERR_FILE_TOO_LARGE", "extension": "txt",
        "bytes": 9_000_000, "limit": 8_000_000,
    })
    assert response.status_code == 204

    [row] = _rows(db_session)
    assert (row.user_id, row.surface, row.code) == (user.id, SURFACE_DRAFT_IMPORT, "ERR_FILE_TOO_LARGE")
    assert row.detail == {"bytes": 9_000_000, "limit": 8_000_000, "extension": "txt"}


@pytest.mark.parametrize("extra", [
    {"filename": SECRET_NAME},
    {"message": "free text"},
    {"code": "SOMETHING_ELSE"},
    {"surface": "somewhere"},
    {"extension": SECRET_NAME},
    {"bytes": "9000000"},
    {"count": -1},
    {"http_status": 7},
])
async def test_page_report_rejects_free_text(client, db_session, extra):
    _user, _project, headers = _author(db_session)
    body = {"surface": "draft_import", "code": "ERR_FILE_TOO_LARGE", **extra}

    assert (await client.post(REPORT_URL, headers=headers, json=body)).status_code == 422
    assert _rows(db_session) == []


async def test_page_report_needs_an_account_and_is_rate_limited(client, db_session):
    _user, _project, headers = _author(db_session)
    body = {"surface": "material_upload", "code": "UPLOAD_NETWORK_FAILED"}

    assert (await client.post(REPORT_URL, json=body)).status_code == 401
    statuses = [(await client.post(REPORT_URL, headers=headers, json=body)).status_code for _ in range(61)]
    assert statuses == [204] * 60 + [429]
    [row] = _rows(db_session)
    assert (row.surface, row.occurrences) == (SURFACE_MATERIAL_UPLOAD, 60)
