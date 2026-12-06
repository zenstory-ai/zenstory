"""Wave 1 backend RAM, SSE payload, and DB egress slimming regression tests."""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from agent.core.events import (
    FileEditEndEventData,
    context_event,
    done_event,
    file_edit_end_event,
)
from agent.core.session_loader import SessionLoader
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.loop.history import client_tool_calls, load_loop_history
from agent.loop.turn_context import (
    SSE_CONTEXT_PREVIEW_MAX_CHARS,
    build_loop_turn_context,
    is_auto_focus_only_context_item,
    project_sse_context_items,
)
from agent.service import AgentService
from agent.utils.token_utils import estimate_text_tokens
from config.datetime_utils import normalize_datetime_to_utc
from models import ChatMessage, ChatSession, File, Project, User
from services.features.file_version_service import FileVersionService

SERVER_ROOT = Path(__file__).resolve().parents[2]


def _seed_user_project_session(
    db_session: Session, suffix: str = "wave1"
) -> tuple[User, Project, ChatSession]:
    user = User(
        id=f"user-{suffix}",
        username=f"u_{suffix}",
        email=f"{suffix}@example.invalid",
        hashed_password="x",
    )
    project = Project(
        id=f"proj-{suffix}",
        name="Wave1 Test Project",
        owner_id=user.id,
        project_type="novel",
    )
    chat = ChatSession(
        id=f"sess-{suffix}",
        user_id=user.id,
        project_id=project.id,
        title="Wave1 Session",
        is_active=True,
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(project)
    db_session.flush()
    db_session.add(chat)
    db_session.commit()
    return user, project, chat


# ---------------------------------------------------------------------------
# 1 & 2. Dockerfile MALLOC_ARENA_MAX + database.py env-configurable pool
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_dockerfile_sets_malloc_arena_max_2() -> None:
    dockerfile_text = (SERVER_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "MALLOC_ARENA_MAX=2" in dockerfile_text


@pytest.mark.unit
def test_database_parse_pool_int_defaults_overrides_and_clamping(monkeypatch: pytest.MonkeyPatch) -> None:
    import database

    monkeypatch.delenv("DB_POOL_SIZE", raising=False)
    monkeypatch.delenv("DB_MAX_OVERFLOW", raising=False)
    assert database._parse_pool_int("DB_POOL_SIZE", 10, minimum=1) == 10
    assert database._parse_pool_int("DB_MAX_OVERFLOW", 20, minimum=0) == 20

    monkeypatch.setenv("DB_POOL_SIZE", "6")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "8")
    assert database._parse_pool_int("DB_POOL_SIZE", 10, minimum=1) == 6
    assert database._parse_pool_int("DB_MAX_OVERFLOW", 20, minimum=0) == 8

    # Safe clamping below minimum
    monkeypatch.setenv("DB_POOL_SIZE", "0")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "-5")
    assert database._parse_pool_int("DB_POOL_SIZE", 10, minimum=1) == 1
    assert database._parse_pool_int("DB_MAX_OVERFLOW", 20, minimum=0) == 0

    # Invalid / blank values fall back to default safely
    monkeypatch.setenv("DB_POOL_SIZE", "not-an-int")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "   ")
    assert database._parse_pool_int("DB_POOL_SIZE", 10, minimum=1) == 10
    assert database._parse_pool_int("DB_MAX_OVERFLOW", 20, minimum=0) == 20


# ---------------------------------------------------------------------------
# 3. Eliminate tiktoken runtime load
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_token_estimation_never_imports_tiktoken_and_preserves_cjk_ratio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.utils.token_utils as token_utils

    assert not hasattr(token_utils, "_get_tiktoken_encoder")
    requirements_text = (SERVER_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "tiktoken" not in requirements_text

    # Even if tiktoken is explicitly blocked from import, estimation works with zero error.
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    zh_text = "这是一段用于测试中文字符估算比例的小说正文内容。" * 20
    en_text = "This is an English paragraph for testing Latin token estimation." * 10
    zh_tokens = estimate_text_tokens(zh_text)
    en_tokens = estimate_text_tokens(en_text)

    assert zh_tokens > len(zh_text) // 4
    assert zh_tokens == len(zh_text) // 2
    assert en_tokens == len(en_text) // 4


# ---------------------------------------------------------------------------
# 4. Slim event: context SSE payload
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_project_sse_context_items_omits_autofocus_and_truncates_attached_content() -> None:
    long_focus_body = "焦点正文内容。" * 4_000  # ~28k chars
    long_attached_body = "附加参考资料正文。" * 10_000  # ~90k chars
    long_quote_body = "引用段落内容。" * 300  # ~2.1k chars

    items = [
        {
            "id": "f-focus",
            "type": "outline",
            "title": "第1章 焦点",
            "content": long_focus_body,
            "priority": "critical",
            "metadata": {"is_focus": True, "file_type": "draft"},
        },
        {
            "id": "f-focus-attached",
            "type": "outline",
            "title": "第2章 焦点且显式附加",
            "content": long_attached_body,
            "priority": "critical",
            "metadata": {"is_focus": True, "attached": True, "file_type": "draft"},
        },
        {
            "id": "f-attached-rel",
            "type": "outline",
            "title": "第3章 relation=attached",
            "content": "短附加内容",
            "priority": "critical",
            "metadata": {"is_focus": True, "relation": "attached", "file_type": "outline"},
        },
        {
            "id": "f-library",
            "type": "lore",
            "title": "素材条目",
            "content": long_attached_body,
            "priority": "critical",
            "metadata": {"is_focus": True, "library_material": True},
        },
        {
            "id": "q-1",
            "type": "quote",
            "title": "引用自: 第1章",
            "content": long_quote_body,
            "priority": "critical",
            "metadata": {"is_focus": True, "is_quote": True},
        },
    ]

    assert is_auto_focus_only_context_item(items[0]) is True
    assert is_auto_focus_only_context_item(items[1]) is False
    assert is_auto_focus_only_context_item(items[2]) is False
    assert is_auto_focus_only_context_item(items[3]) is False
    assert is_auto_focus_only_context_item(items[4]) is False

    raw_sse_bytes = len(context_event(items=items, token_count=0).to_sse().encode("utf-8"))
    projected = project_sse_context_items(items)
    slim_sse_bytes = len(context_event(items=projected, token_count=0).to_sse().encode("utf-8"))

    # Auto-focus-only item is omitted; the remaining 4 are kept and capped to 500 chars + "…".
    assert [it["id"] for it in projected] == ["f-focus-attached", "f-attached-rel", "f-library", "q-1"]
    assert len(projected[0]["content"]) == SSE_CONTEXT_PREVIEW_MAX_CHARS + 1
    assert projected[0]["content"].endswith("…")
    assert projected[1]["content"] == "短附加内容"
    assert len(projected[2]["content"]) == SSE_CONTEXT_PREVIEW_MAX_CHARS + 1
    assert len(projected[3]["content"]) == SSE_CONTEXT_PREVIEW_MAX_CHARS + 1

    # Original items list is never mutated.
    assert items[0]["content"] == long_focus_body
    assert items[1]["content"] == long_attached_body
    # Massive SSE wire reduction (>100x on large attachments).
    assert raw_sse_bytes / slim_sse_bytes > 50


@pytest.mark.unit
def test_build_loop_turn_context_preserves_full_text_and_read_snapshots_while_sse_omits_autofocus(
    db_session: Session,
) -> None:
    user, project, _chat = _seed_user_project_session(db_session, suffix="ctx_full")
    body = "这一章的正文非常长，用于验证模型拿全文而 SSE 省去自动焦点。" * 100
    focus = File(
        id="focus-draft-1",
        project_id=project.id,
        title="第1章",
        file_type="draft",
        content=body,
    )
    db_session.add(focus)
    db_session.commit()

    turn_ctx = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={"current_file_id": focus.id},
        language="zh",
    )

    # Model prompt and edit_file read_snapshots keep the full uncompressed focus content.
    assert body in turn_ctx.text
    assert turn_ctx.read_snapshots[focus.id] == body
    assert len(turn_ctx.items) == 1
    assert turn_ctx.items[0]["content"] == body

    # SSE projection omits the auto-focus-only item completely (0 bytes emitted).
    assert project_sse_context_items(turn_ctx.items) == []


# ---------------------------------------------------------------------------
# 5. Slim file_edit_end + done event created_at
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_file_edit_end_event_slim_schema_and_payload_reduction() -> None:
    assert "content_changed" in FileEditEndEventData.model_fields
    body_15kb = "整章正文内容用于对比瘦身前后的体积。" * 500
    before_bytes = len(
        file_edit_end_event(
            file_id="ch-1",
            edits_applied=1,
            new_length=len(body_15kb),
            new_content=body_15kb,
            original_content=body_15kb,
            file_type="draft",
            title="第1章",
        )
        .to_sse()
        .encode("utf-8")
    )
    slim_event = file_edit_end_event(
        file_id="ch-1",
        edits_applied=1,
        new_length=len(body_15kb),
        new_content=None,
        original_content=None,
        content_changed=True,
        file_type="draft",
        title="第1章",
    )
    after_bytes = len(slim_event.to_sse().encode("utf-8"))

    assert slim_event.data["content_changed"] is True
    assert slim_event.data["new_content"] is None
    assert slim_event.data["original_content"] is None
    assert before_bytes / after_bytes > 100


@pytest.mark.asyncio
@pytest.mark.unit
async def test_process_stream_omits_autofocus_context_sse_and_emits_created_at_in_done(
    db_session: Session,
    writing_prompt_configs,
) -> None:
    user, project, chat = _seed_user_project_session(db_session, suffix="done_ts")
    focus = File(
        id="focus-only-1",
        project_id=project.id,
        title="第1章",
        file_type="draft",
        content="自动焦点全文内容。" * 200,
    )
    db_session.add(focus)
    db_session.commit()

    def fake_loop(_state, **_kwargs):
        async def _gen():
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "已完成本轮回复。"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        return _gen()

    with (
        patch("agent.service.run_loop_agent_streaming", side_effect=fake_loop),
        patch("agent.service.create_session", side_effect=lambda: Session(db_session.get_bind())),
    ):
        frames = [
            frame
            async for frame in AgentService().process_stream(
                project_id=project.id,
                user_id=user.id,
                message="你好",
                session=db_session,
                session_id=chat.id,
                metadata={"current_file_id": focus.id},
            )
        ]

    # Auto-focus-only file produces NO event: context frame on the wire.
    assert not any(f.startswith("event: context\n") for f in frames)

    # done SSE frame carries assistant_message_id and ISO-8601 UTC created_at matching persisted row.
    done_frames = [f for f in frames if f.startswith("event: done\n")]
    assert len(done_frames) == 1
    done_data = json.loads(done_frames[0].split("data:", 1)[1].strip())
    assert done_data["assistant_message_id"]
    assert isinstance(done_data.get("created_at"), str)

    persisted = db_session.get(ChatMessage, done_data["assistant_message_id"])
    assert persisted is not None
    expected_iso = normalize_datetime_to_utc(persisted.created_at).isoformat()
    assert done_data["created_at"] == expected_iso
    # Verify ISO string parses cleanly as timezone-aware UTC datetime.
    parsed = datetime.fromisoformat(done_data["created_at"])
    assert parsed.tzinfo is not None

    # Default done_event() without created_at preserves legacy shape.
    assert "created_at" not in done_event(session_id="s1").data


# ---------------------------------------------------------------------------
# 6. Strip bulky arguments in client_tool_calls()
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_client_tool_calls_strips_bulky_argument_bodies_without_mutating_db_or_cold_history(
    db_session: Session,
) -> None:
    user, project, chat = _seed_user_project_session(db_session, suffix="slim_args")
    huge_old = "旧段落正文。" * 1_500
    huge_new = "新段落正文。" * 1_500
    huge_body = "新建完整章节内容。" * 2_000

    tool_calls_list = [
        {
            "id": "tc-1",
            "name": "edit_file",
            "status": "success",
            "arguments": {
                "id": "file-1",
                "file_id": "file-1",
                "title": "第1章",
                "file_type": "draft",
                "edits": [{"op": "replace", "old_text": huge_old, "new_text": huge_new}],
            },
            "result": {
                "id": "file-1",
                "mutation_applied": True,
                "undo": {"before_version_number": 1, "expected_after_updated_at": "2026-12-06T00:00:00Z"},
            },
        },
        {
            "id": "tc-2",
            "name": "create_file",
            "status": "success",
            "arguments": {
                "title": "角色卡",
                "file_type": "character",
                "parent_id": "folder-char",
                "folder": "character",
                "content": huge_body,
            },
            "result": {"id": "file-2", "title": "角色卡", "new_word_count": 1200},
        },
        {
            "id": "tc-3",
            "name": "batch_replace_files",
            "status": "success",
            "arguments": {
                "file_ids": ["file-1", "file-2"],
                "file_types": ["draft"],
                "dry_run": False,
                "old_text": huge_old,
                "new_text": huge_new,
                "replacements": [{"old": huge_old, "new": huge_new}],
            },
            "result": {"files_modified": 2},
        },
        {
            "id": "tc-4",
            "name": "search_files",
            "status": "success",
            "arguments": {"query": "林墨", "pattern": "林.*", "path": "drafts/"},
            "result": {"data": [{"id": "file-1", "title": "第1章", "content": huge_body}]},
        },
    ]
    raw_json = json.dumps(tool_calls_list, ensure_ascii=False)

    # Persist into DB and verify wire projection leaves DB + cold load_loop_history intact.
    msg = ChatMessage(
        session_id=chat.id,
        role="assistant",
        content="改好了。",
        tool_calls=raw_json,
        message_metadata=json.dumps(
            {
                "engine": "loop",
                "display_events": [
                    {"type": "tool_call", "data": {"id": "tc-1"}},
                    {"type": "content", "content": "改好了。"},
                ],
            },
            ensure_ascii=False,
        ),
    )
    db_session.add(msg)
    db_session.commit()

    projected_raw = client_tool_calls(msg.tool_calls)
    assert projected_raw is not None
    assert len(raw_json.encode("utf-8")) / len(projected_raw.encode("utf-8")) > 20

    projected = json.loads(projected_raw)
    # edit_file: bulky `edits` removed, all metadata + undo preserved
    assert projected[0]["arguments"] == {
        "id": "file-1",
        "file_id": "file-1",
        "title": "第1章",
        "file_type": "draft",
    }
    assert projected[0]["result"]["undo"]["before_version_number"] == 1
    # create_file: bulky `content` removed, metadata preserved
    assert projected[1]["arguments"] == {
        "title": "角色卡",
        "file_type": "character",
        "parent_id": "folder-char",
        "folder": "character",
    }
    # batch_replace_files: old_text / new_text / replacements removed, scope metadata preserved
    assert projected[2]["arguments"] == {
        "file_ids": ["file-1", "file-2"],
        "file_types": ["draft"],
        "dry_run": False,
    }
    # search_files: query / pattern / path kept, heavy result content stripped
    assert projected[3]["arguments"] == {"query": "林墨", "pattern": "林.*", "path": "drafts/"}
    assert "content" not in projected[3]["result"]["data"][0]

    # Persisted DB row is untouched and cold load_loop_history still receives original arguments.
    db_session.expire_all()
    persisted = db_session.exec(select(ChatMessage).where(ChatMessage.id == msg.id)).one()
    assert persisted.tool_calls == raw_json
    history = load_loop_history(
        db_session, project_id=project.id, user_id=user.id, chat_session_id=chat.id
    )
    fn_calls = [it for it in history.items if it.get("type") == "function_call"]
    assert len(fn_calls) == 4
    replayed_edit_args = json.loads(fn_calls[0]["arguments"])
    assert replayed_edit_args["edits"][0]["old_text"] == huge_old

    # Fast-path: calls with no bulky keys return the exact original string object.
    small_raw = json.dumps(
        [{"id": "tc-small", "name": "rename_file", "arguments": {"id": "f1", "new_title": "新章名"}}],
        ensure_ascii=False,
    )
    assert client_tool_calls(small_raw) is small_raw


# ---------------------------------------------------------------------------
# 7. SessionLoader.author_edits_for_files zero-TOAST-content hot path
# ---------------------------------------------------------------------------


def _count_file_content_selects(statements: list[str]) -> list[str]:
    """Return SQL statements that select raw ``file.content`` (excluding ``length(...)``)."""
    matched: list[str] = []
    for sql in statements:
        lower = sql.lower()
        if not lower.lstrip().startswith("select"):
            continue
        if not re.search(r"\bfrom\s+\"?file\"?\b", lower):
            continue
        select_clause = lower.split("from", 1)[0]
        # Strip `length(coalesce(file.content, ...))` expressions; any remaining `file.content`
        # means full TOAST body text was projected over the wire.
        without_len = re.sub(r"length\s*\([^)]*file\.content[^)]*\)", "", select_clause)
        if "file.content" in without_len:
            matched.append(sql)
    return matched


@pytest.mark.unit
def test_author_edits_for_files_skips_file_content_fetch_on_30_cached_chapters(
    db_session: Session,
) -> None:
    user, project, _chat = _seed_user_project_session(db_session, suffix="ae_zero_toast")
    versions = FileVersionService()

    chapters: list[File] = []
    for idx in range(30):
        # Create empty draft then update content so before_update stamps cached word_count_rev=2
        # (matching production write_chapter / create_file + StreamAdapter flow).
        f = File(
            id=f"ch-{idx:02d}",
            project_id=project.id,
            title=f"第{idx + 1}章",
            file_type="draft",
            content="",
        )
        chapters.append(f)
    db_session.add_all(chapters)
    db_session.commit()

    base_body = "这是由模型写下的完整章节正文段落。" * 250  # ~4,250 chars each (~127k chars across 30 chapters)
    for idx, f in enumerate(chapters):
        body = f"第{idx + 1}章：\n{base_body}"
        f.content = body
        db_session.add(f)
    db_session.commit()

    for f in chapters:
        versions.create_version(db_session, f.id, f.content, change_type="create", change_source="ai")

    all_ids = [f.id for f in chapters]
    engine = db_session.get_bind()

    def _run_with_sql_trace(ids: list[str], *, alert_state_out: list[Any] | None = None):
        executed: list[str] = []

        def _on_sql(_conn, _cursor, statement, _params, _context, _execmany):
            executed.append(statement)

        event.listen(engine, "before_cursor_execute", _on_sql)
        try:
            res = SessionLoader(project.id, user.id).author_edits_for_files(
                db_session, ids, {}, alert_state_out=alert_state_out
            )
        finally:
            event.remove(engine, "before_cursor_execute", _on_sql)
        return res, executed

    # Case A: All 30 AI chapters untouched -> ZERO File.content SELECTs!
    (block_a, edited_a, snaps_a), sql_a = _run_with_sql_trace(all_ids)
    assert block_a == ""
    assert edited_a == set()
    assert snaps_a is not None and len(snaps_a) == 30
    assert _count_file_content_selects(sql_a) == []

    # Case B: Author edits 2 chapters with different length -> STILL ZERO File.content SELECTs,
    # and alert_state_out receives exact char_count!
    chapters[0].content = chapters[0].content + "\n作者新增了一大段情节。"
    chapters[1].content = chapters[1].content + "\n作者手动补充第二段。"
    db_session.add_all([chapters[0], chapters[1]])
    db_session.commit()
    versions.create_version(db_session, chapters[0].id, chapters[0].content, change_type="edit", change_source="user")

    alert_states: list[tuple[str, str, int, int]] = []
    (block_b, edited_b, _), sql_b = _run_with_sql_trace(all_ids, alert_state_out=alert_states)
    assert edited_b == {chapters[0].id, chapters[1].id}
    assert chapters[0].id in block_b and chapters[1].id in block_b
    assert _count_file_content_selects(sql_b) == []
    state_by_id = {fid: char_count for fid, _ts, _ver, char_count in alert_states}
    assert state_by_id == {
        chapters[0].id: len(chapters[0].content),
        chapters[1].id: len(chapters[1].content),
    }

    # Case C: 1 chapter gets a same-length, same-word-count unversioned manual edit -> File.content
    # is fetched ONLY for that 1 chapter, never for the other 29!
    target = chapters[5]
    orig = target.content
    target.content = orig.replace("模型", "作者", 1)
    assert len(target.content) == len(orig)
    target.updated_at = datetime.utcnow() + timedelta(seconds=10)
    db_session.add(target)
    db_session.commit()

    captured_params: list[tuple[str, Any]] = []

    def _on_sql_params(_conn, _cursor, statement, params, _context, _execmany):
        captured_params.append((statement, params))

    event.listen(engine, "before_cursor_execute", _on_sql_params)
    try:
        _block_c, edited_c, _ = SessionLoader(project.id, user.id).author_edits_for_files(
            db_session, all_ids, {}
        )
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql_params)

    assert edited_c == {chapters[0].id, chapters[1].id, target.id}
    content_queries = [
        (sql, params)
        for sql, params in captured_params
        if _count_file_content_selects([sql])
    ]
    assert len(content_queries) == 1
    _content_sql, content_params = content_queries[0]
    param_vals = set(content_params.values() if isinstance(content_params, dict) else content_params)
    assert target.id in param_vals
    for other in chapters:
        if other.id != target.id:
            assert other.id not in param_vals

    # Case D: 1 legacy chapter missing cached word_count_rev=2 -> File.content is fetched ONLY
    # for that 1 legacy chapter (+ target from Case C), never for the other 28 cached chapters!
    legacy = chapters[10]
    legacy.file_metadata = None
    db_session.add(legacy)
    db_session.commit()

    captured_params_d: list[tuple[str, Any]] = []

    def _on_sql_params_d(_conn, _cursor, statement, params, _context, _execmany):
        captured_params_d.append((statement, params))

    event.listen(engine, "before_cursor_execute", _on_sql_params_d)
    try:
        _block_d, edited_d, _ = SessionLoader(project.id, user.id).author_edits_for_files(
            db_session, all_ids, {}
        )
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql_params_d)

    assert edited_d == {chapters[0].id, chapters[1].id, target.id}
    content_queries_d = [
        (sql, params)
        for sql, params in captured_params_d
        if _count_file_content_selects([sql])
    ]
    assert len(content_queries_d) == 1
    _content_sql_d, content_params_d = content_queries_d[0]
    param_vals_d = set(content_params_d.values() if isinstance(content_params_d, dict) else content_params_d)
    assert {target.id, legacy.id}.issubset(param_vals_d)
    for other in chapters:
        if other.id not in {target.id, legacy.id}:
            assert other.id not in param_vals_d
