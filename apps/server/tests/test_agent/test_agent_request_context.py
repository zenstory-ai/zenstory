"""Targeted regression tests for Arch-PR 2: AgentRequestContext + RunContextWrapper.

Covers:
1. End-to-end RunContextWrapper[AgentRequestContext] threading through real
   OpenAI Agents SDK ``Runner.run_streamed`` into FunctionTool.on_invoke_tool,
   RunHooks (on_llm_start / on_llm_end), call_model_input_filter, and
   tool_use_behavior (_stop_run_after_tools).
2. Per-tool short-lived DB Session isolation across concurrent ``asyncio.to_thread``
   worker threads (distinct Session per call, deterministically closed in finally
   even on exception; caller-owned Session reused without closing and rolled back
   on exception when create_session_func is absent).
3. Parallel ``tool_call_scope`` safety under concurrent ``asyncio.gather`` /
   ``asyncio.to_thread`` ``edit_file`` invocations (no UI payload collision or
   cross-contamination across distinct tool_call_ids).
4. Decoupled overdue-file-body policy: ``FailoverChatModel`` has zero coupling to
   ``AgentRequestContext`` and never injects ``tool_choice="none"``, while
   ``tools_adapter`` + ``_stop_run_after_tools`` enforce the guard strictly per
   ``RunContextWrapper[AgentRequestContext]`` without cross-request leakage.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlmodel import Session

from agent.core.workflow_events import StreamEventType
from agent.runtime import (
    ModelTurnInput,
    ResponseDone,
    TextDelta,
    ToolCallDone,
    ToolCallStart,
    ToolExecutor,
)
from agent.runtime import failover_client as failover_client_module
from agent.runtime import runner as runner_module
from agent.tools.tool_context import AgentRequestContext, unwrap_request_context
from models import File, Project, User
from tests.conftest import TestSessionLocal

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _make_usage() -> Any:
    return SimpleNamespace(
        input_tokens=12,
        input_tokens_details=SimpleNamespace(cached_tokens=0, cache_write_tokens=0),
        output_tokens=6,
        output_tokens_details=SimpleNamespace(reasoning_tokens=0),
        total_tokens=18,
    )


class _ScriptedNativeClient:
    """Minimal scripted native model client to drive genuine ``run_native_streaming_agent``."""

    def __init__(self, turns: list[list[dict[str, Any]]]) -> None:
        self._turns = list(turns)
        self.calls: list[ModelTurnInput] = []
        self.served_model = "synthetic-native-model"
        self.served_key_slot = None
        self.unrecovered_provider_error = None
        self.last_response_output_capped = False
        self.last_response_stop_basis = "completed"

    def take_call_timing(self) -> Any:
        return None

    def take_thinking_before_answer(self) -> Any:
        return None

    def stream_turn(self, turn_input: ModelTurnInput) -> AsyncIterator[Any]:
        turn_index = len(self.calls)
        self.calls.append(turn_input)
        output_items = self._turns[turn_index] if turn_index < len(self._turns) else []

        async def _events() -> AsyncIterator[Any]:
            for idx, item in enumerate(output_items):
                if item.get("type") == "message":
                    for part in item.get("content", []):
                        if part.get("type") == "output_text" and part.get("text"):
                            yield TextDelta(part["text"])
                elif item.get("type") == "function_call":
                    yield ToolCallStart(
                        output_index=idx,
                        item_id=str(item.get("id") or f"fc-{idx}"),
                        call_id=item["call_id"],
                        name=item["name"],
                    )
                    yield ToolCallDone(
                        output_index=idx,
                        item_id=str(item.get("id") or f"fc-{idx}"),
                        call_id=item["call_id"],
                        name=item["name"],
                        arguments=item["arguments"],
                    )
            yield ResponseDone(output_items=output_items, usage=_make_usage())

        return _events()


def _make_user_and_project(db_session: Session, tag: str) -> tuple[User, Project]:
    suffix = uuid4().hex[:8]
    user = User(
        email=f"reqctx-{tag}-{suffix}@example.com",
        username=f"reqctx_{tag}_{suffix}",
        hashed_password="hashed",
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    project = Project(name=f"ReqCtx {tag} {suffix}", owner_id=user.id, project_type="novel")
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)
    return user, project


# ---------------------------------------------------------------------------
# 1. End-to-end RunContextWrapper[AgentRequestContext] through real Runner.run_streamed
# ---------------------------------------------------------------------------


async def test_real_sdk_runner_threads_agent_request_context_through_hooks_tools_and_filters(
    db_session: Session,
):
    user, project = _make_user_and_project(db_session, "sdk-e2e")
    chapter = File(
        project_id=project.id,
        title="第一章 初雪",
        file_type="draft",
        content="雪落了一整夜，灯还亮着。",
    )
    db_session.add(chapter)
    db_session.commit()
    db_session.refresh(chapter)

    req_ctx = AgentRequestContext(
        session=None,
        user_id=user.id,
        project_id=project.id,
        session_id="sess-sdk-e2e",
        create_session_func=TestSessionLocal,
        current_agent="loop",
        read_snapshots={},
    )

    scripted_model = _ScriptedNativeClient(
        turns=[
            [
                {
                    "id": "fc-1",
                    "call_id": "call-sdk-read-1",
                    "name": "read_files",
                    "arguments": json.dumps({"ids": [chapter.id]}),
                    "type": "function_call",
                    "status": "completed",
                }
            ],
            [
                {
                    "id": "msg-2",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "已读取第一章。", "annotations": []}],
                }
            ],
        ]
    )

    observed_filter_contexts: list[AgentRequestContext | None] = []
    orig_prepare_call = runner_module._TurnBudgetController.prepare_call

    def _spy_prepare_call(self, transcript_items, *, instructions_chars=0):
        observed_filter_contexts.append(self._request_context)
        return orig_prepare_call(self, transcript_items, instructions_chars=instructions_chars)

    state: dict[str, Any] = {
        "user_message": "读第一章",
        "messages": [],
        "system_prompt": "synthetic system",
        "project_id": project.id,
        "user_id": user.id,
        "session_id": "sess-sdk-e2e",
        "request_context": req_ctx,
    }
    with (
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="synthetic-native-model")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
        patch.object(runner_module._TurnBudgetController, "prepare_call", _spy_prepare_call),
    ):
        events = [
            ev
            async for ev in runner_module.run_native_streaming_agent(
                state,
                agent_type="loop",
                system_prompt="synthetic system",
                request_context=req_ctx,
                model_client=scripted_model,
            )
        ]

    # 1) Both LLM calls ran; reply_seq advanced via RunHooks.on_llm_start(RunContextWrapper[AgentRequestContext]).
    assert len(scripted_model.calls) == 2
    assert req_ctx.pending_empty_file_state._reply_seq == 2

    # 2) call_model_input_filter received RunContextWrapper wrapping the exact same req_ctx.
    assert len(observed_filter_contexts) == 2
    assert all(ctx is req_ctx for ctx in observed_filter_contexts)

    # 3) FunctionTool.on_invoke_tool executed query_files using req_ctx, and on_llm_start promoted pending reads.
    assert req_ctx.has_seen_file(chapter.id) is True

    # 4) Stream emitted tool_use, tool_result, text, and clean end_turn message_end.
    event_types = [ev.type for ev in events]
    assert StreamEventType.TOOL_USE in event_types
    assert StreamEventType.TOOL_RESULT in event_types
    assert StreamEventType.TEXT in event_types
    end_events = [ev for ev in events if ev.type == StreamEventType.MESSAGE_END]
    assert end_events and end_events[-1].data["stop_reason"] == "end_turn"


async def test_real_sdk_runner_stops_on_overdue_file_body_via_run_context_wrapper(db_session: Session):
    """Overdue file body refusal + _stop_run_after_tools work purely through RunContextWrapper."""
    user, project = _make_user_and_project(db_session, "sdk-overdue")
    req_ctx = AgentRequestContext(
        session=None,
        user_id=user.id,
        project_id=project.id,
        session_id="sess-sdk-overdue",
        create_session_func=TestSessionLocal,
        current_agent="loop",
    )
    # Arm a pending empty file at reply_seq=0; the first LLM call increments reply_seq to 1 (> 0 -> overdue).
    req_ctx.set_pending_empty_file("file-pending-1", "第一章")

    scripted_model = _ScriptedNativeClient(
        turns=[
            [
                {
                    "id": "fc-overdue",
                    "call_id": "call-overdue-1",
                    "name": "edit_file",
                    "arguments": '{"id": "file-pending-1", "edits": []}',
                    "type": "function_call",
                    "status": "completed",
                }
            ],
            [
                {
                    "id": "msg-unreachable",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "不应进入第二次模型调用", "annotations": []}],
                }
            ],
        ]
    )

    state: dict[str, Any] = {
        "user_message": "继续",
        "messages": [],
        "system_prompt": "synthetic system",
        "project_id": project.id,
        "user_id": user.id,
        "session_id": "sess-sdk-overdue",
        "request_context": req_ctx,
    }
    with (
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="synthetic-native-model")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
    ):
        events = [
            ev
            async for ev in runner_module.run_native_streaming_agent(
                state,
                agent_type="loop",
                system_prompt="synthetic system",
                request_context=req_ctx,
                model_client=scripted_model,
            )
        ]

    # Hook 5 stopped the native run right after the overdue refusal (never called model turn 2).
    assert len(scripted_model.calls) == 1
    # Never disables/overrides exposed tools (None -> full default tool catalog for prompt-prefix cache stability).
    assert scripted_model.calls[0].tools is None

    tool_results = [ev for ev in events if ev.type == StreamEventType.TOOL_RESULT]
    assert len(tool_results) == 1
    payload = json.loads(tool_results[0].data["result"]["content"][0]["text"])
    assert payload["status"] == "error"
    assert payload["error_type"] == "file_body_pending"


# ---------------------------------------------------------------------------
# 2. Per-tool short-lived DB Session isolation across asyncio.to_thread
# ---------------------------------------------------------------------------


class _TrackingFakeSession:
    def __init__(self, idx: int) -> None:
        self.idx = idx
        self.thread_name = threading.current_thread().name
        self.closed = False
        self.rolled_back = False

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


async def test_session_scope_opens_and_closes_distinct_sessions_across_to_thread_workers():
    created: list[_TrackingFakeSession] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=5)

    def factory() -> _TrackingFakeSession:
        with lock:
            sess = _TrackingFakeSession(len(created))
            created.append(sess)
            return sess

    caller_session = _TrackingFakeSession(999)
    req_ctx = AgentRequestContext(
        session=caller_session,
        user_id="u1",
        project_id="p1",
        session_id="s1",
        create_session_func=factory,
    )

    def worker(should_fail: bool) -> tuple[int, str]:
        with req_ctx.session_scope() as db:
            barrier.wait()
            if should_fail:
                raise RuntimeError("boom inside worker")
            return db.idx, threading.current_thread().name

    res_ok, res_err = await asyncio.gather(
        asyncio.to_thread(worker, False),
        asyncio.to_thread(worker, True),
        return_exceptions=True,
    )

    assert isinstance(res_ok, tuple)
    assert isinstance(res_err, RuntimeError)
    # Two concurrent tool workers got two distinct short-lived sessions.
    assert len(created) == 2
    assert created[0] is not created[1]
    assert created[0] is not caller_session and created[1] is not caller_session
    # Both worker sessions were closed deterministically (even the failing one),
    # and the failing one was rolled back; caller_session was untouched.
    assert all(sess.closed for sess in created)
    assert sum(1 for sess in created if sess.rolled_back) == 1
    assert caller_session.closed is False
    assert caller_session.rolled_back is False


def test_session_scope_reuses_injected_session_without_closing_when_no_factory():
    caller_session = _TrackingFakeSession(42)
    req_ctx = AgentRequestContext(
        session=caller_session,
        user_id="u1",
        project_id="p1",
        session_id="s1",
        create_session_func=None,
    )

    with req_ctx.session_scope() as db:
        assert db is caller_session
    assert caller_session.closed is False
    assert caller_session.rolled_back is False

    with pytest.raises(ValueError, match="test failure"):
        with req_ctx.session_scope() as db:
            assert db is caller_session
            raise ValueError("test failure")

    assert caller_session.rolled_back is True
    assert caller_session.closed is False


# ---------------------------------------------------------------------------
# 3. Parallel tool_call_scope safety under concurrent edit_file calls
# ---------------------------------------------------------------------------


async def test_parallel_edit_file_calls_isolate_tool_ui_payloads_per_call_id(
    monkeypatch: pytest.MonkeyPatch,
):
    from agent.tools.file_ops import FileToolExecutor

    barrier = threading.Barrier(2, timeout=5)
    lock = threading.Lock()
    created_sessions: list[_TrackingFakeSession] = []

    def session_factory() -> _TrackingFakeSession:
        with lock:
            s = _TrackingFakeSession(len(created_sessions))
            created_sessions.append(s)
            return s

    def concurrent_edit(self, *, id: str, edits: list[dict[str, Any]], **_kwargs: Any) -> dict[str, Any]:
        # Force both worker threads to execute simultaneously in asyncio.to_thread.
        barrier.wait()
        old_text = edits[0]["old"]
        new_text = edits[0]["new"]
        return {
            "id": id,
            "title": f"title-{id}",
            "edits_applied": 1,
            "mutation_applied": True,
            "new_word_count": len(new_text),
            "details": [
                {
                    "op": "replace",
                    "match_mode": "exact",
                    "old_preview": old_text,
                    "new_preview": new_text,
                }
            ],
            "undo": {
                "before_version_number": 1,
                "expected_after_updated_at": "2026-11-21T00:00:00Z",
                "expected_after_content_sha256": f"sha-{id}".ljust(64, "0"),
            },
        }

    monkeypatch.setattr(FileToolExecutor, "edit_file", concurrent_edit)

    req_ctx = AgentRequestContext(
        session=None,
        user_id="u-parallel",
        project_id="p-parallel",
        session_id="sess-parallel-ui",
        create_session_func=session_factory,
        read_snapshots={"file-A": "甲段原文。", "file-B": "乙段原文。"},
    )
    executor = ToolExecutor(request_context=req_ctx)
    args_a = json.dumps(
        {"id": "file-A", "edits": [{"op": "replace", "old": "甲段原文。", "new": "甲段新文。"}]},
        ensure_ascii=False,
    )
    args_b = json.dumps(
        {"id": "file-B", "edits": [{"op": "replace", "old": "乙段原文。", "new": "乙段新文。"}]},
        ensure_ascii=False,
    )

    out_a, out_b = await asyncio.gather(
        executor.execute("edit_file", args_a, tool_call_id="call-parallel-A"),
        executor.execute("edit_file", args_b, tool_call_id="call-parallel-B"),
    )

    assert json.loads(out_a)["status"] == "success"
    assert json.loads(out_b)["status"] == "success"
    # Each parallel tool call received its own short-lived session and closed it cleanly.
    assert len(created_sessions) == 2
    assert all(s.closed for s in created_sessions)

    payload_a = req_ctx.pop_tool_ui_payload("call-parallel-A")
    payload_b = req_ctx.pop_tool_ui_payload("call-parallel-B")
    assert payload_a is not None and payload_b is not None
    assert payload_a["details"][0]["old_preview"] == "甲段原文。"
    assert payload_a["details"][0]["new_preview"] == "甲段新文。"
    assert payload_b["details"][0]["old_preview"] == "乙段原文。"
    assert payload_b["details"][0]["new_preview"] == "乙段新文。"
    assert payload_a["undo"]["expected_after_content_sha256"] != payload_b["undo"]["expected_after_content_sha256"]


# ---------------------------------------------------------------------------
# 4. Decoupled FailoverChatModel & isolated per-request overdue guard
# ---------------------------------------------------------------------------


async def test_failover_chat_model_is_decoupled_from_request_context_and_overdue_guard_is_isolated():
    # FailoverStreamClient module must not reference AgentRequestContext or legacy ToolContext.
    source = inspect.getsource(failover_client_module)
    assert "ToolContext" not in source
    assert "AgentRequestContext" not in source
    assert "_body_reply_settings" not in source

    # Two independent AgentRequestContext instances in the same event loop stay strictly isolated.
    ctx_overdue = AgentRequestContext(
        session=None, user_id="u1", project_id="p1", session_id="s-overdue"
    )
    ctx_overdue.set_pending_empty_file("file-1", "待写章节")
    ctx_overdue.begin_model_reply()  # reply_seq=1 > armed_at=0 -> overdue

    ctx_clean = AgentRequestContext(
        session=None, user_id="u2", project_id="p2", session_id="s-clean"
    )
    ctx_clean.begin_model_reply()

    overdue_executor = ToolExecutor(request_context=ctx_overdue)
    overdue_out = json.loads(
        await overdue_executor.execute(
            "edit_file",
            '{"id": "file-1", "edits": []}',
            tool_call_id="call-ov",
        )
    )
    assert overdue_out["status"] == "error"
    assert overdue_out["error_type"] == "file_body_pending"

    # Clean request is NOT blocked by ctx_overdue's pending file!
    mock_edit = AsyncMock(
        return_value={"content": [{"type": "text", "text": '{"status":"success","data":{}}'}]}
    )
    with patch.dict(
        "agent.runtime.tool_executor.TOOL_FUNCTIONS",
        {"edit_file": mock_edit},
    ):
        clean_executor = ToolExecutor(request_context=ctx_clean)
        clean_out = json.loads(
            await clean_executor.execute(
                "edit_file",
                '{"id": "file-2", "edits": []}',
                tool_call_id="call-cl",
            )
        )
    assert clean_out["status"] == "success"
    assert mock_edit.await_args.kwargs["request_context"] is ctx_clean

    # Hook 5 overdue-stop detector checks each request's output and overdue state independently.
    assert runner_module._is_file_body_pending_output(json.dumps(overdue_out, ensure_ascii=False)) is True
    assert bool(ctx_overdue.overdue_file_bodies()) is True

    assert runner_module._is_file_body_pending_output(json.dumps(clean_out, ensure_ascii=False)) is False
    assert bool(ctx_clean.overdue_file_bodies()) is False


# ---------------------------------------------------------------------------
# 5. AgentRequestContext helpers, scope resilience, and unwrap_request_context
# ---------------------------------------------------------------------------


def test_agent_request_context_scopes_and_unwrap_contracts():
    from services.usage.cost_budget import current_user_id

    # 1) unwrap_request_context handles direct, wrapper(.context), nested(.run_context.context), None, unknown.
    req_ctx = AgentRequestContext(user_id="u-contract", project_id="p-contract", session_id="s-contract")
    assert unwrap_request_context(req_ctx) is req_ctx
    assert unwrap_request_context(SimpleNamespace(context=req_ctx)) is req_ctx
    assert unwrap_request_context(SimpleNamespace(run_context=SimpleNamespace(context=req_ctx))) is req_ctx
    assert unwrap_request_context(SimpleNamespace(run_context=SimpleNamespace(context="not-a-ctx"))) is None
    assert unwrap_request_context("not-a-ctx") is None
    assert unwrap_request_context(None) is None

    # 2) session_scope raises when neither factory nor injected session is set.
    with pytest.raises(RuntimeError, match="No session available"):
        with req_ctx.session_scope():
            pass

    # 3) session_scope handles rollback/close errors cleanly without masking original exception.
    class _BrokenSession:
        def rollback(self) -> None:
            raise RuntimeError("rollback failed")

        def close(self) -> None:
            raise RuntimeError("close failed")

    broken_ctx = AgentRequestContext(
        user_id="u-broken", project_id="p-broken", create_session_func=_BrokenSession
    )
    with pytest.raises(ValueError, match="inner error"):
        with broken_ctx.session_scope():
            raise ValueError("inner error")

    # 4) executor_scope opens and closes a short-lived session bound to FileToolExecutor.
    created: list[_TrackingFakeSession] = []
    exec_ctx = AgentRequestContext(
        user_id="u-exec",
        project_id="p-exec",
        create_session_func=lambda: (s := _TrackingFakeSession(len(created)), created.append(s))[0],
    )
    with exec_ctx.executor_scope() as executor:
        assert executor.user_id == "u-exec"
        assert executor.session is created[0]
        assert created[0].closed is False
    assert created[0].closed is True

    # 5) bind_cost_budget_user binds and restores ambient cost-budget user_id even on error.
    assert current_user_id() is None
    with pytest.raises(KeyError):
        with req_ctx.bind_cost_budget_user():
            assert current_user_id() == "u-contract"
            raise KeyError("abort")
    assert current_user_id() is None

    # 6) Empty UI payload / missing call_id are no-ops.
    req_ctx.record_tool_ui_payload(None, {"undo": {}})
    req_ctx.record_tool_ui_payload("call-empty", {})
    assert req_ctx.pop_tool_ui_payload(None) is None
    assert req_ctx.pop_tool_ui_payload("call-empty") is None

    # 7) Saved-body, cut-body, chapter-replacement, and close helpers delegate cleanly.
    ok, _ = req_ctx.try_reserve_pending_empty_file("t-1", "第1章")
    assert ok is True
    req_ctx.bind_pending_empty_file(
        "t-1",
        "f-ch1",
        "第1章",
        version="v1",
        replacement={"file_id": "f-ch1", "title": "第1章", "baseline_updated_at": "v1"},
    )
    assert req_ctx.pending_empty_file_version("f-ch1") == "v1"
    assert req_ctx.rearm_pending_file_body("f-ch1") is True
    assert req_ctx.unsaved_chapter_replacement_ids() == {"f-ch1"}
    req_ctx.mark_chapter_replacement_saved("f-ch1")
    assert req_ctx.unsaved_chapter_replacement_ids() == set()

    req_ctx.mark_chapter_body_saved("f-ch1", "第1章", "draft")
    assert req_ctx.saved_content_body_ids() == ["f-ch1"]
    assert req_ctx.chapter_body_saved_this_request("f-ch1") is True
    req_ctx.mark_cut_body_saved("f-ch2", "第2章")
    assert req_ctx.take_cut_bodies() == {"f-ch2": "第2章"}
    assert req_ctx.take_cut_bodies() == {}

    closed = req_ctx.close_pending_body_files()
    assert req_ctx.pending_body_files_closed() is True
    assert isinstance(closed, list)

