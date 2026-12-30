# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real WSS transport and private SDK assembly with a small test protocol."""
import asyncio
import json
import socket
from pathlib import Path
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes

from agent_gateway.extensions.sdk.peer import (
    PeerEnvelope, PeerMessage, PeerParty, PeerProvider, PeerRoute, create_private_port,
)


def unused_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def fingerprint(certificate):
    return x509.load_pem_x509_certificate(Path(certificate.cert).read_bytes()).fingerprint(hashes.SHA256()).hex()


class Codec:
    replay_window = 1

    def prepare(self, local, remote, message):
        data = dict(sender=local.wire, recipient=remote.wire, frame=uuid4().hex,
                    kind=message.kind, request_id=message.request_id, body=message.body)
        return SimpleNamespace(signed=json.dumps(data).encode())

    def seal(self, prepared, signature):
        return prepared.signed

    def inspect(self, data):
        frame = json.loads(data)
        return PeerEnvelope(tuple(frame["sender"]), tuple(frame["recipient"]), "kid",
                            frame["frame"], data, b"test-signature", frame)

    def decode_verified(self, envelope, sender, recipient):
        data = envelope.body
        return PeerMessage(data["kind"], data["request_id"], data["body"])


def private_peer(node, remote_node, role, url, pki, certificate, remote_certificate, *, bad_pin=False):
    local = PeerParty(node, "test", node, 1, node, "kid")
    remote = PeerParty(remote_node, "test", remote_node, 1, remote_node, "kid")
    identity = SimpleNamespace(acquire=lambda subject: local, recipient=lambda wire: local)
    parts = dict(
        identity=identity, presence=SimpleNamespace(open=Mock(), close=Mock()),
        resolver=SimpleNamespace(resolve=AsyncMock(return_value=PeerRoute(remote, remote_node, ("kid",), time() + 60))),
        key_resolver=SimpleNamespace(lookup=AsyncMock(return_value=object())),
        signer=SimpleNamespace(sign=AsyncMock(return_value=b"test-signature")),
        verifier=SimpleNamespace(verify=AsyncMock()), protocol=Codec(),
    )
    providers = [PeerProvider(kind, "test", lambda opts, scope, part=part: part)
                 for kind, part in parts.items()]
    pin = "f" * 64 if bad_pin else fingerprint(remote_certificate)
    driver = dict(id="direct-ws", node=node, role=role, url=url, backoff=0.05,
                  peers={remote_node: dict(url=url, sha256=pin)})
    spec = {kind: "test" for kind in parts}
    spec.update(owner="test", trust_domain="test", protocol=dict(id="test", wire="v1"),
                driver=driver, link_auth=dict(id="mtls", ca_file=pki.ca,
                                             cert_file=certificate.cert, key_file=certificate.key),
                limits=dict(deadline_ms=3000))
    return create_private_port(spec, providers), local


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_pin", [False, True])
async def test_sdk_assembles_real_wss_sink_auth_and_exchange(pki, bad_pin):
    a_cert, b_cert = pki.issue("peer-a"), pki.issue("peer-b")
    listen_port = unused_port()
    url = f"wss://127.0.0.1:{listen_port}/peer"
    server, a = private_peer("a", "b", "listen", url, pki, a_cert, b_cert)
    client, b = private_peer("b", "a", "connect", url, pki, b_cert, a_cert, bad_pin=bad_pin)
    events = asyncio.Queue()

    async def handle(item):
        if item.message.kind == "request":
            await server.reply(item.reply_ref, PeerMessage("response", item.message.request_id, {"answer": "pong"}))

    async def receive(item):
        await events.put(item.message.body)

    server.on_message(handle)
    client.on_message(receive)
    try:
        await server.start()
        await client.start()
        async with asyncio.timeout(6):
            if bad_pin:
                while "a" not in client.links.driver.rejected:
                    await asyncio.sleep(0.02)
                assert not client.connected.is_set()
            else:
                await client.connected.wait()
                await server.connected.wait()
                response = await client.call(b, "a", PeerMessage("request", "ping", {}),
                                             deadline=asyncio.get_running_loop().time() + 3)
                assert response == {"answer": "pong"}
                await server.send(a, "b", PeerMessage("event", None, {"notice": "ready"}),
                                  deadline=asyncio.get_running_loop().time() + 3)
                assert await events.get() == {"notice": "ready"}
                assert not client.pending.items
    finally:
        await client.close()
        await server.close()
    assert client.closed and server.closed
    assert not client.links.jobs and not server.links.jobs
    with pytest.raises(OSError):
        reader, writer = await asyncio.open_connection("127.0.0.1", listen_port)
        writer.close()
        await writer.wait_closed()
