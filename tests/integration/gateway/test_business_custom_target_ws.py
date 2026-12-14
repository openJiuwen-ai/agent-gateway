# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Custom business targets over real loopback WebSocket connections."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from aiohttp import web
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope
from e2a.wire_codec import encode_agent_chunk_for_wire, encode_agent_response_for_wire
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
from websockets.legacy.server import serve

from agent_gateway.extensions_v2.business_models import TargetSpec
from agent_gateway.extensions_v2.business_runtime import invoke_business, register_business_events
from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler
from agent_gateway.southbound.contracts import ConnectionTarget, TransportKind
from agent_gateway.southbound.control.local import FixedTargetControl
from agent_gateway.southbound.data.transport import StaticWebSocketTransport
from agent_gateway.southbound.orchestration import client as client_module
from agent_gateway.southbound.orchestration.static import router as router_module
from agent_gateway.southbound.orchestration.static.client import StaticAgentClient
from agent_gateway.southbound.orchestration.static.router import StaticRouter


pytestmark = pytest.mark.integration


@pytest.mark.asyncio
@pytest.mark.parametrize("entry_mode,envelope_stream,dispatch_mode", [
    ("unary", True, "unary"),
    ("stream", False, "stream"),
    ("stream", True, "unary"),
])
async def test_custom_target_real_ws_roundtrip_and_cleanup(
    monkeypatch, entry_mode, envelope_stream, dispatch_mode,
):
    received = []
    handshakes = []
    calls = []
    peer_closed = asyncio.Event()
    payload = {"selected": "custom-peer", "text": "local response"}

    async def peer(socket, path):
        handshakes.append((path, dict(socket.request_headers)))
        await socket.send(json.dumps({
            "type": "event", "event": "connection.ack",
            "payload": {"readiness": "AGENT_READY"},
        }))
        wire = json.loads(await socket.recv())
        received.append(wire)
        if wire["is_stream"]:
            response = encode_agent_chunk_for_wire(
                AgentResponseChunk(
                    request_id=wire["request_id"], channel_id=wire["channel"],
                    payload=payload, is_complete=False,
                ),
                response_id="custom-response", sequence=0,
            )
        else:
            response = encode_agent_response_for_wire(
                AgentResponse(
                    request_id=wire["request_id"], channel_id=wire["channel"],
                    ok=True, payload=payload,
                ),
                response_id="custom-response",
            )
        await socket.send(json.dumps(response))
        await socket.wait_closed()
        peer_closed.set()

    async with serve(peer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}/custom-agent?tenant=local"
        bus = ExtensionEventBus()
        register_business_events(bus)
        bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
        await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
        runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)

        async def select_target(event, ops, next_handler):
            calls.append(event.event_type)
            value = replace(event.event_input, target=TargetSpec(service_url=url))
            return await next_handler(Event(event.event_type, value))

        async def select_mode(event, ops, next_handler):
            calls.append(event.event_type)
            value = replace(event.event_input, mode=dispatch_mode)
            return await next_handler(Event(event.event_type, value))

        bus.register_event_handler("gateway.southbound_target", select_target, {})
        bus.register_event_handler("gateway.southbound_dispatch", select_mode, {})

        async def invoke(name, value, native, **kwargs):
            return await invoke_business(name, value, native, runtime=runtime, **kwargs)

        monkeypatch.setattr(router_module, "invoke_business", invoke)
        monkeypatch.setattr(client_module, "invoke_business", invoke)
        configured = ConnectionTarget(
            TransportKind.WEBSOCKET, "ws://127.0.0.1:1/configured-agent",
            headers=(("Authorization", "configured-secret-token"),
                     ("X-Configured-Secret", "configured-private-value")),
        )
        control = FixedTargetControl(configured)
        fixed_transport = StaticWebSocketTransport(configured)
        client = StaticAgentClient(control, StaticRouter(control), fixed_transport)
        envelope = E2AEnvelope(
            request_id="custom-request", method="session.list", channel="web",
            session_id="custom-session", params={"marker": "wire-request"},
            is_stream=envelope_stream,
        )
        stream = None
        try:
            async with asyncio.timeout(10):
                if entry_mode == "unary":
                    result = await client.send_request(envelope, timeout=5)
                    assert result.ok
                else:
                    stream = client.send_request_stream(envelope)
                    result = await anext(stream)
                    assert result.is_complete is (dispatch_mode == "unary")
                    if dispatch_mode == "stream":
                        assert not peer_closed.is_set()
                    await stream.aclose()
                assert result.request_id == "custom-request"
                assert result.channel_id == "web"
                assert result.payload == payload
                await peer_closed.wait()

            assert calls == ["gateway.southbound_dispatch", "gateway.southbound_target"]
            assert len(received) == 1
            wire = received[0]
            assert wire["request_id"] == "custom-request"
            assert wire["method"] == "session.list"
            assert wire["session_id"] == "custom-session"
            assert wire["params"] == {"marker": "wire-request"}
            assert wire["is_stream"] is (dispatch_mode == "stream")
            assert envelope.is_stream is envelope_stream
            assert len(handshakes) == 1
            path, headers = handshakes[0]
            assert path == "/custom-agent?tenant=local"
            headers = {key.lower(): value for key, value in headers.items()}
            assert "authorization" not in headers
            assert "x-configured-secret" not in headers
            assert "configured-secret-token" not in json.dumps(headers)
            assert "configured-private-value" not in json.dumps(headers)
            assert not fixed_transport.socket_connected
        finally:
            if stream is not None:
                await stream.aclose()
            await client.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("is_stream", [False, True])
async def test_custom_http_sse_target_real_roundtrip(monkeypatch, is_stream):
    received = []
    payload = {"selected": "custom-http-peer"}

    async def peer(request):
        received.append((request.method, dict(request.headers)))
        if is_stream:
            response = encode_agent_chunk_for_wire(AgentResponseChunk(
                request_id="http-custom", channel_id="web", payload=payload, is_complete=True,
            ), response_id="http-custom-response", sequence=0)
            return web.Response(
                text="data: " + json.dumps(response) + "\n\n", content_type="text/event-stream",
            )
        return web.json_response({"ok": True, "data": payload})

    app = web.Application()
    app.router.add_get("/api/v1/health", lambda request: web.json_response({"ok": True}))
    app.router.add_get("/api/v1/sessions", peer)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    control = FixedTargetControl(ConnectionTarget(
        TransportKind.WEBSOCKET, "ws://127.0.0.1:1/configured",
        headers=(("X-Configured-Secret", "private"),),
    ))

    async def invoke(name, value, native):
        if name == "gateway.southbound_target":
            value = replace(value, target=TargetSpec(
                transport="http_sse", service_url=f"http://127.0.0.1:{port}",
            ))
        return await native(value)

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    client = StaticAgentClient(
        control=control,
        router=StaticRouter(control),
        transport=StaticWebSocketTransport(ConnectionTarget(
            TransportKind.WEBSOCKET, "ws://127.0.0.1:1/configured",
        )),
    )
    envelope = E2AEnvelope(
        request_id="http-custom", channel="web", method="session.list",
        params={}, is_stream=is_stream,
    )
    try:
        if is_stream:
            chunks = [chunk async for chunk in client.send_request_stream(envelope)]
            assert len(chunks) == 1
            assert chunks[0].payload == payload
        else:
            result = await client.send_request(envelope, timeout=5)
            assert result.payload == payload
        assert len(received) == 1
        method, headers = received[0]
        assert method == "GET"
        assert headers["Accept"] == ("text/event-stream" if is_stream else "application/json")
        assert "x-configured-secret" not in {name.lower() for name in headers}
    finally:
        await client.disconnect()
        await runner.cleanup()
