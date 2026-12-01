"""on_llm_end 在执行本轮工具前标记"待写文件的正文已在本条回复里写完"。

回归：同一条回复里 "<file>上一集</file> + create_file(下一集)" 时，SDK 先执行
create_file(下一集)，StreamAdapter 却还没处理到 </file>、没落库清守卫，下一集
被空文件守卫误拒（"创建文件失败"），模型随后把已保存的正文原样重写进对话。
"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from openai.types.responses import ResponseOutputMessage, ResponseOutputText, ResponseReasoningItem
from openai.types.responses.response_reasoning_item import Summary

from agent.runtime.usage_metering import handle_post_call_file_state
from agent.tools.tool_context import AgentRequestContext


def _message(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(
        id="msg-1",
        type="message",
        role="assistant",
        status="completed",
        content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
    )


def _reasoning(text: str) -> ResponseReasoningItem:
    return ResponseReasoningItem(
        id="rs-1", type="reasoning", summary=[Summary(type="summary_text", text=text)]
    )


@pytest.fixture
def pending_ep1() -> AgentRequestContext:
    req_ctx = AgentRequestContext(session=None, user_id="u-1", project_id="p-1", session_id="s-1")
    req_ctx.set_pending_empty_file("ep1", "第1集")
    yield req_ctx
    req_ctx.clear()


def _next_create_allowed(req_ctx: AgentRequestContext) -> bool:
    ok, _blocking = req_ctx.try_reserve_pending_empty_file("probe", "第2集")
    if ok:
        req_ctx.release_pending_empty_file("probe")
    return ok


@pytest.mark.unit
@pytest.mark.asyncio
async def test_closed_file_block_marks_latest_pending_body(pending_ep1):
    handle_post_call_file_state(
        pending_ep1,
        [_reasoning("先写正文"), _message("好的。<file>\n正文\n</file>")],
    )

    assert _next_create_allowed(pending_ep1) is True
    # 条目仍在，等 adapter 落库后清除
    assert pending_ep1.get_pending_empty_file() == {"file_id": "ep1", "title": "第1集"}


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [
        pytest.param([_message("<file>\n正文写到一半")], id="unclosed"),
        pytest.param([_message("<file>\n  \n</file>")], id="empty-body"),
        pytest.param([_message("格式如下：\n```\n<file>示例</file>\n```\n")], id="fenced"),
        pytest.param([_message("正文用 `<file>` 开头、`</file>` 结尾。")], id="inline-code"),
        pytest.param([_reasoning("<file>正文</file>"), _message("马上写。")], id="reasoning-only"),
        pytest.param([], id="no-message"),
    ],
)
async def test_reply_without_real_closed_body_does_not_mark(pending_ep1, output):
    handle_post_call_file_state(pending_ep1, output)

    assert _next_create_allowed(pending_ep1) is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_no_pending_file_is_a_no_op():
    req_ctx = AgentRequestContext(session=None, user_id="u-1", project_id="p-1", session_id="s-1")
    try:
        with patch.object(req_ctx, "mark_latest_pending_body_streamed") as mark:
            handle_post_call_file_state(req_ctx, [_message("<file>正文</file>")])
        mark.assert_not_called()
    finally:
        req_ctx.clear()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_check_failure_is_swallowed_and_usage_still_metered(pending_ep1):
    from agent.runtime.runner import run_native_streaming_agent
    from agent.runtime.types import ResponseDone, TextDelta

    class _OneTurnClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, _turn_input):
            yield TextDelta(delta="<file>正文</file>")
            yield ResponseDone(
                output_items=[
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "<file>正文</file>"}],
                    }
                ],
                usage=SimpleNamespace(input_tokens=10, output_tokens=5, total_tokens=15),
            )

    with (
        patch("agent.runtime.usage_metering.schedule_llm_usage_record") as meter,
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="deepseek-flash")),
        patch(
            "agent.runtime.usage_metering._reply_has_closed_file_block",
            side_effect=RuntimeError("boom"),
        ),
    ):
        # Hook 3 抛出会让整个 run 失败：检查失败只能记日志，用量照常计量
        _ = [
            ev
            async for ev in run_native_streaming_agent(
                {"user_message": "写第1集", "messages": []},
                "writer",
                "x",
                request_context=pending_ep1,
                model_client=_OneTurnClient(),
            )
        ]

    meter.assert_called_once()
    assert _next_create_allowed(pending_ep1) is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_read_promotion_failure_still_advances_the_reply_counter(pending_ep1):
    """读快照提升失败不能连带跳过回复计数：否则下一次回复认不出待写正文，守卫就会失效。"""
    from agent.runtime.runner import run_native_streaming_agent
    from agent.runtime.types import ResponseDone

    class _EmptyTurnClient:
        served_model = "deepseek-flash"

        async def stream_turn(self, _turn_input):
            yield ResponseDone(output_items=[], usage=SimpleNamespace(input_tokens=1, output_tokens=0))

    assert pending_ep1.overdue_file_bodies() == []  # ep1 建在第 0 次回复，这还是建它的那一次
    with (
        patch.object(pending_ep1, "promote_pending_reads", side_effect=RuntimeError("boom")),
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="deepseek-flash")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record"),
    ):
        _ = [
            ev
            async for ev in run_native_streaming_agent(
                {"user_message": "写第1集", "messages": []},
                "writer",
                "x",
                request_context=pending_ep1,
                model_client=_EmptyTurnClient(),
            )
        ]

    assert [entry["id"] for entry in pending_ep1.overdue_file_bodies()] == ["ep1"]


# ---------------------------------------------------------------------------
# 真实 native runner + ChatCompletionsStreamAdapter：Hook 3 拿到转换后的 canonical output_items
# ---------------------------------------------------------------------------


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        async def gen():
            for chunk in self._chunks:
                yield chunk

        return gen()

    async def close(self):
        return None


class _FakeCompletions:
    def __init__(self, text: str):
        self._text = text

    async def create(self, **_kwargs):
        from openai.types.chat import ChatCompletionChunk
        from openai.types.chat.chat_completion_chunk import Choice, ChoiceDelta
        from openai.types.completion_usage import CompletionUsage

        common = {
            "id": "c1",
            "created": int(time.time()),
            "model": "deepseek-flash",
            "object": "chat.completion.chunk",
        }
        return _FakeStream(
            [
                ChatCompletionChunk(
                    choices=[Choice(index=0, delta=ChoiceDelta(content=self._text), finish_reason=None)],
                    **common,
                ),
                ChatCompletionChunk(
                    choices=[Choice(index=0, delta=ChoiceDelta(), finish_reason="stop")],
                    usage=CompletionUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                    **common,
                ),
            ]
        )


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "allowed"),
    [("第1集如下。\n<file>\n雨夜，她推开门。\n</file>", True), ("第1集如下。\n<file>\n雨夜，", False)],
)
async def test_real_sdk_run_marks_body_from_model_response(pending_ep1, text, allowed):
    from agent.core import llm_failover, llm_providers
    from agent.runtime.failover_client import FailoverStreamClient
    from agent.runtime.runner import run_native_streaming_agent

    provider = llm_providers.ModelProvider(
        slot="primary",
        kind=llm_providers.DEEPSEEK,
        api_key="synthetic",
        base_url="http://fake",
        model="deepseek-flash",
        reasoning_effort=None,
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions(text)), base_url="http://fake")
    model_client = FailoverStreamClient("s-1", client_factory=lambda _p: client)

    with (
        patch.object(llm_failover, "aordered_providers", AsyncMock(return_value=[provider])),
        patch.object(llm_failover, "arecord_success", AsyncMock(return_value=None)),
        patch("agent.runtime.runner._preferred_model_name", AsyncMock(return_value="deepseek-flash")),
        patch("agent.runtime.usage_metering.schedule_llm_usage_record") as meter,
    ):
        _ = [
            ev
            async for ev in run_native_streaming_agent(
                {"user_message": "写第1集", "messages": []},
                "writer",
                "x",
                request_context=pending_ep1,
                model_client=model_client,
            )
        ]

    meter.assert_called_once()
    assert _next_create_allowed(pending_ep1) is allowed
