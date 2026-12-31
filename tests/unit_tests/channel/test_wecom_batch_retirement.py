# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.message import EventType, Message

from agent_gateway.channel_manager.im_platforms import inbound_dispatch
from agent_gateway.channel_manager.im_platforms.wecom import wecom_connect as wecom
from agent_gateway.routing.interaction_context import PendingInteraction


def _frame(message_id, *, room="room", user="alice", text="hello", group=True):
    return {"body": {
        "chatid": room, "chattype": "group" if group else "single",
        "from": {"userid": user}, "msgid": message_id, "text": {"content": text},
    }}


@pytest.fixture
async def avatar(monkeypatch, tmp_path):
    expires = asyncio.Event()
    clock = SimpleNamespace(**vars(asyncio))

    async def sleep(delay):
        if delay == 15:
            await expires.wait()
        else:
            await asyncio.sleep(delay)

    clock.sleep = sleep
    monkeypatch.setattr(wecom, "asyncio", clock)
    monkeypatch.setattr(wecom, "WECOM_AVAILABLE", True)
    monkeypatch.setattr("agent_gateway.common.config.update_channel_in_config", Mock())
    config = wecom.WecomConfig(
        bot_id="test", secret="test", group_digital_avatar=True, my_user_id="owner",
        workspace_dir=str(tmp_path),
    )
    channel = wecom.WecomChannel(config, SimpleNamespace(route_user_message=AsyncMock()))
    channel._message_storage = Mock()
    starts = []

    async def start():
        connected = asyncio.Event()
        handlers = {}
        client = SimpleNamespace(
            connect=AsyncMock(side_effect=connected.set), disconnect=AsyncMock(),
            on=handlers.__setitem__, is_connected=True, reply_stream=AsyncMock(),
        )
        monkeypatch.setattr(wecom, "WSClient", Mock(return_value=client))
        starts.append(asyncio.create_task(channel.start()))
        await asyncio.wait_for(connected.wait(), timeout=2)
        return SimpleNamespace(client=client, text=handlers["message.text"], mixed=handlers["message.mixed"])

    try:
        yield channel, await start(), expires, start
    finally:
        for task in starts:
            task.cancel()
        await asyncio.gather(*starts, return_exceptions=True)
        await channel.stop()


async def test_windows_reset_and_isolate_senders_and_rooms_during_sdk_reconnect(avatar):
    channel, sdk, expires, _ = avatar
    received = []
    channel.on_message(received.append)
    await sdk.text(_frame("a", text="first"))
    old = channel._pending_message_batches["room", "alice"]["flush_task"]
    await sdk.text(_frame("b", text="second"))
    await sdk.text(_frame("c", user="bob"))
    await sdk.text(_frame("d", room="other"))
    sdk.client.is_connected = False
    tasks = [batch["flush_task"] for batch in channel._pending_message_batches.values()]
    expires.set()
    await asyncio.gather(old, return_exceptions=True)
    await asyncio.gather(*tasks)
    assert sorted(msg.id for msg in received) == ["b", "c", "d"]
    merged = next(msg for msg in received if msg.id == "b")
    assert merged.params["content"] == "first\nsecond"
    assert merged.metadata["merged_message_ids"] == ["a", "b"]
    assert merged.metadata["merged_count"] == 2
    assert not channel._pending_message_batches
    assert not channel._batch_delivery_pending
    channel.bus.route_user_message.assert_not_called()


@pytest.mark.parametrize(("avatar_enabled", "window", "text"), [
    (True, 15000, "/new_session"), (True, 0, "direct"), (False, 15000, "plain"),
])
async def test_immediate_text_still_uses_bus(avatar, avatar_enabled, window, text):
    channel, sdk, _, _ = avatar
    channel.config.group_digital_avatar = avatar_enabled
    channel.config.message_merge_window_ms = window
    channel.config.enable_streaming = False
    await sdk.text(_frame("direct", text=text))
    channel.bus.route_user_message.assert_awaited_once()
    assert channel.bus.route_user_message.await_args.args[0].params["content"] == text
    assert not channel._pending_message_batches


async def test_stale_handlers_and_suspended_placeholder_cannot_enter_new_window(avatar):
    channel, old, expires, start = avatar
    entered = asyncio.Event()
    release = asyncio.Event()

    async def placeholder(*args, **kwargs):
        entered.set()
        await release.wait()

    old.client.reply_stream.side_effect = placeholder
    suspended = asyncio.create_task(old.text(_frame("private", group=False)))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        await channel.stop()
        await old.text(_frame("after-stop"))
        await channel.stop()
        current = await start()
        await old.mixed(_frame("late-mixed"))
        await old.text(_frame("late-text"))
    finally:
        release.set()
        await suspended
    assert not channel._pending_streams
    assert not channel._pending_message_batches
    channel._message_storage.add_message_to_memory.assert_called_once()
    await current.text(_frame("late-text", text="new"))
    task = channel._pending_message_batches["room", "alice"]["flush_task"]
    expires.set()
    await task
    channel.bus.route_user_message.assert_awaited_once()
    assert channel.bus.route_user_message.await_args.args[0].metadata["merged_message_ids"] == ["late-text"]


@pytest.mark.parametrize(("stage", "resume", "outlast_stop"), [
    ("gateway.identity_resolve", False, False),
    ("gateway.admission_decide", True, False),
    ("gateway.admission_decide", False, True),
])
async def test_stop_revokes_batch_after_window_even_if_extension_suppresses_cancel(
    avatar, monkeypatch, stage, resume, outlast_stop,
):
    channel, sdk, expires, start = avatar
    started = asyncio.Event()
    release = asyncio.Event()
    cancelled = asyncio.Event()
    callback = Mock()
    if outlast_stop:
        monkeypatch.setattr(wecom, "_BATCH_DRAIN_TIMEOUT_SECONDS", 0)
    if resume:
        channel.on_message(callback)
        pending = SimpleNamespace(interaction_id="pending", origin_session_id="original")
        monkeypatch.setattr(PendingInteraction, "find_pending", Mock(return_value=pending))

    async def decide(event, value, native):
        if event == stage:
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                if outlast_stop:
                    await release.wait()
        return await native(value)

    monkeypatch.setattr(inbound_dispatch, "invoke_business", decide)
    await sdk.text(_frame("waiting", user="owner", group=not resume))
    task = channel._pending_message_batches["room", "owner"]["flush_task"]
    expires.set()
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        assert not channel._pending_message_batches
        await channel.stop()
        if outlast_stop:
            assert not task.done()
            await start()
        else:
            assert task.done()
    finally:
        release.set()
        await task
    callback.assert_not_called()
    channel.bus.route_user_message.assert_not_called()
    assert cancelled.is_set()
    assert not channel._batch_delivery_pending


async def test_batch_can_stop_its_own_channel_before_delivery(avatar, monkeypatch):
    channel, sdk, expires, _ = avatar

    async def decide(event, value, native):
        if event == "gateway.admission_decide":
            await channel.stop()
        return await native(value)

    monkeypatch.setattr(inbound_dispatch, "invoke_business", decide)
    await sdk.text(_frame("reentrant"))
    task = channel._pending_message_batches["room", "alice"]["flush_task"]
    expires.set()
    await asyncio.wait_for(task, timeout=0.5)
    assert not channel._running
    assert not channel._batch_delivery_pending
    channel.bus.route_user_message.assert_not_called()


async def test_stop_does_not_cancel_callback_after_handoff(avatar):
    channel, sdk, expires, _ = avatar
    started = asyncio.Event()
    release = asyncio.Event()
    received = []

    async def callback(msg):
        started.set()
        await release.wait()
        received.append(msg.id)

    channel.on_message(callback)
    await sdk.text(_frame("handed-off"))
    task = channel._pending_message_batches["room", "alice"]["flush_task"]
    expires.set()
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        await channel.stop()
    finally:
        release.set()
        await task
    assert received == ["handed-off"]


async def test_stop_keeps_handed_off_stream_until_client_disconnects(avatar):
    channel, sdk, expires, _ = avatar
    frame = _frame("private", group=False)
    await sdk.text(frame)
    task = channel._pending_message_batches["room", "alice"]["flush_task"]
    expires.set()
    await task
    message = channel.bus.route_user_message.await_args.args[0]
    stream_id = sdk.client.reply_stream.await_args.args[1]
    sdk.client.reply_stream.reset_mock()
    sdk.client.send_message = AsyncMock()
    disconnecting = asyncio.Event()
    release = asyncio.Event()

    async def disconnect():
        disconnecting.set()
        await release.wait()

    sdk.client.disconnect.side_effect = disconnect
    stopping = asyncio.create_task(channel.stop())
    try:
        await asyncio.wait_for(disconnecting.wait(), timeout=2)
        await channel.send(Message(
            id=message.id, type="event", channel_id="wecom", session_id=message.session_id,
            params={}, timestamp=0, ok=True,
            metadata=message.metadata, event_type=EventType.CHAT_FINAL, payload={"content": "answer"},
        ))
        sdk.client.reply_stream.assert_awaited_once_with(frame, stream_id, "answer", finish=True)
        sdk.client.send_message.assert_not_called()
    finally:
        release.set()
        await stopping
    assert not channel._pending_streams
    assert not channel._stream_completed_requests
