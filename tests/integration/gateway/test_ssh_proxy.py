# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the inbound Gateway SSH listener with a registered client key."""

import time
from pathlib import Path

import pytest

from agent_gateway.channel_manager.protocol.ssh.config import ProxyConfig
from agent_gateway.channel_manager.protocol.ssh.server import SSHProxy
from agent_gateway.extensions.auth.ssh_key_registry import KeyRegistry, KeyRegistryEntry


@pytest.mark.asyncio
async def test_ssh_proxy_accepts_modern_client_with_existing_host_key(tmp_path: Path) -> None:
    asyncssh = pytest.importorskip("asyncssh")
    host_key = asyncssh.generate_private_key("ssh-rsa", key_size=2048)
    host_key_path = tmp_path / "host_key"
    host_key.write_private_key(str(host_key_path))
    client_key = asyncssh.generate_private_key("ssh-ed25519")
    registry = KeyRegistry()
    registry.register(
        KeyRegistryEntry(
            fingerprint=client_key.get_fingerprint(),
            user_id="alice",
            username="alice",
            source="tui_switch",
            session_id="test-session",
            expires_at=None,
            created_at=time.time(),
        )
    )
    config = ProxyConfig(listen_host="127.0.0.1", listen_port=0, host_key_path=str(host_key_path))
    proxy = SSHProxy(config, key_registry=registry, auth_enabled=True)
    await proxy.start()
    try:
        async with asyncssh.connect(
            config.listen_host,
            proxy._server.get_port(),
            username="alice",
            client_keys=[client_key],
            known_hosts=([host_key.convert_to_public()], [], []),
            config=None,
            agent_path=None,
            connect_timeout=5,
            kex_algs=["curve25519-sha256"],
            # Select a non-AEAD cipher so the MAC is negotiated separately.
            encryption_algs=["aes128-ctr"],
            mac_algs=["hmac-sha2-256"],
        ) as conn:
            assert conn.get_extra_info("send_mac") == "hmac-sha2-256"
            assert conn.get_extra_info("recv_mac") == "hmac-sha2-256"
    finally:
        await proxy.stop()
