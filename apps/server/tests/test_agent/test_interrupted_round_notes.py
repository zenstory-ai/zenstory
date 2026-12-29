"""没做完的一轮怎样告诉模型：系统写的停止记录不能挂在 assistant 名下（模型会当成自己说过的话照着说），
也不能被当成作者的消息；实时历史与从消息行重建的历史逐字一致。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.core.output_truncation import (
    INTERRUPTED_ROUND_NOTES,
    INTERRUPTED_ROUND_NOTES_EN,
    SELF_CHECK_STOPPED_NOTE,
    SELF_CHECK_STOPPED_NOTE_EN,
    system_note_item,
)
from agent.core.run_meter import AgentRunMeter
from agent.core.session_loader import SessionLoader
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.loop.compaction import _is_user_turn_item
from agent.loop.history import _row_items
from agent.loop.wire_prefix_cache import is_well_formed_wire_prefix
from agent.runtime.wire import ItemWireConverter
from agent.tools.tool_context import AgentRequestContext

pytestmark = pytest.mark.unit


def _row(stop_reason: str, *, content: str = "写到一半", **metadata):
    return SimpleNamespace(
        id="row-1",
        role="assistant",
        content=content,
        tool_calls=None,
        message_metadata=json.dumps(
            {
                "engine": "loop",
                "stop_reason": stop_reason,
                "display_events": [{"type": "content", "content": content}] if content else [],
                **metadata,
            },
            ensure_ascii=False,
        ),
    )


@pytest.mark.parametrize("english", [False, True])
@pytest.mark.parametrize("stop_reason", [*INTERRUPTED_ROUND_NOTES, "output_truncated"])
def test_replayed_stop_record_is_a_system_note_not_the_assistants_words(stop_reason, english):
    items = _row_items(SessionLoader("p", "u"), _row(stop_reason), english=english)

    assert [item["content"] for item in items if item["role"] == "assistant"] == ["写到一半"]
    note = items[-1]
    assert note["role"] == "user"
    assert note["content"].startswith("[System note]" if english else "[系统提醒]")
    assert ("not a new author message" if english else "不是作者的新消息") in note["content"]
    # 压缩按真实作者轮次计数，这条不算。
    assert _is_user_turn_item(note) is False


@pytest.mark.parametrize(
    ("notes", "source_of_truth", "verdict"),
    [
        (INTERRUPTED_ROUND_NOTES, "以上一轮的回复和文件实际内容为准", "没有做完"),
        (INTERRUPTED_ROUND_NOTES_EN, "that round's reply and the actual file contents", "ended early"),
    ],
)
def test_time_limit_note_does_not_say_the_round_was_unfinished(notes, source_of_truth, verdict):
    """到时间停下的一轮可能已经做完：只说停下，不替作者判断；其他停止原因的说明不变。"""
    assert source_of_truth in notes["run_deadline_exceeded"]
    assert verdict not in notes["run_deadline_exceeded"]
    assert all(verdict in text for reason, text in notes.items() if reason != "run_deadline_exceeded")


@pytest.mark.parametrize(
    ("notes", "closed", "read_first", "self_check"),
    [
        (INTERRUPTED_ROUND_NOTES, "写入已经结束", "先读这个文件", SELF_CHECK_STOPPED_NOTE),
        (INTERRUPTED_ROUND_NOTES_EN, "Writing from that round is closed", "read it first", SELF_CHECK_STOPPED_NOTE_EN),
    ],
)
def test_every_interrupted_round_says_to_read_a_half_written_file_first(notes, closed, read_first, self_check):
    """写到一半停下后说「继续」：写入目标已经关闭，模型要先看文件，不能顺着旧的工具结果直接写正文。"""
    assert all(closed in text and read_first in text for text in notes.values())
    assert closed not in self_check


def test_status_card_record_keeps_its_facts_and_names_its_source():
    card = {"type": "iteration_exhausted", "layer": "collaboration", "iterationsUsed": 12, "maxIterations": 12,
            "reason": "先停在这里。"}
    items = _row_items(SessionLoader("p", "u"), _row("end_turn", status_cards=[card]))

    assert [item["role"] for item in items] == ["assistant", "user"]
    assert "[iteration_exhausted]\nlayer: collaboration\niterations: 12/12\nreason: 先停在这里。" in items[-1]["content"]
    assert _is_user_turn_item(items[-1]) is False


def test_interrupted_round_reaches_both_provider_formats_as_user_items():
    history = [
        {"role": "user", "content": "写第一章"},
        *_row_items(SessionLoader("p", "u"), _row("run_deadline_exceeded")),
        {"role": "user", "content": "继续"},
    ]
    note = INTERRUPTED_ROUND_NOTES["run_deadline_exceeded"]

    for wire in (ItemWireConverter.to_chat_messages(None, history), ItemWireConverter.to_responses_input(history)):
        assert [item["role"] for item in wire] == ["user", "assistant", "user", "user"]
        assert note in json.dumps(wire[2], ensure_ascii=False)
        assert "继续" in json.dumps(wire[3], ensure_ascii=False)


def test_wire_prefix_may_end_on_the_closing_note_but_not_on_another_user_item():
    base = [{"role": "user", "content": "写"}, {"role": "assistant", "content": "好"}]
    closing_texts = [
        *INTERRUPTED_ROUND_NOTES.values(), *INTERRUPTED_ROUND_NOTES_EN.values(),
        SELF_CHECK_STOPPED_NOTE, SELF_CHECK_STOPPED_NOTE_EN,
    ]
    for text in closing_texts:
        assert is_well_formed_wire_prefix([*base, system_note_item(text)]) is True
        assert _is_user_turn_item(system_note_item(text)) is False
    assert is_well_formed_wire_prefix([*base, {"role": "user", "content": "[系统提醒] 请自查。"}]) is False
    assert is_well_formed_wire_prefix([*base, {"role": "user", "content": "继续"}]) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("after_tool", [False, True])
@pytest.mark.parametrize("ended_on_file", [True, False])
async def test_clean_landing_of_a_cut_self_check_drops_the_closing_note(ended_on_file, after_tool, language):
    """自查被截停、这一轮仍按正常完成收尾：历史里不能留下到时间停下的记录，整轮的线格式前缀仍可缓存。"""
    from agent.loop.engine import run_loop_agent_streaming

    req_ctx = AgentRequestContext(session=None, user_id="u", project_id="p", session_id="s")
    saved_reply = {"role": "assistant", "content": "<file>\n正文\n</file>"}
    notes = INTERRUPTED_ROUND_NOTES_EN if language == "en" else INTERRUPTED_ROUND_NOTES
    tool_items = [
        {"type": "function_call", "call_id": "c1", "name": "read_files", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "{}"},
    ] if after_tool else []
    runs = 0

    async def fake(*, state, agent_type, system_prompt, get_steering_messages=None, run_policy=None, **_kwargs):
        nonlocal runs
        runs += 1
        yield StreamEvent(type=StreamEventType.MESSAGE_START, data={"agent_type": agent_type})
        if runs == 1:
            req_ctx.mark_chapter_body_saved("ch1", "第1章", "draft")
            tail = "" if ended_on_file else "\n写好了。"
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": f"<file>\n正文\n</file>{tail}"})
            state["run_items"] = [{"role": "user", "content": "写第1章"}, dict(saved_reply)]
        else:
            run_policy.deferred_wall_clock_exhausted = {"layer": "tool_call", "limit": "wall_clock", "reason": "x"}
            run_policy.wall_clock_interrupted = True
            state["run_items"] = [
                *state["run_items"],
                {"role": "user", "content": state["user_message"]},
                *tool_items,
                system_note_item(notes["run_deadline_exceeded"]),
            ]
        yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

    state = {"user_message": "写第1章", "messages": [], "system_prompt": "系统", "request_context": req_ctx,
             "language": language, "run_meter": AgentRunMeter(wrap_up_after_s=600)}
    with patch("agent.loop.engine.run_native_streaming_agent", fake):
        events = [event async for event in run_loop_agent_streaming(state)]

    assert runs == 2
    assert not [event for event in events if event.type == StreamEventType.ITERATION_EXHAUSTED]
    items = state["run_items"]
    assert system_note_item(notes["run_deadline_exceeded"]) not in items
    assert is_well_formed_wire_prefix(items) is True
    if ended_on_file:
        assert items[-1]["role"] == "assistant" and "第1章" in items[-1]["content"]
    elif after_tool:
        stopped = SELF_CHECK_STOPPED_NOTE_EN if language == "en" else SELF_CHECK_STOPPED_NOTE
        assert items[-3:] == [*tool_items, system_note_item(stopped)]
    else:
        assert items[-1] == saved_reply
