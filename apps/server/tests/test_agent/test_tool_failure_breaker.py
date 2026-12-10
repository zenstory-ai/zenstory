"""工具重复失败熔断：判定规则、工具回调接线，以及经真实 SDK run-loop 的端到端行为。"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from agent.runtime.guards.tool_failure_breaker import (
    MAX_IDENTICAL_TOOL_FAILURES,
    MAX_TOOL_FAILURES_PER_REQUEST,
    TRIP_REASON_IDENTICAL,
    TRIP_REASON_RECOVERY,
    TRIP_REASON_TOTAL,
    ToolFailureBreaker,
)

EDIT_ARGS = json.dumps({"id": "file-1", "op": "replace", "old": "甲", "new": "乙"}, ensure_ascii=False)


def _error(message: str, **extra) -> str:
    return json.dumps({"status": "error", "error": message, **extra}, ensure_ascii=False)


def _ok(file_id: str = "file-1") -> str:
    return json.dumps({"status": "success", "data": {"id": file_id}})


# ---------------------------------------------------------------------------
# 判定规则
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_identical_failures_trip_on_third_and_model_keeps_first_two_retries():
    breaker = ToolFailureBreaker()

    first = breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))
    assert not breaker.is_open
    # 第一次失败原样交还模型，不加任何提示
    assert first == _error("database is locked")

    second = breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))
    assert not breaker.is_open
    hinted = json.loads(second)
    assert hinted["status"] == "error"
    assert hinted["error"] == "database is locked"
    assert hinted["repeated_failures"] == 2
    assert "不要原样重试" in hinted["retry_hint"]

    breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))
    assert breaker.is_open
    trip = breaker.trip
    assert trip is not None
    assert trip.reason == TRIP_REASON_IDENTICAL
    assert trip.tool_name == "edit_file"
    assert trip.failures == MAX_IDENTICAL_TOOL_FAILURES == 3
    # 工具名与错误原文只留在 trip 上（写日志），不进给作者看的说明。
    assert trip.last_error == "database is locked"
    assert "database is locked" not in trip.user_message()
    assert "edit_file" not in trip.user_message()


@pytest.mark.unit
def test_success_of_same_call_resets_streak():
    breaker = ToolFailureBreaker()
    breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))
    breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))
    breaker.observe("edit_file", EDIT_ARGS, _ok())
    breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))
    breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))

    assert not breaker.is_open
    assert breaker.total_failures == 4


@pytest.mark.unit
def test_interleaved_successful_other_calls_do_not_hide_identical_retries():
    """模型在两次原样重试之间穿插只读调用（query_files 成功），仍应熔断。"""
    breaker = ToolFailureBreaker()
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker.observe("query_files", '{"query": "第一章"}', _ok())
        breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))

    assert breaker.is_open
    assert breaker.trip.reason == TRIP_REASON_IDENTICAL


@pytest.mark.unit
def test_equivalent_errors_with_varying_ids_and_numbers_count_as_same():
    breaker = ToolFailureBreaker()
    for attempt in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker.observe(
            "edit_file",
            EDIT_ARGS,
            _error(
                "执行失败: (sqlite3.OperationalError) database is locked "
                f"[SQL: UPDATE file SET updated_at=? WHERE id=?] "
                f"[parameters: ('2026-10-03 12:00:{attempt:02d}.{attempt}12345', "
                f"'1b4e28ba-2fa1-11d2-883f-00{attempt}6b4bd3d{attempt}a')]"
            ),
        )
    assert breaker.is_open
    assert breaker.trip.reason == TRIP_REASON_IDENTICAL


@pytest.mark.unit
def test_argument_key_order_does_not_matter():
    breaker = ToolFailureBreaker()
    breaker.observe("edit_file", '{"id": "a", "op": "append"}', _error("boom"))
    breaker.observe("edit_file", '{"op": "append", "id": "a"}', _error("boom"))
    breaker.observe("edit_file", '{ "op":"append",  "id":"a" }', _error("boom"))
    assert breaker.is_open


@pytest.mark.unit
def test_different_error_for_same_call_restarts_streak():
    breaker = ToolFailureBreaker()
    breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))
    breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))
    breaker.observe("edit_file", EDIT_ARGS, _error("片段不唯一，请提供更长的片段"))
    breaker.observe("edit_file", EDIT_ARGS, _error("片段不唯一，请提供更长的片段"))
    assert not breaker.is_open


@pytest.mark.unit
def test_changing_arguments_is_normal_recovery_not_identical_failure():
    breaker = ToolFailureBreaker()
    for idx in range(MAX_IDENTICAL_TOOL_FAILURES + 1):
        output = breaker.observe(
            "edit_file",
            json.dumps({"id": "file-1", "old": f"片段{idx}"}, ensure_ascii=False),
            _error("找不到片段"),
        )
        # 参数变了就不是「原样重试」，不附加重复失败提示
        assert "retry_hint" not in json.loads(output)
    assert not breaker.is_open


@pytest.mark.unit
def test_changed_invalid_file_ids_trip_recovery_family_before_total_cap():
    """错抄一个字符后枚举相似 UUID，不应绕过同参数熔断直到累计十次。"""
    breaker = ToolFailureBreaker()
    bad_ids = (
        "57de18cc-007b-4f2c-8b4f-d22393fbe2c4",
        "57de18cc-007b-4f2c-8b4e-d22393fbe2c4",
        "57de18cc-007b-4f2c-8b4f-d22393fbe2c5",
    )

    first = breaker.observe(
        "edit_file",
        json.dumps({"id": bad_ids[0], "edits": [{"op": "append", "text": "甲"}]}),
        _error("文件不存在或已删除", error_type="file_not_found"),
    )
    assert "retry_hint" not in json.loads(first)

    second = breaker.observe(
        "edit_file",
        json.dumps({"id": bad_ids[1], "edits": [{"op": "append", "text": "甲"}]}),
        _error("文件不存在或已删除", error_type="file_not_found"),
    )
    hinted = json.loads(second)
    assert "不要猜测、枚举或改写相似 id" in hinted["retry_hint"]
    assert "不能把失败解释成权限问题" in hinted["retry_hint"]
    assert not breaker.is_open

    breaker.observe(
        "edit_file",
        json.dumps({"id": bad_ids[2], "edits": [{"op": "append", "text": "甲"}]}),
        _error("文件不存在或已删除", error_type="file_not_found"),
    )
    assert breaker.is_open
    assert breaker.trip.reason == TRIP_REASON_RECOVERY
    assert breaker.trip.failures == 3
    assert breaker.total_failures == 3 < MAX_TOOL_FAILURES_PER_REQUEST


@pytest.mark.unit
def test_accurate_id_read_then_successful_edit_resets_invalid_file_id_recovery_family():
    breaker = ToolFailureBreaker()
    breaker.observe(
        "edit_file",
        json.dumps({"id": "bad-1", "edits": [{"op": "append", "text": "甲"}]}),
        _error("文件不存在或已删除", error_type="file_not_found"),
    )
    breaker.observe("query_files", json.dumps({"id": "real-file"}), _ok("real-file"))

    breaker.observe(
        "edit_file",
        json.dumps({"id": "real-file", "edits": [{"op": "append", "text": "甲"}]}),
        _ok("real-file"),
    )
    for bad_id in ("bad-3", "bad-4"):
        breaker.observe(
            "edit_file",
            json.dumps({"id": bad_id, "edits": [{"op": "append", "text": "甲"}]}),
            _error("文件不存在或已删除", error_type="file_not_found"),
        )

    assert not breaker.is_open


@pytest.mark.unit
def test_changed_missing_anchors_for_same_file_hint_but_do_not_trip_early():
    """生产 11-01～03：同一文件锚点失败三次即熔断，掐断了改前 78% 会自己恢复的轮次。
    现在只给恢复提示，计入请求累计上限，不提前终止。"""
    breaker = ToolFailureBreaker()
    for attempt in range(5):
        output = breaker.observe(
            "edit_file",
            json.dumps(
                {
                    "id": "file-1",
                    "edits": [{"op": "replace", "old": f"不存在的片段{attempt}", "new": "新文"}],
                },
                ensure_ascii=False,
            ),
            _error("找不到要替换的原文片段", error_type="anchor_not_found"),
        )
        if attempt >= 1:
            hint = json.loads(output)["retry_hint"]
            assert "read_files(ids=[...]) 重读当前文件" in hint
            assert "拆成几次 edit_file 调用" not in hint
            assert "不要放宽匹配或整篇覆盖" in hint
            assert "自动终止" not in hint

    assert not breaker.is_open
    assert breaker.total_failures == 5


@pytest.mark.unit
def test_anchor_recovery_family_is_scoped_to_file_and_success_resets_it():
    breaker = ToolFailureBreaker()
    for file_id in ("file-1", "file-2"):
        breaker.observe(
            "edit_file",
            json.dumps({"id": file_id, "edits": [{"op": "replace", "old": "旧", "new": "新"}]}),
            _error("找不到片段", error_type="anchor_not_found"),
        )
    assert not breaker.is_open

    args = json.dumps({"id": "file-1", "edits": [{"op": "replace", "old": "另一处", "new": "新"}]})
    breaker.observe("edit_file", args, _ok())
    for suffix in ("甲", "乙"):
        breaker.observe(
            "edit_file",
            json.dumps({"id": "file-1", "edits": [{"op": "replace", "old": suffix, "new": "新"}]}),
            _error("找不到片段", error_type="anchor_not_found"),
        )
    assert not breaker.is_open


@pytest.mark.unit
def test_total_failure_cap_is_backstop_for_non_identical_thrash():
    breaker = ToolFailureBreaker()
    for idx in range(MAX_TOOL_FAILURES_PER_REQUEST - 1):
        breaker.observe("edit_file", json.dumps({"id": "file-1", "old": f"s{idx}"}), _error("找不到片段"))
    assert not breaker.is_open

    breaker.observe("create_file", '{"title": "x"}', _error("标题重复"))
    assert breaker.is_open
    trip = breaker.trip
    assert trip.reason == TRIP_REASON_TOTAL
    assert trip.failures == MAX_TOOL_FAILURES_PER_REQUEST
    assert trip.tool_name == "create_file"
    assert "这一轮先停下了" in trip.user_message()
    assert "create_file" not in trip.user_message()


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", ["rename_file", "delete_file"])
def test_changed_missing_ids_for_other_file_tools_still_hit_total_failure_cap(tool_name):
    """本批只提前收敛 edit_file；其他文件工具仍不能绕过请求级十次兜底。"""
    breaker = ToolFailureBreaker()
    for idx in range(MAX_TOOL_FAILURES_PER_REQUEST):
        breaker.observe(
            tool_name,
            json.dumps({"id": f"missing-{idx}", "new_name": f"name-{idx}"}),
            _error("文件不存在或已删除", error_type="file_not_found"),
        )

    assert breaker.is_open
    assert breaker.trip.reason == TRIP_REASON_TOTAL
    assert breaker.trip.failures == MAX_TOOL_FAILURES_PER_REQUEST


@pytest.mark.unit
@pytest.mark.parametrize(
    "output",
    [
        json.dumps({"status": "success", "data": []}),
        json.dumps({"status": "handoff", "target_agent": "writer"}),
        json.dumps({"status": "clarification_needed", "question": "?"}),
        json.dumps({"status": "ignored", "reason": "noop"}),
        "plain text output",
        "",
    ],
)
def test_non_error_outputs_are_not_failures(output):
    breaker = ToolFailureBreaker()
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES + 1):
        assert breaker.observe("query_files", "{}", output) == output
    assert breaker.total_failures == 0
    assert not breaker.is_open


@pytest.mark.unit
def test_invalid_json_arguments_use_raw_text_as_key():
    breaker = ToolFailureBreaker()
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker.observe("edit_file", "[1, 2", _error("Invalid tool input JSON", error_type="invalid_tool_input_json"))
    assert breaker.is_open


@pytest.mark.unit
def test_trip_event_data_is_error_event_shape():
    breaker = ToolFailureBreaker()
    long_error = "database is locked " + "x" * 1000
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker.observe("edit_file", EDIT_ARGS, _error(long_error))
    data = breaker.trip.as_event_data("writer")
    # StreamAdapter 读取 data["error"] 作为前端展示的错误信息
    assert data["error"] == breaker.trip.user_message()
    assert data["error_type"] == "ToolFailureCircuitOpen"
    assert data["reason"] == TRIP_REASON_IDENTICAL
    assert data["agent_type"] == "writer"
    # 工具名与错误原文只写日志，不随 ERROR 事件走（SSE 帧也就带不出去）。
    assert "last_error" not in data
    assert "tool_name" not in data
    assert len(breaker.trip.last_error) <= 201


@pytest.mark.unit
def test_user_message_drops_sqlalchemy_statement_details():
    breaker = ToolFailureBreaker()
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker.observe(
            "edit_file",
            EDIT_ARGS,
            _error(
                "执行失败: (sqlite3.OperationalError) database is locked\n"
                "[SQL: UPDATE file SET content=? WHERE file.id = ?]\n"
                "[parameters: ('正文片段', 'file-1')]\n"
                "(Background on this error at: https://sqlalche.me/e/20/e3q8)"
            ),
        )
    trip = breaker.trip
    assert trip.last_error == "执行失败: (sqlite3.OperationalError) database is locked"
    assert "正文片段" not in trip.user_message()


@pytest.mark.unit
def test_ordering_rejection_counts_toward_cap_but_never_trips_identical_rule():
    """建文件后的下一次回复仍未写 <file> 正文（file_body_pending）：不按同一调用连续失败熔断
    （否则空文件纠偏轮也跑不到），但仍计入请求累计失败上限兜底。"""
    breaker = ToolFailureBreaker()
    rejection = _error(
        "「沈砚」已经建好但还没写正文，create_file 未执行",
        error_type="file_body_pending",
    )
    args = json.dumps({"title": "苏晚", "file_type": "character"}, ensure_ascii=False)
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES + 2):
        output = breaker.observe("create_file", args, rejection)
        # 不附加「系统侧故障请停止」的通用提示，原样交还工具自己的解除说明
        assert output == rejection
    assert not breaker.is_open
    assert breaker.total_failures == MAX_IDENTICAL_TOOL_FAILURES + 2

    for _ in range(MAX_TOOL_FAILURES_PER_REQUEST - breaker.total_failures):
        breaker.observe("create_file", args, rejection)
    assert breaker.is_open
    assert breaker.trip.reason == TRIP_REASON_TOTAL


@pytest.mark.unit
def test_parallel_batch_pending_empty_file_unwritten_never_counts_toward_failure_cap():
    """单条回复并列发出多个流式 create_file 时，同批后续调用返回的 pending_empty_file_unwritten
    属于批次顺序化拒绝，既不触发同参数熔断，也不计入请求级累计失败上限。"""
    breaker = ToolFailureBreaker()
    for batch in range(3):
        for name in ("沈晦", "邵振坤", "和姐", "姜维", "孙立"):
            rejection = _error(
                f"文件「{name}」未创建：上一个文件正文还是空的，一次只能流式写入一个文件。",
                error_type="pending_empty_file_unwritten",
            )
            args = json.dumps({"title": f"{name}-{batch}", "file_type": "character"}, ensure_ascii=False)
            output = breaker.observe("create_file", args, rejection)
            assert output == rejection
    assert not breaker.is_open
    assert breaker.total_failures == 0


@pytest.mark.unit
def test_cross_file_batch_misses_after_distinct_file_successes_do_not_trip_circuit_open():
    """Reproduces production session f45e9352: 24-chapter batch with Turn 1 (1 miss + 23 distinct
    file successes) followed by Turn 2 (9 anchor_not_found misses + 15 successes) must NOT trip
    circuit_open at total_failures=10."""
    breaker = ToolFailureBreaker()

    # Turn 1: ch-1 misses, ch-2..ch-24 succeed with verified mutations.
    breaker.observe(
        "edit_file",
        json.dumps({"id": "ch-1", "edits": [{"op": "replace", "old": "\n\n ", "new": "\n\n"}]}),
        _error("找不到要替换的原文片段", error_type="anchor_not_found"),
    )
    for idx in range(2, 25):
        breaker.observe(
            "edit_file",
            json.dumps({"id": f"ch-{idx}", "edits": [{"op": "replace", "old": "\n\n ", "new": "\n\n"}]}),
            json.dumps({"status": "success", "mutation_applied": True, "data": {"id": f"ch-{idx}"}}),
        )
    assert breaker.total_failures == 1
    assert breaker.consecutive_failures == 0
    assert not breaker.is_open

    # Turn 2: ch-1..ch-9 miss (9 misses -> total_failures reaches 10, but consecutive_failures is 9 < 10!).
    for idx in range(1, 10):
        breaker.observe(
            "edit_file",
            json.dumps({"id": f"ch-{idx}", "edits": [{"op": "replace", "old": "  ", "new": ""}]}),
            _error("找不到要替换的原文片段", error_type="anchor_not_found"),
        )
    assert breaker.total_failures == 10
    assert breaker.consecutive_failures == 9
    assert not breaker.is_open

    # ch-10..ch-24 succeed -> resets consecutive_failures back to 0.
    for idx in range(10, 25):
        breaker.observe(
            "edit_file",
            json.dumps({"id": f"ch-{idx}", "edits": [{"op": "replace", "old": "  ", "new": ""}]}),
            json.dumps({"status": "success", "mutation_applied": True, "data": {"id": f"ch-{idx}"}}),
        )
    assert breaker.consecutive_failures == 0
    assert not breaker.is_open


@pytest.mark.unit
def test_lifetime_failure_cap_still_stops_cross_file_alternating_spin():
    """Alternating failures and distinct-file successes cannot spin indefinitely:
    total_failures still hits lifetime_failure_cap (3 * max_failures_per_request = 30)."""
    breaker = ToolFailureBreaker()
    assert breaker.lifetime_failure_cap == MAX_TOOL_FAILURES_PER_REQUEST * 3

    for round_idx in range(15):
        # 2 misses + 1 verified mutation on a distinct file per cycle -> consecutive stays <= 2,
        # but total_failures grows to 30 and trips TRIP_REASON_TOTAL as a hard safety ceiling.
        for miss_idx in range(2):
            breaker.observe(
                "edit_file",
                json.dumps({"id": f"ch-{round_idx}-{miss_idx}", "edits": [{"op": "replace", "old": "x", "new": "y"}]}),
                _error("找不到片段", error_type="anchor_not_found"),
            )
        if breaker.is_open:
            break
        breaker.observe(
            "edit_file",
            json.dumps({"id": f"ok-{round_idx}", "edits": [{"op": "replace", "old": "a", "new": "b"}]}),
            json.dumps({"status": "success", "mutation_applied": True, "data": {"id": f"ok-{round_idx}"}}),
        )

    assert breaker.is_open
    assert breaker.trip is not None
    assert breaker.trip.reason == TRIP_REASON_TOTAL
    assert breaker.trip.failures == breaker.lifetime_failure_cap
    assert breaker.trip.threshold == breaker.lifetime_failure_cap


@pytest.mark.unit
def test_non_distinct_or_non_mutating_successes_do_not_reset_consecutive_failures():
    """Reads, metadata updates, awaiting_body placeholders, no-op edits, and repeat edits on the
    same file must NOT reset consecutive_failures."""
    breaker = ToolFailureBreaker()
    # First verified edit on file-1 sets _last_mutated_file_id = "file-1".
    breaker.observe(
        "edit_file",
        json.dumps({"id": "file-1", "edits": [{"op": "replace", "old": "a", "new": "b"}]}),
        json.dumps({"status": "success", "mutation_applied": True, "data": {"id": "file-1"}}),
    )

    non_progress_calls = [
        ("query_files", '{"id": "file-2"}', json.dumps({"status": "success", "data": [{"id": "file-2"}]})),
        ("update_project", '{"current_phase": "写"}', json.dumps({"status": "success", "data": {"id": "p1"}})),
        (
            "create_file",
            '{"title": "新章", "file_type": "outline"}',
            json.dumps({"status": "success", "mutation_applied": True, "data": {"id": "f-empty", "awaiting_body": True}}),
        ),
        (
            "edit_file",
            '{"id": "file-2", "edits": []}',
            json.dumps({"status": "success", "mutation_applied": False, "data": {"id": "file-2"}}),
        ),
        (
            "edit_file",
            '{"id": "file-1", "edits": [{"op": "replace", "old": "c", "new": "d"}]}',
            json.dumps({"status": "success", "mutation_applied": True, "data": {"id": "file-1"}}),
        ),
    ]

    for idx in range(MAX_TOOL_FAILURES_PER_REQUEST):
        breaker.observe(
            "edit_file",
            json.dumps({"id": f"target-{idx}", "edits": [{"op": "replace", "old": f"o{idx}", "new": "n"}]}),
            _error("找不到片段", error_type="anchor_not_found"),
        )
        if idx < MAX_TOOL_FAILURES_PER_REQUEST - 1:
            tname, targs, tout = non_progress_calls[idx % len(non_progress_calls)]
            breaker.observe(tname, targs, tout)
            assert not breaker.is_open

    assert breaker.is_open
    assert breaker.trip is not None
    assert breaker.trip.reason == TRIP_REASON_TOTAL
    assert breaker.trip.failures == MAX_TOOL_FAILURES_PER_REQUEST


@pytest.mark.unit
def test_identical_and_file_not_found_protections_remain_strict_after_batch_successes():
    """Distinct-file batch progress never weakens MAX_IDENTICAL_TOOL_FAILURES=3 or file_not_found=3."""
    breaker_id = ToolFailureBreaker()
    breaker_nf = ToolFailureBreaker()

    for idx in range(20):
        ok_out = json.dumps({"status": "success", "mutation_applied": True, "data": {"id": f"ch-{idx}"}})
        ok_args = json.dumps({"id": f"ch-{idx}", "edits": [{"op": "replace", "old": "a", "new": "b"}]})
        breaker_id.observe("edit_file", ok_args, ok_out)
        breaker_nf.observe("edit_file", ok_args, ok_out)

    for _ in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker_id.observe("edit_file", EDIT_ARGS, _error("database is locked"))
    assert breaker_id.is_open and breaker_id.trip.reason == TRIP_REASON_IDENTICAL

    for idx in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker_nf.observe(
            "edit_file",
            json.dumps({"id": f"missing-uuid-{idx}", "edits": [{"op": "append", "text": "x"}]}),
            _error("文件不存在或已删除", error_type="file_not_found"),
        )
    assert breaker_nf.is_open and breaker_nf.trip.reason == TRIP_REASON_RECOVERY


def _batch_replace_ok(file_ids: list[str], *, status: str = "success") -> str:
    """batch_replace_files 的真实结果形状：顶层无 id，改动文件在 data.files[*].id。"""
    return json.dumps(
        {
            "status": status,
            "mutation_applied": bool(file_ids),
            "data": {
                "dry_run": False,
                "mutation_applied": bool(file_ids),
                "modified_files": len(file_ids),
                "total_replacements": len(file_ids),
                "files": [{"id": fid, "title": fid, "replacements": 1} for fid in file_ids],
                "skipped_files": [],
            },
        },
        ensure_ascii=False,
    )


def _file_not_found(tool_name: str, idx: int) -> tuple[str, str, str]:
    return (
        tool_name,
        json.dumps({"id": f"missing-{idx}", "new_name": f"n{idx}"}),
        _error("文件不存在或已删除", error_type="file_not_found"),
    )


@pytest.mark.unit
def test_successful_batch_replace_progress_resets_consecutive_failures():
    """跨文件批量替换持续推进、中间零星失败时，不得累计到请求级十次致命熔断。"""
    breaker = ToolFailureBreaker()
    for idx in range(45):
        breaker.observe(
            "batch_replace_files",
            json.dumps({"old_text": f"旧{idx}", "new_text": f"新{idx}"}, ensure_ascii=False),
            _batch_replace_ok([f"ch-{idx}-a", f"ch-{idx}-b"]),
        )
        if idx % 5 == 4:
            breaker.observe(*_file_not_found("rename_file", idx))
    assert breaker.total_failures == 9
    assert breaker.consecutive_failures <= 1
    assert not breaker.is_open


@pytest.mark.unit
def test_partial_batch_replace_with_modified_files_counts_as_progress():
    breaker = ToolFailureBreaker()
    for idx in range(MAX_TOOL_FAILURES_PER_REQUEST - 1):
        breaker.observe(*_file_not_found("delete_file", idx))
    assert breaker.consecutive_failures == MAX_TOOL_FAILURES_PER_REQUEST - 1
    breaker.observe(
        "batch_replace_files",
        json.dumps({"old_text": "甲", "new_text": "乙"}, ensure_ascii=False),
        _batch_replace_ok(["ch-1"], status="partial"),
    )
    assert breaker.consecutive_failures == 0
    breaker.observe(*_file_not_found("delete_file", 99))
    assert not breaker.is_open


@pytest.mark.unit
@pytest.mark.parametrize(
    "output",
    [
        # dry_run 预览：没有落盘
        json.dumps(
            {"status": "success", "mutation_applied": False, "data": {"dry_run": True, "files": [{"id": "ch-1"}]}}
        ),
        # 未修改任何文件
        json.dumps({"status": "success", "mutation_applied": False, "data": {"modified_files": 0, "files": []}}),
        # 声称已修改但没有任何文件 id
        json.dumps({"status": "success", "mutation_applied": True, "data": {"modified_files": 1, "files": []}}),
    ],
)
def test_batch_replace_without_verified_changed_files_does_not_reset(output):
    breaker = ToolFailureBreaker()
    for idx in range(MAX_TOOL_FAILURES_PER_REQUEST):
        breaker.observe(*_file_not_found("delete_file", idx))
        if idx < MAX_TOOL_FAILURES_PER_REQUEST - 1:
            breaker.observe("batch_replace_files", json.dumps({"old_text": f"a{idx}", "new_text": "b"}), output)
            assert not breaker.is_open
    assert breaker.is_open
    assert breaker.trip.reason == TRIP_REASON_TOTAL


@pytest.mark.unit
def test_batch_replace_progress_keeps_invalid_id_and_lifetime_protections():
    breaker_nf = ToolFailureBreaker()
    breaker_nf.observe(
        "batch_replace_files", '{"old_text": "a", "new_text": "b"}', _batch_replace_ok(["ch-1", "ch-2"])
    )
    for idx in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker_nf.observe(
            "edit_file",
            json.dumps({"id": f"missing-uuid-{idx}", "edits": [{"op": "append", "text": "x"}]}),
            _error("文件不存在或已删除", error_type="file_not_found"),
        )
    assert breaker_nf.is_open and breaker_nf.trip.reason == TRIP_REASON_RECOVERY

    breaker_life = ToolFailureBreaker()
    for idx in range(40):
        breaker_life.observe(*_file_not_found("rename_file", idx))
        if breaker_life.is_open:
            break
        breaker_life.observe(
            "batch_replace_files",
            json.dumps({"old_text": f"a{idx}", "new_text": "b"}),
            _batch_replace_ok([f"ch-{idx}"]),
        )
    assert breaker_life.is_open
    assert breaker_life.trip.reason == TRIP_REASON_TOTAL
    assert breaker_life.trip.failures == breaker_life.lifetime_failure_cap


def _read_miss() -> str:
    return _error(
        "未找到请求的任意文件（文件不存在、已删除或不属于当前项目）。",
        error_type="files_not_found",
        missing_ids=["x"],
    )


@pytest.mark.unit
def test_read_misses_interleaved_with_successful_reads_do_not_trip_consecutive_cap():
    """只读缺失没有副作用：与成功读取交替时不得凑满请求级连续十次致命熔断。"""
    breaker = ToolFailureBreaker()
    for idx in range(MAX_TOOL_FAILURES_PER_REQUEST + 5):
        breaker.observe(
            "read_files",
            json.dumps({"ids": [f"ch-{idx}"]}),
            json.dumps({"status": "success", "data": [{"id": f"ch-{idx}", "content": "正文"}]}, ensure_ascii=False),
        )
        breaker.observe("read_files", json.dumps({"ids": [f"guess-{idx}"]}), _read_miss())
    assert breaker.total_failures == MAX_TOOL_FAILURES_PER_REQUEST + 5
    assert breaker.consecutive_failures == 0
    assert not breaker.is_open


@pytest.mark.unit
def test_read_misses_still_trip_identical_repeat_and_lifetime_cap():
    breaker = ToolFailureBreaker()
    args = json.dumps({"ids": ["guess-1"]})
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker.observe("read_files", args, _read_miss())
    assert breaker.is_open and breaker.trip.reason == TRIP_REASON_IDENTICAL

    breaker_life = ToolFailureBreaker()
    for idx in range(breaker_life.lifetime_failure_cap):
        breaker_life.observe("read_files", json.dumps({"ids": [f"guess-{idx}"]}), _read_miss())
    assert breaker_life.is_open
    assert breaker_life.trip.reason == TRIP_REASON_TOTAL
    assert breaker_life.trip.failures == breaker_life.lifetime_failure_cap


@pytest.mark.unit
def test_read_misses_do_not_mask_write_failures_toward_consecutive_cap():
    """只读缺失不计入连续计数，也不清零已有的写入失败连续计数。"""
    breaker = ToolFailureBreaker()
    for idx in range(MAX_TOOL_FAILURES_PER_REQUEST):
        breaker.observe(
            "edit_file",
            json.dumps({"id": "ch-1", "old": f"s{idx}"}),
            _error("找不到片段", error_type="anchor_not_found"),
        )
        if idx < MAX_TOOL_FAILURES_PER_REQUEST - 1:
            breaker.observe("read_files", json.dumps({"ids": [f"guess-{idx}"]}), _read_miss())
            assert not breaker.is_open
    assert breaker.is_open
    assert breaker.trip.reason == TRIP_REASON_TOTAL
    assert breaker.trip.failures == MAX_TOOL_FAILURES_PER_REQUEST


# ---------------------------------------------------------------------------
# 接线：工具回调与 tool_use_behavior
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_function_tools_record_results_and_short_circuit_after_trip():
    from agent.runtime.tool_executor import ToolExecutor

    calls: list[dict] = []

    async def failing_edit(args):
        calls.append(args)
        return {"content": [{"type": "text", "text": _error("database is locked")}]}

    breaker = ToolFailureBreaker()
    with patch.dict("agent.runtime.tool_executor.TOOL_FUNCTIONS", {"edit_file": failing_edit}):
        executor = ToolExecutor(failure_breaker=breaker)
        for _ in range(MAX_IDENTICAL_TOOL_FAILURES):
            await executor.execute("edit_file", EDIT_ARGS)
        assert breaker.is_open
        assert len(calls) == MAX_IDENTICAL_TOOL_FAILURES

        # 熔断后同一轮里剩下的调用不再执行（写工具绝不能在熔断后落库）
        short = json.loads(await executor.execute("edit_file", EDIT_ARGS))
        assert short["status"] == "error"
        assert short["error_type"] == "tool_failure_circuit_open"
        assert len(calls) == MAX_IDENTICAL_TOOL_FAILURES


@pytest.mark.asyncio
@pytest.mark.unit
async def test_tool_use_behavior_ends_run_once_breaker_is_open():
    from agent.core.workflow_events import StreamEventType
    from agent.runtime import (
        TOOL_FAILURE_STOP_REASON,
        ResponseDone,
        ToolCallDone,
        ToolCallStart,
        run_native_streaming_agent,
    )

    breaker = ToolFailureBreaker()
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES - 1):
        breaker.observe("edit_file", EDIT_ARGS, _error("boom"))
    assert breaker.is_open is False

    turns_called = 0

    class _ScriptedClient:
        served_model = "synthetic"
        served_key_slot = None
        unrecovered_provider_error = None
        last_response_output_capped = False
        last_response_stop_basis = "completed"

        def take_call_timing(self):
            return None

        def take_thinking_before_answer(self):
            return None

        async def stream_turn(self, _turn_input):
            nonlocal turns_called
            turns_called += 1
            yield ToolCallStart(0, "fc-1", "call-1", "edit_file")
            yield ToolCallDone(0, "fc-1", "call-1", "edit_file", EDIT_ARGS)
            yield ResponseDone(
                output_items=[
                    {
                        "type": "function_call",
                        "id": "fc-1",
                        "call_id": "call-1",
                        "name": "edit_file",
                        "arguments": EDIT_ARGS,
                        "status": "completed",
                    }
                ]
            )

    async def failing_edit(_args):
        return {"content": [{"type": "text", "text": _error("boom")}]}

    with (
        patch.dict("agent.runtime.tool_executor.TOOL_FUNCTIONS", {"edit_file": failing_edit}),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
    ):
        events = [
            ev
            async for ev in run_native_streaming_agent(
                state={"user_message": "改第一章", "messages": [], "tool_failure_breaker": breaker},
                agent_type="loop",
                system_prompt="sys",
                model_client=_ScriptedClient(),
            )
        ]

    assert breaker.is_open is True
    assert turns_called == 1
    assert [ev.type for ev in events][-2:] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]
    assert events[-2].data["stop_reason"] == TOOL_FAILURE_STOP_REASON


@pytest.mark.asyncio
@pytest.mark.unit
async def test_stream_adapter_ends_on_trip_error_and_closes_workflow():
    """runner 的熔断 ERROR 经 StreamAdapter 成为 SSE 终止帧：不再发 done，
    并立即关闭上游工作流生成器（计划内交接/自动质检都不会再跑）。"""
    from agent.core.workflow_events import StreamEvent, StreamEventType
    from agent.stream_adapter import StreamAdapter, StreamAdapterConfig

    breaker = ToolFailureBreaker()
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker.observe("edit_file", EDIT_ARGS, _error("database is locked"))

    upstream = {"closed": False, "resumed_after_error": False}

    async def workflow():
        try:
            yield StreamEvent(
                type=StreamEventType.MESSAGE_END,
                data={"stop_reason": "tool_failure_circuit_open", "usage": {"total_tokens": 9}},
            )
            yield StreamEvent(type=StreamEventType.ERROR, data=breaker.trip.as_event_data("loop"))
            upstream["resumed_after_error"] = True
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "unreachable"})
        finally:
            upstream["closed"] = True

    adapter = StreamAdapter(StreamAdapterConfig(process_file_markers=False))
    sse_events = [event async for event in adapter.process_workflow_events(workflow())]

    assert [event.type.value for event in sse_events][-1] == "error"
    assert "done" not in [event.type.value for event in sse_events]
    assert sse_events[-1].data["message"] == breaker.trip.user_message()
    assert upstream == {"closed": True, "resumed_after_error": False}
    # 熔断前的 usage 已计入本轮元数据，随历史落库
    assert adapter.get_last_message_metadata()["usage"] == {"total_tokens": 9}


# ---------------------------------------------------------------------------
# 端到端：本地 OpenAI 兼容端点 + 真实 SDK run-loop
# ---------------------------------------------------------------------------


def _wait_until_serving(host: str, port: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.02)
    raise AssertionError(f"local test server never started listening on {host}:{port}")


def _chunk(delta: dict, finish_reason: str | None = None, usage: dict | None = None) -> dict:
    payload = {
        "id": "chatcmpl-local",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "deepseek-flash",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


def _tool_call_chunks(call_id: str, name: str, arguments: str) -> list[dict]:
    return [
        _chunk({"role": "assistant", "content": ""}),
        _chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": arguments},
                    }
                ]
            }
        ),
        _chunk({}, "tool_calls", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}),
    ]


def _text_chunks(text: str) -> list[dict]:
    return [
        _chunk({"role": "assistant", "content": ""}),
        _chunk({"content": text}),
        _chunk({}, "stop", {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}),
    ]


def _reset_runtime_provider_cache() -> None:
    from agent.core.llm_failover import reset_failover_state
    from agent.core.llm_providers import reset_key_routing_state, reset_provider_client_cache

    reset_provider_client_cache()
    reset_key_routing_state()
    reset_failover_state()


async def _run_against_local_model(
    monkeypatch,
    script,
    edit_impl,
    *,
    state_extra: dict | None = None,
    tool_impls: dict | None = None,
    agent_type: str = "writer",
    followups: list[dict] | None = None,
    run_starts: list[int] | None = None,
    client_may_disconnect: bool = False,
):
    """script(request_index) -> 该次模型调用要返回的 chunk 列表。

    followups：同一个 state 上接着跑的 run，每项 {"agent_type": ..., "state": {...}}；
    run_starts：传入时记下每个 run 第一次请求的下标；
    client_may_disconnect：run 会在流中途断开（截停），服务端写入时断开不算错误。
    """
    from agent.runtime.runner import run_native_streaming_agent

    requests: list[dict] = []
    server_errors: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002
            return

        def do_POST(self):
            try:
                length = int(self.headers.get("content-length") or "0")
                body = json.loads(self.rfile.read(length) or b"{}")
                requests.append(body)
                chunks = script(len(requests) - 1)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                for chunk in chunks:
                    self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError) as exc:
                if not client_may_disconnect:  # pragma: no cover - surfaced via assertion
                    server_errors.append(f"{type(exc).__name__}: {exc}")
            except Exception as exc:  # pragma: no cover - surfaced via assertion
                server_errors.append(f"{type(exc).__name__}: {exc}")
                self.send_response(500)
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _wait_until_serving("127.0.0.1", port)

    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "deepseek")
    monkeypatch.delenv("LLM_BACKUP_PROVIDER", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-local-test-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    for proxy_var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(proxy_var, raising=False)
    _reset_runtime_provider_cache()

    state = {"user_message": "把第一章的甲改成乙", "messages": [], "system_prompt": "base"}
    state.update(state_extra or {})
    impls = {"edit_file": edit_impl, **(tool_impls or {})}
    try:
        with patch.dict("agent.runtime.tool_executor.TOOL_FUNCTIONS", impls):
            events = []
            for run in [{"agent_type": agent_type, "state": {}}, *(followups or [])]:
                state.update(run.get("state") or {})
                if run_starts is not None:
                    run_starts.append(len(requests))
                events.extend([
                    event
                    async for event in run_native_streaming_agent(
                        state=state,
                        agent_type=run["agent_type"],
                        system_prompt="你是测试助手",
                    )
                ])
    finally:
        server.shutdown()
        server.server_close()
        await asyncio.to_thread(thread.join, 1)
        _reset_runtime_provider_cache()

    assert server_errors == []
    return events, requests, state


def _tool_messages(request_body: dict) -> list[str]:
    return [
        str(message.get("content") or "")
        for message in request_body.get("messages", [])
        if message.get("role") == "tool"
    ]


@pytest.fixture
def _reset_model_cache():
    _reset_runtime_provider_cache()
    yield
    _reset_runtime_provider_cache()


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.usefixtures("_reset_model_cache")
async def test_sdk_run_stops_after_identical_failures_and_ends_with_error(monkeypatch):
    from agent.core.workflow_events import StreamEventType
    from agent.runtime.runner import TOOL_FAILURE_STOP_REASON

    attempts: list[dict] = []

    async def locked_edit(args):
        attempts.append(args)
        # 每次报错里的时间戳都不同：等价错误也必须被识别为「相同」
        return {
            "content": [
                {
                    "type": "text",
                    "text": _error(f"执行失败: database is locked [parameters: ('12:00:{len(attempts):02d}',)]"),
                }
            ]
        }

    def script(index: int) -> list[dict]:
        # 模型「不听劝」：无论看到什么错误都原样重试
        return _tool_call_chunks(f"call-{index}", "edit_file", EDIT_ARGS)

    events, requests, state = await _run_against_local_model(monkeypatch, script, locked_edit)

    # 第 3 次相同失败后 run 立即结束：工具执行 3 次、模型只被调用 3 次，没有第 4 轮
    assert len(attempts) == MAX_IDENTICAL_TOOL_FAILURES
    assert len(requests) == MAX_IDENTICAL_TOOL_FAILURES

    # 前两次失败都交还给了模型（第 2、3 次模型调用的输入里能看到工具错误）
    assert "database is locked" in _tool_messages(requests[1])[-1]
    assert "retry_hint" in _tool_messages(requests[2])[-1]

    types = [event.type for event in events]
    assert types[0] == StreamEventType.MESSAGE_START
    assert types.count(StreamEventType.TOOL_RESULT) == MAX_IDENTICAL_TOOL_FAILURES
    assert types[-2:] == [StreamEventType.MESSAGE_END, StreamEventType.ERROR]

    message_end = events[-2].data
    assert message_end["stop_reason"] == TOOL_FAILURE_STOP_REASON
    # 熔断前已消耗的 token 仍要入账
    assert message_end["usage"]["total_tokens"] == 15 * MAX_IDENTICAL_TOOL_FAILURES

    error = events[-1].data
    assert error["reason"] == TRIP_REASON_IDENTICAL
    # 工具名与错误原文只进日志（runner 的熔断告警），不随 ERROR 事件给作者。
    assert "tool_name" not in error
    assert "database is locked" not in error["error"]

    # 已执行的工具调用事件按序流出，且熔断终态不留残缺的 run_items
    assert types.count(StreamEventType.TOOL_USE) == MAX_IDENTICAL_TOOL_FAILURES
    assert "run_items" not in state


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.usefixtures("_reset_model_cache")
async def test_sdk_run_stops_changed_invalid_ids_with_non_refundable_recovery_error(monkeypatch):
    from agent.core.stream_billing import StreamBillingTracker
    from agent.core.workflow_events import StreamEventType
    from agent.runtime.runner import TOOL_FAILURE_STOP_REASON

    bad_ids = ("bad-8b4f", "bad-8b4e", "bad-8b5f")
    attempts: list[dict] = []

    async def missing_edit(args):
        attempts.append(args)
        return {
            "content": [
                {
                    "type": "text",
                    "text": _error("文件不存在或已删除", error_type="file_not_found"),
                }
            ]
        }

    def script(index: int) -> list[dict]:
        arguments = json.dumps(
            {"id": bad_ids[index], "edits": [{"op": "append", "text": "甲"}]},
            ensure_ascii=False,
        )
        return _tool_call_chunks(f"call-{index}", "edit_file", arguments)

    events, requests, _state = await _run_against_local_model(monkeypatch, script, missing_edit)

    assert [attempt["id"] for attempt in attempts] == list(bad_ids)
    assert len(requests) == MAX_IDENTICAL_TOOL_FAILURES
    assert "不要猜测、枚举或改写相似 id" in _tool_messages(requests[2])[-1]
    assert events[-2].type == StreamEventType.MESSAGE_END
    assert events[-2].data["stop_reason"] == TOOL_FAILURE_STOP_REASON
    assert events[-1].type == StreamEventType.ERROR

    error = events[-1].data
    assert error["reason"] == TRIP_REASON_RECOVERY
    assert error["retryable"] is False
    assert error["refundable"] is False

    tracker = StreamBillingTracker()
    tracker.observe(f"event: error\ndata: {json.dumps(error, ensure_ascii=False)}\n\n")
    assert tracker.decide(
        client_disconnected=False, unexpected_exception=False, provider_attempted=True
    ) == ("non_model_error", False)


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.usefixtures("_reset_model_cache")
async def test_sdk_run_recovers_when_retry_succeeds(monkeypatch):
    from agent.core.workflow_events import StreamEventType

    attempts: list[dict] = []

    async def flaky_edit(args):
        attempts.append(args)
        text = _error("database is locked") if len(attempts) <= 2 else _ok()
        return {"content": [{"type": "text", "text": text}]}

    def script(index: int) -> list[dict]:
        if index < 3:
            return _tool_call_chunks(f"call-{index}", "edit_file", EDIT_ARGS)
        return _text_chunks("已改好")

    events, requests, _state = await _run_against_local_model(monkeypatch, script, flaky_edit)

    assert len(attempts) == 3
    assert len(requests) == 4
    types = [event.type for event in events]
    assert StreamEventType.ERROR not in types
    assert types[-1] == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"
    assert "".join(e.data.get("text", "") for e in events if e.type == StreamEventType.TEXT) == "已改好"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runner_uses_request_breaker_from_state():
    """runner 从 state 取请求级熔断器交给 ToolExecutor。"""
    from agent.core.workflow_events import StreamEventType
    from agent.runtime import runner as runner_module

    captured: dict = {}

    def fake_tool_executor(**kwargs):
        captured.update(kwargs)
        raise RuntimeError("stop after build")

    shared = ToolFailureBreaker()
    state = {
        "user_message": "只分析一下",
        "messages": [],
        "tool_failure_breaker": shared,
    }
    with patch.object(runner_module, "ToolExecutor", side_effect=fake_tool_executor):
        events = [
            event
            async for event in runner_module.run_native_streaming_agent(
                state=state, agent_type="writer", system_prompt="sys"
            )
        ]

    assert captured["failure_breaker"] is shared
    assert events[-1].type == StreamEventType.ERROR
    assert events[-1].data["error_type"] == "RuntimeError"


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.usefixtures("_reset_model_cache")
async def test_sdk_unknown_or_retired_tool_never_trips_breaker_and_allows_recovery(monkeypatch):
    """调用已停用或不存在的工具（如旧历史里的 query_files）：返回结构化 tool_not_found 错误
    引导模型改用可用工具，不触发 ToolFailureBreaker 熔断，模型纠偏后正常完成。"""
    from agent.core.workflow_events import StreamEventType

    def script(index: int) -> list[dict]:
        # Repeat retired tool call MORE than MAX_IDENTICAL_TOOL_FAILURES times, then answer cleanly.
        if index < MAX_IDENTICAL_TOOL_FAILURES + 1:
            return _tool_call_chunks(f"call-{index}", "query_files", '{"id": "f1"}')
        return _text_chunks("已改用可用工具并完成")

    events, requests, _state = await _run_against_local_model(monkeypatch, script, None)

    assert len(requests) == MAX_IDENTICAL_TOOL_FAILURES + 2
    assert not any(e.type == StreamEventType.ERROR for e in events)
    assert events[-1].type == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"
    assert "".join(e.data.get("text", "") for e in events if e.type == StreamEventType.TEXT) == "已改用可用工具并完成"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_tool_not_found_error_never_increments_or_trips_breaker():
    """tool_not_found 错误（来自 ToolExecutor 或 invoke_project_tool）
    始终返回清晰结构化引导且不计入熔断器。"""
    from agent.runtime.tool_executor import ToolExecutor, invoke_project_tool

    breaker = ToolFailureBreaker()
    executor = ToolExecutor(failure_breaker=breaker)
    for _ in range(MAX_TOOL_FAILURES_PER_REQUEST + 2):
        text = await executor.execute("query_files", "{}")
        assert text is not None
        payload = json.loads(text)
        assert payload["status"] == "error"
        assert payload["error_type"] == "tool_not_found"
        assert payload["tool_name"] == "query_files"
        assert "query_files" in payload["error"]
        assert "可用" in payload["error"]

    # Direct invoke_project_tool unknown-tool path also emits tool_not_found and does not trip breaker.
    direct_out = await invoke_project_tool("nonexistent_tool", "{}")
    direct_payload = json.loads(direct_out)
    assert direct_payload["status"] == "error"
    assert direct_payload["error_type"] == "tool_not_found"
    assert breaker.observe("nonexistent_tool", "{}", direct_out) == direct_out

    assert breaker.trip is None
    assert breaker.is_open is False
    assert breaker.total_failures == 0
    assert breaker.consecutive_failures == 0


@pytest.mark.unit
def test_real_tool_identical_failures_keep_identical_reason():
    """真实工具以相同参数重复失败仍是 TRIP_REASON_IDENTICAL。"""
    breaker = ToolFailureBreaker()
    error = json.dumps({"status": "error", "error": "database is locked"})
    for _ in range(MAX_IDENTICAL_TOOL_FAILURES):
        breaker.observe("edit_file", '{"id": "f1"}', error)

    assert breaker.trip is not None
    assert breaker.trip.reason == TRIP_REASON_IDENTICAL
    assert "连续几次都没做成" in breaker.trip.user_message()


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.usefixtures("_reset_model_cache")
async def test_next_run_continues_the_previous_run_append_only_via_run_items(monkeypatch):
    """A continuation run automatically starts from state['run_items'] (result.to_input_list()):
    the request only grows at the end (prompt-cache hit) and files read stay readable."""
    read_result = json.dumps({"status": "success", "data": {"id": "f1", "content": "第一章原文。"}}, ensure_ascii=False)

    async def fake_query(_args):
        return {"content": [{"type": "text", "text": read_result}]}

    def script(index: int) -> list[dict]:
        if index == 0:
            return _tool_call_chunks("call-0", "read_files", '{"ids": ["f1"]}')
        return _text_chunks("<file>\n第二章。\n</file>" if index == 1 else "第二章写好了。")

    run_starts: list[int] = []
    _events, requests, state = await _run_against_local_model(
        monkeypatch, script, None,
        tool_impls={"read_files": fake_query},
        followups=[{"agent_type": "loop", "state": {"user_message": "[系统提醒] 请自查并总结"}}],
        run_starts=run_starts,
    )

    first_run_last, second_run_first = requests[run_starts[1] - 1], requests[run_starts[1]]
    previous = first_run_last["messages"]
    assert second_run_first["messages"][: len(previous)] == previous
    assert any("第一章原文" in str(m.get("content")) for m in second_run_first["messages"] if m.get("role") == "tool")
    contents = [str(m.get("content")) for m in second_run_first["messages"]]
    assert contents[-1] == "[系统提醒] 请自查并总结"
    assert state.get("run_items")


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.usefixtures("_reset_model_cache")
async def test_clearing_run_items_starts_a_fresh_run_from_history_items(monkeypatch):
    """When state['run_items'] is cleared/absent, the next run starts fresh from history_items."""
    async def fake_query(_args):
        return {"content": [{"type": "text", "text": json.dumps({"status": "success", "data": {"id": "f1"}})}]}

    def script(index: int) -> list[dict]:
        if index == 0:
            return _tool_call_chunks("call-0", "query_files", '{"id": "f1"}')
        return _text_chunks("好的。")

    run_starts: list[int] = []
    _events, requests, _state = await _run_against_local_model(
        monkeypatch, script, None,
        tool_impls={"query_files": fake_query},
        followups=[{"agent_type": "loop", "state": {"run_items": [], "user_message": "全新起点"}}],
        run_starts=run_starts,
    )

    first_last = requests[run_starts[1] - 1]["messages"]
    second_first = requests[run_starts[1]]["messages"]
    assert any(m.get("role") == "tool" for m in first_last)
    assert not any(m.get("role") == "tool" for m in second_first)
    assert second_first[-1]["content"] == "全新起点"


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.usefixtures("_reset_model_cache")
async def test_sdk_run_soft_skips_update_project_overflow_on_3rd_failure_and_delivers_normal_reply(
    monkeypatch,
):
    """After write_chapter succeeded, 3 consecutive update_project project_field_too_long
    failures soft-skip update_project instead of tripping tool_failure_circuit_open,
    inject a one-shot wrap-up reminder with actual write facts, and let the model deliver
    its normal summary reply cleanly (end_turn, no ERROR, no ITERATION_EXHAUSTED)."""
    from agent.core.workflow_events import StreamEventType
    from agent.tools.file_ops.edit import EDIT_ERROR_PROJECT_FIELD_TOO_LONG
    from agent.tools.tool_context import AgentRequestContext

    req_ctx = AgentRequestContext(project_id="proj-1", user_id="user-1", session_id="sess-1")
    req_ctx.mark_chapter_body_saved("ch-5", "第5章 破局", file_type="draft")
    lengths = (2487, 2350, 2212)
    attempts: list[int] = []

    async def overflowing_update(args):
        phase = str(args.get("current_phase") or "")
        attempts.append(len(phase))
        payload = {
            "status": "error",
            "error": f"current_phase 当前传入 {len(phase)} 字，超出 2000 字上限（多出 {len(phase) - 2000} 字）",
            "error_type": EDIT_ERROR_PROJECT_FIELD_TOO_LONG,
            "user_message": "项目信息超出字数上限，未保存。",
            "mutation_applied": False,
            "field_name": "current_phase",
            "actual_length": len(phase),
            "max_length": 2000,
            "excess": len(phase) - 2000,
            "recommended_target": 1400,
        }
        return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}

    def script(index: int) -> list[dict]:
        if index < 3:
            args = json.dumps({"current_phase": "进" * lengths[index]}, ensure_ascii=False)
            return _tool_call_chunks(f"up-{index}", "update_project", args)
        return _text_chunks("《第5章 破局》已写完并保存，共 3200 字。")

    breaker = ToolFailureBreaker()
    events, requests, state = await _run_against_local_model(
        monkeypatch,
        script,
        None,
        tool_impls={"update_project": overflowing_update},
        state_extra={
            "request_context": req_ctx,
            "tool_failure_breaker": breaker,
        },
    )

    assert attempts == list(lengths)
    assert len(requests) == 4
    assert not breaker.is_open
    assert breaker.trip is None
    assert breaker.update_project_soft_skipped is True

    # The 4th model call sees the soft-skip tool result AND the one-shot reminder with saved chapter facts.
    req4_messages = requests[3]["messages"]
    assert "update_project_skipped" in _tool_messages(requests[3])[-1]
    assert req4_messages[-1]["role"] == "user"
    assert "请立即停止调用 update_project" in req4_messages[-1]["content"]
    assert "第5章 破局" in req4_messages[-1]["content"]

    types = [e.type for e in events]
    assert StreamEventType.ERROR not in types
    assert StreamEventType.ITERATION_EXHAUSTED not in types
    assert types[-1] == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"
    reply = "".join(e.data.get("text", "") for e in events if e.type == StreamEventType.TEXT)
    assert reply == "《第5章 破局》已写完并保存，共 3200 字。"
    assert state.get("run_items")


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.usefixtures("_reset_model_cache")
async def test_sdk_run_soft_stops_stubborn_4th_update_project_overflow_with_factual_reply(
    monkeypatch,
):
    """If a stubborn model ignores the 3rd-attempt soft-skip reminder and calls update_project
    with project_field_too_long a 4th time, runner halts synchronously at 4 calls, emits a
    deterministic factual wrap-up reply naming the saved chapter, and ends cleanly with end_turn
    (no ERROR, no empty reply, no 5th call)."""
    from agent.core.workflow_events import StreamEventType
    from agent.tools.file_ops.edit import EDIT_ERROR_PROJECT_FIELD_TOO_LONG
    from agent.tools.tool_context import AgentRequestContext

    req_ctx = AgentRequestContext(project_id="proj-1", user_id="user-1", session_id="sess-1")
    req_ctx.mark_chapter_body_saved("ch-5", "第5章 破局", file_type="draft")
    lengths = (2487, 2350, 2212, 2100, 2050)
    attempts: list[int] = []

    async def overflowing_update(args):
        phase = str(args.get("current_phase") or "")
        attempts.append(len(phase))
        payload = {
            "status": "error",
            "error": f"current_phase 当前传入 {len(phase)} 字，超出 2000 字上限",
            "error_type": EDIT_ERROR_PROJECT_FIELD_TOO_LONG,
            "user_message": "项目信息超出字数上限，未保存。",
            "mutation_applied": False,
            "field_name": "current_phase",
            "actual_length": len(phase),
            "max_length": 2000,
            "excess": len(phase) - 2000,
            "recommended_target": 1400,
        }
        return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}

    def script(index: int) -> list[dict]:
        args = json.dumps({"current_phase": "进" * lengths[min(index, len(lengths) - 1)]}, ensure_ascii=False)
        return _tool_call_chunks(f"up-{index}", "update_project", args)

    breaker = ToolFailureBreaker()
    events, requests, state = await _run_against_local_model(
        monkeypatch,
        script,
        None,
        tool_impls={"update_project": overflowing_update},
        state_extra={
            "request_context": req_ctx,
            "tool_failure_breaker": breaker,
        },
    )

    # Synchronously halted after the 4th overflow: never reaches a 5th model call.
    assert attempts == [2487, 2350, 2212, 2100]
    assert len(requests) == 4
    assert not breaker.is_open
    assert breaker.trip is None
    assert breaker.soft_stop is None  # Consumed cleanly by runner so later runs are not poisoned.

    types = [e.type for e in events]
    assert StreamEventType.ERROR not in types
    assert StreamEventType.ITERATION_EXHAUSTED not in types
    assert types[-1] == StreamEventType.MESSAGE_END
    assert events[-1].data["stop_reason"] == "end_turn"
    assert events[-1].data["usage"]["total_tokens"] == 15 * 4

    reply = "".join(e.data.get("text", "") for e in events if e.type == StreamEventType.TEXT)
    assert "《第5章 破局》已保存" in reply
    assert "项目记忆字段超出字数上限" in reply
    assert "run_items" not in state


@pytest.mark.unit
def test_chapter_written_this_turn_skips_identical_strike_breaker_and_dedups_reply_batch():
    """NU-007 regression: repeated write_chapter returning chapter_written_this_turn across a
    multi-chapter / self-check turn must NOT trip the 3-strike identical-failure breaker or
    append generic DB-lock retry hints; parallel retries in the same reply count at most once,
    while max_failures_per_request still caps genuine infinite loops."""
    breaker = ToolFailureBreaker()
    rejection = _error(
        "第1章《第一章 初遇》的正文这一轮已经用 write_chapter 写好并保存了，不再整章重写，没有写入。",
        error_type="chapter_written_this_turn",
    )
    args = json.dumps({"chapter": 1, "title": "第一章 初遇", "file_type": "draft"}, ensure_ascii=False)

    # 3+ identical calls across distinct replies must NOT trip repeated_identical_tool_failure
    for seq in range(1, MAX_IDENTICAL_TOOL_FAILURES + 3):
        output = breaker.observe("write_chapter", args, rejection, reply_seq=seq)
        assert output == rejection
    assert not breaker.is_open
    assert breaker.total_failures == MAX_IDENTICAL_TOOL_FAILURES + 2

    # Parallel retries within the SAME reply_seq count at most once
    before_parallel = breaker.total_failures
    for _ in range(4):
        breaker.observe("write_chapter", args, rejection, reply_seq=99)
    assert breaker.total_failures == before_parallel + 1
    assert not breaker.is_open

    # Still bounded by max_failures_per_request if a broken model truly loops without progress
    next_seq = 100
    while breaker.total_failures < MAX_TOOL_FAILURES_PER_REQUEST:
        breaker.observe("write_chapter", args, rejection, reply_seq=next_seq)
        next_seq += 1
    assert breaker.is_open
    assert breaker.trip is not None
    assert breaker.trip.reason == TRIP_REASON_TOTAL

