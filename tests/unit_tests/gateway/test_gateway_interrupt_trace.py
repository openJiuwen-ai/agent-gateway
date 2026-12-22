# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A successful WebSocket write can carry an unsuccessful stop result."""

import asyncio
import json

import pytest
from e2a.agent_models import AgentResponse
from e2a.message import Message, ReqMethod
from opentelemetry import trace

from agent_gateway import telemetry
from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.message_handler.message_handler import MessageHandler
from agent_gateway.routing.keys import AgentRef, RoutingKey
from tests._support.null_session_login_bindings import NullSessionLoginBindings


@pytest.fixture
async def tracing(monkeypatch, tmp_path):
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    monkeypatch.delenv("OTEL_TRACES_SAMPLER", raising=False)
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: trace.ProxyTracerProvider())
    monkeypatch.setattr(telemetry, "_runtime", None)
    monkeypatch.setattr(MessageHandler, "_instance", None)
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    try:
        yield
    finally:
        await telemetry.shutdown_gateway_telemetry()


@pytest.mark.asyncio
@pytest.mark.parametrize("case,success", [
    ("stopped", True), ("idle", True), ("rejected", False), ("agent_error", False), ("send_error", False),
])
async def test_interrupt_trace_follows_result_through_web_writer(tracing, case, success):
    class Agent:
        async def send_request(self, env):
            if case == "send_error":
                raise RuntimeError("controlled failure")
            payload = {
                "event_type": "chat.interrupt_result", "intent": "cancel",
                "success": case != "rejected", "killed": int(case == "stopped"),
                "has_active_task": case == "stopped",
            }
            if case == "agent_error":
                payload = {"error": "controlled failure"}
            return AgentResponse(
                request_id=env.request_id, channel_id="web", ok=case != "agent_error", payload=payload,
            )

    frames = []

    class Socket:
        closed = False
        remote_address = ("127.0.0.1", 12345)

        async def send(self, value):
            frames.append(json.loads(value))

    handler = MessageHandler(Agent(), session_login_bindings=NullSessionLoginBindings())
    manager = ChannelManager(handler, {})
    handler.set_channel_manager(manager)
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    manager.register_channel(channel)
    socket = Socket()
    channel._resolve_connection_user_id({"user_id": "alice"}, socket)
    await channel.register_ws(socket, RoutingKey(
        user_id="alice", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="session",
    ))
    msg = Message(
        id="stop", type="req", req_method=ReqMethod.CHAT_CANCEL, channel_id="web",
        user_id="alice", session_id="session", timestamp=0.0, ok=True,
        metadata={"ws_id": await channel.ensure_ws_id(socket)},
        params={"intent": "cancel", "session_id": "session", "mode": "agent"},
    )
    operation = telemetry.start_request_trace(
        msg.id, ReqMethod.CHAT_CANCEL.value, channel="web", connection_id=str(id(socket)),
    )
    assert channel._track_request_trace(socket, operation)
    telemetry.attach_message_trace(msg, operation)

    async def wait_finished():
        while not operation.finished:
            await asyncio.sleep(0.001)

    await handler.start_forwarding()
    await manager.start_dispatch()
    try:
        await handler.publish_user_messages(msg)
        await asyncio.wait_for(wait_finished(), 5)
        results = [frame["payload"] for frame in frames if frame.get("event") == "chat.interrupt_result"]
        assert [payload["success"] for payload in results] == [success]
        if case in ("stopped", "idle", "rejected"):
            assert results[0]["killed"] == int(case == "stopped")
        else:
            assert "controlled failure" in results[0]["message"]
        assert operation.span.attributes["gateway.outcome"] == ("success" if success else "failed")
        assert operation.span.status.status_code == (trace.StatusCode.UNSET if success else trace.StatusCode.ERROR)
        assert any(event.name == "client.written" for event in operation.span.events)
        if not success:
            assert operation.span.attributes["gateway.reason"] == "response_failed"
    finally:
        await manager.stop_dispatch()
        await handler.stop_forwarding()
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
@pytest.mark.parametrize("method,payload,outcome", [
    ("chat.cancel", {"event_type": "chat.interrupt_result", "success": False}, "failed"),
    ("chat.send", {"event_type": "chat.interrupt_result", "success": False}, "success"),
    ("chat.interrupt", {"event_type": "chat.interrupt_result", "killed": 0}, "success"),
    ("chat.interrupt", {"event_type": "chat.tool_result", "success": False}, "success"),
])
async def test_only_explicit_interrupt_failures_affect_the_request(tracing, method, payload, outcome):
    operation = telemetry.start_request_trace("req", method, channel="web", connection_id="web-1")
    message = Message(
        id="req", type="event", channel_id="web", session_id="session", params={},
        timestamp=0.0, ok=True, payload=payload,
    )
    with telemetry.bind_request_trace(operation):
        queued = telemetry.queue_response_trace(message)
    telemetry.release_response_trace(queued)
    operation.complete()
    assert operation.span.attributes["gateway.outcome"] == outcome
