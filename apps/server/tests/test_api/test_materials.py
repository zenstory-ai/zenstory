"""
Tests for Materials API - Material library management.

Tests material library endpoints:
- POST /api/v1/materials/upload - Upload material
- GET /api/v1/materials - Get material list
- GET /api/v1/materials/library-summary - Get library summary
- GET /api/v1/materials/search - Search materials
- GET /api/v1/materials/{novel_id} - Get material detail
- DELETE /api/v1/materials/{novel_id} - Delete material
"""

import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import AsyncClient
from sqlmodel import Session, select
from starlette.datastructures import UploadFile

import api.materials.upload as materials_upload_api
from api.materials.constants import MAX_FILE_SIZE, MAX_TEXT_CHARACTERS
from config.upload_storage import UploadStorageSettings
from core.error_codes import ErrorCode
from core.error_handler import APIException
from models import User
from models.material_models import (
    Chapter,
    Character,
    CharacterRelationship,
    GoldenFinger,
    IngestionJob,
    Novel,
    Story,
    StoryLine,
    WorldView,
)
from models.subscription import SubscriptionPlan, UsageQuota, UserSubscription
from services.infra.upload_storage import S3UploadStorage, UploadReferenceError
from services.material.novel_text import decode_novel_bytes
from tests._factories import auth_token_for, make_file, make_pro_user, make_project, make_user
from tests.quota_periods import current_month_start

# ==================== Helper Functions ====================


def make_novel_text(label: str = "", chapters: int = 2) -> str:
    """A small novel the shared chapter splitter accepts (>= 100 chars per chapter)."""
    body = f"{label}这是一段用于测试的正文内容。" * 12
    return "\n".join(f"第{index}章 测试\n{body}" for index in range(1, chapters + 1))


NOVEL_BYTES = make_novel_text().encode("utf-8")


@pytest.fixture(autouse=True)
def stub_flow_dispatch(monkeypatch):
    async def _fake_start_flow_deployment(*args, **kwargs):
        return "flow-run-test"

    monkeypatch.setattr(
        materials_upload_api,
        "_start_flow_deployment",
        _fake_start_flow_deployment,
    )


async def create_test_user(client: AsyncClient, db_session, username: str = "testuser") -> tuple[User, str]:
    """Create a Pro test user and return (user, token)."""
    user, _headers = make_pro_user(
        db_session,
        username,
        features={
            "materials_library_access": True,
            "material_uploads": 5,
            "material_decompositions": 5,
            "ai_conversations_per_day": -1,
            "max_projects": -1,
        },
    )
    return user, auth_token_for(user)


def create_test_novel(db_session, user_id: str, title: str = "Test Novel") -> Novel:
    """Create a test novel."""
    novel = Novel(user_id=user_id, title=title, author="Test Author")
    db_session.add(novel)
    db_session.commit()
    return novel


def create_test_job(db_session, novel_id: int, status: str = "completed") -> IngestionJob:
    """Create a test ingestion job."""
    job = IngestionJob(
        novel_id=novel_id,
        source_path="/tmp/test.txt",
        status=status,
        total_chapters=10,
        processed_chapters=10,
    )
    db_session.add(job)
    db_session.commit()
    return job


# ==================== Upload Tests ====================


def test_decode_upload_text_falls_back_to_gb18030_when_detector_is_low_confidence():
    """GBK/GB18030 novels should decode correctly even when chardet guesses wrong."""
    content = "字" * 32

    decoded, _encoding = decode_novel_bytes(content.encode("gbk"))

    assert decoded == content


def test_decode_upload_text_strips_utf16_bom_from_character_count():
    """UTF-16 BOM should not count as an extra character."""
    content = "字" * 32

    decoded, _encoding = decode_novel_bytes(content.encode("utf-16"))

    assert decoded == content


@pytest.mark.integration
async def test_upload_material_success(client: AsyncClient, db_session):
    """Test successful material upload."""
    user, token = await create_test_user(client, db_session, "uploaduser1")

    # Create a test file
    file_content = NOVEL_BYTES
    file = ("test_novel.txt", io.BytesIO(file_content), "text/plain")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
        params={"title": "My Test Novel", "author": "Test Author"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "My Test Novel"
    assert data["status"] == "pending"
    assert "novel_id" in data
    assert "job_id" in data

    quota = db_session.exec(
        select(UsageQuota).where(UsageQuota.user_id == user.id)
    ).first()
    assert quota is not None
    db_session.refresh(quota)
    assert quota.material_decompositions_used == 1
    job = db_session.get(IngestionJob, data["job_id"])
    billing = json.loads(job.stage_progress)["billing"]
    assert datetime.fromisoformat(billing["quota_period_start"]).tzinfo == UTC


@pytest.mark.integration
async def test_upload_material_passes_response_job_id_to_dispatch(
    client: AsyncClient,
    db_session,
    monkeypatch,
    tmp_path,
):
    from config.material_settings import material_settings

    _, token = await create_test_user(client, db_session, "upload_exact_job")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))
    dispatched_job_ids: list[int] = []

    async def _capture_dispatch(*args, **kwargs):
        dispatched_job_ids.append(kwargs["job_id"])
        return "flow-run-test"

    monkeypatch.setattr(materials_upload_api, "_start_flow_deployment", _capture_dispatch)
    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("exact.txt", io.BytesIO(NOVEL_BYTES), "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert dispatched_job_ids == [response.json()["job_id"]]


@pytest.mark.integration
async def test_upload_material_reserve_none_never_dispatches_or_refunds(
    client: AsyncClient,
    db_session,
    monkeypatch,
    tmp_path,
):
    from config.material_settings import material_settings

    _, token = await create_test_user(client, db_session, "upload_consume_false")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.setattr(materials_upload_api, "check_quota", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        materials_upload_api.quota_service,
        "reserve_feature_quota",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        materials_upload_api.quota_service,
        "check_feature_quota",
        lambda *args, **kwargs: (True, 4, 5),
    )
    dispatch_calls: list[int] = []
    refund_calls: list[int] = []

    async def _capture_dispatch(*args, **kwargs):
        dispatch_calls.append(1)
        return "flow-run-test"

    monkeypatch.setattr(materials_upload_api, "_start_flow_deployment", _capture_dispatch)
    monkeypatch.setattr(
        materials_upload_api.quota_service,
        "release_feature_quota",
        lambda *args, **kwargs: refund_calls.append(1),
    )

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("denied.txt", io.BytesIO(NOVEL_BYTES), "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 402
    assert dispatch_calls == []
    assert refund_calls == []
    assert db_session.exec(select(Novel)).all() == []


@pytest.mark.integration
async def test_upload_pre_job_failure_does_not_refund_a_new_month_charge(
    client: AsyncClient,
    db_session,
    monkeypatch,
):
    """A reservation keeps its old period even if file I/O starts next month."""
    user, _ = await create_test_user(client, db_session, "upload_cross_month_io")
    current_period = datetime(2026, 9, 30, 16)
    old_period = datetime(2026, 8, 31, 16, tzinfo=UTC)
    now = datetime(2026, 10, 1, 1, tzinfo=UTC)
    quota = UsageQuota(
        user_id=user.id,
        period_start=now,
        period_end=now + timedelta(days=1),
        material_decompositions_used=1,
        monthly_period_start=current_period,
        monthly_period_end=datetime(2026, 10, 31, 16),
        last_reset_at=now,
    )
    db_session.add(quota)
    db_session.commit()
    monkeypatch.setattr("services.quota_service.utcnow", lambda: now)
    monkeypatch.setattr(materials_upload_api, "check_quota", lambda *a, **k: None)
    monkeypatch.setattr(
        materials_upload_api.quota_service,
        "reserve_feature_quota",
        lambda *a, **k: old_period,
    )

    class _FailingStorage:
        def put_material(self, **_kwargs):
            raise OSError("file write crossed month")

    monkeypatch.setattr(materials_upload_api, "get_upload_storage_or_503", _FailingStorage)

    with pytest.raises(APIException) as exc_info:
        await materials_upload_api.process_material_upload(
            client_ip=None,
            file=UploadFile(io.BytesIO(NOVEL_BYTES), filename="test.txt"),
            title=None,
            author=None,
            current_user=user,
            session=db_session,
        )
    assert exc_info.value.status_code == 503

    db_session.refresh(quota)
    assert quota.material_decompositions_used == 1
    assert db_session.exec(select(Novel).where(Novel.user_id == user.id)).all() == []


@pytest.mark.integration
async def test_upload_pre_job_failure_rolls_back_without_refund_io(client, db_session, monkeypatch):
    user, _ = await create_test_user(client, db_session, "upload_no_refund_gap")

    class _FailingStorage:
        def put_material(self, **_kwargs):
            raise OSError("file write failed")

    def unexpected_refund(*args, **kwargs):
        pytest.fail("No durable job exists; a rolled-back reservation must not be refunded")

    monkeypatch.setattr(materials_upload_api, "get_upload_storage_or_503", _FailingStorage)
    monkeypatch.setattr(materials_upload_api.quota_service, "release_feature_quota", unexpected_refund)
    with pytest.raises(APIException) as exc_info:
        await materials_upload_api.process_material_upload(
            client_ip=None,
            file=UploadFile(io.BytesIO(NOVEL_BYTES), filename="test.txt"),
            title=None, author=None, current_user=user, session=db_session,
        )
    assert exc_info.value.status_code == 503
    quota = db_session.exec(select(UsageQuota).where(UsageQuota.user_id == user.id)).one()
    assert quota.material_decompositions_used == 0
    assert db_session.exec(select(Novel).where(Novel.user_id == user.id)).all() == []


@pytest.mark.integration
async def test_upload_dispatch_failure_uses_period_reserved_before_job_creation(
    client: AsyncClient,
    db_session,
    monkeypatch,
    tmp_path,
):
    from config.material_settings import material_settings

    user, token = await create_test_user(client, db_session, "upload_cross_month_job")
    now = datetime(2026, 10, 1, 1, tzinfo=UTC)
    old_period = datetime(2026, 8, 31, 16, tzinfo=UTC)
    quota = UsageQuota(
        user_id=user.id,
        period_start=now,
        period_end=now + timedelta(days=1),
        material_decompositions_used=1,
        monthly_period_start=datetime(2026, 9, 30, 16),
        monthly_period_end=datetime(2026, 10, 31, 16),
        last_reset_at=now,
    )
    db_session.add(quota)
    db_session.commit()
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.setattr("services.quota_service.utcnow", lambda: now)
    monkeypatch.setattr(materials_upload_api, "check_quota", lambda *a, **k: None)
    monkeypatch.setattr(
        materials_upload_api.quota_service,
        "reserve_feature_quota",
        lambda *a, **k: old_period,
    )

    async def _dispatch_failure(*args, **kwargs):
        return None

    monkeypatch.setattr(materials_upload_api, "_start_flow_deployment", _dispatch_failure)

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("cross-month.txt", io.BytesIO(NOVEL_BYTES), "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 503
    db_session.refresh(quota)
    assert quota.material_decompositions_used == 1
    job = db_session.exec(select(IngestionJob).order_by(IngestionJob.id.desc())).first()
    billing = json.loads(job.stage_progress)["billing"]
    assert datetime.fromisoformat(billing["quota_period_start"]) == old_period
    assert billing["quota_refunded"] is False


def test_material_decompose_atomic_quota_consumption_caps_concurrent_requests(
    db_session,
):
    """Two real DB consumers racing for the last unit cannot both succeed."""

    user = make_user(db_session, "quota_atomic_cap")
    paid_plan = db_session.exec(
        select(SubscriptionPlan).where(SubscriptionPlan.name == "pro")
    ).first()
    if paid_plan is None:
        paid_plan = SubscriptionPlan(
            name="pro",
            display_name="Pro",
            display_name_en="Pro",
            price_monthly_cents=4900,
            price_yearly_cents=39900,
            features={"materials_library_access": True, "material_decompositions": 5},
            is_active=True,
        )
        db_session.add(paid_plan)
        db_session.commit()
        db_session.refresh(paid_plan)
    now = datetime.utcnow()
    db_session.add(
        UserSubscription(
            user_id=user.id,
            plan_id=paid_plan.id,
            status="active",
            current_period_start=now,
            current_period_end=now + timedelta(days=30),
        )
    )
    quota = UsageQuota(
        user_id=user.id,
        period_start=now,
        period_end=now + timedelta(days=30),
        material_decompositions_used=4,
        monthly_period_start=current_month_start(now),
        monthly_period_end=now + timedelta(days=30),
        last_reset_at=now,
    )
    db_session.add(quota)
    db_session.commit()

    def _reserve() -> bool:
        with Session(db_session.get_bind()) as isolated_session:
            return materials_upload_api.quota_service.reserve_feature_quota(
                isolated_session,
                user.id,
                "material_decompose",
            ) is not None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: _reserve(), range(2)))

    assert sorted(results) == [False, True]
    db_session.expire_all()
    stored_quota = db_session.exec(
        select(UsageQuota).where(UsageQuota.user_id == user.id)
    ).one()
    assert stored_quota.material_decompositions_used == 5


@pytest.mark.integration
@pytest.mark.parametrize("dispatch_raises", [False, True])
async def test_upload_reconciles_refund_after_failure_status_poisoned_session(
    client: AsyncClient, db_session, monkeypatch, tmp_path, dispatch_raises,
):
    from config.material_settings import material_settings

    user, _ = await create_test_user(
        client, db_session, f"uploadstatusfail{int(dispatch_raises)}",
    )
    username, email, password = user.username, user.email, user.hashed_password
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    async def _dispatch(*args, **kwargs):
        if dispatch_raises:
            raise RuntimeError("SDK dispatch failed")
        return None

    def _mark_failed(*args, **kwargs):
        # A real constraint violation leaves this Session unusable until rollback.
        db_session.add(User(username=username, email=email, hashed_password=password))
        db_session.flush()

    refund_calls = []
    original_release = materials_upload_api.quota_service.release_feature_quota

    def _release(*args, **kwargs):
        refund_calls.append(1)
        return original_release(*args, **kwargs)

    monkeypatch.setattr(materials_upload_api, "_start_flow_deployment", _dispatch)
    monkeypatch.setattr(materials_upload_api, "_mark_job_dispatch_failed", _mark_failed)
    monkeypatch.setattr(materials_upload_api.quota_service, "release_feature_quota", _release)

    expected_error = RuntimeError if dispatch_raises else APIException
    with pytest.raises(expected_error) as raised:
        await materials_upload_api.process_material_upload(
            client_ip=None,
            file=UploadFile(io.BytesIO(NOVEL_BYTES), filename="test.txt"),
            title=None, author=None, current_user=user, session=db_session,
        )
    if dispatch_raises:
        assert str(raised.value) == "SDK dispatch failed"
    else:
        assert raised.value.status_code == 503
    # A quota-only commit while job state cannot be persisted would leave a
    # crash window for a duplicate refund. Preserve durable charged state.
    assert refund_calls == []
    quota = db_session.exec(select(UsageQuota).where(UsageQuota.user_id == user.id)).one()
    assert quota.material_decompositions_used == 1
    job = db_session.exec(select(IngestionJob).order_by(IngestionJob.created_at.desc())).first()
    assert job.status == "pending"
    assert materials_upload_api.IngestionJobsService.get_billing(job)["quota_charged"] is True
    job.updated_at = datetime.utcnow() - timedelta(minutes=11)
    db_session.add(job)
    db_session.commit()
    service = materials_upload_api.IngestionJobsService()
    service.reconcile_stale_job(db_session, job)
    service.reconcile_stale_job(db_session, job)
    assert job.status == "failed"
    assert service.get_billing(job)["quota_refunded"] is True
    assert refund_calls == [1]
    db_session.refresh(quota)
    assert quota.material_decompositions_used == 0


@pytest.mark.integration
async def test_upload_material_accepts_content_at_character_limit(
    client: AsyncClient,
    db_session,
    monkeypatch,
    tmp_path,
):
    """Materials upload should accept files up to the 300k-character cap."""
    from config.material_settings import material_settings

    _, token = await create_test_user(client, db_session, "uploaduser_limit_ok")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    file_content = ("第一章\n" + "字" * (MAX_TEXT_CHARACTERS - 4)).encode("utf-8")
    file = ("limit_ok.txt", io.BytesIO(file_content), "text/plain")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200


@pytest.mark.integration
async def test_upload_material_accepts_gbk_content_at_character_limit(
    client: AsyncClient,
    db_session,
    monkeypatch,
    tmp_path,
):
    """GBK-encoded novels at the limit should not be rejected as oversized."""
    from config.material_settings import material_settings

    _, token = await create_test_user(client, db_session, "uploaduser_limit_ok_gbk")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    file_content = ("第一章\n" + "字" * (MAX_TEXT_CHARACTERS - 4)).encode("gbk")
    file = ("limit_ok_gbk.txt", io.BytesIO(file_content), "text/plain")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200


@pytest.mark.integration
async def test_upload_material_accepts_utf16_content_at_character_limit(
    client: AsyncClient,
    db_session,
    monkeypatch,
    tmp_path,
):
    """UTF-16 BOM novels at the limit should not be rejected as oversized."""
    from config.material_settings import material_settings

    _, token = await create_test_user(client, db_session, "uploaduser_limit_ok_utf16")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    file_content = ("第一章\n" + "字" * (MAX_TEXT_CHARACTERS - 4)).encode("utf-16")
    file = ("limit_ok_utf16.txt", io.BytesIO(file_content), "text/plain")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200


@pytest.mark.integration
async def test_upload_material_rejects_content_over_character_limit(
    client: AsyncClient,
    db_session,
    monkeypatch,
    tmp_path,
):
    """Materials upload should reject files over the 300k-character cap."""
    from config.material_settings import material_settings

    _, token = await create_test_user(client, db_session, "uploaduser_limit_too_long")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    file_content = ("第一章\n" + "字" * (MAX_TEXT_CHARACTERS - 3)).encode("utf-8")
    file = ("limit_too_long.txt", io.BytesIO(file_content), "text/plain")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 400
    payload = response.json()
    assert payload["detail"] == ErrorCode.FILE_CONTENT_TOO_LONG
    assert payload["error_code"] == ErrorCode.FILE_CONTENT_TOO_LONG


@pytest.mark.integration
async def test_upload_material_returns_503_when_flow_dispatch_fails(
    client: AsyncClient,
    db_session,
    monkeypatch,
    tmp_path,
):
    """Upload should fail visibly and leave a retryable failed material when dispatch fails."""
    from config.material_settings import material_settings

    user, token = await create_test_user(client, db_session, "upload_dispatch_fail")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    async def _failed_start_flow_deployment(*args, **kwargs):
        return None

    monkeypatch.setattr(
        materials_upload_api,
        "_start_flow_deployment",
        _failed_start_flow_deployment,
    )

    file_content = NOVEL_BYTES
    file = ("test_novel.txt", io.BytesIO(file_content), "text/plain")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
        params={"title": "Dispatch Failure Novel"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 503

    quota = db_session.exec(
        select(UsageQuota).where(UsageQuota.user_id == user.id)
    ).first()
    assert quota is not None
    assert quota.material_decompositions_used == 0

    novel = db_session.exec(
        select(Novel).where(Novel.user_id == user.id)
    ).first()
    assert novel is not None
    assert novel.title == "Dispatch Failure Novel"

    latest_job = db_session.exec(
        select(IngestionJob)
        .where(IngestionJob.novel_id == novel.id)
        .order_by(IngestionJob.created_at.desc())
    ).first()
    assert latest_job is not None
    assert latest_job.status == "failed"
    assert latest_job.error_message == ErrorCode.MATERIAL_DISPATCH_FAILED
    assert latest_job.completed_at is not None
    # The upload was refunded, so the job no longer holds a charged unit.
    billing = json.loads(latest_job.stage_progress)["billing"]
    assert billing["quota_charged"] is False
    assert billing["quota_refunded"] is True

    list_response = await client.get(
        "/api/v1/materials/list",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert list_response.status_code == 200
    assert list_response.json() == [
        {
            "id": novel.id,
            "title": "Dispatch Failure Novel",
            "author": None,
            "synopsis": None,
            "original_filename": "test_novel.txt",
            "created_at": novel.created_at.isoformat(),
            "updated_at": novel.updated_at.isoformat(),
            "status": "failed",
            "error_message": ErrorCode.MATERIAL_DISPATCH_FAILED,
            "chapters_count": 0,
            "enabled_stages": None,
            "trial_chapter_limit": None,
            "source_chapter_count": None,
            "novel_type": None,
            "detected_genre": None,
        }
    ]


@pytest.mark.integration
async def test_upload_material_sanitizes_filename(client: AsyncClient, db_session, monkeypatch, tmp_path):
    """Upload should sanitize dangerous filename segments before writing to disk."""
    from config.material_settings import material_settings

    _, token = await create_test_user(client, db_session, "uploaduser_sanitize")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    file_content = NOVEL_BYTES
    file = ("../unsafe/../../novel.txt", io.BytesIO(file_content), "text/plain")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    novel_id = response.json()["novel_id"]
    novel = db_session.get(Novel, novel_id)
    assert novel is not None

    source_meta = json.loads(novel.source_meta or "{}")
    file_path = source_meta.get("file_path", "")
    assert file_path
    assert str(tmp_path) in file_path
    assert ".." not in os.path.basename(file_path)


@pytest.mark.integration
async def test_upload_material_keeps_same_second_same_name_files_separate(
    client: AsyncClient,
    db_session,
    monkeypatch,
    tmp_path,
):
    """Same-user uploads with the same original filename must not overwrite each other."""
    from config.material_settings import material_settings

    user, token = await create_test_user(client, db_session, "uploaduser_same_second")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.setattr(
        materials_upload_api,
        "utcnow",
        lambda: datetime(2026, 1, 2, 3, 4, 5),
    )

    first_content = make_novel_text("First").encode("utf-8")
    second_content = make_novel_text("Second").encode("utf-8")

    first_response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("same-name.txt", io.BytesIO(first_content), "text/plain")},
        params={"title": "First Same Name Upload"},
        headers={"Authorization": f"Bearer {token}"},
    )
    second_response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("same-name.txt", io.BytesIO(second_content), "text/plain")},
        params={"title": "Second Same Name Upload"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200

    first_novel = db_session.get(Novel, first_response.json()["novel_id"])
    second_novel = db_session.get(Novel, second_response.json()["novel_id"])
    assert first_novel is not None
    assert second_novel is not None
    assert first_novel.user_id == user.id
    assert second_novel.user_id == user.id

    first_path = json.loads(first_novel.source_meta or "{}")["file_path"]
    second_path = json.loads(second_novel.source_meta or "{}")["file_path"]
    assert first_path != second_path
    assert os.path.basename(first_path).endswith("_same-name.txt")
    assert os.path.basename(second_path).endswith("_same-name.txt")

    with open(first_path, "rb") as f:
        assert f.read() == first_content
    with open(second_path, "rb") as f:
        assert f.read() == second_content


@pytest.mark.integration
async def test_upload_material_invalid_extension(client: AsyncClient, db_session):
    """Test upload with invalid file extension returns 400."""
    user, token = await create_test_user(client, db_session, "uploaduser2")

    # Try to upload a .pdf file (not allowed)
    file_content = b"PDF content"
    file = ("test.pdf", io.BytesIO(file_content), "application/pdf")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 400


@pytest.mark.integration
async def test_upload_material_requires_paid_materials_access(client: AsyncClient, db_session):
    """Free users should receive a feature-not-included error when uploading."""

    user = make_user(db_session, "freeuploaduser")

    login_response = await client.post(
        "/api/auth/login",
        data={"username": user.username, "password": "password123"},
    )
    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    file = ("test_novel.txt", io.BytesIO(b"hello"), "text/plain")
    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 402
    data = response.json()
    assert data["error_code"] == "ERR_FEATURE_NOT_INCLUDED"


async def _create_free_user_token(client: AsyncClient, db_session, username: str) -> str:

    make_user(db_session, username, email=f"{username}@example.com")
    login_response = await client.post(
        "/api/auth/login",
        data={"username": username, "password": "password123"},
    )
    assert login_response.status_code == 200
    return login_response.json()["access_token"]


def _quota_used(db_session, user_id: str) -> int:
    quota = db_session.exec(select(UsageQuota).where(UsageQuota.user_id == user_id)).first()
    if quota is None:
        return 0
    db_session.refresh(quota)
    return quota.material_decompositions_used


@pytest.mark.integration
async def test_upload_entitlement_checked_before_body_is_read(
    client: AsyncClient, db_session, monkeypatch
):
    """Free users are rejected before the multipart body is parsed or read."""
    token = await _create_free_user_token(client, db_session, "free_upload_early")

    async def _must_not_parse(_request):
        raise AssertionError("body parsed before entitlement check")

    monkeypatch.setattr(materials_upload_api, "_read_upload_file", _must_not_parse)

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("big.txt", io.BytesIO(NOVEL_BYTES), "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 402
    assert response.json()["error_code"] == "ERR_FEATURE_NOT_INCLUDED"


@pytest.mark.integration
async def test_upload_rejects_oversized_content_length_before_parsing(
    client: AsyncClient, db_session, monkeypatch
):
    user, token = await create_test_user(client, db_session, "upload_cl_precheck")
    monkeypatch.setattr(materials_upload_api, "MAX_UPLOAD_REQUEST_BYTES", 512)

    async def _must_not_parse(_request):
        raise AssertionError("oversized body was parsed")

    monkeypatch.setattr(materials_upload_api, "_read_upload_file", _must_not_parse)

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("big.txt", io.BytesIO(b"x" * 4096), "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 413
    assert response.json()["error_code"] == ErrorCode.FILE_TOO_LARGE
    assert _quota_used(db_session, user.id) == 0


@pytest.mark.integration
async def test_upload_reads_at_most_max_file_size_plus_one(
    client: AsyncClient, db_session, monkeypatch
):
    user, token = await create_test_user(client, db_session, "upload_bounded_read")
    monkeypatch.setattr(materials_upload_api, "MAX_FILE_SIZE", 1000)
    read_sizes: list[int] = []
    original_read = UploadFile.read

    async def _tracking_read(self, size: int = -1):
        read_sizes.append(size)
        return await original_read(self, size)

    monkeypatch.setattr(UploadFile, "read", _tracking_read)

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("big.txt", io.BytesIO(b"x" * 5000), "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 400
    assert response.json()["error_code"] == ErrorCode.FILE_TOO_LARGE
    assert read_sizes == [1001]
    assert _quota_used(db_session, user.id) == 0


def test_material_upload_size_limit_is_20mb():
    from api.materials.constants import MAX_FILE_SIZE

    assert MAX_FILE_SIZE == 20 * 1024 * 1024


@pytest.mark.integration
@pytest.mark.parametrize(
    ("content", "error_code"),
    [
        ("这是一篇超长却没有任何章节标题的文本。" * 1_800, ErrorCode.MATERIAL_NO_CHAPTERS),
        ("太短的无标题文本", ErrorCode.MATERIAL_TEXT_TOO_SHORT),
        ("第一章\n太短", ErrorCode.MATERIAL_TEXT_TOO_SHORT),
        # 101 characters in all, but the chapter itself is under the minimum.
        ("第一章\n" + "字" * 97, ErrorCode.MATERIAL_TEXT_TOO_SHORT),
        # Volume and episode lines are headings, so they never count as text.
        (
            "\n".join(f"第{i}集 主角离开这座城市" for i in range(1, 101)),
            ErrorCode.MATERIAL_TEXT_TOO_SHORT,
        ),
    ],
)
async def test_upload_without_chapters_is_rejected_without_charging(
    client: AsyncClient, db_session, monkeypatch, tmp_path, content, error_code
):
    from config.material_settings import material_settings

    user, token = await create_test_user(
        client, db_session, f"upload_no_chapters_{len(content)}"
    )
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("plain.txt", io.BytesIO(content.encode("utf-8")), "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 400
    assert response.json()["error_code"] == error_code
    assert _quota_used(db_session, user.id) == 0
    assert db_session.exec(select(Novel).where(Novel.user_id == user.id)).first() is None


@pytest.mark.integration
async def test_upload_accepts_headingless_short_story_and_exposes_format_fields(
    client: AsyncClient, db_session, monkeypatch, tmp_path
):
    """无章节标题短篇（<= 3万字）应被接收为单篇全文，且列表和详情返回体裁与题材字段。"""
    from config.material_settings import material_settings

    user, token = await create_test_user(client, db_session, "upload_short_piece")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    async def fake_dispatch(*_args, **_kwargs):
        return "fake-flow-run-short"

    monkeypatch.setattr(materials_upload_api, "_start_flow_deployment", fake_dispatch)

    short_content = "结婚第七年，我终于决定签下离婚协议。客厅里的灯亮了一夜。" * 20
    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("short_story.txt", io.BytesIO(short_content.encode("utf-8")), "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.text
    novel_id = response.json()["novel_id"]
    novel = db_session.get(Novel, novel_id)
    assert novel is not None
    meta = json.loads(novel.source_meta or "{}")
    assert meta["chapter_count"] == 1
    meta["novel_type"] = "web_short"
    meta["detected_genre"] = "都市情感/追妻"
    novel.source_meta = json.dumps(meta, ensure_ascii=False)
    db_session.add(novel)
    db_session.commit()

    list_resp = await client.get(
        "/api/v1/materials/list",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert list_resp.status_code == 200
    assert list_resp.json()[0]["novel_type"] == "web_short"
    assert list_resp.json()[0]["detected_genre"] == "都市情感/追妻"

    detail_resp = await client.get(
        f"/api/v1/materials/{novel_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert detail_resp.status_code == 200
    assert detail_resp.json()["novel_type"] == "web_short"
    assert detail_resp.json()["detected_genre"] == "都市情感/追妻"


@pytest.mark.integration
async def test_upload_over_chapter_limit_is_rejected_without_charging(
    client: AsyncClient, db_session, monkeypatch, tmp_path
):
    from config.material_settings import material_settings

    user, token = await create_test_user(client, db_session, "upload_too_many_chapters")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.setattr(material_settings, "MAX_CHAPTERS_PER_NOVEL", 2)

    response = await client.post(
        "/api/v1/materials/upload",
        files={
            "file": (
                "long.txt",
                io.BytesIO(make_novel_text(chapters=3).encode("utf-8")),
                "text/plain",
            )
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 400
    assert response.json()["error_code"] == ErrorCode.MATERIAL_TOO_MANY_CHAPTERS
    assert _quota_used(db_session, user.id) == 0


@pytest.mark.integration
async def test_upload_rejects_undecodable_bytes(client: AsyncClient, db_session):
    user, token = await create_test_user(client, db_session, "upload_bad_encoding")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("bad.txt", io.BytesIO(bytes([0x81, 0x30, 0xFF, 0xFF]) * 50), "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 400
    assert response.json()["error_code"] == ErrorCode.FILE_ENCODING_UNSUPPORTED
    assert _quota_used(db_session, user.id) == 0


@pytest.mark.integration
async def test_upload_is_rate_limited_per_user(client: AsyncClient, db_session, monkeypatch):
    _, token = await create_test_user(client, db_session, "upload_rate_limited")

    statuses = []
    for _ in range(materials_upload_api.UPLOAD_RATE_LIMIT_MAX_REQUESTS + 1):
        response = await client.post(
            "/api/v1/materials/upload",
            files={"file": ("wrong.pdf", io.BytesIO(b"x"), "application/pdf")},
            headers={"Authorization": f"Bearer {token}"},
        )
        statuses.append(response.status_code)

    assert statuses[:-1] == [400] * materials_upload_api.UPLOAD_RATE_LIMIT_MAX_REQUESTS
    assert statuses[-1] == 429


def test_upload_and_retry_routes_have_per_user_rate_limits():
    routes = {
        (route.path, tuple(sorted(route.methods))): route
        for route in materials_upload_api.router.routes
    }
    for path in ("/upload", "/{novel_id}/retry"):
        route = routes[(path, ("POST",))]
        limiters = [
            dep.call
            for dep in route.dependant.dependencies
            if getattr(dep.call, "rate_limit_key", None) is not None
        ]
        assert len(limiters) == 1, f"{path} is missing a per-user rate limit"
        assert limiters[0].rate_limit_window_seconds > 0


@pytest.mark.integration
async def test_upload_material_without_auth(client: AsyncClient, db_session):
    """Test upload without authentication returns 401."""
    file_content = b"Test content"
    file = ("test.txt", io.BytesIO(file_content), "text/plain")

    response = await client.post(
        "/api/v1/materials/upload",
        files={"file": file},
    )

    assert response.status_code == 401


@pytest.mark.integration
async def test_internal_worker_download_success(client: AsyncClient, db_session, monkeypatch, tmp_path):
    """Worker internal endpoint should download file with valid internal token."""
    from config.material_settings import material_settings

    user, _ = await create_test_user(client, db_session, "workerdownload1")
    monkeypatch.setenv("MATERIAL_INTERNAL_TOKEN", "worker-token")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    filename = f"{user.id}_20260219_test.txt"
    file_path = tmp_path / filename
    file_path.write_text("worker file content", encoding="utf-8")

    response = await client.get(
        f"/api/v1/materials/internal/system/files/{filename}",
        params={"user_id": user.id},
        headers={"X-Internal-Token": "worker-token"},
    )

    assert response.status_code == 200
    assert response.text == "worker file content"


def _enable_test_s3(monkeypatch):
    monkeypatch.setenv("UPLOAD_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("UPLOAD_S3_ENDPOINT", "https://objects.example.test")
    monkeypatch.setenv("UPLOAD_S3_REGION", "auto")
    monkeypatch.setenv("UPLOAD_S3_BUCKET", "zenstory-stage")
    monkeypatch.setenv("UPLOAD_S3_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("UPLOAD_S3_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setenv("UPLOAD_S3_URL_STYLE", "virtual")


@pytest.mark.integration
async def test_s3_mode_worker_can_download_legacy_local_material(
    client: AsyncClient, db_session, monkeypatch, tmp_path
):
    from config.material_settings import material_settings

    user, _ = await create_test_user(client, db_session, "legacy_s3_worker")
    _enable_test_s3(monkeypatch)
    monkeypatch.setenv("MATERIAL_INTERNAL_TOKEN", "worker-token")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))
    filename = f"{user.id}_20261007_0000000000000000_migration_fixture.txt"
    (tmp_path / filename).write_bytes(b"legacy worker bytes")

    response = await client.get(
        f"/api/v1/materials/internal/system/files/{filename}",
        params={"user_id": user.id},
        headers={"X-Internal-Token": "worker-token"},
    )

    assert response.status_code == 200
    assert response.content == b"legacy worker bytes"


@pytest.mark.integration
async def test_s3_mode_legacy_local_material_missing_is_404(
    client: AsyncClient, db_session, monkeypatch, tmp_path
):
    from config.material_settings import material_settings

    user, _ = await create_test_user(client, db_session, "legacy_s3_missing")
    _enable_test_s3(monkeypatch)
    monkeypatch.setenv("MATERIAL_INTERNAL_TOKEN", "worker-token")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))
    filename = f"{user.id}_20261007_0000000000000000_missing.txt"

    response = await client.get(
        f"/api/v1/materials/internal/system/files/{filename}",
        params={"user_id": user.id},
        headers={"X-Internal-Token": "worker-token"},
    )

    assert response.status_code == 404


@pytest.mark.integration
async def test_s3_mode_legacy_local_material_rejects_symlink_and_oversize(
    client: AsyncClient, db_session, monkeypatch, tmp_path
):
    from config.material_settings import material_settings

    user, _ = await create_test_user(client, db_session, "legacy_s3_unsafe")
    _enable_test_s3(monkeypatch)
    monkeypatch.setenv("MATERIAL_INTERNAL_TOKEN", "worker-token")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))
    outside = tmp_path.parent / "outside-legacy.txt"
    outside.write_bytes(b"outside")
    symlink_name = f"{user.id}_20261007_0000000000000000_symlink.txt"
    (tmp_path / symlink_name).symlink_to(outside)

    symlink_response = await client.get(
        f"/api/v1/materials/internal/system/files/{symlink_name}",
        params={"user_id": user.id},
        headers={"X-Internal-Token": "worker-token"},
    )
    assert symlink_response.status_code == 403

    oversized_name = f"{user.id}_20261007_0000000000000000_oversized.txt"
    with (tmp_path / oversized_name).open("wb") as handle:
        handle.truncate(MAX_FILE_SIZE + 1)
    oversized_response = await client.get(
        f"/api/v1/materials/internal/system/files/{oversized_name}",
        params={"user_id": user.id},
        headers={"X-Internal-Token": "worker-token"},
    )
    assert oversized_response.status_code == 413

    with pytest.raises(UploadReferenceError):
        materials_upload_api._read_legacy_local_material(
            f"{user.id}_../outside.txt",
            user.id,
        )


@pytest.mark.integration
async def test_s3_mode_opaque_material_still_reads_private_object(
    client: AsyncClient, db_session, monkeypatch
):
    user, _ = await create_test_user(client, db_session, "opaque_s3_owner")
    monkeypatch.setenv("MATERIAL_INTERNAL_TOKEN", "worker-token")
    object_name = f"{'a' * 32}.txt"
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=b"private object bytes")

    settings = UploadStorageSettings.from_environment(
        {
            "UPLOAD_STORAGE_BACKEND": "s3",
            "UPLOAD_S3_ENDPOINT": "https://objects.example.test",
            "UPLOAD_S3_REGION": "auto",
            "UPLOAD_S3_BUCKET": "zenstory-stage",
            "UPLOAD_S3_ACCESS_KEY_ID": "test-access",
            "UPLOAD_S3_SECRET_ACCESS_KEY": "test-secret",
            "UPLOAD_S3_URL_STYLE": "virtual",
        }
    )
    storage = S3UploadStorage(
        settings,
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    monkeypatch.setattr(materials_upload_api, "get_upload_storage_or_503", lambda: storage)

    response = await client.get(
        f"/api/v1/materials/internal/system/files/{object_name}",
        params={"user_id": user.id},
        headers={"X-Internal-Token": "worker-token"},
    )

    assert response.status_code == 200
    assert response.content == b"private object bytes"
    assert len(requests) == 1
    assert requests[0].url.path == f"/material/{user.id}/{object_name}"


@pytest.mark.integration
async def test_internal_worker_download_invalid_token(client: AsyncClient, db_session, monkeypatch, tmp_path):
    """Worker internal endpoint should reject invalid token."""
    from config.material_settings import material_settings

    user, _ = await create_test_user(client, db_session, "workerdownload2")
    monkeypatch.setenv("MATERIAL_INTERNAL_TOKEN", "worker-token")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    filename = f"{user.id}_20260219_test.txt"
    file_path = tmp_path / filename
    file_path.write_text("worker file content", encoding="utf-8")

    response = await client.get(
        f"/api/v1/materials/internal/system/files/{filename}",
        params={"user_id": user.id},
        headers={"X-Internal-Token": "wrong-token"},
    )

    assert response.status_code == 401


@pytest.mark.integration
async def test_internal_worker_download_user_mismatch(client: AsyncClient, db_session, monkeypatch, tmp_path):
    """Worker internal endpoint should block cross-user file access."""
    from config.material_settings import material_settings

    owner, _ = await create_test_user(client, db_session, "workerdownload3")
    other_user, _ = await create_test_user(client, db_session, "workerdownload4")
    _enable_test_s3(monkeypatch)
    monkeypatch.setenv("MATERIAL_INTERNAL_TOKEN", "worker-token")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    filename = f"{owner.id}_20260219_test.txt"
    file_path = tmp_path / filename
    file_path.write_text("worker file content", encoding="utf-8")

    response = await client.get(
        f"/api/v1/materials/internal/system/files/{filename}",
        params={"user_id": other_user.id},
        headers={"X-Internal-Token": "worker-token"},
    )

    assert response.status_code == 403


# ==================== Get Materials List Tests ====================


@pytest.mark.integration
async def test_get_materials_empty(client: AsyncClient, db_session):
    """Test getting materials when user has none."""
    user, token = await create_test_user(client, db_session, "listuser1")

    response = await client.get(
        "/api/v1/materials/list",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 0


@pytest.mark.integration
async def test_get_materials_with_data(client: AsyncClient, db_session):
    """Test getting materials list with data."""
    user, token = await create_test_user(client, db_session, "listuser2")

    # Create novels with jobs
    novel1 = create_test_novel(db_session, user.id, "Novel 1")
    novel2 = create_test_novel(db_session, user.id, "Novel 2")
    novel1.source_meta = json.dumps({"original_filename": "novel1.txt"})
    create_test_job(db_session, novel1.id, "completed")
    processing_job = create_test_job(db_session, novel2.id, "processing")
    processing_job.error_message = "raw worker exception at /app/uploads/x.txt"
    db_session.add(processing_job)
    db_session.commit()

    # Add chapters to novel1
    chapter = Chapter(novel_id=novel1.id, chapter_number=1, title="Chapter 1")
    db_session.add(chapter)
    db_session.commit()

    response = await client.get(
        "/api/v1/materials/list",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2
    # Check that chapters_count is included
    novel1_item = next((item for item in data if item["title"] == "Novel 1"), None)
    assert novel1_item is not None
    assert novel1_item["chapters_count"] == 1
    assert novel1_item["original_filename"] == "novel1.txt"
    novel2_item = next((item for item in data if item["title"] == "Novel 2"), None)
    assert novel2_item is not None
    # Legacy free-text errors never reach users; they collapse to a code.
    assert novel2_item["error_message"] == ErrorCode.MATERIAL_DECOMPOSE_FAILED


@pytest.mark.integration
async def test_get_materials_excludes_deleted(client: AsyncClient, db_session):
    """Test that materials list excludes soft-deleted novels."""
    from datetime import datetime

    user, token = await create_test_user(client, db_session, "listuser3")

    novel1 = create_test_novel(db_session, user.id, "Active Novel")
    novel2 = create_test_novel(db_session, user.id, "Deleted Novel")
    novel2.deleted_at = datetime.utcnow()
    db_session.commit()

    create_test_job(db_session, novel1.id, "completed")
    create_test_job(db_session, novel2.id, "completed")

    response = await client.get(
        "/api/v1/materials/list",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["title"] == "Active Novel"


@pytest.mark.integration
async def test_get_materials_user_isolation(client: AsyncClient, db_session):
    """Test that users can only see their own materials."""
    user1, token1 = await create_test_user(client, db_session, "listuser4")
    user2, _ = await create_test_user(client, db_session, "listuser5")

    # Create novel for user2
    novel2 = create_test_novel(db_session, user2.id, "User2 Novel")
    create_test_job(db_session, novel2.id, "completed")

    # Get materials as user1
    response = await client.get(
        "/api/v1/materials/list",
        headers={"Authorization": f"Bearer {token1}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 0  # User1 should see nothing


# ==================== Library Summary Tests ====================


@pytest.mark.integration
async def test_get_library_summary_empty(client: AsyncClient, db_session):
    """Test library summary when user has no materials."""
    user, token = await create_test_user(client, db_session, "summaryuser1")

    response = await client.get(
        "/api/v1/materials/library-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 0


@pytest.mark.integration
async def test_get_library_summary_only_completed(client: AsyncClient, db_session):
    """Test that library summary only includes completed novels."""
    user, token = await create_test_user(client, db_session, "summaryuser2")

    # Create novels with different statuses
    novel_completed = create_test_novel(db_session, user.id, "Completed Novel")
    novel_processing = create_test_novel(db_session, user.id, "Processing Novel")
    novel_failed = create_test_novel(db_session, user.id, "Failed Novel")

    create_test_job(db_session, novel_completed.id, "completed")
    create_test_job(db_session, novel_processing.id, "processing")
    create_test_job(db_session, novel_failed.id, "failed")

    response = await client.get(
        "/api/v1/materials/library-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["title"] == "Completed Novel"


@pytest.mark.integration
async def test_get_library_summary_includes_completed_with_errors(client: AsyncClient, db_session):
    """Partially completed materials should remain available in reference library."""
    user, token = await create_test_user(client, db_session, "summaryuser_partial")

    novel = create_test_novel(db_session, user.id, "Partial Novel")
    create_test_job(db_session, novel.id, "completed_with_errors")

    character = Character(novel_id=novel.id, name="Partial Hero")
    db_session.add(character)
    db_session.commit()

    response = await client.get(
        "/api/v1/materials/library-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["title"] == "Partial Novel"
    assert data[0]["status"] == "completed_with_errors"
    assert data[0]["counts"]["characters"] == 1


@pytest.mark.integration
async def test_get_library_summary_with_counts(client: AsyncClient, db_session):
    """Test library summary returns correct entity counts."""
    user, token = await create_test_user(client, db_session, "summaryuser3")

    novel = create_test_novel(db_session, user.id, "Novel With Entities")
    create_test_job(db_session, novel.id, "completed")

    # Add entities
    character1 = Character(novel_id=novel.id, name="Character 1")
    character2 = Character(novel_id=novel.id, name="Character 2")
    db_session.add_all([character1, character2])
    db_session.commit()  # Commit first to get character IDs

    worldview = WorldView(novel_id=novel.id, power_system="Test Power System")
    db_session.add(worldview)

    golden_finger = GoldenFinger(novel_id=novel.id, name="Golden Finger 1")
    db_session.add(golden_finger)

    storyline = StoryLine(novel_id=novel.id, title="Story Line 1")
    db_session.add(storyline)
    db_session.commit()
    db_session.refresh(storyline)

    db_session.add(
        Story(
            story_line_id=storyline.id,
            title="Story 1",
            synopsis="Story in summary counts",
        )
    )

    # Now create relationship with committed character IDs
    relationship = CharacterRelationship(
        novel_id=novel.id,
        character_a_id=character1.id,
        character_b_id=character2.id,
        relationship_type="friend",
    )
    db_session.add(relationship)
    db_session.commit()

    response = await client.get(
        "/api/v1/materials/library-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1

    counts = data[0]["counts"]
    assert counts["characters"] == 2
    assert counts["worldview"] == 1
    assert counts["golden_fingers"] == 1
    assert counts["stories"] == 1
    assert counts["storylines"] == 1
    assert counts["relationships"] == 1


@pytest.mark.integration
async def test_get_material_status_reconciles_stale_pending_job(client: AsyncClient, db_session):
    """Status endpoint should fail stale pending jobs instead of leaving them hanging forever."""
    user, token = await create_test_user(client, db_session, "statususer1")

    novel = create_test_novel(db_session, user.id, "Stale Pending Novel")
    job = IngestionJob(
        novel_id=novel.id,
        source_path="/tmp/test.txt",
        status="pending",
        total_chapters=10,
        processed_chapters=0,
    )
    stale_time = datetime.utcnow() - timedelta(hours=1)
    job.created_at = stale_time
    job.updated_at = stale_time
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)

    response = await client.get(
        f"/api/v1/materials/{novel.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "failed"
    assert data["error_message"] == ErrorCode.MATERIAL_DISPATCH_TIMEOUT


# ==================== Search Tests ====================


@pytest.mark.integration
async def test_search_materials_empty_query(client: AsyncClient, db_session):
    """Test search with no completed novels returns empty."""
    user, token = await create_test_user(client, db_session, "searchuser1")

    response = await client.get(
        "/api/v1/materials/search",
        params={"q": "test"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 0


@pytest.mark.integration
async def test_search_materials_characters(client: AsyncClient, db_session):
    """Test searching for characters."""
    user, token = await create_test_user(client, db_session, "searchuser2")

    novel = create_test_novel(db_session, user.id, "Search Novel")
    create_test_job(db_session, novel.id, "completed")

    character = Character(
        novel_id=novel.id, name="Zhang San", description="A brave warrior"
    )
    db_session.add(character)
    db_session.commit()

    response = await client.get(
        "/api/v1/materials/search",
        params={"q": "Zhang"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) >= 1
    assert any(item["entity_type"] == "characters" for item in data)


@pytest.mark.integration
async def test_search_materials_includes_completed_with_errors(client: AsyncClient, db_session):
    """Search should include partially completed materials with usable entities."""
    user, token = await create_test_user(client, db_session, "searchuser_partial")

    novel = create_test_novel(db_session, user.id, "Partial Search Novel")
    create_test_job(db_session, novel.id, "completed_with_errors")

    character = Character(novel_id=novel.id, name="Partial Hero")
    db_session.add(character)
    db_session.commit()

    response = await client.get(
        "/api/v1/materials/search",
        params={"q": "Partial"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert any(
        item["novel_title"] == "Partial Search Novel"
        and item["entity_type"] == "characters"
        and item["name"] == "Partial Hero"
        for item in data
    )


@pytest.mark.integration
async def test_search_materials_stories(client: AsyncClient, db_session):
    """Search should return story entities shown in the reference library summary."""
    user, token = await create_test_user(client, db_session, "searchuser_stories")

    novel = create_test_novel(db_session, user.id, "Story Search Novel")
    create_test_job(db_session, novel.id, "completed")

    storyline = StoryLine(novel_id=novel.id, title="Main Arc")
    db_session.add(storyline)
    db_session.commit()
    db_session.refresh(storyline)

    story = Story(
        story_line_id=storyline.id,
        title="Moonlit Betrayal",
        synopsis="A secret betrayal changes the hero's route.",
    )
    db_session.add(story)
    db_session.commit()
    db_session.refresh(story)

    response = await client.get(
        "/api/v1/materials/search",
        params={"q": "Moonlit"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert any(
        item["novel_title"] == "Story Search Novel"
        and item["entity_type"] == "stories"
        and item["entity_id"] == story.id
        and item["name"] == "Moonlit Betrayal"
        for item in data
    )


@pytest.mark.integration
async def test_search_materials_only_completed(client: AsyncClient, db_session):
    """Test that search only includes completed novels."""
    user, token = await create_test_user(client, db_session, "searchuser3")

    novel_completed = create_test_novel(db_session, user.id, "Completed")
    novel_processing = create_test_novel(db_session, user.id, "Processing")

    create_test_job(db_session, novel_completed.id, "completed")
    create_test_job(db_session, novel_processing.id, "processing")

    # Add characters to both
    char1 = Character(novel_id=novel_completed.id, name="Hero")
    char2 = Character(novel_id=novel_processing.id, name="Villain")
    db_session.add_all([char1, char2])
    db_session.commit()

    response = await client.get(
        "/api/v1/materials/search",
        params={"q": "Hero"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    # Should only find Hero from completed novel
    assert any(item["name"] == "Hero" for item in data)


# ==================== Material Entity Tests ====================


@pytest.mark.integration
async def test_get_characters_includes_first_appearance_chapter_number(
    client: AsyncClient, db_session
):
    """Character list should expose chapter number, not only internal chapter ID."""
    user, token = await create_test_user(client, db_session, "characterschapter1")

    novel = create_test_novel(db_session, user.id, "Character Chapter Novel")
    chapter = Chapter(novel_id=novel.id, chapter_number=7, title="Chapter 7")
    db_session.add(chapter)
    db_session.commit()
    db_session.refresh(chapter)

    character = Character(
        novel_id=novel.id,
        name="Li Wei",
        first_appearance_chapter_id=chapter.id,
    )
    db_session.add(character)
    db_session.commit()

    response = await client.get(
        f"/api/v1/materials/{novel.id}/characters",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload[0]["name"] == "Li Wei"
    assert payload[0]["first_appearance_chapter_id"] == chapter.id
    assert payload[0]["first_appearance_chapter"] == 7


# ==================== Material Detail, Preview, Import, Delete & Auth Tests ====================


@pytest.mark.integration
async def test_material_detail_delete_auth_and_timeline_removed(client: AsyncClient, db_session):
    for method, endpoint in (
        ("GET", "/api/v1/materials/list"),
        ("GET", "/api/v1/materials/library-summary"),
        ("GET", "/api/v1/materials/search?q=test"),
        ("GET", "/api/v1/materials/1"),
        ("DELETE", "/api/v1/materials/1"),
    ):
        assert (await client.request(method, endpoint)).status_code == 401

    user1, token1 = await create_test_user(client, db_session, "detailuser1")
    user2, _ = await create_test_user(client, db_session, "detailuser2")
    h1 = {"Authorization": f"Bearer {token1}"}

    novel = create_test_novel(db_session, user1.id, "Detail Novel")
    novel.synopsis = "A test synopsis"
    create_test_job(db_session, novel.id, "completed")
    db_session.add_all([
        Chapter(novel_id=novel.id, chapter_number=1, title="Chapter 1"),
        Character(novel_id=novel.id, name="Character 1"),
        StoryLine(novel_id=novel.id, title="Story Line 1"),
        GoldenFinger(novel_id=novel.id, name="GF 1"),
        WorldView(novel_id=novel.id, power_system="Power"),
    ])
    db_session.commit()

    detail = await client.get(f"/api/v1/materials/{novel.id}", headers=h1)
    assert detail.status_code == 200
    d = detail.json()
    assert (d["id"], d["title"], d["synopsis"], d["status"], d["has_world_view"]) == (
        novel.id, "Detail Novel", "A test synopsis", "completed", True
    )
    assert (d["chapters_count"], d["characters_count"], d["story_lines_count"], d["golden_fingers_count"]) == (1, 1, 1, 1)
    assert (await client.get(f"/api/v1/materials/{novel.id}/timeline", headers=h1)).status_code in (404, 405)

    # Not found, other user's material, and soft-deleted material all return 403 on detail & delete.
    other_novel = create_test_novel(db_session, user2.id, "User2 Novel")
    create_test_job(db_session, other_novel.id, "completed")
    for path in ("/api/v1/materials/99999", f"/api/v1/materials/{other_novel.id}"):
        assert (await client.get(path, headers=h1)).status_code == 403
        assert (await client.delete(path, headers=h1)).status_code == 403

    assert (await client.delete(f"/api/v1/materials/{novel.id}", headers=h1)).status_code == 200
    db_session.refresh(novel)
    assert novel.deleted_at is not None
    assert (await client.get(f"/api/v1/materials/{novel.id}", headers=h1)).status_code == 403


@pytest.mark.integration
async def test_material_preview_import_auto_folder_locale_and_batch_errors(client: AsyncClient, db_session, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    from models.file_model import File as ProjectFile

    user, token = await create_test_user(client, db_session, "import_preview_user")
    headers = {"Authorization": f"Bearer {token}"}
    novel = create_test_novel(db_session, user.id, "Import Preview Novel")
    create_test_job(db_session, novel.id, "completed")

    c1, c2, c3 = Character(novel_id=novel.id, name="A"), Character(novel_id=novel.id, name="B"), Character(novel_id=novel.id, name="C")
    wv = WorldView(novel_id=novel.id, power_system="Qi")
    db_session.add_all([c1, c2, c3, wv])
    db_session.commit()
    for obj in (c1, c2, c3, wv):
        db_session.refresh(obj)
    rel1 = CharacterRelationship(novel_id=novel.id, character_a_id=c1.id, character_b_id=c2.id, relationship_type="ally")
    rel2 = CharacterRelationship(novel_id=novel.id, character_a_id=c2.id, character_b_id=c3.id, relationship_type="enemy")
    db_session.add_all([rel1, rel2])
    db_session.commit()
    db_session.refresh(rel1)

    # Relationship preview isolates single entity; worldview rejects mismatched entity_id.
    rel_prev = await client.get(f"/api/v1/materials/{novel.id}/relationships/{rel1.id}/preview", headers=headers)
    assert rel_prev.status_code == 200 and rel_prev.json()["title"] == "A ↔ B"
    assert "A ↔ B" in rel_prev.json()["markdown"] and "B ↔ C" not in rel_prev.json()["markdown"]
    assert (await client.get(f"/api/v1/materials/{novel.id}/worldview/{wv.id + 1}/preview", headers=headers)).status_code == 404

    project = make_project(db_session, user.id, name="Import Project")
    other_project = make_project(db_session, user.id, name="Other Project")
    other_folder = make_file(db_session, other_project.id, title="Characters", file_type="folder")
    non_folder = make_file(db_session, project.id, title="Draft", file_type="draft", content="c")
    custom_folder = make_file(db_session, project.id, title="Custom References", file_type="folder")
    deleted_auto = make_file(db_session, project.id, title="角色", file_type="folder", is_deleted=True)

    # Target folder validation: nonexistent -> 404; other project / non-folder -> 400.
    for target_id, expected_status in (
        ("00000000-0000-0000-0000-000000000000", 404),
        (other_folder.id, 400),
        (non_folder.id, 400),
    ):
        r = await client.post(
            "/api/v1/materials/import",
            headers=headers,
            json={"project_id": project.id, "novel_id": novel.id, "entity_type": "characters", "entity_id": c1.id, "target_folder_id": target_id},
        )
        assert r.status_code == expected_status

    # Selected target folder name returned accurately.
    sel = await client.post(
        "/api/v1/materials/import",
        headers=headers,
        json={"project_id": project.id, "novel_id": novel.id, "entity_type": "characters", "entity_id": c1.id, "target_folder_id": custom_folder.id},
    )
    assert sel.status_code == 200 and sel.json()["folder_name"] == "Custom References"
    assert db_session.get(ProjectFile, sel.json()["file_id"]).parent_id == custom_folder.id

    # Auto-folder skips soft-deleted folder with same title and creates an active one.
    auto_zh = await client.post(
        "/api/v1/materials/import",
        headers=headers,
        json={"project_id": project.id, "novel_id": novel.id, "entity_type": "characters", "entity_id": c1.id},
    )
    assert auto_zh.status_code == 200
    f_zh = db_session.get(ProjectFile, auto_zh.json()["file_id"])
    assert f_zh.parent_id != deleted_auto.id
    new_zh_folder = db_session.get(ProjectFile, f_zh.parent_id)
    assert new_zh_folder.title == "角色" and new_zh_folder.is_deleted is False

    # Accept-Language: en controls both preview suggestion and single/batch import auto-folder.
    en_project = make_project(db_session, user.id, name="EN Import Project")
    en_headers = {**headers, "Accept-Language": "en"}
    en_prev = await client.get(f"/api/v1/materials/{novel.id}/characters/{c1.id}/preview", headers=en_headers)
    assert en_prev.status_code == 200 and en_prev.json()["suggested_folder_name"] == "Characters"
    assert "**Type**: Unknown" in en_prev.json()["markdown"]

    en_imp = await client.post(
        "/api/v1/materials/import",
        headers=en_headers,
        json={"project_id": en_project.id, "novel_id": novel.id, "entity_type": "characters", "entity_id": c1.id},
    )
    assert en_imp.status_code == 200 and en_imp.json()["folder_name"] == "Characters"
    assert db_session.get(ProjectFile, db_session.get(ProjectFile, en_imp.json()["file_id"]).parent_id).title == "Characters"

    en_batch = await client.post(
        "/api/v1/materials/batch-import",
        headers=en_headers,
        json={"project_id": en_project.id, "items": [{"novel_id": novel.id, "entity_type": "characters", "entity_id": c2.id}]},
    )
    assert en_batch.status_code == 200 and en_batch.json()["failed_count"] == 0
    assert en_batch.json()["results"][0]["folder_name"] == "Characters"

    # Batch import counts per-item 4xx as failed_count=1 and propagates unexpected 5xx.
    b_4xx = await client.post(
        "/api/v1/materials/batch-import",
        headers=headers,
        json={"project_id": project.id, "items": [{"novel_id": novel.id, "entity_type": "characters", "entity_id": 999999}]},
    )
    assert b_4xx.status_code == 200 and b_4xx.json()["failed_count"] == 1

    monkeypatch.setattr("api.materials.import_.import_material", lambda *_a, **_kw: (_ for _ in ()).throw(SQLAlchemyError("db lost")))
    b_5xx = await client.post(
        "/api/v1/materials/batch-import",
        headers=headers,
        json={"project_id": project.id, "items": [{"novel_id": novel.id, "entity_type": "characters", "entity_id": c1.id}]},
    )
    assert b_5xx.status_code == 500
