# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from unittest.mock import AsyncMock

import pytest

from agent_gateway.config.websocket import (
    WebSocketLimits,
    configure_websocket_limits,
    websocket_limits,
)
from agent_gateway.routing.ws_outbound_buffer import AdmitResult, OutboundBudget
from agent_gateway.southbound.data.websocket import WebSocketConnection
from agent_gateway.transport.uvicorn_listener import UvicornListener
from tests.unit_tests.channel._web_channel_factory import make_web_channel


@pytest.fixture(autouse=True)
def reset_limits():
    configure_websocket_limits({})
    yield
    configure_websocket_limits({})


def configure(**kwargs):
    configure_websocket_limits({"gateway": {"websocket": kwargs}})


def test_invalid_websocket_section():
    with pytest.raises(TypeError, match=r"gateway\.websocket must be a mapping"):
        configure_websocket_limits({"gateway": {"websocket": []}})


def test_defaults_and_restart():
    configure(outbound_queue_max_events=12)
    assert websocket_limits().outbound_queue_max_events == 12
    configure_websocket_limits({})
    assert websocket_limits() == WebSocketLimits(150 << 20, 8 << 20, 2 << 20, 512)
    assert make_web_channel()._new_send_queue(None).budget == OutboundBudget()


@pytest.mark.parametrize("value", [0, -1, 1.5, True, None, "bad"])
def test_bad_limits_do_not_partially_apply(value):
    with pytest.raises(ValueError, match=r"gateway.websocket.outbound_queue_max_bytes"):
        configure(web_max_message_bytes=10, outbound_queue_max_bytes=value)
    assert websocket_limits() == WebSocketLimits()


@pytest.mark.asyncio
async def test_configured_receive_limits_and_web_forwarding(monkeypatch):
    configure(web_max_message_bytes=1024, agent_max_message_bytes=16 << 20)
    listener = UvicornListener(AsyncMock(), host="localhost", port=0, ws_per_message_deflate=False)
    assert listener._make_config().ws_max_size == 1024
    connect = AsyncMock(side_effect=OSError("test connection"))
    monkeypatch.setattr("websockets.legacy.client.connect", connect)
    with pytest.raises(OSError, match="test connection"):
        await WebSocketConnection().connect("ws://localhost:18092")
    assert connect.await_args.kwargs["max_size"] == 16 << 20
    queue = make_web_channel()._new_send_queue(None)
    assert queue.admit("x" * (9 << 20), critical=True) is AdmitResult.ADMITTED


@pytest.mark.parametrize("size,count", [(10, 3), (100, 2)])
def test_per_connection_backlog(size, count):
    configure(outbound_queue_max_bytes=size, outbound_queue_max_events=count)
    channel = make_web_channel()
    queue = channel._new_send_queue(None)
    assert queue.admit("12345") is AdmitResult.ADMITTED
    assert queue.admit("12345") is AdmitResult.ADMITTED
    assert queue.admit("1") is AdmitResult.OVERLOADED
    assert channel._new_send_queue(None).admit("1") is AdmitResult.ADMITTED


def test_coalescing_respects_smaller_message_limit():
    configure(outbound_queue_max_bytes=1024, agent_max_message_bytes=200)
    channel = make_web_channel()
    queue = channel._new_send_queue(None)
    frame = {"type": "event", "event": "chat.delta", "payload": {"content": "a" * 100}}
    for _ in range(2):
        assert queue.admit(frame.copy()) is AdmitResult.ADMITTED
    assert channel._coalesce(queue.get_nowait(), queue) == [frame]
    assert queue.qsize() == 1
