"""Regression tests for 9-locale deterministic agent user-facing copy and
empty-reply saved-files fallback (reproducing prod Vietnamese s=0559c79f and
empty-bubble s=e6e31230).
"""

from __future__ import annotations

import pytest

from agent.core import author_facing_text
from agent.loop import run_support
from agent.runtime import runner
from core.i18n import SUPPORTED_LANGUAGES


@pytest.mark.unit
@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
def test_all_9_locales_produce_distinct_native_deterministic_copy(lang: str):
    titles = ["Chapter 1"]

    # 1) author_facing_text templates
    rewrite = author_facing_text.rewrite_not_saved_notice(lang)
    refused = author_facing_text.chapter_rewrite_refused_notice(lang)
    self_check_clean = author_facing_text.self_check_saved_fallback_text(lang, titles, mutated=False)
    self_check_mutated = author_facing_text.self_check_saved_fallback_text(lang, titles, mutated=True)
    body_cut = author_facing_text.body_cut_at_output_cap_notice(lang, '"Chapter 1"')
    empty_reply_named = author_facing_text.saved_files_empty_reply_fallback_text(lang, titles)
    empty_reply_generic = author_facing_text.saved_files_empty_reply_fallback_text(lang, [])
    surplus_body = author_facing_text.surplus_body_not_saved_notice(lang)
    no_reply = author_facing_text.empty_reply_notice(lang, can_resend=False)
    no_reply_resend = author_facing_text.empty_reply_notice(lang, can_resend=True)
    untitled = author_facing_text.untitled_label(lang)
    compacting = author_facing_text.compaction_status_text(lang, "compacting")
    archived = author_facing_text.compaction_status_text(lang, "archived")
    skipped = author_facing_text.compaction_status_text(lang, "skipped")
    assembling = author_facing_text.stream_status_text(lang, "assembling_context")
    thinking = author_facing_text.stream_status_text(lang, "thinking")
    thinking_trunc = author_facing_text.persisted_thinking_truncation_marker(lang)
    tool_prep_edit = author_facing_text.tool_preparing_text(lang, "edit_file")
    tool_prep_default = author_facing_text.tool_preparing_text(lang, "unknown_tool")
    tool_arg_edit = author_facing_text.tool_arg_progress_text(lang, "edit_file", 1800)
    tool_arg_default = author_facing_text.tool_arg_progress_text(lang, "unknown_tool", 1800)
    deadline_reason = author_facing_text.deadline_pause_reason(lang)

    # 2) run_support wrap-up templates
    skipped_named = run_support.wrap_up_self_check_skipped_text(lang, titles)
    skipped_fallback = run_support.wrap_up_self_check_skipped_text(lang, [])

    # 3) runner memory-overflow wrap-up + tool arg tracker
    mem_prior = runner._soft_stop_wrap_up_text(None, None, language=lang, has_prior_chat_text=True)
    mem_none = runner._soft_stop_wrap_up_text(None, None, language=lang, has_prior_chat_text=False)
    tracker = runner._ToolArgProgressTracker(language=lang)
    start_ev = tracker.on_start(
        runner.ToolCallStart(call_id="c1", name="write_chapter", item_id="i1", output_index=0)
    )
    delta_ev = tracker.on_delta(
        runner.ToolCallArgsDelta(item_id="i1", output_index=0, delta="x" * 1600)
    )
    assert start_ev.data["message"] == author_facing_text.tool_preparing_text(lang, "write_chapter")
    assert delta_ev is not None
    assert "1600" in delta_ev.data["message"]

    # 4) message_manager persisted thinking truncation marker
    from agent.core.message_manager import truncate_persisted_thinking

    truncated_thinking = truncate_persisted_thinking("a" * 200, max_chars=120, language=lang)
    assert truncated_thinking.endswith(thinking_trunc)

    all_texts = [
        rewrite,
        refused,
        self_check_clean,
        self_check_mutated,
        body_cut,
        empty_reply_named,
        empty_reply_generic,
        surplus_body,
        no_reply,
        no_reply_resend,
        untitled,
        compacting,
        archived,
        skipped,
        assembling,
        thinking,
        thinking_trunc,
        tool_prep_edit,
        tool_prep_default,
        tool_arg_edit,
        tool_arg_default,
        deadline_reason,
        skipped_named,
        skipped_fallback,
        mem_prior,
        mem_none,
        start_ev.data["message"],
        delta_ev.data["message"],
    ]
    assert all(isinstance(t, str) and t.strip() for t in all_texts)

    # Non-English locales must NOT silently fall back to the English string.
    if lang != "en":
        assert surplus_body != author_facing_text.surplus_body_not_saved_notice("en")
        assert no_reply != author_facing_text.empty_reply_notice("en", can_resend=False)
        assert no_reply_resend != author_facing_text.empty_reply_notice("en", can_resend=True)
        assert rewrite != author_facing_text.rewrite_not_saved_notice("en")
        assert refused != author_facing_text.chapter_rewrite_refused_notice("en")
        assert skipped_named != run_support.wrap_up_self_check_skipped_text("en", titles)
        assert empty_reply_named != author_facing_text.saved_files_empty_reply_fallback_text("en", titles)
        assert compacting != author_facing_text.compaction_status_text("en", "compacting")
        assert assembling != author_facing_text.stream_status_text("en", "assembling_context")
        assert thinking != author_facing_text.stream_status_text("en", "thinking")
        assert thinking_trunc != author_facing_text.persisted_thinking_truncation_marker("en")
        assert tool_prep_edit != author_facing_text.tool_preparing_text("en", "edit_file")
        assert tool_arg_edit != author_facing_text.tool_arg_progress_text("en", "edit_file", 1800)
        assert deadline_reason != author_facing_text.deadline_pause_reason("en")
        assert mem_prior != runner._soft_stop_wrap_up_text(None, None, language="en", has_prior_chat_text=True)

    # Non-zh locales must NOT leak Chinese characters.
    if lang not in ("zh", "zh-TW", "ja"):
        for text in all_texts:
            assert not author_facing_text.text_contains_cjk(text), f"{lang} leaked CJK: {text!r}"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
async def test_async_wrap_up_and_collaboration_cap_localize_all_9_locales(lang: str):
    wrap_normal = await run_support.wrap_up_text(lang, request_context=None)
    collab_named = await run_support.collaboration_cap_text(lang, 8, ["Tập 2"], request_context=None)
    collab_empty = await run_support.collaboration_cap_text(lang, 8, [], request_context=None)

    assert wrap_normal.strip()
    assert "Tập 2" in collab_named
    assert "8" in collab_named and "8" in collab_empty

    if lang != "en":
        assert wrap_normal != await run_support.wrap_up_text("en", request_context=None)
        assert collab_empty != await run_support.collaboration_cap_text("en", 8, [], request_context=None)

    if lang not in ("zh", "zh-TW", "ja"):
        assert not author_facing_text.text_contains_cjk(wrap_normal)
        assert not author_facing_text.text_contains_cjk(collab_named)


@pytest.mark.unit
def test_vietnamese_self_check_skipped_matches_prod_case_and_bool_compat_preserved():
    # Prod s=0559c79f regression: Vietnamese user must receive Vietnamese, not English
    vi_text = run_support.wrap_up_self_check_skipped_text("vi", ["Tập 2 - Quà sinh nhật"])
    assert "Tập 2 - Quà sinh nhật" in vi_text
    assert "Đã lưu" in vi_text
    assert "saved; this round" not in vi_text

    # Backward compatibility for legacy bool callers (`english=True/False`)
    assert run_support.wrap_up_self_check_skipped_text(True, ["Ch 1"]) == run_support.wrap_up_self_check_skipped_text(
        "en", ["Ch 1"]
    )
    assert run_support.wrap_up_self_check_skipped_text(False, ["第一章"]) == run_support.wrap_up_self_check_skipped_text(
        "zh", ["第一章"]
    )
    assert author_facing_text.rewrite_not_saved_notice(True) == author_facing_text.REWRITE_NOT_SAVED_NOTICE_EN
    assert author_facing_text.rewrite_not_saved_notice(False) == author_facing_text.REWRITE_NOT_SAVED_NOTICE


@pytest.mark.unit
def test_service_default_session_title_supports_all_9_locales():
    from agent.service import _default_session_title

    assert _default_session_title("vi") == "Trợ lý AI"
    assert _default_session_title("zh-TW") == "AI 助手對話"
    assert _default_session_title("es") == "Asistente de IA"
    assert _default_session_title("ja") == "AIアシスタント"
    assert _default_session_title("ko") == "AI 어시스턴트"


@pytest.mark.unit
def test_collect_saved_write_summary_and_empty_reply_fallback():
    from types import SimpleNamespace

    from agent.service import _collect_saved_write_summary

    # Case 1: Saved body in request_context (reproduces s=e6e31230 where leaked tool tags were stripped)
    req_ctx = SimpleNamespace(
        saved_bodies_this_request=lambda: {"f1": "第一章 开篇"},
        unsaved_chapter_replacement_ids=lambda: set(),
    )
    stream_adapter = SimpleNamespace(get_saved_file_word_counts=lambda: {"f1": 1820})
    titles, has_write = _collect_saved_write_summary(
        req_ctx,
        stream_adapter,
        [{"name": "write_chapter", "status": "success", "result": {"id": "f1", "title": "第一章 开篇"}}],
    )
    assert has_write is True
    assert titles == ["第一章 开篇"]
    assert "《第一章 开篇》" in author_facing_text.saved_files_empty_reply_fallback_text("zh", titles)

    # Case 2: Read-only tools only -> must NOT fabricate a saved-files fallback
    req_ctx_ro = SimpleNamespace(
        saved_bodies_this_request=lambda: {},
        unsaved_chapter_replacement_ids=lambda: set(),
    )
    stream_adapter_ro = SimpleNamespace(get_saved_file_word_counts=lambda: {})
    titles_ro, has_write_ro = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_ro,
        [{"name": "read_files", "status": "success", "result": {"files": []}}],
    )
    assert has_write_ro is False
    assert titles_ro == []

    # Case 3: Edit/create tool with mutation_applied=False -> must NOT claim saved
    titles_noop, has_write_noop = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_ro,
        [{"name": "edit_file", "status": "success", "result": {"mutation_applied": False, "title": "第一章"}}],
    )
    assert has_write_noop is False
    assert titles_noop == []

    # Case 4: edit_file succeeded with mutation_applied=True -> captures title
    titles_edit, has_write_edit = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_ro,
        [{"name": "edit_file", "status": "success", "result": {"mutation_applied": True, "title": "大纲"}}],
    )
    assert has_write_edit is True
    assert titles_edit == ["大纲"]

    # Case 5: batch_replace_files dry_run=False extracts per-file titles; dry_run=True is ignored
    titles_batch_dry, has_write_batch_dry = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_ro,
        [{"name": "batch_replace_files", "status": "success", "result": {"dry_run": True, "modified_files": 2}}],
    )
    assert has_write_batch_dry is False
    assert titles_batch_dry == []

    titles_batch, has_write_batch = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_ro,
        [
            {
                "name": "batch_replace_files",
                "status": "success",
                "result": {
                    "dry_run": False,
                    "mutation_applied": True,
                    "modified_files": 2,
                    "files": [{"id": "f1", "title": "第一章"}, {"id": "f2", "title": "第二章"}],
                },
            }
        ],
    )
    assert has_write_batch is True
    assert titles_batch == ["第一章", "第二章"]

    # Case 6: delete_file confirms a change without claiming the deleted file was "saved"
    titles_del, has_write_del = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_ro,
        [{"name": "delete_file", "status": "success", "result": {"mutation_applied": True, "title": "废弃草稿"}}],
    )
    assert has_write_del is True
    assert titles_del == []

    # Case 7: unconfirmed/failed/timed-out streamed save (saved_counts={fid: None}) must NOT count as confirmed
    stream_adapter_unconfirmed = SimpleNamespace(get_saved_file_word_counts=lambda: {"f_fail": None})
    titles_unc, has_write_unc = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_unconfirmed,
        [
            {
                "name": "create_file",
                "status": "success",
                "result": {"id": "f_fail", "title": "未保存章节", "awaiting_body": True},
            }
        ],
    )
    assert has_write_unc is False
    assert titles_unc == []

    # Case 8: create_file with body_in_reply=True whose body failed to save must NOT count as confirmed
    titles_bir, has_write_bir = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_ro,
        [
            {
                "name": "create_file",
                "status": "success",
                "result": {"id": "f_bir", "title": "第二章", "body_in_reply": True},
            }
        ],
    )
    assert has_write_bir is False
    assert titles_bir == []

    # Case 9: unsaved chapter replacement IDs are excluded even if saved_counts had an entry
    req_ctx_unsaved_rep = SimpleNamespace(
        saved_bodies_this_request=lambda: {"f_rep": "重写章"},
        unsaved_chapter_replacement_ids=lambda: {"f_rep"},
    )
    stream_adapter_rep = SimpleNamespace(get_saved_file_word_counts=lambda: {"f_rep": 1500})
    titles_rep, has_write_rep = _collect_saved_write_summary(
        req_ctx_unsaved_rep,
        stream_adapter_rep,
        [{"name": "write_chapter", "status": "success", "result": {"id": "f_rep", "title": "重写章", "awaiting_body": True}}],
    )
    assert has_write_rep is False
    assert titles_rep == []

    # Case 10: update_project no-op (updated_fields=[]) is ignored; real update sets has_write=True
    titles_up_noop, has_write_up_noop = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_ro,
        [{"name": "update_project", "status": "success", "result": {"updated_fields": []}}],
    )
    assert has_write_up_noop is False
    assert titles_up_noop == []

    titles_up_ok, has_write_up_ok = _collect_saved_write_summary(
        req_ctx_ro,
        stream_adapter_ro,
        [{"name": "update_project", "status": "success", "result": {"updated_fields": ["synopsis"]}}],
    )
    assert has_write_up_ok is True
    assert titles_up_ok == []


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.usefixtures("writing_prompt_configs", "shell_engine")
@pytest.mark.parametrize(
    ("lang", "title", "expected_fragment"),
    [
        ("zh", "第一章 开篇", "《第一章 开篇》"),
        ("vi", "Tập 2 - Quà sinh nhật", 'Đã lưu "Tập 2 - Quà sinh nhật"'),
    ],
)
async def test_process_stream_emits_and_persists_localized_fallback_on_empty_reply_after_save(
    db_session,
    lang: str,
    title: str,
    expected_fragment: str,
):
    """Reproduces prod s=e6e31230: write succeeded, model emitted no visible prose (e.g. stripped leaked tool tags)."""
    import json
    import uuid
    from unittest.mock import patch

    from sqlmodel import Session, select

    from agent.core.workflow_events import StreamEvent, StreamEventType
    from agent.runtime.guards.events import mcp_text_result
    from agent.service import AgentService
    from models import ChatMessage, Project, User

    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=str(uuid.uuid4()),
        username=f"empty_fallback_{suffix}",
        email=f"empty-fallback-{suffix}@example.com",
        hashed_password="hashed",
        email_verified=True,
    )
    project = Project(
        id=str(uuid.uuid4()),
        name="Empty Reply Fallback Project",
        owner_id=user.id,
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(project)
    db_session.commit()

    service = AgentService()

    def _fresh_session():
        return Session(db_session.get_bind())

    async def write_only_no_text_stream(*_args, **_kwargs):
        yield StreamEvent(
            type=StreamEventType.TOOL_USE,
            data={"id": "call_1", "name": "edit_file", "input": {"id": "f1", "edits": []}},
        )
        yield StreamEvent(
            type=StreamEventType.TOOL_RESULT,
            data={
                "tool_use_id": "call_1",
                "name": "edit_file",
                "result": mcp_text_result(
                    json.dumps(
                        {
                            "status": "success",
                            "data": {"id": "f1", "title": title, "mutation_applied": True},
                        },
                        ensure_ascii=False,
                    )
                ),
            },
        )
        yield StreamEvent(
            type=StreamEventType.MESSAGE_END,
            data={"stop_reason": "end_turn", "usage": {"input_tokens": 100, "output_tokens": 20}},
        )

    with (
        patch("agent.service.run_loop_agent_streaming", side_effect=write_only_no_text_stream),
        patch("agent.service.create_session", side_effect=_fresh_session),
    ):
        events = [
            ev
            async for ev in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="保存修改",
                session=db_session,
                language=lang,
            )
        ]

    event_types = [ev.split("\n", 1)[0].removeprefix("event: ").strip() for ev in events if ev.startswith("event: ")]
    content_start_idx = event_types.index("content_start")
    content_idx = event_types.index("content")
    content_end_idx = event_types.index("content_end")
    assert content_start_idx < content_idx < content_end_idx

    thinking_messages = [
        json.loads(ev.split("data:", 1)[1].strip()).get("message", "")
        for ev in events
        if "event: thinking\n" in ev
    ]
    assert author_facing_text.stream_status_text(lang, "assembling_context") in thinking_messages
    assert author_facing_text.stream_status_text(lang, "thinking") in thinking_messages

    content_events = [ev for ev in events if "event: content\n" in ev]
    assert content_events, f"Expected fallback content SSE event, got: {events}"
    streamed_text = "".join(
        json.loads(ev.split("data:", 1)[1].strip()).get("text", "") for ev in content_events
    )
    assert expected_fragment in streamed_text

    session_started = next(e for e in events if "event: session_started" in e)
    session_id = json.loads(session_started.split("data:", 1)[1].strip())["session_id"]
    db_session.expire_all()
    assistant_row = db_session.exec(
        select(ChatMessage).where(ChatMessage.session_id == session_id, ChatMessage.role == "assistant")
    ).first()
    assert assistant_row is not None
    assert expected_fragment in (assistant_row.content or "")


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.usefixtures("writing_prompt_configs", "shell_engine")
async def test_process_stream_does_not_emit_saved_fallback_on_readonly_empty_reply(db_session):
    """Read-only empty turns say that no reply was generated, never a false 'files saved' receipt."""
    import json
    import uuid
    from unittest.mock import patch

    from sqlmodel import Session

    from agent.core.workflow_events import StreamEvent, StreamEventType
    from agent.runtime.guards.events import mcp_text_result
    from agent.service import AgentService
    from models import Project, User

    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=str(uuid.uuid4()),
        username=f"ro_empty_{suffix}",
        email=f"ro-empty-{suffix}@example.com",
        hashed_password="hashed",
        email_verified=True,
    )
    project = Project(
        id=str(uuid.uuid4()),
        name="ReadOnly Empty Project",
        owner_id=user.id,
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(project)
    db_session.commit()

    service = AgentService()

    def _fresh_session():
        return Session(db_session.get_bind())

    async def readonly_no_text_stream(*_args, **_kwargs):
        yield StreamEvent(
            type=StreamEventType.TOOL_USE,
            data={"id": "call_ro", "name": "read_files", "input": {"file_ids": ["f1"]}},
        )
        yield StreamEvent(
            type=StreamEventType.TOOL_RESULT,
            data={
                "tool_use_id": "call_ro",
                "name": "read_files",
                "result": mcp_text_result(
                    json.dumps({"status": "success", "data": {"files": [{"id": "f1", "title": "第一章"}]}}, ensure_ascii=False)
                ),
            },
        )
        yield StreamEvent(
            type=StreamEventType.MESSAGE_END,
            data={"stop_reason": "end_turn", "usage": {"input_tokens": 50, "output_tokens": 10}},
        )

    with (
        patch("agent.service.run_loop_agent_streaming", side_effect=readonly_no_text_stream),
        patch("agent.service.create_session", side_effect=_fresh_session),
    ):
        events = [
            ev
            async for ev in service.process_stream(
                project_id=str(project.id),
                user_id=str(user.id),
                message="帮我看下第一章",
                session=db_session,
                language="zh",
            )
        ]

    content_events = [ev for ev in events if "event: content\n" in ev]
    streamed_text = "".join(json.loads(ev.split("data:", 1)[1].strip())["text"] for ev in content_events)
    assert streamed_text == author_facing_text.empty_reply_notice("zh", can_resend=True)
    assert "保存" not in streamed_text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_native_copy_polish_invariants_across_all_locales():
    from core.i18n import default_chat_session_title, new_chat_session_title

    def _collect_all(lang: str) -> list[str]:
        titles = ["Chapter 1"]
        return [
            author_facing_text.format_localized_titles(lang, titles),
            author_facing_text.rewrite_not_saved_notice(lang),
            author_facing_text.chapter_rewrite_refused_notice(lang),
            author_facing_text.self_check_saved_fallback_text(lang, titles, mutated=False),
            author_facing_text.self_check_saved_fallback_text(lang, titles, mutated=True),
            author_facing_text.self_check_saved_fallback_text(lang, [], mutated=False),
            author_facing_text.self_check_saved_fallback_text(lang, [], mutated=True),
            author_facing_text.body_cut_at_output_cap_notice(lang, "Chapter 1"),
            author_facing_text.this_chapter_fallback_label(lang),
            author_facing_text.saved_files_empty_reply_fallback_text(lang, titles),
            author_facing_text.saved_files_empty_reply_fallback_text(lang, []),
            author_facing_text.surplus_body_not_saved_notice(lang),
            author_facing_text.empty_reply_notice(lang, can_resend=False),
            author_facing_text.empty_reply_notice(lang, can_resend=True),
            author_facing_text.compaction_status_text(lang, "compacting"),
            author_facing_text.compaction_status_text(lang, "archived"),
            author_facing_text.compaction_status_text(lang, "skipped"),
            author_facing_text.memory_overflow_wrap_up_text(lang, titles, has_prior_chat_text=True),
            author_facing_text.memory_overflow_wrap_up_text(lang, titles, has_prior_chat_text=False),
            author_facing_text.memory_overflow_wrap_up_text(
                lang, [], has_prior_chat_text=False, write_succeeded=True
            ),
            author_facing_text.memory_overflow_wrap_up_text(
                lang, [], has_prior_chat_text=False, write_succeeded=False
            ),
            author_facing_text.stream_status_text(lang, "assembling_context"),
            author_facing_text.stream_status_text(lang, "thinking"),
            author_facing_text.persisted_thinking_truncation_marker(lang),
            author_facing_text.deadline_pause_reason(lang),
            *(
                author_facing_text.tool_preparing_text(lang, tool)
                for tool in (
                    "edit_file",
                    "batch_replace_files",
                    "write_chapter",
                    "create_file",
                    "read_files",
                    "search_files",
                    "query_files",
                    "update_project",
                    "delete_file",
                    "rename_file",
                    "load_skill",
                    "read_skill_resource",
                    "unknown_tool",
                )
            ),
            *(
                author_facing_text.tool_arg_progress_text(lang, tool, 1800)
                for tool in (
                    "edit_file",
                    "batch_replace_files",
                    "write_chapter",
                    "create_file",
                    "update_project",
                    "unknown_tool",
                )
            ),
            run_support.wrap_up_self_check_skipped_text(lang, titles),
            run_support.wrap_up_self_check_skipped_text(lang, []),
            default_chat_session_title(lang),
            new_chat_session_title(lang),
        ]

    # Exact zh/en parity with api/agent.py deadline pause constants & Unicode ellipsis across non-zh stream labels
    from api import agent as agent_api

    assert author_facing_text.deadline_pause_reason("zh") == agent_api.DEADLINE_PAUSE_REASON
    assert author_facing_text.deadline_pause_reason("en") == agent_api.DEADLINE_PAUSE_REASON_EN
    for non_zh in ("zh-TW", "en", "id", "pt", "es", "ja", "ko", "vi"):
        for kind in ("assembling_context", "thinking"):
            label = author_facing_text.stream_status_text(non_zh, kind)
            assert "..." not in label, f"{non_zh}/{kind} still uses ASCII ellipsis: {label!r}"
            assert "…" in label

    # zh-TW invariants
    tw_bundle = "\n".join(
        _collect_all("zh-TW")
        + [
            await run_support.wrap_up_text("zh-TW", request_context=None),
            await run_support.collaboration_cap_text("zh-TW", 8, ["第1章"], request_context=None),
        ]
    )
    for forbidden in ("專案記憶", "您", "已歸檔", "上下文", "已截斷保存", "自查", "整章替換", "..."):
        assert forbidden not in tw_bundle, f"zh-TW leaked forbidden term {forbidden!r}"
    assert "AI 記憶" in tw_bundle and "「AI 記憶」面板" in tw_bundle
    assert (
        author_facing_text.compaction_status_text("zh-TW", "archived")
        == "已封存較早的參考內容以釋放空間，繼續生成…"
    )

    # ja invariants
    ja_bundle = "\n".join(
        _collect_all("ja")
        + [
            await run_support.wrap_up_text("ja", request_context=None),
            await run_support.collaboration_cap_text("ja", 8, ["第1章"], request_context=None),
        ]
    )
    for forbidden in ("プロジェクトメモリ", "AI アシスタント", "『Chapter 1』"):
        assert forbidden not in ja_bundle, f"ja leaked forbidden term {forbidden!r}"
    assert "AIメモリ" in ja_bundle
    assert "「Chapter 1」" in author_facing_text.format_localized_titles("ja", ["Chapter 1"])
    assert "このターン" in await run_support.collaboration_cap_text("ja", 8, [], request_context=None)

    # ko invariants: 100% warm 해요체, web-novel terminology, no mechanical particles
    ko_bundle = "\n".join(
        _collect_all("ko")
        + [
            await run_support.wrap_up_text("ko", request_context=None),
            await run_support.collaboration_cap_text("ko", 8, ["1화"], request_context=None),
            await run_support.collaboration_cap_text("ko", 8, [], request_context=None),
        ]
    )
    for forbidden in ("습니다", "합니다", "됩니다", "입니다", "개고", "《", "이(가)", "을(를)", "이 장", "챕터", "프로젝트 메모리", "원고 화"):
        assert forbidden not in ko_bundle, f"ko leaked forbidden term {forbidden!r}"
    assert "AI 메모리" in ko_bundle
    assert "‘Chapter 1’" in author_facing_text.format_localized_titles("ko", ["Chapter 1"])
    assert author_facing_text.this_chapter_fallback_label("ko") == "이 화"
    assert "회차" in author_facing_text.tool_preparing_text("ko", "write_chapter")
    assert "회차" in author_facing_text.tool_arg_progress_text("ko", "write_chapter", 1800)
    assert (
        author_facing_text.persisted_thinking_truncation_marker("ko")
        == "\n… (저장을 위해 추론 과정 일부가 생략되었어요)"
    )

    # en invariants
    assert author_facing_text.self_check_saved_fallback_text("en", [], mutated=True) == "Your draft has been saved."
    assert "Project memory fields" not in author_facing_text.memory_overflow_wrap_up_text(
        "en", [], has_prior_chat_text=False
    )
    assert "AI Memory" in author_facing_text.memory_overflow_wrap_up_text("en", [], has_prior_chat_text=False)
    assert author_facing_text.tool_preparing_text("en", "write_chapter") == "Preparing to write chapter…"
    assert author_facing_text.tool_preparing_text("en", "read_files") == "Reading files…"
    assert author_facing_text.tool_arg_progress_text("en", "unknown_tool", 1800) == "Preparing action (~1800 chars)…"

    # id invariants
    id_bundle = "\n".join(
        _collect_all("id")
        + [
            await run_support.wrap_up_text("id", request_context=None),
            await run_support.collaboration_cap_text("id", 8, ["Bab 1"], request_context=None),
            await run_support.collaboration_cap_text("id", 8, [], request_context=None),
        ]
    )
    for forbidden in (
        "berkas",
        "keterampilan",
        "suntingan",
        "Memadatkan",
        "memadatkan",
        "batas keluaran",
        "giliran",
        "Kolom memori proyek",
        "Menyimpan ",
    ):
        assert forbidden not in id_bundle, f"id leaked forbidden term {forbidden!r}"
    assert "Memori AI" in id_bundle
    assert "Meringkas percakapan…" in id_bundle
    assert "skill menulis" in author_facing_text.tool_preparing_text("id", "load_skill")

    # pt invariants
    pt_bundle = "\n".join(
        _collect_all("pt")
        + [
            await run_support.wrap_up_text("pt", request_context=None),
            await run_support.collaboration_cap_text("pt", 8, ["Cap 1"], request_context=None),
        ]
    )
    assert "Memória de IA" not in pt_bundle
    assert "Memória da IA" in pt_bundle
    assert '"Chapter 1" salvo' not in pt_bundle
    assert "Salvo " not in pt_bundle
    assert new_chat_session_title("pt") == "Nova conversa"

    # es invariants
    es_bundle = "\n".join(
        _collect_all("es")
        + [
            await run_support.wrap_up_text("es", request_context=None),
            await run_support.collaboration_cap_text("es", 8, ["Cap 1"], request_context=None),
        ]
    )
    assert "Memoria de IA" not in es_bundle
    assert "Memoria de la IA" in es_bundle
    assert '"Chapter 1" guardado' not in es_bundle
    assert "Se ha guardado" not in es_bundle
    assert "El texto se guardó." in author_facing_text.self_check_saved_fallback_text("es", [], mutated=True)

    # vi invariants
    vi_bundle = "\n".join(
        _collect_all("vi")
        + [
            await run_support.wrap_up_text("vi", request_context=None),
            await run_support.collaboration_cap_text("vi", 8, ["Chương 1"], request_context=None),
        ]
    )
    for forbidden in ("nén hội thoại", "bộ nhớ dự án", "tham số công cụ", "số lần chạy mỗi lượt"):
        assert forbidden not in vi_bundle, f"vi leaked forbidden term {forbidden!r}"
    assert "Đang cô đọng cuộc trò chuyện…" in vi_bundle
    assert "Bộ nhớ AI" in vi_bundle
    assert "Đang chuẩn bị thao tác (~1800 ký tự)…" in vi_bundle
    assert "số bước xử lý trong một lượt" in vi_bundle


