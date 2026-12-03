"""/agent/stream 断线续跑：连接断了这一轮照常跑完、只结算一次；停止与状态查询不依赖那条连接。"""

import asyncio
import json
from unittest.mock import patch
from uuid import uuid4

import pytest
from httpx import AsyncClient

import api.agent as agent_api
from main import app
from tests.test_api.test_agent_stream_hardening import (
    _CHARGED_PERIOD,
    _PROSE,
    _SYNTHETIC_REQUEST,
    _billing_log,
    _FakeService,
    _frame_data,
    _login_with_project,
    _round_outcome_on_test_db,  # noqa: F401 - autouse fixture: outcome records stay on the test DB
    _seed_round,
    _sse,
)


@pytest.fixture(autouse=True)
def _clean_run_registries():
    yield
    for relay in list(agent_api._stream_owners):
        relay.cancel()
    agent_api._stream_owners.clear()
    agent_api._running_streams.clear()
    agent_api._pending_stops.clear()


def _token() -> str:
    return str(uuid4())


async def _start(
    db_session,
    user,
    project,
    *,
    detach_contract: str | None = "1",
    stop_contract: str | None = "1",
    run_token: str | None = None,
):
    return await agent_api.stream_request(
        _SYNTHETIC_REQUEST,
        body=agent_api.AgentRequest(project_id=str(project.id), message="写第五章"),
        session=db_session,
        current_user=user,
        accept_language=None,
        client_stop_contract=stop_contract,
        client_detach_contract=detach_contract,
        client_run_token_header=run_token,
        _rate_limit=0,
    )


async def _settle_background() -> None:
    await asyncio.gather(*agent_api._detached_refund_tasks)
    await asyncio.gather(*agent_api._round_outcome_tasks)


def _quota_patches(service):
    return (
        patch("api.agent.get_agent_service", return_value=service),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True),
        patch("api.agent.log_with_context"),
    )


@pytest.mark.integration
async def test_disconnect_lets_the_round_finish_and_charges_it_once(client: AsyncClient, db_session):
    """断线后这一轮跑到自己的 done：按「完成」结算一次，不记成断线，终态照常写回历史。"""
    from models import ChatMessage

    _auth, project, user = await _login_with_project(client, db_session)
    message_id, *_files = _seed_round(db_session, project, user)
    resume = asyncio.Event()
    finished = asyncio.Event()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("content", {"text": _PROSE})
        await resume.wait()
        yield _sse("content", {"text": _PROSE})
        yield _sse("done", {"assistant_message_id": message_id})
        finished.set()

    service_patch, reserve, release, logs = _quota_patches(
        _FakeService(frames, message_id, provider_attempted=True)
    )
    run_token = _token()
    with service_patch, reserve as reserved, release as refund, logs as log_spy:
        response = await _start(db_session, user, project, run_token=run_token)
        assert response.headers[agent_api.AGENT_DETACH_RESPONSE_HEADER] == "1"
        run_id = response.headers["X-Agent-Run-ID"]
        iterator = response.body_iterator
        assert (await iterator.__anext__()).startswith("event: session_started")
        assert (await iterator.__anext__()).startswith("event: content")

        await iterator.aclose()  # 连接断开

        status = await agent_api.run_status(
            agent_run_id=run_id, client_run_token=None, current_user=user, _rate_limit=0
        )
        assert status.state == "running"
        assert status.run is not None
        assert status.run.detached is True
        assert status.run.project_id == str(project.id)
        assert status.run.session_id == "s1"
        assert status.run.client_run_token == run_token
        assert not finished.is_set()

        resume.set()
        await asyncio.wait_for(response._relay.task, timeout=5)
        await _settle_background()

    assert finished.is_set()
    reserved.assert_called_once()
    refund.assert_not_called()
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "completed"
    assert log["charged"] is True
    assert log["client_disconnected"] is False
    assert log["client_detached"] is True
    assert isinstance(log["detached_after_ms"], int)
    assert (user.id, run_id) not in agent_api._running_streams
    assert response._relay not in agent_api._stream_owners
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    # 没有「已中断」终态：这一轮是正常写完的。
    assert metadata.get("stop_outcome", {}).get("reason") != "client_disconnected"

    idle = await agent_api.run_status(
        agent_run_id=run_id, client_run_token=None, current_user=user, _rate_limit=0
    )
    assert idle.state == "idle"
    assert idle.run is None


@pytest.mark.integration
@pytest.mark.parametrize(
    ("detach_contract", "stop_contract", "switch_on"),
    [(None, "1", True), ("1", None, True), ("1", "1", False)],
)
async def test_tabs_without_the_detach_contract_still_cancel_on_disconnect(
    client: AsyncClient, db_session, monkeypatch, detach_contract, stop_contract, switch_on
):
    """旧标签页（不带续跑约定头）或开关关闭：断线即取消，行为与之前一致。"""
    _auth, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(agent_api, "AGENT_DETACH_ON_DISCONNECT", switch_on)
    cancelled = asyncio.Event()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        yield _sse("done", {})

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    with service_patch, reserve, release, logs as log_spy:
        response = await _start(
            db_session, user, project, detach_contract=detach_contract, stop_contract=stop_contract
        )
        assert agent_api.AGENT_DETACH_RESPONSE_HEADER not in response.headers
        assert not isinstance(response, agent_api._DetachableStreamingResponse)
        iterator = response.body_iterator
        await iterator.__anext__()
        await iterator.aclose()
        # 取消异步送达生成端。
        await asyncio.wait_for(cancelled.wait(), timeout=2)
        await _settle_background()

    assert not agent_api._stream_owners
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "client_disconnected"
    assert log["client_disconnected"] is True
    assert log["client_detached"] is False


@pytest.mark.integration
@pytest.mark.parametrize("by_token", [False, True])
async def test_stop_reaches_a_run_that_lost_its_connection(client: AsyncClient, db_session, by_token):
    """连接已经不在了，作者的停止照样生效：按「作者停止」结算并写回终态。"""
    from models import ChatMessage

    _auth, project, user = await _login_with_project(client, db_session)
    message_id, *_files = _seed_round(db_session, project, user)
    source_closed = asyncio.Event()

    async def frames():
        try:
            yield _sse("session_started", {"session_id": "s1"})
            yield _sse("content", {"text": _PROSE})
            await asyncio.sleep(30)
            yield _sse("done", {})
        finally:
            source_closed.set()

    service_patch, reserve, release, logs = _quota_patches(
        _FakeService(frames, message_id, provider_attempted=True)
    )
    run_token = _token()
    with service_patch, reserve, release as refund, logs as log_spy:
        response = await _start(db_session, user, project, run_token=run_token)
        run_id = response.headers["X-Agent-Run-ID"]
        iterator = response.body_iterator
        await iterator.__anext__()
        await iterator.__anext__()
        await iterator.aclose()

        stop_body = (
            agent_api.StopRequest(client_run_token=run_token, keep_file_ids=["kept-file"])
            if by_token
            else agent_api.StopRequest(agent_run_id=run_id, keep_file_ids=["kept-file"])
        )
        outcome = agent_api._running_streams[(user.id, run_id)].outcome
        stopped = await agent_api.stop_stream(body=stop_body, current_user=user, _rate_limit=0)
        assert stopped.stop_requested is True
        await asyncio.wait_for(response._relay.task, timeout=5)
        await _settle_background()

    assert source_closed.is_set()
    assert outcome.keep_file_ids == {"kept-file"}
    refund.assert_not_called()
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "user_stopped"
    assert log["user_stopped"] is True
    assert log["client_disconnected"] is False
    assert log["client_detached"] is True
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_outcome"]["reason"] == "user_stopped"
    assert metadata["stop_outcome"]["charged"] is True


@pytest.mark.integration
async def test_another_account_can_neither_stop_nor_see_the_run(client: AsyncClient, db_session):
    _auth, project, user = await _login_with_project(client, db_session)
    _other_auth, _other_project, other = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        await asyncio.sleep(30)

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    run_token = _token()
    with (
        service_patch,
        reserve,
        release,
        logs,
        patch("api.agent.account_has_live_run", return_value=False),
    ):
        response = await _start(db_session, user, project, run_token=run_token)
        run_id = response.headers["X-Agent-Run-ID"]
        iterator = response.body_iterator
        await iterator.__anext__()
        await iterator.aclose()

        for stop_body in (
            agent_api.StopRequest(agent_run_id=run_id),
            agent_api.StopRequest(client_run_token=run_token),
        ):
            refused = await agent_api.stop_stream(body=stop_body, current_user=other, _rate_limit=0)
            assert refused.stop_requested is False
        for query in (
            {"agent_run_id": run_id, "client_run_token": None},
            {"agent_run_id": None, "client_run_token": run_token},
            {"agent_run_id": None, "client_run_token": None},
        ):
            seen = await agent_api.run_status(**query, current_user=other, _rate_limit=0)
            assert seen.state == "idle"
            assert seen.run is None

        assert not agent_api._running_streams[(user.id, run_id)].pump.stop_requested
        mine = await agent_api.run_status(
            agent_run_id=None, client_run_token=None, current_user=user, _rate_limit=0
        )
        assert mine.state == "running"
        assert mine.run is not None and mine.run.agent_run_id == run_id


@pytest.mark.integration
async def test_stop_sent_before_the_run_registered_is_applied_when_it_does(client: AsyncClient, db_session):
    """刚发出就点停止：停止先到、这一轮后登记——登记后立刻按作者停止收尾，不会变成「断线后继续跑」。"""
    _auth, project, user = await _login_with_project(client, db_session)
    run_token = _token()
    reached_model = asyncio.Event()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        await asyncio.sleep(0.2)
        reached_model.set()
        yield _sse("content", {"text": _PROSE})
        yield _sse("done", {})

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames))
    with service_patch, reserve, release as refund, logs as log_spy:
        early = await agent_api.stop_stream(
            body=agent_api.StopRequest(client_run_token=run_token, keep_file_ids=["draft-1"]),
            current_user=user,
            _rate_limit=0,
        )
        assert early.stop_requested is False

        response = await _start(db_session, user, project, run_token=run_token)
        text = "".join([frame async for frame in response.body_iterator])
        await _settle_background()

    assert not reached_model.is_set()
    assert _frame_data(text, "workflow_stopped")["reason"] == "user_stopped"
    done = _frame_data(text, "done")
    assert done["stop_reason"] == "user_stopped"
    assert done["charged"] is False
    refund.assert_called_once()
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "user_stopped_before_model"
    assert log["user_stopped"] is True
    assert not agent_api._pending_stops


@pytest.mark.integration
async def test_stop_sent_early_does_not_add_a_second_ending_to_a_round_that_failed_at_once(
    client: AsyncClient, db_session
):
    """这一轮的第一帧就是终态（错误）：等着它的停止作废，不再追加停止卡片，也不改成按停止结算。"""
    _auth, project, user = await _login_with_project(client, db_session)
    run_token = _token()

    async def frames():
        yield _sse("error", {"message": "这一轮没有开始。", "code": "ERR_AGENT_INTERNAL", "retryable": True})

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames))
    with service_patch, reserve, release, logs as log_spy:
        await agent_api.stop_stream(
            body=agent_api.StopRequest(client_run_token=run_token), current_user=user, _rate_limit=0
        )
        response = await _start(db_session, user, project, run_token=run_token)
        text = "".join([frame async for frame in response.body_iterator])
        await _settle_background()

    assert text.count("event: error") == 1
    assert _frame_data(text, "workflow_stopped") is None
    log = _billing_log(log_spy)
    assert log["user_stopped"] is False
    assert not log["billing_reason"].startswith("user_stopped")


@pytest.mark.integration
async def test_disconnect_after_a_stop_during_a_deploy_handover_lets_the_stop_finish(
    client: AsyncClient, db_session, monkeypatch
):
    """发布交接期间，停止已经送达之后才断线：按作者停止收尾，不改记成断线。"""
    from agent.core import server_drain

    _auth, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(server_drain, "_draining_since", None)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("content", {"text": _PROSE})
        await asyncio.sleep(30)

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    with service_patch, reserve, release, logs as log_spy:
        response = await _start(db_session, user, project)
        run_id = response.headers["X-Agent-Run-ID"]
        iterator = response.body_iterator
        await iterator.__anext__()
        await iterator.__anext__()
        server_drain.begin_drain()
        stopped = await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=run_id), current_user=user, _rate_limit=0
        )
        assert stopped.stop_requested is True
        await iterator.aclose()
        await asyncio.wait_for(response._relay.task, timeout=5)
        await _settle_background()

    log = _billing_log(log_spy)
    assert log["billing_reason"] == "user_stopped"
    assert log["client_disconnected"] is False


@pytest.mark.integration
async def test_a_remembered_stop_expires_and_never_hits_a_later_run(client: AsyncClient, db_session, monkeypatch):
    _auth, project, user = await _login_with_project(client, db_session)
    run_token = _token()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("content", {"text": _PROSE})
        yield _sse("done", {})

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    with service_patch, reserve, release, logs as log_spy:
        monkeypatch.setattr(agent_api, "PENDING_STOP_TTL_S", -1.0)
        await agent_api.stop_stream(
            body=agent_api.StopRequest(client_run_token=run_token), current_user=user, _rate_limit=0
        )
        response = await _start(db_session, user, project, run_token=run_token)
        text = "".join([frame async for frame in response.body_iterator])
        await _settle_background()

    assert _frame_data(text, "workflow_stopped") is None
    assert _billing_log(log_spy)["billing_reason"] == "completed"


def test_stop_request_must_name_a_run():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        agent_api.StopRequest()
    with pytest.raises(ValidationError):
        agent_api.StopRequest(client_run_token="not a token")
    assert agent_api.StopRequest(client_run_token=_token()).agent_run_id is None


@pytest.mark.integration
async def test_wall_clock_deadline_still_ends_a_run_without_a_connection(
    client: AsyncClient, db_session, monkeypatch
):
    """没有连接的运行沿用同一个墙钟时限：到点照超时结算，不会无限跑下去。"""
    _auth, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.3)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)
    cancelled = asyncio.Event()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    with service_patch, reserve, release as refund, logs as log_spy:
        response = await _start(db_session, user, project)
        iterator = response.body_iterator
        await iterator.__anext__()
        await iterator.aclose()
        await asyncio.wait_for(response._relay.task, timeout=5)
        await _settle_background()

    assert cancelled.is_set()
    refund.assert_not_called()
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "run_deadline_exceeded"
    assert log["deadline_exceeded"] is True
    assert log["client_disconnected"] is False
    assert log["client_detached"] is True


@pytest.mark.integration
async def test_deploy_handover_ends_a_run_without_a_connection_as_restarting(
    client: AsyncClient, db_session, monkeypatch
):
    """发布交接：已经脱离连接的运行同样在提前的时限内以「服务正在更新」结算。"""
    from agent.core import server_drain

    _auth, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(server_drain, "_draining_since", None)
    monkeypatch.setattr(agent_api, "AGENT_DRAIN_STOP_AFTER_S", 0.05)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        await asyncio.sleep(30)

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    with service_patch, reserve, release, logs as log_spy:
        response = await _start(db_session, user, project)
        iterator = response.body_iterator
        await iterator.__anext__()
        await iterator.aclose()
        server_drain.begin_drain()
        # 关机前的等待：属主任务在提前的时限内自己收尾，不需要取消。
        await agent_api.wait_for_detachable_streams(5.0)
        assert response._relay.task.done() and not response._relay.task.cancelled()
        await _settle_background()

    log = _billing_log(log_spy)
    assert log["billing_reason"] == "server_restarting"
    assert log["client_disconnected"] is False
    assert log["client_detached"] is True


@pytest.mark.integration
async def test_disconnect_during_a_deploy_handover_still_cancels_the_round(
    client: AsyncClient, db_session, monkeypatch
):
    """发布交接期间停止请求可能到不了这个进程，前端只能断开连接：这时断线必须照旧结束这一轮。"""
    from agent.core import server_drain

    _auth, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(server_drain, "_draining_since", None)
    cancelled = asyncio.Event()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    with service_patch, reserve, release, logs as log_spy:
        response = await _start(db_session, user, project)
        iterator = response.body_iterator
        await iterator.__anext__()
        server_drain.begin_drain()
        await iterator.aclose()
        with pytest.raises(asyncio.CancelledError):
            await response._relay.task
        await _settle_background()

    assert cancelled.is_set()
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "client_disconnected"
    assert log["client_disconnected"] is True
    assert log["client_detached"] is False


@pytest.mark.integration
async def test_shutdown_without_a_handover_ends_runs_that_have_no_connection(client: AsyncClient, db_session):
    """不是发布交接的关机（没有提前的时限）：没有连接的运行被取消，按断线结算，不会被事件循环直接丢弃。"""
    _auth, project, user = await _login_with_project(client, db_session)
    finalized = asyncio.Event()

    async def frames():
        try:
            yield _sse("session_started", {"session_id": "s1"})
            await asyncio.sleep(30)
        finally:
            finalized.set()

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    with service_patch, reserve, release, logs as log_spy:
        response = await _start(db_session, user, project)
        iterator = response.body_iterator
        await iterator.__anext__()
        await iterator.aclose()
        assert not response._relay.task.done()

        await agent_api.wait_for_detachable_streams(0.0)
        await _settle_background()

    assert response._relay.task.cancelled()
    assert finalized.is_set()
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "client_disconnected"
    assert not agent_api._running_streams


@pytest.mark.integration
@pytest.mark.parametrize(("slot_live", "expected"), [(True, "busy"), (False, "idle"), (None, "idle")])
async def test_status_without_a_local_run_follows_the_account_slot(
    client: AsyncClient, db_session, slot_live, expected
):
    """本进程里没有这一轮：账号名额还占着（收尾中 / 在另一个进程里）答 busy，否则 idle。"""
    _auth, _project, user = await _login_with_project(client, db_session)
    with patch("api.agent.account_has_live_run", return_value=slot_live):
        status = await agent_api.run_status(
            agent_run_id="0" * 32, client_run_token=None, current_user=user, _rate_limit=0
        )
    assert status.state == expected
    assert status.run is None


@pytest.mark.integration
async def test_status_for_an_ended_run_is_idle_even_while_the_account_runs_another(
    client: AsyncClient, db_session
):
    _auth, project, user = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        await asyncio.sleep(30)

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    with service_patch, reserve, release, logs, patch("api.agent.account_has_live_run", return_value=True):
        response = await _start(db_session, user, project)
        await response.body_iterator.__anext__()
        earlier_run = await agent_api.run_status(
            agent_run_id="f" * 32, client_run_token=None, current_user=user, _rate_limit=0
        )
        assert earlier_run.state == "idle"


@pytest.mark.integration
async def test_run_status_endpoint_requires_login_and_validates_ids(client: AsyncClient, db_session):
    auth, _project, _user = await _login_with_project(client, db_session)
    assert (await client.get("/api/v1/agent/runs/status")).status_code == 401
    headers = {"Authorization": f"Bearer {auth}"}
    ok = await client.get("/api/v1/agent/runs/status", headers=headers)
    assert ok.status_code == 200
    assert ok.json() == {"state": "idle", "run": None}
    bad = await client.get("/api/v1/agent/runs/status", params={"agent_run_id": "nope"}, headers=headers)
    assert bad.status_code == 422


def _ending_frames(ending: str, message_id: str, chapter):
    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("content", {"text": _PROSE})
        # 断线之后才写进文件：终态回执要照样列出它。
        await asyncio.sleep(0.15)
        yield _sse(
            "tool_result",
            {
                "tool_name": "create_file",
                "status": "success",
                "data": {
                    "id": chapter.id,
                    "title": chapter.title,
                    "content": "雨还在下。旧书店的门没有锁。",
                    "file_type": "draft",
                },
            },
        )
        if ending == "completed":
            yield _sse("content", {"text": _PROSE})
            yield _sse("done", {"assistant_message_id": message_id})
        elif ending in ("workflow_error", "upstream_error"):
            yield _sse("error", {"message": "这一轮没有完成。", "code": "ERR_AGENT_INTERNAL", "retryable": True})
        elif ending == "escaped_exception":
            raise RuntimeError("failed outside the workflow")
        else:  # deadline
            await asyncio.sleep(30)

    return frames


async def _run_ending(client, db_session, monkeypatch, ending: str, *, detach: bool) -> tuple[dict, dict]:
    from models import ChatMessage

    _auth, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, chapter, _older = _seed_round(db_session, project, user)
    if ending == "deadline":
        monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.4)
        monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)
    service = _FakeService(
        _ending_frames(ending, message_id, chapter),
        message_id,
        provider_attempted=True,
        terminal_model_failure=ending == "upstream_error",
    )
    service_patch, reserve, release, logs = _quota_patches(service)
    with service_patch, reserve, release as refund, logs as log_spy:
        response = await _start(db_session, user, project)
        iterator = response.body_iterator
        await iterator.__anext__()
        if detach:
            await iterator.aclose()
        else:
            with pytest.raises(RuntimeError) if ending == "escaped_exception" else _no_raise():
                async for _frame in iterator:
                    pass
        await asyncio.wait_for(asyncio.gather(response._relay.task, return_exceptions=True), timeout=5)
        await _settle_background()

    log = _billing_log(log_spy)
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    settled = {
        key: log[key]
        for key in (
            "billing_reason",
            "charged",
            "refunded",
            "user_stopped",
            "client_disconnected",
            "deadline_exceeded",
            "unexpected_exception",
            "produced_output",
        )
    }
    settled["refund_calls"] = refund.call_count
    outcome = dict(metadata.get("stop_outcome") or {})
    # 两次运行各有自己的章节文件：比较时去掉 id。
    outcome["written_files"] = [
        {key: value for key, value in item.items() if key != "id"}
        for item in outcome.get("written_files", [])
    ]
    return settled, outcome


class _no_raise:
    def __enter__(self):
        return None

    def __exit__(self, *_exc):
        return False


@pytest.mark.integration
@pytest.mark.parametrize(
    "ending", ["completed", "workflow_error", "upstream_error", "escaped_exception", "deadline"]
)
async def test_a_round_settles_the_same_with_or_without_its_connection(
    client: AsyncClient, db_session, monkeypatch, ending
):
    """同一种结束方式，连接在与不在，计费结果和写回历史的终态必须一致。"""
    attached = await _run_ending(client, db_session, monkeypatch, ending, detach=False)
    detached = await _run_ending(client, db_session, monkeypatch, ending, detach=True)

    assert detached == attached
    assert attached[0]["client_disconnected"] is False
    # 每种结束方式都留下了终态回执，且列出断线之后才写的那一章。
    assert attached[1]["written_files"] == [{"title": "第2章 入宅", "words": 12}]
    assert attached[1]["saved_output"] is True


def _asgi_scope(auth: str, run_token: str, body: bytes, spec_version: str) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/agent/stream",
        "raw_path": b"/api/v1/agent/stream",
        "query_string": b"",
        "root_path": "",
        "client": ("203.0.113.9", 4321),
        "server": ("test", 80),
        "headers": [
            (b"host", b"test"),
            (b"authorization", f"Bearer {auth}".encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"x-client-stop-contract", b"1"),
            (b"x-client-detach-contract", b"1"),
            (b"x-client-run-token", run_token.encode()),
        ],
    }


@pytest.mark.integration
@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_real_asgi_disconnect_detaches_instead_of_cancelling(
    client: AsyncClient, db_session, monkeypatch, spec_version
):
    """经完整的 ASGI 应用断线（2.3：监听到 http.disconnect 后取消响应；2.4：发送失败）：这一轮都继续跑完。"""
    auth, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)
    resume = asyncio.Event()
    finished = asyncio.Event()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("content", {"text": _PROSE})
        await resume.wait()
        yield _sse("content", {"text": _PROSE})
        yield _sse("done", {})
        finished.set()

    body = json.dumps({"project_id": str(project.id), "message": "写第五章"}).encode()
    run_token = _token()
    disconnected = asyncio.Event()
    request_sent = False
    response_start: dict = {}
    received = bytearray()

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if disconnected.is_set():
            raise OSError("client went away")
        if message["type"] == "http.response.start":
            response_start.update(message)
        elif message["type"] == "http.response.body":
            received.extend(message.get("body", b""))
            if b"event: content" in received:
                disconnected.set()

    service_patch, reserve, release, logs = _quota_patches(_FakeService(frames, provider_attempted=True))
    with service_patch, reserve, release as refund, logs as log_spy:
        try:
            await asyncio.wait_for(app(_asgi_scope(auth, run_token, body, spec_version), receive, send), timeout=5)
        except Exception as exc:  # noqa: BLE001 - 2.4 的发送失败以 ClientDisconnect 结束请求
            assert type(exc).__name__ == "ClientDisconnect"

        assert response_start["status"] == 200
        headers = {key.decode().lower(): value.decode() for key, value in response_start["headers"]}
        assert headers["x-agent-detach"] == "1"
        run_id = headers["x-agent-run-id"]
        running = agent_api._running_streams[(user.id, run_id)]
        assert running.relay is not None and running.relay.detached
        assert running.client_run_token == run_token
        assert not finished.is_set()

        resume.set()
        await asyncio.wait_for(running.relay.task, timeout=5)
        await _settle_background()

    assert finished.is_set()
    refund.assert_not_called()
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "completed"
    assert log["client_disconnected"] is False
    assert log["client_detached"] is True
