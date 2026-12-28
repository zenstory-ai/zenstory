"""/agent/stream 路由层：SSE 心跳、请求级时限、退款判定、断线计费。"""

import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from httpx import AsyncClient
from starlette.requests import Request

import api.agent as agent_api
from models import Project, User
from services.core.auth_service import hash_password

_CHARGED_PERIOD = datetime(2026, 10, 5, 16, tzinfo=UTC)
# 真正的回复正文（超过一句过渡旁白的长度），停止 / 断线时算产出。
_PROSE = "第三章的节奏偏慢：前两节都在交代旧书店的来历，主角直到第三节才第一次碰到那本没有书名的旧账本，读者等得太久，建议把账本提前到开头。"

_SYNTHETIC_REQUEST = Request({"type": "http", "headers": []})


async def _login_with_project(client: AsyncClient, db_session) -> tuple[str, Project, User]:
    suffix = uuid4().hex[:8]
    user = User(
        username=f"stream_hardening_{suffix}",
        email=f"stream_hardening_{suffix}@example.com",
        hashed_password=hash_password("password123"),
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    project = Project(name="Stream Hardening", owner_id=user.id)
    db_session.add(project)
    db_session.commit()
    login = await client.post(
        "/api/auth/login", data={"username": user.username, "password": "password123"}
    )
    assert login.status_code == 200
    return login.json()["access_token"], project, user


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _frame_data(text: str, event: str) -> dict | None:
    for frame in text.split("\n\n"):
        lines = frame.strip().splitlines()
        if lines and lines[0] == f"event: {event}":
            return json.loads(lines[1].split(":", 1)[1])
    return None


_FAKE_ASSISTANT_MESSAGE_ID = "assistant-message-of-this-round"


class _FakeService:
    """Yields the given frames; like the real service, hands back the assistant message id
    once the (cancelled) round's history is saved."""

    def __init__(
        self,
        frames_factory,
        message_id: str | None = _FAKE_ASSISTANT_MESSAGE_ID,
        saved_file_word_counts=None,
        runs_started: int = 0,
        provider_attempted: bool = False,
        terminal_model_failure: bool = False,
    ):
        self._frames_factory = frames_factory
        self._message_id = message_id
        self._saved_file_word_counts = saved_file_word_counts
        self._runs_started = runs_started
        self._provider_attempted = provider_attempted
        self._terminal_model_failure = terminal_model_failure

    async def process_stream(self, *, run_outcome=None, **_kwargs):
        if run_outcome is not None:
            if self._runs_started:
                run_outcome.runs_started = self._runs_started
            if self._provider_attempted:
                run_outcome.provider_attempted = True
            if self._terminal_model_failure:
                run_outcome.terminal_model_failure = True
        try:
            async for frame in self._frames_factory():
                yield frame
        finally:
            if run_outcome is not None:
                if self._saved_file_word_counts is not None:
                    run_outcome.saved_file_word_counts = self._saved_file_word_counts
                run_outcome.resolve_message_id(self._message_id)


@pytest.fixture(autouse=True)
def _round_outcome_on_test_db(monkeypatch):
    """Placeholder cleanup and outcome records open their own sessions: keep them on the test DB."""
    import database
    from tests.conftest import TestSessionLocal

    monkeypatch.setattr(database, "create_session", TestSessionLocal)


async def _post_stream(client, token, project):
    return await client.post(
        "/api/v1/agent/stream",
        json={"project_id": str(project.id), "message": "写第五章"},
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.mark.asyncio
async def test_offloaded_refund_preserves_charged_period(db_session):
    """Postgres-style threadpool refunds must target the reservation's day."""
    with (
        patch("api.agent.should_offload_session_work", return_value=True),
        patch("api.agent.asyncio.to_thread", new=AsyncMock(return_value=True)) as to_thread,
    ):
        refunded = await agent_api._refund_quota(
            db_session,
            "user-1",
            _CHARGED_PERIOD,
            "synthetic-run",
            billing_reason="internal_error",
        )

    assert refunded is True
    to_thread.assert_awaited_once_with(
        agent_api._release_ai_conversation_sync,
        "user-1",
        _CHARGED_PERIOD,
        "synthetic-run",
    )


@pytest.mark.integration
async def test_stream_sends_heartbeat_comment_frames_while_idle(client: AsyncClient, db_session, monkeypatch):
    token, project, _ = await _login_with_project(client, db_session)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        await asyncio.sleep(0.3)
        yield _sse("done", {})

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _post_stream(client, token, project)

    assert response.status_code == 200
    assert ": ping\n\n" in response.text
    assert response.text.rstrip().endswith("data: {}")
    refund.assert_not_called()


@pytest.mark.integration
async def test_stream_wall_clock_deadline_ends_with_timeout_error(client: AsyncClient, db_session, monkeypatch):
    token, project, _ = await _login_with_project(client, db_session)
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.3)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.1)
    cancelled = asyncio.Event()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        yield _sse("done", {})

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _post_stream(client, token, project)

    assert response.status_code == 200
    assert "event: error" in response.text
    assert "ERR_AGENT_RUN_TIMEOUT" in response.text
    assert cancelled.is_set()
    # 没有任何产出：退还额度，并在 error 帧之后告诉前端这一轮不计入。
    assert refund.call_args.kwargs["period_start"] == _CHARGED_PERIOD
    assert _frame_data(response.text, "quota_refunded") == {"refunded": True, "kind": "error"}
    assert response.text.index("event: error") < response.text.index("event: quota_refunded")


@pytest.mark.integration
async def test_tool_failure_circuit_is_not_refunded(client: AsyncClient, db_session):
    token, project, _ = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse(
            "error",
            {
                "message": "工具 load_skill 连续失败",
                "code": "ERR_AGENT_TOOL_FAILURE_LIMIT",
                "retryable": False,
                "refundable": False,
            },
        )

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, provider_attempted=True)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _post_stream(client, token, project)

    assert response.status_code == 200
    refund.assert_not_called()
    assert "quota_refunded" not in response.text


@pytest.mark.integration
@pytest.mark.parametrize("terminal_model_failure", [False, True])
async def test_error_after_streamed_body_refunds_only_on_upstream_model_error(
    client: AsyncClient, db_session, terminal_model_failure
):
    """已流出正文后出错：未恢复的上游模型服务错误照常退还，非模型本地错误计费。"""
    token, project, _ = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("file_content", {"file_id": "f1", "chunk": "第五章的正文已经写了三千字……"})
        yield _sse(
            "error",
            {
                "message": "x",
                "code": "ERR_AGENT_UPSTREAM_UNAVAILABLE" if terminal_model_failure else "ERR_AGENT_INTERNAL",
                "retryable": terminal_model_failure,
                "refundable": terminal_model_failure,
            },
        )

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(
                frames,
                provider_attempted=True,
                terminal_model_failure=terminal_model_failure,
            ),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _post_stream(client, token, project)

    assert refund.called is terminal_model_failure
    if terminal_model_failure:
        assert _frame_data(response.text, "quota_refunded") == {"refunded": True, "kind": "error"}
    else:
        assert "quota_refunded" not in response.text


@pytest.mark.integration
async def test_real_internal_error_without_output_is_still_refunded(client: AsyncClient, db_session):
    token, project, _ = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse(
            "error",
            {"message": "x", "code": "ERR_AGENT_UPSTREAM_UNAVAILABLE", "retryable": True, "refundable": True},
        )

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, provider_attempted=True, terminal_model_failure=True),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _post_stream(client, token, project)

    refund.assert_called_once()
    assert _frame_data(response.text, "quota_refunded") == {"refunded": True, "kind": "error"}


@pytest.mark.integration
async def test_runaway_stop_after_model_start_is_charged(client: AsyncClient, db_session):
    """已进入模型调用后的无进展护栏停机不再退还额度。"""
    token, project, _ = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("content", {"text": "我再看一下第四章……"})
        yield _sse(
            "error",
            {
                "message": "AI 一直在翻看同样的资料",
                "code": "ERR_AGENT_TOOL_FAILURE_LIMIT",
                "retryable": False,
                "refundable": False,
                "reason": "no_progress",
            },
        )

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, provider_attempted=True)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _post_stream(client, token, project)

    refund.assert_not_called()
    assert "quota_refunded" not in response.text


@pytest.mark.integration
async def test_refund_that_did_not_apply_is_not_announced(client: AsyncClient, db_session):
    """该退但没退成（例如额度行已跨日）：不能告诉作者「不计入」。"""
    token, project, _ = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse(
            "error",
            {"message": "x", "code": "ERR_AGENT_UPSTREAM_UNAVAILABLE", "retryable": True, "refundable": True},
        )

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=False) as refund,
    ):
        response = await _post_stream(client, token, project)

    refund.assert_called_once()
    assert "quota_refunded" not in response.text


def _billing_log(log_spy) -> dict:
    billing_logs = [
        call.kwargs for call in log_spy.call_args_list
        if len(call.args) >= 3 and call.args[2] == "Agent stream billing evaluated"
    ]
    assert billing_logs
    return billing_logs[-1]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("provider_attempted", "output_frames", "billing_reason", "refunded"),
    [
        (False, [], "client_disconnected_before_model", True),
        (True, [_sse("thinking_content", {"content": "先读大纲"})], "client_disconnected", False),
        (True, [_sse("content", {"text": _PROSE})], "client_disconnected", False),
    ],
)
async def test_generator_exit_disconnect_refunds_only_before_model_start(
    client: AsyncClient, db_session, provider_attempted, output_frames, billing_reason, refunded
):
    """以 aclose（GeneratorExit）方式断线：进入模型调用前在后台退还，进入模型调用后照常计费。"""
    _token, project, user = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        for frame in output_frames:
            yield frame
        await asyncio.sleep(30)
        yield _sse("done", {})

    body = agent_api.AgentRequest(project_id=str(project.id), message="写第五章")
    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, provider_attempted=provider_attempted),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
        patch("api.agent.log_with_context") as log_spy,
    ):
        response = await agent_api.stream_request(
            _SYNTHETIC_REQUEST,
            body=body,
            session=db_session,
            current_user=user,
            accept_language=None,
            _rate_limit=0,
        )
        iterator = response.body_iterator
        received = [await iterator.__anext__() for _ in range(1 + len(output_frames))]
        assert received[0].startswith("event: session_started")
        await iterator.aclose()
        await asyncio.gather(*agent_api._detached_refund_tasks)

    assert refund.called is refunded
    log = _billing_log(log_spy)
    assert log["billing_reason"] == billing_reason
    assert log["client_disconnected"] is True
    assert log["user_stopped"] is False


@pytest.mark.integration
@pytest.mark.parametrize(
    ("provider_attempted", "output_frames", "billing_reason", "refund_kind", "expected_produced_output"),
    [
        (False, [], "user_stopped_before_model", "stopped", False),
        (True, [_sse("thinking_content", {"content": "先读大纲"})], "user_stopped", None, False),
        (True, [_sse("content", {"text": _PROSE})], "user_stopped", None, True),
    ],
)
async def test_author_stop_ends_run_on_open_stream_and_settles_billing(
    client: AsyncClient,
    db_session,
    provider_attempted,
    output_frames,
    billing_reason,
    refund_kind,
    expected_produced_output,
):
    """作者点停止：运行在原连接上收尾（停止卡片 + done），进入模型前退还并告前端，进入模型后计费且 done.charged 与实际结算一致。"""
    _token, project, user = await _login_with_project(client, db_session)
    source_closed = asyncio.Event()

    async def frames():
        try:
            yield _sse("session_started", {"session_id": "s1"})
            for frame in output_frames:
                yield frame
            await asyncio.sleep(30)
            yield _sse("done", {})
        finally:
            source_closed.set()

    body = agent_api.AgentRequest(project_id=str(project.id), message="写第五章")
    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, provider_attempted=provider_attempted),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
        patch("api.agent.log_with_context") as log_spy,
    ):
        response = await agent_api.stream_request(
            _SYNTHETIC_REQUEST,
            body=body,
            session=db_session,
            current_user=user,
            accept_language=None,
            _rate_limit=0,
        )
        run_id = response.headers["X-Agent-Run-ID"]
        iterator = response.body_iterator
        for _ in range(1 + len(output_frames)):
            await iterator.__anext__()

        stopped = await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=run_id),
            current_user=user,
            _rate_limit=0,
        )
        assert stopped.stop_requested is True
        rest = "".join([frame async for frame in iterator])

    assert source_closed.is_set()
    assert _frame_data(rest, "workflow_stopped") == {
        "reason": "user_stopped",
        "message": agent_api.USER_STOPPED_MESSAGE,
    }
    done = _frame_data(rest, "done")
    # 停止轮的 done 带上这一轮助手消息的 id：反馈、时间戳绑到正确的消息上。
    assert done["assistant_message_id"] == _FAKE_ASSISTANT_MESSAGE_ID
    assert done["session_id"] == "s1"
    assert done["stop_reason"] == "user_stopped"
    assert done["charged"] is (refund_kind is None)
    assert done["produced_output"] is expected_produced_output
    refund_frame = _frame_data(rest, "quota_refunded")
    if refund_kind is None:
        assert refund_frame is None
        refund.assert_not_called()
    else:
        assert refund_frame == {"refunded": True, "kind": refund_kind}
        refund.assert_called_once()
    log = _billing_log(log_spy)
    assert log["billing_reason"] == billing_reason
    assert log["user_stopped"] is True
    assert log["client_disconnected"] is False


@pytest.mark.integration
async def test_stop_request_for_another_users_run_does_not_stop_it(client: AsyncClient, db_session):
    """停止信号按用户命名：别人拿到 run id 也停不了这次运行。"""
    _token, project, owner = await _login_with_project(client, db_session)
    _other_token, _other_project, other = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        await asyncio.sleep(0.8)
        yield _sse("content", {"text": "照常写完"})
        yield _sse("done", {})

    body = agent_api.AgentRequest(project_id=str(project.id), message="写第五章")
    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True),
    ):
        response = await agent_api.stream_request(
            _SYNTHETIC_REQUEST,
            body=body,
            session=db_session,
            current_user=owner,
            accept_language=None,
            _rate_limit=0,
        )
        iterator = response.body_iterator
        await iterator.__anext__()
        stopped = await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=other,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])

    assert stopped.stop_requested is False

    assert _frame_data(rest, "workflow_stopped") is None
    assert _frame_data(rest, "content") == {"text": "照常写完"}


@pytest.mark.integration
async def test_billing_log_line_carries_run_summary(client: AsyncClient, db_session):
    """每次 run 一行结构化摘要：模型、token、调用次数、LLM 耗时、结束原因、是否退款。"""
    _token, project, user = await _login_with_project(client, db_session)

    class ReportingService:
        async def process_stream(self, *, run_report, **_kwargs):
            yield _sse("content", {"text": "好的"})
            run_report.update(
                {
                    "first_tool_started_ms": 100.0,
                    "first_body_persisted_ms": None,
                    "stage_timings": {"model": {"count": 2, "total_ms": 1000.0, "max_ms": 600.0,
                                                  "error_count": 0, "interrupted_count": 0}},
                    "model": "deepseek-test",
                    "input_tokens": 1200,
                    "output_tokens": 300,
                    "model_calls": 3,
                    "llm_duration_ms": 4567.0,
                    "stop_reason": "end_turn",
                }
            )
            yield _sse("done", {})

    body = agent_api.AgentRequest(project_id=str(project.id), message="写第五章")
    with (
        patch("api.agent.get_agent_service", return_value=ReportingService()),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True),
        patch("api.agent.log_with_context") as log_spy,
    ):
        response = await agent_api.stream_request(
            _SYNTHETIC_REQUEST,
            body=body,
            session=db_session,
            current_user=user,
            accept_language=None,
            _rate_limit=0,
        )
        _ = [frame async for frame in response.body_iterator]

    summary = [
        call.kwargs for call in log_spy.call_args_list
        if len(call.args) >= 3 and call.args[2] == "Agent stream billing evaluated"
    ][-1]
    assert summary["run_model"] == "deepseek-test"
    assert summary["run_input_tokens"] == 1200
    assert summary["run_output_tokens"] == 300
    assert summary["run_model_calls"] == 3
    assert summary["run_llm_duration_ms"] == 4567.0
    assert summary["run_stop_reason"] == "end_turn"
    assert summary["billing_reason"] == "completed"
    assert summary["refunded"] is False
    assert summary["run_first_tool_started_ms"] == 100.0
    assert summary["run_first_body_persisted_ms"] is None
    assert summary["run_stage_timings"]["model"]["max_ms"] == 600.0


# ------------------------------------------------------------------ 停止 / 断线一轮的收尾


def _seed_round(db_session, project, user):
    """A chat session with this round's user + (empty, stopped) assistant message, and files."""
    from models import ChatMessage, ChatSession, File

    chat = ChatSession(user_id=user.id, project_id=project.id)
    db_session.add(chat)
    db_session.commit()
    db_session.add(ChatMessage(session_id=chat.id, role="user", content="写第一章"))
    assistant = ChatMessage(
        session_id=chat.id,
        role="assistant",
        content="",
        message_metadata=json.dumps({"stop_reason": "user_stopped"}),
    )
    db_session.add(assistant)
    placeholder = File(project_id=project.id, title="第1章 最后一页", content="", file_type="draft")
    filled = File(project_id=project.id, title="第2章 入宅", content="", file_type="draft")
    older_empty = File(project_id=project.id, title="作者自己建的空白页", content="", file_type="draft")
    db_session.add_all([placeholder, filled, older_empty])
    db_session.commit()
    return assistant.id, placeholder, filled, older_empty


def _create_file_result(file) -> str:
    # 与真实 create_file 结果一样带建好时的版本（serialize_file 的 updated_at）。
    return _sse(
        "tool_result",
        {
            "tool_name": "create_file",
            "status": "success",
            "data": {
                "id": file.id, "title": file.title, "content": "", "file_type": "draft",
                "updated_at": file.updated_at.isoformat(),
            },
        },
    )


async def _stream(
    db_session, user, project, service, *, client_stop_contract: str | None = "1",
    accept_language: str | None = None,
):
    # 默认是认识停止约定的新前端（带 X-Client-Stop-Contract: 1）。
    body = agent_api.AgentRequest(project_id=str(project.id), message="写第一章")
    return await agent_api.stream_request(
        _SYNTHETIC_REQUEST,
        body=body,
        session=db_session,
        current_user=user,
        accept_language=accept_language,
        client_stop_contract=client_stop_contract,
        _rate_limit=0,
    )


@pytest.mark.integration
async def test_stop_after_only_narration_and_an_empty_chapter_refunds_and_removes_the_placeholder(
    client: AsyncClient, db_session
):
    """一句过渡旁白 + create_file 建了空章节就停：不计入，空章节移除并告诉作者，终态写回助手消息。"""
    from models import ChatMessage, File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, older_empty = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("content", {"text": "我先看一遍全书大纲。"})
        yield _sse("tool_call", {"tool_name": "query_files", "arguments": {}})
        yield _sse("tool_result", {"tool_name": "query_files", "status": "success"})
        yield _create_file_result(placeholder)
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(5):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    assert _frame_data(rest, "done")["assistant_message_id"] == message_id
    assert _frame_data(rest, "done")["produced_output"] is False
    # 没有写进正文的文件：done 不带 written_files（与旧服务端的帧一样）。
    assert "written_files" not in _frame_data(rest, "done")
    assert _frame_data(rest, "quota_refunded") == {
        "refunded": True,
        "kind": "stopped",
        "removed_files": [{"id": placeholder.id, "title": "第1章 最后一页"}],
    }
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is True
    # 不是这一轮建的空文件不动。
    assert db_session.get(File, older_empty.id).is_deleted is False
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_reason"] == "user_stopped"
    assert metadata["stop_outcome"] == {
        "reason": "user_stopped",
        "charged": False,
        "saved_output": False,
        "removed_files": ["第1章 最后一页"],
    }


@pytest.mark.integration
@pytest.mark.parametrize("then_disconnect", [False, True])
async def test_refunded_stop_keeps_a_blank_chapter_the_author_has_unsaved_text_in(
    client: AsyncClient, db_session, then_disconnect
):
    """停止前编辑器没存下作者在空章节里打的字（保存失败 / 超时）：停止请求带上这个文件，
    这一轮照样退还，但这一章不被当作空白占位文件移除；离开页面（停止后马上断线）也一样。"""
    from models import File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, filled, _older = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        yield _create_file_result(filled)
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(3):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(
                agent_run_id=response.headers["X-Agent-Run-ID"], keep_file_ids=[placeholder.id]
            ),
            current_user=user,
            _rate_limit=0,
        )
        if then_disconnect:
            await iterator.aclose()
            await asyncio.gather(*agent_api._detached_refund_tasks)
        else:
            rest = "".join([frame async for frame in iterator])
            assert _frame_data(rest, "quota_refunded")["removed_files"] == [
                {"id": filled.id, "title": "第2章 入宅"}
            ]
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is False
    # 作者没在里面打字的空章节照常移除。
    assert db_session.get(File, filled.id).is_deleted is True


@pytest.mark.integration
async def test_refunded_stop_keeps_a_new_blank_chapter_the_author_renamed_meanwhile(
    client: AsyncClient, db_session
):
    """这一轮新建的空章节，作者在生成期间给它改了标题（版本前进，正文仍空）：照样退还，
    但它不再是这一轮原样留下的占位文件，不删；终态不说移除了它。"""
    from config.datetime_utils import advance_timestamp, utcnow
    from models import ChatMessage, File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(2):
            await iterator.__anext__()
        placeholder.title = "作者改的标题"
        placeholder.updated_at = advance_timestamp(placeholder.updated_at, now=utcnow())
        db_session.add(placeholder)
        db_session.commit()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    assert _frame_data(rest, "quota_refunded") == {"refunded": True, "kind": "stopped"}
    db_session.expire_all()
    kept = db_session.get(File, placeholder.id)
    assert kept.is_deleted is False and kept.title == "作者改的标题"
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_outcome"] == {
        "reason": "user_stopped",
        "charged": False,
        "saved_output": False,
        "unwritten_files": [{"id": placeholder.id, "title": "第1章 最后一页"}],
    }


@pytest.mark.integration
async def test_stop_after_chapter_body_was_written_is_charged_and_keeps_files(
    client: AsyncClient, db_session
):
    """正文已流进章节再停：计费，文件一个都不动，终态写「已写入的内容已保存」。"""
    from models import ChatMessage, File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, filled, _older = _seed_round(db_session, project, user)
    filled.content = "雨还在下。"
    db_session.add(filled)
    db_session.commit()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(filled)
        yield _sse("file_content", {"file_id": filled.id, "chunk": "雨还在下。"})
        yield _create_file_result(placeholder)
        await asyncio.sleep(30)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, message_id, {filled.id: 4}, provider_attempted=True),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(4):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_not_called()
    assert _frame_data(rest, "done")["charged"] is True
    assert _frame_data(rest, "quota_refunded") is None
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is False
    assert db_session.get(File, filled.id).is_deleted is False
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    # 终态列出写进了正文的章节（空白的第1章不算），作者刷新后知道写了什么。
    assert outcome == {
        "reason": "user_stopped",
        "charged": True,
        "saved_output": True,
        "written_files": [{"id": filled.id, "title": "第2章 入宅", "words": 4}],
        "unwritten_files": [{"id": placeholder.id, "title": placeholder.title}],
    }


@pytest.mark.integration
async def test_stopped_round_done_frame_names_the_written_files_like_the_stop_outcome(
    client: AsyncClient, db_session
):
    """停止当场的 done 帧就带 written_files，与之后落库的 stop_outcome 同一份：作者不刷新
    也看得到「已保存《第2章 入宅》…」。只建了空文件的第1章不列。"""
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, filled, older = _seed_round(db_session, project, user)
    body = "雨还在下。旧书店的门没有锁。"

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        yield _sse(
            "tool_result",
            {
                "tool_name": "create_file",
                "status": "success",
                "data": {"id": filled.id, "title": filled.title, "content": body, "file_type": "draft"},
            },
        )
        yield _sse(
            "tool_result",
            {
                "tool_name": "edit_file",
                "status": "success",
                "data": {"id": older.id, "title": older.title, "mutation_applied": True},
            },
        )
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True),
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(4):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    done = _frame_data(rest, "done")
    assert done["stop_reason"] == "user_stopped"
    assert done["file_mutated"] is True
    assert done["written_files"] == [
        {"id": filled.id, "title": "第2章 入宅", "words": 12},
        {"id": older.id, "title": "作者自己建的空白页"},
    ]
    db_session.expire_all()
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome["written_files"] == done["written_files"]


@pytest.mark.integration
async def test_stopped_round_does_not_infer_file_mutation_from_an_unconfirmed_body_frame(
    client: AsyncClient, db_session
):
    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, filled, _older = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(filled)
        yield _sse("file_content", {"file_id": filled.id, "chunk": "尚未确认保存的正文。"})
        await asyncio.sleep(30)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, message_id, {filled.id: None}),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(3):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    done = _frame_data(rest, "done")
    assert done["file_mutated"] is False
    assert "written_files" not in done
    assert done["unwritten_files"] == [{"id": filled.id, "title": filled.title}]


@pytest.mark.integration
async def test_stopped_project_metadata_update_is_saved_without_reporting_a_file_mutation(
    client: AsyncClient, db_session
):
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, _filled, _older = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse(
            "tool_result",
            {
                "tool_name": "update_project",
                "status": "success",
                "data": {"updated_fields": ["summary", "notes"]},
            },
        )
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(2):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    assert _frame_data(rest, "done")["file_mutated"] is False
    db_session.expire_all()
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome["saved_output"] is True


@pytest.mark.integration
async def test_disconnect_after_a_chapter_was_written_records_which_chapter(
    client: AsyncClient, db_session
):
    """U088：create_file 已带正文写好第2章，回复只有一句开场白时连接断开。计费，终态写明
    写进了《第2章 入宅》和字数，而不只是「已写入的内容已保存」。"""
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, filled, _older = _seed_round(db_session, project, user)
    body = "雨还在下。旧书店的门没有锁。"

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("content", {"text": "我先看卷一细纲里第2章的要求。"})
        yield _sse(
            "tool_result",
            {
                "tool_name": "create_file",
                "status": "success",
                "data": {"id": filled.id, "title": filled.title, "content": body, "file_type": "draft"},
            },
        )
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id, provider_attempted=True)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(3):
            await iterator.__anext__()
        await iterator.aclose()
        await asyncio.gather(*agent_api._detached_refund_tasks)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_not_called()
    db_session.expire_all()
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome["reason"] == "client_disconnected"
    assert outcome["charged"] is True
    assert outcome["saved_output"] is True
    assert outcome["written_files"] == [{"id": filled.id, "title": "第2章 入宅", "words": 12}]


@pytest.mark.integration
async def test_complete_delivery_keeps_normal_done_without_round_warning(client, db_session):
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, empty, filled, _older = _seed_round(db_session, project, user)
    for file in (empty, filled):
        file.content = "雨还在下。"
        db_session.add(file)
    db_session.commit()

    async def frames():
        for file in (empty, filled):
            yield _sse("tool_result", {"tool_name": "create_file", "status": "success",
                                      "data": {"id": file.id, "title": file.title, "content": file.content, "file_type": "draft"}})
        yield _sse("done", {"assistant_message_id": message_id})

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])
        if agent_api._round_outcome_tasks:
            await asyncio.gather(*agent_api._round_outcome_tasks)
    # Fully delivered: a write receipt (#267), but no "save not confirmed" warning.
    done = _frame_data(text, "done")
    assert done["file_mutated"] is True
    assert [item["id"] for item in done["written_files"]] == [empty.id, filled.id]
    assert "unwritten_files" not in done
    db_session.expire_all()
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata or "{}")["stop_outcome"]
    assert outcome["reason"] == "completed"
    assert "unwritten_files" not in outcome


@pytest.mark.integration
async def test_api_keeps_a_service_confirmed_file_mutation_without_a_delivery_receipt(
    client, db_session
):
    _token, project, user = await _login_with_project(client, db_session)

    async def frames():
        yield _sse("done", {"file_mutated": True})

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])

    assert _frame_data(text, "done")["file_mutated"] is True


@pytest.mark.integration
async def test_completed_project_metadata_update_does_not_report_a_file_mutation(
    client, db_session
):
    _token, project, user = await _login_with_project(client, db_session)

    async def frames():
        yield _sse(
            "tool_result",
            {
                "tool_name": "update_project",
                "status": "success",
                "data": {"updated_fields": ["writing_style"]},
            },
        )
        yield _sse("done", {"file_mutated": False})

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])

    assert _frame_data(text, "done")["file_mutated"] is False


@pytest.mark.integration
@pytest.mark.parametrize(
    ("output_frames", "charged"),
    [
        ([_sse("content", {"text": "正在查看已有的全书大纲，确认现有设定后再梳理主线。"})], False),
        (
            [
                _sse(
                    "tool_result",
                    {
                        "tool_name": "delete_file",
                        "status": "success",
                        "data": True,
                    },
                )
            ],
            True,
        ),
    ],
)
async def test_disconnect_settles_in_background_and_records_the_outcome(
    client: AsyncClient, db_session, output_frames, charged
):
    """离开 / 后退断线：旁白不算产出（退还并移除空章节）；并行写章已完成算产出（计费）。"""
    from models import ChatMessage, File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        for frame in output_frames:
            yield frame
        await asyncio.sleep(30)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, message_id, provider_attempted=charged),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(2 + len(output_frames)):
            await iterator.__anext__()
        await iterator.aclose()
        await asyncio.gather(*agent_api._detached_refund_tasks)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    assert refund.called is (not charged)
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is (not charged)
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_reason"] == "client_disconnected"
    assert metadata["stop_outcome"]["reason"] == "client_disconnected"
    assert metadata["stop_outcome"]["charged"] is charged


@pytest.mark.integration
async def test_disconnect_from_a_tab_without_the_stop_contract_keeps_files_and_writes_no_stop_row(
    client: AsyncClient, db_session
):
    """发布前打开的旧标签页（没有 /stop、不带停止约定头）断线：照旧退还没产出的一轮，
    但不移除这一轮建的空章节、不让 service 写空的「已中断」助手消息、不写终态——
    旧前端收不到 removed_files，文件树里还列着那一章。"""
    from models import ChatMessage, File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    seen_stop_kind: list[str | None] = []

    class _RecordingService(_FakeService):
        async def process_stream(self, *, run_outcome=None, **kwargs):
            try:
                async for frame in super().process_stream(run_outcome=run_outcome, **kwargs):
                    yield frame
            finally:
                seen_stop_kind.append(run_outcome.stop_kind if run_outcome is not None else None)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_RecordingService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None, client_stop_contract=None)
        iterator = response.body_iterator
        for _ in range(2):
            await iterator.__anext__()
        await iterator.aclose()
        await asyncio.gather(*agent_api._detached_refund_tasks)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    # service 拿不到 stop_kind：按原来的取消原因补存，没有产出就不写助手消息。
    assert seen_stop_kind == [None]
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is False
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert "stop_outcome" not in metadata


@pytest.mark.integration
async def test_disconnect_after_done_settles_as_completed_without_an_interrupted_stamp(
    client: AsyncClient, db_session
):
    """答完（done 已发出）后还在收尾时面板卸载：短回答照常计费，助手消息不被写成「已中断」。"""
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, _filled, _older = _seed_round(db_session, project, user)
    message = db_session.get(ChatMessage, message_id)
    message.content = "第三章叫《雪夜》。"
    message.message_metadata = json.dumps({"stop_reason": "end_turn"})
    db_session.add(message)
    db_session.commit()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("content", {"text": "第三章叫《雪夜》。"})
        yield _sse("done", {"assistant_message_id": message_id})
        # done 之后 process_stream 还在清理 steering 队列等收尾。
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
        patch("api.agent.log_with_context") as log_spy,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(3):
            await iterator.__anext__()
        await iterator.aclose()
        await asyncio.gather(*agent_api._detached_refund_tasks)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_not_called()
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "completed"
    assert log["client_disconnected"] is True
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata == {"stop_reason": "end_turn"}


@pytest.mark.integration
@pytest.mark.parametrize("source_fact", ["rolled_back", "unwritten", "tool_call_exhausted"])
async def test_undelivered_done_still_persists_source_observed_incomplete_round(
    client: AsyncClient, db_session, source_fact
):
    """producer 已观察到未完成事实和 done、但消费端尚未取到它们就断开：
    正常终态仍须按 incomplete 落库，不能因 delivery={} 退化成 completed 或 interrupted。
    """
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    message = db_session.get(ChatMessage, message_id)
    message.message_metadata = json.dumps({"stop_reason": "end_turn"})
    db_session.add(message)
    db_session.commit()
    done_queued = asyncio.Event()

    async def frames():
        yield _sse("session_started", {"session_id": "source-terminal"})
        if source_fact in {"rolled_back", "tool_call_exhausted"}:
            # A successful write that cannot name its target still counts as saved output.
            yield _sse("tool_result", {
                "tool_name": "delete_file",
                "status": "success",
                "data": True,
            })
        if source_fact != "tool_call_exhausted":
            yield _create_file_result(placeholder)
        if source_fact == "rolled_back":
            yield _sse("iteration_exhausted", {
                "layer": "empty_file_correction",
                "rolled_back_files": [{"id": placeholder.id, "title": placeholder.title}],
            })
        elif source_fact == "tool_call_exhausted":
            yield _sse("iteration_exhausted", {
                "layer": "tool_call", "limit": "wall_clock",
                "iterations_used": 12, "max_iterations": 60,
                "reason": "run reached its wall-clock wrap-up boundary",
            })
        yield _sse("done", {"assistant_message_id": message_id})
        # Reaching the next iteration proves SSEStreamPump called on_item and queued done.
        done_queued.set()
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        delivered = [await anext(iterator)]
        await asyncio.wait_for(done_queued.wait(), 0.2)
        await iterator.aclose()
        await asyncio.gather(*agent_api._round_outcome_tasks)

    assert "".join(delivered).count("event: done") == 0
    assert "".join(delivered).count("event: error") == 0
    refund.assert_not_called()
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_reason"] == "end_turn"
    expected_outcome = {
        "reason": "incomplete",
        "charged": True,
        "saved_output": source_fact in {"rolled_back", "tool_call_exhausted"},
    }
    if source_fact == "unwritten":
        expected_outcome["unwritten_files"] = [{"id": placeholder.id, "title": placeholder.title}]
    assert metadata["stop_outcome"] == expected_outcome


@pytest.mark.integration
async def test_stop_refund_survives_the_request_being_cancelled_while_it_is_queued(
    client: AsyncClient, db_session
):
    """作者停止后、退还还在排队时连接被取消：退还照样完成，终态记「未计入」，空章节照样移除。"""
    from models import ChatMessage, File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    entered = asyncio.Event()
    gate = asyncio.Event()
    finished: list[bool] = []

    async def slow_refund(*_args, **_kwargs) -> bool:
        entered.set()
        await gate.wait()
        finished.append(True)
        return True

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent._refund_quota_independent", side_effect=slow_refund),
        patch("api.agent.log_with_context") as log_spy,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(2):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )

        async def consume() -> list[str]:
            return [frame async for frame in iterator]

        consumer = asyncio.create_task(consume())
        await asyncio.wait_for(entered.wait(), timeout=5)
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consumer
        gate.set()
        await asyncio.gather(*agent_api._detached_refund_tasks)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    assert finished == [True]
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "user_stopped_before_model"
    assert log["refund_scheduled"] is True
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is True
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome == {
        "reason": "user_stopped",
        "charged": False,
        "saved_output": False,
        "removed_files": ["第1章 最后一页"],
    }


@pytest.mark.integration
@pytest.mark.parametrize("receipt_ready", [True, False])
async def test_stop_done_uses_confirmed_save_count_or_omits_pending_count(client, db_session, receipt_ready):
    from models import ChatMessage, File
    from utils.text_metrics import count_words

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, filled, _older = _seed_round(db_session, project, user)
    body = "雨还在下。旧书店的门没有锁。铜钥匙还握在她手里。"
    filled.content = body
    db_session.add(filled)
    db_session.commit()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        yield _sse("file_created", {"file_id": filled.id, "title": filled.title})
        yield _sse("file_content", {"file_id": filled.id, "chunk": body[:-12]})
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id if receipt_ready else None, {filled.id: count_words(body)})),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(4):
            await iterator.__anext__()
        await agent_api.stop_stream(body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]), current_user=user, _rate_limit=0)
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)
    done = _frame_data(rest, "done")
    assert done["file_mutated"] is True
    expected = [{"id": filled.id, "title": filled.title, "words": count_words(db_session.get(File, filled.id).content)}]
    if not receipt_ready:
        expected[0].pop("words")
    assert done["written_files"] == expected
    if receipt_ready:
        db_session.expire_all()
        outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
        assert outcome["written_files"] == expected


@pytest.mark.integration
@pytest.mark.parametrize("mode", ["refund", "save_later", "save_fails", "disconnect"])
async def test_deadline_terminal_precedes_edge_even_when_cleanup_is_pending(client, db_session, monkeypatch, mode):
    """Controlled cleanup crosses the simulated edge; terminal must already be delivered."""
    from agent.core import steering
    from models import File

    _token, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.03)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.01)
    monkeypatch.setattr(steering, "_redis_available", AsyncMock(return_value=False))
    gate = asyncio.Event()
    cleanup_entered = asyncio.Event()
    terminal = asyncio.Event()
    refund_finished = asyncio.Event()
    chat_id = f"deadline-{uuid4()}"
    lease_id = "run-before-edge"
    placeholder = File(project_id=project.id, user_id=user.id, title="自造第五章", content="", file_type="draft")
    db_session.add(placeholder)
    db_session.commit()
    has_body = mode in {"save_later", "save_fails"}

    async def frames():
        await steering.create_steering_queue_async(chat_id, user.id, run_id=lease_id)
        try:
            yield _sse("session_started", {"session_id": chat_id})
            if has_body:
                yield _sse("file_created", {"file_id": placeholder.id, "title": placeholder.title})
                yield _sse("file_content", {"file_id": placeholder.id, "chunk": _PROSE})
            await asyncio.Event().wait()
        finally:
            cleanup_entered.set()
            await gate.wait()
            if mode == "save_later":
                placeholder.content = _PROSE
                db_session.add(placeholder)
                db_session.commit()
            await steering.cleanup_steering_queue_async(chat_id, run_id=lease_id)

    captured = []
    async def consume(response):
        async for frame in response.body_iterator:
            captured.append(frame)
            if _frame_data(frame, "error") or _frame_data(frame, "done"):
                terminal.set()

    async def refund(*_args, **_kwargs):
        refund_finished.set()
        return True

    logs = []
    original_log = agent_api.log_with_context
    def capture_log(logger, level, message, **fields):
        if message == "Agent stream billing evaluated":
            logs.append(fields)
        return original_log(logger, level, message, **fields)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, message_id=None, provider_attempted=has_body),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent._refund_quota_independent", new=AsyncMock(side_effect=refund)) as refund_call,
        patch("api.agent.log_with_context", new=capture_log),
    ):
        response = await _stream(db_session, user, project, None)
        consumer = asyncio.create_task(consume(response))
        try:
            # A simulated absolute edge is reached while application cleanup is still held.
            await asyncio.wait_for(terminal.wait(), timeout=0.3)
            await cleanup_entered.wait()
            assert not gate.is_set()
            assert not consumer.done()
            assert await steering.has_active_runs_async(chat_id)
            with pytest.raises(steering.SteeringSessionBusyError):
                await steering.create_steering_queue_async(chat_id, user.id, run_id="next")
            refund_call.assert_not_called()
            assert db_session.get(File, placeholder.id).content == ""
            first = "".join(captured)
            assert _frame_data(first, "quota_refunded") is None
            if has_body:
                # 已经写进文件：暂停卡加 done 同样赶在收尾之前；残稿补存还没落定，不声称已保存。
                assert _frame_data(first, "error") is None
                assert _frame_data(first, "iteration_exhausted")["limit"] == "wall_clock"
                done = _frame_data(first, "done")
                assert done["delivery_incomplete"] is True
                assert done["saved_output"] is False
                assert "written_files" not in done and "unwritten_files" not in done
            else:
                assert _frame_data(first, "error")["code"] == "ERR_AGENT_RUN_TIMEOUT"
                assert _frame_data(first, "done") is None
                assert "saved_output" not in first
            if mode == "disconnect":
                consumer.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await consumer
                await asyncio.sleep(0)
                refund_call.assert_not_called()
                assert await steering.has_active_runs_async(chat_id)
        finally:
            gate.set()
            if not consumer.done():
                await asyncio.wait_for(consumer, timeout=1)
            if mode == "disconnect":
                await asyncio.wait_for(refund_finished.wait(), timeout=1)
            assert not await steering.has_active_runs_async(chat_id)
            await steering.cleanup_steering_queue_async(chat_id, run_id=lease_id)

        text = "".join(captured)
        terminals = text.count("event: error") + text.count("event: done")
        assert terminals == 1
        assert ("event: done" in text) is has_body
        if has_body:
            refund_call.assert_not_called()
            assert db_session.get(File, placeholder.id).content == (_PROSE if mode == "save_later" else "")
        elif mode != "disconnect":
            refund_call.assert_awaited_once()
            assert text.index("event: error") < text.index("event: quota_refunded")
        assert logs[-1]["deadline_exceeded"] is True
        assert logs[-1]["billing_reason"] == "run_deadline_exceeded"


@pytest.mark.integration
@pytest.mark.parametrize("disconnect", [False, True])
async def test_timeout_terminal_precedes_slow_refund_and_keeps_its_final_result(client, db_session, monkeypatch, disconnect):
    _token, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.03)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.01)
    gate, terminal, started, finished = (asyncio.Event() for _ in range(4))
    captured, logs = [], []

    async def frames():
        yield _sse("session_started", {"session_id": "slow-refund"})
        await asyncio.Event().wait()

    async def refund(*_args, **_kwargs):
        started.set()
        await gate.wait()
        finished.set()
        return True

    original_log = agent_api.log_with_context
    def capture_log(logger, level, message, **fields):
        if message == "Agent stream billing evaluated":
            logs.append(fields)
        return original_log(logger, level, message, **fields)

    async def consume(response):
        async for frame in response.body_iterator:
            captured.append(frame)
            if _frame_data(frame, "error"):
                terminal.set()

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent._refund_quota_independent", new=AsyncMock(side_effect=refund)) as refund_call,
        patch("api.agent.log_with_context", new=capture_log),
    ):
        response = await _stream(db_session, user, project, None)
        consumer = asyncio.create_task(consume(response))
        try:
            await asyncio.wait_for(terminal.wait(), 0.3)
            await started.wait()
            assert _frame_data("".join(captured), "quota_refunded") is None
            assert not finished.is_set()
            if disconnect:
                consumer.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await consumer
        finally:
            gate.set()
            if not consumer.done():
                await asyncio.wait_for(consumer, 1)
            await asyncio.wait_for(finished.wait(), 1)
        refund_call.assert_awaited_once()
        assert "".join(captured).count("event: error") == 1
        if not disconnect:
            assert _frame_data("".join(captured), "quota_refunded")["refunded"] is True
        assert logs[-1]["billing_reason"] == "run_deadline_exceeded"
        assert logs[-1]["client_disconnected"] is disconnect


@pytest.mark.integration
@pytest.mark.parametrize("terminal_kind", ["done", "error", "workflow_complete", "workflow_stopped"])
@pytest.mark.parametrize("backlog", [0, 32])
async def test_queued_terminal_cannot_suppress_delivered_deadline_terminal(client, db_session, monkeypatch, terminal_kind, backlog):
    """Produced/queued is not delivered, including a terminal blocked by a full queue."""
    _token, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.02)
    gate, terminal_generated, cleanup_entered = (asyncio.Event() for _ in range(3))
    payload = {"code": "ORIGINAL_ERROR", "error": "synthetic error"} if terminal_kind == "error" else {}
    if terminal_kind == "workflow_stopped":
        payload = {"reason": "synthetic_terminal_stop"}

    async def frames():
        try:
            yield _sse("session_started", {"session_id": "queued-terminal"})
            for _ in range(backlog):
                yield _sse("thinking", {"text": "pending"})
            terminal_generated.set()
            yield _sse(terminal_kind, payload)
            await asyncio.Event().wait()
        finally:
            cleanup_entered.set()
            await gate.wait()

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent._refund_quota_independent", new=AsyncMock(return_value=True)) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        delivered = [await anext(iterator)]
        await asyncio.wait_for(terminal_generated.wait(), 0.2)
        # Simulate consumer backpressure crossing the application deadline.
        await asyncio.sleep(0.03)
        next_frame = asyncio.create_task(anext(iterator))
        try:
            frame = await asyncio.wait_for(asyncio.shield(next_frame), 0.2)
            delivered.append(frame)
            assert _frame_data(frame, "error")["code"] == "ERR_AGENT_RUN_TIMEOUT"
            await cleanup_entered.wait()
            refund.assert_not_called()
            assert not gate.is_set()
        finally:
            gate.set()
            if not next_frame.done():
                await asyncio.gather(next_frame, return_exceptions=True)
            delivered.extend([frame async for frame in iterator])
        text = "".join(delivered)
        assert text.count("event: error") == 1
        assert _frame_data(text, "done") is None
        assert _frame_data(text, "workflow_complete") is None
        assert _frame_data(text, "workflow_stopped") is None
        refund.assert_awaited_once()


@pytest.mark.integration
@pytest.mark.parametrize("terminal_kind", ["done", "error"])
async def test_delivered_terminal_is_not_duplicated_after_consumer_deadline(client, db_session, monkeypatch, terminal_kind):
    _token, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.02)
    gate = asyncio.Event()
    async def frames():
        try:
            yield _sse("session_started", {"session_id": "delivered-terminal"})
            yield _sse(terminal_kind, {"code": "ORIGINAL_ERROR"} if terminal_kind == "error" else {})
            await asyncio.Event().wait()
        finally:
            await gate.wait()
    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent._refund_quota_independent", new=AsyncMock(return_value=True)),
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        delivered = [await anext(iterator), await anext(iterator)]
        await asyncio.sleep(0.03)
        gate.set()
        delivered.extend([frame async for frame in iterator])
        text = "".join(delivered)
        assert text.count(f"event: {terminal_kind}") == 1
        assert "ERR_AGENT_RUN_TIMEOUT" not in text


@pytest.mark.integration
@pytest.mark.parametrize("terminal", ["error", "done"])
async def test_partial_delivery_is_identical_live_and_after_history_reload(client, db_session, terminal):
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, empty, filled, _older = _seed_round(db_session, project, user)
    filled.content = "雨还在下。"
    db_session.add(filled)
    db_session.commit()

    async def frames():
        yield _sse("tool_result", {"tool_name": "create_file", "status": "success",
                                  "data": {"id": filled.id, "title": filled.title, "content": filled.content, "file_type": "draft"}})
        yield _create_file_result(empty)
        yield _sse(terminal, {"assistant_message_id": message_id} if terminal == "done" else
                   {"message": "Upstream timed out", "code": "ERR_AGENT_UPSTREAM_TIMEOUT", "retryable": True})

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])
        if agent_api._round_outcome_tasks:
            await asyncio.gather(*agent_api._round_outcome_tasks)
    error = _frame_data(text, terminal)
    assert error["written_files"][0]["id"] == filled.id
    assert error["unwritten_files"] == [{"id": empty.id, "title": empty.title}]
    if terminal == "error":
        assert error["code"] == "ERR_AGENT_UPSTREAM_TIMEOUT"
        assert error["retryable"] is True
        assert _frame_data(text, "done") is None
    db_session.expire_all()
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome["reason"] == ("error" if terminal == "error" else "incomplete")
    assert outcome["written_files"] == error["written_files"]
    assert outcome["unwritten_files"] == error["unwritten_files"]
    assert outcome["saved_output"] is True
    assert outcome["charged"] is True
    if terminal == "done":
        assert error["delivery_incomplete"] is True
        assert error["saved_output"] is True


@pytest.mark.integration
@pytest.mark.parametrize(
    ("error_data", "terminal_model_failure", "charged"),
    [
        (
            {"message": "x", "code": "ERR_AGENT_UPSTREAM_UNAVAILABLE", "retryable": True, "refundable": True},
            True,
            False,
        ),
        (
            {"message": "x", "code": "ERR_AGENT_TOOL_FAILURE_LIMIT", "retryable": False, "refundable": False},
            False,
            True,
        ),
    ],
    ids=["refunded_model_error", "charged_tool_failure_circuit"],
)
async def test_error_without_writes_still_records_the_round_end_after_reload(
    client, db_session, error_data, terminal_model_failure, charged
):
    """出错收尾、本轮没写任何文件：error 帧回执为空，仍要把「已中断」终态写回助手消息，
    刷新后作者看到同一行收尾说明（计费照旧：模型错误退还，工具连续失败计入）。"""
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, _filled, _older = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("thinking_content", {"content": "先看看第四章。"})
        yield _sse("error", error_data)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(
                frames, message_id, provider_attempted=True, terminal_model_failure=terminal_model_failure
            ),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])
        if agent_api._round_outcome_tasks:
            await asyncio.gather(*agent_api._round_outcome_tasks)

    error = _frame_data(text, "error")
    assert error["code"] == error_data["code"]
    assert "written_files" not in error and "unwritten_files" not in error
    assert refund.called is not charged
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_reason"] == "error"
    assert metadata["stop_outcome"] == {"reason": "error", "charged": charged, "saved_output": False}


@pytest.mark.integration
async def test_rolled_back_empty_file_still_records_incomplete_without_a_delivery_list(client, db_session):
    done, metadata, _file = await _run_completed_round(
        client,
        db_session,
        lambda _file: [
            _sse("tool_result", {
                "tool_name": "create_file", "status": "success",
                "data": {"id": "temporary", "title": "未写成的章节", "content": "", "file_type": "draft"},
            }),
            _sse("iteration_exhausted", {
                "layer": "empty_file_correction",
                "rolled_back_files": [{"id": "temporary", "title": "未写成的章节"}],
            }),
        ],
    )

    assert done["delivery_incomplete"] is True
    assert done["saved_output"] is False
    assert "written_files" not in done
    assert "unwritten_files" not in done
    assert metadata["stop_outcome"]["reason"] == "incomplete"
    assert metadata["stop_outcome"]["saved_output"] is False
    assert "written_files" not in metadata["stop_outcome"]
    assert "unwritten_files" not in metadata["stop_outcome"]


@pytest.mark.integration
async def test_edit_plus_rolled_back_placeholder_is_incomplete_with_saved_output(client, db_session):
    done, metadata, file = await _run_completed_round(
        client,
        db_session,
        lambda file: [
            _edit_result(file, mutation_applied=True, edits_applied=1),
            _sse("tool_result", {
                "tool_name": "create_file", "status": "success",
                "data": {"id": "temporary", "title": "未写成的章节", "content": "", "file_type": "draft"},
            }),
            _sse("iteration_exhausted", {
                "layer": "empty_file_correction",
                "rolled_back_files": [{"id": "temporary", "title": "未写成的章节"}],
            }),
        ],
    )

    assert done["delivery_incomplete"] is True
    assert done["saved_output"] is True
    assert done["written_files"] == [{"id": file.id, "title": file.title}]
    assert metadata["stop_outcome"]["reason"] == "incomplete"
    assert metadata["stop_outcome"]["saved_output"] is True
    assert metadata["stop_outcome"]["written_files"] == done["written_files"]


@pytest.mark.integration
@pytest.mark.parametrize("layer", ["tool_call", "collaboration"])
async def test_edit_then_terminal_iteration_exhaustion_is_incomplete_with_saved_output(
    client, db_session, layer
):
    done, metadata, file = await _run_completed_round(
        client,
        db_session,
        lambda file: [
            _edit_result(file, mutation_applied=True, edits_applied=1),
            _sse("iteration_exhausted", {
                "layer": layer,
                "limit": "wall_clock",
                "iterations_used": 12,
                "max_iterations": 60,
                "reason": "run reached its wall-clock wrap-up boundary",
            }),
        ],
        stop_reason="run_deadline_exceeded",
    )

    assert done["delivery_incomplete"] is True
    assert done["saved_output"] is True
    assert done["written_files"] == [{"id": file.id, "title": file.title}]
    assert metadata["stop_reason"] == "run_deadline_exceeded"
    assert metadata["stop_outcome"]["reason"] == "incomplete"
    assert metadata["stop_outcome"]["saved_output"] is True
    assert metadata["stop_outcome"]["written_files"] == done["written_files"]


@pytest.mark.integration
async def test_unlistable_write_plus_rollback_keeps_saved_output_live_and_in_history(client, db_session):
    done, metadata, _file = await _run_completed_round(
        client,
        db_session,
        lambda _file: [
            _sse("tool_result", {
                "tool_name": "delete_file",
                "status": "success",
                "data": True,
            }),
            _sse("tool_result", {
                "tool_name": "create_file", "status": "success",
                "data": {"id": "temporary", "title": "未写成的章节", "content": "", "file_type": "draft"},
            }),
            _sse("iteration_exhausted", {
                "layer": "empty_file_correction",
                "rolled_back_files": [{"id": "temporary", "title": "未写成的章节"}],
            }),
        ],
    )

    assert done["delivery_incomplete"] is True
    assert done["saved_output"] is True
    assert "written_files" not in done
    assert "unwritten_files" not in done
    assert metadata["stop_outcome"]["reason"] == "incomplete"
    assert metadata["stop_outcome"]["saved_output"] is True
    assert "written_files" not in metadata["stop_outcome"]


async def _run_completed_round(
    client, db_session, frames_for_round, *, stop_reason="end_turn"
):
    """A normally completed round (#267): the done frame and the persisted outcome."""
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _empty, filled, _older = _seed_round(db_session, project, user)
    assistant = db_session.get(ChatMessage, message_id)
    assistant.message_metadata = json.dumps({"stop_reason": stop_reason})
    db_session.add(assistant)
    db_session.commit()

    async def frames():
        for frame in frames_for_round(filled):
            yield frame
        yield _sse("text", {"text": "已更新全部内容。"})
        yield _sse("done", {"assistant_message_id": message_id})

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])
        if agent_api._round_outcome_tasks:
            await asyncio.gather(*agent_api._round_outcome_tasks)
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    return _frame_data(text, "done"), metadata, filled


def _edit_result(file, **data):
    return _sse("tool_result", {"tool_name": "edit_file", "status": "success",
                                "data": {"id": file.id, "title": file.title, **data}})


@pytest.mark.integration
@pytest.mark.parametrize("result", [
    {"mutation_applied": False, "edits_applied": 0},  # no_change
    {"mutation_applied": False, "edits_applied": 0, "all_failed": True},
])
async def test_edit_that_changed_nothing_is_not_a_write_receipt(client, db_session, result):
    done, metadata, _file = await _run_completed_round(
        client, db_session, lambda file: [_edit_result(file, **result)],
    )

    assert "written_files" not in done
    assert "stop_outcome" not in metadata


@pytest.mark.integration
async def test_partial_edit_is_listed_as_partial_not_as_a_complete_write(client, db_session):
    done, metadata, file = await _run_completed_round(
        client, db_session,
        lambda file: [_edit_result(file, mutation_applied=True, edits_applied=1, partial_success=True,
                                   failed_edits=[{"index": 1, "error": "anchor not found"}])],
    )

    assert done["written_files"] == [{"id": file.id, "title": file.title, "partial": True}]
    assert metadata["stop_outcome"]["reason"] == "completed"
    assert metadata["stop_outcome"]["written_files"] == done["written_files"]


@pytest.mark.integration
async def test_unexecuted_tool_text_marks_the_round_incomplete_without_changing_billing(client, db_session):
    """回复里写成文字、没有执行的工具调用：done 与落库都是未完成，仍按原规则计入（不退还）。"""
    done, metadata, _file = await _run_completed_round(
        client, db_session,
        lambda _file: [_sse("iteration_exhausted", {
            "layer": "unexecuted_tool_text", "iterations_used": 1, "max_iterations": 12,
            "reason": "回复里有一步操作只写成了文字，没有实际执行。", "last_agent": None,
        })],
    )

    assert done["delivery_incomplete"] is True
    assert done["unexecuted_tool_text"] is True
    assert metadata["stop_reason"] == "end_turn"
    assert metadata["stop_outcome"]["reason"] == "incomplete"
    assert metadata["stop_outcome"]["charged"] is True
    assert metadata["stop_outcome"]["unexecuted_tool_text"] is True


@pytest.mark.integration
@pytest.mark.parametrize(
    ("output_frames", "refunded"),
    [
        ([], True),
        ([_sse("content", {"text": _PROSE})], False),
    ],
)
async def test_server_drain_ends_a_running_stream_with_a_restart_terminal(
    client: AsyncClient, db_session, monkeypatch, output_frames, refunded
):
    """发布交接：旧进程收到 SIGTERM 后，仍在运行的一轮在关机宽限内以「服务正在更新」收尾并照超时规则结算。"""
    from agent.core import server_drain

    _token, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(server_drain, "_draining_since", None)
    monkeypatch.setattr(agent_api, "AGENT_DRAIN_STOP_AFTER_S", 0.05)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)
    cancelled = asyncio.Event()

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        for frame in output_frames:
            yield frame
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        yield _sse("done", {})

    body = agent_api.AgentRequest(project_id=str(project.id), message="写第五章")
    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, provider_attempted=not refunded),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
        patch("api.agent.log_with_context") as log_spy,
    ):
        response = await agent_api.stream_request(
            _SYNTHETIC_REQUEST,
            body=body,
            session=db_session,
            current_user=user,
            accept_language=None,
            _rate_limit=0,
        )
        iterator = response.body_iterator
        received = [await iterator.__anext__() for _ in range(1 + len(output_frames))]
        server_drain.begin_drain()
        received.extend([frame async for frame in iterator])

    text = "".join(received)
    assert "ERR_AGENT_SERVER_RESTARTING" in text
    assert "ERR_AGENT_RUN_TIMEOUT" not in text
    assert cancelled.is_set()
    assert refund.called is refunded
    log = _billing_log(log_spy)
    assert log["billing_reason"] == "server_restarting"
    assert log["deadline_exceeded"] is True


@pytest.mark.integration
@pytest.mark.parametrize("drain", [True, False])
async def test_deadline_hands_the_resumable_stop_reason_to_the_cancelled_run(
    client: AsyncClient, db_session, monkeypatch, drain
):
    """时限截停（含发布交接把时限提前到几分钟）：取消送达生成器之前，路由层已经把
    run_deadline_exceeded 交给 process_stream，残稿补存据此落库，「继续」可以结构化恢复。"""
    from agent.core import server_drain

    _token, project, user = await _login_with_project(client, db_session)
    monkeypatch.setattr(server_drain, "_draining_since", None)
    monkeypatch.setattr(agent_api, "AGENT_DRAIN_STOP_AFTER_S", 0.05)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)
    if not drain:
        monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.2)
    seen_at_cancel: list[object] = []

    class _RecordingService(_FakeService):
        async def process_stream(self, *, run_outcome=None, **_kwargs):
            try:
                yield _sse("session_started", {"session_id": "s1"})
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                seen_at_cancel.append(getattr(run_outcome, "deadline_stop_reason", None))
                raise
            finally:
                if run_outcome is not None:
                    run_outcome.resolve_message_id(None)

    body = agent_api.AgentRequest(project_id=str(project.id), message="写第五章")
    with (
        patch("api.agent.get_agent_service", return_value=_RecordingService(None)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True),
    ):
        response = await agent_api.stream_request(
            _SYNTHETIC_REQUEST,
            body=body, session=db_session, current_user=user, accept_language=None, _rate_limit=0
        )
        iterator = response.body_iterator
        received = [await iterator.__anext__()]
        if drain:
            server_drain.begin_drain()
        received.extend([frame async for frame in iterator])

    text = "".join(received)
    assert ("ERR_AGENT_SERVER_RESTARTING" if drain else "ERR_AGENT_RUN_TIMEOUT") in text
    assert seen_at_cancel == ["run_deadline_exceeded"]


@pytest.mark.integration
@pytest.mark.parametrize("with_body", [True, False])
async def test_deadline_round_records_an_interrupted_outcome_after_capture_settles(
    client, db_session, monkeypatch, with_body
):
    """时限截停的一轮（含审稿后返修被打断）：残稿补存落定后记 stop_outcome，刷新后不像正常结束。

    已经写进文件时不发通用错误卡：发与图层收尾同一张时限暂停卡（继续完成按钮、last_agent）和 done，
    残稿补存落定后 stop_outcome 列出已保存的文件，历史里同样留下暂停卡；什么都没写成时保持超时错误卡。
    stop_reason 保留 run_deadline_exceeded，「继续」照常可恢复；字数只认保存回执；计费判定不变。
    """
    from models import ChatMessage
    from utils.text_metrics import count_words

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, filled, _older = _seed_round(db_session, project, user)
    assistant = db_session.get(ChatMessage, message_id)
    assistant.message_metadata = json.dumps({
        "stop_reason": "run_deadline_exceeded",
        "display_events": [{"type": "content", "content": "写到一半"}],
    })
    db_session.add(assistant)
    db_session.commit()
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.2)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        if with_body:
            yield _sse("file_created", {"file_id": filled.id, "title": filled.title})
            yield _sse("file_content", {"file_id": filled.id, "chunk": _PROSE})
        await asyncio.sleep(30)

    receipts = {filled.id: count_words(_PROSE)} if with_body else {}
    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(
                frames,
                message_id,
                receipts,
                runs_started=2,
                provider_attempted=with_body,
            ),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
        patch("api.agent.log_with_context", wraps=agent_api.log_with_context) as log_spy,
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_reason"] == "run_deadline_exceeded"
    outcome = metadata["stop_outcome"]
    assert outcome["charged"] is with_body
    assert refund.called is not with_body
    # 计费判定不因暂停卡改变：仍按墙钟超时结算。
    assert _billing_log(log_spy)["billing_reason"] == "run_deadline_exceeded"
    if with_body:
        assert "ERR_AGENT_RUN_TIMEOUT" not in text
        assert _frame_data(text, "error") is None
        card = _frame_data(text, "iteration_exhausted")
        assert card["limit"] == "wall_clock"
        assert card["layer"] == "collaboration"
        assert card["iterations_used"] == 2
        assert card.get("last_agent") is None
        # 这一轮是在工作中被硬时限打断的：没有写完的收尾回复，实时与刷新后一致。
        assert card["closing_reply"] is False
        assert metadata["status_cards"][-1]["closingReply"] is False
        assert metadata["display_events"][-1]["data"]["closing_reply"] is False
        done = _frame_data(text, "done")
        assert done["delivery_incomplete"] is True
        # done 在收尾之前发出：流式正文的保存回执还没到，不在这里声称已保存，也不说成未保存。
        assert done["saved_output"] is False
        assert "written_files" not in done and "unwritten_files" not in done
        assert text.index("event: iteration_exhausted") < text.index("event: done")
        assert outcome["reason"] == "incomplete"
        assert outcome["written_files"] == [
            {"id": filled.id, "title": filled.title, "words": count_words(_PROSE)}
        ]
        # 刷新后同一张暂停卡：有展示时间线时追加在末尾，单循环下 lastAgent 为 None、轮数按真实启动次数记。
        assert metadata["display_events"][-1]["type"] == "iteration_exhausted"
        assert metadata["display_events"][-1]["data"]["limit"] == "wall_clock"
        assert metadata["display_events"][-1]["data"]["iterations_used"] == 2
        assert metadata["display_events"][-1]["data"].get("last_agent") is None
        assert metadata["status_cards"][-1]["type"] == "iteration_exhausted"
        assert metadata["status_cards"][-1]["iterationsUsed"] == 2
        assert metadata["status_cards"][-1].get("lastAgent") is None
        assert metadata["status_cards"][-1]["limit"] == "wall_clock"
    else:
        assert "ERR_AGENT_RUN_TIMEOUT" in text
        assert _frame_data(text, "iteration_exhausted") is None
        assert _frame_data(text, "done") is None
        assert outcome["reason"] == "error"
        assert "written_files" not in outcome
        assert "status_cards" not in metadata
        assert [event["type"] for event in metadata["display_events"]] == ["content"]


@pytest.mark.integration
@pytest.mark.parametrize("card_already_streamed", [False, True])
async def test_deadline_pause_follows_the_interface_language_and_never_doubles_the_card(
    client, db_session, monkeypatch, card_already_streamed
):
    """墙钟硬超时的暂停卡：reason 跟随界面语言（它会回放进下一轮模型历史）；
    循环收尾的暂停卡已经流出、done 之前撞上硬超时时，只补 done，不发第二张卡，历史里也不追加。"""
    from models import ChatMessage
    from utils.text_metrics import count_words

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, filled, _older = _seed_round(db_session, project, user)
    assistant = db_session.get(ChatMessage, message_id)
    loop_card = {
        "layer": "collaboration", "iterations_used": 2, "max_iterations": 12,
        "reason": "This round is almost out of time.", "last_agent": None, "limit": "wall_clock",
    }
    saved_cards = (
        [{"type": "iteration_exhausted", "layer": "collaboration", "limit": "wall_clock", "lastAgent": None}]
        if card_already_streamed else []
    )
    assistant.message_metadata = json.dumps({
        "stop_reason": "run_deadline_exceeded",
        "display_events": [{"type": "content", "content": "Half written"}],
        **({"status_cards": saved_cards} if saved_cards else {}),
    })
    db_session.add(assistant)
    db_session.commit()
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.2)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("file_created", {"file_id": filled.id, "title": filled.title})
        yield _sse("file_content", {"file_id": filled.id, "chunk": _PROSE})
        if card_already_streamed:
            yield _sse("iteration_exhausted", loop_card)
        await asyncio.sleep(30)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, message_id, {filled.id: count_words(_PROSE)}),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True),
    ):
        response = await _stream(db_session, user, project, None, accept_language="en-US,en;q=0.9")
        text = "".join([frame async for frame in response.body_iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    assert _frame_data(text, "error") is None
    assert text.count("event: iteration_exhausted") == 1
    assert text.count("event: done") == 1
    assert _frame_data(text, "done")["delivery_incomplete"] is True
    card = _frame_data(text, "iteration_exhausted")
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_outcome"]["reason"] == "incomplete"
    pause_cards = [c for c in metadata.get("status_cards", []) if c.get("type") == "iteration_exhausted"]
    assert len(pause_cards) == 1
    assert [e["type"] for e in metadata["display_events"]].count("iteration_exhausted") == (
        0 if card_already_streamed else 1
    )
    if card_already_streamed:
        assert card == loop_card
    else:
        assert card["iterations_used"] == 1
        assert card.get("last_agent") is None
        assert card["reason"] == agent_api.DEADLINE_PAUSE_REASON_EN
        assert not any("\u4e00" <= ch <= "\u9fff" for ch in card["reason"])
        assert pause_cards[0]["iterationsUsed"] == 1
        assert pause_cards[0].get("lastAgent") is None
        assert pause_cards[0]["reason"] == agent_api.DEADLINE_PAUSE_REASON_EN


@pytest.mark.integration
async def test_disconnect_during_deadline_pause_cleanup_keeps_the_resumable_pause(
    client, db_session, monkeypatch
):
    """暂停卡和 done 已经送到、收尾还在进行时前端断开（例如点了「继续完成」中止旧连接）：
    这一轮仍按时限暂停记账，不记成断线；补存的 stop_reason 保留可继续的 run_deadline_exceeded，
    历史里留下暂停卡，结算原因仍是墙钟超时。"""
    from models import ChatMessage
    from utils.text_metrics import count_words

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, filled, _older = _seed_round(db_session, project, user)
    assistant = db_session.get(ChatMessage, message_id)
    assistant.message_metadata = json.dumps({
        "stop_reason": "", "display_events": [{"type": "content", "content": "写到一半"}],
    })
    db_session.add(assistant)
    db_session.commit()
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.2)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)
    gate = asyncio.Event()
    settled = asyncio.Event()

    class _CleanupHeldService:
        async def process_stream(self, *, run_outcome=None, **_kwargs):
            if run_outcome is not None:
                run_outcome.provider_attempted = True
            try:
                yield _sse("session_started", {"session_id": "s1"})
                yield _sse("file_created", {"file_id": filled.id, "title": filled.title})
                yield _sse("file_content", {"file_id": filled.id, "chunk": _PROSE})
                await asyncio.sleep(30)
            finally:
                # 收尾越过前端断开：像真实服务一样按 stop_kind 优先、否则时限原因补存部分历史。
                await gate.wait()
                stop_reason = run_outcome.stop_kind or run_outcome.deadline_stop_reason
                message = db_session.get(ChatMessage, message_id)
                metadata = json.loads(message.message_metadata)
                metadata["stop_reason"] = stop_reason
                message.message_metadata = json.dumps(metadata, ensure_ascii=False)
                db_session.add(message)
                db_session.commit()
                run_outcome.saved_file_word_counts = {filled.id: count_words(_PROSE)}
                run_outcome.resolve_message_id(message_id)

    billing_logs = []
    original_log = agent_api.log_with_context

    def capture_log(logger, level, message, **fields):
        if message in {"Agent stream billing evaluated", "Agent deadline billing settled after disconnect"}:
            billing_logs.append((message, fields))
            if message == "Agent deadline billing settled after disconnect":
                settled.set()
        return original_log(logger, level, message, **fields)

    captured = []
    got_done = asyncio.Event()

    async def consume(response):
        async for frame in response.body_iterator:
            captured.append(frame)
            if frame.startswith("event: done"):
                got_done.set()

    with (
        patch("api.agent.get_agent_service", return_value=_CleanupHeldService()),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
        patch("api.agent.log_with_context", new=capture_log),
    ):
        response = await _stream(db_session, user, project, None)
        consumer = asyncio.create_task(consume(response))
        try:
            await asyncio.wait_for(got_done.wait(), timeout=2)
            consumer.cancel()
            with pytest.raises(asyncio.CancelledError):
                await consumer
            await asyncio.sleep(0.05)
        finally:
            gate.set()
        await asyncio.wait_for(settled.wait(), timeout=2)
        for _ in range(20):
            if agent_api._round_outcome_tasks:
                break
            await asyncio.sleep(0.01)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    assert _frame_data("".join(captured), "iteration_exhausted")["limit"] == "wall_clock"
    refund.assert_not_called()
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_reason"] == "run_deadline_exceeded"
    assert metadata["stop_outcome"]["reason"] == "incomplete"
    assert metadata["stop_outcome"]["charged"] is True
    assert metadata["stop_outcome"]["written_files"] == [
        {"id": filled.id, "title": filled.title, "words": count_words(_PROSE)}
    ]
    pause_cards = [c for c in metadata.get("status_cards", []) if c.get("type") == "iteration_exhausted"]
    assert len(pause_cards) == 1
    assert pause_cards[0]["limit"] == "wall_clock"
    assert pause_cards[0]["iterationsUsed"] == 1
    assert pause_cards[0].get("lastAgent") is None
    assert all(fields["billing_reason"] == "run_deadline_exceeded" for _, fields in billing_logs)


@pytest.mark.integration
async def test_server_drain_deadline_keeps_the_restarting_error_even_after_writes(
    client, db_session, monkeypatch
):
    """发布交接提前的时限仍是「服务重启」错误卡：暂停卡只用于墙钟时限。"""
    from models import ChatMessage
    from utils.text_metrics import count_words

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, filled, _older = _seed_round(db_session, project, user)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)
    monkeypatch.setattr(agent_api, "AGENT_DRAIN_STOP_AFTER_S", 0.2)
    monkeypatch.setattr(agent_api, "is_draining", lambda: True)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("agent_selected", {"agent_type": "writer"})
        yield _sse("file_created", {"file_id": filled.id, "title": filled.title})
        yield _sse("file_content", {"file_id": filled.id, "chunk": _PROSE})
        await asyncio.sleep(30)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, message_id, {filled.id: count_words(_PROSE)}),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True),
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    assert "ERR_AGENT_SERVER_RESTARTING" in text
    assert _frame_data(text, "iteration_exhausted") is None
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_outcome"]["reason"] == "error"


@pytest.mark.integration
async def test_author_requested_empty_chapter_completes_without_an_incomplete_stamp(client, db_session):
    """作者只要建「第10章」标题（empty_by_request）：正常 done 不带「未确认保存」，历史也不记 incomplete。"""
    done, metadata, _file = await _run_completed_round(
        client, db_session,
        lambda file: [_sse("tool_result", {"tool_name": "create_file", "status": "success", "data": {
            "id": file.id, "title": file.title, "content": "", "file_type": "draft",
            "empty_by_request": True, "updated_at": file.updated_at.isoformat(),
        }})],
    )

    assert "unwritten_files" not in done
    assert "written_files" not in done
    assert "delivery_incomplete" not in done
    assert "saved_output" not in done
    assert metadata == {"stop_reason": "end_turn"}


# ------------------------------------------------ 退还后移除空白占位：先等残稿补存落定（F-02）

_UNCLOSED_FENCE_CHAPTER = "```\n<file>" + "林夜推开门，雨声灌进来。" * 40


class _CaptureSettlingService:
    """像 AgentService 的取消路径：真实 StreamAdapter 的 ``<file>`` 捕获还在尾缓冲里（没发出
    file_content 帧），取消后在后台补存残稿，补存落定后才交回助手消息 id。"""

    def __init__(
        self,
        adapter,
        placeholder,
        text: str,
        message_id: str | None,
        *,
        provider_attempted: bool = False,
    ):
        self._adapter = adapter
        self._placeholder = placeholder
        self._text = text
        self._message_id = message_id
        self._provider_attempted = provider_attempted
        self.settle_tasks: list[asyncio.Task] = []

    async def process_stream(self, *, run_outcome=None, **_kwargs):
        if run_outcome is not None and self._provider_attempted:
            run_outcome.provider_attempted = True
        try:
            yield _sse("session_started", {"session_id": "s1"})
            yield _create_file_result(self._placeholder)
            async for frame in self._adapter._handle_text_content(self._text):
                yield _sse(getattr(frame.type, "value", frame.type), frame.data)
            await asyncio.sleep(30)
        finally:
            async def settle() -> None:
                try:
                    run_outcome.saved_file_word_counts.update(await self._adapter.settle_aborted_capture())
                finally:
                    run_outcome.resolve_message_id(self._message_id)

            self.settle_tasks.append(asyncio.get_running_loop().create_task(settle()))


def _gated_capture_adapter(project, user, placeholder, gate: asyncio.Event, *, request_context=None):
    """真实 StreamAdapter；残稿补存（abort-save）在 gate 打开前一直挂着。"""
    from agent.stream_adapter import StreamAdapter, StreamAdapterConfig

    adapter = StreamAdapter(
        StreamAdapterConfig(
            project_id=project.id,
            user_id=user.id,
            process_file_markers=True,
            request_context=request_context,
        )
    )
    adapter.set_pending_file_write(
        placeholder.id, "draft", placeholder.title, baseline_updated_at=placeholder.updated_at.isoformat()
    )
    save = adapter._save_file_content

    async def gated_save(*args, **kwargs):
        await gate.wait()
        return await save(*args, **kwargs)

    adapter._save_file_content = gated_save
    return adapter


@pytest.fixture
def _adapter_saves_on_test_db(monkeypatch):
    """StreamAdapter 的同步保存在 SQLite 上走 database.get_session：指到测试库。"""
    import database
    from tests.conftest import TestSessionLocal

    def get_session():
        session = TestSessionLocal()
        try:
            yield session
        finally:
            session.close()

    monkeypatch.setattr(database, "get_session", get_session)
    monkeypatch.setattr(database, "is_postgres", False)


@pytest.mark.integration
@pytest.mark.usefixtures("_adapter_saves_on_test_db")
@pytest.mark.parametrize("ending", ["disconnect", "stop"])
@pytest.mark.parametrize("text", ["<file>短正文", _UNCLOSED_FENCE_CHAPTER], ids=["short_tail", "unclosed_fence"])
async def test_refunded_round_waits_for_the_capture_save_before_removing_its_placeholder(
    client, db_session, monkeypatch, ending, text
):
    """正文还在解析器尾缓冲里（≤32 字，或未闭合围栏到 EOF 才认出的整章）时作者停止 / 断线：
    没有 file_content 帧，残稿补存还在进行，空白占位不能先被移除，否则补存被已删除的文件拒绝，
    正文丢失。停止路径当场只等很短的时间，等不到保存回执就按「没有产出」退还；断线路径在后台
    等回执，补存提交了就撤回退还（按保存回执计费）。"""
    from agent.tools.tool_context import AgentRequestContext
    from models import ChatMessage, File
    from tests.conftest import TestSessionLocal

    # 停止路径当场只等很短的时间：等不到消息 id 也不能当场移除。
    monkeypatch.setattr(agent_api, "STOP_MESSAGE_ID_WAIT_S", 0.05)
    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    req_ctx = AgentRequestContext(
        session=None, user_id=user.id, project_id=project.id, session_id="s1",
        create_session_func=TestSessionLocal, author_message="写第一章", read_snapshots={},
    )
    gate = asyncio.Event()
    service = _CaptureSettlingService(
        _gated_capture_adapter(project, user, placeholder, gate, request_context=req_ctx),
        placeholder, text, message_id,
    )
    try:
        with (
            patch("api.agent.get_agent_service", return_value=service),
            patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
            patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
        ):
            response = await _stream(db_session, user, project, None)
            iterator = response.body_iterator
            for _ in range(2):
                await iterator.__anext__()
            if ending == "stop":
                await agent_api.stop_stream(
                    body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
                    current_user=user,
                    _rate_limit=0,
                )
                rest = "".join([frame async for frame in iterator])
                assert "removed_files" not in _frame_data(rest, "quota_refunded")
            else:
                await iterator.aclose()
            # 给收尾任务足够的机会（旧实现此时已经移除了占位）。
            for _ in range(20):
                await asyncio.sleep(0.01)
            gate.set()
            await asyncio.gather(*agent_api._detached_refund_tasks)
            await asyncio.gather(*service.settle_tasks)
            await asyncio.gather(*agent_api._round_outcome_tasks)
    finally:
        req_ctx.clear()

    refund.assert_called_once()
    db_session.expire_all()
    kept = db_session.get(File, placeholder.id)
    assert kept.is_deleted is False
    assert kept.content.strip()
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert "removed_files" not in outcome
    assert [item["id"] for item in outcome["written_files"]] == [placeholder.id]
    # 保存回执确认了补存：作者看到「已保存」。
    assert outcome["saved_output"] is True


@pytest.mark.integration
@pytest.mark.usefixtures("_adapter_saves_on_test_db")
async def test_stop_with_a_short_body_in_the_tail_buffer_is_charged_once_it_is_saved(client, db_session):
    """新章只写了一句（还在解析器尾缓冲里，没有 file_content 帧）就停止：已进入模型且补存提交，回执确认写入，不退还。"""
    from agent.tools.tool_context import AgentRequestContext
    from models import ChatMessage, File
    from tests.conftest import TestSessionLocal

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    req_ctx = AgentRequestContext(
        session=None, user_id=user.id, project_id=project.id, session_id="s1",
        create_session_func=TestSessionLocal, author_message="写第一章", read_snapshots={},
    )
    gate = asyncio.Event()
    gate.set()
    service = _CaptureSettlingService(
        _gated_capture_adapter(project, user, placeholder, gate, request_context=req_ctx),
        placeholder,
        "<file>　　第一段。",
        message_id,
        provider_attempted=True,
    )
    try:
        with (
            patch("api.agent.get_agent_service", return_value=service),
            patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
            patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
        ):
            response = await _stream(db_session, user, project, None)
            iterator = response.body_iterator
            for _ in range(2):
                await iterator.__anext__()
            await agent_api.stop_stream(
                body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
                current_user=user,
                _rate_limit=0,
            )
            rest = "".join([frame async for frame in iterator])
            await asyncio.gather(*service.settle_tasks)
            await asyncio.gather(*agent_api._round_outcome_tasks)
    finally:
        req_ctx.clear()

    assert _frame_data(rest, "quota_refunded") is None
    # 停止卡的 done 帧在结算之前发出：它也按保存回执说明这一轮有产出。
    assert _frame_data(rest, "done")["produced_output"] is True
    refund.assert_not_called()
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).content.strip() == "第一段。"
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome["saved_output"] is True


@pytest.mark.integration
async def test_disconnect_keeps_placeholders_when_the_capture_never_settles(client, db_session, monkeypatch):
    """残稿补存一直没落定（等消息 id 超时，结果未知）：宁可留下空章节，也不移除可能还在补存的文件。"""
    from models import File

    monkeypatch.setattr(agent_api, "ROUND_OUTCOME_MESSAGE_ID_WAIT_S", 0.05)
    _token, project, user = await _login_with_project(client, db_session)
    _message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    class _UnsettledService:
        """取消后既不补存也不交回消息 id。"""

        async def process_stream(self, *, run_outcome=None, **_kwargs):
            try:
                yield _sse("session_started", {"session_id": "s1"})
                yield _create_file_result(placeholder)
                await asyncio.sleep(30)
            finally:
                assert run_outcome is not None  # 消息 id 一直不交回

    with (
        patch("api.agent.get_agent_service", return_value=_UnsettledService()),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(2):
            await iterator.__anext__()
        await iterator.aclose()
        await asyncio.gather(*agent_api._detached_refund_tasks)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is False


@pytest.mark.integration
async def test_stop_keeps_placeholders_when_the_message_id_arrives_after_the_live_wait(
    client, db_session, monkeypatch
):
    """停止路径当场等不到消息 id（补存结果当时未知）：这一轮照常退还，但空白占位保留，
    当场的 quota_refunded 与刷新后的 stop_outcome 说的一样——都没有移除文件。不在后台悄悄删掉
    一个当场没告诉作者的文件。"""
    from models import ChatMessage, File

    monkeypatch.setattr(agent_api, "STOP_MESSAGE_ID_WAIT_S", 0.05)
    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    late: set[asyncio.Task] = set()

    class _LateIdService:
        """取消后补存要一会儿才落定，晚于停止路径当场的等待才交回消息 id。"""

        async def process_stream(self, *, run_outcome=None, **_kwargs):
            try:
                yield _sse("session_started", {"session_id": "s1"})
                yield _create_file_result(placeholder)
                await asyncio.sleep(30)
            finally:
                async def _resolve_late():
                    await asyncio.sleep(0.2)
                    run_outcome.resolve_message_id(message_id)

                late.add(asyncio.get_running_loop().create_task(_resolve_late()))

    with (
        patch("api.agent.get_agent_service", return_value=_LateIdService()),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(2):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*late)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    assert "removed_files" not in _frame_data(rest, "quota_refunded")
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is False
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome["charged"] is False
    assert "removed_files" not in outcome


@pytest.mark.integration
async def test_stop_waits_for_the_message_id_only_once_when_it_is_late(client, db_session, monkeypatch):
    """停止卡已经等满一次没等到消息 id：结算与移除占位不再各等一次，停止不会拖成两三倍。"""
    from agent.core.round_outcome import RunOutcome

    monkeypatch.setattr(agent_api, "STOP_MESSAGE_ID_WAIT_S", 0.05)
    waits: list[float] = []
    original_wait = RunOutcome.wait_message_id

    async def recording_wait(self, timeout_s):
        waits.append(timeout_s)
        return await original_wait(self, timeout_s)

    monkeypatch.setattr(RunOutcome, "wait_message_id", recording_wait)
    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    late: set[asyncio.Task] = set()

    class _LateIdService:
        async def process_stream(self, *, run_outcome=None, **_kwargs):
            try:
                yield _sse("session_started", {"session_id": "s1"})
                yield _create_file_result(placeholder)
                await asyncio.sleep(30)
            finally:
                async def _resolve_late():
                    await asyncio.sleep(0.3)
                    run_outcome.resolve_message_id(message_id)

                late.add(asyncio.get_running_loop().create_task(_resolve_late()))

    with (
        patch("api.agent.get_agent_service", return_value=_LateIdService()),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(2):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        live_waits = list(waits)
        await asyncio.gather(*late)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    assert "event: done" in rest
    assert live_waits.count(0.05) == 1, live_waits
    assert all(timeout in (0.05, 0) for timeout in live_waits), live_waits


def _empty_file_then_upstream_error(placeholder):
    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("tool_call", {"tool_name": "create_file", "arguments": {}})
        yield _create_file_result(placeholder)
        # 等 <file> 时扣住的引子，出错时才放出。
        yield _sse("content", {"text": "好的，我来为这个设定写下完整的内容，先从世界观的"})
        yield _sse(
            "error",
            {"message": "x", "code": "ERR_AGENT_UPSTREAM_UNAVAILABLE", "retryable": True, "refundable": True},
        )

    return frames


@pytest.mark.integration
async def test_upstream_error_before_a_new_file_body_refunds_and_removes_the_blank_file(
    client: AsyncClient, db_session
):
    """建好文件、正文还没写进去模型就出错：这一轮退还，空白文件和停止路径一样移除并告诉作者。"""
    from models import ChatMessage, File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, older_empty = _seed_round(db_session, project, user)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(_empty_file_then_upstream_error(placeholder), message_id),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])

    refund.assert_called_once()
    assert _frame_data(text, "quota_refunded") == {
        "refunded": True,
        "kind": "error",
        "removed_files": [{"id": placeholder.id, "title": "第1章 最后一页"}],
    }
    await asyncio.gather(*agent_api._round_outcome_tasks)
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is True
    assert db_session.get(File, older_empty.id).is_deleted is False
    # 刷新后的终态与当场一致：不计入，记下移除了哪个文件。
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome["charged"] is False
    assert outcome["removed_files"] == ["第1章 最后一页"]
    # 已移除的文件不再列为「未确认保存」。
    assert "unwritten_files" not in outcome


@pytest.mark.integration
async def test_deadline_before_a_new_file_body_refunds_and_removes_the_blank_file(
    client: AsyncClient, db_session, monkeypatch
):
    """建好文件、正文还没写进去就撞上时限：退还，空白文件同样移除，终态不再列它为未确认保存。"""
    from models import ChatMessage, File

    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.2)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)
    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, older_empty = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _sse("tool_call", {"tool_name": "create_file", "arguments": {}})
        yield _create_file_result(placeholder)
        yield _sse("content", {"text": "好的，我来为这个设定写下完整的内容"})
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    assert _frame_data(text, "quota_refunded") == {
        "refunded": True,
        "kind": "error",
        "removed_files": [{"id": placeholder.id, "title": "第1章 最后一页"}],
    }
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is True
    assert db_session.get(File, older_empty.id).is_deleted is False
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome["charged"] is False
    assert outcome["removed_files"] == ["第1章 最后一页"]
    assert "unwritten_files" not in outcome


@pytest.mark.integration
async def test_refunded_error_round_keeps_the_blank_file_for_a_tab_without_the_stop_contract(
    client: AsyncClient, db_session
):
    """发布前打开的旧标签页（不带停止约定头）收不到 removed_files：照常退还，但不移除空白文件。"""
    from models import File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(_empty_file_then_upstream_error(placeholder), message_id),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None, client_stop_contract=None)
        text = "".join([frame async for frame in response.body_iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    assert _frame_data(text, "quota_refunded") == {"refunded": True, "kind": "error"}
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is False


@pytest.mark.integration
async def test_refunded_error_round_keeps_the_blank_file_when_the_message_id_never_arrives(
    client: AsyncClient, db_session, monkeypatch
):
    """残稿补存的结果当场等不到（消息 id 没交回）：照常退还，但保留空白文件，不让补存撞上已删除的文件。"""
    from models import File

    monkeypatch.setattr(agent_api, "STOP_MESSAGE_ID_WAIT_S", 0.05)
    monkeypatch.setattr(agent_api, "ROUND_OUTCOME_MESSAGE_ID_WAIT_S", 0.05)
    _token, project, user = await _login_with_project(client, db_session)
    _message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)

    class _NoIdService:
        async def process_stream(self, **_kwargs):
            async for frame in _empty_file_then_upstream_error(placeholder)():
                yield frame

    with (
        patch("api.agent.get_agent_service", return_value=_NoIdService()),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    assert _frame_data(text, "quota_refunded") == {"refunded": True, "kind": "error"}
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is False


# ------------------------------------- 停止 / 断线回执：保存没确认就不说「已保存」（F-03）


@pytest.mark.integration
@pytest.mark.parametrize("ending", ["stop", "disconnect"])
@pytest.mark.parametrize("receipts", [{"placeholder": None}, {}], ids=["save_failed_or_timed_out", "no_receipt"])
async def test_stopped_round_with_an_unconfirmed_body_save_says_so_live_and_after_reload(
    client, db_session, ending, receipts
):
    """正文已流进本轮新建的章节，残稿补存失败 / 超时（回执 None）或没有回执：这一轮照旧计费，
    但 done 与刷新后的 stop_outcome 都列「未确认保存」，不说「已写入的内容已保存」。"""
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    receipts = {placeholder.id: None} if receipts else {}

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        yield _sse("file_content", {"file_id": placeholder.id, "chunk": _PROSE})
        await asyncio.sleep(30)

    with (
        patch(
            "api.agent.get_agent_service",
            return_value=_FakeService(frames, message_id, receipts, provider_attempted=True),
        ),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(3):
            await iterator.__anext__()
        if ending == "stop":
            await agent_api.stop_stream(
                body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
                current_user=user,
                _rate_limit=0,
            )
            rest = "".join([frame async for frame in iterator])
            done = _frame_data(rest, "done")
            assert done["unwritten_files"] == [{"id": placeholder.id, "title": placeholder.title}]
            assert "written_files" not in done
        else:
            await iterator.aclose()
            await asyncio.gather(*agent_api._detached_refund_tasks)
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_not_called()  # 计费口径不变：流式正文帧算产出
    db_session.expire_all()
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome == {
        "reason": "user_stopped" if ending == "stop" else "client_disconnected",
        "charged": True,
        "saved_output": False,
        "unwritten_files": [{"id": placeholder.id, "title": placeholder.title}],
    }


@pytest.mark.integration
async def test_deadline_after_a_clean_done_records_the_completed_receipt(client, db_session, monkeypatch):
    """done 已经送达之后时限才到：这一轮按完成计费，落库的终态也必须是完成回执，
    不能记成「已中断」却又计入额度。"""
    from models import ChatMessage

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _empty, filled, _older = _seed_round(db_session, project, user)
    assistant = db_session.get(ChatMessage, message_id)
    assistant.message_metadata = json.dumps({"stop_reason": "end_turn"})
    db_session.add(assistant)
    db_session.commit()
    monkeypatch.setattr(agent_api, "AGENT_RUN_WALL_CLOCK_TIMEOUT_S", 0.2)
    monkeypatch.setattr(agent_api, "AGENT_SSE_HEARTBEAT_INTERVAL_S", 0.05)

    async def frames():
        yield _edit_result(filled, mutation_applied=True, edits_applied=1)
        yield _sse("text", {"text": "已更新全部内容。"})
        yield _sse("done", {"assistant_message_id": message_id})
        # 收尾清理还没结束就撞上时限
        await asyncio.sleep(30)

    refund = AsyncMock(return_value=True)
    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent._refund_quota_independent", new=refund),
    ):
        response = await _stream(db_session, user, project, None)
        text = "".join([frame async for frame in response.body_iterator])
        if agent_api._round_outcome_tasks:
            await asyncio.gather(*agent_api._round_outcome_tasks)

    assert "ERR_AGENT_RUN_TIMEOUT" not in text
    refund.assert_not_called()
    done = _frame_data(text, "done")
    assert done["written_files"] == [{"id": filled.id, "title": filled.title}]
    db_session.expire_all()
    metadata = json.loads(db_session.get(ChatMessage, message_id).message_metadata)
    assert metadata["stop_reason"] == "end_turn"
    assert metadata["stop_outcome"]["reason"] == "completed"
    assert metadata["stop_outcome"]["charged"] is True
    assert metadata["stop_outcome"]["written_files"] == [{"id": filled.id, "title": filled.title}]


class _InflightWriteService:
    """像 AgentService：写工具在线程里执行时作者停止，线程在停止之后才提交；
    取消收尾等登记在 run_outcome 上的在途写工具，再交回助手消息 id。"""

    def __init__(
        self,
        project,
        user,
        tool: str,
        args: dict,
        message_id: str,
        *,
        provider_attempted: bool = True,
    ):
        self._project, self._user = project, user
        self._tool, self._args = tool, args
        self._message_id = message_id
        self._provider_attempted = provider_attempted
        self.settle_tasks: list[asyncio.Task] = []

    async def process_stream(self, *, run_outcome=None, **_kwargs):
        from agent.tools import mcp_tools
        from tests.conftest import TestSessionLocal

        if run_outcome is not None and self._provider_attempted:
            run_outcome.provider_attempted = True
        req_ctx = mcp_tools.AgentRequestContext(
            session=None, user_id=self._user.id, project_id=self._project.id, session_id="s1",
            create_session_func=TestSessionLocal, author_message="写第一章", read_snapshots={},
            inflight_tool_writes=run_outcome.inflight_tool_writes,
        )
        try:
            yield _sse("session_started", {"session_id": "s1"})
            yield _sse("tool_call", {"tool_name": self._tool, "tool_use_id": "call-1", "arguments": self._args})
            await getattr(mcp_tools, self._tool)(self._args, request_context=req_ctx)
            await asyncio.sleep(30)
        finally:
            req_ctx.clear()

            async def settle() -> None:
                try:
                    await run_outcome.settle_inflight_tool_writes(5)
                finally:
                    run_outcome.resolve_message_id(self._message_id)

            self.settle_tasks.append(asyncio.get_running_loop().create_task(settle()))


async def _stop_while_a_write_tool_thread_runs(db_session, user, project, service, release):
    response = await _stream(db_session, user, project, None)
    iterator = response.body_iterator
    for _ in range(2):
        await iterator.__anext__()
    await asyncio.sleep(0.05)
    await agent_api.stop_stream(
        body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
        current_user=user,
        _rate_limit=0,
    )
    asyncio.get_running_loop().call_later(0.05, release.set)
    rest = "".join([frame async for frame in iterator])
    await asyncio.gather(*service.settle_tasks)
    await asyncio.gather(*agent_api._round_outcome_tasks)
    return rest


@pytest.mark.integration
@pytest.mark.parametrize("thread_fails", [False, True], ids=["committed", "thread_raised"])
async def test_edit_committed_by_its_thread_after_a_stop_is_charged(client, db_session, monkeypatch, thread_fails):
    """edit_file 的线程在作者停止之后才提交：没有结果帧，但收尾等到了确认的修改，这一轮计费；
    线程出错时照旧按没有产出退还。"""
    import threading

    from agent.tools import mcp_tools
    from models import File
    from tests.conftest import TestSessionLocal

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)
    release = threading.Event()

    def slow_edit(args, _req_ctx=None, _tool_call_id=None):
        release.wait(5)
        if thread_fails:
            raise RuntimeError("synthetic edit failure")
        with TestSessionLocal() as session:
            row = session.get(File, args["id"])
            row.content = "线程在停止后写下的正文。"
            session.add(row)
            session.commit()
        return mcp_tools._make_result(
            {"status": "success", "mutation_applied": True,
             "data": {"id": args["id"], "mutation_applied": True, "edits_applied": 1}},
            tool_name="edit_file",
        )

    monkeypatch.setattr(mcp_tools, "_edit_file_sync", slow_edit)
    service = _InflightWriteService(
        project, user, "edit_file", {"id": placeholder.id, "edits": [{"op": "append", "text": "x"}]}, message_id
    )
    with (
        patch("api.agent.get_agent_service", return_value=service),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        rest = await _stop_while_a_write_tool_thread_runs(db_session, user, project, service, release)

    db_session.expire_all()
    refund.assert_not_called()
    assert _frame_data(rest, "quota_refunded") is None
    assert _frame_data(rest, "done")["charged"] is True
    if thread_fails:
        assert _frame_data(rest, "done")["produced_output"] is False
        assert db_session.get(File, placeholder.id).content == ""
    else:
        assert _frame_data(rest, "done")["produced_output"] is True
        assert db_session.get(File, placeholder.id).content == "线程在停止后写下的正文。"


@pytest.mark.integration
async def test_empty_file_created_by_its_thread_after_a_stop_is_removed_with_the_refund(
    client, db_session, monkeypatch
):
    """退还轮中 create_file 的线程在停止之后才建好空文件：照常退还，这个空文件按空白占位移除。"""
    import threading

    from agent.tools import mcp_tools
    from models import File
    from tests.conftest import TestSessionLocal

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, _filled, _older = _seed_round(db_session, project, user)
    release = threading.Event()
    created: list[str] = []

    def slow_create(args, _req_ctx=None):
        release.wait(5)
        with TestSessionLocal() as session:
            row = File(project_id=project.id, title=args["title"], content="", file_type="draft")
            session.add(row)
            session.commit()
            session.refresh(row)
            created.append(row.id)
            data = {"id": row.id, "title": row.title, "content": "", "file_type": "draft",
                    "updated_at": row.updated_at.isoformat(), "awaiting_body": True}
        return mcp_tools._make_result({"status": "success", "mutation_applied": True, "data": data}, tool_name="create_file")

    monkeypatch.setattr(mcp_tools, "_create_file_sync", slow_create)
    service = _InflightWriteService(
        project,
        user,
        "create_file",
        {"title": "第3章 迟到的空白", "file_type": "draft"},
        message_id,
        provider_attempted=False,
    )
    with (
        patch("api.agent.get_agent_service", return_value=service),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        rest = await _stop_while_a_write_tool_thread_runs(db_session, user, project, service, release)

    refund.assert_called_once()
    [file_id] = created
    assert _frame_data(rest, "quota_refunded")["removed_files"] == [{"id": file_id, "title": "第3章 迟到的空白"}]
    db_session.expire_all()
    assert db_session.get(File, file_id).is_deleted is True


@pytest.mark.integration
async def test_sync_file_save_failure_removes_empty_placeholder_on_refund(
    client, db_session, monkeypatch
):
    """新建空章后流式保存同步抛错回滚（ERR_AGENT_FILE_SAVE_FAILED）：退费时软删空白占位章并返回 removed_files。"""
    from agent.stream_adapter import StreamAdapter, StreamAdapterConfig
    from models import File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)

    adapter = StreamAdapter(StreamAdapterConfig(project_id=project.id, user_id=user.id, process_file_markers=True))
    adapter.set_pending_file_write(
        placeholder.id, "draft", placeholder.title, baseline_updated_at=placeholder.updated_at.isoformat()
    )

    def boom_save(_file_id, _content):
        raise RuntimeError("simulated sync db error")

    monkeypatch.setattr(adapter, "_save_file_content_sync", boom_save)

    class _SyncSaveFailService:
        async def process_stream(self, *, run_outcome=None, **_kwargs):
            adapter.config.run_outcome = run_outcome
            try:
                yield _sse("session_started", {"session_id": "s1"})
                yield _create_file_result(placeholder)
                async for frame in adapter._handle_text_content("<file>第一章正文内容</file>"):
                    yield _sse(getattr(frame.type, "value", frame.type), frame.data)
            finally:
                run_outcome.saved_file_word_counts.update(adapter.get_saved_file_word_counts())
                run_outcome.resolve_message_id(message_id)

    with (
        patch("api.agent.get_agent_service", return_value=_SyncSaveFailService()),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        body = "".join([frame async for frame in response.body_iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    refunded = _frame_data(body, "quota_refunded")
    assert refunded is not None
    assert refunded["removed_files"] == [{"id": placeholder.id, "title": placeholder.title}]
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is True


@pytest.mark.integration
async def test_stop_after_terminal_non_refundable_error_does_not_preempt_or_refund(client, db_session):
    """不可退终态错误帧已发出、服务端仍在 finally 清理时收到 /agent/stop：不接受停止、不补发退费。"""
    from core.error_codes import ErrorCode

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, _filled, _older = _seed_round(db_session, project, user)
    cleanup_gate = asyncio.Event()

    class _SlowFinallyAfterErrorService:
        async def process_stream(self, *, run_outcome=None, **_kwargs):
            if run_outcome is not None:
                run_outcome.provider_attempted = True
            try:
                yield _sse("session_started", {"session_id": "s1"})
                yield _sse(
                    "error",
                    {
                        "code": ErrorCode.AGENT_TOOL_FAILURE_LIMIT,
                        "message": "工具连续失败",
                        "refundable": False,
                    },
                )
            finally:
                await cleanup_gate.wait()
                run_outcome.resolve_message_id(message_id)

    with (
        patch("api.agent.get_agent_service", return_value=_SlowFinallyAfterErrorService()),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        first = await iterator.__anext__()
        second = await iterator.__anext__()
        assert "session_started" in first
        assert ErrorCode.AGENT_TOOL_FAILURE_LIMIT in second

        stop_res = await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        assert stop_res.stop_requested is False
        cleanup_gate.set()
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_not_called()
    assert _frame_data(rest, "quota_refunded") is None
    assert _frame_data(rest, "done") is None


@pytest.mark.integration
async def test_update_project_committed_by_its_thread_after_a_stop_is_charged(client, db_session, monkeypatch):
    """update_project 的线程在作者点停止后才提交可见项目信息（notes）：收尾等到结果并正常计费。"""
    import threading

    from agent.tools import mcp_tools
    from models import Project
    from tests.conftest import TestSessionLocal

    _token, project, user = await _login_with_project(client, db_session)
    message_id, _placeholder, _filled, _older = _seed_round(db_session, project, user)
    release = threading.Event()

    def slow_update_project(args, written_artifact_ids=None):
        release.wait(5)
        with TestSessionLocal() as session:
            row = session.get(Project, project.id)
            row.name = "新书名"
            session.add(row)
            session.commit()
        return mcp_tools._make_result(
            {
                "status": "success",
                "mutation_applied": True,
                "data": {"updated_fields": ["notes"], "project_name_updated": True},
            },
            tool_name="update_project",
        )

    monkeypatch.setattr(mcp_tools, "_update_project_sync", slow_update_project)
    service = _InflightWriteService(
        project, user, "update_project", {"notes": "主角从不说敬语"}, message_id
    )
    with (
        patch("api.agent.get_agent_service", return_value=service),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
    ):
        rest = await _stop_while_a_write_tool_thread_runs(db_session, user, project, service, release)

    refund.assert_not_called()
    assert _frame_data(rest, "quota_refunded") is None
    assert _frame_data(rest, "done")["produced_output"] is True


@pytest.mark.integration
async def test_stop_done_reports_charged_true_when_refund_release_returns_false(
    client: AsyncClient, db_session
):
    """进入模型前停止但退还未能应用（如跨日）：done.charged 如实为 True、不发 quota_refunded，空文件保留并列在 unwritten_files。"""
    from models import ChatMessage, File

    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id, provider_attempted=False)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=False) as refund,
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(2):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    done = _frame_data(rest, "done")
    assert done["charged"] is True
    assert done["unwritten_files"] == [{"id": placeholder.id, "title": placeholder.title}]
    assert _frame_data(rest, "quota_refunded") is None
    db_session.expire_all()
    assert db_session.get(File, placeholder.id).is_deleted is False
    outcome = json.loads(db_session.get(ChatMessage, message_id).message_metadata)["stop_outcome"]
    assert outcome["charged"] is True
    assert outcome["unwritten_files"] == [{"id": placeholder.id, "title": placeholder.title}]


@pytest.mark.integration
async def test_stop_still_emits_done_when_remove_empty_placeholders_raises(
    client: AsyncClient, db_session
):
    """退还后清理空壳占位文件抛错时不得阻断 done 和 quota_refunded 帧发出，未删除的空文件如实留在 unwritten_files。"""
    _token, project, user = await _login_with_project(client, db_session)
    message_id, placeholder, _filled, _older = _seed_round(db_session, project, user)

    async def frames():
        yield _sse("session_started", {"session_id": "s1"})
        yield _create_file_result(placeholder)
        await asyncio.sleep(30)

    with (
        patch("api.agent.get_agent_service", return_value=_FakeService(frames, message_id, provider_attempted=False)),
        patch("api.agent.quota_service.reserve_ai_conversation", return_value=_CHARGED_PERIOD),
        patch("api.agent.quota_service.release_ai_conversation", return_value=True) as refund,
        patch("api.agent.remove_empty_placeholders", side_effect=RuntimeError("db busy")),
    ):
        response = await _stream(db_session, user, project, None)
        iterator = response.body_iterator
        for _ in range(2):
            await iterator.__anext__()
        await agent_api.stop_stream(
            body=agent_api.StopRequest(agent_run_id=response.headers["X-Agent-Run-ID"]),
            current_user=user,
            _rate_limit=0,
        )
        rest = "".join([frame async for frame in iterator])
        await asyncio.gather(*agent_api._round_outcome_tasks)

    refund.assert_called_once()
    done = _frame_data(rest, "done")
    assert done["charged"] is False
    assert done["unwritten_files"] == [{"id": placeholder.id, "title": placeholder.title}]
    assert _frame_data(rest, "quota_refunded") == {"refunded": True, "kind": "stopped"}




@pytest.mark.asyncio
@pytest.mark.unit
async def test_w3_p1_2_cancelled_reserve_task_tracked_and_refunds_via_independent_session(
    db_session,
):
    """P1-2: Cancelling stream_request during offloaded reserve_task registers reserve_task in
    _detached_refund_tasks, waits for both reserve and refund in wait_for_stream_cleanup, and
    refunds via _release_ai_conversation_sync without touching the closed request session."""
    import threading

    from models import Project, User
    from services.core.auth_service import hash_password

    suffix = uuid4().hex[:8]
    user = User(
        username=f"p12_cancel_{suffix}",
        email=f"p12_cancel_{suffix}@example.com",
        hashed_password=hash_password("password123"),
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    project = Project(name="P12 Cancel", owner_id=user.id)
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)

    reserve_entered = threading.Event()
    allow_reserve_finish = threading.Event()
    refund_calls: list[tuple[str, datetime, str]] = []

    def blocking_reserve(_uid: str, _ip: str, _rid: str) -> datetime:
        reserve_entered.set()
        allow_reserve_finish.wait(timeout=5.0)
        return _CHARGED_PERIOD

    def independent_release(uid: str, period: datetime, rid: str) -> bool:
        refund_calls.append((uid, period, rid))
        return True

    class _ExplodingClosedSession:
        """Simulates a FastAPI request session that becomes unusable once the request is cancelled."""

        def __init__(self, inner):
            self._inner = inner
            self.closed = False

        def __getattr__(self, name: str):
            if self.closed:
                raise RuntimeError(f"Closed request session touched via .{name}")
            return getattr(self._inner, name)

    wrapped_session = _ExplodingClosedSession(db_session)
    body = agent_api.AgentRequest(project_id=str(project.id), message="写第一章")

    from types import SimpleNamespace

    fake_slot = SimpleNamespace(release=AsyncMock())
    with (
        patch("api.agent.verify_project_access", new=AsyncMock(return_value=project)),
        patch("api.agent.should_offload_session_work", side_effect=lambda s: not getattr(s, "closed", False)),
        patch("api.agent._check_ai_conversation_quota_sync", return_value=(True, 0, 3)),
        patch("api.agent._reserve_ai_conversation_sync", side_effect=blocking_reserve),
        patch("api.agent._release_ai_conversation_sync", side_effect=independent_release),
        patch("api.agent._acquire_account_slot", new=AsyncMock(return_value=fake_slot)),
    ):
        task = asyncio.create_task(
            agent_api.stream_request(
                body=body,
                request=_SYNTHETIC_REQUEST,
                current_user=user,
                session=wrapped_session,  # type: ignore[arg-type]
                accept_language="zh",
            )
        )
        # Wait until the offloaded thread is inside _reserve_ai_conversation_sync
        for _ in range(100):
            if reserve_entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert reserve_entered.is_set()

        # Client disconnects mid-reserve -> cancel request and close request session!
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        wrapped_session.closed = True

        # reserve_task MUST be strongly referenced in _detached_refund_tasks!
        assert len(agent_api._detached_refund_tasks) >= 1

        # Unblock reserve thread and verify wait_for_stream_cleanup awaits BOTH reserve_task AND refund task!
        allow_reserve_finish.set()
        await agent_api.wait_for_stream_cleanup(timeout_s=5.0)

    assert len(refund_calls) == 1
    assert refund_calls[0][0] == user.id
    assert refund_calls[0][1] == _CHARGED_PERIOD
    assert not any(not t.done() for t in agent_api._detached_refund_tasks)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_m4_schedule_detached_refund_checks_offload_upfront_before_session_closes():
    """M4: _schedule_detached_refund checks should_offload_session_work(session) synchronously
    BEFORE spawning the background task and delegates to _schedule_detached_refund_independent,
    so closing the request session immediately after scheduling never fails."""

    class _CloseableSession:
        def __init__(self) -> None:
            self.closed = False

        def __getattr__(self, name: str):
            if self.closed:
                raise RuntimeError(f"Closed request session touched via .{name}")
            return None

    fake_session = _CloseableSession()
    refund_calls: list[tuple[str, datetime, str]] = []

    def fake_independent_release(uid: str, period: datetime, rid: str) -> bool:
        refund_calls.append((uid, period, rid))
        return True

    def check_offload(sess) -> bool:
        if getattr(sess, "closed", False):
            raise RuntimeError("should_offload_session_work called after request session closed!")
        return True

    with (
        patch("api.agent.should_offload_session_work", side_effect=check_offload),
        patch("api.agent._release_ai_conversation_sync", side_effect=fake_independent_release),
    ):
        task = agent_api._schedule_detached_refund(
            fake_session,  # type: ignore[arg-type]
            "user-m4",
            _CHARGED_PERIOD,
            "run-m4",
            billing_reason="prestream_aborted",
        )
        # Immediately close the request session BEFORE the event loop yields to run the scheduled task!
        fake_session.closed = True
        assert task is not None
        assert await task is True

    assert refund_calls == [("user-m4", _CHARGED_PERIOD, "run-m4")]
    assert task not in agent_api._detached_refund_tasks
