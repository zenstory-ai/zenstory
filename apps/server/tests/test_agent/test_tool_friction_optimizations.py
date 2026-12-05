"""Regression tests for tool-failure friction optimizations from 2026-11-29 production audit.

Covers:
1. batch_replace_files idempotent no-op when non-empty old_text == new_text (with ownership guard
   preserved and empty old_text still rejected).
2. read_files(section=...) Tier-3 case-insensitive / whitespace-normalized / unique substring
   fallback (preserving exact & prefix precedence and ambiguity rejection).
3. edit_file lossless pre-normalization for list[str] new/text and exact 2-key XML-to-JSON
   $text wrapper dicts (while still rejecting malformed dicts/empty lists).
4. rename_file & delete_file structured file_not_found + malformed 35-char UUID diagnostic.
"""

from __future__ import annotations

import json

import pytest
from sqlmodel import Session

from agent.tools import mcp_tools
from agent.tools.file_ops.content_range import ContentRangeError, apply_content_range
from agent.tools.tool_inputs import EditFileInput, normalize_edit_file_args, validate_tool_input
from models import File, Project, User
from services.features.activation_event_service import activation_event_service


def _parse_mcp(raw: dict) -> dict:
    return json.loads(raw["content"][0]["text"])


@pytest.fixture
def owner_project(db_session, monkeypatch):
    user = User(
        username="friction-owner",
        email="friction-owner@example.test",
        hashed_password="x",
        email_verified=True,
    )
    project = Project(name="工具摩擦优化测试", owner_id=user.id)
    db_session.add(user)
    db_session.flush()
    db_session.add(project)
    db_session.commit()
    monkeypatch.setattr(activation_event_service, "record_ai_write_accepted", lambda *_a, **_kw: None)
    return user, project


def _req_ctx(session: Session, user: User, project: Project) -> mcp_tools.AgentRequestContext:
    engine = session.get_bind()
    return mcp_tools.AgentRequestContext(
        session=None,
        user_id=user.id,
        project_id=project.id,
        session_id=None,
        create_session_func=lambda: Session(engine),
    )


# ---------------------------------------------------------------------------
# 1. batch_replace_files: idempotent old_text == new_text no-op
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_batch_replace_same_nonempty_text_returns_idempotent_noop_and_keeps_ownership_guard(
    db_session, owner_project
):
    user, project = owner_project
    f = File(project_id=project.id, title="第1章", content="　　青石巷夜雨。", file_type="draft")
    db_session.add(f)
    db_session.commit()

    payload = _parse_mcp(
        await mcp_tools.batch_replace_files(
            {"old_text": "青石巷夜雨", "new_text": "青石巷夜雨", "file_ids": [f.id]},
            request_context=_req_ctx(db_session, user, project),
        )
    )
    assert payload["status"] == "success"
    assert payload["mutation_applied"] is False
    assert payload["data"]["unchanged"] is True
    assert payload["data"]["modified_files"] == 0
    assert "完全相同" in payload["note"]

    # Ownership check still executes even on old_text == new_text.
    intruder = User(
        username="friction-intruder",
        email="friction-intruder@example.test",
        hashed_password="x",
        email_verified=True,
    )
    db_session.add(intruder)
    db_session.commit()
    denied = _parse_mcp(
        await mcp_tools.batch_replace_files(
            {"old_text": "青石巷夜雨", "new_text": "青石巷夜雨"},
            request_context=_req_ctx(db_session, intruder, project),
        )
    )
    assert denied["status"] == "error"

    # Empty old_text is still rejected as invalid_edit.
    empty = _parse_mcp(
        await mcp_tools.batch_replace_files(
            {"old_text": "", "new_text": ""},
            request_context=_req_ctx(db_session, user, project),
        )
    )
    assert empty["status"] == "error"
    assert empty["error_type"] == "invalid_edit"


# ---------------------------------------------------------------------------
# 2. read_files(section=...): Tier-3 unique substring & case/whitespace fallback
# ---------------------------------------------------------------------------


def test_content_range_section_tier3_unique_subtitle_and_case_whitespace_matching():
    long_filler = "雨夜漫长，灯火未熄。" * 1300  # > 12,000 chars so short-file fallback does NOT mask errors
    outline = (
        f"## 第一幕：青州起势\n{long_filler}\n\n"
        "## 第二幕：暴雨夜的决裂\n林舟在港口截住了密信。\n\n"
        "## Act III:  Final   Showdown\nWren opens the vault.\n\n"
        "## 附录：人物关系（上）\n甲与乙。\n\n"
        "## 附录：人物关系（下）\n丙与丁。"
    )

    # Unique subtitle substring match (no "第二幕：" prefix)
    r1 = apply_content_range({"id": "f", "content": outline}, {"section": "暴雨夜的决裂"})
    assert r1["section"] == "## 第二幕：暴雨夜的决裂"
    assert "林舟在港口截住了密信。" in r1["content"]
    assert "Final   Showdown" not in r1["content"]

    # Case-insensitive + whitespace-collapsed match
    r2 = apply_content_range({"id": "f", "content": outline}, {"section": "act iii: final showdown"})
    assert r2["section"] == "## Act III:  Final   Showdown"
    assert "Wren opens the vault." in r2["content"]

    # Ambiguous substring match STILL fails as ambiguous (never guesses between two sections)
    with pytest.raises(ContentRangeError) as exc_info:
        apply_content_range({"id": "f", "content": outline}, {"section": "人物关系"})
    assert exc_info.value.reason == "ambiguous"

    # 1-char query does NOT trigger substring match (avoids accidental noise matches)
    with pytest.raises(ContentRangeError) as short_exc:
        apply_content_range({"id": "f", "content": outline}, {"section": "裂"})
    assert short_exc.value.reason == "not_found"


# ---------------------------------------------------------------------------
# 3. edit_file pre-normalization: list[str] & exact 2-key XML-to-JSON $text wrapper
# ---------------------------------------------------------------------------


def test_edit_file_normalization_recovers_list_str_and_xml_text_wrapper_safely():
    # Shape A: list[str] for new (replace) and text (append/insert_after)
    norm_list = normalize_edit_file_args(
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "edits": [
                {"op": "replace", "old": "旧段", "new": ["新段一", "新段二"]},
                {"op": "insert_after", "anchor": "结尾", "text": ["", "追加段"]},
            ],
        }
    )
    assert norm_list["edits"][0]["new"] == "新段一\n新段二"
    assert norm_list["edits"][1]["text"] == "\n追加段"

    # Shape B: exact 2-key XML-to-JSON nested dict in new (or old)
    norm_xml = normalize_edit_file_args(
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "edits": [
                {"op": "replace", "new": {"$text": "替换后内容", "old": "原文内容"}},
                {"op": "replace", "old": {"$text": "原文二", "new": "替换二"}},
            ],
        }
    )
    assert norm_xml["edits"][0] == {"op": "replace", "old": "原文内容", "new": "替换后内容"}
    assert norm_xml["edits"][1] == {"op": "replace", "old": "原文二", "new": "替换二"}

    # Malformed shapes remain untouched (rejected cleanly by Pydantic/editor):
    # - dict with unexpected keys like {"tool_call": "..."}
    # - empty list or list with non-str elements
    norm_bad = normalize_edit_file_args(
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "edits": [
                {"op": "replace", "old": "原文", "new": {"tool_call": "leak"}},
                {"op": "replace", "old": "原文", "new": []},
                {"op": "replace", "old": "原文", "new": ["ok", 123]},
            ],
        }
    )
    assert isinstance(norm_bad["edits"][0]["new"], dict)
    assert norm_bad["edits"][1]["new"] == []
    assert norm_bad["edits"][2]["new"] == ["ok", 123]

    # Missing top-level id is still rejected loudly.
    parsed, err = validate_tool_input(
        EditFileInput,
        {"edits": [{"op": "replace", "old": "a", "new": "b"}]},
        tool_name="edit_file",
    )
    assert parsed is None and err is not None and err["status"] == "error"


# ---------------------------------------------------------------------------
# 4. rename_file & delete_file: structured file_not_found + malformed UUID hint
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rename_and_delete_file_report_structured_file_not_found_and_malformed_uuid_hint(
    db_session, owner_project
):
    user, project = owner_project
    req_ctx = _req_ctx(db_session, user, project)
    truncated_35 = "12345678-1234-1234-1234-12345678901"  # 35 chars (missing 1 hex digit)
    assert len(truncated_35) == 35

    rename_payload = _parse_mcp(
        await mcp_tools.rename_file({"id": truncated_35, "title": "新章名"}, request_context=req_ctx)
    )
    assert rename_payload["status"] == "error"
    assert rename_payload["error_type"] == "file_not_found"
    assert "35" in rename_payload["error"] and "36" in rename_payload["error"]
    assert rename_payload["user_message"] == "未找到目标文件，文件未改动。"

    delete_payload = _parse_mcp(
        await mcp_tools.delete_file({"id": truncated_35}, request_context=req_ctx)
    )
    assert delete_payload["status"] == "error"
    assert delete_payload["error_type"] == "file_not_found"
    assert "35" in delete_payload["error"] and "36" in delete_payload["error"]
    assert delete_payload["user_message"] == "未找到目标文件，文件未改动。"
