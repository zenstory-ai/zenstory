"""DetachableStream：属主任务迭代源生成器，订阅者离开后这一轮照常跑完。"""

import asyncio
import contextvars
from unittest.mock import patch

import pytest

from agent.core.detachable_stream import DetachableStream

_marker: contextvars.ContextVar[str] = contextvars.ContextVar("detachable_stream_marker", default="unset")


async def _drain(relay: DetachableStream) -> list[str]:
    return [frame async for frame in relay.frames()]


@pytest.mark.asyncio
async def test_frames_reach_the_subscriber_in_order_and_the_stream_ends():
    async def source():
        for index in range(5):
            yield f"frame-{index}"

    relay = DetachableStream(source())
    relay.start()

    assert await _drain(relay) == [f"frame-{index}" for index in range(5)]
    await relay.task
    assert relay.finished is True
    # 正常结束后订阅者离开不是「脱离」。
    assert relay.detached is False
    assert relay.detached_after_ms is None


@pytest.mark.asyncio
async def test_source_failure_is_raised_to_the_subscriber_after_its_frames():
    async def source():
        yield "terminal-error-frame"
        raise RuntimeError("escaped the workflow")

    relay = DetachableStream(source())
    relay.start()
    iterator = relay.frames()

    assert await iterator.__anext__() == "terminal-error-frame"
    with pytest.raises(RuntimeError, match="escaped the workflow"):
        await iterator.__anext__()
    assert relay.finished is True
    assert relay.detached is False


@pytest.mark.asyncio
async def test_detached_source_runs_to_its_own_end_and_later_frames_are_dropped():
    produced: list[int] = []
    release = asyncio.Event()
    finalized = asyncio.Event()
    detach_calls: list[str] = []

    async def source():
        try:
            yield "first"
            await release.wait()
            for index in range(200):  # 远多于队列容量：没人读也不能卡住
                produced.append(index)
                yield f"later-{index}"
        finally:
            finalized.set()

    relay = DetachableStream(source(), on_detach=lambda: detach_calls.append("detached"), max_buffered=4)
    relay.start()
    iterator = relay.frames()
    assert await iterator.__anext__() == "first"

    await iterator.aclose()  # 断线：订阅者离开
    assert relay.detached is True
    assert relay.detached_after_ms is not None
    assert detach_calls == ["detached"]
    assert not relay.task.done()

    release.set()
    await asyncio.wait_for(relay.task, timeout=2)
    assert produced == list(range(200))
    assert finalized.is_set()
    assert relay.finished is True
    # 重复 detach 不重复通知。
    relay.detach()
    assert detach_calls == ["detached"]


@pytest.mark.asyncio
async def test_slow_subscriber_holds_the_source_back_until_it_detaches():
    produced: list[int] = []

    async def source():
        for index in range(50):
            produced.append(index)
            yield f"frame-{index}"

    relay = DetachableStream(source(), max_buffered=3)
    relay.start()
    iterator = relay.frames()
    assert await iterator.__anext__() == "frame-0"
    for _ in range(20):
        await asyncio.sleep(0)
    # 订阅者不读：队列满了之后生成端停在转交上（与响应直接迭代时的反压一致）。
    assert len(produced) < 10
    assert not relay.task.done()

    await iterator.aclose()
    await asyncio.wait_for(relay.task, timeout=2)
    assert produced == list(range(50))


@pytest.mark.asyncio
async def test_detach_that_must_not_continue_closes_the_source_like_a_disconnect():
    seen: list[str] = []

    async def source():
        try:
            yield "first"
            await asyncio.sleep(30)
            yield "never"
        except (asyncio.CancelledError, GeneratorExit):
            seen.append("disconnect-branch")
            raise
        finally:
            seen.append("finally")

    detach_calls: list[str] = []
    relay = DetachableStream(
        source(),
        keep_running_on_detach=lambda: False,
        on_detach=lambda: detach_calls.append("detached"),
    )
    relay.start()
    iterator = relay.frames()
    assert await iterator.__anext__() == "first"
    await iterator.aclose()

    with pytest.raises(asyncio.CancelledError):
        await relay.task
    assert seen == ["disconnect-branch", "finally"]
    # 没有继续跑：不通知「续跑」。
    assert detach_calls == []


@pytest.mark.asyncio
async def test_cancel_while_waiting_on_a_full_queue_still_finalizes_the_source():
    seen: list[str] = []

    async def source():
        try:
            for index in range(50):
                yield f"frame-{index}"
        except GeneratorExit:
            seen.append("generator-exit")
            raise
        finally:
            await asyncio.sleep(0)  # 收尾里的 await 也要能跑完
            seen.append("finally")

    relay = DetachableStream(source(), max_buffered=2)
    relay.start()
    iterator = relay.frames()
    assert await iterator.__anext__() == "frame-0"
    for _ in range(10):
        await asyncio.sleep(0)

    relay.cancel()  # 关机：属主任务此刻停在满队列上，源生成器停在 yield
    with pytest.raises(asyncio.CancelledError):
        await relay.task
    assert seen == ["generator-exit", "finally"]
    assert relay.finished is True


@pytest.mark.asyncio
async def test_response_that_never_starts_reading_is_treated_as_a_departed_subscriber():
    produced: list[int] = []

    async def source():
        for index in range(40):
            produced.append(index)
            yield f"frame-{index}"

    relay = DetachableStream(source(), max_buffered=2, unclaimed_detach_after_s=0.05)
    relay.start()

    await asyncio.wait_for(relay.task, timeout=2)
    assert produced == list(range(40))
    assert relay.detached is True


@pytest.mark.asyncio
async def test_every_step_of_the_source_runs_in_the_owner_task_context():
    observed: list[str] = []
    release = asyncio.Event()

    async def source():
        token = _marker.set("bound-by-source")
        try:
            yield "first"
            await release.wait()
            observed.append(_marker.get())
            yield "second"
        finally:
            observed.append(_marker.get())
            _marker.reset(token)  # 跨任务会抛 ValueError

    relay = DetachableStream(source())
    relay.start()
    iterator = relay.frames()
    assert await iterator.__anext__() == "first"
    # 订阅者所在的任务看不到源绑定的上下文。
    assert _marker.get() == "unset"
    await iterator.aclose()
    release.set()
    await asyncio.wait_for(relay.task, timeout=2)

    assert observed == ["bound-by-source", "bound-by-source"]


@pytest.mark.asyncio
async def test_failure_after_the_subscriber_left_is_logged_not_lost():
    release = asyncio.Event()

    async def source():
        yield "first"
        await release.wait()
        raise RuntimeError("settlement text that must not be logged")

    relay = DetachableStream(source())
    relay.start()
    iterator = relay.frames()
    assert await iterator.__anext__() == "first"
    await iterator.aclose()

    with patch("agent.core.detachable_stream.log_with_context") as log_spy:
        release.set()
        await asyncio.wait_for(relay.task, timeout=2)

    [call] = log_spy.call_args_list
    assert call.args[2] == "Agent stream failed after its connection was gone"
    assert call.kwargs["error_type"] == "RuntimeError"
    assert call.kwargs["stack"]
    assert "settlement text" not in repr(call)


@pytest.mark.asyncio
async def test_second_cancel_does_not_interrupt_the_cleanup_of_the_first():
    seen: list[str] = []
    cleanup_started = asyncio.Event()
    finish_cleanup = asyncio.Event()

    async def source():
        try:
            yield "first"
            await asyncio.sleep(30)
        finally:
            seen.append("cleanup-start")
            cleanup_started.set()
            await finish_cleanup.wait()  # 结算、终态写回
            seen.append("cleanup-done")

    relay = DetachableStream(source(), keep_running_on_detach=lambda: False)
    relay.start()
    iterator = relay.frames()
    assert await iterator.__anext__() == "first"
    await iterator.aclose()  # 发布交接期间断线：取消属主任务
    await asyncio.wait_for(cleanup_started.wait(), timeout=2)

    relay.cancel()  # 关机等待到点后的再次取消
    await asyncio.sleep(0)
    finish_cleanup.set()
    with pytest.raises(asyncio.CancelledError):
        await relay.task
    assert seen == ["cleanup-start", "cleanup-done"]


@pytest.mark.asyncio
async def test_cancel_before_the_owner_task_ran_still_lets_the_source_finalize():
    seen: list[str] = []

    async def source():
        try:
            seen.append("started")
            await asyncio.sleep(30)
            yield "never"
        except asyncio.CancelledError:
            seen.append("disconnect-branch")
            raise
        finally:
            seen.append("finally")

    relay = DetachableStream(source(), keep_running_on_detach=lambda: False)
    relay.start()
    relay.detach()  # 属主任务还没执行过一步

    with pytest.raises(asyncio.CancelledError):
        await relay.task
    assert seen == ["started", "disconnect-branch", "finally"]


@pytest.mark.asyncio
async def test_subscriber_arriving_after_the_unclaimed_detach_ends_at_once():
    async def source():
        for index in range(40):
            yield f"frame-{index}"

    relay = DetachableStream(source(), max_buffered=2, unclaimed_detach_after_s=0.01)
    relay.start()
    await asyncio.wait_for(relay.task, timeout=2)
    assert relay.detached is True

    assert await asyncio.wait_for(_drain(relay), timeout=1) == []
