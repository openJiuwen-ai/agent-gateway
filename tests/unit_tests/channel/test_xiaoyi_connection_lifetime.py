# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Connection ownership across Xiaoyi initialization, disconnect and restart."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest
import websockets

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.xiaoyi import xiaoyi_connect as xiaoyi

_KEY = "ws_url1"
_URL = "wss://primary.example.invalid/"
_INIT = {"msgType": "clawd_bot_init", "agentId": "bot"}
_HEARTBEAT = {"msgType": "heartbeat", "agentId": "bot"}
_RESPONSE = {"msgType": "agent_response"}


class _Socket:
    def __init__(self):
        self.frames = []
        self.open = AsyncMock()
        self.write = AsyncMock()
        self.close = AsyncMock()
        self.read = AsyncMock(side_effect=asyncio.Event().wait)
        self.initializing = asyncio.Event()
        self.beating = asyncio.Event()
        self.exited = asyncio.Event()

    async def send(self, data):
        frame = json.loads(data)
        self.frames.append(frame)
        if frame == _INIT:
            self.initializing.set()
        if frame == _HEARTBEAT:
            self.beating.set()
        await self.write(frame)

    async def __aiter__(self):
        frame = await self.read()
        if frame is not None:
            yield frame


@pytest.fixture
async def channel(monkeypatch):
    sockets = asyncio.Queue()

    @asynccontextmanager
    async def connect(url, **kwargs):
        ws = sockets.get_nowait()
        await ws.open()
        try:
            yield ws
        finally:
            ws.exited.set()

    monkeypatch.setattr(websockets, "connect", connect)
    monkeypatch.setattr(xiaoyi, "_build_ssl_context", lambda host: None)
    config = xiaoyi.XiaoyiChannelConfig(enabled=True, mode="xiaoyi_claw", agent_id="bot", ws_url1=_URL)
    instance = xiaoyi.XiaoyiChannel(config, RobotMessageRouter())
    try:
        yield instance, sockets
    finally:
        tasks = list(instance._connect_tasks.values())
        await instance.stop()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _broadcast(channel):
    await channel.send_agent_response_to_all("session", "task", _RESPONSE)


@pytest.mark.parametrize("command", [True, False])
@pytest.mark.parametrize("fail_first", [True, False])
async def test_inflight_broadcast_never_retargets_after_restart(channel, command, fail_first):
    instance, sockets = channel
    instance.config.ws_url2 = "wss://secondary.example.invalid/"
    first, second, new_first, new_second = (_Socket() for _ in range(4))
    for ws in (first, second, new_first, new_second):
        sockets.put_nowait(ws)
    await instance.start()
    await asyncio.wait_for(asyncio.gather(first.beating.wait(), second.beating.wait()), 1)
    owners = list(instance._connect_tasks.values())

    async def restart(frame):
        await instance.stop()
        await asyncio.gather(*owners, return_exceptions=True)
        await instance.start()
        await asyncio.wait_for(asyncio.gather(new_first.beating.wait(), new_second.beating.wait()), 1)
        if fail_first:
            raise OSError("write failed")

    first.write.side_effect = restart
    if command:
        sent = await instance.send_xiaoyi_phone_tools_command("session", "task", "msg", {})
        assert sent is not fail_first
    elif fail_first:
        with pytest.raises(RuntimeError, match="WebSocket"):
            await _broadcast(instance)
    else:
        await _broadcast(instance)
    assert first.frames[-1]["msgType"] == "agent_response"
    assert second.frames == new_first.frames == new_second.frames == [_INIT, _HEARTBEAT]
    await _broadcast(instance)
    assert new_first.frames == new_second.frames == [_INIT, _HEARTBEAT, _RESPONSE]


@pytest.mark.parametrize("change", ["join", "replace", "unchanged"])
async def test_command_only_uses_original_live_targets(channel, change):
    instance, _ = channel
    first, second, replacement = _Socket(), _Socket(), _Socket()
    instance._ws_connections[_KEY] = first
    if change != "join":
        instance._ws_connections["ws_url2"] = second

    async def write(frame):
        if change != "unchanged":
            instance._ws_connections["ws_url2"] = replacement
        raise OSError("first connection failed")

    first.write.side_effect = write
    sent = await instance.send_xiaoyi_phone_tools_command("session", "task", "msg", {})
    assert sent == (change == "unchanged")
    assert second.frames == (first.frames if sent else [])
    assert not replacement.frames


@pytest.mark.parametrize("replace", [True, False])
async def test_file_reference_is_bound_before_upload(channel, monkeypatch, replace):
    instance, _ = channel
    first, replacement = _Socket(), _Socket()
    instance._ws_connections[_KEY] = first
    instance.file_upload_config = dict(baseUrl="https://example.invalid", apiKey="test", uid="test")

    async def upload(path):
        if replace:
            instance._ws_connections[_KEY] = replacement
        return "file-id"

    service = AsyncMock()
    service.__aenter__.return_value.upload_file.side_effect = upload
    monkeypatch.setattr(xiaoyi, "XYFileUploadService", Mock(return_value=service))
    await instance._send_file_response("session", "task", {"fullPath": __file__}, _KEY)
    service.__aenter__.return_value.upload_file.assert_awaited_once_with(__file__)
    assert not replacement.frames
    if replace:
        assert not first.frames
    else:
        detail = json.loads(first.frames[0]["msgDetail"])
        assert detail["result"]["artifact"]["parts"][0]["file"]["fileId"] == "file-id"


@pytest.mark.parametrize("outcome", ["failure", "cancel", "success"])
async def test_queued_write_depends_on_init_outcome(channel, outcome):
    instance, sockets = channel
    ws = _Socket()
    sockets.put_nowait(ws)
    release = asyncio.Event()

    async def write(frame):
        if frame == _INIT:
            await release.wait()
            if outcome == "failure":
                raise OSError("init failed")

    ws.write.side_effect = write
    attempt = asyncio.create_task(instance._connect(_KEY, _URL))
    try:
        await asyncio.wait_for(ws.initializing.wait(), 1)
        queued = asyncio.create_task(_broadcast(instance))
        await asyncio.sleep(0)
        assert not queued.done()
        assert ws.frames == [_INIT]
        if outcome == "cancel":
            attempt.cancel()
        release.set()
        if outcome == "success":
            await queued
            assert ws.frames == [_INIT, _RESPONSE]
            return
        with pytest.raises(asyncio.CancelledError if outcome == "cancel" else OSError):
            await attempt
        assert ws.exited.is_set()
        with pytest.raises(RuntimeError, match="WebSocket"):
            await queued
        with pytest.raises(RuntimeError, match="WebSocket"):
            await _broadcast(instance)
        assert ws.frames == [_INIT]
        assert instance._ws_connections.get(_KEY) is None
        assert _KEY not in instance._send_locks
        assert not instance._heartbeat_tasks
    finally:
        attempt.cancel()
        await asyncio.gather(attempt, return_exceptions=True)


@pytest.mark.parametrize("error", [None, OSError("receive failed")])
async def test_disconnect_retires_only_own_heartbeat_and_lock(channel, error):
    instance, sockets = channel
    first, second = _Socket(), _Socket()
    sockets.put_nowait(first)
    sockets.put_nowait(second)
    instance.config.ws_url2 = "wss://secondary.example.invalid/"
    finish = asyncio.get_running_loop().create_future()

    async def read():
        return await finish

    first.read.side_effect = read
    await instance.start()
    await asyncio.wait_for(asyncio.gather(first.beating.wait(), second.beating.wait()), 1)
    heartbeat = instance._heartbeat_tasks[_KEY]
    if error:
        finish.set_exception(error)
    else:
        finish.set_result(None)
    await asyncio.wait_for(first.exited.wait(), 1)
    assert heartbeat.done()
    assert instance._ws_connections.get(_KEY) is None
    assert _KEY not in instance._send_locks
    await _broadcast(instance)
    assert first.frames == [_INIT, _HEARTBEAT]
    assert second.frames == [_INIT, _HEARTBEAT, _RESPONSE]


@pytest.mark.parametrize("phase", ["open", "init", "receive", "heartbeat"])
async def test_late_completion_after_restart_cannot_take_over_replacement(channel, phase):
    instance, sockets = channel
    old, new = _Socket(), _Socket()
    sockets.put_nowait(old)
    sockets.put_nowait(new)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed(*args):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
        if phase == "heartbeat":
            raise OSError("late heartbeat failure")
        if phase == "receive":
            return '{"msgType":"heartbeat"}'

    async def write(frame):
        if frame == (_INIT if phase == "init" else _HEARTBEAT):
            await delayed()

    if phase == "open":
        old.open.side_effect = delayed
    elif phase == "receive":
        old.read.side_effect = delayed
    else:
        old.write.side_effect = write
    instance._handle_raw_message = AsyncMock()
    await instance.start()
    owner = instance._connect_tasks[_KEY]
    old_heartbeat = None
    try:
        await asyncio.wait_for(entered.wait(), 1)
        old_heartbeat = instance._heartbeat_tasks.get(_KEY)
        await instance.stop()
        await instance.start()
        await asyncio.wait_for(new.beating.wait(), 1)
        new_heartbeat = instance._heartbeat_tasks[_KEY]
        new_lock = instance._send_locks[_KEY]
        release.set()
        await asyncio.wait_for(asyncio.shield(owner), 1)
        if old_heartbeat:
            await asyncio.wait_for(asyncio.gather(old_heartbeat, return_exceptions=True), 1)
        assert instance._ws_connections.get(_KEY) is new
        assert instance._send_locks[_KEY] is new_lock
        assert instance._heartbeat_tasks[_KEY] is new_heartbeat
        assert not new_heartbeat.cancelling()
        new.close.assert_not_awaited()
        instance._handle_raw_message.assert_not_awaited()
        await _broadcast(instance)
        assert new.frames == [_INIT, _HEARTBEAT, _RESPONSE]
        assert old.frames == {"open": [], "init": [_INIT]}.get(phase, [_INIT, _HEARTBEAT])
    finally:
        release.set()
        owner.cancel()
        await asyncio.gather(owner, return_exceptions=True)
        if old_heartbeat:
            await asyncio.gather(old_heartbeat, return_exceptions=True)


@pytest.mark.parametrize("reason", ["stop", "heartbeat"])
async def test_retire_sends_before_network_close(channel, reason):
    instance, sockets = channel
    ws = _Socket()
    sockets.put_nowait(ws)
    fail, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def write(frame):
        if reason == "heartbeat" and frame == _HEARTBEAT:
            await fail.wait()
            raise OSError("heartbeat failed")

    async def close():
        closing.set()
        await release.wait()

    ws.close.side_effect = close
    ws.write.side_effect = write
    await instance.start()
    await asyncio.wait_for(ws.beating.wait(), 1)
    lock = instance._send_locks[_KEY]
    owner = instance._connect_tasks[_KEY]
    stopping = None
    if reason == "stop":
        await lock.acquire()
    try:
        queued = asyncio.create_task(_broadcast(instance))
        await asyncio.sleep(0)
        assert not queued.done()
        if reason == "stop":
            stopping = asyncio.create_task(instance.stop())
        else:
            fail.set()
        await asyncio.wait_for(closing.wait(), 1)
        if reason == "stop":
            lock.release()
        with pytest.raises(RuntimeError, match="WebSocket"):
            await queued
        assert ws.frames == [_INIT, _HEARTBEAT]
        assert not instance._send_locks
    finally:
        release.set()
        if stopping:
            await stopping
            await owner
    assert instance._ws_connections.get(_KEY) is None
    ws.close.assert_awaited_once()


async def test_failed_init_retries_with_a_fresh_socket_after_backoff(channel, monkeypatch):
    instance, sockets = channel
    old, new = _Socket(), _Socket()
    old.write.side_effect = OSError("init failed")
    sockets.put_nowait(old)
    sockets.put_nowait(new)
    retry, resume = asyncio.Event(), asyncio.Event()

    async def sleep(delay):
        if delay == 5:
            retry.set()
            await resume.wait()
        else:
            await asyncio.Event().wait()

    loop_api = Mock(wraps=asyncio)
    loop_api.CancelledError = asyncio.CancelledError
    loop_api.sleep = AsyncMock(side_effect=sleep)
    monkeypatch.setattr(xiaoyi, "asyncio", loop_api)
    await instance.start()
    await asyncio.wait_for(retry.wait(), 1)
    assert old.exited.is_set()
    assert instance._ws_connections.get(_KEY) is None
    assert _KEY not in instance._send_locks
    resume.set()
    await asyncio.wait_for(new.beating.wait(), 1)
    await _broadcast(instance)
    assert old.frames == [_INIT]
    assert new.frames == [_INIT, _HEARTBEAT, _RESPONSE]
