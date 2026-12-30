# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Real WSS contract tests with a transparent Ingress double and E2A server."""

from __future__ import annotations

import asyncio
import json
import sys
import ssl
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from tests.unit_tests.extensions.test_adx_router import EnvironmentAPI, _config
from websockets.exceptions import ConnectionClosed, InvalidHandshake
from websockets.legacy.client import connect
from websockets.legacy.server import serve

from agent_gateway.common.expert_packages import METADATA_KEY
from agent_gateway.extensions.adx.control_client import AdxControlClient
from agent_gateway.extensions.adx.router_client import AdxRouterClient
from agent_gateway.health_check import HEALTH_CHECK_CHANNEL_ID
from agent_gateway.southbound.client import SouthboundAgentClient
from agent_gateway.southbound.data.websocket import WebSocketConnection
from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from e2a.models import E2AEnvelope
from e2a.wire_codec import (
    encode_agent_chunk_for_wire,
    encode_agent_response_for_wire,
)
from e2a.agent_models import AgentResponse, AgentResponseChunk


def _certificate(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "ca.pem", tmp_path / "key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context, str(cert_path)


@asynccontextmanager
async def _network(tmp_path, monkeypatch, *, restart_policy='default'):
    monkeypatch.setitem(sys.modules, 'adx_environment', None)
    monkeypatch.setattr(
        'agent_gateway.extensions.agentos.agentos_router.router_client._WS_CONNECT_READY_TIMEOUT_SECONDS', 5,
    )
    tls, ca_path = _certificate(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", ca_path)
    requests, handshakes, targets = [], [], []
    expected_key = "platform-secret"

    async def backend(ws, path):
        targets.append(parse_qs(urlsplit(path).query)["target"][0])
        assert "Authorization" not in ws.request_headers
        await ws.send(json.dumps({
            "type": "event", "event": "connection.ack",
            "payload": {"status": "ready", "readiness": "AGENT_READY"},
        }))

        async def reply(request):
            requests.append(request)
            rid = request["request_id"]
            action = request["params"].get("action")
            if action == "push":
                await ws.send(json.dumps({"request_id": "push", "metadata": {E2A_WIRE_SERVER_PUSH_KEY: True}}))
            if request["is_stream"]:
                for index in range(3):
                    chunk = AgentResponseChunk(rid, request["channel"], {"index": index}, index == 2)
                    await ws.send(json.dumps(encode_agent_chunk_for_wire(chunk, response_id=rid, sequence=index)))
                    if action == "drop" and index == 0:
                        await ws.close(code=1011, reason="test route withdrawn")
                        return
                    await asyncio.sleep(0)
            else:
                await ws.send(json.dumps(encode_agent_response_for_wire(
                    AgentResponse(rid, request["channel"], payload={"user": request["user_id"]}),
                    response_id=rid,
                )))

        running = set()
        try:
            async for raw in ws:
                task = asyncio.create_task(reply(json.loads(raw)))
                running.add(task)
        except ConnectionClosed:
            pass
        finally:
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)

    async with serve(backend, "127.0.0.1", 0) as agent_server:
        agent_port = agent_server.sockets[0].getsockname()[1]

        async def auth(path, headers):
            handshakes.append((path, dict(headers)))
            if not urlsplit(path).path.endswith("/18092") or headers.get("Authorization") != f"Bearer {expected_key}":
                return 401, [], b"unauthorized"
            return None

        async def ingress(downstream, path):
            target = urlsplit(path).path.split("/")[1]
            async with connect(f"ws://127.0.0.1:{agent_port}/?target={target}") as upstream:
                async def copy(source, destination):
                    try:
                        async for frame in source:
                            await destination.send(frame)
                    except ConnectionClosed:
                        return

                pipes = [asyncio.create_task(copy(downstream, upstream)), asyncio.create_task(copy(upstream, downstream))]
                try:
                    await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for pipe in pipes:
                        pipe.cancel()
                    await asyncio.gather(*pipes, return_exceptions=True)

        async with serve(ingress, "127.0.0.1", 0, ssl=tls, process_request=auth) as proxy:
            port = proxy.sockets[0].getsockname()[1]
            monkeypatch.setenv("ADX_TEST_PLATFORM", expected_key)
            config = _config(monkeypatch, ingress_url=f"https://localhost:{port}")
            if restart_policy != 'default':
                config = replace(config, restart_policy=restart_policy)
            api = EnvironmentAPI(config.tenant)
            control = AdxControlClient(config, transport=httpx.MockTransport(api.handle))
            router = AdxRouterClient(config, control_client=control)
            router.test_api = api
            await router.connect("")
            try:
                yield router, requests, handshakes, targets
            finally:
                await router.disconnect()


def _request(user="alice", rid="request", action=""):
    return E2AEnvelope(request_id=rid, user_id=user, channel="web", method="chat.send", params={"action": action})


async def test_wss_proxy_isolates_users_reuses_connections_and_multiplexes_streams(tmp_path, monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    async with _network(tmp_path, monkeypatch) as (router, requests, handshakes, targets):
        responses = await asyncio.gather(*[
            router.send_request(_request(user, f"unary-{index}"))
            for index, user in enumerate(["alice", "bob", "alice", "alice"])
        ])
        assert [response.payload["user"] for response in responses] == ["alice", "bob", "alice", "alice"]

        async def stream(user):
            return [chunk async for chunk in router.send_request_stream(_request(user, "same-stream-id"))]

        streams = await asyncio.gather(stream("alice"), stream("bob"))
        for chunks in streams:
            assert [chunk.payload["index"] for chunk in chunks] == [0, 1, 2]
            assert chunks[-1].is_complete
        assert len(handshakes) == 2 and len(set(targets)) == 2
        assert len(router._ws_pool.clients) == 2
        for connection in router._ws_pool.clients.values():
            assert isinstance(connection, WebSocketConnection)
            assert not isinstance(connection, SouthboundAgentClient)
        assert all(headers["authorization"] == "Bearer platform-secret" for _, headers in handshakes)
        assert len(requests) == 6
        assert all(METADATA_KEY not in request["channel_context"] for request in requests)


@pytest.mark.parametrize("final", [False, True])
async def test_cancelled_waiter_does_not_abandon_wss_connections(tmp_path, monkeypatch, final):
    async with _network(tmp_path, monkeypatch) as (router, _, handshakes, _):
        for user in ("alice", "bob"):
            assert (await router.send_request(_request(user, user))).ok
        first, second = router._ws_pool.clients.values()
        sockets = [first._ws, second._ws]
        entered, release = asyncio.Event(), asyncio.Event()
        disconnect = first.disconnect

        async def blocked_disconnect():
            entered.set()
            await release.wait()
            await disconnect()

        monkeypatch.setattr(first, "disconnect", blocked_disconnect)
        registry_close = AsyncMock(wraps=router._registry.close)
        monkeypatch.setattr(router._registry, "close", registry_close)
        stop = router.shutdown if final else router.disconnect
        waiter = asyncio.create_task(stop())
        try:
            await asyncio.wait_for(entered.wait(), 3)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(waiter, 3)
            retry = asyncio.create_task(stop())
            await asyncio.sleep(0)
            assert not retry.done() and not router.server_ready
            assert not router._control.http.is_closed
            registry_close.assert_not_awaited()
            release.set()
            await asyncio.wait_for(retry, 3)
            assert all(ws.close_code is not None for ws in sockets)
            assert not first.server_ready and not second.server_ready
            assert router._control.http.is_closed
            registry_close.assert_awaited_once()
            assert len(handshakes) == 2
        finally:
            release.set()
            await stop()
            await asyncio.gather(disconnect(), second.disconnect())


async def test_managed_connection_delivers_push_separately_from_reply(tmp_path, monkeypatch):
    async with _network(tmp_path, monkeypatch) as (router, _, _, _):
        pushes = asyncio.Queue()
        router.set_server_push_handler(pushes.put)
        response = await router.send_request(_request(action="push"))
        assert response.ok and response.payload["user"] == "alice"
        assert (await asyncio.wait_for(pushes.get(), timeout=2))["request_id"] == "push"


def _enterprise_request(bot_id):
    envelope = _request(rid=bot_id)
    envelope.channel_context = {
        "routing": {"bot_id": bot_id},
        METADATA_KEY: [{"kind": "agent_template", "id": "untrusted"}],
    }
    return envelope


async def test_enterprise_managed_connection_refreshes_packages_for_each_request(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    packages = [{"kind": "agent_template", "id": "bound"}]
    lookups = []

    async def packages_for_bot(bot_id):
        lookups.append(bot_id)
        return {"bot-1": packages, "bot-2": []}[bot_id]

    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.experts.bound_packages.packages_for_bot", packages_for_bot,
    )

    async with _network(tmp_path, monkeypatch) as (router, requests, handshakes, _):
        health = _request(rid="health")
        health.channel = HEALTH_CHECK_CHANNEL_ID
        assert (await router.send_request(health)).ok
        assert not handshakes

        router._schedule_connect_warmup("alice")
        await asyncio.wait_for(router._warmup_tasks["alice"], timeout=5)
        assert len(handshakes) == 1
        assert len(router._ws_pool.clients) == 1
        warmed_connection, = router._ws_pool.clients.values()
        assert warmed_connection.server_ready
        assert not lookups and not requests

        assert (await router.send_request(_enterprise_request("bot-1"))).ok
        chunks = [chunk async for chunk in router.send_request_stream(_enterprise_request("bot-2"))]
        assert chunks[-1].is_complete
        assert len(handshakes) == 1
        assert list(router._ws_pool.clients.values()) == [warmed_connection]
        assert lookups == ["bot-1", "bot-2"]
        assert [req["channel_context"][METADATA_KEY] for req in requests] == [packages, []]


async def test_enterprise_package_lookup_timeout_sends_empty_packages(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    lookup = AsyncMock(side_effect=TimeoutError("bot binding lookup timed out"))
    monkeypatch.setattr("agent_gateway.enterprise.config.effective.db_queries.list_records", lookup)

    async with _network(tmp_path, monkeypatch) as (router, requests, handshakes, _):
        response = await router.send_request(_enterprise_request("bot-1"))
        chunks = [chunk async for chunk in router.send_request_stream(_enterprise_request("bot-2"))]

        assert response.ok and response.payload["user"] == "alice"
        assert [chunk.payload["index"] for chunk in chunks] == [0, 1, 2]
        assert chunks[-1].is_complete
        assert lookup.await_count == 2
        assert len(handshakes) == 1
        assert [req["channel_context"][METADATA_KEY] for req in requests] == [[], []]


@pytest.mark.parametrize('restart_policy', ['default', None])
async def test_real_stream_disconnect_is_not_replayed_and_next_call_reauthenticates(tmp_path, monkeypatch, restart_policy):
    async with _network(tmp_path, monkeypatch, restart_policy=restart_policy) as (router, requests, handshakes, targets):
        stream = router.send_request_stream(_request(rid="lost", action="drop"))
        assert (await anext(stream)).payload["index"] == 0
        failure = await asyncio.wait_for(anext(stream), timeout=3)
        assert failure.is_complete and failure.payload.get("error")
        await stream.aclose()
        assert [request["request_id"] for request in requests] == ["lost"]
        current = await router._agent_manager.get_agent('alice', 'jiuwenswarm')
        assert (current is None) == (restart_policy is None)
        assert (await router.send_request(_request(rid="next"))).ok
        assert len(router.test_api.creates) == (2 if restart_policy is None else 1)
        assert len(handshakes) == 2
        assert (targets[0] != targets[1]) == (restart_policy is None)
        if restart_policy is None:
            assert router.test_api.creates[0]['mounts'] == router.test_api.creates[1]['mounts']
        assert all(headers["authorization"] == "Bearer platform-secret" for _, headers in handshakes)


@pytest.mark.parametrize("failure", ["untrusted_ca", "invalid_key"])
async def test_tls_or_ingress_auth_failure_never_sends_business_requests(tmp_path, monkeypatch, failure):
    async with _network(tmp_path, monkeypatch) as (router, requests, _handshakes, targets):
        if failure == "untrusted_ca":
            monkeypatch.delenv("SSL_CERT_FILE")
            monkeypatch.setattr(
                'agent_gateway.extensions.agentos.agentos_router.router_client._WS_CONNECT_READY_TIMEOUT_SECONDS', 0.1,
            )
        config = router._config if failure == "untrusted_ca" else replace(router._config, token="wrong-key")
        api = EnvironmentAPI(config.tenant)
        rejected = AdxRouterClient(config, control_client=AdxControlClient(
            router._config, transport=httpx.MockTransport(api.handle)))
        await rejected.connect("")
        try:
            if failure == "invalid_key":
                with pytest.raises(InvalidHandshake):
                    await rejected.send_request(_request())
            else:
                assert not (await rejected.send_request(_request())).ok
            assert not rejected._ws_pool.clients
            assert not requests and not targets
        finally:
            await rejected.disconnect()
