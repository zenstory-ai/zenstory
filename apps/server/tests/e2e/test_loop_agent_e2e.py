"""单循环 agent 的真实链路：HTTP → AgentService → loop engine → native runner → StreamAdapter → 落库 / 计费。

只替换 native runner 的模型流客户端（FailoverStreamClient）；不调用任何付费模型。
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from agent.runtime import runner as native_runner
from agent.runtime.types import ResponseDone, ResponseStarted, TextDelta
from models import ChatMessage, File, Project, User
from services.core.auth_service import hash_password

pytestmark = pytest.mark.e2e

_ALLOWED_DISPLAY_TYPES = {"content", "thinking_content", "tool_call", "iteration_exhausted"}


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for chunk in text.split("\n\n"):
        name, payload = "", {}
        for line in chunk.splitlines():
            if line.startswith("event:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                payload = json.loads(line.split(":", 1)[1].strip())
        if name:
            events.append((name, payload))
    return events


@dataclass
class _Turn:
    text: str = ""
    tool_calls: tuple[tuple[str, str, dict], ...] = ()
    prompt_tokens: int = 1200
    cached_tokens: int = 200
    error: BaseException | None = None
    exceeds_max_turns: bool = False


class _FakeRun:
    """一次 native run 的脚本替身：按给定 turn 列表吐 ProviderStreamEvent。"""

    served_model = "synthetic-model"
    served_provider_name = "synthetic"
    served_key_slot = "primary"
    unrecovered_provider_error = None
    last_response_output_capped = False
    last_response_stop_basis = "completed"

    def __init__(self, turns: list[_Turn], *, captured: list[dict] | None = None):
        self._turns = list(turns)
        self._captured = captured
        self._turn_idx = 0

    def take_call_timing(self):
        return None

    def take_thinking_before_answer(self):
        return None

    async def stream_turn(self, turn_input):
        self._turn_idx += 1
        if self._captured is not None and self._turn_idx == 1:
            self._captured.append(
                {
                    "system_prompt": turn_input.system_prompt,
                    "input": list(turn_input.items),
                }
            )
        if not self._turns:
            yield ResponseDone(output_items=[])
            return
        turn = self._turns.pop(0)
        if turn.error is not None:
            raise turn.error
        if turn.exceeds_max_turns:
            native_runner.AGENT_TOOL_CALL_MAX_ITERATIONS = self._turn_idx
        yield ResponseStarted()
        if turn.text:
            yield TextDelta(delta=turn.text)
        output_items: list[dict] = []
        if turn.text:
            output_items.append(
                {
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": turn.text, "annotations": []}],
                }
            )
        for call_id, name, args in turn.tool_calls:
            output_items.append(
                {
                    "type": "function_call",
                    "call_id": call_id,
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                    "status": "completed",
                }
            )
        usage = SimpleNamespace(
            input_tokens=turn.prompt_tokens,
            output_tokens=40,
            total_tokens=turn.prompt_tokens + 40,
            input_tokens_details=SimpleNamespace(cached_tokens=turn.cached_tokens),
        )
        yield ResponseDone(output_items=output_items, usage=usage)


async def _user_project(client: AsyncClient, db_session: Session, username: str) -> tuple[User, str, Project]:
    user = User(
        username=username,
        email=f"{username}@example.com",
        hashed_password=hash_password("password123"),
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    project = Project(name="Loop Synthetic", owner_id=user.id, project_type="novel")
    db_session.add(project)
    db_session.commit()
    login = await client.post("/api/auth/login", data={"username": username, "password": "password123"})
    assert login.status_code == 200
    return user, login.json()["access_token"], project


@pytest.fixture
def loop_db(monkeypatch, db_session):
    """服务与工具自己开的 session 落在测试库上。"""
    import database

    engine = db_session.get_bind()
    monkeypatch.setattr(database, "create_session", lambda: Session(engine))
    monkeypatch.setattr("agent.service.create_session", lambda: Session(engine))
    monkeypatch.setattr("agent.runtime.usage_metering.schedule_llm_usage_record", lambda *_a, **_k: None)
    return engine


@contextlib.contextmanager
def _patched_runs(runs: list[_FakeRun], captured: list[dict]):
    pending = list(runs)
    original_max_turns = native_runner.AGENT_TOOL_CALL_MAX_ITERATIONS

    def make_client(*_args, **_kwargs):
        native_runner.AGENT_TOOL_CALL_MAX_ITERATIONS = original_max_turns
        run = pending.pop(0)
        run._captured = captured
        return run

    with (
        patch("agent.runtime.runner.FailoverStreamClient", side_effect=make_client),
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="synthetic-model")),
    ):
        try:
            yield
        finally:
            native_runner.AGENT_TOOL_CALL_MAX_ITERATIONS = original_max_turns


def _input_text(captured_input: list) -> str:
    return "\n".join(str(item.get("content") or "") for item in captured_input if isinstance(item, dict))


@pytest.mark.asyncio
async def test_loop_round_persists_loop_shaped_row_injects_attachments_and_charges(
    client: AsyncClient, db_session: Session, writing_prompt_configs, loop_db
):
    from models.material_models import Character, Novel

    user, token, project = await _user_project(client, db_session, "loop_round_synthetic")
    focus = File(project_id=project.id, user_id=user.id, title="第1章 雨夜", content="合成正文：灯塔在雨里亮着。", file_type="draft")
    attached = File(project_id=project.id, user_id=user.id, title="人物：守灯人", content="合成设定：守灯人左手有旧伤。", file_type="character")
    novel = Novel(user_id=user.id, title="合成素材书")
    db_session.add_all([focus, attached, novel])
    db_session.commit()
    character = Character(novel_id=novel.id, name="合成素材人物", description="合成素材描述：总在黄昏出现。")
    db_session.add(character)
    db_session.commit()

    captured: list[dict] = []
    run = _FakeRun(
        [
            _Turn(
                text="我先看一下设定。",
                tool_calls=(("call-q", "read_files", {"ids": [attached.id]}),),
                prompt_tokens=2000,
                cached_tokens=100,
            ),
            _Turn(
                text="第1章已经对照设定检查过，没有需要改的地方。",
                prompt_tokens=4321,
                cached_tokens=100,
            ),
        ]
    )
    with _patched_runs([run], captured):
        response = await client.post(
            "/api/v1/agent/stream",
            json={
                "project_id": project.id,
                "message": "检查第1章和设定是否一致",
                "selected_text": "合成选区：灯塔",
                "metadata": {
                    "current_file_id": focus.id,
                    "attached_file_ids": [attached.id],
                    "text_quotes": [{"text": "合成引用：雨一直下", "fileId": focus.id, "fileTitle": "第1章 雨夜"}],
                    "attached_library_materials": [
                        {"novel_id": novel.id, "entity_type": "characters", "entity_id": character.id}
                    ],
                    # 旧客户端仍可能带生成模式：照常接受，单循环 agent 不读它。
                    "generation_mode": "quality",
                },
            },
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    events = _parse_sse(response.text)
    names = [name for name, _ in events]
    assert not set(names) & {"router_thinking", "router_decided", "agent_selected", "handoff", "workflow_complete"}
    assert names.count("done") == 1 and "error" not in names
    assert [name for name, _ in events if name == "quota_refunded"] == []

    # 模型输入：附加文件、焦点文件、引用、素材库条目、选区都在本轮消息里；系统提示是 loop 的那一份。
    [call] = captured
    assert "handoff_to_agent" not in call["system_prompt"] and "## 工作方式" in call["system_prompt"]
    text = _input_text(call["input"])
    for snippet in ("合成正文：灯塔在雨里亮着。", "合成设定：守灯人左手有旧伤。", "合成引用：雨一直下", "合成素材描述：总在黄昏出现。", "合成选区：灯塔"):
        assert snippet in text
    assert call["input"][-1]["role"] == "user"
    assert call["input"][-1]["content"].endswith("合成选区：灯塔")

    [row] = db_session.exec(
        select(ChatMessage).where(ChatMessage.role == "assistant", ChatMessage.content.contains("检查过"))
    ).all()
    metadata = json.loads(row.message_metadata)
    assert metadata["engine"] == "loop"
    assert metadata["prompt_tokens"] == 4321
    assert "routing" not in metadata and "compaction" not in metadata
    assert {event["type"] for event in metadata["display_events"]} <= _ALLOWED_DISPLAY_TYPES
    assert [event["type"] for event in metadata["display_events"]] == ["content", "tool_call", "content"]
    tool_calls = json.loads(row.tool_calls)
    assert [tc["name"] for tc in tool_calls] == ["read_files"]
    assert metadata["usage"]["cache_read_tokens"] == 200
    done = [payload for name, payload in events if name == "done"][0]
    assert done["assistant_message_id"] == row.id
    assert "no_file_changes" not in done


@pytest.mark.asyncio
async def test_loop_round_without_output_is_refunded(
    client: AsyncClient, db_session: Session, writing_prompt_configs, loop_db
):
    """模型调用直接失败、什么都没产出：error 帧可退还，额度退回（计费规则与图相同）。"""
    from services.quota_service import quota_service

    _user, token, project = await _user_project(client, db_session, "loop_refund_synthetic")

    captured: list[dict] = []
    real_release = quota_service.release_ai_conversation
    with (
        _patched_runs([_FakeRun([_Turn(error=RuntimeError("synthetic provider failure"))])], captured),
        patch.object(quota_service, "release_ai_conversation", side_effect=real_release) as release,
    ):
        response = await client.post(
            "/api/v1/agent/stream",
            json={"project_id": project.id, "message": "写第一章"},
            headers={"Authorization": f"Bearer {token}"},
        )
    events = _parse_sse(response.text)
    names = [name for name, _ in events]
    assert "error" in names and "done" not in names
    [error] = [payload for name, payload in events if name == "error"]
    assert error["refundable"] is True
    release.assert_called_once()
    assert names.count("quota_refunded") == 1


@pytest.mark.asyncio
async def test_loop_tool_turn_exhaustion_card_has_no_agent_and_bills_as_runaway(
    client: AsyncClient, db_session: Session, writing_prompt_configs, loop_db
):
    """工具轮数耗尽：沿用 tool_call 层的暂停卡（失控停止，没有写入就退还），last_agent 为空。"""
    _user, token, project = await _user_project(client, db_session, "loop_turns_synthetic")

    captured: list[dict] = []
    exhausted_run = _FakeRun(
        [
            _Turn(
                text="还在查资料。",
                tool_calls=(("call-1", "search_files", {"query": "第1章"}),),
                exceeds_max_turns=True,
            )
        ]
    )
    with _patched_runs([exhausted_run], captured):
        response = await client.post(
            "/api/v1/agent/stream",
            json={"project_id": project.id, "message": "把所有章节都检查一遍"},
            headers={"Authorization": f"Bearer {token}"},
        )
    events = _parse_sse(response.text)
    [card] = [payload for name, payload in events if name == "iteration_exhausted"]
    assert card["layer"] == "tool_call"
    assert card.get("last_agent") in (None, "")
    assert "Agent" not in card["reason"]
    row = db_session.exec(
        select(ChatMessage).where(ChatMessage.role == "assistant", ChatMessage.content.contains("还在查资料"))
    ).one()
    metadata = json.loads(row.message_metadata)
    assert metadata["stop_reason"] == "max_turns_exceeded"
    assert {event["type"] for event in metadata["display_events"]} <= _ALLOWED_DISPLAY_TYPES


_COMPACTION_E2E_THRESHOLD = 15_000
# 超过阈值 15k 的真实冷回放助手正文（约 13.3k 历史 token + ~6k 系统提示与工具 schema ≈ 19.3k > 15k）；
# 压缩为短摘要后总输入回落至 ~6.1k <= 15k，下一轮不再重复触发压缩。
_LARGE_CH1_REPLY = "第1章写好了。" + ("雾港钟声响起，主角阿岚踏上青石阶。" * 1_200)


def _seed_loop_session(db_session: Session, user: User, project: Project, *, prompt_tokens: int):
    """一个已有两轮单循环对话的活跃会话（含真实冷回放体积以跨越压缩阈值）。"""
    from datetime import datetime, timedelta

    from models import ChatSession

    chat = ChatSession(user_id=user.id, project_id=project.id, title="loop", is_active=True)
    db_session.add(chat)
    db_session.commit()
    base = datetime(2026, 11, 1, 8, 0, 0)
    rows = []
    for index, (role, content) in enumerate([
        ("user", "合成要求一：主角叫阿岚"),
        ("assistant", "记下了。"),
        ("user", "合成要求二：写第1章"),
        ("assistant", _LARGE_CH1_REPLY),
    ]):
        metadata = None
        if role == "assistant":
            metadata = json.dumps({
                "engine": "loop",
                "display_events": [{"type": "content", "content": content}],
                "prompt_tokens": prompt_tokens,
            }, ensure_ascii=False)
        row = ChatMessage(session_id=chat.id, role=role, content=content,
                          created_at=base + timedelta(seconds=index), message_metadata=metadata)
        db_session.add(row)
        rows.append(row)
    db_session.commit()
    return chat, rows


def _summary_completion(content: str, finish_reason: str = "stop"):
    return (
        SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason)],
            usage=SimpleNamespace(prompt_tokens=3000, completion_tokens=80, total_tokens=3080, prompt_tokens_details=None),
        ),
        SimpleNamespace(name="synthetic", model="synthetic-model"),
    )


@pytest.mark.asyncio
async def test_compaction_between_turns_is_persisted_and_rebuilds_the_next_turn(
    client: AsyncClient, db_session: Session, writing_prompt_configs, loop_db, monkeypatch
):
    from unittest.mock import AsyncMock

    from agent.loop.prompts import SUMMARY_PREFIX

    monkeypatch.setattr("config.agent_runtime.AGENT_LOOP_COMPACT_AT_TOKENS", _COMPACTION_E2E_THRESHOLD)
    user, token, project = await _user_project(client, db_session, "loop_compaction_synthetic")
    chat, rows = _seed_loop_session(db_session, user, project, prompt_tokens=19_000)

    captured: list[dict] = []
    runs_list = [
        _FakeRun([_Turn(text="第2章写好了。", prompt_tokens=800)]),
        _FakeRun([_Turn(text="第3章写好了。", prompt_tokens=900)]),
    ]
    summarize = AsyncMock(return_value=_summary_completion("合成交接摘要：主角阿岚，第1章已完成。"))
    with _patched_runs(runs_list, captured), patch("agent.core.llm_failover.acreate_chat_completion", summarize):
        first = await client.post(
            "/api/v1/agent/stream",
            json={"project_id": project.id, "message": "写第2章", "session_id": chat.id},
            headers={"Authorization": f"Bearer {token}"},
        )
        second = await client.post(
            "/api/v1/agent/stream",
            json={"project_id": project.id, "message": "写第3章", "session_id": chat.id},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert first.status_code == second.status_code == 200
    assert summarize.await_count == 1  # 第二轮冷回放输入已降到阈值以下，不再压缩
    first_events = _parse_sse(first.text)
    # 作者看得到这一步：先是压缩进度，成功后是会话里的「对话已压缩」标记（带摘要），都在回复之前。
    first_names = [name for name, _ in first_events]
    assert any(name == "thinking" and payload.get("step") == "history_compaction" for name, payload in first_events)
    assert [payload for name, payload in first_events if name == "history_compacted"][0]["summary"].startswith("合成交接摘要")
    assert first_names.index("history_compacted") < first_names.index("content")
    assert [name for name, _ in first_events].count("done") == 1

    runs = [entry for entry in captured if "input" in entry]
    summary_text = f"{SUMMARY_PREFIX}合成交接摘要：主角阿岚，第1章已完成。"
    first_input = [item.get("content") for item in runs[0]["input"]]
    assert first_input[:3] == ["合成要求一：主角叫阿岚", "合成要求二：写第1章", summary_text]
    assert _LARGE_CH1_REPLY not in first_input
    assert first_input[-1] == "写第2章" or str(first_input[-1]).endswith("写第2章")

    row = db_session.exec(
        select(ChatMessage).where(ChatMessage.role == "assistant", ChatMessage.content == "第2章写好了。")
    ).one()
    metadata = json.loads(row.message_metadata)
    assert metadata["compaction"]["covers_through_message_id"] == rows[-1].id
    assert metadata["compaction"]["summary"].startswith("合成交接摘要")
    assert metadata["compaction"]["kept_author_messages"] == ["合成要求一：主角叫阿岚", "合成要求二：写第1章"]
    # 刷新后在同一位置回放「对话已压缩」标记（摘要读上面的 compaction 记录）。
    assert metadata["display_events"][0] == {"type": "history_compacted", "data": {}}
    assert metadata["prompt_tokens"] == 800
    # 压缩调用的用量计入这一轮的用量展示。
    assert metadata["usage"]["output_tokens"] >= 80

    # 下一轮从库里重建：保留的作者原话 + 摘要 + 压缩点之后的行。
    second_input = [item.get("content") for item in runs[1]["input"]]
    assert second_input[:5] == [
        "合成要求一：主角叫阿岚", "合成要求二：写第1章", summary_text, "写第2章", "第2章写好了。",
    ]


@pytest.mark.asyncio
async def test_compaction_with_empty_summary_keeps_the_full_history(
    client: AsyncClient, db_session: Session, writing_prompt_configs, loop_db, monkeypatch
):
    from unittest.mock import AsyncMock

    monkeypatch.setattr("config.agent_runtime.AGENT_LOOP_COMPACT_AT_TOKENS", _COMPACTION_E2E_THRESHOLD)
    user, token, project = await _user_project(client, db_session, "loop_compaction_empty_synthetic")
    chat, _rows = _seed_loop_session(db_session, user, project, prompt_tokens=19_000)

    captured: list[dict] = []
    summarize = AsyncMock(side_effect=[_summary_completion(""), _summary_completion("半截", "length")])
    with (
        _patched_runs([_FakeRun([_Turn(text="第2章写好了。")])], captured),
        patch("agent.core.llm_failover.acreate_chat_completion", summarize),
    ):
        response = await client.post(
            "/api/v1/agent/stream",
            json={"project_id": project.id, "message": "写第2章", "session_id": chat.id},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    assert summarize.await_count == 2
    [run] = [entry for entry in captured if "input" in entry]
    contents = [item.get("content") for item in run["input"]]
    assert contents[:4] == ["合成要求一：主角叫阿岚", "记下了。", "合成要求二：写第1章", _LARGE_CH1_REPLY]
    row = db_session.exec(
        select(ChatMessage).where(ChatMessage.role == "assistant", ChatMessage.content == "第2章写好了。")
    ).one()
    assert "compaction" not in json.loads(row.message_metadata)
    # 没压缩成：只收起进度，不发、不落库压缩标记。
    assert "event: history_compacted" not in response.text
    assert "history_compaction_skipped" in response.text
    assert all(
        event.get("type") != "history_compacted"
        for event in json.loads(row.message_metadata or "{}").get("display_events", [])
    )


@pytest.mark.asyncio
async def test_skipped_compaction_is_recorded_and_not_retried_every_turn(
    client: AsyncClient, db_session: Session, writing_prompt_configs, loop_db, monkeypatch
):
    """摘要两次都不可用、这一轮的模型调用又失败（没有 assistant 行）：没压缩成的记录写在作者那条消息上，
    下一轮输入没长够就不再付摘要调用。"""
    from unittest.mock import AsyncMock

    from agent.core.message_manager import MessageManager
    from agent.loop.history import (
        estimate_provider_items_tokens,
        estimate_provider_text_tokens,
        estimate_tools_schema_tokens,
        load_loop_history,
    )

    monkeypatch.setattr("config.agent_runtime.AGENT_LOOP_COMPACT_AT_TOKENS", _COMPACTION_E2E_THRESHOLD)
    user, token, project = await _user_project(client, db_session, "loop_compaction_backoff_synthetic")
    chat, _rows = _seed_loop_session(db_session, user, project, prompt_tokens=19_000)

    pre_history = load_loop_history(db_session, project_id=project.id, user_id=user.id, chat_session_id=chat.id)
    system_prompt = MessageManager(project_id=project.id, user_id=user.id).build_system_prompt(
        session=db_session, language="zh", skill_catalog=""
    )
    expected_at_tokens = (
        estimate_provider_items_tokens(pre_history.items)
        + estimate_provider_text_tokens(system_prompt)
        + estimate_tools_schema_tokens()
    )

    captured: list[dict] = []
    runs_list = [
        _FakeRun([_Turn(error=RuntimeError("synthetic provider failure"))]),
        _FakeRun([_Turn(text="第2章写好了。")]),
    ]
    summarize = AsyncMock(side_effect=[_summary_completion(""), _summary_completion("半截", "length")])
    with _patched_runs(runs_list, captured), patch("agent.core.llm_failover.acreate_chat_completion", summarize):
        first = await client.post(
            "/api/v1/agent/stream",
            json={"project_id": project.id, "message": "写第2章", "session_id": chat.id},
            headers={"Authorization": f"Bearer {token}"},
        )
        second = await client.post(
            "/api/v1/agent/stream",
            json={"project_id": project.id, "message": "再写第2章", "session_id": chat.id},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert first.status_code == second.status_code == 200
    assert summarize.await_count == 2  # 只在第一轮试过
    db_session.expire_all()
    user_row = db_session.exec(
        select(ChatMessage).where(ChatMessage.session_id == chat.id, ChatMessage.content == "写第2章")
    ).one()
    skipped = json.loads(user_row.message_metadata)["compaction_skipped"]
    assert skipped["reason"] == "empty_or_truncated_summary"
    assert skipped["at_prompt_tokens"] == expected_at_tokens
    assert skipped["at_prompt_tokens"] > _COMPACTION_E2E_THRESHOLD


@pytest.mark.asyncio
async def test_compaction_survives_a_turn_without_an_assistant_row(
    client: AsyncClient, db_session: Session, writing_prompt_configs, loop_db, monkeypatch
):
    """压缩成功、这一轮的模型调用却失败：压缩点记在作者那条消息上，下一轮直接用它，不再重付摘要。"""
    from unittest.mock import AsyncMock

    from agent.loop.prompts import SUMMARY_PREFIX

    monkeypatch.setattr("config.agent_runtime.AGENT_LOOP_COMPACT_AT_TOKENS", _COMPACTION_E2E_THRESHOLD)
    user, token, project = await _user_project(client, db_session, "loop_compaction_user_row_synthetic")
    chat, _rows = _seed_loop_session(db_session, user, project, prompt_tokens=19_000)

    captured: list[dict] = []
    runs_list = [
        _FakeRun([_Turn(error=RuntimeError("synthetic provider failure"))]),
        _FakeRun([_Turn(text="第2章写好了。")]),
    ]
    summarize = AsyncMock(return_value=_summary_completion("合成交接摘要"))
    with _patched_runs(runs_list, captured), patch("agent.core.llm_failover.acreate_chat_completion", summarize):
        for text in ("写第2章", "再写第2章"):
            response = await client.post(
                "/api/v1/agent/stream",
                json={"project_id": project.id, "message": text, "session_id": chat.id},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert response.status_code == 200

    assert summarize.await_count == 1
    runs = [entry for entry in captured if "input" in entry]
    second_input = [item.get("content") for item in runs[1]["input"]]
    assert f"{SUMMARY_PREFIX}合成交接摘要" in second_input
    assert _LARGE_CH1_REPLY not in second_input
