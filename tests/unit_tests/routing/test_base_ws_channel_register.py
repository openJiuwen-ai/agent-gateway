# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""register_ws 幂等：重复注册不重建状态、不打 INFO；evict_previous 仍然生效."""

from __future__ import annotations

import logging

import pytest

pytest.importorskip("e2a")

from e2a.agent_models import AgentRef

from agent_gateway.routing.keys import RoutingKey
from tests.unit_tests.routing._base_ws_channel_stub import Channel, FakeWs


def _key(session_id: str) -> RoutingKey:
    return RoutingKey(
        user_id="u1",
        channel_id="web",
        app_id="default",
        agent_ref=AgentRef(mode="agent", id="a1"),
        session_id=session_id,
    )


async def test_register_ws_is_idempotent(caplog) -> None:
    channel = Channel(None, None)
    ws = FakeWs()
    key = _key("s1")
    await channel.register_ws(ws, key)
    ws_id = channel._id_by_ws[id(ws)]

    caplog.clear()
    caplog.set_level(logging.DEBUG)
    await channel.register_ws(ws, key)

    assert channel._id_by_ws[id(ws)] == ws_id
    assert channel._clients_by_key[key] == [ws]
    assert caplog.records == [], "re-registration must be silent"

    await channel.unregister_ws(ws)


async def test_evict_previous_still_unlinks_old_keys() -> None:
    channel = Channel(None, None)
    ws = FakeWs()
    first, second = _key("s1"), _key("s2")
    await channel.register_ws(ws, first)
    await channel.register_ws(ws, second, evict_previous=True)

    assert first not in channel._clients_by_key
    assert channel._clients_by_key[second] == [ws]
    assert channel._id_by_ws[id(ws)] == getattr(ws, "_jiuwen_ws_id")

    await channel.unregister_ws(ws)


async def test_unregister_clears_routing_buckets() -> None:
    channel = Channel(None, None)
    ws = FakeWs()
    await channel.register_ws(ws, _key("s1"))
    await channel.register_ws(ws, _key("s2"))

    result = await channel.unregister_ws(ws)

    assert result is None
    assert channel._clients_by_key == {}


async def test_route_snapshots_preserve_bucket_order_across_shared_sessions() -> None:
    channel = Channel(None, None)
    peer, ws = FakeWs(), FakeWs()
    first, second = _key("first"), _key("second")
    try:
        await channel.register_ws(peer, first)
        await channel.register_ws(ws, second)
        await channel.register_ws(ws, first)
        snapshot = channel.routing_keys_for(ws)
        assert snapshot == [first, second]
        snapshot.clear()
        assert await channel.routing_keys_for_ws(ws) == [first, second]

        await channel.register_ws(ws, second, evict_previous=True)
        assert channel.routing_keys_for(ws) == [second]
        assert channel.routing_keys_for(peer) == [first]
        assert channel._clients_by_key[first] == [peer]
        await channel.unregister_ws(peer)
        # The recreated bucket belongs at the end, not at its original position.
        await channel.register_ws(ws, first)
        assert channel.routing_keys_for(ws) == [second, first]
    finally:
        await channel.unregister_ws(ws)
        await channel.unregister_ws(peer)
    assert channel.routing_keys_for(ws) == []
    assert channel._clients_by_key == {}


async def test_view_and_unlink_skip_unrelated_sockets() -> None:
    class UnrelatedWs(FakeWs):
        comparisons = 0

        def __eq__(self, other):
            self.comparisons += 1
            return self is other

    channel = Channel(None, None)
    peer, ws = UnrelatedWs(), FakeWs()
    try:
        for index in range(100):
            await channel.register_ws(peer, _key(str(index)))
        first, second = _key("first"), _key("second")
        await channel.register_ws(ws, first)
        assert channel.routing_keys_for(ws) == [first]
        assert await channel.routing_keys_for_ws(ws) == [first]
        await channel.register_ws(ws, second, evict_previous=True)
        await channel.unregister_ws(ws)
        assert peer.comparisons == 0
        assert len(channel.routing_keys_for(peer)) == 100
    finally:
        await channel.unregister_ws(peer)
        await channel.unregister_ws(ws)


async def test_channel_clear_drops_reverse_membership_before_reuse() -> None:
    channel = Channel(None, None)
    ws = FakeWs()
    key = _key("same")
    try:
        await channel.register_ws(ws, None)
        assert channel.routing_keys_for(ws) == []
        await channel.register_ws(ws, key)
        # Web and TUI stop call _RoutingBuckets.clear(); Channel has no clear method.
        channel._clients_by_key.clear()
        assert not channel._clients_by_key
        assert id(ws) not in channel._clients_by_key._keys_by_ws
        assert channel.routing_keys_for(ws) == []
        assert await channel.routing_keys_for_ws(ws) == []
        await channel.register_ws(ws, key)
        assert channel._clients_by_key[key] == [ws]
        assert channel.routing_keys_for(ws) == [key]
        assert await channel.routing_keys_for_ws(ws) == [key]
    finally:
        await channel.unregister_ws(ws)


class _RecordingWs(FakeWs):
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


async def test_shared_route_removes_only_the_disconnected_socket() -> None:
    class EqualWs(_RecordingWs):
        def __eq__(self, other):
            return isinstance(other, EqualWs)

    channel = Channel(None, None)
    first, second = EqualWs(), EqualWs()
    key = _key("shared")
    try:
        await channel.register_ws(first, key)
        await channel.register_ws(second, key)
        await channel.unregister_ws(second)
        assert channel.routing_keys_for(second) == []
        assert channel.routing_keys_for(first) == [key]
        (remaining,) = channel._clients_by_key[key]
        assert remaining is first
        channel._enqueue_send(remaining, {"type": "event"})
    finally:
        await channel.unregister_ws(first)
        await channel.unregister_ws(second)
    assert first.sent == ['{"type": "event"}']
    assert not second.sent


@pytest.mark.parametrize("routing_key", [_key("s1"), None])
async def test_register_after_ensure_ws_id_still_delivers_frames(routing_key: RoutingKey | None) -> None:
    """Extensions may assign the ws_id first; registration must still build the writer."""
    channel = Channel(None, None)
    ws = _RecordingWs()
    ws_id = await channel.ensure_ws_id(ws)
    await channel.register_ws(ws, routing_key)

    assert channel._id_by_ws[id(ws)] == ws_id
    assert ws_id in channel._send_queues
    assert ws_id in channel._writers

    channel._enqueue_send(ws, {"type": "event"})
    await channel.unregister_ws(ws)

    assert ws.sent == ['{"type": "event"}']
    assert ws_id not in channel._send_queues
    assert ws_id not in channel._writers
