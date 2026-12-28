"""Every save path keeps recording history on a full file; the oldest user version makes room."""

from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from models import File, FileVersion
from models.file_version import CHANGE_SOURCE_USER
from models.subscription import UserSubscription
from services.features.file_version_service import FileVersionService
from tests._factories import ensure_plan, make_authed_user
from tests.test_api.test_agent_api import create_test_api_key

pytestmark = pytest.mark.integration


async def _full_file(client: AsyncClient, session: Session, name: str, limit: int = 2):
    """A file created with text (system v1) that already holds ``limit`` user versions."""
    user, headers = make_authed_user(session, name)
    plan = ensure_plan(session, f"rolling-{user.id[:8]}", features={"file_versions_per_file": limit})
    now = datetime.utcnow()
    session.add(
        UserSubscription(
            user_id=user.id,
            plan_id=plan.id,
            status="active",
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=30),
        )
    )
    session.commit()
    project_id = (await client.post("/api/v1/projects", json={"name": "P"}, headers=headers)).json()["id"]
    created = await client.post(
        f"/api/v1/projects/{project_id}/files",
        json={"title": "第一章", "content": "初稿\n", "file_type": "draft"},
        headers=headers,
    )
    file_id = created.json()["id"]
    for number in range(limit):
        saved = await client.put(f"/api/v1/files/{file_id}", json={"content": f"手动 {number}\n"}, headers=headers)
        assert saved.json()["version_quota_exceeded"] is False
    return user, headers, file_id


def _history(session: Session, file_id: str) -> dict[int, str]:
    session.expire_all()
    service = FileVersionService()
    numbers = session.exec(
        select(FileVersion.version_number).where(FileVersion.file_id == file_id).order_by(FileVersion.version_number)
    ).all()
    return {number: service.get_content_at_version(session, file_id, number) for number in numbers}


@pytest.fixture(autouse=True)
def every_save_is_its_own_version(monkeypatch):
    monkeypatch.setenv("USER_VERSION_COALESCE_WINDOW_SECONDS", "0")


async def test_editor_save_and_history_list_on_a_full_file(client: AsyncClient, db_session: Session):
    _, headers, file_id = await _full_file(client, db_session, "rolling_put")
    assert _history(db_session, file_id) == {1: "初稿\n", 2: "手动 0\n", 3: "手动 1\n"}

    saved = await client.put(f"/api/v1/files/{file_id}", json={"content": "新的一段\n"}, headers=headers)

    assert saved.status_code == 200, saved.text
    assert saved.json()["version_quota_exceeded"] is False
    assert _history(db_session, file_id) == {1: "初稿\n", 3: "手动 1\n", 4: "新的一段\n"}
    listed = (await client.get(f"/api/v1/files/{file_id}/versions", headers=headers)).json()
    assert [v["version_number"] for v in listed["versions"]] == [4, 3, 1]
    assert (listed["total"], listed["current_version_number"], listed["user_version_limit"]) == (3, 4, 2)
    for path in ("versions/2/content", "versions/compare?v1=2&v2=4"):
        assert (await client.get(f"/api/v1/files/{file_id}/{path}", headers=headers)).status_code == 404
    compared = await client.get(f"/api/v1/files/{file_id}/versions/compare?v1=1&v2=3", headers=headers)
    assert compared.json()["stats"]["lines_added"] == 1


async def test_version_endpoint_agent_api_and_restore_roll_the_same_way(client: AsyncClient, db_session: Session):
    user, headers, file_id = await _full_file(client, db_session, "rolling_paths")
    _, key = create_test_api_key(db_session, user.id, scopes=["read", "write"])

    created = await client.post(f"/api/v1/files/{file_id}/versions", json={"content": "直接建版本\n"}, headers=headers)
    assert created.status_code == 200, created.text
    assert list(_history(db_session, file_id)) == [1, 3, 4]

    agent = await client.put(
        f"/api/v1/agent/files/{file_id}", json={"content": "外部助手写入\n"}, headers={"X-Agent-API-Key": key}
    )
    assert agent.json()["version_quota_exceeded"] is False
    assert list(_history(db_session, file_id)) == [1, 4, 5]

    # The restored version is itself the oldest one: its text survives in the new version.
    restored = await client.post(f"/api/v1/files/{file_id}/versions/4/rollback", headers=headers)
    body = restored.json()
    assert (body["snapshot_created"], body["version_quota_exceeded"], body["new_version_number"]) == (True, False, 6)
    assert _history(db_session, file_id) == {1: "初稿\n", 5: "外部助手写入\n", 6: "直接建版本\n"}
    assert db_session.get(File, file_id).content == "直接建版本\n"


@pytest.mark.parametrize(("method", "path"), [("GET", "versions/2"), ("POST", "versions/2/rollback")])
async def test_agent_api_reports_a_version_dropped_while_it_is_read(
    client: AsyncClient, db_session: Session, monkeypatch, method: str, path: str
):
    user, _, file_id = await _full_file(client, db_session, f"rolling_race_{method.lower()}")
    _, key = create_test_api_key(db_session, user.id, scopes=["read", "write"])
    original = FileVersionService.get_version_by_number

    def found_then_dropped(self, session, *args, **kwargs):
        version = original(self, session, *args, **kwargs)
        assert self._evict_oldest_user_version(session, file_id)
        session.commit()
        return version

    monkeypatch.setattr(FileVersionService, "get_version_by_number", found_then_dropped)
    response = await client.request(method, f"/api/v1/agent/files/{file_id}/{path}", headers={"X-Agent-API-Key": key})

    assert response.status_code == 404, response.text
    assert response.json()["error_code"] == "ERR_VERSION_NOT_FOUND"
    assert _history(db_session, file_id) == {1: "初稿\n", 3: "手动 1\n"}
    assert db_session.get(File, file_id).content == "手动 1\n"


@pytest.mark.parametrize("failing_step", ["_evict_oldest_user_version", "_create_diff_and_stats"])
async def test_history_failure_never_blocks_the_save_or_loses_a_version(
    client: AsyncClient, db_session: Session, monkeypatch, failing_step: str
):
    _, headers, file_id = await _full_file(client, db_session, f"rolling_{failing_step[1:7]}")
    before = _history(db_session, file_id)
    original = getattr(FileVersionService, failing_step)

    def run_then_fail(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise RuntimeError("history storage unavailable")

    with monkeypatch.context() as patched:
        patched.setattr(FileVersionService, failing_step, run_then_fail)
        saved = await client.put(f"/api/v1/files/{file_id}", json={"content": "正文要紧\n"}, headers=headers)

    assert saved.status_code == 200, saved.text
    assert saved.json()["content"] == "正文要紧\n"
    assert _history(db_session, file_id) == before
    assert db_session.get(File, file_id).content == "正文要紧\n"

    # The next save works again and still removes only one version.
    await client.put(f"/api/v1/files/{file_id}", json={"content": "恢复正常\n"}, headers=headers)
    assert _history(db_session, file_id) == {1: "初稿\n", 3: "手动 1\n", 4: "恢复正常\n"}


async def test_undo_of_an_ai_edit_survives_a_rolling_history(client: AsyncClient, db_session: Session):
    """The undo anchor is the text right before the AI edit, so a full file still undoes it."""
    from agent.tools.file_ops.edit import FileEditor

    user, headers, file_id = await _full_file(client, db_session, "rolling_undo")
    undo = FileEditor(db_session, user.id).edit_file(file_id, [{"op": "append", "text": "AI 续写\n"}])["undo"]
    assert undo["before_version_number"] == 3

    undone = await client.post(
        f"/api/v1/files/{file_id}/versions/3/rollback",
        json={"expected_updated_at": undo["expected_after_updated_at"]},
        headers=headers,
    )

    assert undone.status_code == 200, undone.text
    assert undone.json()["snapshot_created"] is True
    history = _history(db_session, file_id)
    assert list(history) == [1, 3, 4, 5]
    assert history[5] == history[3] == db_session.get(File, file_id).content == "手动 1\n"
    sources = db_session.exec(select(FileVersion.change_source).where(FileVersion.file_id == file_id)).all()
    assert sources.count(CHANGE_SOURCE_USER) == 2
