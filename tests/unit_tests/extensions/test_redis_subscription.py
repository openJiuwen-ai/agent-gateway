# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resource lifetime of the built-in Gateway Redis subscriber."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.cron.delivery import live_bus
from agent_gateway.extensions.redis import RedisClient, RedisConfig


@pytest.fixture
def subscriber():
    client = RedisClient(RedisConfig(key_prefix="test:", health_check_interval=45))
    pubsub = SimpleNamespace(
        connection=SimpleNamespace(socket_timeout=10),
        subscribe=AsyncMock(),
        unsubscribe=AsyncMock(),
        aclose=AsyncMock(),
    )
    client._redis = SimpleNamespace(pubsub=lambda: pubsub)
    return client, pubsub


async def test_last_viewer_cancels_pending_subscription_and_releases_pubsub(subscriber, monkeypatch):
    client, pubsub = subscriber
    started = asyncio.Event()

    async def subscribe(channel):
        started.set()
        await asyncio.Event().wait()

    pubsub.subscribe.side_effect = subscribe
    monkeypatch.setattr(live_bus, "_redis_client", lambda: client)
    bus = live_bus.CronLiveBus()
    queue = bus.subscribe("run", replay=False)
    try:
        await asyncio.wait_for(started.wait(), 2)
        bridge = bus._bridge_tasks["run"]
    finally:
        bus.unsubscribe("run", queue)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(bridge, 2)
    pubsub.subscribe.assert_awaited_once_with("test:gateway:cron_live:run")
    pubsub.unsubscribe.assert_not_awaited()
    pubsub.aclose.assert_awaited_once_with()


async def test_failed_subscription_preserves_original_error_when_close_fails(subscriber):
    client, pubsub = subscriber
    pubsub.subscribe.side_effect = OSError("subscribe failed")
    pubsub.aclose.side_effect = OSError("close failed")
    with pytest.raises(OSError, match="subscribe failed"):
        await anext(client.subscribe("events"))
    pubsub.unsubscribe.assert_not_awaited()
    pubsub.aclose.assert_awaited_once_with()


@pytest.mark.parametrize("interrupt", [False, True])
async def test_subscription_restores_timeout_and_closes_even_if_unsubscribe_is_cancelled(subscriber, interrupt):
    client, pubsub = subscriber

    async def listen():
        yield {"type": "subscribe", "data": 1}
        yield {"type": "message", "data": b"first"}

    pubsub.listen = listen
    stream = client.subscribe("events")
    assert await anext(stream) == "first"
    assert pubsub.connection.socket_timeout == 45
    if interrupt:
        pubsub.unsubscribe.side_effect = asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await stream.aclose()
    else:
        await stream.aclose()
    assert pubsub.connection.socket_timeout == 10
    pubsub.unsubscribe.assert_awaited_once_with("test:events")
    pubsub.aclose.assert_awaited_once_with()
