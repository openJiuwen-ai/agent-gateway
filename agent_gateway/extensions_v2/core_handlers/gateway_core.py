# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""CORE defaults for the Gateway transport-boundary events.

Every default keeps the native path: allow the connection, forward the outbound
frame, accept the raw frame, forward the stream chunk, allow the rebind and
ignore the heartbeat. ``gateway.handshake`` keeps its own CORE handler in
``event_types.gateway``.
"""

from __future__ import annotations

from openjiuwen.core.events import Event, EventHandler, EventHandlerOps, EventNext

from agent_gateway.extensions_v2.models import (
    EVENT_GATEWAY_CONNECT,
    EVENT_GATEWAY_FRAME,
    EVENT_GATEWAY_HEARTBEAT,
    EVENT_GATEWAY_RECONNECT,
    EVENT_GATEWAY_RESPONSE,
    EVENT_GATEWAY_STREAM,
    GatewayConnectInput,
    GatewayConnectOutput,
    GatewayFrameInput,
    GatewayFrameOutput,
    GatewayHeartbeatInput,
    GatewayReconnectInput,
    GatewayReconnectOutput,
    GatewayResponseInput,
    GatewayResponseOutput,
    GatewayStreamInput,
    GatewayStreamOutput,
)


def _require(event: Event, expected: type, name: str) -> object:
    if not isinstance(event.event_input, expected):
        raise TypeError(f"{name} requires {expected.__name__}")
    return event.event_input


async def _connect_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> object:
    del ops, next_handler
    _require(event, GatewayConnectInput, "gateway.connect")
    return GatewayConnectOutput()


async def _response_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> object:
    del ops, next_handler
    _require(event, GatewayResponseInput, "gateway.response")
    return GatewayResponseOutput()


async def _frame_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> object:
    del ops, next_handler
    _require(event, GatewayFrameInput, "gateway.frame")
    return GatewayFrameOutput()


async def _stream_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> object:
    del ops, next_handler
    _require(event, GatewayStreamInput, "gateway.stream")
    return GatewayStreamOutput()


async def _reconnect_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> object:
    del ops, next_handler
    _require(event, GatewayReconnectInput, "gateway.reconnect")
    return GatewayReconnectOutput()


async def _heartbeat_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> None:
    del ops, next_handler
    _require(event, GatewayHeartbeatInput, "gateway.heartbeat")
    return None


def build_gateway_lifecycle_core_handlers() -> dict[str, EventHandler]:
    """Return the CORE handler of every transport-boundary event."""

    return {
        EVENT_GATEWAY_CONNECT: _connect_core,
        EVENT_GATEWAY_RESPONSE: _response_core,
        EVENT_GATEWAY_FRAME: _frame_core,
        EVENT_GATEWAY_STREAM: _stream_core,
        EVENT_GATEWAY_RECONNECT: _reconnect_core,
        EVENT_GATEWAY_HEARTBEAT: _heartbeat_core,
    }
