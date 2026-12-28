"""单循环 agent 一轮的收尾与续跑：工具调用轮数耗尽时的空文件回滚、请求时间快用完时的收尾说明、
写成文字没执行的工具调用、文件流续写的边界。

这些行为原先由多 agent 图的用例覆盖；图删除后在单循环 agent 上逐项保留。
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from agent.core.run_meter import AgentRunMeter
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.loop import run_support
from agent.tools.tool_context import AgentRequestContext

pytestmark = [pytest.mark.asyncio, pytest.mark.unit]


def _runner(runs: list[list[StreamEvent]], before=None):
    pending = list(runs)

    async def fake(*, state, agent_type, system_prompt, get_steering_messages=None, **_kwargs):
        if before is not None:
            before(state["request_context"])
        yield StreamEvent(type=StreamEventType.MESSAGE_START, data={"agent_type": agent_type})
        for event in pending.pop(0) if pending else []:
            yield event
        state["run_items"] = [{"role": "user", "content": "x"}]
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    return fake


async def _collect(state, runner):
    from agent.loop.engine import run_loop_agent_streaming

    with patch("agent.loop.engine.run_native_streaming_agent", runner):
        return [event async for event in run_loop_agent_streaming(state)]


def _exhausted() -> StreamEvent:
    return StreamEvent(
        type=StreamEventType.ITERATION_EXHAUSTED,
        data={"layer": "tool_call", "iterations_used": 60, "max_iterations": 60},
    )


def _state(**extra):
    req_ctx = extra.pop("request_context", None) or AgentRequestContext(
        session=None, user_id="u", project_id="p", session_id="s"
    )
    return {"user_message": "写第六章", "messages": [], "system_prompt": "系统", "request_context": req_ctx, **extra}


async def test_tool_call_exhaustion_rolls_back_pending_empty_file():
    rollback = MagicMock(return_value={"f6"})
    state = _state()
    req_ctx = state["request_context"]
    with (
        patch("agent.core.empty_files.probe_pending_file_body", return_value="empty"),
        patch("agent.core.empty_files.rollback_unfinished_empty_files", rollback),
    ):
        events = await _collect(
            state, _runner([[_exhausted()]], before=lambda ctx: ctx.set_pending_empty_file("f6", "第六章"))
        )

    rollback.assert_called_once_with([{"file_id": "f6", "title": "第六章"}], request_context=req_ctx)
    # 回滚之后才发这一轮唯一的耗尽卡，层不变，带上已撤销的文件；不再另发文字说明。
    [card] = [e.data for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert card["layer"] == "tool_call" and card["iterations_used"] == 60
    assert card["rolled_back_files"] == [{"file_id": "f6", "title": "第六章"}]
    assert "unfinished_files" not in card
    assert not any(e.type == StreamEventType.TEXT for e in events)
    assert not req_ctx.has_pending_empty_file()


async def test_tool_call_exhaustion_keeps_files_whose_body_was_written():
    rollback = MagicMock(return_value=set())
    with (
        patch("agent.core.empty_files.probe_pending_file_body", return_value="written"),
        patch("agent.core.empty_files.rollback_unfinished_empty_files", rollback),
    ):
        events = await _collect(
            _state(), _runner([[_exhausted()]], before=lambda ctx: ctx.set_pending_empty_file("f6", "第六章"))
        )

    rollback.assert_not_called()
    [card] = [e.data for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert card == {"layer": "tool_call", "iterations_used": 60, "max_iterations": 60}, "没有空文件时卡片不变"


async def test_tool_call_exhaustion_reports_an_empty_file_that_could_not_be_rolled_back():
    with (
        patch("agent.core.empty_files.probe_pending_file_body", return_value="empty"),
        patch("agent.core.empty_files.rollback_unfinished_empty_files", MagicMock(return_value=set())),
    ):
        events = await _collect(
            _state(), _runner([[_exhausted()]], before=lambda ctx: ctx.set_pending_empty_file("f6", "第六章"))
        )

    [card] = [e.data for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert card["unfinished_files"] == [{"file_id": "f6", "title": "第六章"}]
    assert "rolled_back_files" not in card


@pytest.mark.parametrize(
    ("messages_left", "english", "expected"),
    [
        (True, False, run_support.WRAP_UP_TEXT),
        (None, False, run_support.WRAP_UP_TEXT),
        (False, False, run_support.WRAP_UP_TEXT_NO_MESSAGES_LEFT),
        (True, True, run_support.WRAP_UP_TEXT_EN),
        (False, True, run_support.WRAP_UP_TEXT_NO_MESSAGES_LEFT_EN),
    ],
)
async def test_wrap_up_does_not_say_reply_continue_once_today_is_used_up(messages_left, english, expected):
    """最后一条免费消息撞上收尾：回复「继续」发不出去，不再这样说；读不到额度时保持原说明。"""
    meter = AgentRunMeter(wrap_up_after_s=0)
    steering = iter([[{"id": "st-1", "content": "再加一段"}]])

    async def get_steering_messages(**_kwargs):
        return next(steering, [])

    from agent.loop.engine import run_loop_agent_streaming

    state = _state(run_meter=meter, language="en" if english else "zh")
    with (
        patch("agent.loop.engine.run_native_streaming_agent", _runner([[]])),
        patch("agent.loop.run_support._ai_messages_left_today", return_value=messages_left),
    ):
        events = [e async for e in run_loop_agent_streaming(state, get_steering_messages=get_steering_messages)]

    texts = "".join(str(e.data.get("text") or "") for e in events if e.type == StreamEventType.TEXT)
    assert texts.endswith(expected)
    [card] = [e.data for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert card["closing_reply"] is False
    assert card["reason"] == (run_support.WRAP_UP_CARD_REASON_EN if english else run_support.WRAP_UP_CARD_REASON)


# 回复里写成文字、没有执行的工具调用：只按协议结构识别，如实记为未完成，文字原样流出。
_TEXTUAL_CALL = (
    "好的，我来建第七章。\n<tool_call>]<]minimax[>[<invoke name=\"create_file\">]<]minimax[>["
    "<title>第七章</title>]<]minimax[>[</invoke>]<]minimax[>[</tool_call>"
)


def _deltas(text: str, size: int = 7) -> list[StreamEvent]:
    return [StreamEvent(type=StreamEventType.TEXT, data={"text": text[i:i + size]}) for i in range(0, len(text), size)]


async def test_textual_tool_call_after_the_last_tool_event_is_flagged_once_and_text_is_unchanged():
    events = await _collect(_state(user_message="建第七章"), _runner([_deltas(_TEXTUAL_CALL)]))

    flagged = [e for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert len(flagged) == 1
    assert flagged[0].data["layer"] == "unexecuted_tool_text"
    assert flagged[0].data.get("last_agent") is None
    assert "limit" not in flagged[0].data
    texts = "".join(e.data.get("text", "") for e in events if e.type == StreamEventType.TEXT)
    assert _TEXTUAL_CALL in texts  # 文字逐字节原样流出，不改写、不删除
    assert not any(e.type == StreamEventType.TOOL_USE for e in events)  # 不把文字当工具执行


async def test_textual_call_followed_by_a_real_tool_event_is_not_flagged():
    real_after = [
        *_deltas(_TEXTUAL_CALL),
        StreamEvent(type=StreamEventType.TOOL_USE, data={"id": "q1", "name": "query_files", "status": "complete", "input": {}}),
        StreamEvent(type=StreamEventType.TOOL_RESULT, data={"tool_use_id": "q1", "name": "query_files", "result": {}}),
        StreamEvent(type=StreamEventType.TEXT, data={"text": "看过了。"}),
    ]
    events = await _collect(_state(user_message="建第七章"), _runner([real_after]))

    assert not [e for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]


# 文件流续写：只有这次 run 建过文件、回复停在写完的 </file>（或新正文的 EOF）上才接着跑一次。
def _create_events() -> list[StreamEvent]:
    payload = {"content": [{"type": "text", "text": json.dumps({"status": "success"})}]}
    return [
        StreamEvent(type=StreamEventType.TOOL_USE, data={"id": "c1", "name": "create_file", "status": "complete", "input": {}}),
        StreamEvent(type=StreamEventType.TOOL_RESULT, data={"tool_use_id": "c1", "name": "create_file", "result": payload}),
    ]


def _counting_runner(runs: list[list[StreamEvent]], calls: list[str]):
    inner = _runner(runs)

    async def fake(*, state, **kwargs):
        calls.append(str(state.get("user_message") or ""))
        async for event in inner(state=state, **kwargs):
            yield event

    return fake


_BODY = StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n第二集正文。\n</file>\n"})
_DONE = StreamEvent(type=StreamEventType.TEXT, data={"text": "第2集写好了。"})


def _saving_runner(runs: list[list[StreamEvent]], saves: list[list[tuple[str, ...]]], calls: list[str]):
    """每次 run 开始时按 saves 记下这次 run 确认落库的正文（StreamAdapter 保存点记的同一份结构化事实）。

    每项是 (file_id, title) 或 (file_id, title, file_type)。"""
    pending_saves = list(saves)

    def before(req_ctx: AgentRequestContext):
        for file_id, title, *file_type in pending_saves.pop(0) if pending_saves else []:
            req_ctx.mark_chapter_body_saved(file_id, title, *file_type)

    inner = _runner(runs, before=before)

    async def fake(*, state, **kwargs):
        calls.append(str(state.get("user_message") or ""))
        async for event in inner(state=state, **kwargs):
            yield event

    return fake


async def test_reply_with_summary_after_a_saved_body_is_self_checked():
    """正文保存后模型多写了一句总结：是否续跑看保存事实，不看 </file> 之后有没有文字。"""
    calls: list[str] = []
    await _collect(
        _state(user_message="写第1到3集"),
        _saving_runner([[*_create_events(), _BODY, _DONE], [_DONE]], [[("ep2", "第2集")]], calls),
    )

    assert len(calls) == 2
    assert calls[1].startswith("[系统提醒] 上一次回复写完的正文已保存")
    assert "《第2集》" in calls[1]
    # 作者已经看到「第2集写好了。」：续跑只自查，不再要求重复一段总结。
    assert "你也已经回复过作者" in calls[1] and "不要重复刚才给作者的总结" in calls[1]
    assert "全部完成后用一到三句话回复作者" not in calls[1]


async def test_saved_body_ending_on_its_file_block_asks_for_the_one_summary():
    """停在 </file> 上（作者还没看到任何话）：续跑说明照旧要求自查后回复作者。"""
    calls: list[str] = []
    await _collect(
        _state(user_message="写第2集"),
        _saving_runner([[*_create_events(), _BODY], [_DONE]], [[("ep2", "第2集", "script")]], calls),
    )

    assert len(calls) == 2
    assert "全部完成后用一到三句话回复作者" in calls[1]
    assert "你也已经回复过作者" not in calls[1]


async def test_saved_notes_body_followed_by_a_summary_is_not_continued():
    """只保存了大纲 / 人物等资料文件、之后已经回复作者：不为它续跑自查（照旧只在停在 </file> 上时续跑）。"""
    calls: list[str] = []
    await _collect(
        _state(user_message="写大纲"),
        _saving_runner([[*_create_events(), _BODY, _DONE], [_DONE]], [[("o1", "大纲", "outline")]], calls),
    )

    assert len(calls) == 1


async def test_resaving_an_already_self_checked_body_with_a_summary_is_not_continued():
    calls: list[str] = []
    await _collect(
        _state(user_message="写第2集"),
        _saving_runner(
            [[*_create_events(), _BODY], [_DONE], [_DONE]],
            [[("ep2", "第2集")], [("ep2", "第2集")]],
            calls,
        ),
    )

    assert len(calls) == 2


async def test_summary_after_a_file_block_that_was_not_saved_is_not_continued():
    calls: list[str] = []
    await _collect(_state(user_message="写第2集"), _counting_runner([[*_create_events(), _BODY, _DONE]], calls))

    assert len(calls) == 1


async def test_file_block_without_a_create_in_the_run_is_not_continued():
    calls: list[str] = []
    await _collect(_state(user_message="写方案"), _counting_runner([[_BODY]], calls))

    assert len(calls) == 1


async def test_new_body_at_an_unclosed_eof_continues_once():
    calls: list[str] = []
    unclosed = StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n第二集正文。\n"})
    await _collect(_state(user_message="写第2集"), _counting_runner([[*_create_events(), unclosed], [_DONE]], calls))

    assert len(calls) == 2
    assert calls[1].startswith("[系统提醒] 上一次回复写完的正文已保存")


async def test_last_allowed_run_does_not_schedule_a_continuation():
    from agent.loop.engine import run_loop_agent_streaming

    calls: list[str] = []
    runner = _counting_runner([[*_create_events(), _BODY], [_DONE]], calls)
    with patch("agent.loop.engine.run_native_streaming_agent", runner):
        _ = [event async for event in run_loop_agent_streaming(_state(user_message="写第2集"), max_runs=1)]

    assert len(calls) == 1


async def test_self_check_hitting_wrap_up_after_saved_body_with_summary_finishes_cleanly():
    """正文已落库且模型已写过总结，紧接着的自查尾巴撞上收尾时间时正常完成：不发 wall_clock 暂停卡。"""
    from agent.loop.engine import run_loop_agent_streaming

    meter = AgentRunMeter(wrap_up_after_s=0)
    calls: list[str] = []
    runner = _saving_runner(
        [[*_create_events(), _BODY, _DONE], [_DONE]],
        [[("ep2", "第2集", "script")]],
        calls,
    )
    with patch("agent.loop.engine.run_native_streaming_agent", runner):
        events = [event async for event in run_loop_agent_streaming(_state(user_message="写第2集", run_meter=meter))]

    assert len(calls) == 1
    assert not [e for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    texts = "".join(str(e.data.get("text") or "") for e in events if e.type == StreamEventType.TEXT)
    assert "回复「继续」" not in texts


@pytest.mark.parametrize(
    ("english", "title", "expected_snippet", "forbidden_snippet"),
    [
        (False, "第2集 暗涌", "《第2集 暗涌》", "回复「继续」"),
        (True, "Episode 2: Undertow", '"Episode 2: Undertow"', 'Reply "continue"'),
    ],
)
async def test_self_check_hitting_wrap_up_right_after_file_block_emits_saved_note_without_pause_card(
    english: bool,
    title: str,
    expected_snippet: str,
    forbidden_snippet: str,
):
    """正文已落库、回复停在 </file> 上还没给作者写总结，自查尾巴撞上收尾时间：补一句确定性的已保存说明并正常收尾，不发暂停卡。"""
    from agent.loop.engine import run_loop_agent_streaming

    meter = AgentRunMeter(wrap_up_after_s=0)
    calls: list[str] = []
    runner = _saving_runner(
        [[*_create_events(), _BODY], [_DONE]],
        [[("ep2", title, "script")]],
        calls,
    )
    state = _state(user_message="写第2集", run_meter=meter, language="en" if english else "zh")
    with patch("agent.loop.engine.run_native_streaming_agent", runner):
        events = [event async for event in run_loop_agent_streaming(state)]

    assert len(calls) == 1
    assert not [e for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    texts = "".join(str(e.data.get("text") or "") for e in events if e.type == StreamEventType.TEXT)
    assert expected_snippet in texts
    assert forbidden_snippet not in texts


@pytest.mark.parametrize(
    ("english", "expected"),
    [
        (False, "正文已保存"),
        (True, "The text is saved"),
    ],
)
async def test_self_check_wrap_up_without_a_title_uses_the_saved_body_fallback(english: bool, expected: str):
    """已落库的正文没有可用标题时，收尾仍明确告知作者正文已保存。"""
    from agent.loop.run_support import wrap_up_self_check_skipped_text

    assert expected in wrap_up_self_check_skipped_text(english, ["", "   "])


async def test_cut_body_hitting_wrap_up_still_emits_wall_clock_pause_card():
    """正文写到输出上限被中途截断（cut_body）时撞上收尾时间：章节确实没写完，照旧发 wall_clock 暂停卡。"""
    from agent.loop.engine import run_loop_agent_streaming
    from agent.runtime.runner import OUTPUT_CAPPED_KEY

    meter = AgentRunMeter(wrap_up_after_s=0)

    async def capped_runner(*, state, agent_type, system_prompt, get_steering_messages=None, **_kwargs):
        state["request_context"].mark_cut_body_saved("ch3", "第3章 灯塔")
        yield StreamEvent(type=StreamEventType.MESSAGE_START, data={"agent_type": agent_type})
        for ev in _create_events():
            yield ev
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n半截正文没闭合"})
        state["run_items"] = [{"role": "user", "content": "x"}]
        yield StreamEvent(
            type=StreamEventType.MESSAGE_END,
            data={"stop_reason": "end_turn", OUTPUT_CAPPED_KEY: True},
        )

    with (
        patch("agent.loop.engine.run_native_streaming_agent", capped_runner),
        patch("agent.loop.run_support.read_body_tail", return_value=("第3章 灯塔", "半截正文没闭合")),
        patch("agent.loop.run_support._ai_messages_left_today", return_value=True),
    ):
        events = [event async for event in run_loop_agent_streaming(_state(user_message="写第3章", run_meter=meter))]

    [card] = [e.data for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert card["layer"] == "collaboration"
    assert card["limit"] == "wall_clock"


async def test_outline_ending_on_file_block_hitting_wrap_up_still_emits_wall_clock_pause_card():
    """资料文件（outline）落库并停在 </file> 上时撞上收尾时间：不是章节写后自查（可能刚开始搭设定还没写正文），照旧发 wall_clock 暂停卡。"""
    from agent.loop.engine import run_loop_agent_streaming

    meter = AgentRunMeter(wrap_up_after_s=0)
    calls: list[str] = []
    runner = _saving_runner(
        [[*_create_events(), _BODY], [_DONE]],
        [[("o1", "分章大纲", "outline")]],
        calls,
    )
    with (
        patch("agent.loop.engine.run_native_streaming_agent", runner),
        patch("agent.loop.run_support._ai_messages_left_today", return_value=True),
    ):
        events = [event async for event in run_loop_agent_streaming(_state(user_message="先建大纲再写第1章", run_meter=meter))]

    assert len(calls) == 1
    [card] = [e.data for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert card["layer"] == "collaboration"
    assert card["limit"] == "wall_clock"


async def test_non_output_capped_cut_body_hitting_wrap_up_still_emits_wall_clock_pause_card():
    """cut_bodies 非空但 output_capped=False（如中途被其他机制截断补全）时撞上收尾时间：章节未完整闭合，不得误判为 self_check 正常结束。"""
    from agent.loop.engine import run_loop_agent_streaming

    meter = AgentRunMeter(wrap_up_after_s=0)

    async def cut_without_cap_runner(*, state, agent_type, system_prompt, get_steering_messages=None, **_kwargs):
        state["request_context"].mark_chapter_body_saved("ch1", "第1章 起航", "draft")
        state["request_context"].mark_cut_body_saved("ch2", "第2章 暗礁")
        yield StreamEvent(type=StreamEventType.MESSAGE_START, data={"agent_type": agent_type})
        for ev in _create_events():
            yield ev
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n半截第二章"})
        state["run_items"] = [{"role": "user", "content": "x"}]
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    with (
        patch("agent.loop.engine.run_native_streaming_agent", cut_without_cap_runner),
        patch("agent.loop.run_support._ai_messages_left_today", return_value=True),
    ):
        events = [event async for event in run_loop_agent_streaming(_state(user_message="写第1章和第2章", run_meter=meter))]

    [card] = [e.data for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert card["layer"] == "collaboration"
    assert card["limit"] == "wall_clock"


async def test_self_check_run_soft_landing_on_wall_clock_finishes_cleanly_without_pause_card():
    """第 1 次 run 已把章节落库，第 2 次自查 run 经 RunExecutionPolicy 延迟 wall_clock 软着陆：
    无待写空文件/残稿时直接按 end_turn 正常收尾，不发暂停卡。"""
    from agent.loop.engine import run_loop_agent_streaming

    meter = AgentRunMeter(wrap_up_after_s=600)
    run_count = 0
    seen_defer_flags: list[bool] = []

    async def two_runs(*, state, agent_type, system_prompt, get_steering_messages=None, run_policy=None, **_kwargs):
        nonlocal run_count
        run_count += 1
        seen_defer_flags.append(bool(run_policy and run_policy.defer_wall_clock_soft_landing))
        yield StreamEvent(type=StreamEventType.MESSAGE_START, data={"agent_type": agent_type})
        if run_count == 1:
            state["request_context"].mark_chapter_body_saved("ch4", "第4章 死册与名额", "draft")
            for ev in _create_events():
                yield ev
            yield _BODY
            state["run_items"] = [{"role": "user", "content": "x"}]
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})
            return
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": "《第4章 死册与名额》已写完并存入正文目录，3560 字。"})
        assert run_policy is not None and run_policy.defer_wall_clock_soft_landing is True
        run_policy.deferred_wall_clock_exhausted = {
            "layer": "tool_call",
            "limit": "wall_clock",
            "reason": "时间快用完了",
            "last_agent": None,
        }
        yield StreamEvent(
            type=StreamEventType.MESSAGE_END,
            data={"stop_reason": "end_turn", "usage": {"total_tokens": 120}},
        )

    with patch("agent.loop.engine.run_native_streaming_agent", two_runs):
        events = [event async for event in run_loop_agent_streaming(_state(user_message="写第4章", run_meter=meter))]

    assert run_count == 2
    assert seen_defer_flags == [True, True]
    assert not [e for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    msg_ends = [e.data for e in events if e.type == StreamEventType.MESSAGE_END]
    assert [m["stop_reason"] for m in msg_ends] == ["end_turn", "end_turn"]


async def test_empty_file_correction_after_output_cap_gives_concise_thinking_guidance():
    """create_file 后因思考过长撞上 output_capped 仍为空文件时，纠偏说明明确指出输出上限并要求简短思考、首行直接输出 <file>。"""
    from agent.loop.engine import _settle_pending_empty_files

    req_ctx = AgentRequestContext(session=None, user_id="u1", project_id="p1", session_id="s1")
    ok, _ = req_ctx.try_reserve_pending_empty_file("res-1", "排布总表")
    assert ok
    req_ctx.bind_pending_empty_file("res-1", "f-table", "排布总表", "2026-11-19T00:00:00Z")

    with (
        patch("agent.core.empty_files.probe_pending_file_body", return_value="unwritten"),
        patch("agent.core.empty_files.resume_target_version", return_value=("2026-11-19T00:00:00Z", 0)),
    ):
        context, resume_event, notices, settle_events = await _settle_pending_empty_files(
            req_ctx,
            can_correct=True,
            english=False,
            body_cut=False,
            output_capped=True,
        )

    assert resume_event is not None
    assert notices == [] and settle_events == []
    assert "单次输出上限" in (context or "")
    assert "思考尽量简短" in (context or "")
    assert "第一行直接输出 <file>" in (context or "")


@pytest.mark.parametrize("reason", ["started_new_file", "output_capped"])
async def test_self_check_soft_landing_keeps_wall_clock_pause_card_when_new_file_started_or_output_capped(reason: str):
    """第 2 次 run 虽以 self_check 进入，但若期间又新建了文件（如第2章细纲）或总结撞上 output_capped，
    不得静默吞掉 wall_clock 暂停卡。"""
    from agent.loop.engine import run_loop_agent_streaming
    from agent.runtime.runner import OUTPUT_CAPPED_KEY

    meter = AgentRunMeter(wrap_up_after_s=600)
    run_count = 0

    async def two_runs(*, state, agent_type, system_prompt, get_steering_messages=None, run_policy=None, **_kwargs):
        nonlocal run_count
        run_count += 1
        yield StreamEvent(type=StreamEventType.MESSAGE_START, data={"agent_type": agent_type})
        if run_count == 1:
            state["request_context"].mark_chapter_body_saved("ch1", "第1章 起航", "draft")
            for ev in _create_events():
                yield ev
            yield _BODY
            state["run_items"] = [{"role": "user", "content": "x"}]
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})
            return
        if reason == "started_new_file":
            for ev in _create_events():
                yield ev
            yield _BODY
        else:
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "半句被截断的总结"})
        assert run_policy is not None and run_policy.defer_wall_clock_soft_landing is True
        run_policy.deferred_wall_clock_exhausted = {
            "layer": "tool_call",
            "limit": "wall_clock",
            "reason": "时间快用完了",
            "last_agent": None,
        }
        msg_end_data: dict = {"stop_reason": "end_turn"}
        if reason == "output_capped":
            msg_end_data[OUTPUT_CAPPED_KEY] = True
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data=msg_end_data)

    with patch("agent.loop.engine.run_native_streaming_agent", two_runs):
        events = [event async for event in run_loop_agent_streaming(_state(user_message="写第1章和第2章", run_meter=meter))]

    [card] = [e.data for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert card["limit"] == "wall_clock"


async def test_runner_and_engine_end_to_end_deferred_wall_clock_policy():
    """真实 runner + engine + StreamAdapter 联调 RunExecutionPolicy(defer_wall_clock_soft_landing=True)：
    runner 不再发伪造的 run_deadline_exceeded 等 engine 改写；无未完待写文件时直接按 end_turn 收尾。"""
    from unittest.mock import AsyncMock

    from agent.loop.engine import run_loop_agent_streaming
    from agent.runtime.types import ResponseDone, TextDelta
    from agent.stream_adapter import StreamAdapter

    meter = AgentRunMeter(wrap_up_after_s=600)
    run_call_inputs: list[list] = []
    run_idx = 0

    class _DeferredWallClockClient:
        served_model = "mock-model"

        def __init__(self, idx: int) -> None:
            self._run_idx = idx
            self._turn = 0

        async def stream_turn(self, turn_input):
            self._turn += 1
            if self._turn == 1:
                run_call_inputs.append(list(turn_input.items))
            if self._run_idx == 1 and self._turn == 1:
                yield ResponseDone(
                    output_items=[
                        {
                            "type": "function_call",
                            "call_id": "c1",
                            "name": "create_file",
                            "arguments": "{}",
                        }
                    ]
                )
            elif self._run_idx == 1:
                yield TextDelta(delta="<file>\n第1章正文。\n</file>")
                yield ResponseDone(
                    output_items=[
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "<file>\n第1章正文。\n</file>"}],
                        }
                    ]
                )
            else:
                yield TextDelta(delta="第1章已保存。")
                yield ResponseDone(
                    output_items=[
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "第1章已保存。"}],
                        }
                    ]
                )

    def make_client(*_args, **_kwargs):
        nonlocal run_idx
        run_idx += 1
        if run_idx == 2:
            # 第 2 次（self_check）run 触发墙钟软着陆
            meter.wrap_up_after_s = 0
        return _DeferredWallClockClient(run_idx)

    state = _state(user_message="写第1章", run_meter=meter)
    req_ctx = state["request_context"]

    async def fake_create(_args):
        req_ctx.mark_chapter_body_saved("ch1", "第1章", "draft")
        return '{"status":"success"}'

    adapter = StreamAdapter()
    with (
        patch("agent.runtime.runner.FailoverStreamClient", side_effect=make_client),
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="mock-model")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
        patch.dict("agent.runtime.tool_executor.TOOL_FUNCTIONS", {"create_file": fake_create}),
    ):
        sse_events = [
            sse async for sse in adapter.process_workflow_events(run_loop_agent_streaming(state))
        ]

    assert run_idx == 2
    # 单一历史续跑：第 2 次 run 在第 1 次 run_items 后严格只追加
    assert run_call_inputs[1][: len(run_call_inputs[0])] == run_call_inputs[0]
    exhausted = [e for e in sse_events if getattr(e.type, "value", "") == "iteration_exhausted"]
    assert exhausted == []
    assert adapter.get_last_message_metadata()["stop_reason"] == "end_turn"


@pytest.mark.parametrize(
    ("english", "title", "expected_snippet", "forbidden_snippet"),
    [
        (False, "第十章 夜雨", "《第十章 夜雨》已保存", "回复「继续」"),
        (True, "Chapter 10: Night Rain", '"Chapter 10: Night Rain" saved', 'Reply "continue"'),
    ],
)
async def test_chapter_write_run_soft_landing_on_wall_clock_after_file_block_finishes_cleanly_with_saved_summary(
    english: bool,
    title: str,
    expected_snippet: str,
    forbidden_snippet: str,
):
    """OBS-05 回归：真实 runner + engine + StreamAdapter 联调。
    写章 run 本身在 </file> 写完落库后撞上内层 wall_clock 软着陆（无任何 </file> 后的聊天回复）时，
    不得留下空白正文 + wall_clock 暂停卡；应补发确定性的已保存说明并按 end_turn 正常收尾。"""
    from unittest.mock import AsyncMock

    from agent.loop.engine import run_loop_agent_streaming
    from agent.runtime.types import ResponseDone, TextDelta
    from agent.stream_adapter import StreamAdapter, StreamAdapterConfig

    meter = AgentRunMeter(wrap_up_after_s=600)

    class _ChapterSoftLandClient:
        served_model = "mock-model"

        def __init__(self) -> None:
            self._turn = 0

        async def stream_turn(self, _turn_input):
            self._turn += 1
            if self._turn == 1:
                yield ResponseDone(
                    output_items=[
                        {
                            "type": "function_call",
                            "call_id": "wc-10",
                            "name": "write_chapter",
                            "arguments": "{}",
                        }
                    ]
                )
                return
            body = "<file>\n" + ("夜雨敲窗，灯影摇曳。" * 40) + "\n</file>"
            yield TextDelta(delta=body)
            yield ResponseDone(
                output_items=[
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": body}],
                    }
                ]
            )

    state = _state(
        user_message="写第十章正文",
        run_meter=meter,
        language="en" if english else "zh",
    )
    req_ctx = state["request_context"]

    async def fake_write_chapter(_args):
        # 模拟写章定位后进入第 2 次模型调用前已跨过 wrap_up_after_s，触发内层 LOOP_TIME_LANDING_PROMPT。
        meter.wrap_up_after_s = 0
        req_ctx.set_pending_empty_file("ch10", title)
        return json.dumps(
            {
                "status": "success",
                "data": {
                    "id": "ch10",
                    "title": title,
                    "file_type": "draft",
                    "action": "created",
                    "awaiting_body": True,
                },
            },
            ensure_ascii=False,
        )

    adapter = StreamAdapter(StreamAdapterConfig(request_context=req_ctx, run_meter=meter))
    with (
        patch.object(adapter, "_save_file_content_sync", return_value=(True, True)),
        patch("agent.runtime.runner.FailoverStreamClient", return_value=_ChapterSoftLandClient()),
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="mock-model")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
        patch.dict("agent.runtime.tool_executor.TOOL_FUNCTIONS", {"write_chapter": fake_write_chapter}),
    ):
        sse_events = [
            sse async for sse in adapter.process_workflow_events(run_loop_agent_streaming(state))
        ]

    exhausted = [e for e in sse_events if getattr(e.type, "value", "") == "iteration_exhausted"]
    assert exhausted == []
    assert adapter.get_last_message_metadata()["stop_reason"] == "end_turn"
    chat_text = "".join(
        str(e.data.get("text") or "")
        for e in sse_events
        if getattr(e.type, "value", "") == "content"
    )
    assert expected_snippet in chat_text
    assert "夜雨敲窗" not in chat_text  # 正文已写入文件而非漏入聊天
    assert forbidden_snippet not in chat_text
    assert not req_ctx.has_pending_empty_file()
    assert state.get("run_items")


@pytest.mark.parametrize(
    "case",
    ["summary_after_file", "outline_only", "pending_empty_file", "wall_clock_interrupted", "steering_present"],
)
async def test_chapter_write_run_soft_landing_keeps_pause_card_when_not_clean_content_file_end(case: str):
    """非「完整正文刚在 </file> 落库且仅剩自查」场景撞上内层 wall_clock 软着陆时，照旧保留 wall_clock 暂停卡。"""
    from agent.loop.engine import run_loop_agent_streaming

    meter = AgentRunMeter(wrap_up_after_s=0)
    steering = iter([[{"id": "st-1", "content": "顺便改一下结局"}]]) if case == "steering_present" else iter([])

    async def get_steering(**_kwargs):
        return next(steering, [])

    async def fake_runner(*, state, agent_type, system_prompt, get_steering_messages=None, run_policy=None, **_kwargs):
        assert run_policy is not None and run_policy.defer_wall_clock_soft_landing is True
        req_ctx = state["request_context"]
        yield StreamEvent(type=StreamEventType.MESSAGE_START, data={"agent_type": agent_type})
        for ev in _create_events():
            yield ev
        if case == "outline_only":
            req_ctx.mark_chapter_body_saved("o1", "分章大纲", "outline")
            yield _BODY
        elif case == "summary_after_file":
            req_ctx.mark_chapter_body_saved("ch10", "第十章", "draft")
            yield _BODY
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "第十章已保存，第十一章请回复继续。"})
        elif case == "pending_empty_file":
            req_ctx.mark_chapter_body_saved("ch10", "第十章", "draft")
            req_ctx.set_pending_empty_file("ch11", "第十一章")
            yield _BODY
        elif case == "wall_clock_interrupted":
            req_ctx.mark_chapter_body_saved("ch10", "第十章", "draft")
            yield _BODY
            run_policy.wall_clock_interrupted = True
        else:
            req_ctx.mark_chapter_body_saved("ch10", "第十章", "draft")
            yield _BODY
            yield _DONE
        run_policy.last_reply_finished = case != "wall_clock_interrupted"
        run_policy.deferred_wall_clock_exhausted = {
            "layer": "tool_call",
            "limit": "wall_clock",
            "reason": "时间快用完了",
        }
        state["run_items"] = [{"role": "user", "content": "x"}]
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    with (
        patch("agent.loop.engine.run_native_streaming_agent", fake_runner),
        patch("agent.loop.run_support._ai_messages_left_today", return_value=True),
        patch("agent.core.empty_files.probe_pending_file_body", return_value="empty"),
        patch("agent.core.empty_files.rollback_unfinished_empty_files", return_value={"ch11"}),
    ):
        events = [
            e
            async for e in run_loop_agent_streaming(
                _state(user_message="写第十章", run_meter=meter),
                get_steering_messages=get_steering if case == "steering_present" else None,
            )
        ]

    [card] = [e.data for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    assert card["limit"] == "wall_clock"
    # 停在 </file> 上、被截停：不算给作者写完了收尾回复；作者插话不改变回复已经写完的事实。
    assert card["closing_reply"] is (case in {"summary_after_file", "steering_present"})
    if case == "outline_only":
        texts = "".join(str(e.data.get("text") or "") for e in events if e.type == StreamEventType.TEXT)
        assert run_support.WRAP_UP_TEXT in texts
    if case == "pending_empty_file":
        assert card["rolled_back_files"] == [{"file_id": "ch11", "title": "第十一章"}]


async def test_self_check_run_soft_landing_without_reply_after_file_block_emits_saved_summary():
    """第 1 次 run 停在 </file> 上，第 2 次自查 run 撞上内层 wall_clock 且未产出任何聊天文字时，补发确定性已保存说明。"""
    from agent.loop.engine import run_loop_agent_streaming

    meter = AgentRunMeter(wrap_up_after_s=600)
    run_count = 0

    async def two_runs(*, state, agent_type, system_prompt, get_steering_messages=None, run_policy=None, **_kwargs):
        nonlocal run_count
        run_count += 1
        yield StreamEvent(type=StreamEventType.MESSAGE_START, data={"agent_type": agent_type})
        if run_count == 1:
            state["request_context"].mark_chapter_body_saved("ch4", "第4章 死册与名额", "draft")
            for ev in _create_events():
                yield ev
            yield _BODY
            state["run_items"] = [{"role": "user", "content": "x"}]
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})
            return
        assert run_policy is not None and run_policy.defer_wall_clock_soft_landing is True
        run_policy.deferred_wall_clock_exhausted = {
            "layer": "tool_call",
            "limit": "wall_clock",
            "reason": "时间快用完了",
        }
        run_policy.wall_clock_interrupted = True
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    with patch("agent.loop.engine.run_native_streaming_agent", two_runs):
        events = [event async for event in run_loop_agent_streaming(_state(user_message="写第4章", run_meter=meter))]

    assert run_count == 2
    assert not [e for e in events if e.type == StreamEventType.ITERATION_EXHAUSTED]
    texts = "".join(str(e.data.get("text") or "") for e in events if e.type == StreamEventType.TEXT)
    assert "《第4章 死册与名额》已保存" in texts
    assert "回复「继续」" not in texts


_LANDED_REPLY = "第一章改好了，第二章还没写。"


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("reply", True),
        # 收尾提醒之后又试了两次工具、第三次才写回复：回复照样完整送达。
        ("reply_after_blocked_tools", True),
        ("prose_before_blocked_tools", False),
        ("reasoning_cut", False),
        ("output_capped", False),
        # 有文字、没撞输出上限，但供应商中途断开：停在半句上，不算写完。
        ("content_filter", False),
        ("incomplete_eof", False),
        ("prose_then_unexecuted_call", False),
        # 工具之后只有泄漏的协议残片：StreamAdapter 全部剥掉，作者什么也没看到。
        ("stripped_protocol", False),
        # 插话在最后一次工具之后、或回复写完之后才到：回复照样完整送达，插话另记为没看到。
        ("steering_before_reply", True),
        ("steering_after_reply", True),
    ],
)
async def test_time_limit_card_says_whether_a_closing_reply_reached_the_author(case: str, expected: bool):
    """真实 runner + engine + StreamAdapter：卡上的 closing_reply 与最后一次工具之后实际发给作者的文字一致。"""
    from unittest.mock import AsyncMock

    from agent.core.events import iteration_exhausted_status_card
    from agent.loop.engine import run_loop_agent_streaming
    from agent.runtime.types import ReasoningDelta, ResponseDone, TextDelta
    from agent.stream_adapter import StreamAdapter, StreamAdapterConfig

    meter = AgentRunMeter(wrap_up_after_s=600)

    def message(text: str, **done):
        item = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}
        return [TextDelta(delta=text), ResponseDone(output_items=[item], **done)]

    def tool(call_id: str, text: str = ""):
        call = {"type": "function_call", "call_id": call_id, "name": "search_files", "arguments": "{}"}
        return [*([TextDelta(delta=text)] if text else []), ResponseDone(output_items=[call])]

    replies = {
        "reply": [message(_LANDED_REPLY)],
        "reply_after_blocked_tools": [tool("b1"), tool("b2"), message(_LANDED_REPLY)],
        "prose_before_blocked_tools": [tool(f"b{i}", "我再看一眼。") for i in range(3)],
        "reasoning_cut": [[ReasoningDelta("还在想。"), *message("来不及了")]],
        "output_capped": [message(_LANDED_REPLY, output_capped=True, stop_basis="max_output_tokens")],
        "content_filter": [message("第一章改好了，第二", stop_basis="content_filter")],
        "incomplete_eof": [message("第一章改好了，第二", stop_basis="incomplete_eof")],
        "steering_before_reply": [message(_LANDED_REPLY)],
        "steering_after_reply": [message(_LANDED_REPLY)],
        "prose_then_unexecuted_call": [message("接着建第七章。\n" + _TEXTUAL_CALL)],
        "stripped_protocol": [message("</invoke></tool_call>")],
    }[case]
    turns = iter([tool("c1"), *replies])
    # 取插话的边界依次是：run 开头、工具之后、run 结束后。
    arrives_at = {"steering_before_reply": 2, "steering_after_reply": 3}.get(case)
    polls = 0

    async def get_steering():
        nonlocal polls
        polls += 1
        return [{"id": "st-1", "content": "结局改成喜剧"}] if polls == arrives_at else []

    class _Client:
        served_model = "mock-model"

        async def stream_turn(self, _turn_input):
            for event in next(turns):
                yield event

    async def fake_search(_args):
        meter.wrap_up_after_s = 0
        if case == "reasoning_cut":
            meter.reasoning_cut_after_s = 0
        return '{"status":"success","data":[]}'

    state = _state(user_message="改第一章，再写第二章", run_meter=meter)
    adapter = StreamAdapter(StreamAdapterConfig(request_context=state["request_context"], run_meter=meter))
    with (
        patch("agent.runtime.runner.FailoverStreamClient", return_value=_Client()),
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="mock-model")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
        patch.dict("agent.runtime.tool_executor.TOOL_FUNCTIONS", {"search_files": fake_search}),
    ):
        sent = [
            sse
            async for sse in adapter.process_workflow_events(
                run_loop_agent_streaming(state, get_steering_messages=get_steering)
            )
        ]

    kinds = [sse.type.value for sse in sent]
    card = next(sse.data for sse in sent if sse.type.value == "iteration_exhausted" and sse.data.get("limit"))
    assert card["limit"] == "wall_clock"
    assert card["closing_reply"] is expected
    assert iteration_exhausted_status_card(card)["closingReply"] is expected
    assert adapter.get_last_message_metadata()["stop_reason"] == "run_deadline_exceeded"
    last_tool = max(i for i, kind in enumerate(kinds) if kind == "tool_result")
    after = "".join(sse.data["text"] for sse in sent[last_tool:] if sse.type.value == "content")
    if expected:
        assert after == _LANDED_REPLY
    elif case not in {"output_capped", "content_filter", "incomplete_eof", "prose_then_unexecuted_call"}:
        assert after.strip() == ""
    # 上方回复没有回应的插话仍按「没交给模型」记账，由「AI 没有看到」的提示说明，卡片不替它作答。
    assert state.get("pending_steering") == (["结局改成喜剧"] if arrives_at else None)
    assert not state.get("steering_delivered")


@pytest.mark.parametrize("steered", [False, True])
async def test_loop_top_time_limit_card_keeps_a_reply_already_delivered(steered: bool):
    """回复写完之后才因为要续跑（核对正文，或作者刚插了话）而撞上收尾时间：回复作者已经看到，不能说没来得及写。"""
    from agent.loop.engine import run_loop_agent_streaming
    from agent.stream_adapter import StreamAdapter, StreamAdapterConfig

    async def runner(*, state, agent_type, system_prompt, get_steering_messages=None, run_policy=None, **_kwargs):
        state["request_context"].mark_chapter_body_saved("ch1", "第1章", "draft")
        if not steered:
            # 本次 run 里有一段按截断补全保存的正文：需要续跑核对，不能按正常完成收尾。
            state["request_context"].mark_cut_body_saved("ch1", "第1章")
        yield StreamEvent(type=StreamEventType.MESSAGE_START, data={"agent_type": agent_type})
        for event in _create_events():
            yield event
        yield _DONE
        run_policy.last_reply_finished = True
        state["run_items"] = [{"role": "user", "content": "x"}]
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    async def get_steering():
        return [{"id": "st-1", "content": "结局改成喜剧"}] if steered else []

    state = _state(user_message="写第1章", run_meter=AgentRunMeter(wrap_up_after_s=0))
    adapter = StreamAdapter(StreamAdapterConfig(request_context=state["request_context"]))
    with (
        patch("agent.loop.engine.run_native_streaming_agent", runner),
        patch("agent.loop.run_support._ai_messages_left_today", return_value=True),
    ):
        sent = [
            sse
            async for sse in adapter.process_workflow_events(
                run_loop_agent_streaming(state, get_steering_messages=get_steering)
            )
        ]

    [card] = [sse.data for sse in sent if sse.type.value == "iteration_exhausted"]
    assert (card["layer"], card["limit"], card["closing_reply"]) == ("collaboration", "wall_clock", True)
