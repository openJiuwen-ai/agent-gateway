# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import json
import ssl
from collections import defaultdict
from unittest.mock import AsyncMock

import certifi
import pytest
from aiohttp import web

from e2a.agent_models import AgentResponseChunk
from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from e2a.models import E2AEnvelope
from e2a.wire_codec import encode_agent_chunk_for_wire
from agent_gateway.extensions.runtime_management_extension import runtime_routed_client as runtime
from agent_gateway.southbound.data import http_sse


@pytest.mark.asyncio
async def test_extension_https(monkeypatch, pki, caplog):
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_ENABLED", "true")
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_INGRESS_KEY", "test-only")
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_AGENT_PORT", "8766")
    leaf = pki.issue("runtime-adx")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(leaf.cert, leaf.key)
    monkeypatch.setattr(certifi, "where", lambda: pki.ca)
    monkeypatch.setattr(http_sse, "_PUSH_RETRY_SECONDS", 0.02)
    monkeypatch.setattr(runtime, "authorize_agent", AsyncMock(return_value=("g", "b", "u")))
    monkeypatch.setattr(runtime, "apply_invoke_ids_to_envelope", lambda env: env)
    calls = defaultdict(list)
    drop = asyncio.Event()
    stop = asyncio.Event()
    reconnected = {pod: asyncio.Event() for pod in ("a", "b")}

    async def echo(request):
        if request.path == "/redirect/8766/api/v1/health":
            raise web.HTTPTemporaryRedirect(location="/unexpected")
        await request.read()
        calls[request.path].append((request.method, request.headers.copy()))
        if request.path == "/api/session/route":
            pod = (await request.json())["metadata"]["session_id"]
            return web.json_response({"pod_id": pod, "pod_sse_url": f"{origin}/{pod}/8766/api/v1/events/stream"})
        if request.path.endswith("/events/stream"):
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            await response.write(b'data: {"event_type":"gateway.push_ready"}\n\n')
            if len(calls[request.path]) == 1:
                await drop.wait()
                request.transport.abort()
            else:
                pod = request.path.split("/")[1]
                chunk = AgentResponseChunk(
                    request_id=pod + "-push", channel_id="web",
                    metadata={E2A_WIRE_SERVER_PUSH_KEY: True},
                    payload={"jsonrpc": {"method": "probe", "id": 42}},
                )
                frame = encode_agent_chunk_for_wire(chunk, response_id=pod, sequence=1)
                frame["session_id"] = pod
                await response.write(f"data: {json.dumps(frame)}\n\n".encode())
                await stop.wait()
            return response
        if request.headers.get("Accept") == "text/event-stream":
            return web.Response(text='data: {"ok":true,"payload":{}}\n\n', content_type="text/event-stream")
        return web.json_response({"ok": True, "payload": {}})

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", echo)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=context).start()
    origin = f"https://127.0.0.1:{runner.addresses[0][1]}"
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_INGRESS_URL", origin)
    # Only the mock serves a direct AgentServer at the same origin as the ingress.
    monkeypatch.setenv("GATEWAY_RUNTIME_DEFAULT_HTTP_BASE", origin)

    monkeypatch.setenv("GATEWAY_RUNTIME_MANAGER_URL", origin)
    client = runtime.RuntimeRoutedAgentClient(touch_interval_seconds=0)

    async def on_push(wire):
        reconnected[wire["session_id"]].set()

    client.set_server_push_handler(on_push)
    await client.connect("")

    async def chat(pod):
        def envelope(rid):
            return E2AEnvelope(method="chat.send", user_id="u", session_id=pod, request_id=pod + rid,
                               channel_context={"routing": {"bot_id": "b", "group_id": "g"}},
                               channel="web", params={"message": "hi"})
        assert (await client.send_request(envelope("1"))).ok
        assert [chunk async for chunk in client.send_request_stream(envelope("2"))]

    try:
        async with asyncio.timeout(10):
            await asyncio.gather(chat("a"), chat("b"))
            await client.send_request(E2AEnvelope(method="agent.reload_config", request_id="admin"))
            admin = E2AEnvelope(method="agent.reload_config", request_id="admin-stream")
            assert [chunk async for chunk in client.send_request_stream(admin)]
            drop.set()
            await asyncio.gather(*(event.wait() for event in reconnected.values()))
        assert len(client._pod_clients) == 2
        assert await client.list_broadcast_targets() == [f"{origin}/{p}/8766" for p in ("a", "b")]
        results = await client.broadcast_request(
            E2AEnvelope(method="agent.reload_config", request_id="broadcast")
        )
        assert len(results) == 2 and all(result.ok for result in results)
        routes = calls.pop("/api/session/route")
        assert len(routes) == 4 and all("X-Auth" not in h for _, h in routes)
        assert all("X-Auth" not in h for _, h in calls.pop("/api/session/touch", []))
        direct = calls.pop("/api/v1/config/actions/agent-reload")
        assert len(direct) == 2 and all("X-Auth" not in headers for _, headers in direct)
        for pod in reconnected:
            base = f"/{pod}/8766"
            await client.send_request(E2AEnvelope(
                method="acp.tool_response", request_id=pod + "-reply", session_id=pod,
                params={"jsonrpc_id": 42},
            ))
            reply, = calls[base + "/api/v1/acp/tool-responses"]
            assert reply[0] == "POST" and reply[1]["X-Session-Id"] == pod
            assert await client._interrupt_target_bases(pod, origin + base) == [origin + base]
            root = base + "/api/v1"
            assert [m for m, _ in calls[root + "/health"]] == ["GET"]
            assert [m for m, _ in calls[root + "/config/actions/agent-reload"]] == ["POST"]
            chats = calls[root + "/chat/completions"]
            assert [m for m, _ in chats] == ["POST", "POST"]
            assert [h["Accept"] for _, h in chats] == ["application/json", "text/event-stream"]
            assert all(h["X-Session-Id"] == pod and h["X-User-Id"] == "u" for _, h in chats)
            events = calls[root + "/events/stream"]
            assert [m for m, _ in events] == ["GET", "GET"]
            assert all(h["X-Jiuwen-Push-Consumer"] == "gateway" for _, h in events)
        assert len(calls) == 10
        for requests in calls.values():
            for _, headers in requests:
                assert headers.getall("X-Auth") == ["test-only"]
                assert "Authorization" not in headers
        with pytest.raises(RuntimeError, match="307"):
            await client._http.connect(origin + "/redirect/8766")
        assert "/unexpected" not in calls
        with pytest.raises(ValueError):
            await client._http.connect("https://untrusted/a/8766")
        assert "test-only" not in caplog.text
    finally:
        stop.set()
        drop.set()
        await client.disconnect()
        await runner.cleanup()
