"""断线续跑：一轮生成由属主任务跑完，HTTP 响应只是它的订阅者。

``/agent/stream`` 的响应生成器（心跳、时限、停止、结算都在里面）原本由 Starlette 的响应
任务迭代：连接一断，迭代它的任务被取消，这一轮随之取消。``DetachableStream`` 把迭代挪进
自己的任务：订阅者在的时候逐帧转交（队列有界，读得慢照旧反压到生成端）；订阅者走了
（``detach``）就丢弃之后的帧，生成器照常跑到自己的终态——时限、作者停止、发布交接和计费
结算走的仍是同一个生成器里的同一批分支，不存在第二套结算。

不缓冲、不重放：回来的客户端按运行状态和落库的历史对账。

属主任务被取消（进程关机、发布交接期间断线）时关闭源生成器，源按既有的「断线」分支收尾。
源生成器的每一步都在属主任务里执行，它用 contextvars 绑定的请求上下文保持一致。
"""

from __future__ import annotations

import asyncio
import time
import traceback
from collections.abc import AsyncIterator, Callable
from typing import Any

from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

_END = object()

# 响应一直没开始读（请求在交给响应之前就没了）时，过这么久按订阅者已离开处理，
# 免得生成端永远卡在满了的队列上。
UNCLAIMED_DETACH_AFTER_S = 30.0


class _SourceFailed:
    __slots__ = ("exc",)

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc


class DetachableStream:
    """在自己的任务里迭代 ``source``；``frames()`` 是唯一的订阅者。"""

    def __init__(
        self,
        source: AsyncIterator[str],
        *,
        keep_running_on_detach: Callable[[], bool] = lambda: True,
        on_detach: Callable[[], None] | None = None,
        max_buffered: int = 32,
        unclaimed_detach_after_s: float = UNCLAIMED_DETACH_AFTER_S,
    ) -> None:
        self._source = source
        self._keep_running_on_detach = keep_running_on_detach
        self._on_detach = on_detach
        self._queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=max(1, max_buffered))
        self._unclaimed_detach_after_s = unclaimed_detach_after_s
        self._attached = True
        self._claimed = False
        self._finished = False
        self._run_started = False
        self._cancel_requested = False
        self._started_at: float | None = None
        self._detached_at: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._unclaimed_timer: asyncio.TimerHandle | None = None

    def start(self) -> asyncio.Task[None]:
        """启动属主任务（只调用一次）；它在调用方的 contextvars 快照里运行。"""
        if self._task is None:
            loop = asyncio.get_running_loop()
            self._started_at = time.monotonic()
            self._task = loop.create_task(self._run())
            self._unclaimed_timer = loop.call_later(
                max(0.0, self._unclaimed_detach_after_s), self._detach_if_unclaimed
            )
        return self._task

    @property
    def task(self) -> asyncio.Task[None] | None:
        return self._task

    @property
    def finished(self) -> bool:
        """源生成器已经跑完（含失败）。"""
        return self._finished

    @property
    def detached(self) -> bool:
        """订阅者在这一轮结束之前离开了，这一轮此后在没有连接的情况下运行。"""
        return self._detached_at is not None

    @property
    def detached_after_ms(self) -> int | None:
        if self._detached_at is None or self._started_at is None:
            return None
        return int((self._detached_at - self._started_at) * 1000)

    async def _offer(self, item: Any) -> None:
        if self._attached:
            # 订阅者读得慢时在这里等（与直接由响应迭代时的反压一致）；detach 会清空队列放行。
            await self._queue.put(item)

    async def _run(self) -> None:
        self._run_started = True
        outcome: Any = _END
        try:
            async for frame in self._source:
                await self._offer(frame)
        except asyncio.CancelledError as cancellation:
            # 取消可能落在队列的等待上而不是源生成器里：在同一个任务里关闭它，
            # 它的断线分支与 finally（结算、请求上下文复位）才会执行。
            close_source = getattr(self._source, "aclose", None)
            try:
                if close_source is not None:
                    await close_source()
            finally:
                self._finished = True
                raise cancellation
        except BaseException as exc:  # noqa: BLE001 - 原样转交给订阅者
            outcome = _SourceFailed(exc)
        self._finished = True
        if isinstance(outcome, _SourceFailed) and not self._attached:
            # 订阅者在的时候异常由响应抛给服务器记录；没人接了就在这里记，否则收尾里的失败
            # （结算、终态写回）不留任何痕迹。只记类型和调用栈位置，不记异常文本。
            log_with_context(
                logger,
                40,  # ERROR
                "Agent stream failed after its connection was gone",
                error_type=type(outcome.exc).__name__,
                stack=[
                    f"{frame.filename}:{frame.lineno}:{frame.name}"
                    for frame in traceback.extract_tb(outcome.exc.__traceback__)[-8:]
                ],
            )
        await self._offer(outcome)

    async def frames(self) -> AsyncIterator[str]:
        """订阅者：逐帧转交，直到源结束；源抛出的异常在这里原样抛出。"""
        self._claimed = True
        if self._unclaimed_timer is not None:
            self._unclaimed_timer.cancel()
            self._unclaimed_timer = None
        if not self._attached:
            # 已经按「订阅者离开」处理过（等了太久才开始读）：之后的帧都被丢弃，没有可读的。
            return
        try:
            while True:
                item = await self._queue.get()
                if item is _END:
                    return
                if isinstance(item, _SourceFailed):
                    raise item.exc
                yield item
        finally:
            self.detach()

    def _detach_if_unclaimed(self) -> None:
        self._unclaimed_timer = None
        if not self._claimed:
            self.detach()

    def detach(self) -> None:
        """订阅者离开（同步、幂等，可在 CancelledError / GeneratorExit 路径里调用）。

        这一轮还没结束时：``keep_running_on_detach`` 为真就继续跑完，否则取消属主任务
        （源按「断线」收尾）。已经结束的只是正常收场。
        """
        if not self._attached:
            return
        self._attached = False
        if self._unclaimed_timer is not None:
            self._unclaimed_timer.cancel()
            self._unclaimed_timer = None
        # 没人再读：清空队列，放行可能卡在满队列上的生成端。
        while not self._queue.empty():
            self._queue.get_nowait()
        if self._finished or self._task is None or self._task.done():
            return
        self._detached_at = time.monotonic()
        if not self._keep_running_on_detach():
            self.cancel()
            return
        if self._on_detach is not None:
            self._on_detach()

    def cancel(self) -> None:
        """取消属主任务（关机、发布交接期间断线）；源按「断线」收尾。只取消一次。

        第二次取消会落在第一次取消触发的收尾（结算、终态写回）上，把它打断。
        """
        if self._cancel_requested or self._task is None or self._task.done():
            return
        self._cancel_requested = True
        if self._run_started:
            self._task.cancel()
        else:
            # 属主任务还没跑第一步：此刻取消，源生成器根本不会启动，它的收尾也就不会执行。
            # 排到第一步之后再取消，取消就落在源生成器里。
            self._task.get_loop().call_soon(self._task.cancel)
