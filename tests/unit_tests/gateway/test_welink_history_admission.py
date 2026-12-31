# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A selected group can lose its last active subscriber before the CLI call."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from agent_gateway.channel_manager.im_platforms.welink.welink_poller import CursorStore
from agent_gateway.channel_manager.im_platforms.welink.welink_reader import WelinkReader
from agent_gateway.channel_manager.im_platforms.welink.welink_runtime import WelinkRuntime
from agent_gateway.channel_manager.im_platforms.welink.welink_subscriptions import MentionSubscriptions


def _channel(agent):
    return SimpleNamespace(config=SimpleNamespace(agent_id=agent), _link=None, _deliver=AsyncMock(return_value=True))


def _response(code=0, messages=()):
    return SimpleNamespace(returncode=0, stdout=json.dumps({"resultCode": code, "messages": messages}))


async def _scan_during_update(reader, runtime, replacement, monkeypatch):
    """Finish a real event-loop rebind while the poll worker is reading subscriptions."""
    loop = asyncio.get_running_loop()
    selected = asyncio.Event()
    resume = threading.Event()
    targets = reader._subscriptions.targets

    def read(group):
        result = targets(group)
        if not resume.is_set():
            loop.call_soon_threadsafe(selected.set)
            assert resume.wait(timeout=5)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(reader._subscriptions, "targets", read)
        scan = asyncio.create_task(reader.scan())
        try:
            await asyncio.wait_for(selected.wait(), timeout=5)
            runtime.replace_channels(replacement)
        finally:
            resume.set()
            await scan
    assert reader.channels is runtime.channel_view


@pytest.mark.parametrize("change", ["remove", "reassign"])
@pytest.mark.parametrize("code", [0, 403])
async def test_inactive_group_cannot_advance_cursor_or_revoke(tmp_path, monkeypatch, change, code):
    runtime = WelinkRuntime()
    other = _channel("other")
    runtime.replace_channels({"ak": _channel("old"), "bk": other})
    echo = {"messageId": "11", "senderAccount": "dig_echo", "text": "echo"}
    cli = Mock()
    cli.query_history.return_value = _response(code, [echo])
    reader = WelinkReader(cli, "reader", str(tmp_path), 4, runtime.channel_view)
    reader._subscriptions.register("ak", "old", "a")
    reader._subscriptions.register("bk", "other", "b")
    reader._poller.commit("a", "10")
    replacement = {"bk": other}
    if change == "reassign":
        replacement["ak"] = _channel("new")

    await _scan_during_update(reader, runtime, replacement, monkeypatch)
    assert CursorStore(tmp_path / "cursors.json").get("a") == "10"
    store = MentionSubscriptions(tmp_path / "mention-subscriptions.sqlite3", "reader")
    assert store.targets("a") == {("ak", "old")}
    cli.query_history.assert_not_called()
    assert reader._poller.last_page is None
    cli.query_history.return_value = _response()
    await reader.scan()
    cli.query_history.assert_called_once_with("b", None)


@pytest.mark.parametrize("seen", [True, False])
async def test_remaining_subscriber_decides_page_after_rebind(tmp_path, monkeypatch, seen):
    runtime = WelinkRuntime()
    keep = _channel("keep")
    runtime.replace_channels({"ak": _channel("old"), "bk": keep})
    cli = Mock()
    cli.query_history.return_value = _response()
    reader = WelinkReader(cli, "reader", str(tmp_path), 4, runtime.channel_view)
    reader._subscriptions.register("ak", "old", "g")
    reader._subscriptions.register("bk", "keep", "g")
    if seen:
        reader._seen.add(reader._key("bk", "g"))
    reader._poller.commit("g", "10")

    await _scan_during_update(reader, runtime, {"bk": keep}, monkeypatch)
    cli.query_history.assert_called_once_with("g", "10" if seen else None)


async def test_replacement_with_its_own_subscription_gets_first_observation(tmp_path, monkeypatch):
    runtime = WelinkRuntime()
    old, new = _channel("old"), _channel("new")
    runtime.replace_channels({"ak": old})
    cli = Mock()
    cli.query_history.return_value = _response(messages=[{"messageId": "9", "senderAccount": "human", "text": "hi"}])
    reader = WelinkReader(cli, "reader", str(tmp_path), 4, runtime.channel_view)
    reader._subscriptions.register("ak", "old", "g")
    reader._subscriptions.register("ak", "new", "g")
    reader._seen.add(reader._key("ak", "g"))
    reader._poller.commit("g", "10")

    await _scan_during_update(reader, runtime, {"ak": new}, monkeypatch)
    cli.query_history.assert_called_once_with("g", None)
    old._deliver.assert_not_awaited()
    new._deliver.assert_awaited_once()
    assert new._deliver.call_args.args[0].message_id == "9"
    assert new._deliver.call_args.kwargs["first_observation"]
    assert CursorStore(tmp_path / "cursors.json").get("g") == "10"


@pytest.mark.parametrize("remove_new", [True, False])
async def test_failed_catchup_does_not_choose_the_next_read(tmp_path, remove_new):
    runtime = WelinkRuntime()
    keep = _channel("keep")
    runtime.replace_channels({"ak": _channel("new"), "bk": keep})
    cli = Mock()
    cli.query_history.side_effect = [_response(429), _response()]
    reader = WelinkReader(cli, "reader", str(tmp_path), 4, runtime.channel_view)
    reader._poller._rate_limit_backoff_seconds = 0
    reader._subscriptions.register("ak", "new", "g")
    reader._subscriptions.register("bk", "keep", "g")
    reader._seen.add(reader._key("bk", "g"))
    reader._poller.commit("g", "10")

    await reader.scan()
    if remove_new:
        runtime.replace_channels({"bk": keep})
    await reader.scan()
    assert cli.query_history.call_args_list == [call("g", None), call("g", "10" if remove_new else None)]


def test_candidate_enumeration_keeps_key_and_channel_together(tmp_path):
    runtime = WelinkRuntime()
    other = _channel("other")

    class RotatingConfig:
        @property
        def agent_id(self):
            runtime.replace_channels({"bk": other})
            return "old"

    runtime.replace_channels({"ak": SimpleNamespace(config=RotatingConfig()), "bk": other})
    cli = Mock()
    cli.query_history.return_value = _response()
    reader = WelinkReader(cli, "reader", str(tmp_path), 4, runtime.channel_view)
    reader._subscriptions.register("bk", "other", "b")

    reader._poller.poll()
    cli.query_history.assert_called_once_with("b", None)
