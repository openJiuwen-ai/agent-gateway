# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Inbound WeLink attachments: CLI scheduling, cache selection and bounded reads."""

import asyncio
import gc
import threading
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.channel_manager.im_platforms.welink import welink_connect as welink
from agent_gateway.channel_manager.im_platforms.welink.welink_messages import WelinkHistoryMessage, WelinkMedia


def _share(name: str) -> WelinkMedia:
    return WelinkMedia(kind="file", name=name, url=f"https://clouddrive.huawei.com/f/{name}", access_code="code")


def _message(*media: WelinkMedia) -> WelinkHistoryMessage:
    return WelinkHistoryMessage(
        message_id="m:1", group_id="g", sender_id="u", sender_name="User", text="question", media=media,
    )


async def test_inbound_downloads_run_off_loop_in_media_order(tmp_path, monkeypatch):
    channel = welink.WelinkChannel(welink.WelinkConfig(credential_dir=str(tmp_path)), None)
    handler = AsyncMock(return_value="handled")
    channel.set_inbound_handler(handler)
    calls = []
    loop_thread = threading.get_ident()

    def download(link, directory, code):
        name = link.rsplit("/", 1)[-1]
        calls.append((name, code, threading.get_ident()))
        if name == "denied":
            return SimpleNamespace(ok=False)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_bytes(b"content")
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(channel._cli, "download_share_link", download)
    monkeypatch.setattr(channel, "_mention_mail_note", lambda *args: "mail note")
    ignored = WelinkMedia(kind="image", name="external", url="https://example.com/f/other")
    assert await channel._deliver(_message(_share("a.png"), ignored, _share("denied"), _share("b.pdf")))
    assert [(name, code) for name, code, _ in calls] == [("a.png", "code"), ("denied", "code"), ("b.pdf", "code")]
    assert all(thread != loop_thread for _, _, thread in calls)
    handler.assert_awaited_once()
    event = handler.await_args.args[0]
    cache = tmp_path / "incoming" / "m_1"
    assert event["local_files"] == (str(cache / "a.png"), str(cache / "b.pdf"))
    text = event["text"]
    assert text.index("a.png") < text.index("云盘分享下载被服务端拒绝") < text.index("b.pdf")
    assert text.count("visual_question_answering") == 1
    assert text.endswith("\nmail note")


async def test_cancel_during_download_skips_later_shares_and_handler(tmp_path, monkeypatch):
    channel = welink.WelinkChannel(welink.WelinkConfig(credential_dir=str(tmp_path)), None)
    handler = AsyncMock(return_value="handled")
    channel.set_inbound_handler(handler)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = asyncio.Event()

    def download(*args):
        loop.call_soon_threadsafe(started.set)
        release.wait(timeout=5)
        loop.call_soon_threadsafe(finished.set)
        return SimpleNamespace(ok=False)

    cli = Mock(side_effect=download)
    monkeypatch.setattr(channel._cli, "download_share_link", cli)
    task = asyncio.create_task(channel._deliver(_message(_share("first"), _share("second"))))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        cache = tmp_path / "incoming" / "m_1"
        assert welink._SHARE_LOCKS[cache].lock.locked()
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=5)
    cli.assert_called_once()
    handler.assert_not_awaited()


def test_cli_failure_cannot_return_cached_attachment_or_hold_directory_lock(tmp_path):
    (tmp_path / "previous").write_bytes(b"data")
    cli = Mock()
    cli.download_share_link.side_effect = TimeoutError()
    assert welink._download_share(cli, "share", tmp_path) is None
    holder = welink._SHARE_LOCKS.get(tmp_path)
    assert holder is None or not holder.lock.locked()


def test_same_cache_serializes_downloads_and_releases_holder(tmp_path, monkeypatch):
    started = threading.Event()
    waiting = threading.Event()
    release = threading.Event()
    calls = []
    lookup = welink._SHARE_LOCKS.get

    def observe_lookup(key):
        holder = lookup(key)
        if holder is not None and key == tmp_path:
            waiting.set()
        return holder

    def download(link, directory, code):
        calls.append(link)
        if link == "first":
            started.set()
            assert release.wait(timeout=5)
        (directory / link).write_bytes(b"ok")
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(welink._SHARE_LOCKS, "get", observe_lookup)
    cli = SimpleNamespace(download_share_link=download)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(welink._download_share, cli, "first", tmp_path)
        try:
            assert started.wait(timeout=5)
            second = pool.submit(welink._download_share, cli, "second", tmp_path)
            assert waiting.wait(timeout=5)
            assert calls == ["first"]
        finally:
            release.set()
        assert first.result(timeout=5) == tmp_path / "first"
        assert second.result(timeout=5) == tmp_path / "second"
    gc.collect()
    assert tmp_path not in welink._SHARE_LOCKS


def test_first_usable_new_file_wins_without_reading_other_candidates(tmp_path, monkeypatch):
    old, bad, first, last = (tmp_path / name for name in ("old", "error", "first", "last"))
    for path in (old, bad, first, last):
        path.write_bytes(b"<html>" if path == bad else b"valid")
    listings = iter([[old], [old, bad, first, last]])
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(next(listings)))
    probe = Mock(wraps=welink._usable_file)
    monkeypatch.setattr(welink, "_usable_file", probe)
    cli = Mock()
    cli.download_share_link.return_value.ok = True
    assert welink._download_share(cli, "share", tmp_path) == first
    assert [call.args[0] for call in probe.call_args_list] == [bad, first]


def test_overwritten_file_is_fallback_only_after_new_files_are_rejected(tmp_path, monkeypatch):
    original = tmp_path / "original"
    original.write_bytes(b"")
    error = tmp_path / "error"

    def download(*args):
        original.write_bytes(b"overwritten")
        error.write_bytes(b'{"code":403}')
        return SimpleNamespace(ok=True)

    probe = Mock(wraps=welink._usable_file)
    monkeypatch.setattr(welink, "_usable_file", probe)
    assert welink._download_share(SimpleNamespace(download_share_link=download), "share", tmp_path) == original
    assert [call.args[0] for call in probe.call_args_list] == [error, original]


@pytest.mark.parametrize("payload, valid", [(b"", False), (b"{error}", False), (b"<html>", False), (b"x" * 32, True)])
def test_validation_reads_only_the_file_header(tmp_path, monkeypatch, payload, valid):
    path = tmp_path / "attachment"
    path.write_bytes(payload)
    stream = BytesIO(payload)
    read = Mock(wraps=stream.read)
    monkeypatch.setattr(stream, "read", read)
    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: stream)
    assert welink._usable_file(path) is valid
    read.assert_called_once_with(8)


@pytest.mark.parametrize("payload", [b"<!-- error -->", b"<!DOCTYPE html>"])
def test_download_rejects_html_error_pages(tmp_path, payload):
    cli = Mock()

    def download(link, output_dir, access_code):
        (output_dir / "attachment").write_bytes(payload)
        return Mock(ok=True)

    cli.download_share_link.side_effect = download
    assert welink._download_share(cli, "share", tmp_path) is None
    assert (tmp_path / "attachment").read_bytes() == payload
