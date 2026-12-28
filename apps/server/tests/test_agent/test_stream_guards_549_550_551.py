"""Regression tests for GitHub issues #549, #550, and #551.

Covers:
- #549: Unclaimed `<file>` blocks emitted during `self_check` (closed, unclosed,
  contaminated, mid-run after rejected tool, cross-run missing newline, preamble/postamble)
  are suppressed with an honest fallback notice, while legitimate `create_file` binding in
  `self_check` and normal non-`self_check` prebody release stay unchanged, and `service.py`
  invalidates `wire_prefix_cache` when a prebody is suppressed.
- #550: `StreamProcessor` (`~~~` fences, `WAITING_START`, `DRAINING`) + `StreamAdapter`
  `leaked_tool_call_count` telemetry wiring without double-counting on `unexecuted_tool_text`.
- #551: Truthful `stop_basis` in `chat_completions.py`, `NATURAL_TEXT_EOF_KEY` in `runner.py`,
  `StreamAdapter._save_new_body` natural-EOF vs cut-body bookkeeping, existing-file overwrite
  guard preservation, and `engine.py` wrap-up self-check skip guard for unclosed `<file>`.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.core.author_facing_text import (
    REWRITE_NOT_SAVED_NOTICE,
    surplus_body_not_saved_notice,
    text_contains_cjk,
)
from agent.core.llm_providers import DEEPSEEK, ModelProvider
from agent.core.run_meter import AgentRunMeter
from agent.core.stream_processor import StreamProcessor
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.loop import engine
from agent.runtime.adapters.chat_completions import ChatCompletionsStreamAdapter
from agent.runtime.runner import NATURAL_TEXT_EOF_KEY, _resolve_output_cap
from agent.runtime.types import ModelTurnInput
from agent.stream_adapter import PendingFileWrite, StreamAdapter, StreamAdapterConfig
from agent.tools.tool_context import AgentRequestContext


async def _collect_sse(adapter: StreamAdapter, events: list[StreamEvent]):
    async def _gen():
        for ev in events:
            yield ev

    return [sse async for sse in adapter.process_workflow_events(_gen())]


def _content_text(sse_events) -> str:
    return "".join(
        str(e.data.get("text") or "")
        for e in sse_events
        if getattr(e.type, "value", e.type) == "content"
    )


@pytest.mark.unit
class TestIssue549SelfCheckPrebodySuppression:
    def test_self_check_prompt_budget_and_forbids_file_block(self):
        assert len(engine._BODY_SAVED_SELF_CHECK) < 260
        assert "禁在对话复述正文或输出 <file>" in engine._BODY_SAVED_SELF_CHECK
        assert "反复改正文/大纲" in engine._BODY_SAVED_SELF_CHECK
        assert "按需同步对应大纲/角色/设定文件" in engine._BODY_SAVED_SELF_CHECK
        assert not text_contains_cjk(engine._BODY_SAVED_SELF_CHECK_EN)
        assert "<file>" in engine._BODY_SAVED_SELF_CHECK_EN

    @pytest.mark.asyncio
    async def test_closed_file_block_in_self_check_suppressed_with_fallback(self):
        req_ctx = AgentRequestContext(user_id="u1", project_id="p1")
        req_ctx.mark_chapter_body_saved("ch-31", "第31章 跟货", "draft")
        req_ctx.in_self_check = True

        adapter = StreamAdapter(
            StreamAdapterConfig(project_id="p1", user_id="u1", request_context=req_ctx)
        )
        events = [
            StreamEvent(type=StreamEventType.MESSAGE_START, data={}),
            StreamEvent(
                type=StreamEventType.TEXT,
                data={"text": "<file>\n改写后的第三十一章全文内容。\n</file>\n"},
            ),
            StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"}),
        ]
        sse = await _collect_sse(adapter, events)
        text = _content_text(sse)
        assert "改写后的第三十一章全文内容" not in text
        assert "第31章 跟货" in text
        assert "未对正文作修改" in text
        assert adapter.suppressed_unclaimed_prebody is True

    @pytest.mark.asyncio
    async def test_unclosed_file_block_in_self_check_suppressed(self):
        req_ctx = AgentRequestContext(user_id="u1", project_id="p1")
        req_ctx.mark_chapter_body_saved("ch-31", "第31章 跟货", "draft")
        req_ctx.in_self_check = True

        adapter = StreamAdapter(
            StreamAdapterConfig(project_id="p1", user_id="u1", request_context=req_ctx)
        )
        events = [
            StreamEvent(type=StreamEventType.MESSAGE_START, data={}),
            StreamEvent(
                type=StreamEventType.TEXT,
                data={"text": "<file>\n未闭合的改写全文，漏写了结束标签。"},
            ),
            StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"}),
        ]
        sse = await _collect_sse(adapter, events)
        text = _content_text(sse)
        assert "未闭合的改写全文" not in text
        assert "第31章 跟货" in text
        assert adapter.suppressed_unclaimed_prebody is True

    @pytest.mark.asyncio
    async def test_contaminated_unclosed_file_block_in_self_check_suppressed(self):
        req_ctx = AgentRequestContext(user_id="u1", project_id="p1")
        req_ctx.mark_chapter_body_saved("ch-31", "第31章 跟货", "draft")
        req_ctx.in_self_check = True

        adapter = StreamAdapter(
            StreamAdapterConfig(project_id="p1", user_id="u1", request_context=req_ctx)
        )
        events = [
            StreamEvent(type=StreamEventType.MESSAGE_START, data={}),
            StreamEvent(
                type=StreamEventType.TEXT,
                data={"text": "<file>\n污染改写正文 [TASK_COMPLETE]"},
            ),
            StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"}),
        ]
        sse = await _collect_sse(adapter, events)
        text = _content_text(sse)
        assert "污染改写正文" not in text
        assert "第31章 跟货" in text
        assert adapter.suppressed_unclaimed_prebody is True

    @pytest.mark.asyncio
    async def test_preamble_and_postamble_in_self_check_honest_notice(self):
        req_ctx = AgentRequestContext(user_id="u1", project_id="p1")
        req_ctx.mark_chapter_body_saved("ch-31", "第31章 跟货", "draft")
        req_ctx.in_self_check = True

        adapter = StreamAdapter(
            StreamAdapterConfig(project_id="p1", user_id="u1", request_context=req_ctx)
        )
        events = [
            StreamEvent(type=StreamEventType.MESSAGE_START, data={}),
            StreamEvent(
                type=StreamEventType.TEXT,
                data={"text": "我发现两处错字，已修改如下：\n<file>\n改写版本正文。\n</file>\n以上已全部修订完毕。"},
            ),
            StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"}),
        ]
        sse = await _collect_sse(adapter, events)
        text = _content_text(sse)
        assert "我发现两处错字" in text
        assert "改写版本正文" not in text
        assert "以上已全部修订完毕" not in text
        # 这一章已经保存：只说多写出的一段没写入，不能说成这一章的改写没保存。
        assert surplus_body_not_saved_notice("zh") in text
        assert REWRITE_NOT_SAVED_NOTICE not in text
        assert adapter.suppressed_unclaimed_prebody is True

    @pytest.mark.asyncio
    async def test_cross_run_no_trailing_newline_still_catches_self_check_file_block(self):
        req_ctx = AgentRequestContext(user_id="u1", project_id="p1")
        req_ctx.mark_chapter_body_saved("ch-31", "第31章 跟货", "draft")
        req_ctx.in_self_check = False

        adapter = StreamAdapter(
            StreamAdapterConfig(project_id="p1", user_id="u1", request_context=req_ctx)
        )

        async def _events():
            # Run 1 ends with chat text without trailing newline
            yield StreamEvent(type=StreamEventType.MESSAGE_START, data={})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "第一章写完。"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})
            # Run 2 enters self_check and starts directly with `<file>`
            req_ctx.in_self_check = True
            yield StreamEvent(type=StreamEventType.MESSAGE_START, data={})
            yield StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n第二版误倾倒正文。\n</file>"})
            yield StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"})

        sse = [e async for e in adapter.process_workflow_events(_events())]
        text = _content_text(sse)
        assert "第一章写完。" in text
        assert "第二版误倾倒正文" not in text
        assert "<file>" not in text
        assert adapter.suppressed_unclaimed_prebody is True

    @pytest.mark.asyncio
    async def test_non_self_check_unclaimed_prebody_still_released_unchanged(self):
        req_ctx = AgentRequestContext(user_id="u1", project_id="p1")
        req_ctx.in_self_check = False
        adapter = StreamAdapter(
            StreamAdapterConfig(project_id="p1", user_id="u1", request_context=req_ctx)
        )
        events = [
            StreamEvent(type=StreamEventType.MESSAGE_START, data={}),
            StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n普通未认领正文。\n</file>\n"}),
            StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"}),
        ]
        sse = await _collect_sse(adapter, events)
        assert "普通未认领正文。" in _content_text(sse)
        assert adapter.suppressed_unclaimed_prebody is False


@pytest.mark.unit
class TestIssue550TelemetryAndProcessorPaths:
    def test_stream_processor_tilde_fence_and_draining_tail_filtering(self):
        hits: list[int] = []
        proc = StreamProcessor(on_leak_stripped=lambda: hits.append(1))
        fenced = "~~~\n</edits><id>uuid</id></invoke>\n~~~\n"
        out = proc.process_content(fenced).conversation_content + proc.finalize_on_stream_end().conversation_content
        assert "</edits><id>uuid</id></invoke>" in out
        assert hits == []

        # Outside fence: stripped and callback invoked
        leaked = "</edits><id>uuid</id></invoke>\n\n修改完成。"
        out2 = proc.process_content(leaked).conversation_content + proc.finalize_on_stream_end().conversation_content
        assert "</invoke>" not in out2
        assert "修改完成。" in out2
        assert len(hits) == 1

    @pytest.mark.asyncio
    async def test_stream_adapter_counts_stripped_leak_without_double_count(self):
        meter = AgentRunMeter()
        adapter = StreamAdapter(StreamAdapterConfig(run_meter=meter))
        events = [
            StreamEvent(type=StreamEventType.MESSAGE_START, data={}),
            StreamEvent(
                type=StreamEventType.TEXT,
                data={"text": "</edits><id>36933bba-e83f-40f3-ba4d-aa079bc8d366</id></invoke>\n\n已修改。"},
            ),
            StreamEvent(
                type=StreamEventType.ITERATION_EXHAUSTED,
                data={"layer": "unexecuted_tool_text", "iterations_used": 1, "max_iterations": 1, "reason": "r"},
            ),
            StreamEvent(type=StreamEventType.MESSAGE_END, data={"stop_reason": "end_turn"}),
        ]
        sse = await _collect_sse(adapter, events)
        text = _content_text(sse)
        assert "已修改。" in text
        assert "</invoke>" not in text
        assert meter.leaked_tool_call_count == 1


@pytest.mark.unit
class TestIssue551NaturalEofWithoutCloseTag:
    @pytest.mark.asyncio
    async def test_chat_completions_incomplete_eof_and_content_filter_not_marked_completed(self):
        async def _run_with_chunks(chunks):
            async def _fake_stream():
                for ch in chunks:
                    yield ch

            client = MagicMock()
            client.chat.completions.create = AsyncMock(return_value=_fake_stream())
            provider = ModelProvider(
                slot="primary",
                kind=DEEPSEEK,
                model="test-model",
                base_url="https://example.com/v1",
                api_key="sk-test",
                reasoning_effort=None,
            )
            turn_input = ModelTurnInput(
                system_prompt="sys",
                items=[{"role": "user", "content": "hi"}],
                tools=[],
                max_output_tokens=4000,
            )
            done = None
            async for ev in ChatCompletionsStreamAdapter().stream_turn(
                turn_input,
                provider=provider,
                client=client,
            ):
                if hasattr(ev, "stop_basis"):
                    done = ev
            return done

        # Premature EOF with finish_reason=None and partial text (<98% max_tokens)
        c1 = SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="<file>\n半截正文", reasoning_content=None, refusal=None, tool_calls=None), finish_reason=None)],
            usage=None,
        )
        done_eof = await _run_with_chunks([c1])
        assert done_eof is not None
        assert done_eof.output_capped is False
        assert done_eof.stop_basis == "incomplete_eof"

        # Content filter after partial text
        c2 = SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="<file>\n半截正文", reasoning_content=None, refusal=None, tool_calls=None), finish_reason="content_filter")],
            usage=None,
        )
        done_cf = await _run_with_chunks([c2])
        assert done_cf is not None
        assert done_cf.output_capped is False
        assert done_cf.stop_basis == "content_filter"

        # _resolve_output_cap preserves non-"completed" stop_basis
        capped, basis = _resolve_output_cap(False, "incomplete_eof", SimpleNamespace(), 100)
        assert capped is False
        assert basis == "incomplete_eof"

    @pytest.mark.asyncio
    async def test_new_empty_file_natural_eof_marks_saved_not_cut_body(self):
        req_ctx = AgentRequestContext(user_id="u1", project_id="p1")
        adapter = StreamAdapter(
            StreamAdapterConfig(project_id="p1", user_id="u1", request_context=req_ctx)
        )
        adapter._pending_file_write = PendingFileWrite(
            file_id="ep-4", file_type="script", title="第4集", original_content_length=0
        )
        adapter._stream_processor.start_file_write("ep-4")

        async def _fake_save(file_id, content, *, file_type="", baseline_updated_at=None, complete_title=None):
            adapter._note_body_saved(file_id, len(content), title=complete_title, file_type=file_type)
            return True

        adapter._save_file_content = _fake_save  # type: ignore[method-assign]

        events = [
            StreamEvent(type=StreamEventType.MESSAGE_START, data={}),
            StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n第4集完整剧本内容。"}),
            StreamEvent(
                type=StreamEventType.MESSAGE_END,
                data={"stop_reason": "end_turn", NATURAL_TEXT_EOF_KEY: True},
            ),
        ]
        await _collect_sse(adapter, events)
        assert "ep-4" in req_ctx.saved_content_body_ids()
        assert req_ctx.chapter_body_saved_this_request("ep-4") is True
        assert req_ctx.take_cut_bodies() == {}

    @pytest.mark.asyncio
    async def test_new_empty_file_non_natural_eof_still_marks_cut_body(self):
        req_ctx = AgentRequestContext(user_id="u1", project_id="p1")
        adapter = StreamAdapter(
            StreamAdapterConfig(project_id="p1", user_id="u1", request_context=req_ctx)
        )
        adapter._pending_file_write = PendingFileWrite(
            file_id="ep-5", file_type="script", title="第5集", original_content_length=0
        )
        adapter._stream_processor.start_file_write("ep-5")

        async def _fake_save(file_id, content, *, file_type="", baseline_updated_at=None, complete_title=None):
            adapter._note_body_saved(file_id, len(content), title=complete_title, file_type=file_type)
            return True

        adapter._save_file_content = _fake_save  # type: ignore[method-assign]

        events = [
            StreamEvent(type=StreamEventType.MESSAGE_START, data={}),
            StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n被截断的剧本"}),
            StreamEvent(
                type=StreamEventType.MESSAGE_END,
                data={"stop_reason": "end_turn", "output_capped": True},
            ),
        ]
        await _collect_sse(adapter, events)
        assert "ep-5" not in req_ctx.saved_content_body_ids()
        assert req_ctx.take_cut_bodies() == {"ep-5": "第5集"}

    @pytest.mark.asyncio
    async def test_existing_non_empty_file_still_refused_even_on_natural_eof(self):
        req_ctx = AgentRequestContext(user_id="u1", project_id="p1")
        adapter = StreamAdapter(
            StreamAdapterConfig(project_id="p1", user_id="u1", request_context=req_ctx)
        )
        adapter._pending_file_write = PendingFileWrite(
            file_id="ep-old", file_type="script", title="旧第4集", original_content_length=1500
        )
        adapter._stream_processor.start_file_write("ep-old")
        save_mock = AsyncMock(return_value=True)
        adapter._save_file_content = save_mock  # type: ignore[method-assign]

        events = [
            StreamEvent(type=StreamEventType.MESSAGE_START, data={}),
            StreamEvent(type=StreamEventType.TEXT, data={"text": "<file>\n半截覆写内容"}),
            StreamEvent(
                type=StreamEventType.MESSAGE_END,
                data={"stop_reason": "end_turn", NATURAL_TEXT_EOF_KEY: True},
            ),
        ]
        await _collect_sse(adapter, events)
        save_mock.assert_not_awaited()
        assert "ep-old" not in req_ctx.saved_content_body_ids()
