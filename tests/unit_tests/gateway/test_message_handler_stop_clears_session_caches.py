"""停机时必须一并释放会话级缓存，否则单例复用会把请求指回旧会话。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from e2a.message import Message

from agent_gateway.message_handler.message_handler import MessageHandler
from tests._support.null_session_login_bindings import NullSessionLoginBindings


@pytest.fixture(autouse=True)
def _reset_message_handler_singleton():
    """``MessageHandler`` 是进程内单例，用例前后都要重置，避免跨模块污染。"""
    MessageHandler._instance = None
    yield
    MessageHandler._instance = None


def _handler() -> MessageHandler:
    return MessageHandler(
        SimpleNamespace(),
        session_login_bindings=NullSessionLoginBindings(),
    )


@pytest.mark.asyncio
async def test_stop_forwarding_clears_session_scoped_caches() -> None:
    """``_session_last_originator`` 与两张别名表要和 ``_session_last_user_query`` 一起清。"""
    handler = _handler()
    handler._session_last_user_query["sess-1"] = "hello"
    handler._session_last_originator["sess-1"] = ("feishu", "alice")
    handler._acp_session_aliases["ext-1"] = "int-1"
    handler._external_session_aliases[("acp", "sess-1")] = "ext-1"

    await handler.stop_forwarding()

    assert handler._session_last_user_query == {}
    assert handler._session_last_originator == {}
    assert handler._acp_session_aliases == {}
    assert handler._external_session_aliases == {}


@pytest.mark.asyncio
async def test_forwarding_restart_does_not_reuse_session_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = _handler()
    monkeypatch.setattr(handler, "_ensure_acp_agent_session", AsyncMock(side_effect=["acp-old", "acp-new"]))
    monkeypatch.setattr(handler, "_allocate_channel_session", AsyncMock(side_effect=["a2a-old", "a2a-new"]))

    async def resolve_a2a_context() -> str:
        msg = Message(id="msg", type="req", channel_id="a2a", session_id="ctx", params={}, timestamp=0.0, ok=True)
        await handler._resolve_external_channel_session(msg)
        return msg.session_id

    await handler.start_forwarding()
    try:
        assert await handler._resolve_acp_internal_session_id("ide") == ("acp-old", True)
        assert handler._resolve_acp_external_session_id("acp-old") == "ide"
        assert await resolve_a2a_context() == "a2a-old"

        await handler.stop_forwarding()
        await handler.start_forwarding()

        assert handler._resolve_acp_external_session_id("acp-old") == "acp-old"
        assert "a2a-old" not in handler._external_alias_by_internal
        assert await handler._resolve_acp_internal_session_id("ide") == ("acp-new", True)
        assert handler._resolve_acp_external_session_id("acp-new") == "ide"
        assert await resolve_a2a_context() == "a2a-new"
    finally:
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_stop_forwarding_clears_stream_tracking_twins() -> None:
    """``_scheduler_stream_ids``/``_stream_app_ids`` 与已清的十张表同属 ``_pop_stream_tracking``。

    停机时取消流式任务，正常路径的 pop 跑不到，这两张必须由停机兜底清掉。
    """
    handler = _handler()
    handler._scheduler_stream_ids.add("req-1")
    handler._stream_app_ids["req-1"] = "app-1"
    handler._stream_sessions["req-1"] = "sess-1"

    await handler.stop_forwarding()

    assert handler._scheduler_stream_ids == set()
    assert handler._stream_app_ids == {}
    assert handler._stream_sessions == {}


@pytest.mark.asyncio
async def test_stop_forwarding_clears_awaiting_host_completion() -> None:
    """在飞的 host 请求等不到完成事件，停机后条目只会永久残留。"""
    handler = _handler()
    handler._awaiting_host_completion["req-2"] = "sess-2"

    await handler.stop_forwarding()

    assert handler._awaiting_host_completion == {}


@pytest.mark.asyncio
async def test_stop_forwarding_cancels_and_waits_for_background_tasks() -> None:
    handler = _handler()
    started = asyncio.Event()

    async def background() -> None:
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(background())
    handler._fire_and_forget_tasks.add(task)
    try:
        await started.wait()
        await handler.stop_forwarding()

        assert task.cancelled()
        assert handler._fire_and_forget_tasks == set()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_stop_forwarding_drains_background_task_spawned_during_cleanup() -> None:
    handler = _handler()
    spawned: list[asyncio.Task] = []

    async def child() -> None:
        await asyncio.Event().wait()

    async def producer() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            spawned.append(handler.spawn_background_task(child(), name="cleanup-child"))

    producer_task = asyncio.create_task(producer())
    handler._non_stream_chat_tasks["req-1"] = producer_task
    await asyncio.sleep(0)

    await handler.stop_forwarding()

    assert len(spawned) == 1
    assert spawned[0].cancelled()
    assert handler._fire_and_forget_tasks == set()


@pytest.mark.asyncio
async def test_stop_forwarding_clears_deferred_session_cancel_messages() -> None:
    """被延迟的同会话消息要和取消索引一起清，否则单例重启后会把上一轮消息重放出去。"""
    handler = _handler()
    msg = Message(id="msg-1", type="req", channel_id="feishu", session_id="sess-1",
                  params={}, timestamp=0.0, ok=True)
    pending = asyncio.create_task(asyncio.Event().wait())
    handler._pending_session_cancels["sess-1"] = pending
    try:
        assert handler._defer_until_pending_session_cancel(msg, "sess-1") is True

        await handler.stop_forwarding()

        assert handler._session_cancel_deferred == {}
        # 重启后同一会话的第一条消息不得再被上一轮的延迟队列挡住。
        assert handler._defer_until_pending_session_cancel(msg, "sess-1") is False
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_stopped_handler_does_not_reschedule_cancelled_session_flush() -> None:
    """被取消的 flush 只在仍运行时才允许重排；停机后重排会重放没有 consumer 的消息。"""
    handler = _handler()
    handler._session_cancel_deferred["sess-1"] = [object()]
    handler._ensure_session_cancel_flush = MagicMock()

    async def cancel_flush(running: bool) -> None:
        """Cancel one flush that is parked on its session cancel, then let it settle."""
        handler._running = running
        pending = asyncio.create_task(asyncio.Event().wait())
        flush = asyncio.create_task(handler._flush_session_cancel_deferred("sess-1", pending))
        handler._session_cancel_waiters["sess-1"] = flush
        await asyncio.sleep(0)
        flush.cancel()
        with pytest.raises(asyncio.CancelledError):
            await flush
        # The waiter is popped only by the flush's own finally block, so an empty
        # table proves the cancelled flush really reached its cleanup path.
        assert handler._session_cancel_waiters == {}
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)

    # Positive control: while running, the same cancelled flush does reschedule.
    await cancel_flush(running=True)
    handler._ensure_session_cancel_flush.assert_called_once_with("sess-1", None)

    handler._ensure_session_cancel_flush.reset_mock()
    await cancel_flush(running=False)
    handler._ensure_session_cancel_flush.assert_not_called()
