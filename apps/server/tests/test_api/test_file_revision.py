"""Regression tests for monotonic integer File.revision optimistic locking."""

from __future__ import annotations

from datetime import timedelta

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlmodel import Session, select

from agent.core.empty_files import soft_delete_empty_file_if_unchanged
from core.error_codes import ErrorCode
from models import File
from models.agent_api_key import AgentApiKey
from services.agent_auth_service import generate_api_key, hash_api_key
from tests._factories import auth_headers_for, make_file, make_project, make_user
from tests._pg_test_utils import isolated_pg_database_url, to_psycopg_sqlalchemy_url
from tests.test_models.test_payment_order_migration import _alembic, _version


def _user_project(db_session: Session, name: str):
    user = make_user(db_session, name)
    project = make_project(db_session, user.id, name=f"{name} Project")
    return user, project, auth_headers_for(user)


@pytest.mark.integration
async def test_file_revision_lifecycle_and_serialization(client: AsyncClient, db_session: Session):
    _user, project, headers = _user_project(db_session, "rev_lifecycle")

    created = await client.post(
        f"/api/v1/projects/{project.id}/files",
        json={"title": "第一章", "file_type": "draft", "content": "初稿内容"},
        headers=headers,
    )
    assert created.status_code == 200
    f = created.json()
    file_id = f["id"]
    assert f["revision"] == 1

    # GET single, list, file-tree, and bootstrap all expose revision == 1
    assert (await client.get(f"/api/v1/files/{file_id}", headers=headers)).json()["revision"] == 1
    listed = (await client.get(f"/api/v1/projects/{project.id}/files", headers=headers)).json()
    assert [item["revision"] for item in listed if item["id"] == file_id] == [1]

    tree = (await client.get(f"/api/v1/projects/{project.id}/file-tree", headers=headers)).json()["tree"]
    assert [node["revision"] for node in tree if node["id"] == file_id] == [1]

    boot = (
        await client.get(
            f"/api/v1/projects/{project.id}/bootstrap?file_id={file_id}",
            headers=headers,
        )
    ).json()
    assert boot["initial_file"]["revision"] == 1
    assert [node["revision"] for node in boot["files"] if node["id"] == file_id] == [1]

    # Content update bumps revision 1 -> 2
    u1 = await client.put(
        f"/api/v1/files/{file_id}",
        json={"content": "二稿内容", "base_revision": 1},
        headers=headers,
    )
    assert u1.status_code == 200
    assert u1.json()["revision"] == 2

    # Title rename bumps revision 2 -> 3
    u2 = await client.put(
        f"/api/v1/files/{file_id}",
        json={"title": "第一章 重命名", "base_revision": 2},
        headers=headers,
    )
    assert u2.status_code == 200
    assert u2.json()["revision"] == 3

    # Metadata/order-only update does NOT bump revision
    u3 = await client.put(
        f"/api/v1/files/{file_id}",
        json={"order": 5, "metadata": {"tag": "draft"}, "base_revision": 3},
        headers=headers,
    )
    assert u3.status_code == 200
    assert u3.json()["revision"] == 3

    # Reorder does NOT bump revision, even though updated_at advances
    sibling = make_file(db_session, project.id, title="第二章", file_type="draft", content="第二章")
    old_updated_at = u3.json()["updated_at"]
    reorder_resp = await client.post(
        f"/api/v1/projects/{project.id}/files/reorder",
        json={"ordered_ids": [sibling.id, file_id]},
        headers=headers,
    )
    assert reorder_resp.status_code == 200
    after_reorder = (await client.get(f"/api/v1/files/{file_id}", headers=headers)).json()
    assert after_reorder["revision"] == 3

    # Saving with base_revision=3 + older base_updated_at still succeeds because base_revision wins
    u4 = await client.put(
        f"/api/v1/files/{file_id}",
        json={
            "content": "三稿内容",
            "base_revision": 3,
            "base_updated_at": old_updated_at,
        },
        headers=headers,
    )
    assert u4.status_code == 200
    assert u4.json()["revision"] == 4

    # Version rollback bumps revision 4 -> 5 and returns revision in RollbackResponse
    rb = await client.post(
        f"/api/v1/files/{file_id}/versions/1/rollback",
        headers=headers,
    )
    assert rb.status_code == 200
    assert rb.json()["revision"] == 5
    assert (await client.get(f"/api/v1/files/{file_id}", headers=headers)).json()["revision"] == 5

    # Soft delete bumps revision 5 -> 6 in DB
    del_resp = await client.delete(f"/api/v1/files/{file_id}", headers=headers)
    assert del_resp.status_code == 200
    db_session.expire_all()
    deleted_row = db_session.exec(select(File).where(File.id == file_id)).one()
    assert deleted_row.is_deleted is True
    assert deleted_row.revision == 6


@pytest.mark.integration
async def test_base_revision_conflict_even_with_equal_timestamp_and_legacy_fallback(
    client: AsyncClient, db_session: Session
):
    _user, project, headers = _user_project(db_session, "rev_conflict")
    file = make_file(db_session, project.id, title="冲突测试", file_type="draft", content="版本A")

    # Simulate an AI edit that bumped revision 1 -> 2, and force updated_at identical
    # to test same-microsecond / clock-skew immunity.
    original_updated_at = file.updated_at
    file.content = "AI改写后的版本B"
    db_session.add(file)
    db_session.commit()
    db_session.refresh(file)
    assert file.revision == 2

    # Force updated_at back to original_updated_at to prove base_revision doesn't rely on clock
    file.updated_at = original_updated_at
    db_session.add(file)
    db_session.commit()
    db_session.refresh(file)
    assert file.revision == 2

    # Stale base_revision=1 must 409 even though base_updated_at == file.updated_at
    conflict = await client.put(
        f"/api/v1/files/{file.id}",
        json={
            "content": "用户陈旧快照",
            "base_revision": 1,
            "base_updated_at": original_updated_at.isoformat(),
        },
        headers=headers,
    )
    assert conflict.status_code == 409
    body = conflict.json()
    assert body["error_code"] == ErrorCode.RESOURCE_CONFLICT
    err_detail = body["error_detail"]
    assert err_detail["reason"] == "stale_write"
    assert err_detail["file_id"] == file.id
    assert err_detail["base_revision"] == 1
    assert err_detail["current_revision"] == 2
    assert err_detail["current_content"] == "AI改写后的版本B"

    # Legacy base_updated_at-only client still gets 409 with current_revision included
    file.updated_at = original_updated_at + timedelta(seconds=10)
    db_session.add(file)
    db_session.commit()

    legacy_conflict = await client.put(
        f"/api/v1/files/{file.id}",
        json={
            "content": "旧客户端陈旧快照",
            "base_updated_at": original_updated_at.isoformat(),
        },
        headers=headers,
    )
    assert legacy_conflict.status_code == 409
    legacy_detail = legacy_conflict.json()["error_detail"]
    assert legacy_detail["reason"] == "stale_write"
    assert legacy_detail["current_revision"] == 2
    assert legacy_detail["current_content"] == "AI改写后的版本B"


@pytest.mark.integration
async def test_agent_api_file_revision_and_base_revision_cas(client: AsyncClient, db_session: Session):
    user, project, _headers = _user_project(db_session, "rev_agent_api")
    file = make_file(db_session, project.id, title="Agent文件", file_type="draft", content="初始内容")

    raw_key = generate_api_key()
    api_key = AgentApiKey(
        user_id=user.id,
        key_prefix="eg_",
        key_hash=hash_api_key(raw_key),
        name="rev-test-key",
        scopes=["read", "write"],
        project_ids=[project.id],
        is_active=True,
    )
    db_session.add(api_key)
    db_session.commit()
    agent_headers = {"X-Agent-API-Key": raw_key}

    # ?fields=id,revision projection works on both list and single-file endpoints
    got = await client.get(f"/api/v1/agent/files/{file.id}?fields=id,revision", headers=agent_headers)
    assert got.status_code == 200
    assert got.json() == {"id": file.id, "revision": 1}

    listed = await client.get(
        f"/api/v1/agent/projects/{project.id}/files?fields=id,revision",
        headers=agent_headers,
    )
    assert listed.status_code == 200
    assert listed.json()["files"] == [{"id": file.id, "revision": 1}]

    # Valid base_revision=1 succeeds and bumps to 2
    ok_put = await client.put(
        f"/api/v1/agent/files/{file.id}",
        json={"content": "Agent 更新内容", "base_revision": 1},
        headers=agent_headers,
    )
    assert ok_put.status_code == 200
    assert ok_put.json()["revision"] == 2

    # Stale base_revision=1 returns 409 with current_revision=2
    stale_put = await client.put(
        f"/api/v1/agent/files/{file.id}",
        json={"content": "陈旧覆盖", "base_revision": 1},
        headers=agent_headers,
    )
    assert stale_put.status_code == 409
    detail = stale_put.json()["error_detail"]
    assert detail["reason"] == "stale_write"
    assert detail["current_revision"] == 2
    assert detail["base_revision"] == 1


def test_core_empty_file_soft_delete_bumps_revision(db_session: Session):
    _user, project, _headers = _user_project(db_session, "rev_empty_del")
    empty = make_file(db_session, project.id, title="空章", file_type="draft", content="")
    assert empty.revision == 1
    expected_ts = empty.updated_at.isoformat()

    deleted, _title = soft_delete_empty_file_if_unchanged(
        db_session,
        file_id=empty.id,
        project_id=project.id,
        expected_updated_at=expected_ts,
    )
    db_session.commit()
    assert deleted is True

    db_session.expire_all()
    row = db_session.exec(select(File).where(File.id == empty.id)).one()
    assert row.is_deleted is True
    assert row.revision == 2


def test_alembic_add_file_revision_upgrade_and_downgrade():
    with isolated_pg_database_url() as db_url:
        engine = sa.create_engine(to_psycopg_sqlalchemy_url(db_url))
        try:
            with engine.begin() as conn:
                conn.execute(sa.text("CREATE TABLE file (id VARCHAR(64) PRIMARY KEY, title VARCHAR(255))"))
                conn.execute(sa.text("INSERT INTO file (id, title) VALUES ('f1', 'Chapter 1')"))

            _alembic(db_url, "stamp", "20261201_000000")
            assert _version(engine) == "20261201_000000"

            _alembic(db_url, "upgrade", "20261205_000000")
            assert _version(engine) == "20261205_000000"

            with engine.connect() as conn:
                cols = {c["name"] for c in sa.inspect(conn).get_columns("file")}
                assert "revision" in cols
                rev_val = conn.execute(sa.text("SELECT revision FROM file WHERE id = 'f1'")).scalar_one()
                assert rev_val == 1

            _alembic(db_url, "downgrade", "20261201_000000")
            assert _version(engine) == "20261201_000000"
            with engine.connect() as conn:
                cols_after = {c["name"] for c in sa.inspect(conn).get_columns("file")}
                assert "revision" not in cols_after

            _alembic(db_url, "upgrade", "20261205_000000")
            assert _version(engine) == "20261205_000000"
            with engine.connect() as conn:
                rev_val = conn.execute(sa.text("SELECT revision FROM file WHERE id = 'f1'")).scalar_one()
                assert rev_val == 1
        finally:
            engine.dispose()
