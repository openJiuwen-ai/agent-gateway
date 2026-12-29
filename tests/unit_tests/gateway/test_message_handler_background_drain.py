"""停机收尾必须有界：吞掉取消的后台任务不能把 shutdown 永久挂住。"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from agent_gateway.message_handler import message_handler as message_handler_module
from agent_gateway.message_handler.message_handler import MessageHandler
from tests._support.null_session_login_bindings import NullSessionLoginBindings


@pytest.fixture(autouse=True)
def _reset_message_handler_singleton():
    MessageHandler._instance = None
    yield
    MessageHandler._instance = None


def _handler() -> MessageHandler:
    return MessageHandler(
        SimpleNamespace(),
        session_login_bindings=NullSessionLoginBindings(),
    )


class _StubbornTask:
    """被取消后继续运行，直到测试显式放行，模拟不响应取消的外部回调。"""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancellations = 0

    async def __call__(self) -> None:
        self.started.set()
        while not self.release.is_set():
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancellations += 1


@pytest.mark.asyncio
async def test_drain_returns_when_a_task_ignores_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        message_handler_module, "_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS", 0.1
    )
    handler = _handler()
    stubborn = _StubbornTask()
    handler._track_background_task(asyncio.create_task(stubborn(), name="stubborn"))
    # 必须先让任务真正跑起来再触发收尾：_drain_background_tasks 在首个 await
    # 之前就同步 cancel，若此时 task 还没机会执行一步，cancel 只会置
    # _must_cancel，首帧直接抛 CancelledError，协程体一行都不跑——既测不到
    # "吞掉取消"，断言也会失真空转。
    await asyncio.wait_for(stubborn.started.wait(), timeout=1.0)

    # 修复前这里是无界 gather，会一直等下去；wait_for 让"挂住"表现为用例失败。
    await asyncio.wait_for(handler._drain_background_tasks(), timeout=2.0)

    assert stubborn.cancellations >= 1
    # 未结束的任务继续登记、保留强引用，下次停机再收尾。
    assert len(handler._fire_and_forget_tasks) == 1
    paranoid = next(iter(handler._fire_and_forget_tasks))
    assert not paranoid.done()
    stubborn.release.set()
    await asyncio.wait_for(
        asyncio.gather(*handler._fire_and_forget_tasks, return_exceptions=True), 1.0
    )


class _LateFailureTask:
    """吞掉取消后继续跑，直到测试放行再以异常结束：模拟停机时被留下的任务。"""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self) -> None:
        self.started.set()
        while not self.release.is_set():
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                continue
        raise RuntimeError("late boom")


@pytest.mark.asyncio
async def test_leftover_task_result_is_consumed_when_it_fails_late(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """被留下的任务事后失败，异常必须被取走并记日志，不能只剩 GC 的告警。"""
    monkeypatch.setattr(
        message_handler_module, "_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS", 0.05
    )
    warnings: list[str] = []
    warning_kwargs: list[dict[str, object]] = []

    class _Recorder:
        def warning(self, fmt: str, *args: object, **kwargs: object) -> None:
            warnings.append(fmt % args)
            warning_kwargs.append(dict(kwargs))

    monkeypatch.setattr(message_handler_module, "logger", _Recorder())

    handler = _handler()
    late = _LateFailureTask()
    task = handler._track_background_task(asyncio.create_task(late(), name="late"))
    await asyncio.wait_for(late.started.wait(), timeout=1.0)

    await asyncio.wait_for(handler._drain_background_tasks(), timeout=2.0)
    assert not task.done()
    assert len(handler._fire_and_forget_tasks) == 1

    late.release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1.0)

    assert any("停机时留下的后台任务以异常结束" in w for w in warnings), warnings
    assert any("late boom" in w for w in warnings), warnings
    # 评审意见：异常日志要把堆栈带出来，否则只剩一行 repr。
    assert any("exc_info" in kwargs for kwargs in warning_kwargs), warning_kwargs


@pytest.mark.asyncio
async def test_second_drain_in_same_stop_neither_waits_again_nor_duplicates_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一次 stop_forwarding 会 drain 两次：第二次不得再等一个超时窗口，也不得重复挂回调。"""
    monkeypatch.setattr(
        message_handler_module, "_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS", 0.2
    )
    warnings: list[str] = []

    class _Recorder:
        def warning(self, fmt: str, *args: object, **kwargs: object) -> None:
            warnings.append(fmt % args)

    monkeypatch.setattr(message_handler_module, "logger", _Recorder())

    handler = _handler()
    late = _LateFailureTask()
    task = handler._track_background_task(asyncio.create_task(late(), name="late"))
    await asyncio.wait_for(late.started.wait(), timeout=1.0)

    await asyncio.wait_for(handler._drain_background_tasks(), timeout=2.0)
    second_started = time.monotonic()
    await asyncio.wait_for(handler._drain_background_tasks(), timeout=0.15)
    assert time.monotonic() - second_started < 0.15

    late.release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1.0)

    assert sum("停机时留下的后台任务以异常结束" in w for w in warnings) == 1, warnings


@pytest.mark.asyncio
async def test_drain_cancels_cooperative_tasks_and_clears_registry() -> None:
    handler = _handler()
    started = asyncio.Event()

    async def _waiter() -> None:
        started.set()
        await asyncio.Event().wait()

    task = handler._track_background_task(asyncio.create_task(_waiter(), name="waiter"))
    await started.wait()

    await asyncio.wait_for(handler._drain_background_tasks(), timeout=2.0)

    assert task.cancelled()
    assert handler._fire_and_forget_tasks == set()
