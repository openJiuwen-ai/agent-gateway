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


async def test_unregister_returns_affected_routing_keys() -> None:
    channel = Channel(None, None)
    ws = FakeWs()
    first, second = _key("s1"), _key("s2")
    await channel.register_ws(ws, first)
    await channel.register_ws(ws, second)

    affected = await channel.unregister_ws(ws)

    assert affected == [first, second]
    assert channel._clients_by_key == {}


class _RecordingWs(FakeWs):
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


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
