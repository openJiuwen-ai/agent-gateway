# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Workspace discovery through the two chat.final delivery paths."""

import asyncio
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from e2a.message import EventType, Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms import workspace_files
from agent_gateway.channel_manager.im_platforms.dingtalk import dingtalk_connect as dt
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import FeishuChannel, FeishuConfig


@pytest.fixture(params=["dingtalk", "feishu"])
def delivery(request, tmp_path, monkeypatch):
    router = MagicMock(spec=RobotMessageRouter)
    sent = []
    if request.param == "dingtalk":
        channel = dt.DingTalkChannel(dt.DingTalkConfig(workspace_dir=str(tmp_path)), router)
        channel._get_access_token = AsyncMock(return_value="token")
        channel._send_http_request = AsyncMock(side_effect=lambda *_: sent.append("text"))
        channel._send_file = AsyncMock(side_effect=lambda req: sent.append(req.file_path))
    else:
        monkeypatch.setattr("agent_gateway.common.paths.get_agent_workspace_dir", lambda: tmp_path)
        channel = FeishuChannel(FeishuConfig(enable_file_upload=True), router)
        channel._api_client = MagicMock()
        channel._send_feishu_message = AsyncMock(side_effect=lambda *_: sent.append("text"))
        channel._send_file_card = AsyncMock(side_effect=lambda _id, _kind, path, _name: sent.append(path))
    channel._file_service = MagicMock()
    channel._running = True
    msg = Message(
        id="req", type="event", channel_id=request.param, session_id="session", params={}, timestamp=1,
        event_type=EventType.CHAT_FINAL, enable_streaming=False, ok=True,
        payload={"content": 'See "report.pdf" and "report.pdf".'},
        metadata={"feishu_chat_id": "oc_chat", "dingtalk_sender_id": "staff"},
    )
    report = tmp_path / "report.pdf"
    report.touch()
    return channel, msg, report, sent


@pytest.fixture
def probes(monkeypatch):
    calls = []
    path = SimpleNamespace(**vars(os.path))

    def track(name):
        def probe(*args):
            calls.append((name, threading.get_ident()))
            return getattr(os.path, name)(*args)
        return probe

    for name in ("isdir", "isfile", "realpath", "getsize"):
        setattr(path, name, track(name))
    for module in (workspace_files, dt):
        monkeypatch.setattr(module, "os", SimpleNamespace(name=os.name, path=path))
    return calls


async def test_final_probes_off_loop_without_reordering_files(delivery, probes):
    channel, msg, report, sent = delivery
    await channel.send(msg)
    expected = ["text", str(report)] if msg.channel_id == "dingtalk" else [str(report), "text"]
    assert sent == expected
    assert {"realpath", "isfile"} <= {name for name, _ in probes}
    assert all(thread != threading.get_ident() for _, thread in probes)


async def test_plain_final_needs_no_workspace_probe_or_executor(delivery, probes, monkeypatch):
    channel, msg, _, sent = delivery
    msg.payload["content"] = 'Plain text. No attachment, just "notes" and "sub/report.pdf".'
    loop = asyncio.get_running_loop()
    executor = MagicMock(wraps=loop.run_in_executor)
    monkeypatch.setattr(loop, "run_in_executor", executor)
    await channel.send(msg)
    assert sent == ["text"]
    assert probes == []
    executor.assert_not_called()


async def test_workspace_batch_checks_distinct_paths_in_one_worker(tmp_path, monkeypatch):
    first, second = tmp_path / "one.pdf", tmp_path / "two.pdf"
    first.touch()
    second.touch()
    loop = asyncio.get_running_loop()
    executor = MagicMock(wraps=loop.run_in_executor)
    monkeypatch.setattr(loop, "run_in_executor", executor)
    files = await workspace_files.resolve_workspace_files_async(
        str(tmp_path), paths=[str(second), str(second)], filenames=["one.pdf", "two.pdf"],
    )
    assert files == [str(second), str(first)]
    executor.assert_called_once()


@pytest.mark.parametrize("during_probe", ["sent", "replace", "cancel", "stop", "disable"])
async def test_pending_probe_cannot_trigger_a_stale_upload(delivery, during_probe, monkeypatch):
    channel, msg, report, sent = delivery
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    entered, exited = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    path = SimpleNamespace(**vars(os.path))

    def isfile(candidate):
        if threading.get_ident() == owner:
            pytest.fail("file probe on event loop")
        loop.call_soon_threadsafe(entered.set)
        try:
            assert release.wait(3)
            return os.path.isfile(candidate)
        finally:
            loop.call_soon_threadsafe(exited.set)

    path.isfile = isfile
    monkeypatch.setattr(workspace_files, "os", SimpleNamespace(path=path))
    task = asyncio.create_task(channel.send(msg))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        if during_probe == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif during_probe == "replace":
            channel._file_service = MagicMock()
        elif during_probe == "stop":
            await channel.stop()
        elif during_probe == "disable":
            if msg.channel_id == "dingtalk":
                channel.config.send_file_allowed = False
            else:
                channel.config.enable_file_upload = False
        elif msg.channel_id == "dingtalk":
            channel._sent_file_paths_by_req[msg.id] = {dt._file_path_key(str(report))}
        else:
            channel._remember_sent_file_path(msg.id, str(report))
    finally:
        release.set()
        if not task.cancelled():
            await task
    await asyncio.wait_for(exited.wait(), 2)
    if msg.channel_id == "feishu" and during_probe in ("cancel", "stop"):
        assert not sent
    else:
        assert sent == ["text"]


async def test_dingtalk_explicit_file_and_notification_size_probes_run_off_loop(tmp_path, probes):
    channel = dt.DingTalkChannel(dt.DingTalkConfig(), MagicMock(spec=RobotMessageRouter))
    channel._file_service = MagicMock()
    channel._file_service.upload_media = AsyncMock(return_value=None)
    channel._http = MagicMock()
    channel._http.post = AsyncMock(return_value=httpx.Response(200))
    channel._get_access_token = AsyncMock(return_value="token")
    report = tmp_path / "report.pdf"
    msg = Message(
        id="req", type="event", channel_id="dingtalk", session_id="session", params={}, timestamp=1,
        event_type=EventType.CHAT_FILE, ok=True, payload={"files": [{"path": str(report)}]},
        metadata={"dingtalk_sender_id": "staff"},
    )
    await channel.send(msg)
    channel._get_access_token.assert_not_awaited()
    report.write_bytes(b"abc")
    await channel.send(msg)
    channel._http.post.assert_awaited_once()
    data = channel._http.post.await_args.kwargs["json"]
    assert data["msgKey"] == "sampleMarkdown"
    assert "3 B" in json.loads(data["msgParam"])["text"]
    assert {"isfile", "realpath", "getsize"} <= {name for name, _ in probes}
    assert all(thread != threading.get_ident() for _, thread in probes)


async def test_notification_does_not_send_old_token_through_replaced_client(tmp_path, monkeypatch):
    channel = dt.DingTalkChannel(dt.DingTalkConfig(), MagicMock(spec=RobotMessageRouter))
    first, second = AsyncMock(), AsyncMock()
    channel._http = first
    loop = asyncio.get_running_loop()

    def replace_before_return(path):
        loop.call_soon_threadsafe(setattr, channel, "_http", second)
        return os.path.getsize(path)

    report = tmp_path / "report.pdf"
    report.touch()
    monkeypatch.setattr(dt, "os", SimpleNamespace(path=SimpleNamespace(getsize=replace_before_return)))
    notice = dt.DingTalkFileNotificationRequest(
        token="old", chat_id="staff", conversation_type="1", open_conversation_id="",
        file_path=str(report), file_name=report.name, error_msg="upload failed",
    )
    with pytest.raises(ConnectionAbortedError):
        await channel._send_file_notification(notice)
    first.post.assert_not_awaited()
    second.post.assert_not_awaited()
