# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Check the manager's BasicPeer import through a configured, real listener."""
import socket
from pathlib import Path
from unittest.mock import Mock

import aiohttp
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_gateway.extensions.manager import ExtensionManager
from agent_gateway.extensions.registry import ExtensionRegistry


def unused_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@pytest.mark.asyncio
async def test_configured_manager_can_construct_start_and_close_basic_peer(pki, tmp_path, monkeypatch):
    local, remote = pki.issue("basic-local"), pki.issue("basic-remote")
    local_signer, remote_signer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    private, public, token = tmp_path / "signer.pem", tmp_path / "remote.pem", tmp_path / "token"
    private.write_bytes(local_signer.private_bytes(serialization.Encoding.PEM,
                        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public.write_bytes(remote_signer.public_key().public_bytes(serialization.Encoding.PEM,
                       serialization.PublicFormat.SubjectPublicKeyInfo))
    token.write_bytes(b"t" * 48)
    fingerprint = x509.load_pem_x509_certificate(Path(remote.cert).read_bytes()).fingerprint(hashes.SHA256()).hex()
    api_port, wss_port = unused_port(), unused_port()
    basic = dict(enabled=True, local=dict(agent="alice/east@lab.test", signing_key_file=str(private)),
                 driver=dict(node="east", role="listen", url=f"wss://127.0.0.1:{wss_port}/peer",
                             peers={"west": dict(agent="bob/west@lab.test", sha256=fingerprint,
                                                public_key_file=str(public))}),
                 link_auth=dict(ca_file=pki.ca, cert_file=local.cert, key_file=local.key),
                 api=dict(port=api_port, token_file=str(token)))
    config = dict(extensions=dict(include_package_extensions=False, basic_peer=basic))
    monkeypatch.setattr("agent_gateway.extensions.manager.get_config", lambda: config)
    plugins = tmp_path / "plugins"
    monkeypatch.setattr("agent_gateway.extensions.manager.get_application_plugins_dir", lambda: plugins)
    registry = ExtensionRegistry(Mock(), config, Mock())
    manager = ExtensionManager(registry)
    try:
        await manager.load_all_extensions()
        assert manager.basic_peer is not None
        async with aiohttp.ClientSession() as client:
            async with client.get(f"http://127.0.0.1:{api_port}/v1/peer/status",
                                  headers={"Authorization": "Bearer " + "t" * 48}) as response:
                assert response.status == 200
                assert await response.json() == dict(agent="alice/east@lab.test", connected=[], queued=0, pending=0)
    finally:
        await manager.shutdown_all_extensions()
        await registry.aclose()
    assert manager.basic_peer is None
    for port in (api_port, wss_port):
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", port)) != 0
