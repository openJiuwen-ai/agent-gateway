# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Scheduling and delivery contracts for Gateway connectivity probes."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.message import EventType

from agent_gateway.health_check import GatewayHealthCheckService, HealthCheckConfig
from agent_gateway.health_check import health_check as probe_module


@pytest.fixture
def probe():
    client = SimpleNamespace(send_request=AsyncMock())
    handler = SimpleNamespace(publish_robot_messages=AsyncMock())
    client.send_request.return_value = SimpleNamespace(payload={"content": "ready"})
    service = GatewayHealthCheckService(
        client,
        HealthCheckConfig(interval_seconds=60, relay_channel_id="web"),
        message_handler=handler,
    )
    return service, client.send_request, handler.publish_robot_messages


@pytest.mark.parametrize(
    ("start", "end", "hour", "minute", "expected"),
    [
        ("09:00", "17:30", 8, 59, False),
        ("09:00", "17:30", 9, 0, True),
        ("09:00", "17:30", 17, 29, True),
        ("09:00", "17:30", 17, 30, False),
        (1320, 360, 22, 0, True),
        (1320, 360, 0, 0, True),
        (1320, 360, 6, 0, False),
    ],
)
async def test_window_controls_outbound_request_and_relay(
    probe, monkeypatch, start, end, hour, minute, expected
):
    service, send, publish = probe
    clock = SimpleNamespace(
        time=lambda: 100.0,
        localtime=lambda: SimpleNamespace(tm_hour=hour, tm_min=minute),
    )
    monkeypatch.setattr(probe_module, "time", clock)
    await service.set_health_check_conf(active_hours={"start": start, "end": end})

    await service._tick()

    if expected:
        send.assert_awaited_once()
        publish.assert_awaited_once()
        assert service.last_tick_at == 100.0
        assert service.last_tick_ok is True
    else:
        send.assert_not_awaited()
        publish.assert_not_awaited()
        assert service.last_tick_at is None
        assert service.last_tick_ok is None


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"health_check": "primary", "content": "fallback"}, "primary"),
        ({"health_check": "", "content": {"output": "nested"}}, "nested"),
        ({"content": "plain"}, "plain"),
        ({"content": {"output": []}}, ""),
        (None, ""),
    ],
)
async def test_probe_response_is_relayed_to_configured_destination(probe, payload, expected):
    service, send, publish = probe
    send.return_value = SimpleNamespace(payload=payload)
    await service.set_health_check_conf(target="operations")

    await service._tick()

    envelope = send.await_args.args[0]
    message = publish.await_args.args[0]
    assert message.channel_id == "operations"
    assert message.session_id == envelope.session_id
    assert message.event_type is EventType.HEALTH_CHECK_RELAY
    assert message.payload == {"health_check": expected, "heartbeat": expected}


async def test_timeout_cancels_inflight_probe_and_next_tick_recovers():
    cancelled = asyncio.Event()

    async def stall(envelope):
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    client = SimpleNamespace(send_request=AsyncMock(side_effect=stall))
    handler = SimpleNamespace(publish_robot_messages=AsyncMock())
    service = GatewayHealthCheckService(
        client,
        HealthCheckConfig(interval_seconds=60, timeout_seconds=0.02, relay_channel_id="web"),
        message_handler=handler,
    )
    await asyncio.wait_for(service._tick(), timeout=3)
    assert cancelled.is_set()
    assert service.last_tick_ok is False
    assert service.last_tick_at is not None
    handler.publish_robot_messages.assert_not_awaited()

    client.send_request.side_effect = None
    client.send_request.return_value = SimpleNamespace(payload={"content": "recovered"})
    await service._tick()
    assert service.last_tick_ok is True
    assert handler.publish_robot_messages.await_args.args[0].payload["health_check"] == "recovered"


async def test_rejected_interval_preserves_configuration_and_last_result(probe):
    service, send, publish = probe
    await service._tick()
    original = service.get_health_check_conf()
    completed_at = service.last_tick_at

    with pytest.raises(ValueError, match="every"):
        await service.set_health_check_conf(every=0, target="other")

    assert service.get_health_check_conf() == original
    assert service.last_tick_at == completed_at
    assert service.last_tick_ok is True
    send.assert_awaited_once()
    publish.assert_awaited_once()


@pytest.fixture
async def updating_probe(probe):
    service, send, publish = probe
    entered = asyncio.Event()
    draining = asyncio.Event()
    release = asyncio.Event()
    requests = []

    async def stalled_request(envelope):
        requests.append(asyncio.current_task())
        entered.set()
        try:
            await asyncio.Future()
        finally:
            if len(requests) == 1:
                draining.set()
                await release.wait()

    async def update():
        await service.set_health_check_conf(target="first")
        return service.get_health_check_conf()["target"]

    send.side_effect = stalled_request
    await service.set_health_check_conf(every=0.001)
    await service.start()
    updating = None
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        entered.clear()
        updating = asyncio.create_task(update())
        await asyncio.wait_for(draining.wait(), timeout=3)
        yield service, updating, release, entered, requests
    finally:
        release.set()
        if updating is not None:
            await asyncio.gather(updating, return_exceptions=True)
        await service.stop()
        for task in requests:
            task.cancel()
        await asyncio.gather(*requests, return_exceptions=True)
    publish.assert_not_awaited()


async def test_stop_during_reload_leaves_no_running_probe(updating_probe):
    service, updating, release, _, requests = updating_probe
    asyncio.get_running_loop().call_soon(release.set)
    async with asyncio.timeout(3):
        await service.stop()
        await updating
    assert not service.is_running()
    assert len(requests) == 1
    assert requests[0].done()


async def test_start_during_reload_keeps_the_replacement_stoppable(updating_probe):
    service, updating, release, entered, requests = updating_probe
    asyncio.get_running_loop().call_soon(release.set)
    async with asyncio.timeout(3):
        await service.start()
        await updating
        await entered.wait()
        assert service.is_running()
        await service.stop()
    assert len(requests) == 2
    assert all(task.done() for task in requests)


async def test_overlapping_updates_return_their_own_target(updating_probe):
    service, updating, release, _, _ = updating_probe
    asyncio.get_running_loop().call_soon(release.set)
    async with asyncio.timeout(3):
        await service.set_health_check_conf(target="second")
        assert await updating == "first"
    assert service.get_health_check_conf()["target"] == "second"
    assert service.is_running()


async def test_cancelled_reload_keeps_the_previous_configuration_running(updating_probe):
    service, updating, _, entered, requests = updating_probe
    updating.cancel()
    async with asyncio.timeout(3):
        with pytest.raises(asyncio.CancelledError):
            await updating
        assert service.get_health_check_conf()["target"] == "web"
        await entered.wait()
        await service.stop()
    assert all(task.done() for task in requests)


async def test_late_result_uses_the_target_of_the_original_request(probe):
    service, send, publish = probe
    entered = asyncio.Event()

    async def finish_during_cancellation(envelope):
        entered.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            return SimpleNamespace(payload={"content": "late"})

    send.side_effect = finish_during_cancellation
    await service.set_health_check_conf(every=0.001)
    await service.start()
    try:
        async with asyncio.timeout(3):
            await entered.wait()
            await service.set_health_check_conf(target="next", every=60)
        publish.assert_awaited_once()
        assert publish.await_args.args[0].channel_id == "web"
        assert service.get_health_check_conf()["target"] == "next"
        assert service.last_tick_ok is None
        assert service.last_tick_at is None
    finally:
        await service.stop()
