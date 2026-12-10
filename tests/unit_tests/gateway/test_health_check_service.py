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
