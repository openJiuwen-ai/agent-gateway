# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""BaseWsChannel writer 收尾：等子任务退出，但不吞掉本协程的取消信号.

历史实现用 ``except (asyncio.CancelledError, Exception): pass`` 包住 ``await writer``：
writer 自身的取消被吞掉是对的，但调用方（断连/关停路径）被取消时也会一起被吞掉，
导致取消不再向上传播，收尾流程继续执行。
"""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

pytest.importorskip("e2a")

from tests.unit_tests.routing._base_ws_channel_stub import Channel, FakeWs


def _install_writer(channel: Channel, ws_id: str, writer: asyncio.Task) -> None:
    channel._writers[ws_id] = writer
    channel._send_queues[ws_id] = asyncio.Queue(maxsize=4)


async def test_shutdown_all_writers_waits_for_cancelled_writer() -> None:
    """writer 被取消时正常收尾，不把子任务的取消抛给调用方。"""

    channel = Channel(None, None)
    writer = asyncio.create_task(asyncio.sleep(3600))
    _install_writer(channel, "ws-1", writer)

    await channel._shutdown_all_writers()

    assert writer.cancelled() or writer.done()
    assert "ws-1" not in channel._writers
    assert "ws-1" not in channel._send_queues


def test_shutdown_does_not_await_finished_writers_from_a_previous_loop() -> None:
    channel = Channel(None, None)
    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as previous:
        previous.run(channel.register_ws(FakeWs(), None))
    assert all(writer.done() for writer in channel._writers.values())

    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as current:
        current.run(channel.register_ws(FakeWs(), None))
        current.run(channel._shutdown_all_writers())

    assert not channel._writers
    assert not channel._send_queues


async def test_shutdown_all_writers_propagates_caller_cancellation() -> None:
    """writer 不响应取消时，调用方的取消必须继续向上传播。"""

    channel = Channel(None, None)
    release = asyncio.Event()
    cancelled = [asyncio.Event(), asyncio.Event()]

    async def _stubborn(cancel_seen: asyncio.Event) -> None:
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancel_seen.set()
            await release.wait()

    writers = [asyncio.create_task(_stubborn(event)) for event in cancelled]
    for index, writer in enumerate(writers):
        _install_writer(channel, f"ws-{index}", writer)
    pending = Mock()
    channel._track_request_trace(FakeWs(), pending)

    shutdown = asyncio.create_task(channel._shutdown_all_writers())
    try:
        for event in cancelled:
            await asyncio.wait_for(event.wait(), timeout=1)
        # 停机已在等待旧任务；此后注册的连接不属于这批清理。
        late = FakeWs()
        await channel.register_ws(late, None)
        late_id = late._jiuwen_ws_id
        late_trace = Mock()
        channel._track_request_trace(late, late_trace)
        shutdown.cancel()
        with pytest.raises(asyncio.CancelledError):
            await shutdown

        assert all(writer.done() for writer in writers)
        assert set(channel._writers) == set(channel._send_queues) == {late_id}
        assert not channel._writers[late_id].done()
        pending.finish.assert_called_once_with("incomplete", reason="channel_stopped")
        late_trace.finish.assert_not_called()
    finally:
        release.set()
        await asyncio.gather(shutdown, *writers, return_exceptions=True)
        await channel._shutdown_all_writers()
    assert not channel._writers
    assert not channel._send_queues


@pytest.mark.parametrize("cancel", ["caller", "writer", "shutdown"])
async def test_unregister_while_writer_is_sending(cancel: str) -> None:
    channel = Channel(None, None)
    sending = asyncio.Event()
    draining = asyncio.Event()

    class BlockedWs(FakeWs):
        async def send(self, data: str) -> None:
            sending.set()
            await asyncio.Future()

    ws = BlockedWs()
    await channel.register_ws(ws, None)
    ws_id = ws._jiuwen_ws_id
    writer = channel._writers[ws_id]
    channel._enqueue_send(ws, "last frame")
    await asyncio.wait_for(sending.wait(), timeout=1)

    async def unregister() -> None:
        draining.set()
        await channel.unregister_ws(ws)

    drain = asyncio.create_task(unregister())
    await asyncio.wait_for(draining.wait(), timeout=1)
    assert channel.ws_by_id(ws_id) is None
    assert not drain.done() and not writer.done()
    if cancel == "caller":
        drain.cancel()
        with pytest.raises(asyncio.CancelledError):
            await drain
    else:
        if cancel == "writer":
            writer.cancel()
        else:
            await channel._shutdown_all_writers()
        await drain

    assert writer.done()
    await channel.unregister_ws(ws)
    assert not channel._writers
    assert not channel._send_queues


async def test_drain_timeout_with_full_queue_cancels_writer(monkeypatch, caplog) -> None:
    from agent_gateway.routing import base_ws_channel

    monkeypatch.setattr(base_ws_channel, "_WRITER_DRAIN_SECONDS", 0)
    channel = Channel(None, None)
    writer = asyncio.create_task(asyncio.Event().wait())
    _install_writer(channel, "ws-1", writer)
    queue = channel._send_queues["ws-1"]
    for _ in range(queue.maxsize):
        queue.put_nowait("frame")

    await channel._drain_and_cleanup_writer(FakeWs(), "ws-1")

    assert writer.cancelled()
    assert "writer flush timed out" in caplog.text
    assert not channel._writers
    assert not channel._send_queues


async def test_drain_and_cleanup_writer_pops_state() -> None:
    """正常路径：flush 完成后清理 writer 与队列。"""

    channel = Channel(None, None)
    ws = FakeWs()
    drained = asyncio.Event()

    async def _writer_until_sentinel() -> None:
        # 队列哨兵（None）由 _drain_and_cleanup_writer 投递，不依赖固定延时
        await channel._send_queues["ws-1"].get()
        drained.set()

    writer = asyncio.create_task(_writer_until_sentinel())
    _install_writer(channel, "ws-1", writer)

    await channel._drain_and_cleanup_writer(ws, "ws-1")

    assert drained.is_set()
    assert "ws-1" not in channel._writers
    assert "ws-1" not in channel._send_queues

