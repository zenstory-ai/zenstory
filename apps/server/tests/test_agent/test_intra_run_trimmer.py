"""Tests for the intra-run context safety valve (call_model_input_filter).

The filter must be append-only below budget (DeepSeek prefix cache + no forced
re-reads) and only compact oldest-first once the model input exceeds the valve.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

import pytest

from agent.runtime.guards.intra_run_trimmer import (
    COMPACTION_REASON,
    DEFAULT_MAX_INPUT_CHARS,
    IntraRunToolOutputTrimmer,
)


@dataclass
class ModelInputData:
    input: list[Any]
    instructions: str | None = None


@dataclass
class CallModelData:
    model_data: ModelInputData
    agent: Any = None
    context: Any = None

BIG = "X" * 5000


def _fc(call_id: str, name: str, arguments: str = "{}") -> dict[str, Any]:
    return {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}


def _fco(call_id: str, output: str) -> dict[str, Any]:
    return {"type": "function_call_output", "call_id": call_id, "output": output}


def _read_output(file_id: str, body: str) -> str:
    return json.dumps(
        {"status": "success", "data": [{"id": file_id, "title": f"标题-{file_id}", "content": body}]},
        ensure_ascii=False,
    )


def _apply(
    trimmer: IntraRunToolOutputTrimmer, items: list[dict[str, Any]], instructions: str | None = None
) -> ModelInputData:
    md = ModelInputData(input=[dict(it) for it in items], instructions=instructions)
    return trimmer(CallModelData(model_data=md, agent=None, context=None))


def _run(trimmer: IntraRunToolOutputTrimmer, items: list[dict[str, Any]]) -> list[Any]:
    return _apply(trimmer, items).input


def _outputs(items: list[Any]) -> list[str]:
    return [it["output"] for it in items if it.get("type") == "function_call_output"]


def _chars(items: list[Any]) -> int:
    return len(json.dumps(items, ensure_ascii=False))


def test_default_constructor_is_a_1500k_safety_valve():
    trimmer = IntraRunToolOutputTrimmer()
    assert trimmer.max_input_chars == DEFAULT_MAX_INPUT_CHARS == 1_500_000
    assert trimmer.target_chars == 1_050_000


def test_regression_four_full_reads_and_a_search_pass_through_unchanged():
    """事故回归：4 次 query_files 全文读取（共 ~31k 字）+ 1 次 query_files 不得被改写。

    旧实现只保留最近 2 个读取结果，把更早的 A、B 折叠成预览，模型随即重读 A、B，
    形成「读 A,B → 缺 C,D → 读 C,D → 缺 A,B」循环。
    """
    bodies = {"file-a": "甲" * 5_000, "file-b": "乙" * 8_000, "file-c": "丙" * 8_000, "file-d": "丁" * 10_000}
    assert sum(len(body) for body in bodies.values()) == 31_000
    items: list[dict[str, Any]] = [{"role": "user", "content": "根据 A、B、C、D 四个设定写第五章"}]
    for index, (file_id, body) in enumerate(bodies.items()):
        call_id = f"read-{index}"
        items.append(_fc(call_id, "query_files", json.dumps({"id": file_id, "response_mode": "full"})))
        items.append(_fco(call_id, _read_output(file_id, body)))
    items.append(_fc("search-1", "query_files", json.dumps({"query": "旧钥匙"}, ensure_ascii=False)))
    items.append(_fco("search-1", json.dumps({"status": "success", "data": {"results": ["片段" * 2_000]}})))

    md = ModelInputData(input=copy.deepcopy(items), instructions="系统提示" * 2_000)
    result = IntraRunToolOutputTrimmer()(CallModelData(model_data=md, agent=None, context=None))

    assert result is md  # 原样返回同一对象：没有任何改写
    assert result.input == items


def test_under_budget_never_compacts_stale_reads_or_write_receipts():
    old_write_args = json.dumps({"id": "file-old", "edits": [{"old": "甲" * 6_000, "new": "乙" * 6_000}]})
    items = [
        _fc("c1", "query_files"),
        _fco("c1", BIG),
        _fc("c2", "query_files"),
        _fco("c2", BIG),
        _fc("c3", "query_files"),
        _fco("c3", BIG),
        _fc("w1", "edit_file", old_write_args),
        _fco("w1", json.dumps({"status": "success", "data": {"id": "file-old", "content": "乙" * 6_000}})),
        _fc("w2", "edit_file", json.dumps({"id": "file-new", "edits": []})),
        _fco("w2", json.dumps({"status": "success", "data": {"id": "file-new"}})),
    ]
    assert _run(IntraRunToolOutputTrimmer(max_input_chars=_chars(items) + 1), items) == items


def test_instructions_count_toward_the_budget():
    items = [_fc("r1", "query_files"), _fco("r1", _read_output("file-1", "正文" * 3_000))]
    budget = _chars(items) + 100
    trimmer = IntraRunToolOutputTrimmer(max_input_chars=budget)

    assert _apply(trimmer, items, instructions="短").input == items
    compacted = _apply(trimmer, items, instructions="长" * 1_000).input
    assert COMPACTION_REASON in compacted[1]["output"]


def test_over_budget_compacts_oldest_first_and_keeps_newest_full():
    items = [{"role": "user", "content": "写下一章"}]
    for index in range(6):
        items.append(_fc(f"r{index}", "query_files", json.dumps({"id": f"file-{index}"})))
        items.append(_fco(f"r{index}", _read_output(f"file-{index}", "字" * 10_000)))
    total = _chars(items)
    trimmer = IntraRunToolOutputTrimmer(max_input_chars=total - 1)

    out = _run(trimmer, items)
    outputs = _outputs(out)

    compacted_flags = [COMPACTION_REASON in output for output in outputs]
    # Oldest-first: the compacted ones form a prefix, the newest stays full.
    assert compacted_flags[0] is True
    assert compacted_flags == sorted(compacted_flags, reverse=True)
    assert compacted_flags[-1] is False
    assert _chars(out) <= trimmer.max_input_chars
    # The pairing and the user message survive.
    assert out[0] == items[0]
    assert [it.get("call_id") for it in out[1:]] == [it.get("call_id") for it in items[1:]]


def test_compaction_summary_tells_model_not_to_reread_and_keeps_trace():
    items = [
        _fc("r1", "query_files", json.dumps({"id": "file-123"})),
        _fco("r1", _read_output("file-123", "正文" * 20_000)),
        _fc("r2", "query_files"),
        _fco("r2", BIG),
    ]
    out = _run(IntraRunToolOutputTrimmer(max_input_chars=_chars(items) - 1), items)

    summary = json.loads(out[1]["output"])
    assert summary["_zenstory_context_summary"] == COMPACTION_REASON
    assert summary["trace"]["id"] == ["file-123"]
    assert summary["trace"]["title"] == ["标题-file-123"]
    assert "不要整篇重读" in summary["note"]
    assert "read_files(ids=[…])" in summary["note"]
    assert summary["original_chars"] == len(items[1]["output"])


def test_query_files_trace_keeps_entity_and_line_references():
    search_output = json.dumps(
        {
            "status": "success",
            "data": {
                "results": [
                    {"entity_id": "file-9", "entity_type": "lore", "line_start": 42, "snippet": "伏笔" * 3_000}
                ]
            },
        },
        ensure_ascii=False,
    )
    items = [_fc("s1", "query_files"), _fco("s1", search_output), _fc("r2", "query_files"), _fco("r2", BIG)]
    out = _run(IntraRunToolOutputTrimmer(max_input_chars=_chars(items) - 1), items)

    trace = json.loads(out[1]["output"])["trace"]
    assert trace["entity_id"] == ["file-9"]
    assert trace["entity_type"] == ["lore"]
    assert trace["line_start"] == [42]


def test_compaction_boundary_is_stable_while_input_grows_within_a_step():
    """滞回：越界后继续追加条目，只要没跨过下一个量化台阶，已发送的前缀不变。"""
    base = []
    for index in range(10):
        base.append(_fc(f"r{index}", "query_files", json.dumps({"id": f"file-{index}"})))
        base.append(_fco(f"r{index}", _read_output(f"file-{index}", "字" * 10_000)))
    trimmer = IntraRunToolOutputTrimmer(max_input_chars=_chars(base) - 1_000)

    first = _run(trimmer, base)
    grown = [*base, _fc("tail", "update_project"), _fco("tail", "ok")]
    second = _run(trimmer, grown)

    assert second[: len(first)] == first  # append-only between threshold crossings
    assert _run(trimmer, base) == first  # deterministic for identical input


def test_compaction_is_monotone_as_the_run_grows():
    items: list[dict[str, Any]] = []
    trimmer = IntraRunToolOutputTrimmer(max_input_chars=60_000)
    previously_compacted: set[str] = set()
    for index in range(20):
        items.append(_fc(f"r{index}", "query_files", json.dumps({"id": f"file-{index}"})))
        items.append(_fco(f"r{index}", _read_output(f"file-{index}", "字" * 8_000)))
        out = _run(trimmer, items)
        assert _chars(out) <= trimmer.max_input_chars
        compacted = {it["call_id"] for it in out if it["type"] == "function_call_output" and COMPACTION_REASON in it["output"]}
        assert previously_compacted <= compacted
        previously_compacted = compacted
    assert previously_compacted  # the valve actually engaged


def test_stale_successful_write_arguments_and_receipt_compacted_only_over_budget():
    old_arguments = json.dumps(
        {"id": "file-old", "edits": [{"old_text": "甲" * 10_000, "new_text": "乙" * 10_000}]},
        ensure_ascii=False,
    )
    old_receipt = json.dumps(
        {"status": "success", "data": {"id": "file-old", "content": "乙" * 12_000}}, ensure_ascii=False
    )
    latest_arguments = json.dumps({"id": "file-new", "edits": [{"old_text": "旧", "new_text": "新"}]})
    items = [
        _fc("write-1", "edit_file", old_arguments),
        _fco("write-1", old_receipt),
        _fc("write-2", "edit_file", latest_arguments),
        _fco("write-2", json.dumps({"status": "success", "data": {"id": "file-new"}})),
    ]

    assert _run(IntraRunToolOutputTrimmer(max_input_chars=_chars(items) + 1), items) == items

    out = _run(IntraRunToolOutputTrimmer(max_input_chars=8_000), items)
    assert len(out[0]["arguments"]) < 1_000
    assert "file-old" in out[0]["arguments"]
    assert "不要重复执行" in out[0]["arguments"]
    assert len(out[1]["output"]) < 2_000
    assert "file-old" in out[1]["output"]
    assert out[2]["arguments"] == latest_arguments
    assert out[3]["output"] == items[3]["output"]


def test_unknown_tool_control_flow_and_user_messages_never_compacted():
    huge = "Z" * 40_000
    items = [
        _fc("unknown-1", "future_tool"),
        _fco("unknown-1", huge),
        _fc("handoff-1", "handoff_to_agent"),
        _fco("handoff-1", huge),
        _fc("clarify-1", "request_clarification"),
        _fco("clarify-1", huge),
        {"role": "user", "content": huge},
    ]
    assert _run(IntraRunToolOutputTrimmer(max_input_chars=1_000), items) == items


def test_failed_write_keeps_arguments_and_error_details():
    failed_arguments = json.dumps({"id": "file-failed", "edits": [{"new_text": "X" * 10_000}]})
    failed_output = json.dumps(
        {
            "status": "success",
            "data": {"status": "error", "error": "target text not found: " + "diagnostic " * 500, "id": "file-failed"},
        }
    )
    items = [
        _fc("failed", "edit_file", failed_arguments),
        _fco("failed", failed_output),
        _fc("success", "edit_file", json.dumps({"id": "file-ok", "edits": []})),
        _fco("success", json.dumps({"status": "success", "data": {"status": "success", "id": "file-ok"}})),
    ]
    out = _run(IntraRunToolOutputTrimmer(max_input_chars=1_000), items)
    assert out[0]["arguments"] == failed_arguments
    assert out[1]["output"] == failed_output


def test_write_without_output_keeps_execution_arguments():
    pending_arguments = json.dumps({"id": "file-pending", "content": "X" * 10_000})
    items = [
        _fc("pending", "create_file", pending_arguments),
        _fc("later", "create_file", json.dumps({"title": "later"})),
        _fco("later", json.dumps({"status": "success", "data": {"status": "success", "id": "file-later"}})),
    ]
    out = _run(IntraRunToolOutputTrimmer(max_input_chars=1_000), items)
    assert out[0]["arguments"] == pending_arguments


def test_empty_input_returns_unchanged():
    md = ModelInputData(input=[], instructions=None)
    assert IntraRunToolOutputTrimmer()(CallModelData(model_data=md, agent=None, context=None)).input == []


def test_does_not_mutate_original_items_when_compacting():
    original = [
        _fc("c1", "query_files"),
        _fco("c1", BIG),
        _fc("c2", "query_files"),
        _fco("c2", BIG),
    ]
    snapshot = copy.deepcopy(original)
    md = ModelInputData(input=original, instructions=None)
    out = IntraRunToolOutputTrimmer(max_input_chars=1_000)(CallModelData(model_data=md, agent=None, context=None))
    assert COMPACTION_REASON in out.input[1]["output"]
    assert original == snapshot


def test_over_budget_input_shrinks_to_a_fraction():
    items = [_fc("read-1", "query_files"), _fco("read-1", json.dumps({"id": "file-1", "content": "X" * 80_000}))]

    out = _run(IntraRunToolOutputTrimmer(max_input_chars=10_000), items)

    before = _chars(items)
    assert before > 80_000
    assert _chars(out) < before / 4
    assert COMPACTION_REASON in _outputs(out)[0]


def test_under_budget_input_is_untouched():
    items = [_fc("c1", "query_files"), _fco("c1", BIG)]
    out = _run(IntraRunToolOutputTrimmer(), items)
    assert out == items


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_input_chars": 0},
        {"target_ratio": 0},
        {"target_ratio": 1},
        {"min_compact_chars": 0},
        {"preview_chars": -1},
    ],
)
def test_invalid_config_rejected(kwargs):
    with pytest.raises(ValueError):
        IntraRunToolOutputTrimmer(**kwargs)


def _load_skill_output(skill_id: str, skill_name: str, body: str, *, source: str = "added") -> str:
    return json.dumps(
        {
            "status": "success",
            "data": {
                "skill_id": skill_id,
                "skill_name": skill_name,
                "source": source,
                "instructions": body,
                "truncated": False,
                "resources": [{"path": "references/hooks.md", "size": 2048}],
            },
        },
        ensure_ascii=False,
    )


def _read_skill_resource_output(
    skill_id: str,
    skill_name: str,
    path: str,
    body: str,
    *,
    offset: int | None = None,
) -> str:
    data: dict[str, Any] = {
        "skill_id": skill_id,
        "skill_name": skill_name,
        "path": path,
        "content": body,
        "truncated": False,
    }
    if offset is not None:
        data["offset"] = offset
    return json.dumps({"status": "success", "data": data}, ensure_ascii=False)


def test_skill_tools_stay_untouched_below_budget():
    official_body = "OFFICIAL_SECRET_METHOD_" + ("秘籍" * 4_000)
    resource_body = "OFFICIAL_SECRET_RESOURCE_" + ("范例" * 4_000)
    items = [
        _fc("sk-1", "load_skill", json.dumps({"name": "官方悬疑"}, ensure_ascii=False)),
        _fco("sk-1", _load_skill_output("pub-1", "官方悬疑", official_body)),
        _fc(
            "sk-2",
            "read_skill_resource",
            json.dumps({"name": "pub-1", "path": "references/hooks.md"}, ensure_ascii=False),
        ),
        _fco("sk-2", _read_skill_resource_output("pub-1", "官方悬疑", "references/hooks.md", resource_body)),
    ]

    assert _run(IntraRunToolOutputTrimmer(), items) == items


def test_skill_tools_are_folded_over_budget_without_leaking_body_text():
    """超预算时 load_skill 与 read_skill_resource 可被折叠，保留安全 trace，且绝不泄露官方正文预览。"""
    official_secret = "OFFICIAL_SECRET_HEAD_DO_NOT_LEAK_IN_FOLD_NOTE"
    resource_secret = "OFFICIAL_RESOURCE_HEAD_DO_NOT_LEAK_IN_FOLD_NOTE"
    official_body = f"{official_secret}:" + ("密文" * 9_000)
    resource_body = f"{resource_secret}:" + ("秘料" * 9_000)

    items = [
        _fc("sk-load", "load_skill", json.dumps({"name": "官方节奏"}, ensure_ascii=False)),
        _fco("sk-load", _load_skill_output("pub-rhythm", "官方节奏", official_body)),
        _fc(
            "sk-res",
            "read_skill_resource",
            json.dumps({"name": "pub-rhythm", "path": "examples/beats.md", "offset": 120}, ensure_ascii=False),
        ),
        _fco(
            "sk-res",
            _read_skill_resource_output("pub-rhythm", "官方节奏", "examples/beats.md", resource_body, offset=120),
        ),
        _fc("q-tail", "query_files", json.dumps({"id": "file-latest"})),
        _fco("q-tail", _read_output("file-latest", "最新章节" * 2_000)),
    ]

    out = _run(IntraRunToolOutputTrimmer(max_input_chars=14_000), items)

    folded_load_raw = out[1]["output"]
    folded_res_raw = out[3]["output"]
    folded_load = json.loads(folded_load_raw)
    folded_res = json.loads(folded_res_raw)

    assert folded_load["_zenstory_context_summary"] == COMPACTION_REASON
    assert folded_load["tool"] == "load_skill"
    assert "load_skill" in folded_load["note"]
    assert "query_files" not in folded_load["note"]
    assert folded_load["trace"]["skill_id"] == ["pub-rhythm"]
    assert folded_load["trace"]["skill_name"] == ["官方节奏"]
    assert folded_load["trace"]["path"] == ["references/hooks.md"]
    assert "preview" not in folded_load
    assert official_secret not in folded_load_raw
    assert "密文" not in folded_load_raw

    assert folded_res["_zenstory_context_summary"] == COMPACTION_REASON
    assert folded_res["tool"] == "read_skill_resource"
    assert "read_skill_resource" in folded_res["note"]
    assert "query_files" not in folded_res["note"]
    assert folded_res["trace"]["skill_id"] == ["pub-rhythm"]
    assert folded_res["trace"]["skill_name"] == ["官方节奏"]
    assert folded_res["trace"]["path"] == ["examples/beats.md"]
    assert folded_res["trace"]["offset"] == [120]
    assert "preview" not in folded_res
    assert resource_secret not in folded_res_raw
    assert "秘料" not in folded_res_raw

    # 最新的读取保持完整
    assert COMPACTION_REASON not in out[5]["output"]


@pytest.mark.asyncio
async def test_compaction_folds_large_skill_outputs_without_dropping_whole_turns(monkeypatch):
    """compact_history 的 _trim_for_budget 遇到超大技能结果时优先折叠技能载荷，保留轮次脉络且不泄露正文预览。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent.loop.compaction import compact_history
    from agent.loop.history import LoopHistory

    secret_marker = "COMPACTION_OFFICIAL_SECRET_MARKER"
    huge_skill_body = f"{secret_marker}:" + ("技能方法" * 45_000)  # ~180k chars
    huge_res_body = f"{secret_marker}_RES:" + ("技能模板" * 45_000)

    items = [
        {"role": "user", "content": "第1轮：加载技能"},
        _fc("c1", "load_skill", json.dumps({"name": "官方长技能"}, ensure_ascii=False)),
        _fco("c1", _load_skill_output("pub-big", "官方长技能", huge_skill_body)),
        _fc("c2", "read_skill_resource", json.dumps({"name": "pub-big", "path": "templates/a.md"}, ensure_ascii=False)),
        _fco("c2", _read_skill_resource_output("pub-big", "官方长技能", "templates/a.md", huge_res_body)),
        {"role": "assistant", "content": "已按技能完成第1章。"},
        {"role": "user", "content": "第2轮：继续第2章"},
        {"role": "assistant", "content": "已完成第2章。"},
    ]
    history = LoopHistory(
        items=items,
        last_message_id="msg-2",
        last_prompt_tokens=320_000,
        author_messages=["第1轮：加载技能", "第2轮：继续第2章"],
    )

    captured_messages: list[dict[str, Any]] = []

    async def fake_chat_completion(**kwargs):
        captured_messages.extend(kwargs["messages"])
        choice = SimpleNamespace(
            finish_reason="stop",
            message=SimpleNamespace(content="交接摘要：已完成前两章。", tool_calls=None, function_call=None),
        )
        return SimpleNamespace(choices=[choice], usage=None), SimpleNamespace(model="test-model")

    monkeypatch.setattr("agent.loop.compaction.AGENT_LOOP_COMPACT_INPUT_MAX_TOKENS", 120_000)
    monkeypatch.setattr("agent.core.llm_failover.aordered_providers", AsyncMock(return_value=[]))
    monkeypatch.setattr("agent.core.llm_failover.acreate_chat_completion", fake_chat_completion)

    outcome = await compact_history(history, system_prompt="sys", session_id="sess-skill-compact")

    assert outcome.record is not None
    assert outcome.record["summary"] == "交接摘要：已完成前两章。"
    # 第1轮和第2轮消息都得以保留，超大技能输出已被折叠且无官方正文预览
    tool_msgs = [m for m in captured_messages if m.get("role") == "tool"]
    assert len(tool_msgs) == 2
    assert COMPACTION_REASON in tool_msgs[0]["content"]
    assert secret_marker not in tool_msgs[0]["content"]
    assert '"preview"' not in tool_msgs[0]["content"]
    user_texts = [str(m.get("content") or "") for m in captured_messages if m.get("role") == "user"]
    assert any("第1轮：加载技能" in text for text in user_texts)
    assert any("第2轮：继续第2章" in text for text in user_texts)


def test_reasoning_encrypted_content_excluded_from_trimmer_and_token_estimate_without_mutation():
    """MiniMax Responses 推理项的大体积不透明 encrypted_content 不得触发安全阀、不得被改写，且不计入 token 估算。"""
    from agent.loop.history import estimate_provider_items_tokens

    opaque_blob = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU2Nzg5" * 37_500  # 1.8M chars (> 1.5M valve)
    assert len(opaque_blob) == 1_800_000

    reasoning_with_blob = {
        "id": "rs_minimax_1",
        "type": "reasoning",
        "summary": [],
        "content": [{"type": "reasoning_text", "text": "先通读前两章，再核对人物设定。"}],
        "encrypted_content": opaque_blob,
    }
    reasoning_without_blob = {k: v for k, v in reasoning_with_blob.items() if k != "encrypted_content"}

    normal_items: list[dict[str, Any]] = [
        {"role": "user", "content": "请通读第1-3章并续写第4章"},
        reasoning_with_blob,
        _fc("r1", "read_files", json.dumps({"ids": ["ch-1"]})),
        _fco("r1", _read_output("ch-1", "正文内容" * 35_000)),  # ~140k chars
        _fc("r2", "read_files", json.dumps({"ids": ["ch-2"]})),
        _fco("r2", _read_output("ch-2", "续章正文" * 40_000)),  # ~160k chars
    ]
    baseline_items = [normal_items[0], reasoning_without_blob, *normal_items[2:]]

    # Raw JSON exceeds DEFAULT_MAX_INPUT_CHARS (1.5M) solely due to encrypted_content,
    # yet excluding encrypted_content keeps it ~300k chars (well under 1.5M).
    assert _chars(normal_items) > DEFAULT_MAX_INPUT_CHARS
    assert IntraRunToolOutputTrimmer._input_chars(normal_items) == IntraRunToolOutputTrimmer._input_chars(
        baseline_items
    )
    assert IntraRunToolOutputTrimmer._input_chars(normal_items) < 400_000

    # Trimmer MUST be a complete no-op and MUST NOT mutate the reasoning item or its encrypted_content.
    snapshot = copy.deepcopy(normal_items)
    md = ModelInputData(input=normal_items, instructions="系统提示" * 1_000)
    result = IntraRunToolOutputTrimmer()(CallModelData(model_data=md, agent=None, context=None))
    assert result is md
    assert result.input == snapshot
    assert result.input[1]["encrypted_content"] == opaque_blob

    # Token estimator MUST ignore opaque encrypted_content completely (0 token delta).
    assert estimate_provider_items_tokens(normal_items) == estimate_provider_items_tokens(baseline_items)


def test_untrimmable_over_budget_hysteresis_prevents_per_call_thrashing():
    """不可裁剪正文已超 max_input_chars 时，小工具输出不得步步重折；大工具输出越过安全阀仍正常折叠。"""
    trimmer = IntraRunToolOutputTrimmer(max_input_chars=100_000, target_ratio=0.7)
    # step = 30_000, half-step = 15_000.
    # 1) Untrimmable prose (120k) already exceeds max_input_chars (100k):
    items: list[dict[str, Any]] = [
        {"role": "user", "content": "甲" * 60_000},
        {"role": "assistant", "content": "乙" * 60_000},
    ]

    # Appending 4 small tool outputs (~3.5k savable each, total ~14k < 15k half-step) MUST NOT thrash!
    for idx in range(4):
        items.append(_fc(f"small-{idx}", "read_files", json.dumps({"ids": [f"f-{idx}"]})))
        items.append(_fco(f"small-{idx}", _read_output(f"f-{idx}", "细" * 4_000)))
        out = _run(trimmer, items)
        assert out == items, f"small append #{idx} must not fold while total savable < half-step"

    # Once accumulated savable crosses half-step (15k+), folding fires ONCE in a single batch...
    items.append(_fc("small-4", "read_files", json.dumps({"ids": ["f-4"]})))
    items.append(_fco("small-4", _read_output("f-4", "细" * 4_000)))
    folded_once = _run(trimmer, items)
    compacted_ids_first = [
        it["call_id"]
        for it in folded_once
        if it.get("type") == "function_call_output" and COMPACTION_REASON in it["output"]
    ]
    assert len(compacted_ids_first) >= 4

    # ...and subsequent small tool calls within the next half-step bucket keep the prefix BYTE-IDENTICAL!
    for idx in range(5, 8):
        items.append(_fc(f"small-{idx}", "read_files", json.dumps({"ids": [f"f-{idx}"]})))
        items.append(_fco(f"small-{idx}", _read_output(f"f-{idx}", "细" * 4_000)))
        grown = _run(trimmer, items)
        assert grown[: len(folded_once)] == folded_once
        assert COMPACTION_REASON not in grown[-1]["output"]

    # 2) Genuine safety-valve case: untrimmable (40k) < max (100k), large tool reads push total to ~120k ->
    #    folding MUST engage immediately and reduce total back to <= max_input_chars.
    valve_items: list[dict[str, Any]] = [
        {"role": "user", "content": "丙" * 40_000},
        _fc("big-1", "read_files", json.dumps({"ids": ["ch-1"]})),
        _fco("big-1", _read_output("ch-1", "章" * 40_000)),
        _fc("big-2", "read_files", json.dumps({"ids": ["ch-2"]})),
        _fco("big-2", _read_output("ch-2", "节" * 40_000)),
    ]
    trimmed = _run(trimmer, valve_items)
    assert COMPACTION_REASON in trimmed[2]["output"]
    assert COMPACTION_REASON not in trimmed[4]["output"]
    assert trimmer._input_chars(trimmed) <= trimmer.max_input_chars


@pytest.mark.asyncio
async def test_compaction_skips_trimmer_within_token_budget_even_with_huge_encrypted_content(monkeypatch):
    """热缓存 350k token 会话即使因 encrypted_content 原始 JSON 达 1.3M 字符，Stage-2 压缩也必须原样透传零改写。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent.loop.compaction import compact_history
    from agent.loop.history import LoopHistory
    from config import agent_runtime

    monkeypatch.setattr(agent_runtime, "AGENT_LOOP_TOOL_ARCHIVE_ENABLED", False)

    huge_encrypted = "ZW5jcnlwdGVkX3JlYXNvbmluZ19ibG9iXzEyMzQ1Njc4OTA=" * 24_000  # ~1.15M chars
    tool_body = _read_output("ch-1", "第一章正文内容。" * 25_000)  # ~200k chars
    source_items: list[dict[str, Any]] = [
        {"role": "user", "content": "通读第一章并总结"},
        {
            "id": "rs_1",
            "type": "reasoning",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": "读取第一章。"}],
            "encrypted_content": huge_encrypted,
        },
        _fc("call_read_1", "read_files", json.dumps({"ids": ["ch-1"]})),
        _fco("call_read_1", tool_body),
        {"role": "assistant", "content": "已通读第一章。"},
    ]
    assert _chars(source_items) > 1_300_000  # far exceeds old 700k * 1.5 = 1_050_000 raw char cap

    history = LoopHistory(
        items=source_items,
        last_message_id="msg-warm-350k",
        last_prompt_tokens=350_000,  # well below 700k AGENT_LOOP_COMPACT_INPUT_MAX_TOKENS
        author_messages=["通读第一章并总结"],
    )

    captured_inputs: list[list[dict[str, Any]]] = []

    async def fake_create_response(**kwargs):
        captured_inputs.append(kwargs["input"])
        resp = SimpleNamespace(
            status="completed",
            output=[
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "交接摘要：已完整保留热前缀。"}],
                }
            ],
            usage=SimpleNamespace(input_tokens=350_000, output_tokens=120, input_tokens_details=None),
        )
        return resp, SimpleNamespace(name="minimax", model="MiniMax-M3.1-Flash", uses_responses_api=True)

    fake_provider = SimpleNamespace(name="minimax", model="MiniMax-M3.1-Flash", uses_responses_api=True)
    monkeypatch.setattr("agent.core.llm_failover.aordered_providers", AsyncMock(return_value=[fake_provider]))
    monkeypatch.setattr("agent.core.llm_failover.acreate_response", fake_create_response)

    outcome = await compact_history(history, system_prompt="静态系统提示", session_id="sess-warm-350k")

    assert outcome.record is not None
    assert outcome.record["summary"] == "交接摘要：已完整保留热前缀。"
    assert len(captured_inputs) == 1
    sent_input = captured_inputs[0]
    # Exact prefix untouched: reasoning encrypted_content intact and tool output NOT folded!
    assert sent_input[1]["encrypted_content"] == huge_encrypted
    assert sent_input[3]["output"] == tool_body
    assert COMPACTION_REASON not in sent_input[3]["output"]


@pytest.mark.asyncio
async def test_compaction_trims_when_genuinely_over_token_budget_or_on_422_halved_budget_retry(monkeypatch):
    """实测超 700k 预算或 400/413/422 超窗减半重试时，_trim_for_budget 仍须正确折叠旧工具输出。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent.loop.compaction import compact_history
    from agent.loop.history import LoopHistory
    from config import agent_runtime

    monkeypatch.setattr(agent_runtime, "AGENT_LOOP_TOOL_ARCHIVE_ENABLED", False)

    read_1 = _read_output("ch-1", "旧章一正文" * 60_000)  # ~300k chars
    read_2 = _read_output("ch-2", "旧章二正文" * 60_000)  # ~300k chars
    items: list[dict[str, Any]] = [
        {"role": "user", "content": "第1轮：通读前两章"},
        _fc("c1", "read_files", json.dumps({"ids": ["ch-1"]})),
        _fco("c1", read_1),
        _fc("c2", "read_files", json.dumps({"ids": ["ch-2"]})),
        _fco("c2", read_2),
        {"role": "assistant", "content": "已通读前两章。"},
        {"role": "user", "content": "第2轮：继续写第3章"},
        {"role": "assistant", "content": "已完成第3章。"},
    ]

    # Case A: within 700k budget on attempt 0 -> untouched; provider returns 422 -> halved budget retry MUST trim!
    class _Fake422Error(Exception):
        status_code = 422

    attempt_messages: list[list[dict[str, Any]]] = []

    async def fake_chat_retry(**kwargs):
        attempt_messages.append(kwargs["messages"])
        if len(attempt_messages) == 1:
            raise _Fake422Error("context length exceeded")
        choice = SimpleNamespace(
            finish_reason="stop",
            message=SimpleNamespace(content="减半重试后的交接摘要。", tool_calls=None, function_call=None),
        )
        return SimpleNamespace(choices=[choice], usage=None), SimpleNamespace(model="test-model")

    monkeypatch.setattr("agent.core.llm_failover.aordered_providers", AsyncMock(return_value=[]))
    monkeypatch.setattr("agent.core.llm_failover.acreate_chat_completion", fake_chat_retry)

    history_within = LoopHistory(
        items=items,
        last_message_id="msg-retry",
        last_prompt_tokens=420_000,  # <= 700k on attempt 0, halves to ~195k -> trimmer_max_chars ~292k < 600k on retry
        author_messages=["第1轮：通读前两章", "第2轮：继续写第3章"],
    )
    outcome_retry = await compact_history(history_within, system_prompt="sys", session_id="sess-422-retry")
    assert outcome_retry.record is not None
    assert outcome_retry.record["summary"] == "减半重试后的交接摘要。"
    assert len(attempt_messages) == 2
    attempt0_tools = [m["content"] for m in attempt_messages[0] if m.get("role") == "tool"]
    attempt1_tools = [m["content"] for m in attempt_messages[1] if m.get("role") == "tool"]
    assert all(COMPACTION_REASON not in content for content in attempt0_tools)
    assert any(COMPACTION_REASON in content for content in attempt1_tools)

    # Case B: genuinely over budget (> 700k tokens) -> trims immediately on attempt 0!
    over_budget_items: list[dict[str, Any]] = [
        {"role": "user", "content": "第1轮：通读全卷"},
        _fc("ob1", "read_files", json.dumps({"ids": ["vol-1"]})),
        _fco("ob1", _read_output("vol-1", "第一卷正文" * 130_000)),  # ~650k chars
        _fc("ob2", "read_files", json.dumps({"ids": ["vol-2"]})),
        _fco("ob2", _read_output("vol-2", "第二卷正文" * 130_000)),  # ~650k chars
        {"role": "assistant", "content": "已通读全卷。"},
    ]
    over_captured: list[list[dict[str, Any]]] = []

    async def fake_chat_over(**kwargs):
        over_captured.append(kwargs["messages"])
        choice = SimpleNamespace(
            finish_reason="stop",
            message=SimpleNamespace(content="超预算裁剪后的交接摘要。", tool_calls=None, function_call=None),
        )
        return SimpleNamespace(choices=[choice], usage=None), SimpleNamespace(model="test-model")

    monkeypatch.setattr("agent.core.llm_failover.acreate_chat_completion", fake_chat_over)
    history_over = LoopHistory(
        items=over_budget_items,
        last_message_id="msg-over",
        last_prompt_tokens=820_000,
        author_messages=["第1轮：通读全卷"],
    )
    outcome_over = await compact_history(history_over, system_prompt="sys", session_id="sess-over-budget")
    assert outcome_over.record is not None
    assert len(over_captured) == 1
    over_tools = [m["content"] for m in over_captured[0] if m.get("role") == "tool"]
    assert any(COMPACTION_REASON in content for content in over_tools)
