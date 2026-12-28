"""
Agent Service tests.

Unit tests for the AgentService business logic with mocked dependencies.
Tests core functionality without making real LLM API calls.

Uses the in-house workflow graph.
"""

import asyncio
import json
import logging
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlmodel import Session, desc, select

from models import (
    ChatMessage,
    ChatSession,
    File,
    Project,
    PublicSkill,
    SkillResource,
    User,
    UserAddedSkill,
    UserSkill,
)
from services.core.auth_service import hash_password

# 外壳用例走单循环 agent 的接入路径（shell_engine，见 tests/conftest.py）。
pytestmark = pytest.mark.usefixtures("writing_prompt_configs", "shell_engine")


async def wait_for_stream_start(
    started: asyncio.Event, task: asyncio.Task, timeout: float = 5.0
) -> None:
    """Wait for the fake workflow's ``started`` signal, failing fast otherwise.

    A bare ``await wait_for_stream_start(started, task)`` hangs the whole worker when process_stream
    dies before reaching the workflow (e.g. steering dialling an unreachable
    Redis): ``started`` is never set. Race it against the consume task instead,
    re-raise the task's own exception, and cap the wait.
    """
    started_waiter = asyncio.ensure_future(started.wait())
    try:
        done, _pending = await asyncio.wait(
            {started_waiter, task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        if not started_waiter.done():
            started_waiter.cancel()
    if started_waiter in done:
        return
    if task in done:
        task.result()  # re-raises whatever stopped process_stream early
        raise AssertionError("process_stream finished before the workflow started")
    task.cancel()
    raise AssertionError(f"workflow did not start within {timeout}s")


@pytest.fixture
def test_user_with_project(db_session: Session):
    """Create a test user with project for agent service testing."""
    # Create user
    user = User(
        email="agent_service_test@example.com",
        username="agentservicetest",
        hashed_password=hash_password("password123"),
        name="Agent Service Test User",
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    # Create project
    project = Project(
        name="Agent Service Test Project",
        description="A test project for agent service",
        owner_id=user.id,
        project_type="novel",
    )
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)

    # Create a draft file
    draft_file = File(
        title="第一章",
        content="这是第一章的内容。",
        file_type="draft",
        project_id=project.id,
        user_id=user.id,
    )
    db_session.add(draft_file)
    db_session.commit()
    db_session.refresh(draft_file)

    return {
        "user": user,
        "project": project,
        "draft_file": draft_file,
    }


@pytest.fixture
def mock_workflow_stream():
    """Mock the writing workflow for testing."""
    from agent.core.workflow_events import StreamEvent, StreamEventType

    async def mock_stream():
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": "Hello"})
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": " World"})
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    with patch("agent.service.run_loop_agent_streaming") as mock:
        mock.return_value = mock_stream()
        yield mock


@pytest.fixture
def mock_agent_service():
    """Create an AgentService instance with mocked dependencies."""
    with patch("agent.service.get_context_assembler") as mock_get_context:
        mock_context_assembler = MagicMock()
        mock_get_context.return_value = mock_context_assembler

        # Mock context data
        from agent.schemas.context import ContextData
        mock_context_assembler.assemble.return_value = ContextData(
            items=[],
            context="",
            token_estimate=0,
        )

        from agent.service import AgentService
        service = AgentService(
            context_assembler=mock_context_assembler,
        )

        yield service, mock_context_assembler


@pytest.mark.unit
class TestAgentServiceInit:
    """Tests for AgentService initialization."""

    def test_agent_service_init_default(self):
        """Test AgentService initialization with default dependencies."""
        with patch("agent.service.get_context_assembler") as mock_get_context:
            from agent.service import AgentService

            mock_context_assembler = MagicMock()
            mock_get_context.return_value = mock_context_assembler

            service = AgentService()

            assert service.context_assembler == mock_context_assembler
            mock_get_context.assert_called_once()

    def test_agent_service_init_with_dependencies(self):
        """Test AgentService initialization with provided dependencies."""
        mock_context_assembler = MagicMock()

        from agent.service import AgentService
        service = AgentService(
            context_assembler=mock_context_assembler,
        )

        assert service.context_assembler == mock_context_assembler


@pytest.mark.integration
class TestAgentServiceProcessStream:
    """Integration tests for process_stream method with a mocked writing workflow."""

    @pytest.fixture
    def mock_workflow_stream(self):
        """Create a mock writing workflow stream."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        async def mock_stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "Hello"})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": " World"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        return mock_stream

    async def test_process_stream_simple_response(
        self, mock_agent_service, test_user_with_project, db_session: Session, mock_workflow_stream
    ):
        """Test processing a simple user message with text response."""
        service, mock_context_assembler = mock_agent_service

        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_workflow_stream()

            # Collect events
            events = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="Hello",
                session=db_session,
            ):
                events.append(event)

            # Verify we got events
            assert len(events) > 0

            # Should get at least thinking and done events
            event_types = set()
            for event in events:
                if "event: thinking" in event:
                    event_types.add("thinking")
                elif "event: content" in event:
                    event_types.add("content")
                elif "event: done" in event:
                    event_types.add("done")

            assert len(event_types) > 0

    async def test_process_stream_with_chat_history(
        self, mock_agent_service, test_user_with_project, db_session: Session, mock_workflow_stream
    ):
        """Test processing message with existing chat history."""
        service, mock_context_assembler = mock_agent_service

        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        # Create existing chat session
        chat_session = ChatSession(
            user_id=str(user.id),
            project_id=str(project.id),
            title="Test Chat",
            is_active=True,
            message_count=2,
        )
        db_session.add(chat_session)
        db_session.commit()
        db_session.refresh(chat_session)

        # Add existing messages
        db_session.add(ChatMessage(
            session_id=chat_session.id,
            role="user",
            content="Previous message",
        ))
        db_session.add(ChatMessage(
            session_id=chat_session.id,
            role="assistant",
            content="Previous response",
        ))
        db_session.commit()

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_workflow_stream()

            # Process stream
            events = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="New message",
                session=db_session,
            ):
                events.append(event)

            # Verify events received
            assert len(events) > 0

    async def test_process_stream_with_selected_text(
        self, mock_agent_service, test_user_with_project, db_session: Session, mock_workflow_stream
    ):
        """Test processing message with selected text context."""
        service, mock_context_assembler = mock_agent_service

        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_workflow_stream()

            selected_text = "This is the selected text"
            events = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="Explain this",
                session=db_session,
                selected_text=selected_text,
            ):
                events.append(event)

            assert len(events) > 0

    @staticmethod
    def _skill_matched_payloads(events: list[str]) -> list[dict]:
        payloads = []
        for event in events:
            if "event: skill_matched" in event:
                data_line = next(line for line in event.splitlines() if line.startswith("data:"))
                payloads.append(json.loads(data_line[len("data:"):].strip()))
        return payloads

    async def test_process_stream_injects_selected_skills_and_records_usage(
        self,
        mock_agent_service,
        test_user_with_project,
        db_session: Session,
        mock_workflow_stream,
    ):
        """selected_skill_ids 注入完整方法 + 资源清单，记录用量并在流开头发 skill_matched。"""
        service, _ = mock_agent_service

        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        skill = UserSkill(
            user_id=user.id,
            name="悬念大师",
            description="增强钩子和悬念",
            triggers=json.dumps(["悬念大师"]),
            instructions="先强化钩子，再收紧悬念。",
            is_active=True,
        )
        db_session.add(skill)
        db_session.commit()
        db_session.add(SkillResource(
            user_skill_id=skill.id, path="references/hooks.md", content="钩子清单", size=12,
        ))
        db_session.commit()

        raw_message = "帮我把第一段写得更有钩子"

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_workflow_stream()

            events = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message=raw_message,
                    session=db_session,
                    selected_skill_ids=[skill.id],
                )
            ]

        writing_state = mock_workflow.call_args.args[0]
        assert writing_state["router_message"] == raw_message
        assert writing_state["user_message"].endswith(f"\n{raw_message}")
        assert "## 用户本条消息指定技能" not in writing_state["system_prompt"]
        # 显式选择的技能只属于这条消息：放进本轮用户消息的 <turn_context>，不进共用的系统提示。
        prompt = writing_state["user_message"]
        assert "## 用户本条消息指定技能" in prompt
        assert "### 悬念大师" in prompt
        assert "先强化钩子，再收紧悬念。" in prompt
        assert "- references/hooks.md" in prompt
        assert "使用技能" not in prompt

        assert self._skill_matched_payloads(events) == [
            {"skill_id": skill.id, "skill_name": "悬念大师", "matched_trigger": "selected"},
        ]

    async def test_selected_skill_is_not_announced_again_by_load_skill(
        self,
        mock_agent_service,
        test_user_with_project,
        db_session: Session,
    ):
        """显式选择的技能预先登记到适配器，模型再 load_skill 时不重复发事件。"""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        skill = UserSkill(user_id=user.id, name="悬念大师", instructions="先强化钩子。", is_active=True)
        db_session.add(skill)
        db_session.commit()


        async def workflow_stream():
            payload = {
                "status": "success",
                "data": {"skill_id": skill.id, "skill_name": "悬念大师", "source": "user",
                         "instructions": "先强化钩子。", "resources": []},
            }
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={
                    "tool_use_id": "call-1",
                    "name": "load_skill",
                    "result": {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]},
                },
            )
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = workflow_stream()
            events = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="写得更有钩子",
                    session=db_session,
                    selected_skill_ids=[skill.id],
                )
            ]

        assert self._skill_matched_payloads(events) == [
            {"skill_id": skill.id, "skill_name": "悬念大师", "matched_trigger": "selected"},
        ]

    async def test_selected_skills_keep_pending_state_of_request_session(
        self,
        mock_agent_service,
        test_user_with_project,
        db_session: Session,
    ):
        """解析 selected 技能时，请求 session 上未提交的对象保持不动。"""
        service, _ = mock_agent_service
        user = test_user_with_project["user"]

        skill = UserSkill(user_id=user.id, name="悬念大师", instructions="先强化钩子。", is_active=True)
        db_session.add(skill)
        db_session.commit()
        pending = UserSkill(user_id=user.id, name="未提交的技能", instructions="x")
        db_session.add(pending)

        with patch.object(Session, "commit", autospec=True) as commit:
            selected = service._resolve_selected_skills(
                db_session,
                user_id=str(user.id),
                selected_skill_ids=[skill.id],
            )
        commit.assert_not_called()

        assert [item["id"] for item in selected] == [skill.id]
        assert pending in db_session.new

    async def test_selected_skills_return_full_instructions_up_to_max_selected_cap(
        self,
        mock_agent_service,
        test_user_with_project,
        db_session: Session,
    ):
        """显式选择的长技能（>24k tokens，≤50k 字符）完整注入本轮上下文且保持最多 3 个上限。"""
        from agent.core.message_manager import MessageManager
        from agent.skills.active_skills import MAX_SELECTED_SKILLS
        from agent.utils.token_utils import estimate_text_tokens

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        long_text = ("人物动机必须清楚，冲突要逐步升级。" * 4000)[:50_000]
        assert estimate_text_tokens(long_text) > 24_000
        skills = [
            UserSkill(user_id=user.id, name=f"长技能{index}", instructions=f"SKILL_{index}:" + long_text[8:], is_active=True)
            for index in range(3)
        ]
        short = UserSkill(user_id=user.id, name="短技能", instructions="只写对白。", is_active=True)
        db_session.add_all([*skills, short])
        db_session.commit()

        # 传 4 个技能 ID，仍严格限制最多 MAX_SELECTED_SKILLS=3 个
        selected = service._resolve_selected_skills(
            db_session,
            user_id=str(user.id),
            selected_skill_ids=[short.id, skills[0].id, skills[1].id, skills[2].id],
        )

        assert len(selected) == MAX_SELECTED_SKILLS == 3
        assert [item["id"] for item in selected] == [short.id, skills[0].id, skills[1].id]
        assert selected[0]["instructions"] == "只写对白。"
        assert selected[1]["instructions"] == skills[0].instructions
        assert selected[2]["instructions"] == skills[1].instructions
        assert len(selected[1]["instructions"]) == 50_000
        assert len(selected[2]["instructions"]) == 50_000

        section = "\n".join(
            MessageManager(project_id=str(project.id), user_id=str(user.id))._build_selected_skill_section(
                selected, False
            )
        )
        assert skills[0].instructions in section
        assert skills[1].instructions in section
        assert "分段读取" not in section

    async def test_process_stream_ignores_foreign_and_inactive_selected_skill_ids(
        self,
        mock_agent_service,
        test_user_with_project,
        db_session: Session,
        mock_workflow_stream,
    ):
        """别人的技能、停用技能、不存在的 ID 一律静默忽略。"""
        service, _ = mock_agent_service

        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        other = User(
            email="agent_service_other@example.com",
            username="agentserviceother",
            hashed_password=hash_password("password123"),
            email_verified=True,
            is_active=True,
        )
        db_session.add(other)
        db_session.commit()

        foreign = UserSkill(user_id=other.id, name="别人的技能", instructions="偷看", is_active=True)
        inactive = UserSkill(user_id=user.id, name="停用技能", instructions="停用", is_active=False)
        db_session.add(foreign)
        db_session.add(inactive)
        db_session.commit()

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_workflow_stream()

            events = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="帮我处理这一段",
                    session=db_session,
                    selected_skill_ids=[foreign.id, inactive.id, "no-such-id"],
                )
            ]

        state = mock_workflow.call_args.args[0]
        prompt = f"{state['system_prompt']}\n{state['user_message']}"
        assert "## 用户本条消息指定技能" not in prompt
        assert "偷看" not in prompt
        assert self._skill_matched_payloads(events) == []

    async def test_process_stream_resolves_added_skill_by_added_id(
        self,
        mock_agent_service,
        test_user_with_project,
        db_session: Session,
        mock_workflow_stream,
    ):
        """已添加的公共技能用 GET /skills 返回的 UserAddedSkill.id 选择，按自定义名称注入。"""
        service, _ = mock_agent_service

        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        public_skill = PublicSkill(
            name="氛围渲染器",
            description="强化氛围和情绪",
            instructions="优先写环境与感官细节。",
            tags="[]",
            status="approved",
        )
        db_session.add(public_skill)
        db_session.commit()
        db_session.refresh(public_skill)

        added = UserAddedSkill(
            user_id=user.id,
            public_skill_id=public_skill.id,
            custom_name="阴影编织者",
            is_active=True,
        )
        db_session.add(added)
        db_session.commit()

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_workflow_stream()

            events = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="帮我把这场戏写得更阴冷",
                    session=db_session,
                    selected_skill_ids=[added.id],
                )
            ]

        prompt = mock_workflow.call_args.args[0]["user_message"]
        assert "## 用户本条消息指定技能" in prompt
        assert "### 阴影编织者" in prompt
        assert "优先写环境与感官细节。" in prompt
        assert self._skill_matched_payloads(events) == [
            {"skill_id": public_skill.id, "skill_name": "阴影编织者", "matched_trigger": "selected"},
        ]

    async def test_selected_skills_share_three_distinct_skill_cap_with_skill_tools(
        self,
        mock_agent_service,
        test_user_with_project,
        db_session: Session,
        mock_workflow_stream,
    ):
        """显式 selected_skills 预登记进 req_ctx.skill_content_budget：全请求合计最多 3 个不同技能，但已选技能仍允许读资源与加载。"""
        from agent.tools.mcp_tools import load_skill, read_skill_resource

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        u1 = UserSkill(user_id=user.id, name="自建一", instructions="方法一", is_active=True)
        u2 = UserSkill(user_id=user.id, name="自建二", instructions="方法二", is_active=True)
        u3 = UserSkill(user_id=user.id, name="自建三", instructions="方法三", is_active=True)
        u4 = UserSkill(user_id=user.id, name="自建四", instructions="方法四", is_active=True)
        pub = PublicSkill(
            name="官方技能",
            description="官方",
            instructions="官方方法",
            status="approved",
            source="official",
        )
        db_session.add_all([u1, u2, u3, u4, pub])
        db_session.commit()
        added = UserAddedSkill(user_id=user.id, public_skill_id=pub.id, is_active=True)
        db_session.add(added)
        db_session.add(SkillResource(public_skill_id=pub.id, path="references/guide.md", content="官方参考", size=12))
        db_session.add(SkillResource(user_skill_id=u1.id, path="examples/sample.md", content="范例一", size=9))
        db_session.add(SkillResource(user_skill_id=u4.id, path="references/four.md", content="参考四", size=9))
        db_session.commit()

        # 场景 A：显式选择 3 个技能（含用 added.id 选中的官方技能）→ 拦下第 4 个，但允许对已选技能调用 read_skill_resource / load_skill
        tool_results_a: dict[str, dict] = {}

        async def workflow_a(state, **_kwargs):
            req_ctx = state["request_context"]
            # 在测试 DB session 上执行工具验证同一 req_ctx.skill_content_budget 门禁
            req_ctx.session = db_session
            req_ctx.create_session_func = None
            # 先尝试加载第 4 个未选技能：即便之前没调用过任何技能工具，也必须因 3 个已选技能预占名额而被立即拦截
            tool_results_a["load_u4"] = json.loads(
                (await load_skill({"name": "自建四"}, request_context=req_ctx))["content"][0]["text"]
            )
            tool_results_a["res_u4"] = json.loads(
                (await read_skill_resource({"name": "自建四", "path": "references/four.md"}, request_context=req_ctx))["content"][0]["text"]
            )
            # 已选中的 3 个技能照常允许 read_skill_resource / load_skill
            tool_results_a["res_pub"] = json.loads(
                (await read_skill_resource({"name": "官方技能", "path": "references/guide.md"}, request_context=req_ctx))["content"][0]["text"]
            )
            tool_results_a["res_u1"] = json.loads(
                (await read_skill_resource({"name": u1.id, "path": "examples/sample.md"}, request_context=req_ctx))["content"][0]["text"]
            )
            tool_results_a["load_u2"] = json.loads(
                (await load_skill({"name": "自建二"}, request_context=req_ctx))["content"][0]["text"]
            )
            async for ev in mock_workflow_stream():
                yield ev

        with patch("agent.service.run_loop_agent_streaming", side_effect=workflow_a):
            _ = [
                ev
                async for ev in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="用这三个技能写",
                    session=db_session,
                    selected_skill_ids=[added.id, u1.id, u2.id],
                )
            ]

        assert tool_results_a["res_pub"]["status"] == "success"
        assert tool_results_a["res_pub"]["data"]["content"] == "官方参考"
        assert tool_results_a["res_u1"]["status"] == "success"
        assert tool_results_a["res_u1"]["data"]["content"] == "范例一"
        assert tool_results_a["load_u2"]["status"] == "success"
        assert tool_results_a["load_u4"]["status"] == "error"
        assert "3" in tool_results_a["load_u4"]["error"] and "自建四" in tool_results_a["load_u4"]["error"]
        assert tool_results_a["res_u4"]["status"] == "error"
        assert "3" in tool_results_a["res_u4"]["error"] and "自建四" in tool_results_a["res_u4"]["error"]

        # 场景 B：显式选择 1 个技能 → 还可再通过工具加载 2 个不同技能，第 3 个新技能（总第 4 个）被拦下
        tool_results_b: dict[str, dict] = {}

        async def workflow_b(state, **_kwargs):
            req_ctx = state["request_context"]
            req_ctx.session = db_session
            req_ctx.create_session_func = None
            tool_results_b["load_u2"] = json.loads(
                (await load_skill({"name": "自建二"}, request_context=req_ctx))["content"][0]["text"]
            )
            tool_results_b["load_u3"] = json.loads(
                (await load_skill({"name": "自建三"}, request_context=req_ctx))["content"][0]["text"]
            )
            # 此时 u1(已选) + u2 + u3 = 3 个：尚未对 u1 调过工具时，尝试第 4 个技能 u4 也必须被拦下
            tool_results_b["load_u4"] = json.loads(
                (await load_skill({"name": "自建四"}, request_context=req_ctx))["content"][0]["text"]
            )
            # 已选中的 u1 仍可读取资源
            tool_results_b["res_u1"] = json.loads(
                (await read_skill_resource({"name": "自建一", "path": "examples/sample.md"}, request_context=req_ctx))["content"][0]["text"]
            )
            async for ev in mock_workflow_stream():
                yield ev

        with patch("agent.service.run_loop_agent_streaming", side_effect=workflow_b):
            _ = [
                ev
                async for ev in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="先用一个技能",
                    session=db_session,
                    selected_skill_ids=[u1.id],
                )
            ]

        assert tool_results_b["load_u2"]["status"] == "success"
        assert tool_results_b["load_u3"]["status"] == "success"
        assert tool_results_b["res_u1"]["status"] == "success"
        assert tool_results_b["load_u4"]["status"] == "error"
        assert "3" in tool_results_b["load_u4"]["error"] and "自建四" in tool_results_b["load_u4"]["error"]

    async def test_process_stream_without_user_id(
        self, mock_agent_service, test_user_with_project, db_session: Session, mock_workflow_stream
    ):
        """Test processing message without user_id (no history saved)."""
        service, mock_context_assembler = mock_agent_service

        project = test_user_with_project["project"]

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_workflow_stream()

            events = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=None,  # No user_id
                message="Hello from anonymous",
                session=db_session,
            ):
                events.append(event)

            # Should still get response
            assert len(events) > 0

    async def test_process_stream_with_tool_calls(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """Tool results should be associated by tool_use_id instead of append-order."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, mock_context_assembler = mock_agent_service

        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        async def mock_stream_with_tools():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "Creating file..."})
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={
                    "id": "tool-1",
                    "name": "create_file",
                    "status": "complete",
                    "input": {"title": "第一章"},
                },
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={
                    "id": "tool-2",
                    "name": "query_files",
                    "status": "complete",
                    "input": {"query": "大纲"},
                },
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={
                    "tool_use_id": "tool-2",
                    "name": "query_files",
                    "result": {"content": [{"type": "text", "text": '{"status": "success"}'}]},
                },
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={
                    "tool_use_id": "tool-1",
                    "name": "create_file",
                    "result": {"content": [{"type": "text", "text": '{"status": "success"}'}]},
                },
            )
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_stream_with_tools()

            events = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="Create a new chapter",
                session=db_session,
            ):
                events.append(event)

            assert len(events) > 0

        chat_session = db_session.exec(
            select(ChatSession)
            .where(ChatSession.project_id == str(project.id), ChatSession.user_id == str(user.id))
            .order_by(desc(ChatSession.updated_at), desc(ChatSession.created_at), desc(ChatSession.id))
        ).first()
        assert chat_session is not None

        latest_assistant = db_session.exec(
            select(ChatMessage)
            .where(ChatMessage.session_id == chat_session.id, ChatMessage.role == "assistant")
            .order_by(desc(ChatMessage.created_at), desc(ChatMessage.id))
        ).first()
        assert latest_assistant is not None
        assert latest_assistant.tool_calls is not None
        tool_calls = json.loads(latest_assistant.tool_calls)
        assert len(tool_calls) == 2

        call_by_id = {call["id"]: call for call in tool_calls}
        assert call_by_id["tool-1"]["name"] == "create_file"
        assert call_by_id["tool-1"]["status"] == "success"
        assert call_by_id["tool-2"]["name"] == "query_files"
        assert call_by_id["tool-2"]["status"] == "success"

    async def test_process_stream_persists_ordered_display_events(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """Persist cross-type display order without duplicating tool payloads."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        async def ordered_stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "before "})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "tool"})
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={
                    "id": "tool-1",
                    "name": "query_files",
                    "input": {"query": "first"},
                    "status": "complete",
                },
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={"tool_use_id": "tool-1", "name": "query_files", "result": {"ok": True}},
            )
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": " after"})
            yield StreamEvent(type=StreamEventType.THINKING, data={"thinking": "plan "})
            yield StreamEvent(type=StreamEventType.THINKING, data={"thinking": "details"})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "final"})
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={
                    "id": "tool-2",
                    "name": "query_files",
                    "input": {"query": "outline"},
                    "status": "complete",
                },
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={
                    "id": "tool-3",
                    "name": "query_files",
                    "input": {"query": "chapter"},
                    "status": "complete",
                },
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={"tool_use_id": "tool-3", "name": "query_files", "result": {"ok": True}},
            )
            yield StreamEvent(
                type=StreamEventType.ITERATION_EXHAUSTED,
                data={
                    "layer": "collaboration",
                    "iterations_used": 3,
                    "max_iterations": 3,
                    "reason": "limit reached",
                    "last_agent": None,
                },
            )
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with patch("agent.service.run_loop_agent_streaming", return_value=ordered_stream()):
            async for _ in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="keep the visible order",
                session=db_session,
            ):
                pass

        latest_assistant = db_session.exec(
            select(ChatMessage)
            .where(ChatMessage.role == "assistant")
            .order_by(desc(ChatMessage.created_at), desc(ChatMessage.id))
        ).first()
        assert latest_assistant is not None
        assert latest_assistant.message_metadata is not None
        metadata = json.loads(latest_assistant.message_metadata)
        assert metadata["display_events"] == [
            {"type": "content", "content": "before tool"},
            {"type": "tool_call", "tool_call_index": 0},
            {"type": "content", "content": " after"},
            {"type": "thinking_content", "content": "plan details"},
            {"type": "content", "content": "final"},
            {"type": "tool_call", "tool_call_index": 1},
            {"type": "tool_call", "tool_call_index": 2},
            {
                "type": "iteration_exhausted",
                "data": {
                    "layer": "collaboration",
                    "iterations_used": 3,
                    "max_iterations": 3,
                    "reason": "limit reached",
                },
            },
        ]
        assert [event for event in metadata["display_events"] if event["type"] == "tool_call"] == [
            {"type": "tool_call", "tool_call_index": 0},
            {"type": "tool_call", "tool_call_index": 1},
            {"type": "tool_call", "tool_call_index": 2},
        ]
        assert all("arguments" not in event and "result" not in event for event in metadata["display_events"])
        serialized_tool_calls = json.loads(latest_assistant.tool_calls or "[]")
        assert len(serialized_tool_calls) == 3
        assert serialized_tool_calls[0]["status"] == "success"
        assert serialized_tool_calls[1]["status"] == "pending"
        assert serialized_tool_calls[2]["status"] == "success"

    async def test_process_stream_persists_control_only_display_timeline(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """A meaningful control timeline must not be discarded as an empty assistant row."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        async def control_only_stream():
            yield StreamEvent(
                type=StreamEventType.ITERATION_EXHAUSTED,
                data={
                    "layer": "collaboration",
                    "iterations_used": 3,
                    "max_iterations": 3,
                    "reason": "limit reached",
                    "last_agent": None,
                },
            )
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with patch(
            "agent.service.run_loop_agent_streaming", return_value=control_only_stream()
        ):
            async for _ in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="route only",
                session=db_session,
            ):
                pass

        latest_assistant = db_session.exec(
            select(ChatMessage)
            .where(ChatMessage.role == "assistant")
            .order_by(desc(ChatMessage.created_at), desc(ChatMessage.id))
        ).first()
        assert latest_assistant is not None
        assert latest_assistant.content == ""
        assert json.loads(latest_assistant.message_metadata or "{}")["display_events"] == [
            {
                "type": "iteration_exhausted",
                "data": {
                    "layer": "collaboration",
                    "iterations_used": 3,
                    "max_iterations": 3,
                    "reason": "limit reached",
                },
            }
        ]

    @pytest.mark.parametrize("layer", ["empty_file_correction", "tool_call"])
    async def test_process_stream_keeps_unfinished_file_card_facts_for_live_and_reload(
        self, mock_agent_service, test_user_with_project, db_session: Session, layer
    ):
        """空文件补不成 / 工具调用轮数耗尽时还有空文件的状态卡：SSE 与落库（状态卡 + 时间线）都带上
        未写完 / 已撤销的文件（只有 id 与标题）。"""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        async def unfinished_stream():
            yield StreamEvent(
                type=StreamEventType.ITERATION_EXHAUSTED,
                data={
                    "layer": layer,
                    "iterations_used": 2,
                    "max_iterations": 2,
                    "reason": "文件正文补写未完成，且无法安全回滚空文件。请继续对话完成这些文件。",
                    "unfinished_files": [{"file_id": "file-kept", "title": "第一章"}],
                    "rolled_back_files": [{"file_id": "file-removed", "title": "第二章"}],
                    "last_agent": "writer",
                },
            )
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with patch("agent.service.run_loop_agent_streaming", return_value=unfinished_stream()):
            events = [
                event async for event in service.process_stream(
                    project_id=str(project.id), user_id=str(user.id), message="写两章", session=db_session,
                )
            ]

        frame = next(event for event in events if event.startswith("event: iteration_exhausted"))
        data = json.loads(frame.split("data:", 1)[1].strip())
        assert data["layer"] == layer
        assert data["unfinished_files"] == [{"id": "file-kept", "title": "第一章"}]
        assert data["rolled_back_files"] == [{"id": "file-removed", "title": "第二章"}]
        latest_assistant = db_session.exec(
            select(ChatMessage)
            .where(ChatMessage.role == "assistant")
            .order_by(desc(ChatMessage.created_at), desc(ChatMessage.id))
        ).first()
        metadata = json.loads(latest_assistant.message_metadata or "{}")
        card = metadata["status_cards"][0]
        assert card["layer"] == layer
        assert card["unfinishedFiles"] == [{"id": "file-kept", "title": "第一章"}]
        assert card["rolledBackFiles"] == [{"id": "file-removed", "title": "第二章"}]
        timeline = next(event for event in metadata["display_events"] if event["type"] == "iteration_exhausted")
        assert timeline["data"]["unfinished_files"] == [{"id": "file-kept", "title": "第一章"}]

    async def test_process_stream_with_custom_session_id(
        self, mock_agent_service, test_user_with_project, db_session: Session, mock_workflow_stream
    ):
        """Test process_stream can reuse caller-provided session ID."""
        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]
        custom_session_id = "test-session-id-123"

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_workflow_stream()

            events = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="Hello",
                session=db_session,
                session_id=custom_session_id,
            ):
                events.append(event)

        session_started_events = [event for event in events if "event: session_started" in event]
        assert session_started_events, "Expected session_started event"
        assert custom_session_id in session_started_events[0]

    async def test_process_stream_saves_to_resolved_session_even_if_it_becomes_inactive(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """Stream completion should persist to the resolved session, not whichever session is active later."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        target_session = ChatSession(
            id="resolved-session-id",
            user_id=str(user.id),
            project_id=str(project.id),
            title="Resolved session",
            is_active=True,
            message_count=0,
        )
        newer_session = ChatSession(
            user_id=str(user.id),
            project_id=str(project.id),
            title="New active session",
            is_active=False,
            message_count=0,
        )
        db_session.add(target_session)
        db_session.add(newer_session)
        db_session.commit()
        db_session.refresh(target_session)
        db_session.refresh(newer_session)

        async def mock_stream_switching_active_session():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "Draft reply"})
            # Deactivate first, as the app does: one active chat per user+project.
            target_session.is_active = False
            db_session.add(target_session)
            db_session.commit()
            newer_session.is_active = True
            db_session.add(newer_session)
            db_session.commit()
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_stream_switching_active_session()

            async for _ in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="Persist to resolved session",
                session=db_session,
                session_id=target_session.id,
            ):
                pass

        saved_messages = db_session.exec(
            select(ChatMessage)
            .where(ChatMessage.session_id == target_session.id)
            .order_by(desc(ChatMessage.created_at), desc(ChatMessage.id))
        ).all()
        assert len(saved_messages) == 2
        assert {message.role for message in saved_messages} == {"user", "assistant"}
        assert any(message.role == "assistant" and message.content == "Draft reply" for message in saved_messages)

        newer_session_messages = db_session.exec(
            select(ChatMessage).where(ChatMessage.session_id == newer_session.id)
        ).all()
        assert newer_session_messages == []

    async def test_process_stream_pg_offload_branch_initializes_message_manager_before_save(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """PostgreSQL offload branch should still save history successfully."""
        from agent.core.workflow_events import StreamEvent, StreamEventType
        from agent.loop.history import LoopHistory
        from agent.loop.turn_context import LoopTurnContext

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        async def mock_stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "hello"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with (
            patch("agent.service.should_offload_session_work", return_value=True),
            patch.object(service, "_resolve_or_create_chat_session_id_sync", return_value="sess-offload"),
            patch.object(
                service,
                "_prepare_loop_turn_sync",
                return_value=(LoopHistory(), LoopTurnContext(), [], "system prompt"),
            ) as prepare,
            patch("agent.service.run_loop_agent_streaming", return_value=mock_stream()),
            patch("agent.service.MessageManager.save_messages", new=AsyncMock(return_value="assistant-msg-offload")),
        ):
            events: list[str] = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="hello",
                session=db_session,
            ):
                events.append(event)

        prepare.assert_called_once()
        assert any("event: done" in event for event in events)
        assert not any("event: error" in event for event in events)

    async def test_process_stream_folds_tool_payloads_before_bounding_oversize_history(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """When compaction is unavailable, the run first folds old tool payloads and sends the folded history."""
        from agent.core.workflow_events import StreamEvent, StreamEventType
        from agent.loop.history import LoopHistory
        from agent.loop.turn_context import LoopTurnContext

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]
        history_items = [
            {"role": "user", "content": "read the old chapter"},
            {"type": "function_call_output", "call_id": "old-read", "output": "x" * 100_000},
        ]
        folded_items = [{"role": "user", "content": "read the old chapter"}]
        captured: dict[str, object] = {}

        async def workflow(state, **_kwargs):
            captured["history_items"] = state["history_items"]
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "done"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with (
            patch.object(
                service,
                "_prepare_loop_turn",
                return_value=(
                    LoopHistory(items=history_items, last_prompt_tokens=900_000),
                    LoopTurnContext(),
                    [],
                    "system prompt",
                ),
            ),
            patch("agent.service.should_compact", return_value=False),
            patch("agent.service.effective_history_provider_tokens", return_value=900_000),
            patch(
                "agent.runtime.guards.intra_run_trimmer.IntraRunToolOutputTrimmer.trim_items",
                return_value=folded_items,
            ),
            patch("agent.service.run_loop_agent_streaming", side_effect=workflow),
        ):
            events = [
                event
                async for event in service.process_stream(
                    project_id=project.id,
                    user_id=user.id,
                    message="continue",
                    session=db_session,
                )
            ]

        assert captured["history_items"] == folded_items
        assert any("event: done" in event for event in events)

    async def test_process_stream_persists_stop_reason_and_usage_metadata(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """Assistant chat message should persist model stop_reason/usage metadata."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        async def mock_stream_with_usage():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "Answer"})
            yield StreamEvent(
                type=StreamEventType.MESSAGE_END,
                data={
                    "stop_reason": "end_turn",
                    "usage": {
                        "input_tokens": 111,
                        "output_tokens": 222,
                    },
                },
            )

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_stream_with_usage()

            async for _ in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="hello",
                session=db_session,
            ):
                pass

        stmt = (
            select(ChatMessage)
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(ChatSession.project_id == str(project.id))
            .where(ChatMessage.role == "assistant")
            .order_by(desc(ChatMessage.created_at))
        )
        latest_assistant = db_session.exec(stmt).first()
        assert latest_assistant is not None
        assert latest_assistant.message_metadata is not None

        metadata = json.loads(latest_assistant.message_metadata)
        assert metadata["stop_reason"] == "end_turn"
        assert metadata["usage"]["input_tokens"] == 111
        assert metadata["usage"]["output_tokens"] == 222

    @pytest.mark.parametrize("mutation", [None, False, True])
    async def test_process_stream_keeps_confirmed_mutation_after_history_save(
        self, mock_agent_service, test_user_with_project, db_session: Session, mutation
    ):
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        async def stream():
            result = {"status": "success", "data": {"edits_applied": 1}}
            if mutation is not None:
                result["mutation_applied"] = mutation
            yield StreamEvent(type=StreamEventType.TOOL_RESULT, data={"name": "edit_file", "result": result})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "Completed"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with patch("agent.service.run_loop_agent_streaming", return_value=stream()):
            events = [event async for event in service.process_stream(
                project_id=project.id, user_id=user.id, message="Continue", session=db_session,
            )]

        done = [json.loads(event.split("data:", 1)[1]) for event in events if "event: done" in event]
        assert len(done) == 1
        assert done[0]["file_mutated"] is (mutation is True)
        assert db_session.get(ChatMessage, done[0]["assistant_message_id"]) is not None

    @pytest.mark.parametrize("has_assistant_payload", [False, True])
    async def test_confirmed_mutation_does_not_emit_done_when_history_save_fails(
        self, mock_agent_service, test_user_with_project, db_session: Session,
        has_assistant_payload: bool,
    ):
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        stream_started = False

        async def stream():
            nonlocal stream_started
            stream_started = True
            yield StreamEvent(type=StreamEventType.TOOL_RESULT, data={"name": "edit_file", "result": {"status": "success", "mutation_applied": True}})
            if has_assistant_payload:
                yield StreamEvent(type=StreamEventType.TEXT, data={"text": "Completed"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        # Empty-assistant runs append user-only history through an independent
        # Session; nonempty runs use the async MessageManager save boundary.
        import agent.service as agent_service_mod

        orig_create_session = agent_service_mod.create_session

        def _fail_history_create_session():
            if stream_started:
                raise RuntimeError("db unavailable")
            return orig_create_session()

        failure_target = (
            "agent.service.MessageManager.save_messages"
            if has_assistant_payload else "agent.service.create_session"
        )
        failure = (
            AsyncMock(side_effect=RuntimeError("db unavailable"))
            if has_assistant_payload else MagicMock(side_effect=_fail_history_create_session)
        )
        with patch("agent.service.run_loop_agent_streaming", return_value=stream()), patch(
            failure_target, new=failure,
        ):
            events = [event async for event in service.process_stream(
                project_id=project.id, user_id=user.id, message="Continue", session=db_session,
            )]

        failure.assert_called()
        assert any("event: error" in event for event in events)
        assert not any("event: done" in event for event in events)

    async def test_process_stream_emits_done_with_persisted_assistant_message_id(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """Done event should be delayed until history save succeeds and include the assistant message ID."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        async def mock_stream_with_status_card():
            yield StreamEvent(
                type=StreamEventType.ITERATION_EXHAUSTED,
                data={
                    "layer": "collaboration",
                    "iterations_used": 12,
                    "max_iterations": 12,
                    "reason": "达到最大协作轮次",
                },
            )
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow:
            mock_workflow.return_value = mock_stream_with_status_card()

            events: list[str] = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="继续写",
                session=db_session,
            ):
                events.append(event)

        done_events = [event for event in events if "event: done" in event]
        assert len(done_events) == 1
        done_payload = json.loads(done_events[0].split("data:", 1)[1].strip())
        assert done_payload["assistant_message_id"]

        saved_assistant = db_session.get(ChatMessage, done_payload["assistant_message_id"])
        assert saved_assistant is not None
        assert saved_assistant.message_metadata is not None
        metadata = json.loads(saved_assistant.message_metadata)
        assert metadata["status_cards"][0]["type"] == "iteration_exhausted"
        assert metadata["status_cards"][0]["reason"] == "达到最大协作轮次"
        assert metadata["display_events"] == [
            {
                "type": "iteration_exhausted",
                "data": {
                    "layer": "collaboration",
                    "iterations_used": 12,
                    "max_iterations": 12,
                    "reason": "达到最大协作轮次",
                },
            }
        ]

    async def test_process_stream_emits_error_without_done_when_history_save_fails(
        self, mock_agent_service, test_user_with_project, db_session: Session, mock_workflow_stream
    ):
        """A failed history save must not emit done before the error reaches the client."""
        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        with patch("agent.service.run_loop_agent_streaming") as mock_workflow, patch(
            "agent.service.MessageManager.save_messages",
            new=AsyncMock(side_effect=RuntimeError("db unavailable")),
        ):
            mock_workflow.return_value = mock_workflow_stream()

            events: list[str] = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="hello",
                session=db_session,
            ):
                events.append(event)

        assert any("event: error" in event for event in events)
        assert not any("event: done" in event for event in events)

    async def test_process_stream_saves_partial_history_on_workflow_error(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """Stream error events should persist partial history for recovery, but NOT emit done."""
        from agent.core.round_outcome import RunOutcome
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        from agent.stream_adapter import create_stream_adapter as real_create_stream_adapter

        created_adapters = []

        def tracking_create_stream_adapter(*args, **kwargs):
            adapter = real_create_stream_adapter(*args, **kwargs)
            created_adapters.append(adapter)
            return adapter

        async def mock_error_stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "partial reply"})
            created_adapters[-1]._note_body_saved("saved-file", 12)
            created_adapters[-1]._note_save_unconfirmed("failed-file")
            yield StreamEvent(type=StreamEventType.ERROR, data={"error": "workflow failed"})

        outcome = RunOutcome()
        with (
            patch("agent.service.run_loop_agent_streaming") as mock_workflow,
            patch("agent.service.create_stream_adapter", side_effect=tracking_create_stream_adapter),
        ):
            mock_workflow.return_value = mock_error_stream()

            events: list[str] = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="hello",
                session=db_session,
                run_outcome=outcome,
            ):
                events.append(event)
                if "event: error" in event:
                    assert outcome.saved_file_word_counts == {"saved-file": 12, "failed-file": None}

        assert any("event: error" in event for event in events)
        assert not any("event: done" in event for event in events)

        session_started_events = [event for event in events if "event: session_started" in event]
        assert session_started_events, "Expected session_started event"
        session_started_payload = json.loads(session_started_events[0].split("data:", 1)[1].strip())
        persisted_messages = db_session.exec(
            select(ChatMessage).where(ChatMessage.session_id == session_started_payload["session_id"])
        ).all()
        # Partial history is saved for recovery on next turn
        assert len(persisted_messages) == 2
        assert any(m.role == "user" and m.content == "hello" for m in persisted_messages)
        assert any(m.role == "assistant" and m.content == "partial reply" for m in persisted_messages)
        partial_assistant = next(m for m in persisted_messages if m.role == "assistant")
        assert await outcome.wait_message_id(0.1) == partial_assistant.id
        # Single-segment text-only reply omits duplicate display_events (content column holds it).
        assert "display_events" not in json.loads(partial_assistant.message_metadata or "{}")

    async def test_process_stream_settles_in_flight_capture_before_reporting_an_exception(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """工作流抛异常时与取消路径一样先补存进行中的 <file> 正文，再交回字数与消息 id。"""
        from agent.core.round_outcome import RunOutcome
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        async def mock_failing_stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "partial reply"})
            raise RuntimeError("provider dropped the stream")

        outcome = RunOutcome()
        settle = AsyncMock(return_value={"in-flight": 7})
        with (
            patch("agent.service.run_loop_agent_streaming") as mock_workflow,
            patch("agent.stream_adapter.StreamAdapter.settle_aborted_capture", new=settle),
            patch("agent.stream_adapter.StreamAdapter.get_saved_file_word_counts", return_value={}),
        ):
            mock_workflow.return_value = mock_failing_stream()

            events: list[str] = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="hello",
                session=db_session,
                run_outcome=outcome,
            ):
                events.append(event)
                if "event: error" in event:
                    assert outcome.saved_file_word_counts == {"in-flight": 7}

        assert any("event: error" in event for event in events)
        settle.assert_awaited_once()

    async def test_process_stream_schedules_background_cleanup_on_cancellation(
        self, mock_agent_service, test_user_with_project, db_session: Session, caplog
    ):
        """Cancellation should schedule steering cleanup instead of awaiting it inline."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        started = asyncio.Event()

        async def mock_slow_stream():
            started.set()
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "partial"})
            await asyncio.sleep(3600)

        async def consume():
            async for _event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="cancel me",
                session=db_session,
            ):
                pass

        with (
            patch("agent.service.run_loop_agent_streaming", return_value=mock_slow_stream()),
            patch("agent.service.cleanup_steering_queue_async", new=AsyncMock()) as mock_cleanup,
            patch.object(service, "_schedule_background_cleanup") as mock_schedule_cleanup,
        ):
            def _consume_cleanup_coro(coro, **_kwargs):
                coro.close()

            mock_schedule_cleanup.side_effect = _consume_cleanup_coro
            with caplog.at_level(logging.INFO, logger="agent.service"):
                task = asyncio.create_task(consume())
                await wait_for_stream_start(started, task)
                await asyncio.sleep(0)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

        mock_cleanup.assert_not_awaited()
        descriptions = [
            kwargs["description"] for _args, kwargs in mock_schedule_cleanup.call_args_list
        ]
        assert "cleanup_steering_queue_async" in descriptions
        # Cancellation also schedules the partial-history save in the background.
        assert "save_partial_history_after_cancellation" in descriptions
        completion_logs = [
            record for record in caplog.records
            if record.name == "agent.service" and record.message == "Agent process_stream cancelled"
        ]
        assert len(completion_logs) == 1
        assert completion_logs[0].levelno == logging.INFO

    async def test_process_stream_persists_partial_history_on_cancellation(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """Cancellation must still persist the user message + partial assistant reply."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        started = asyncio.Event()

        run_usage = {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15}

        async def mock_slow_stream():
            yield StreamEvent(
                type=StreamEventType.MESSAGE_END,
                data={"stop_reason": "tool_use", "usage": run_usage},
            )
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "partial reply"})
            started.set()
            await asyncio.sleep(3600)

        events: list[str] = []

        async def consume():
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="cancel me please",
                session=db_session,
            ):
                events.append(event)

        def _fresh_session():
            return Session(db_session.get_bind())

        with (
            patch("agent.service.run_loop_agent_streaming", return_value=mock_slow_stream()),
            patch("agent.service.create_session", side_effect=_fresh_session),
        ):
            task = asyncio.create_task(consume())
            await wait_for_stream_start(started, task)
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            session_started_events = [e for e in events if "event: session_started" in e]
            assert session_started_events, "Expected session_started event"
            session_id = json.loads(
                session_started_events[0].split("data:", 1)[1].strip()
            )["session_id"]

            # The save runs as a background task with an independent session;
            # poll until it lands (rollback releases this session's read txn).
            saved_messages: list[ChatMessage] = []
            for _ in range(100):
                await asyncio.sleep(0.05)
                db_session.rollback()
                saved_messages = db_session.exec(
                    select(ChatMessage).where(ChatMessage.session_id == session_id)
                ).all()
                if len(saved_messages) >= 2:
                    break

        assert len(saved_messages) == 2
        assert any(
            m.role == "user" and m.content == "cancel me please" for m in saved_messages
        )
        assert any(
            m.role == "assistant" and m.content == "partial reply" for m in saved_messages
        )
        partial_assistant = next(m for m in saved_messages if m.role == "assistant")
        # Single-segment text-only partial reply omits duplicate display_events.
        assert "display_events" not in json.loads(partial_assistant.message_metadata or "{}")
        # Usage already accumulated before the cancel is kept.
        assert json.loads(partial_assistant.message_metadata or "{}")["usage"] == run_usage

    async def test_process_stream_persists_unconsumed_steering_before_cleanup(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """流结束时队列里仍未消费的 steering 必须随本轮历史落库，
        不能被 cleanup 静默删除（POST /steer 已经向用户确认 queued）。"""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        def fake_workflow(writing_state, **_kwargs):
            async def _stream():
                # 模拟用户在生成期间通过 POST /agent/steer 入队，而工作流
                # 全程没有任何消费点取走它（单迭代 quick 工作流的真实形态）
                from agent.core.steering import get_steering_queue_for_user_async

                queue = await get_steering_queue_for_user_async(
                    writing_state["session_id"], str(user.id)
                )
                await queue.add("生成中途的引导：改成第一人称")
                yield StreamEvent(type=StreamEventType.TEXT, data={"text": "正文"})
                yield StreamEvent(
                    type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"}
                )

            return _stream()

        with patch(
            "agent.service.run_loop_agent_streaming", side_effect=fake_workflow
        ):
            events: list[str] = []
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="写一段",
                session=db_session,
            ):
                events.append(event)

        session_started_events = [e for e in events if "event: session_started" in e]
        assert session_started_events, "Expected session_started event"
        session_id = json.loads(
            session_started_events[0].split("data:", 1)[1].strip()
        )["session_id"]

        db_session.rollback()
        persisted = db_session.exec(
            select(ChatMessage).where(ChatMessage.session_id == session_id)
        ).all()
        assert any(
            m.role == "user" and m.content == "生成中途的引导：改成第一人称"
            for m in persisted
        ), "未消费的 steering 消息必须持久化为用户消息"

    async def test_process_stream_cancellation_persists_queued_steering(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """取消路径同样不能丢弃已入队未消费的 steering：后台保存任务先 drain
        队列再落库，cleanup 在保存完成后才删除队列。"""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        started = asyncio.Event()

        def fake_workflow(writing_state, **_kwargs):
            async def _stream():
                from agent.core.steering import get_steering_queue_for_user_async

                queue = await get_steering_queue_for_user_async(
                    writing_state["session_id"], str(user.id)
                )
                await queue.add("取消前入队的引导")
                yield StreamEvent(type=StreamEventType.TEXT, data={"text": "部分内容"})
                started.set()
                await asyncio.sleep(3600)

            return _stream()

        events: list[str] = []

        async def consume():
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="取消我",
                session=db_session,
            ):
                events.append(event)

        def _fresh_session():
            return Session(db_session.get_bind())

        with (
            patch("agent.service.run_loop_agent_streaming", side_effect=fake_workflow),
            patch("agent.service.create_session", side_effect=_fresh_session),
        ):
            task = asyncio.create_task(consume())
            await wait_for_stream_start(started, task)
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            session_started_events = [e for e in events if "event: session_started" in e]
            assert session_started_events, "Expected session_started event"
            session_id = json.loads(
                session_started_events[0].split("data:", 1)[1].strip()
            )["session_id"]

            steering_rows: list[ChatMessage] = []
            for _ in range(100):
                await asyncio.sleep(0.05)
                db_session.rollback()
                steering_rows = [
                    m
                    for m in db_session.exec(
                        select(ChatMessage).where(ChatMessage.session_id == session_id)
                    ).all()
                    if m.role == "user" and m.content == "取消前入队的引导"
                ]
                if steering_rows:
                    break

        assert steering_rows, "取消时已入队未消费的 steering 必须先落库再清理队列"

    async def test_cancellation_during_history_save_does_not_duplicate_history(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """取消恰好落在 save_messages 的工作线程期间：线程照样提交完整历史，
        补偿保存必须等它的真实结果，不能把同一轮再写一遍。"""
        from agent.core.message_manager import MessageManager
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        bind = db_session.get_bind()
        worker_started = threading.Event()
        allow_commit = threading.Event()
        real_save_with_session = MessageManager._save_messages_with_session

        async def mock_stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "完整回复"})
            yield StreamEvent(
                type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"}
            )

        async def fake_save_messages(self, session, *args, **kwargs):
            # 复刻 PG 路径：save_messages 走 asyncio.to_thread，工作线程一旦
            # 启动就无法取消，awaiting 侧抛 CancelledError 也照样提交。
            def _commit_in_worker():
                worker_started.set()
                allow_commit.wait(5)
                with Session(bind) as worker_session:
                    return real_save_with_session(self, worker_session, *args, **kwargs)

            return await asyncio.to_thread(_commit_in_worker)

        events: list[str] = []

        async def consume():
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="保存中途取消",
                session=db_session,
            ):
                events.append(event)

        scheduled: list[asyncio.Task] = []
        real_schedule = service._schedule_background_cleanup

        def _tracking_schedule(coro, **kwargs):
            task = real_schedule(coro, **kwargs)
            scheduled.append(task)
            return task

        with (
            patch("agent.service.run_loop_agent_streaming", return_value=mock_stream()),
            patch("agent.service.create_session", side_effect=lambda: Session(bind)),
            patch.object(MessageManager, "save_messages", new=fake_save_messages),
            patch.object(
                service, "_schedule_background_cleanup", side_effect=_tracking_schedule
            ),
        ):
            task = asyncio.create_task(consume())
            for _ in range(500):
                if worker_started.is_set():
                    break
                await asyncio.sleep(0.01)
            assert worker_started.is_set(), "落库工作线程未启动，测试前置条件不成立"

            task.cancel()
            allow_commit.set()
            with pytest.raises(asyncio.CancelledError):
                await task

            # 等所有后台任务（补偿保存 + 队列清理）跑完再断言，避免竞态假绿
            if scheduled:
                await asyncio.gather(*scheduled, return_exceptions=True)

            session_started_events = [e for e in events if "event: session_started" in e]
            assert session_started_events, "Expected session_started event"
            session_id = json.loads(
                session_started_events[0].split("data:", 1)[1].strip()
            )["session_id"]

            db_session.rollback()
            # 测试 session 是 expire_on_commit=False，process_stream 在进入工作流
            # 前会提交请求级 session；之后若没有新事务，rollback() 是空操作、不会
            # 让 identity map 失效，get(ChatSession) 可能拿到 message_count=0 的旧对象。
            db_session.expire_all()
            persisted = db_session.exec(
                select(ChatMessage).where(ChatMessage.session_id == session_id)
            ).all()

        user_rows = [m for m in persisted if m.role == "user"]
        assistant_rows = [m for m in persisted if m.role == "assistant"]
        assert len(user_rows) == 1, (
            f"整轮历史必须恰好落库一次（不重复、不丢失）: {[m.content for m in user_rows]}"
        )
        assert len(assistant_rows) == 1, "assistant 消息必须恰好落库一次"
        assert assistant_rows[0].content == "完整回复"

        chat_session = db_session.get(ChatSession, session_id)
        assert chat_session is not None
        assert chat_session.message_count == 2, "message_count 被重复累加"

    async def test_cancellation_falls_back_to_partial_save_when_history_save_fails(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """落库任务自身失败时，取消路径仍要补偿保存，不能因为「已尝试保存」就丢历史。"""
        from agent.core.message_manager import MessageManager
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        bind = db_session.get_bind()
        worker_started = threading.Event()
        allow_fail = threading.Event()

        async def mock_stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "部分回复"})
            yield StreamEvent(
                type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"}
            )

        async def failing_save_messages(self, session, *args, **kwargs):
            def _fail_in_worker():
                worker_started.set()
                allow_fail.wait(5)
                raise RuntimeError("db unavailable")

            return await asyncio.to_thread(_fail_in_worker)

        events: list[str] = []

        async def consume():
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="落库失败后取消",
                session=db_session,
            ):
                events.append(event)

        scheduled: list[asyncio.Task] = []
        real_schedule = service._schedule_background_cleanup

        def _tracking_schedule(coro, **kwargs):
            task = real_schedule(coro, **kwargs)
            scheduled.append(task)
            return task

        with (
            patch("agent.service.run_loop_agent_streaming", return_value=mock_stream()),
            patch("agent.service.create_session", side_effect=lambda: Session(bind)),
            patch.object(MessageManager, "save_messages", new=failing_save_messages),
            patch.object(
                service, "_schedule_background_cleanup", side_effect=_tracking_schedule
            ),
        ):
            task = asyncio.create_task(consume())
            for _ in range(500):
                if worker_started.is_set():
                    break
                await asyncio.sleep(0.01)
            assert worker_started.is_set(), "落库工作线程未启动，测试前置条件不成立"

            task.cancel()
            allow_fail.set()
            with pytest.raises(asyncio.CancelledError):
                await task

            if scheduled:
                await asyncio.gather(*scheduled, return_exceptions=True)

            session_started_events = [e for e in events if "event: session_started" in e]
            assert session_started_events, "Expected session_started event"
            session_id = json.loads(
                session_started_events[0].split("data:", 1)[1].strip()
            )["session_id"]

            db_session.rollback()
            persisted = db_session.exec(
                select(ChatMessage).where(ChatMessage.session_id == session_id)
            ).all()

        assert any(
            m.role == "user" and m.content == "落库失败后取消" for m in persisted
        ), "落库失败 + 取消时必须补偿保存用户消息"
        assert any(
            m.role == "assistant" and m.content == "部分回复" for m in persisted
        ), "落库失败 + 取消时必须补偿保存已生成内容"


@pytest.mark.unit
class TestAgentServiceHelpers:
    """Tests for helper methods and utilities."""

    def test_get_agent_service_singleton(self):
        """Test that get_agent_service returns singleton instance."""
        with patch("agent.service.get_context_assembler"):
            import agent.service as service_module
            from agent.service import get_agent_service

            # Reset singleton
            service_module._service = None

            service1 = get_agent_service()
            service2 = get_agent_service()

            assert service1 is service2  # Same instance

            # Clean up
            service_module._service = None


@pytest.mark.integration
class TestProcessStreamRunHeartbeatAndReport:
    """生成期间周期续期会话持有；结束后停止心跳；运行摘要写入 run_report。"""

    async def test_heartbeat_runs_during_generation_and_stops_after(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]
        beats: list[tuple[str, str]] = []

        async def fake_heartbeat(session_id, run_id):
            beats.append((session_id, run_id))

        async def slow_workflow():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "第一段"})
            await asyncio.sleep(0.2)
            yield StreamEvent(
                type=StreamEventType.MESSAGE_END,
                data={"stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 5}},
            )

        run_report: dict = {}
        with (
            patch("agent.service.run_loop_agent_streaming", return_value=slow_workflow()),
            patch("agent.service._RUN_HEARTBEAT_INTERVAL_S", 0.03),
            patch("agent.service.heartbeat_steering_run_async", side_effect=fake_heartbeat),
        ):
            events = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="写第一段",
                    session=db_session,
                    run_report=run_report,
                )
            ]
            beats_at_end = len(beats)
            await asyncio.sleep(0.1)

        assert any("event: done" in event for event in events)
        assert beats_at_end >= 2
        assert len({run_id for _, run_id in beats}) == 1
        # 生成结束、持有释放后心跳不再继续。
        assert len(beats) == beats_at_end
        assert run_report["model"]
        assert run_report["input_tokens"] == 10
        assert run_report["output_tokens"] == 5
        assert run_report["stop_reason"] == "end_turn"
        assert "model_calls" in run_report and "llm_duration_ms" in run_report
        preparation = run_report["stage_timings"]["prepare_context"]
        assert preparation["count"] == 1 and preparation["total_ms"] >= 0
        assert preparation["error_count"] == 0
        assert run_report["first_tool_started_ms"] is None
        assert run_report["first_body_persisted_ms"] is None


@pytest.mark.integration
class TestStoppedRoundHistory:
    """作者停止 / 断线的一轮：落库真实的停止原因、空轮也留一条助手消息、交回消息 id；
    重试一条没得到回复的消息时复用它，不再多一条一样的用户消息。"""

    async def test_stopped_round_without_output_still_saves_an_assistant_row(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        from agent.core.round_outcome import RunOutcome

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]
        started = asyncio.Event()

        async def thinking_forever():
            started.set()
            await asyncio.sleep(3600)
            yield  # pragma: no cover - never reached

        run_outcome = RunOutcome()
        events: list[str] = []

        async def consume():
            async for event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="写第一章",
                session=db_session,
                run_outcome=run_outcome,
            ):
                events.append(event)

        def _fresh_session():
            return Session(db_session.get_bind())

        with (
            patch("agent.service.run_loop_agent_streaming", return_value=thinking_forever()),
            patch("agent.service.create_session", side_effect=_fresh_session),
        ):
            task = asyncio.create_task(consume())
            await wait_for_stream_start(started, task)
            # 路由层先写停止原因再取消（见 api/agent.py）。
            run_outcome.stop_kind = "user_stopped"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            message_id = await run_outcome.wait_message_id(5.0)

        assert message_id is not None
        db_session.rollback()
        assistant = db_session.get(ChatMessage, message_id)
        assert assistant.role == "assistant"
        assert assistant.content == ""
        assert json.loads(assistant.message_metadata)["stop_reason"] == "user_stopped"
        rows = db_session.exec(
            select(ChatMessage).where(ChatMessage.session_id == assistant.session_id)
        ).all()
        assert sorted(row.role for row in rows) == ["assistant", "user"]

    async def test_stopped_loop_round_saves_a_loop_row_that_replays_with_the_interrupted_note(
        self, test_user_with_project, db_session: Session
    ):
        """单循环 agent（生产默认）被作者停止：补存的行带引擎标记与停止原因，下一轮回放时注明没做完。"""
        from agent.core.output_truncation import INTERRUPTED_ROUND_NOTES
        from agent.core.round_outcome import RunOutcome
        from agent.core.workflow_events import StreamEvent, StreamEventType
        from agent.loop.history import load_loop_history
        from agent.service import AgentService

        # 单循环 agent 用真实的上下文解析器渲染本轮请求上下文。
        service = AgentService()
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]
        started = asyncio.Event()

        async def loop_partial_then_hang(_state, **_kwargs):
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "合成的半段回复"})
            started.set()
            await asyncio.sleep(3600)

        run_outcome = RunOutcome()

        async def consume():
            async for _event in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="写第一章",
                session=db_session,
                run_outcome=run_outcome,
            ):
                pass

        def _fresh_session():
            return Session(db_session.get_bind())

        with (
            patch("agent.service.run_loop_agent_streaming", side_effect=loop_partial_then_hang),
            patch("agent.service.create_session", side_effect=_fresh_session),
        ):
            task = asyncio.create_task(consume())
            await wait_for_stream_start(started, task)
            run_outcome.stop_kind = "user_stopped"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            message_id = await run_outcome.wait_message_id(5.0)

        assert message_id is not None
        db_session.rollback()
        assistant = db_session.get(ChatMessage, message_id)
        metadata = json.loads(assistant.message_metadata)
        assert metadata["engine"] == "loop"
        assert metadata["stop_reason"] == "user_stopped"
        assert metadata.get("routing") is None
        history = load_loop_history(
            db_session,
            project_id=str(project.id),
            user_id=str(user.id),
            chat_session_id=assistant.session_id,
        )
        contents = [item.get("content") for item in history.items]
        assert contents[0] == "写第一章"
        assert "合成的半段回复" in contents
        assert contents[-1] == INTERRUPTED_ROUND_NOTES["user_stopped"]

    async def test_retrying_an_unanswered_message_reuses_it(
        self, mock_agent_service, test_user_with_project, db_session: Session, mock_workflow_stream
    ):
        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]
        chat = ChatSession(user_id=user.id, project_id=project.id, message_count=1)
        db_session.add(chat)
        db_session.commit()
        # 上一次请求出错：只落库了用户消息，没有回复。
        db_session.add(ChatMessage(session_id=chat.id, role="user", content="写第一章"))
        db_session.commit()

        def _fresh_session():
            return Session(db_session.get_bind())

        with patch("agent.service.create_session", side_effect=_fresh_session):
            _ = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="写第一章",
                    session=db_session,
                    session_id=chat.id,
                    metadata={"retry_unanswered": True},
                )
            ]

        db_session.rollback()
        rows = db_session.exec(
            select(ChatMessage).where(ChatMessage.session_id == chat.id).order_by(ChatMessage.created_at)
        ).all()
        assert [(row.role, row.content) for row in rows] == [
            ("user", "写第一章"),
            ("assistant", "Hello World"),
        ]

    async def test_retry_flag_never_drops_a_message_that_was_answered(
        self, mock_agent_service, test_user_with_project, db_session: Session, mock_workflow_stream
    ):
        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]
        chat = ChatSession(user_id=user.id, project_id=project.id, message_count=2)
        db_session.add(chat)
        db_session.commit()
        db_session.add(ChatMessage(session_id=chat.id, role="user", content="写第一章"))
        db_session.commit()
        db_session.add(ChatMessage(session_id=chat.id, role="assistant", content="第一章写好了。"))
        db_session.commit()

        def _fresh_session():
            return Session(db_session.get_bind())

        with patch("agent.service.create_session", side_effect=_fresh_session):
            _ = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="写第一章",
                    session=db_session,
                    session_id=chat.id,
                    metadata={"retry_unanswered": True},
                )
            ]

        db_session.rollback()
        users = db_session.exec(
            select(ChatMessage).where(ChatMessage.session_id == chat.id, ChatMessage.role == "user")
        ).all()
        assert len(users) == 2

    async def test_process_stream_drops_post_file_blank_segments_without_touching_markdown_or_file_body(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """Issue #413 (#2): </file> trailing newlines must not leave blank display_events or leading blank lines."""
        from agent.core.workflow_events import StreamEvent, StreamEventType
        from models import File

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        char_one = File(project_id=project.id, title="角色甲", file_type="character", content="")
        char_two = File(project_id=project.id, title="角色乙", file_type="character", content="")
        db_session.add_all([char_one, char_two])
        db_session.commit()

        file_one_body = "　　第一行全角缩进。\r\n\r\n　　第二段保留 CRLF。"
        file_two_body = "【小标题】\n- 条目一\n\n- 条目二"
        summary_part_1 = "三份角色档案已建在角色目录。\r\n"
        summary_part_2 = "\r\n"
        summary_part_3 = "    code_example = 1\r\n\r\n　　结尾段落。"

        def _fresh_session():
            return Session(db_session.get_bind())

        async def batch_create_stream():
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={"id": "c1", "name": "create_file", "input": {"title": "角色甲"}, "status": "complete"},
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={
                    "tool_use_id": "c1",
                    "name": "create_file",
                    "result": {
                        "status": "success",
                        "mutation_applied": True,
                        "data": {
                            "id": char_one.id,
                            "title": "角色甲",
                            "file_type": "character",
                            "content": "",
                            "updated_at": char_one.updated_at.isoformat(),
                        },
                    },
                },
            )
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": f"<file>\n{file_one_body}</file>\n\n"})
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={"id": "c2", "name": "create_file", "input": {"title": "角色乙"}, "status": "complete"},
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={
                    "tool_use_id": "c2",
                    "name": "create_file",
                    "result": {
                        "status": "success",
                        "mutation_applied": True,
                        "data": {
                            "id": char_two.id,
                            "title": "角色乙",
                            "file_type": "character",
                            "content": "",
                            "updated_at": char_two.updated_at.isoformat(),
                        },
                    },
                },
            )
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": f"<file>\n{file_two_body}</file>\n\n"})
            yield StreamEvent(type=StreamEventType.THINKING, data={"thinking": "核对两份档案已保存"})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "\n\n" + summary_part_1})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": summary_part_2})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": summary_part_3})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with (
            patch("agent.service.run_loop_agent_streaming", return_value=batch_create_stream()),
            patch("agent.service.create_session", side_effect=_fresh_session),
            patch("database.create_session", side_effect=_fresh_session),
            patch("database.is_postgres", True),
        ):
            async for _ in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="创建两份角色档案",
                session=db_session,
            ):
                pass

        db_session.expire_all()
        assert db_session.get(File, char_one.id).content == file_one_body
        assert db_session.get(File, char_two.id).content == file_two_body

        latest_assistant = db_session.exec(
            select(ChatMessage)
            .where(ChatMessage.role == "assistant")
            .order_by(desc(ChatMessage.created_at), desc(ChatMessage.id))
        ).first()
        assert latest_assistant is not None
        expected_summary = summary_part_1 + summary_part_2 + summary_part_3
        assert latest_assistant.content == expected_summary
        metadata = json.loads(latest_assistant.message_metadata or "{}")
        assert metadata["display_events"] == [
            {"type": "tool_call", "tool_call_index": 0},
            {"type": "tool_call", "tool_call_index": 1},
            {"type": "thinking_content", "content": "核对两份档案已保存"},
            {"type": "content", "content": expected_summary},
        ]

    async def test_process_stream_does_not_persist_empty_assistant_when_only_whitespace_text_emitted(
        self, mock_agent_service, test_user_with_project, db_session: Session
    ):
        """Issue #413 (#2): a stream emitting only whitespace TEXT chunks must not save a blank assistant row."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        def _fresh_session():
            return Session(db_session.get_bind())

        async def whitespace_only_stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "\n\n"})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "\r\n  \n"})
            yield StreamEvent(type=StreamEventType.ERROR, data={"error": "upstream interrupted"})

        with (
            patch("agent.service.run_loop_agent_streaming", return_value=whitespace_only_stream()),
            patch("agent.service.create_session", side_effect=_fresh_session),
        ):
            events = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="建档中断",
                    session=db_session,
                )
            ]

        session_started = next(e for e in events if "event: session_started" in e)
        session_id = json.loads(session_started.split("data:", 1)[1].strip())["session_id"]
        db_session.expire_all()
        rows = db_session.exec(select(ChatMessage).where(ChatMessage.session_id == session_id)).all()
        assert [(row.role, row.content) for row in rows] == [("user", "建档中断")]
        assert db_session.get(ChatSession, session_id).message_count == 1

    @pytest.mark.parametrize(
        ("chunks", "expected"),
        [
            (["甲", "\n", "乙"], "甲\n乙"),
            (["甲", "\t", "乙"], "甲\t乙"),
            (["甲", "\r\n", "乙"], "甲\r\n乙"),
            (["甲", "\n\n\n", "乙"], "甲\n\n\n乙"),
        ],
    )
    async def test_process_stream_preserves_internal_whitespace_across_non_content_events(
        self,
        mock_agent_service,
        test_user_with_project,
        db_session: Session,
        chunks: list[str],
        expected: str,
    ):
        """Ordinary content runs separated by non-content events must concatenate verbatim."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]

        def _fresh_session():
            return Session(db_session.get_bind())

        async def interleaved_stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": chunks[0]})
            yield StreamEvent(type=StreamEventType.THINKING, data={"thinking": "step 1"})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": chunks[1]})
            yield StreamEvent(type=StreamEventType.THINKING, data={"thinking": "step 2"})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": chunks[2]})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with (
            patch("agent.service.run_loop_agent_streaming", return_value=interleaved_stream()),
            patch("agent.service.create_session", side_effect=_fresh_session),
        ):
            events = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="逐字保留测试",
                    session=db_session,
                )
            ]

        done = [json.loads(event.split("data:", 1)[1]) for event in events if "event: done" in event]
        assert len(done) == 1
        db_session.expire_all()
        saved = db_session.get(ChatMessage, done[0]["assistant_message_id"])
        assert saved is not None
        assert saved.content == expected

    async def test_process_stream_absorbs_adjacent_post_file_blank_while_keeping_prior_prose_break(
        self,
        mock_agent_service,
        test_user_with_project,
        db_session: Session,
    ):
        """Post-file_content_end whitespace between files is dropped, while prose before and after keeps its break."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]
        char_one = File(project_id=project.id, title="甲", content="", file_type="character")
        char_two = File(project_id=project.id, title="乙", content="", file_type="character")
        db_session.add_all([char_one, char_two])
        db_session.commit()
        db_session.refresh(char_one)
        db_session.refresh(char_two)

        def _fresh_session():
            return Session(db_session.get_bind())

        async def stream():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "先建档案："})
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={"id": "p1", "name": "create_file", "input": {"title": "甲"}, "status": "complete"},
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={
                    "tool_use_id": "p1",
                    "name": "create_file",
                    "result": {
                        "status": "success",
                        "mutation_applied": True,
                        "data": {
                            "id": char_one.id,
                            "title": "甲",
                            "file_type": "character",
                            "content": "",
                            "updated_at": char_one.updated_at.isoformat(),
                        },
                    },
                },
            )
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n甲设定\n</file>\n\n"})
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={"id": "p2", "name": "create_file", "input": {"title": "乙"}, "status": "complete"},
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={
                    "tool_use_id": "p2",
                    "name": "create_file",
                    "result": {
                        "status": "success",
                        "mutation_applied": True,
                        "data": {
                            "id": char_two.id,
                            "title": "乙",
                            "file_type": "character",
                            "content": "",
                            "updated_at": char_two.updated_at.isoformat(),
                        },
                    },
                },
            )
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n乙设定\n</file>\n\n两份档案已建好。"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with (
            patch("agent.service.run_loop_agent_streaming", return_value=stream()),
            patch("agent.service.create_session", side_effect=_fresh_session),
            patch("database.create_session", side_effect=_fresh_session),
            patch("database.is_postgres", True),
        ):
            events = [
                event
                async for event in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="建两份设定",
                    session=db_session,
                )
            ]

        done = [json.loads(event.split("data:", 1)[1]) for event in events if "event: done" in event]
        assert len(done) == 1
        db_session.expire_all()
        saved = db_session.get(ChatMessage, done[0]["assistant_message_id"])
        assert saved is not None
        assert saved.content == "先建档案：\n\n两份档案已建好。"
        metadata = json.loads(saved.message_metadata or "{}")
        assert metadata["display_events"] == [
            {"type": "content", "content": "先建档案："},
            {"type": "tool_call", "tool_call_index": 0},
            {"type": "tool_call", "tool_call_index": 1},
            {"type": "content", "content": "两份档案已建好。"},
        ]

    @pytest.mark.asyncio
    async def test_process_stream_slims_query_files_over_sse_but_persists_full_content_for_replay(
        self, mock_agent_service, test_user_with_project, db_session
    ):
        """SSE omits multi-KB query_files content while persisted ChatMessage.tool_calls retains full content for loop/history replay."""
        from agent.core.workflow_events import StreamEvent, StreamEventType

        service, _ = mock_agent_service
        project = test_user_with_project["project"]
        user = test_user_with_project["user"]
        heavy_body = "整章长篇正文。" * 600

        async def stream():
            yield StreamEvent(
                type=StreamEventType.TOOL_USE,
                data={
                    "id": "call-qf-1",
                    "name": "query_files",
                    "input": {"id": "ch-1"},
                    "status": "complete",
                },
            )
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                data={
                    "tool_use_id": "call-qf-1",
                    "name": "query_files",
                    "result": {
                        "status": "success",
                        "data": [
                            {
                                "id": "ch-1",
                                "title": "第1章",
                                "file_type": "draft",
                                "word_count": 4200,
                                "content_length": len(heavy_body),
                                "content": heavy_body,
                                "content_preview": heavy_body[:200],
                            }
                        ],
                    },
                },
            )
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "已经读完第1章。"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        with patch("agent.service.run_loop_agent_streaming", return_value=stream()):
            sse_frames = [
                frame
                async for frame in service.process_stream(
                    project_id=str(project.id),
                    user_id=str(user.id),
                    message="读第1章",
                    session=db_session,
                )
            ]

        tool_result_frames = [f for f in sse_frames if "event: tool_result" in f]
        assert len(tool_result_frames) == 1
        assert "整章长篇正文" not in tool_result_frames[0]
        sse_payload = json.loads(tool_result_frames[0].split("data:", 1)[1])
        assert sse_payload["data"] == [
            {
                "id": "ch-1",
                "title": "第1章",
                "file_type": "draft",
                "word_count": 4200,
                "content_length": len(heavy_body),
            }
        ]

        done_payload = json.loads([f for f in sse_frames if "event: done" in f][0].split("data:", 1)[1])
        saved = db_session.get(ChatMessage, done_payload["assistant_message_id"])
        assert saved is not None
        persisted_calls = json.loads(saved.tool_calls or "[]")
        # P0-2: oversized query_files (> 4,000 chars) is slimmed at persist time with content_sha256 + archived_note.
        from services.features.file_version_service import content_sha256

        assert "content" not in persisted_calls[0]["result"][0]
        assert persisted_calls[0]["result"][0]["content_sha256"] == content_sha256(heavy_body)
        assert persisted_calls[0]["result"][0]["archived_note"]
