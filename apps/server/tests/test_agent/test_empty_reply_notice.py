"""一轮正常结束却没有任何可见回复：聊天里留一句固定说明，刷新后还在；不多跑一次模型、不改计费。"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlmodel import Session, select

from agent.core.author_facing_text import empty_reply_notice
from agent.core.output_truncation import EMPTY_REPLY_HISTORY
from agent.core.session_loader import SessionLoader
from agent.core.stream_billing import PROSE_MIN_CHARS, prose_units
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.loop.history import _row_items
from agent.runtime.guards.events import mcp_text_result
from agent.service import AgentService
from core.i18n import SUPPORTED_LANGUAGES
from models import ChatMessage, Project, User
from models.chat_message_ux_summary import classify_round

pytestmark = pytest.mark.unit

NOTICE = empty_reply_notice("zh", can_resend=False)
NOTICE_RESEND = empty_reply_notice("zh", can_resend=True)


def _tool(name: str, payload: dict, call_id: str = "c1") -> list[StreamEvent]:
    return [
        StreamEvent(type=StreamEventType.TOOL_USE, data={"id": call_id, "name": name, "input": {}}),
        StreamEvent(
            type=StreamEventType.TOOL_RESULT,
            data={"tool_use_id": call_id, "name": name,
                  "result": mcp_text_result(json.dumps(payload, ensure_ascii=False))},
        ),
    ]


async def _run(db_session, events: list[StreamEvent]):
    suffix = uuid.uuid4().hex[:8]
    user = User(id=str(uuid.uuid4()), username=f"empty_{suffix}", email=f"empty-{suffix}@example.com",
                hashed_password="hashed", email_verified=True)
    project = Project(id=str(uuid.uuid4()), name="Empty Reply Project", owner_id=user.id)
    db_session.add(user)
    db_session.flush()
    db_session.add(project)
    db_session.commit()
    runs = 0

    async def engine(*_args, **_kwargs):
        nonlocal runs
        runs += 1
        for event in events:
            yield event

    with (
        patch("agent.service.run_loop_agent_streaming", side_effect=engine),
        patch("agent.service.create_session", side_effect=lambda: Session(db_session.get_bind())),
    ):
        frames = [
            frame
            async for frame in AgentService().process_stream(
                project_id=project.id, user_id=user.id, message="接着写", session=db_session, language="zh",
            )
        ]
    assert runs == 1
    started = next(frame for frame in frames if "event: session_started" in frame)
    session_id = json.loads(started.split("data:", 1)[1].strip())["session_id"]
    db_session.expire_all()
    row = db_session.exec(
        select(ChatMessage).where(ChatMessage.session_id == session_id, ChatMessage.role == "assistant")
    ).first()
    text = "".join(
        json.loads(frame.split("data:", 1)[1].strip())["text"] for frame in frames if "event: content\n" in frame
    )
    return text, row, frames


def _end(stop_reason: str = "end_turn") -> StreamEvent:
    return StreamEvent(type=StreamEventType.MESSAGE_END,
                       data={"stop_reason": stop_reason, "usage": {"input_tokens": 5, "output_tokens": 1}})


@pytest.mark.usefixtures("writing_prompt_configs", "shell_engine")
@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([], NOTICE_RESEND),
        (_tool("read_files", {"status": "success", "data": []}), NOTICE_RESEND),
        (_tool("edit_file", {"status": "error", "error": "没找到原文"}), NOTICE_RESEND),
        # 有动作成功过：不说「再发一次」，也不说什么都没做。
        (_tool("batch_replace_files", {"status": "success", "data": {"dry_run": True}}), NOTICE),
        (_tool("future_action", {"status": "success", "data": {}}), NOTICE),
    ],
    ids=["nothing", "read-only", "failed-edit", "unlisted-result", "unknown-action"],
)
async def test_empty_round_leaves_one_persisted_sentence(db_session, events, expected):
    text, row, frames = await _run(db_session, [*events, _end()])

    assert text == expected
    kinds = [frame.split("\n", 1)[0] for frame in frames]
    assert kinds.index("event: content_start") < kinds.index("event: content") < kinds.index("event: content_end")
    assert kinds.index("event: content_end") < kinds.index("event: done")
    assert row is not None and row.content == expected
    metadata = json.loads(row.message_metadata)
    assert metadata["empty_reply"] is True
    if events:
        assert metadata["display_events"][-1] == {"type": "content", "content": expected}


@pytest.mark.usefixtures("writing_prompt_configs", "shell_engine")
@pytest.mark.parametrize(
    "events",
    [
        [StreamEvent(type=StreamEventType.TEXT, data={"text": "写好了。"}), _end()],
        [StreamEvent(type=StreamEventType.ERROR, data={"error": "provider failed", "error_type": "provider_error"})],
        [StreamEvent(type=StreamEventType.ITERATION_EXHAUSTED,
                     data={"layer": "tool_call", "iterations_used": 60, "max_iterations": 60, "reason": "x"}), _end()],
    ],
    ids=["replied", "error", "status-card"],
)
async def test_other_endings_do_not_get_the_empty_reply_sentence(db_session, events):
    text, row, _ = await _run(db_session, events)

    assert "没有生成回复" not in text
    assert row is None or "empty_reply" not in json.loads(row.message_metadata or "{}")


@pytest.mark.parametrize("display_events", [None, [{"type": "content", "content": NOTICE}]])
def test_next_turn_replays_a_system_record_instead_of_the_sentence(display_events):
    row = SimpleNamespace(
        id="row", role="assistant", content=NOTICE, tool_calls=None,
        message_metadata=json.dumps({"engine": "loop", "stop_reason": "end_turn", "empty_reply": True,
                                     "display_events": display_events}),
    )
    assert _row_items(SessionLoader("p", "u"), row) == [{"role": "user", "content": EMPTY_REPLY_HISTORY}]


@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
def test_notice_is_not_long_enough_to_count_as_produced_prose(lang):
    for can_resend in (True, False):
        assert prose_units(empty_reply_notice(lang, can_resend=can_resend)) < PROSE_MIN_CHARS


def test_empty_round_keeps_its_current_classification():
    assert classify_round({"stop_reason": "end_turn", "empty_reply": True}) == ("healthy", None)
