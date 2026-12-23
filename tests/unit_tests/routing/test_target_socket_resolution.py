# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""目标 socket 两级解析：delivery.ws_id 物理寻址优先，未命中再按 routing_keys 查桶.

``BaseWsChannel`` 与 ``TuiChannel.send`` 共用同一实现；广播兜底仍只属于
``_resolve_target_sockets``，TUI 的 team miss 继续走 session_id 扫描。
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("e2a")

from e2a.agent_models import AgentRef

# 先加载 channel_manager，保持与运行时一致的包加载顺序（见 stub 说明）。
from tests.unit_tests.routing._base_ws_channel_stub import Channel, FakeWs
from agent_gateway.channel_manager.tui.tui_channel import TuiChannel
from agent_gateway.routing.keys import RoutingKey, TuiDeliveryTarget
from agent_gateway.routing.session_sharing import RoutingTarget


def _key(session_id: str, user_id: str = "u1") -> RoutingKey:
    return RoutingKey(
        user_id=user_id,
        channel_id="tui",
        app_id="default",
        agent_ref=AgentRef(mode="agent", id="a1"),
        session_id=session_id,
    )


def _target(*, delivery: Any = None, keys: tuple[RoutingKey, ...] = ()) -> RoutingTarget:
    return RoutingTarget(intent="godview", routing_keys=list(keys), delivery=delivery)


def _attach(channel: Any, ws_id: str, ws: Any, keys: tuple[RoutingKey, ...] = ()) -> None:
    channel._ws_by_id[ws_id] = ws
    for key in keys:
        channel._clients_by_key.add(ws, key)


def _msg(session_id: str = "s1") -> SimpleNamespace:
    return SimpleNamespace(
        type="event",
        event_type=None,
        session_id=session_id,
        id="m1",
        payload={},
        metadata={},
        ok=True,
    )


class _Sent:
    """记录 ``_enqueue_send`` 调用，避免拉起 writer 协程."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, Any]] = []

    def __call__(self, ws: Any, frame: Any) -> None:
        self.calls.append((ws, frame))

    @property
    def sockets(self) -> list[Any]:
        return [ws for ws, _ in self.calls]


# ── BaseWsChannel：两级解析 ──────────────────────────────────────


def test_delivery_ws_id_wins_over_routing_keys() -> None:
    channel = Channel(None, None)
    by_id, by_key = FakeWs(), FakeWs()
    key = _key("s1")
    _attach(channel, "w1", by_id)
    _attach(channel, "w2", by_key, keys=(key,))

    resolved = channel._resolve_target_sockets_by_delivery_or_keys(
        _target(delivery=TuiDeliveryTarget(ws_id="w1"), keys=(key,)),
    )

    assert resolved == {by_id}


def test_closed_delivery_socket_falls_back_to_routing_keys() -> None:
    channel = Channel(None, None)
    by_id, by_key = FakeWs(), FakeWs()
    by_id.closed = True
    key = _key("s1")
    _attach(channel, "w1", by_id)
    _attach(channel, "w2", by_key, keys=(key,))

    resolved = channel._resolve_target_sockets_by_delivery_or_keys(
        _target(delivery=TuiDeliveryTarget(ws_id="w1"), keys=(key,)),
    )

    assert resolved == {by_key}


@pytest.mark.parametrize("ws_id", ["", "unknown"])
def test_unusable_delivery_ws_id_falls_back_to_routing_keys(ws_id: str) -> None:
    channel = Channel(None, None)
    by_key = FakeWs()
    key = _key("s1")
    _attach(channel, "w2", by_key, keys=(key,))

    resolved = channel._resolve_target_sockets_by_delivery_or_keys(
        _target(delivery=TuiDeliveryTarget(ws_id=ws_id), keys=(key,)),
    )

    assert resolved == {by_key}


def test_missing_delivery_uses_routing_keys_only() -> None:
    channel = Channel(None, None)
    by_key = FakeWs()
    key = _key("s1")
    _attach(channel, "w2", by_key, keys=(key,))

    resolved = channel._resolve_target_sockets_by_delivery_or_keys(_target(keys=(key,)))

    assert resolved == {by_key}


def test_routing_keys_bucket_skips_closed_sockets() -> None:
    channel = Channel(None, None)
    open_ws, closed_ws = FakeWs(), FakeWs()
    closed_ws.closed = True
    key = _key("s1")
    _attach(channel, "w1", open_ws, keys=(key,))
    _attach(channel, "w2", closed_ws, keys=(key,))

    resolved = channel._resolve_target_sockets_by_delivery_or_keys(_target(keys=(key,)))

    assert resolved == {open_ws}


def test_no_delivery_and_no_keys_resolves_to_nothing() -> None:
    channel = Channel(None, None)
    _attach(channel, "w1", FakeWs(), keys=(_key("s1"),))

    assert channel._resolve_target_sockets_by_delivery_or_keys(_target()) == set()


# ── BaseWsChannel：广播兜底边界 ──────────────────────────────────


def test_broadcast_fallback_is_off_by_default() -> None:
    channel = Channel(None, None)
    _attach(channel, "w1", FakeWs(), keys=(_key("s1"),))

    assert channel._resolve_target_sockets(_target()) == set()


def test_broadcast_fallback_covers_every_open_bucket_when_enabled(monkeypatch) -> None:
    channel = Channel(None, None)
    first, second, closed = FakeWs(), FakeWs(), FakeWs()
    closed.closed = True
    _attach(channel, "w1", first, keys=(_key("s1"),))
    _attach(channel, "w2", second, keys=(_key("s2"),))
    _attach(channel, "w3", closed, keys=(_key("s2"),))
    monkeypatch.setattr(channel, "_broadcast_fallback_enabled", lambda: True)

    assert channel._resolve_target_sockets(_target()) == {first, second}


def test_broadcast_fallback_is_not_consulted_when_a_target_resolves(monkeypatch) -> None:
    channel = Channel(None, None)
    by_id, by_key = FakeWs(), FakeWs()
    _attach(channel, "w1", by_id)
    _attach(channel, "w2", by_key, keys=(_key("s1"),))
    consulted: list[int] = []

    def _flag() -> bool:
        consulted.append(1)
        return True

    monkeypatch.setattr(channel, "_broadcast_fallback_enabled", _flag)

    resolved = channel._resolve_target_sockets(_target(delivery=TuiDeliveryTarget(ws_id="w1")))

    assert resolved == {by_id}
    assert consulted == []


def test_shared_resolution_never_broadcasts(monkeypatch) -> None:
    channel = Channel(None, None)
    _attach(channel, "w1", FakeWs(), keys=(_key("s1"),))
    monkeypatch.setattr(channel, "_broadcast_fallback_enabled", lambda: True)

    assert channel._resolve_target_sockets_by_delivery_or_keys(_target()) == set()


# ── TuiChannel.send：共用同一两级解析 ────────────────────────────


async def test_tui_send_uses_delivery_socket_first() -> None:
    channel = TuiChannel()
    sent = _Sent()
    channel._enqueue_send = sent
    by_id, by_key = FakeWs(), FakeWs()
    key = _key("s1")
    _attach(channel, "w1", by_id)
    _attach(channel, "w2", by_key, keys=(key,))

    await channel.send(_msg(), routing_target=_target(delivery=TuiDeliveryTarget(ws_id="w1"), keys=(key,)))

    assert sent.sockets == [by_id]
    assert json.loads(sent.calls[0][1])["type"] == "event"


async def test_tui_send_skips_closed_delivery_socket() -> None:
    channel = TuiChannel()
    sent = _Sent()
    channel._enqueue_send = sent
    by_id, by_key = FakeWs(), FakeWs()
    by_id.closed = True
    key = _key("s1")
    _attach(channel, "w1", by_id)
    _attach(channel, "w2", by_key, keys=(key,))

    await channel.send(_msg(), routing_target=_target(delivery=TuiDeliveryTarget(ws_id="w1"), keys=(key,)))

    assert sent.sockets == [by_key]


async def test_tui_send_team_miss_falls_back_to_session_scan(caplog) -> None:
    channel = TuiChannel()
    sent = _Sent()
    channel._enqueue_send = sent
    same_session, other_session = FakeWs(), FakeWs()
    _attach(channel, "w1", same_session, keys=(_key("s1"),))
    _attach(channel, "w2", other_session, keys=(_key("s2"),))

    with caplog.at_level(logging.DEBUG, logger="agent_gateway.channel_manager.tui.tui_channel"):
        await channel.send(
            _msg("s1"),
            routing_target=_target(delivery=TuiDeliveryTarget(ws_id="gone"), keys=(_key("s9"),)),
        )

    assert sent.sockets == [same_session]
    assert "team routing miss" in caplog.text


async def test_tui_send_without_routing_target_scans_session() -> None:
    channel = TuiChannel()
    sent = _Sent()
    channel._enqueue_send = sent
    same_session, other_session = FakeWs(), FakeWs()
    _attach(channel, "w1", same_session, keys=(_key("s1"),))
    _attach(channel, "w2", other_session, keys=(_key("s2"),))

    await channel.send(_msg("s1"))

    assert sent.sockets == [same_session]


async def test_tui_send_never_broadcasts_on_team_miss(monkeypatch) -> None:
    channel = TuiChannel()
    sent = _Sent()
    channel._enqueue_send = sent
    same_session, other_session = FakeWs(), FakeWs()
    _attach(channel, "w1", same_session, keys=(_key("s1"),))
    _attach(channel, "w2", other_session, keys=(_key("s2"),))
    monkeypatch.setattr(channel, "_broadcast_fallback_enabled", lambda: True)

    await channel.send(_msg("s1"), routing_target=_target(delivery=TuiDeliveryTarget(ws_id="gone")))

    assert sent.sockets == [same_session]
