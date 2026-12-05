"""Regression tests for Patrol #17 fixes:
1. update_project headroom targets, exact overshoot guidance, proactive soft-warn hint,
   StreamAdapter safe error/client payload sanitization, and ToolFailureBreaker recovery family.
2. content_range.py bracketed / parenthesized / quoted multilingual chapter/episode/volume headings.
"""

from __future__ import annotations

import json

import pytest
from sqlmodel import Session

from agent.core.events import EventType
from agent.core.workflow_events import StreamEvent as WorkflowStreamEvent
from agent.core.workflow_events import StreamEventType
from agent.prompts.base import LOOP_TOOL_USAGE_PROTOCOL, LOOP_TOOL_USAGE_PROTOCOL_EN
from agent.runtime.guards.tool_failure_breaker import (
    SOFT_STOP_REASON_PROJECT_FIELD_TOO_LONG,
    TRIP_REASON_IDENTICAL,
    ToolFailureBreaker,
)
from agent.stream_adapter import StreamAdapter, StreamAdapterConfig
from agent.tools import mcp_tools
from agent.tools.file_ops.content_range import ContentRangeError, apply_content_range
from agent.tools.file_ops.edit import (
    EDIT_ERROR_PROJECT_FIELD_TOO_LONG,
    edit_error_user_message,
)
from agent.tools.registry import LOOP_AGENT_TYPE
from agent.tools.tool_context import AgentRequestContext
from agent.tools.tool_schemas import UPDATE_PROJECT_TOOL
from config.project_status import (
    PROJECT_STATUS_MAX_LENGTHS,
    PROJECT_STATUS_RECOMMENDED_TARGETS,
    PROJECT_STATUS_SOFT_WARN_THRESHOLDS,
    ProjectStatusFieldTooLongError,
    normalize_project_status_payload,
)
from models import Project, User
from services.features.activation_event_service import activation_event_service


def _payload(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


@pytest.fixture
def owner_project(db_session: Session, monkeypatch):
    import database

    user = User(
        username="headroom_owner",
        email="headroom_owner@example.test",
        hashed_password="unused",
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.flush()
    project = Project(name="冗余治理测试", owner_id=user.id, project_type="novel")
    db_session.add(project)
    db_session.commit()
    db_session.refresh(user)
    db_session.refresh(project)

    engine = db_session.get_bind()
    monkeypatch.setattr(database, "create_session", lambda: Session(engine))
    monkeypatch.setattr(activation_event_service, "record_ai_write_accepted", lambda *_a, **_kw: None)
    monkeypatch.setattr(activation_event_service, "record_once", lambda *_a, **_kw: None)
    return user, project


def _make_ctx(db_session: Session, user: User, project: Project) -> AgentRequestContext:
    engine = db_session.get_bind()
    return AgentRequestContext(
        session=None,
        user_id=user.id,
        project_id=project.id,
        session_id="sess-headroom",
        current_agent=LOOP_AGENT_TYPE,
        author_message="更新一下项目简介",
        create_session_func=lambda: Session(engine),
        read_snapshots={},
    )


# ===========================================================================
# 1. project_status.py structured exception & REST ValueError compatibility
# ===========================================================================


@pytest.mark.unit
def test_project_status_headroom_constants_and_structured_error_subclass_value_error():
    assert PROJECT_STATUS_MAX_LENGTHS == {
        "summary": 4000,
        "current_phase": 2000,
        "writing_style": 2000,
        "notes": 4000,
    }
    assert PROJECT_STATUS_RECOMMENDED_TARGETS == {
        "summary": 3000,
        "current_phase": 1400,
        "writing_style": 1400,
        "notes": 3000,
    }
    assert PROJECT_STATUS_SOFT_WARN_THRESHOLDS == {
        "summary": 3200,
        "current_phase": 1600,
        "writing_style": 1600,
        "notes": 3200,
    }
    for field_name, max_len in PROJECT_STATUS_MAX_LENGTHS.items():
        assert PROJECT_STATUS_RECOMMENDED_TARGETS[field_name] < PROJECT_STATUS_SOFT_WARN_THRESHOLDS[field_name] < max_len

    overshoot = "文" * 4137
    with pytest.raises(ValueError) as exc_info:
        normalize_project_status_payload({"summary": f"  {overshoot}  "})

    exc = exc_info.value
    assert isinstance(exc, ProjectStatusFieldTooLongError)
    assert str(exc) == "summary exceeds max length (4000)"
    assert exc.field_name == "summary"
    assert exc.actual_length == 4137
    assert exc.max_length == 4000
    assert exc.excess == 137
    assert exc.recommended_target == 3000
    assert exc.chars_to_cut == 1137
    assert len(exc.violations) == 1

    # Multiple overflowing fields are collected together in one validation pass.
    with pytest.raises(ProjectStatusFieldTooLongError) as multi_exc_info:
        normalize_project_status_payload({
            "current_phase": "阶" * 2487,
            "writing_style": "风" * 2150,
        })
    multi_exc = multi_exc_info.value
    assert multi_exc.field_name == "current_phase"
    assert [v.field_name for v in multi_exc.violations] == ["current_phase", "writing_style"]
    assert multi_exc.violations[0].chars_to_cut == 1087
    assert multi_exc.violations[1].chars_to_cut == 750


@pytest.mark.unit
def test_schemas_and_zh_en_prompts_document_hard_caps_and_headroom_targets():
    props = UPDATE_PROJECT_TOOL["input_schema"]["properties"]
    assert "4000" in UPDATE_PROJECT_TOOL["description"]
    assert "3000" in UPDATE_PROJECT_TOOL["description"]
    assert "2000" in UPDATE_PROJECT_TOOL["description"]
    assert "1400" in UPDATE_PROJECT_TOOL["description"]

    assert "4000" in props["summary"]["description"]
    assert "3000" in props["summary"]["description"]
    assert "2000" in props["current_phase"]["description"]
    assert "1400" in props["current_phase"]["description"]
    assert "2000" in props["writing_style"]["description"]
    assert "1400" in props["writing_style"]["description"]

    assert "4000" in LOOP_TOOL_USAGE_PROTOCOL and "3000" in LOOP_TOOL_USAGE_PROTOCOL
    assert "2000" in LOOP_TOOL_USAGE_PROTOCOL and "1400" in LOOP_TOOL_USAGE_PROTOCOL
    assert "4,000" in LOOP_TOOL_USAGE_PROTOCOL_EN and "3,000" in LOOP_TOOL_USAGE_PROTOCOL_EN
    assert "2,000" in LOOP_TOOL_USAGE_PROTOCOL_EN and "1,400" in LOOP_TOOL_USAGE_PROTOCOL_EN


# ===========================================================================
# 2. update_project exact overshoot error + proactive headroom_hint
# ===========================================================================


@pytest.mark.asyncio
@pytest.mark.integration
async def test_update_project_overshoot_returns_exact_counts_and_headroom_target(db_session, owner_project):
    user, project = owner_project
    project.summary = "已有简介"
    db_session.add(project)
    db_session.commit()

    ctx = _make_ctx(db_session, user, project)
    try:
        resp = _payload(
            await mcp_tools.update_project(
                {"summary": "甲" * 4137},
                request_context=ctx,
            )
        )
    finally:
        ctx.clear()

    assert resp["status"] == "error"
    assert resp["error_type"] == EDIT_ERROR_PROJECT_FIELD_TOO_LONG
    assert resp["mutation_applied"] is False
    assert resp["user_message"] == edit_error_user_message(EDIT_ERROR_PROJECT_FIELD_TOO_LONG)
    assert resp["field_name"] == "summary"
    assert resp["actual_length"] == 4137
    assert resp["max_length"] == 4000
    assert resp["excess"] == 137
    assert resp["recommended_target"] == 3000
    assert resp["chars_to_cut"] == 1137
    assert "4137" in resp["error"]
    assert "4000" in resp["error"]
    assert "137" in resp["error"]
    assert "3000" in resp["error"]
    assert "1137" in resp["error"]
    assert "跳过 update_project" in resp["error"]

    db_session.expire_all()
    assert db_session.get(Project, project.id).summary == "已有简介"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_update_project_accepts_widened_phase_and_style_and_reports_all_overflowing_fields(
    db_session, owner_project
):
    user, project = owner_project
    ctx = _make_ctx(db_session, user, project)
    try:
        # 1487 chars (previously failed at 1000 cap) now succeeds cleanly without soft warn (<1600).
        ok = _payload(
            await mcp_tools.update_project(
                {"current_phase": "进" * 1487, "writing_style": "风" * 1599},
                request_context=ctx,
            )
        )
        assert ok["status"] == "success"
        assert "headroom_hint" not in ok["data"]

        # Both current_phase and writing_style overflowing > 2000 are reported together in one error.
        both_long = _payload(
            await mcp_tools.update_project(
                {"current_phase": "进" * 2487, "writing_style": "风" * 2200},
                request_context=ctx,
            )
        )
        assert both_long["status"] == "error"
        assert both_long["error_type"] == EDIT_ERROR_PROJECT_FIELD_TOO_LONG
        assert both_long["field_name"] == "current_phase"
        assert len(both_long["violating_fields"]) == 2
        assert "current_phase" in both_long["error"] and "2487" in both_long["error"]
        assert "writing_style" in both_long["error"] and "2200" in both_long["error"]
        assert "1087" in both_long["error"] and "800" in both_long["error"]
    finally:
        ctx.clear()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_update_project_attaches_proactive_headroom_hint_only_at_or_above_soft_threshold(
    db_session, owner_project
):
    user, project = owner_project
    ctx = _make_ctx(db_session, user, project)
    try:
        # Below threshold (3199 < 3200): no headroom_hint
        under = _payload(
            await mcp_tools.update_project(
                {"summary": "乙" * (PROJECT_STATUS_SOFT_WARN_THRESHOLDS["summary"] - 1)},
                request_context=ctx,
            )
        )
        assert under["status"] == "success"
        assert "headroom_hint" not in under["data"]

        # At/above threshold (3500 >= 3200) and current_phase (1700 >= 1600): headroom_hint attached
        near = _payload(
            await mcp_tools.update_project(
                {"summary": "丙" * 3500, "current_phase": "丁" * 1700},
                request_context=ctx,
            )
        )
        assert near["status"] == "success"
        hint = near["data"].get("headroom_hint", "")
        assert "summary" in hint and "3500/4000" in hint and "3000" in hint
        assert "current_phase" in hint and "1700/2000" in hint and "1400" in hint
    finally:
        ctx.clear()


# ===========================================================================
# 3. StreamAdapter client sanitization for update_project success & error
# ===========================================================================


@pytest.mark.asyncio
@pytest.mark.unit
async def test_stream_adapter_sanitizes_update_project_success_and_error_payloads():
    adapter = StreamAdapter(StreamAdapterConfig(project_id="proj-up", user_id="u-1"))

    success_with_hint = {
        "status": "success",
        "data": {
            "project_id": "proj-up",
            "updated_fields": ["summary", "notes"],
            "notes_added": ["主角左手有旧伤"],
            "project_name_updated": True,
            "project_name": "长夜孤灯",
            "project_status": {
                "project_id": "proj-up",
                "updated_fields": ["summary", "notes"],
                "current_status": {
                    "summary": "压缩后的简介",
                    "current_phase": "第5章",
                    "writing_style": "冷峻克制",
                    "notes": "主角左手有旧伤",
                },
            },
            "headroom_hint": "summary 已达 3500/4000 字，下次更新请压缩至 3000 字以内。",
            "hint": "internal model hint",
        },
    }
    too_long_error = {
        "status": "error",
        "error": "summary 当前传入 4137 字，超出 4000 字上限（多出 137 字）；请压缩至 3000 字以内",
        "error_type": EDIT_ERROR_PROJECT_FIELD_TOO_LONG,
        "user_message": edit_error_user_message(EDIT_ERROR_PROJECT_FIELD_TOO_LONG),
        "mutation_applied": False,
        "field_name": "summary",
        "actual_length": 4137,
        "max_length": 4000,
        "excess": 137,
        "recommended_target": 3000,
    }
    untyped_error = {
        "status": "error",
        "error": "summary exceeds max length (4000) raw internal traceback",
    }

    def _wf(call_id: str, payload: dict) -> WorkflowStreamEvent:
        return WorkflowStreamEvent(
            type=StreamEventType.TOOL_RESULT,
            data={
                "name": "update_project",
                "tool_use_id": call_id,
                "result": {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]},
            },
        )

    async def _gen():
        yield _wf("call-ok", success_with_hint)
        yield _wf("call-long", too_long_error)
        yield _wf("call-raw", untyped_error)
        yield WorkflowStreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    emitted = [ev async for ev in adapter.process_workflow_events(_gen())]
    results = [ev.data for ev in emitted if ev.type == EventType.TOOL_RESULT]
    assert len(results) == 3

    # 1) Success: UI fields preserved, model-only hints stripped on SSE AND persisted payloads
    ok_ev = results[0]
    assert ok_ev["status"] == "success"
    ok_data = ok_ev["data"]
    assert "headroom_hint" not in ok_data
    assert "hint" not in ok_data
    assert ok_data["project_id"] == "proj-up"
    assert ok_data["updated_fields"] == ["summary", "notes"]
    assert ok_data["notes_added"] == ["主角左手有旧伤"]
    assert ok_data["project_name_updated"] is True
    assert ok_data["project_name"] == "长夜孤灯"
    assert ok_data["project_status"]["current_status"]["summary"] == "压缩后的简介"
    persisted_ok = adapter.pop_persisted_tool_result("call-ok", ok_data)
    assert "headroom_hint" not in persisted_ok
    assert "hint" not in persisted_ok

    # 2) Typed project_field_too_long error: safe user_message only, no raw counts/guidance leaked
    long_ev = results[1]
    assert long_ev["status"] == "error"
    assert long_ev["error"] == "项目信息超出字数上限，未保存。"
    assert long_ev["data"] == {
        "error_type": EDIT_ERROR_PROJECT_FIELD_TOO_LONG,
        "user_message": "项目信息超出字数上限，未保存。",
    }
    assert "4137" not in json.dumps(long_ev, ensure_ascii=False)

    # 3) Untyped raw English error: never leaked to SSE or persisted payload
    raw_ev = results[2]
    assert raw_ev["status"] == "error"
    assert "exceeds max length" not in json.dumps(raw_ev, ensure_ascii=False)
    assert "traceback" not in json.dumps(raw_ev, ensure_ascii=False)
    assert raw_ev["error"] == "项目信息未能更新，请重试。"


# ===========================================================================
# 4. ToolFailureBreaker recovery family for update_project/project_field_too_long
# ===========================================================================


@pytest.mark.unit
def test_tool_failure_breaker_soft_skips_then_soft_stops_project_field_too_long_without_fatal_trip():
    breaker = ToolFailureBreaker()

    def _too_long(length: int) -> tuple[str, str]:
        args = json.dumps({"current_phase": "字" * length}, ensure_ascii=False)
        out = json.dumps(
            {
                "status": "error",
                "error": f"current_phase 当前传入 {length} 字，超出 2000 字上限（多出 {length - 2000} 字）",
                "error_type": EDIT_ERROR_PROJECT_FIELD_TOO_LONG,
                "user_message": "项目信息超出字数上限，未保存。",
                "mutation_applied": False,
                "field_name": "current_phase",
                "actual_length": length,
                "max_length": 2000,
                "excess": length - 2000,
                "recommended_target": 1400,
            },
            ensure_ascii=False,
        )
        return args, out

    # Attempt 1: passes through without retry_hint
    a1, o1 = _too_long(2487)
    r1 = breaker.observe("update_project", a1, o1)
    assert not breaker.is_open
    assert breaker.soft_stop is None
    assert "retry_hint" not in json.loads(r1)

    # Attempt 2 (slightly trimmed, still over cap): attaches exact cut-ratio & skip retry_hint
    a2, o2 = _too_long(2350)
    r2 = breaker.observe("update_project", a2, o2)
    assert not breaker.is_open
    assert breaker.soft_stop is None
    parsed_r2 = json.loads(r2)
    assert parsed_r2["repeated_failures"] == 2
    assert "1400" in parsed_r2["retry_hint"]
    assert "950" in parsed_r2["retry_hint"]
    assert "再发生 1 次超限" in parsed_r2["retry_hint"]

    # Attempt 3 (still oscillating above cap): non-fatal soft-skip, does NOT open fatal breaker
    a3, o3 = _too_long(2212)
    r3 = breaker.observe("update_project", a3, o3)
    assert not breaker.is_open
    assert breaker.trip is None
    assert breaker.soft_stop is None
    assert breaker.update_project_soft_skipped is True
    assert breaker.consume_update_project_wrap_up_reminder() is True
    assert breaker.consume_update_project_wrap_up_reminder() is False
    parsed_r3 = json.loads(r3)
    assert parsed_r3["repeated_failures"] == 3
    assert parsed_r3["update_project_skipped"] is True
    assert "立即停止调用 update_project" in parsed_r3["retry_hint"]

    # Attempt 4 (stubborn model ignoring soft-skip): sets non-fatal soft_stop, still no fatal trip
    a4, o4 = _too_long(2100)
    breaker.observe("update_project", a4, o4)
    assert not breaker.is_open
    assert breaker.trip is None
    assert breaker.soft_stop is not None
    assert breaker.soft_stop.reason == SOFT_STOP_REASON_PROJECT_FIELD_TOO_LONG
    assert breaker.soft_stop.tool_name == "update_project"
    assert breaker.soft_stop.failures == 4
    assert breaker.soft_stop.threshold == 4
    consumed = breaker.consume_soft_stop()
    assert consumed is not None
    assert breaker.soft_stop is None


@pytest.mark.unit
def test_tool_failure_breaker_still_trips_fatally_on_non_overflow_update_project_errors():
    breaker = ToolFailureBreaker()
    args = json.dumps({"summary": "短简介"}, ensure_ascii=False)
    err_out = json.dumps(
        {"status": "error", "error": "database is locked", "error_type": "db_locked"},
        ensure_ascii=False,
    )
    for _ in range(3):
        breaker.observe("update_project", args, err_out)
    assert breaker.is_open
    assert breaker.trip is not None
    assert breaker.trip.reason == TRIP_REASON_IDENTICAL


@pytest.mark.unit
def test_tool_failure_breaker_project_field_too_long_does_not_stack_consecutive_failures_to_fatal_trip():
    breaker = ToolFailureBreaker()
    # 8 prior edit_file anchor errors followed by 3 update_project overflows must NOT trip TRIP_REASON_TOTAL.
    for i in range(8):
        breaker.observe(
            "edit_file",
            json.dumps({"id": "f1", "edits": [{"op": "replace", "old": f"old-{i}", "new": "x"}]}),
            json.dumps({"status": "error", "error": "anchor not found", "error_type": "anchor_not_found"}),
        )
    assert not breaker.is_open

    for length in (2487, 2350, 2212):
        breaker.observe(
            "update_project",
            json.dumps({"current_phase": "字" * length}),
            json.dumps({
                "status": "error",
                "error": f"current_phase 超限 {length}",
                "error_type": EDIT_ERROR_PROJECT_FIELD_TOO_LONG,
            }),
        )
    assert not breaker.is_open
    assert breaker.trip is None
    assert breaker.update_project_soft_skipped is True


@pytest.mark.unit
def test_tool_failure_breaker_resets_project_field_too_long_family_on_success():
    breaker = ToolFailureBreaker()
    err_out = json.dumps(
        {
            "status": "error",
            "error": "summary 当前传入 4050 字，超出 4000 字上限",
            "error_type": EDIT_ERROR_PROJECT_FIELD_TOO_LONG,
        },
        ensure_ascii=False,
    )
    ok_out = json.dumps({"status": "success", "data": {"updated_fields": ["summary"]}})

    breaker.observe("update_project", json.dumps({"summary": "a" * 4050}), err_out)
    breaker.observe("update_project", json.dumps({"summary": "a" * 4020}), err_out)
    breaker.observe("update_project", json.dumps({"summary": "a" * 4010}), err_out)
    assert breaker.update_project_soft_skipped is True
    assert not breaker.is_open

    breaker.observe("update_project", json.dumps({"summary": "a" * 2800}), ok_out)
    assert breaker.update_project_soft_skipped is False
    assert breaker.consume_update_project_wrap_up_reminder() is False
    assert breaker.soft_stop is None

    # Two more failures after a success must not even enter soft-skip (family count was cleared).
    breaker.observe("update_project", json.dumps({"summary": "b" * 4050}), err_out)
    breaker.observe("update_project", json.dumps({"summary": "b" * 4020}), err_out)
    assert not breaker.is_open
    assert breaker.update_project_soft_skipped is False


# ===========================================================================
# 5. content_range.py bracketed / parenthesized / quoted multilingual headings
# ===========================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    ("body", "query", "expected_section", "must_include", "must_exclude"),
    [
        # Chinese lens brackets 【...】 (exact Patrol #17 outline pattern)
        (
            "【第五十二章 布局】\n旧局内容。\n\n"
            "【第五十三章 破局】\n"
            "【核心冲突】\n主角当众揭穿假印。\n"
            "（众人哗然）\n"
            "「你竟然早有准备！」\n\n"
            "【第五十四章 余波】\n后续内容。",
            "第五十三章",
            "【第五十三章 破局】",
            ["【核心冲突】", "主角当众揭穿假印。", "（众人哗然）", "「你竟然早有准备！」"],
            ["旧局内容。", "【第五十四章 余波】", "后续内容。"],
        ),
        # Arabic digits query against Chinese numeral inside 【...】
        (
            "【第五十三章 破局】\n破局正文。\n\n【第五十四章 余波】\n余波正文。",
            "第53章",
            "【第五十三章 破局】",
            ["破局正文。"],
            ["【第五十四章 余波】"],
        ),
        # Square brackets English Chapter
        (
            "[Chapter 11: Storm]\nRain fell.\n\n"
            "[Chapter 12: Arrival at the Harbor]\n"
            "(He stepped ashore.)\n"
            "Ships lined the pier.\n\n"
            "[Chapter 13: Departure]\nMorning mist.",
            "Chapter 12",
            "[Chapter 12: Arrival at the Harbor]",
            ["(He stepped ashore.)", "Ships lined the pier."],
            ["Rain fell.", "[Chapter 13: Departure]"],
        ),
        # Full-width parentheses Chinese episode
        (
            "（第2集）\n铺垫。\n\n"
            "（第3集 试探）\n茶馆对质。\n\n"
            "（第4集）\n反转。",
            "第3集",
            "（第3集 试探）",
            ["茶馆对质。"],
            ["铺垫。", "（第4集）"],
        ),
        # Half-width parentheses English episode
        (
            "(Episode 6)\nIntro.\n\n(Episode 7: Fallout)\nKey scene.\n\n(Episode 8)\nOutro.",
            "Episode 7",
            "(Episode 7: Fallout)",
            ["Key scene."],
            ["Intro.", "(Episode 8)"],
        ),
        # Indonesian Bab in square brackets
        (
            "[Bab 3]\nBab tiga.\n\n[Bab 4: Konflik]\nIsi bab empat.\n\n[Bab 5]\nBab lima.",
            "Bab 4",
            "[Bab 4: Konflik]",
            ["Isi bab empat."],
            ["Bab tiga.", "[Bab 5]"],
        ),
        # Spanish Capítulo in lens brackets (accent-insensitive query)
        (
            "【Capítulo 1: Inicio】\nUno.\n\n"
            "【Capítulo 2: El regreso】\nDos.\n\n"
            "【Capítulo 3: Final】\nTres.",
            "Capitulo 2",
            "【Capítulo 2: El regreso】",
            ["Dos."],
            ["Uno.", "【Capítulo 3: Final】"],
        ),
        # Corner quotes 「...」 and 『...』
        (
            "「第4章 暗线」\n暗线内容。\n\n「第5章 雨夜」\n雨夜正文。\n\n「第6章 黎明」\n黎明内容。",
            "第5章",
            "「第5章 雨夜」",
            ["雨夜正文。"],
            ["暗线内容。", "「第6章 黎明」"],
        ),
        # Volume in 『...』 contains nested bracketed chapters and stops at next volume
        (
            "『卷一 起势』\n【第1章 开端】\n开端。\n\n"
            "『卷二 暗涌』\n【第2章 交锋】\n交锋。\n【第3章 伏笔】\n伏笔。\n\n"
            "『卷三 归途』\n【第4章 终局】\n终局。",
            "第2卷",
            "『卷二 暗涌』",
            ["【第2章 交锋】", "【第3章 伏笔】"],
            ["『卷一 起势』", "『卷三 归途』"],
        ),
    ],
)
def test_content_range_matches_decorated_multilingual_headings_and_stops_at_sibling(
    body: str,
    query: str,
    expected_section: str,
    must_include: list[str],
    must_exclude: list[str],
):
    row = apply_content_range({"id": "outline-1", "content": body}, {"section": query})

    assert row["section"] == expected_section
    assert body[row["content_range"]["start"] : row["content_range"]["end"]] == row["content"]
    assert row["content"].startswith(expected_section)
    for snippet in must_include:
        assert snippet in row["content"]
    for snippet in must_exclude:
        assert snippet not in row["content"]


@pytest.mark.unit
def test_content_range_long_outline_30_bracketed_chapters_matches_patrol17_scenario():
    # Reproduces Patrol #17 session bce1ab4c: >12,000-char outline with ~30 【第N章…】 headings
    chapters = [
        f"【第{n}章 节点{n}】\n" + (f"第{n}章大纲细化情节与人物动机说明。" * 35)
        for n in range(30, 60)
    ]
    long_outline = "\n\n".join(chapters)
    assert len(long_outline) > 12_000

    row = apply_content_range({"id": "long-outline", "content": long_outline}, {"section": "第五十三章"})
    assert row["section"] == "【第53章 节点53】"
    assert "第53章大纲细化" in row["content"]
    assert "【第54章 节点54】" not in row["content"]
    assert row["content_partial"] is True
    assert long_outline[row["content_range"]["start"] : row["content_range"]["end"]] == row["content"]


@pytest.mark.unit
def test_content_range_duplicate_bracketed_chapter_disambiguates_only_on_exact_title():
    body = "【第五十三章 上】\n上半内容。\n\n【第五十三章 下】\n下半内容。\n\n【第五十四章】\n下一章。"
    long_body = body + ("\n补充" * 6000)

    with pytest.raises(ContentRangeError) as exc_info:
        apply_content_range({"id": "dup", "content": long_body}, {"section": "第五十三章"})
    assert exc_info.value.reason == "ambiguous"

    exact = apply_content_range({"id": "dup", "content": long_body}, {"section": "【第五十三章 上】"})
    assert exact["section"] == "【第五十三章 上】"
    assert "上半内容。" in exact["content"]
    assert "下半内容。" not in exact["content"]


@pytest.mark.unit
def test_content_range_does_not_misclassify_wrapped_dialogue_or_parenthetical_prose():
    body = (
        "【第一章 初见】\n"
        "雨夜相逢。\n"
        "（第一卷到这里结束，其实不然）\n"
        "第一章尾段仍在同一章内。\n\n"
        "【第二章 对峙】\n"
        "「第一章我还没看完呢。」\n"
        "(Chapter 1 was really boring.)\n"
        "[Chapter 2 enters from left stage.]\n"
        "『第三章的内容很精彩。』\n"
        "第二章真正结尾。\n\n"
        "【第三章 破局】\n"
        "第三章正文。"
    )

    ch1 = apply_content_range({"id": "prose-1", "content": body}, {"section": "第一章"})
    assert ch1["section"] == "【第一章 初见】"
    assert "（第一卷到这里结束，其实不然）" in ch1["content"]
    assert "第一章尾段仍在同一章内。" in ch1["content"]
    assert "【第二章 对峙】" not in ch1["content"]

    ch2 = apply_content_range({"id": "prose-1", "content": body}, {"section": "第二章"})
    assert ch2["section"] == "【第二章 对峙】"
    assert "「第一章我还没看完呢。」" in ch2["content"]
    assert "(Chapter 1 was really boring.)" in ch2["content"]
    assert "[Chapter 2 enters from left stage.]" in ch2["content"]
    assert "『第三章的内容很精彩。』" in ch2["content"]
    assert "第二章真正结尾。" in ch2["content"]
    assert "【第三章 破局】" not in ch2["content"]

    ch3 = apply_content_range({"id": "prose-1", "content": body}, {"section": "第三章"})
    assert ch3["section"] == "【第三章 破局】"
    assert "第三章正文。" in ch3["content"]


@pytest.mark.unit
def test_content_range_does_not_misclassify_wrapped_lines_with_trailing_prose():
    body = (
        "【第一章 初见】\n"
        "开篇。\n\n"
        "【第二章 对峙】\n"
        "「第一章」他说。\n"
        "【第一章】其实不对，他摇摇头。\n"
        "(Chapter 1) she whispered softly.\n"
        "「第1章」和「第2章」\n"
        "第二章尾句。\n\n"
        "【背景设定】\n"
        "【注】其实这里还有补充说明，不应该截断背景设定。\n"
        "背景设定完整结尾。\n\n"
        "【人物关系】\n"
        "林舟与陈明。"
    )

    ch1 = apply_content_range({"id": "trail-1", "content": body}, {"section": "第一章"})
    assert ch1["section"] == "【第一章 初见】"
    assert "开篇。" in ch1["content"]

    ch2 = apply_content_range({"id": "trail-1", "content": body}, {"section": "第二章"})
    assert ch2["section"] == "【第二章 对峙】"
    assert "「第一章」他说。" in ch2["content"]
    assert "【第一章】其实不对，他摇摇头。" in ch2["content"]
    assert "(Chapter 1) she whispered softly." in ch2["content"]
    assert "「第1章」和「第2章」" in ch2["content"]
    assert "第二章尾句。" in ch2["content"]

    bg = apply_content_range({"id": "trail-1", "content": body}, {"section": "背景设定"})
    assert bg["section"] == "【背景设定】"
    assert "【注】其实这里还有补充说明，不应该截断背景设定。" in bg["content"]
    assert "背景设定完整结尾。" in bg["content"]
    assert "【人物关系】" not in bg["content"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("heading", "query", "next_heading"),
    [
        ("第1章（上）", "第1章", "第2章（下）"),
        ("第1章(上)", "第1章", "第2章(下)"),
        ("第1章【初遇】", "第1章", "第2章【重逢】"),
        ("第一章《风起》", "第1章", "第二章《云涌》"),
        ("第一章「风起」", "第1章", "第二章「云涌」"),
        ("【第1章（上）】", "第1章", "【第2章（下）】"),
        ("Chapter 1(Part 1)", "Chapter 1", "Chapter 2(Part 2)"),
        ("제1화(상)", "제1화", "제2화(하)"),
    ],
)
def test_content_range_preserves_no_space_delimited_chapter_subtitles(
    heading: str, query: str, next_heading: str
):
    body = f"{heading}\n目标正文。\n\n{next_heading}\n下一段正文。"
    row = apply_content_range({"id": "nospace-sub", "content": body}, {"section": query})
    assert row["section"] == heading
    assert "目标正文。" in row["content"]
    assert next_heading not in row["content"]
    assert body[row["content_range"]["start"] : row["content_range"]["end"]] == row["content"]


@pytest.mark.unit
def test_alembic_migration_widens_and_reverts_project_status_columns_on_postgres():
    """Verify 20261201_000000_widen_project_status_fields upgrades and downgrades cleanly via real Alembic CLI."""
    import sqlalchemy as sa

    from tests._pg_test_utils import isolated_pg_database_url, to_psycopg_sqlalchemy_url
    from tests.test_models.test_payment_order_migration import _alembic, _version

    with isolated_pg_database_url() as db_url:
        engine = sa.create_engine(to_psycopg_sqlalchemy_url(db_url))
        try:
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "CREATE TABLE project ("
                        "id VARCHAR(36) PRIMARY KEY, "
                        "summary VARCHAR(4000), "
                        "current_phase VARCHAR(1000), "
                        "writing_style VARCHAR(1000), "
                        "notes VARCHAR(4000)"
                        ")"
                    )
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO project (id, current_phase, writing_style) "
                        "VALUES ('p1', 'phase-old', 'style-old')"
                    )
                )

            _alembic(db_url, "stamp", "20261129_000000")
            _alembic(db_url, "upgrade", "20261201_000000")
            assert _version(engine) == "20261201_000000"

            with engine.connect() as conn:
                cols = {c["name"]: c for c in sa.inspect(conn).get_columns("project")}
                assert getattr(cols["current_phase"]["type"], "length", None) == 2000
                assert getattr(cols["writing_style"]["type"], "length", None) == 2000
                row = conn.execute(
                    sa.text("SELECT current_phase, writing_style FROM project WHERE id = 'p1'")
                ).one()
                assert row == ("phase-old", "style-old")

            _alembic(db_url, "downgrade", "20261129_000000")
            assert _version(engine) == "20261129_000000"

            with engine.connect() as conn:
                cols = {c["name"]: c for c in sa.inspect(conn).get_columns("project")}
                assert getattr(cols["current_phase"]["type"], "length", None) == 1000
                assert getattr(cols["writing_style"]["type"], "length", None) == 1000
        finally:
            engine.dispose()


