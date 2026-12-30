# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Outbound WeCom files: local I/O, SDK ownership and delivery receipts."""

import asyncio
import os
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.wecom import wecom_file_service as files
from agent_gateway.channel_manager.im_platforms.wecom.wecom_connect import WecomChannel, WecomConfig


def _connect(channel):
    client = SimpleNamespace(
        is_connected=True,
        upload_media=AsyncMock(return_value={"media_id": "asset"}),
        send_media_message=AsyncMock(),
        disconnect=AsyncMock(),
    )
    channel._ws_client = client
    channel._file_service = files.WecomFileService(client, max_download_size=1)
    return client


@pytest.fixture
def connected():
    channel = WecomChannel(WecomConfig(), RobotMessageRouter())
    return channel, _connect(channel)


def _event(paths, *, kind="chat.file", chat="group", session="session"):
    return Message(
        id="req", type="event", channel_id="wecom", session_id=session,
        params={}, timestamp=0, ok=True, metadata={"wecom_chat_id": chat},
        payload={"event_type": kind, "files": paths},
    )


async def test_upload_prepares_and_closes_off_loop_before_sdk(connected, tmp_path, monkeypatch):
    channel, client = connected
    path = tmp_path / "image.PNG"
    path.write_bytes(b"picture")
    main = threading.get_ident()
    operations = []

    class LocalOS:
        def __getattr__(self, name):
            return getattr(os, name)

        def stat(self, name):
            operations.append(("stat", threading.get_ident()))
            return os.stat(name)

    @contextmanager
    def tracked_open(*args, **kwargs):
        with open(*args, **kwargs) as stream:
            operations.append(("open", threading.get_ident()))

            def read(size=-1):
                operations.append(("read", threading.get_ident()))
                return stream.read(size)

            yield SimpleNamespace(read=read, fileno=stream.fileno)
        operations.append(("closed", threading.get_ident()))

    async def upload(*args, **kwargs):
        operations.append(("upload", threading.get_ident()))
        return {"media_id": "image-id"}

    monkeypatch.setattr(files, "os", LocalOS())
    monkeypatch.setattr(files, "open", tracked_open, raising=False)
    client.upload_media.side_effect = upload
    msg = _event([{"path": str(path)}, str(path)], kind="chat.media")
    await channel.send(msg)
    await channel.send(msg)

    assert [op for op, _ in operations] == ["stat", "open", "read", "closed", "upload"]
    assert all(tid != main for _, tid in operations[:-1])
    assert operations[-1][1] == main
    client.upload_media.assert_awaited_once_with(b"picture", type="image", filename="image.PNG")
    client.send_media_message.assert_awaited_once_with(chatid="group", media_type="image", media_id="image-id")


@pytest.mark.parametrize("action", ["cancel", "stop", "disconnect", "disable"])
async def test_interrupted_read_closes_without_starting_upload(connected, tmp_path, monkeypatch, action):
    channel, client = connected
    path = tmp_path / "file"
    path.write_bytes(b"data")
    loop = asyncio.get_running_loop()
    main = threading.get_ident()
    started, closed = asyncio.Event(), asyncio.Event()
    release = threading.Event()

    @contextmanager
    def paused_open(*args, **kwargs):
        with open(*args, **kwargs) as stream:
            loop.call_soon_threadsafe(started.set)
            if threading.get_ident() != main:
                assert release.wait(3)
            yield stream
        loop.call_soon_threadsafe(closed.set)

    monkeypatch.setattr(files, "open", paused_open, raising=False)
    if action == "cancel":
        channel._sent_file_paths_by_req = {str(i): set() for i in range(100)}
    task = asyncio.create_task(channel.send(_event([str(path)])))
    try:
        await asyncio.wait_for(started.wait(), 2)
        if action == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert list(channel._sent_file_paths_by_req) == [str(i) for i in range(50, 100)] + ["req"]
        elif action == "stop":
            await channel.stop()
        elif action == "disconnect":
            client.is_connected = False
        else:
            channel.config.send_file_allowed = False
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    await asyncio.wait_for(closed.wait(), 2)
    if action != "cancel":
        task.result()
    client.upload_media.assert_not_awaited()
    client.send_media_message.assert_not_awaited()


async def test_shutdown_blocks_delivery_before_disconnect_returns(connected, tmp_path):
    channel, client = connected
    path = tmp_path / "report"
    path.write_bytes(b"data")
    disconnecting, release = asyncio.Event(), asyncio.Event()

    async def disconnect():
        disconnecting.set()
        await release.wait()

    client.disconnect.side_effect = disconnect
    stopping = asyncio.create_task(channel.stop())
    try:
        await asyncio.wait_for(disconnecting.wait(), 2)
        await channel.send(_event([str(path)]))
    finally:
        release.set()
        await stopping
    client.upload_media.assert_not_awaited()


async def test_restarted_channel_never_sends_old_media_or_remaining_files(connected, tmp_path):
    channel, client = connected
    paths = [tmp_path / "one", tmp_path / "two"]
    for path in paths:
        path.write_bytes(b"content")

    async def restart(*args, **kwargs):
        await channel.stop()
        _connect(channel)
        return {"media_id": "old"}

    client.upload_media.side_effect = restart
    msg = _event([str(path) for path in paths])
    await channel.send(msg)

    current = channel._ws_client
    client.upload_media.assert_awaited_once()
    client.send_media_message.assert_not_awaited()
    current.send_media_message.assert_not_awaited()
    current.upload_media.assert_not_awaited()
    await channel.send(msg)
    assert current.send_media_message.await_count == 2


async def test_over_limit_and_non_files_are_not_opened(connected, tmp_path, monkeypatch):
    channel, client = connected
    large = tmp_path / "large"
    with large.open("wb") as stream:
        stream.truncate(100 * 512 * 1024 + 1)
    opened = Mock(side_effect=OSError("must not open"))
    monkeypatch.setattr(files, "open", opened, raising=False)
    await channel.send(_event([str(large), str(tmp_path), str(tmp_path / "missing")]))
    opened.assert_not_called()
    client.upload_media.assert_not_awaited()


async def test_numeric_path_does_not_interrupt_remaining_files(connected, tmp_path):
    channel, client = connected
    path = tmp_path / "report.pdf"
    path.write_bytes(b"report")
    await channel.send(_event([{"path": 12345}, str(path)]))
    client.upload_media.assert_awaited_once_with(b"report", type="file", filename="report.pdf")
    client.send_media_message.assert_awaited_once_with(chatid="group", media_type="file", media_id="asset")


async def test_replaced_file_of_same_size_is_closed_without_upload(connected, tmp_path, monkeypatch):
    channel, client = connected
    path = tmp_path / "report"
    path.write_bytes(b"good")
    replacement = tmp_path / "other"
    replacement.write_bytes(b"swap")
    opened = []

    def swap_before_open(*args, **kwargs):
        replacement.replace(path)
        stream = open(*args, **kwargs)
        opened.append(stream)
        return stream

    monkeypatch.setattr(files, "open", swap_before_open, raising=False)
    assert await channel._file_service.upload_file(str(path), "file") is None
    assert len(opened) == 1 and opened[0].closed
    client.upload_media.assert_not_awaited()


@pytest.mark.parametrize("replacement", [b"too long", b"x"])
async def test_size_change_during_read_is_not_sent(connected, tmp_path, monkeypatch, replacement):
    channel, client = connected
    path = tmp_path / "report"
    path.write_bytes(b"data")
    sizes = []

    @contextmanager
    def changing_open(*args, **kwargs):
        with open(*args, **kwargs) as stream:
            def read(size=-1):
                sizes.append(size)
                path.write_bytes(replacement)
                return stream.read(size)

            yield SimpleNamespace(read=read, fileno=stream.fileno)

    monkeypatch.setattr(files, "open", changing_open, raising=False)
    await channel.send(_event([str(path)]))
    assert sizes == [5]
    client.upload_media.assert_not_awaited()


@pytest.mark.parametrize("session, target", [("session", "session"), ("", "req")])
async def test_only_delivered_paths_are_skipped_on_retry(connected, tmp_path, session, target):
    channel, client = connected
    first, second = tmp_path / "empty", tmp_path / "voice.wav"
    first.touch()
    second.write_bytes(b"voice")
    msg = _event([str(first), {"path": str(second)}], chat="", session=session)
    client.upload_media.side_effect = [{}, {"media_id": "a"}, {"media_id": "b"}, {"media_id": "c"}]
    client.send_media_message.side_effect = [OSError("offline"), None, None]

    channel.config.send_file_allowed = False
    await channel.send(msg)
    channel.config.send_file_allowed = True
    await channel.send(_event([]))
    client.upload_media.assert_not_awaited()
    await channel.send(msg)
    await channel.send(msg)
    await channel.send(msg)

    assert client.upload_media.await_args_list == [
        call(b"", type="file", filename="empty"), call(b"voice", type="voice", filename="voice.wav"),
    ] * 2
    assert client.send_media_message.await_args_list == [
        call(chatid=target, media_type="voice", media_id="a"),
        call(chatid=target, media_type="file", media_id="b"),
        call(chatid=target, media_type="voice", media_id="c"),
    ]
