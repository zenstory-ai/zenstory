"""插话是否真的交给过模型：落库行的结构化 metadata 与终止帧的 unconsumed_steering。

插话只在 run 边界进入模型输入。本轮最后一个边界之后才到的插话（收尾、出错、停止时
被 drain 出来）照样落库为 user 行，但模型从没看到它。现在：
- runner 记下按取出顺序已交给模型的前缀长度（``state["steering_delivered"]``）；
- 落库的插话行带 ``{"kind": "steering", "consumed_by_model": bool, "enqueued_at": ...}``；
- done / error 终止帧带 ``unconsumed_steering: [{id, content}]``，前端据此提示作者。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from models import ChatMessage, Project, User
from services.core.auth_service import hash_password

pytestmark = pytest.mark.usefixtures("writing_prompt_configs", "shell_engine")

SEEN_TEXT = "主角改名叫林川"
LATE_TEXT = "最后一段别写成大团圆"


@pytest.fixture(autouse=True)
def memory_steering(monkeypatch):
    import agent.core.steering as st

    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr(st, "_redis_health_checked_at", 0.0)
    monkeypatch.setattr(st, "_redis_is_healthy", False)
    monkeypatch.setattr(st, "_redis_health_url", None)


@pytest.fixture
def steer_user_with_project(db_session: Session):
    user = User(
        email=f"steer_unseen_{uuid4().hex[:8]}@example.com",
        username=f"steerunseen{uuid4().hex[:8]}",
        hashed_password=hash_password("password123"),
        name="Steer Unseen",
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    project = Project(name="Steer Unseen", owner_id=user.id, project_type="novel")
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)
    return user, project


@pytest.fixture
def plain_service():
    from unittest.mock import MagicMock

    from agent.schemas.context import ContextData
    from agent.service import AgentService

    assembler = MagicMock()
    assembler.assemble.return_value = ContextData(items=[], context="", token_estimate=0)
    return AgentService(context_assembler=assembler)


def _sse_events(chunks: list[str]) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for chunk in chunks:
        for block in chunk.split("\n\n"):
            lines = [line for line in block.splitlines() if line]
            event = next((line[6:].strip() for line in lines if line.startswith("event:")), None)
            data = next((line[5:].strip() for line in lines if line.startswith("data:")), None)
            if event and data:
                events.append((event, json.loads(data)))
    return events


class _FakeModelClient:
    served_model = "synthetic-model"

    async def stream_turn(self, _turn_input):
        from agent.runtime.types import ResponseDone, ResponseStarted, TextDelta

        yield ResponseStarted()
        await asyncio.sleep(0)
        yield TextDelta(delta="雪落下来。")
        yield ResponseDone(
            output_items=[
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "雪落下来。"}],
                }
            ]
        )


# ---------------------------------------------------------------------------
# runner: 交给模型的插话计数
# ---------------------------------------------------------------------------
@pytest.mark.unit
async def test_runner_counts_steering_placed_into_the_run_input():
    """pending（上一次 run 之后取出的）与本次 run 开头取出的插话都进了输入，计数随之累加。"""
    from agent.runtime.runner import run_native_streaming_agent

    async def get_steering_messages():
        return [{"id": "s2", "content": SEEN_TEXT}]

    with (
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="synthetic-model")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
    ):
        state: dict[str, Any] = {
            "messages": [],
            "user_message": "继续写",
            "pending_steering": ["上一次 run 之后到的插话"],
            "steering_delivered": 1,
        }
        _ = [
            event
            async for event in run_native_streaming_agent(
                state,
                "loop",
                "sys",
                get_steering_messages=get_steering_messages,
                model_client=_FakeModelClient(),
            )
        ]

    assert state["steering_delivered"] == 3
    assert "pending_steering" not in state


# ---------------------------------------------------------------------------
# service: 落库 metadata 与终止帧
# ---------------------------------------------------------------------------
async def _run_round(service, user, project, db_session, fake_loop) -> tuple[str, list[tuple[str, dict]]]:
    bind = db_session.get_bind()
    chunks: list[str] = []
    session_holder: dict[str, str] = {}

    def loop_factory(state, *, get_steering_messages=None, **_kwargs):
        session_holder["session_id"] = state["session_id"]
        return fake_loop(state, get_steering_messages)

    with (
        patch("agent.service.run_loop_agent_streaming", side_effect=loop_factory),
        patch("agent.service.create_session", side_effect=lambda: Session(bind)),
    ):
        async for chunk in service.process_stream(
            project_id=str(project.id),
            user_id=str(user.id),
            message="写一段",
            session=db_session,
        ):
            chunks.append(chunk)
    return session_holder["session_id"], _sse_events(chunks)


def _steering_rows(db_session: Session, session_id: str) -> dict[str, dict[str, Any]]:
    db_session.rollback()
    db_session.expire_all()
    rows = db_session.exec(select(ChatMessage).where(ChatMessage.session_id == session_id)).all()
    return {
        row.content: json.loads(row.message_metadata)
        for row in rows
        if row.role == "user" and row.message_metadata and "steering" in row.message_metadata
    }


def _seen_then_late_loop(user_id: str, *, end_with_error: bool):
    from agent.core.steering import enqueue_steering_for_user_async
    from agent.core.workflow_events import StreamEvent, StreamEventType
    from agent.runtime.runner import record_steering_delivered

    async def fake_loop(state, get_steering_messages):
        session_id = state["session_id"]
        # 第一条在 run 边界被取出并放进下一次 run 的输入（runner 计数）。
        await enqueue_steering_for_user_async(session_id, user_id, SEEN_TEXT)
        drained = await get_steering_messages()
        assert [m["content"] for m in drained] == [SEEN_TEXT]
        record_steering_delivered(state, len(drained))
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": "雪落下来。"})
        # 第二条在最后一个边界之后才到：只会被收尾的 drain 取出。
        await enqueue_steering_for_user_async(session_id, user_id, LATE_TEXT)
        if end_with_error:
            yield StreamEvent(type=StreamEventType.ERROR, data={"error": "synthetic provider failure"})
            return
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    return fake_loop


@pytest.mark.unit
async def test_late_steering_is_persisted_as_unconsumed_and_reported_in_done(
    plain_service, steer_user_with_project, db_session: Session
):
    user, project = steer_user_with_project
    session_id, events = await _run_round(
        plain_service, user, project, db_session,
        _seen_then_late_loop(str(user.id), end_with_error=False),
    )

    done = [data for name, data in events if name == "done"]
    assert len(done) == 1
    assert [item["content"] for item in done[0]["unconsumed_steering"]] == [LATE_TEXT]
    assert all(item["id"] for item in done[0]["unconsumed_steering"])

    rows = _steering_rows(db_session, session_id)
    assert rows[SEEN_TEXT]["kind"] == "steering"
    assert rows[SEEN_TEXT]["consumed_by_model"] is True
    assert rows[LATE_TEXT]["kind"] == "steering"
    assert rows[LATE_TEXT]["consumed_by_model"] is False
    assert rows[LATE_TEXT]["enqueued_at"].endswith("+00:00")


@pytest.mark.unit
async def test_round_without_late_steering_keeps_done_frame_unchanged(
    plain_service, steer_user_with_project, db_session: Session
):
    from agent.core.workflow_events import StreamEvent, StreamEventType

    user, project = steer_user_with_project

    async def plain_loop(_state, _get_steering_messages):
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": "雪落下来。"})
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    _session_id, events = await _run_round(plain_service, user, project, db_session, plain_loop)
    done = [data for name, data in events if name == "done"]
    assert len(done) == 1
    assert "unconsumed_steering" not in done[0]


@pytest.mark.unit
async def test_stream_error_frame_reports_steering_the_model_never_saw(
    plain_service, steer_user_with_project, db_session: Session
):
    user, project = steer_user_with_project
    session_id, events = await _run_round(
        plain_service, user, project, db_session,
        _seen_then_late_loop(str(user.id), end_with_error=True),
    )

    errors = [data for name, data in events if name == "error"]
    assert len(errors) == 1
    assert [item["content"] for item in errors[0]["unconsumed_steering"]] == [LATE_TEXT]

    rows = _steering_rows(db_session, session_id)
    assert rows[SEEN_TEXT]["consumed_by_model"] is True
    assert rows[LATE_TEXT]["consumed_by_model"] is False


@pytest.mark.unit
def test_done_and_error_events_omit_the_field_when_nothing_is_unconsumed():
    from agent.core.events import done_event, error_event

    assert "unconsumed_steering" not in done_event(session_id="s").data
    assert "unconsumed_steering" not in error_event("boom").data
    items = [{"id": "steer-1", "content": LATE_TEXT}]
    assert done_event(session_id="s", unconsumed_steering=items).data["unconsumed_steering"] == items
    assert error_event("boom", unconsumed_steering=items).data["unconsumed_steering"] == items


@pytest.mark.unit
async def test_stop_records_unconsumed_steering_before_handing_back_the_message_id(
    plain_service, steer_user_with_project, db_session: Session
):
    """作者停止：后台补存 drain 出的插话在交回消息 id 之前记到 run_outcome（停止当场的 done 帧读取）。"""
    from agent.core.round_outcome import RunOutcome
    from agent.core.steering import enqueue_steering_for_user_async
    from agent.core.workflow_events import StreamEvent, StreamEventType

    user, project = steer_user_with_project
    run_outcome = RunOutcome()
    started = asyncio.Event()
    holder: dict[str, str] = {}

    def loop_factory(state, *, get_steering_messages=None, **_kwargs):
        async def _stream():
            holder["session_id"] = state["session_id"]
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "部分内容"})
            await enqueue_steering_for_user_async(state["session_id"], str(user.id), LATE_TEXT)
            started.set()
            await asyncio.sleep(3600)

        return _stream()

    async def consume():
        async for _chunk in plain_service.process_stream(
            project_id=str(project.id),
            user_id=str(user.id),
            message="写一段",
            session=db_session,
            run_outcome=run_outcome,
        ):
            pass

    bind = db_session.get_bind()
    with (
        patch("agent.service.run_loop_agent_streaming", side_effect=loop_factory),
        patch("agent.service.create_session", side_effect=lambda: Session(bind)),
    ):
        task = asyncio.create_task(consume())
        await asyncio.wait_for(started.wait(), timeout=5)
        run_outcome.stop_kind = "user_stopped"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await run_outcome.wait_message_id(5)
        assert [item["content"] for item in run_outcome.unconsumed_steering] == [LATE_TEXT]

        rows: dict[str, dict[str, Any]] = {}
        for _ in range(100):
            rows = _steering_rows(db_session, holder["session_id"])
            if rows:
                break
            await asyncio.sleep(0.05)
    assert rows[LATE_TEXT]["consumed_by_model"] is False
