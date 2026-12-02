"""Tests for runner steering injection + steering persistence."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _event_value(event) -> str:
    """Normalize a workflow/SSE event's type to its string value."""
    event_type = getattr(event, "type", "")
    return getattr(event_type, "value", str(event_type))


# ---------------------------------------------------------------------------
# runner integration: steering injection
# ---------------------------------------------------------------------------
class _FakeModelClient:
    """Minimal native model client returning two streamed text deltas."""

    served_model = "synthetic-model"

    async def stream_turn(self, _turn_input):
        from agent.runtime.types import ResponseDone, ResponseStarted, TextDelta

        yield ResponseStarted()
        for delta in ("hello ", "world"):
            await asyncio.sleep(0)
            yield TextDelta(delta=delta)
        yield ResponseDone(
            output_items=[
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "hello world"}],
                }
            ]
        )


@pytest.mark.unit
class TestRunnerIntegration:
    async def test_steering_injected_before_message_start(self):
        from agent.runtime.runner import run_native_streaming_agent

        async def get_steering_messages():
            return [{"id": "s1", "content": "把主角改名为林川"}]

        with (
            patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="synthetic-model")),
            patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
        ):
            state = {"messages": [], "user_message": "继续写"}
            collected = [
                event
                async for event in run_native_streaming_agent(
                    state,
                    "loop",
                    "sys",
                    get_steering_messages=get_steering_messages,
                    model_client=_FakeModelClient(),
                )
            ]

        values = [_event_value(e) for e in collected]
        assert "steering_received" in values
        # Steering is injected before the model run starts.
        assert values.index("steering_received") < values.index("message_start")


# ---------------------------------------------------------------------------
# steering persistence
# ---------------------------------------------------------------------------
@pytest.mark.unit
class TestSteeringPersistence:
    def test_steering_messages_saved_as_user_turns(self, db_session):
        from sqlmodel import select

        from agent.core.message_manager import MessageManager
        from models import ChatMessage, ChatSession, Project, User

        user = User(
            email="steer-persist@example.com",
            username="steer_persist",
            hashed_password="hashed_password",
            email_verified=True,
            is_active=True,
        )
        db_session.add(user)
        db_session.commit()
        db_session.refresh(user)

        project = Project(name="Steer Project", owner_id=user.id, project_type="novel")
        db_session.add(project)
        db_session.flush()
        chat_session = ChatSession(project_id=project.id, user_id=user.id)
        db_session.add(chat_session)
        db_session.commit()

        manager = MessageManager(project_id=project.id, user_id=user.id)
        manager._save_messages_with_session(
            db_session,
            chat_session.id,
            "原始用户消息",
            "助手最终回复",
            None,
            None,
            steering_messages=["把主角改名为林川", "   ", "再加一条线索"],
        )

        rows = db_session.exec(select(ChatMessage)).all()
        contents = [r.content for r in rows]
        roles = [r.role for r in rows]

        # user + 2 non-empty steering + assistant; the whitespace-only one is dropped.
        assert len(rows) == 4
        assert roles.count("user") == 3
        assert roles.count("assistant") == 1
        assert "原始用户消息" in contents
        assert "把主角改名为林川" in contents
        assert "再加一条线索" in contents
        assert "助手最终回复" in contents
        assert "   " not in contents

        chat_session_id = rows[0].session_id
        from models import ChatSession

        chat_session = db_session.get(ChatSession, chat_session_id)
        # 2 base messages + 2 persisted steering turns.
        assert chat_session.message_count == 4

    def test_no_steering_messages_keeps_two_message_turns(self, db_session):
        from sqlmodel import select

        from agent.core.message_manager import MessageManager
        from models import ChatMessage, ChatSession, Project, User

        user = User(
            email="steer-none@example.com",
            username="steer_none",
            hashed_password="hashed_password",
            email_verified=True,
            is_active=True,
        )
        db_session.add(user)
        db_session.commit()
        db_session.refresh(user)

        project = Project(name="No Steer Project", owner_id=user.id, project_type="novel")
        db_session.add(project)
        db_session.flush()
        chat_session = ChatSession(project_id=project.id, user_id=user.id)
        db_session.add(chat_session)
        db_session.commit()

        manager = MessageManager(project_id=project.id, user_id=user.id)
        manager._save_messages_with_session(
            db_session, chat_session.id, "你好", "你好，有什么可以帮你", None, None
        )

        rows = db_session.exec(select(ChatMessage)).all()
        assert len(rows) == 2
        assert {r.role for r in rows} == {"user", "assistant"}
