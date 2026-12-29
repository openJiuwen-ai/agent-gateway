# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import AnonymousPrincipal, Rejected, ResolvedPrincipal
from agent_gateway.extensions_v2.business_runtime import register_business_events, run_business_handler

import pytest
from e2a.message import Message

from agent_gateway.channel_manager.protocol.ssh.config import proxy_config_from_dict
from agent_gateway.extensions.auth.ssh_key_registry import (
    KeyRegistry,
    KeyRegistryEntry,
)
from agent_gateway.channel_manager.protocol.ssh.server import ProxySSHServer, SSHProxy
from agent_gateway.channel_manager.protocol.ssh.ssh_connect import (
    SshAuthConfig,
    SshChannel,
    SshChannelConfig,
)


def test_ssh_channel_config_from_dict():
    conf = {
        "enabled": True,
        "listen_host": "127.0.0.1",
        "listen_port": 3333,
        "relay_timeout_sec": 120,
    }
    cfg = SshChannelConfig.from_dict(conf)
    assert cfg.enabled is True
    assert cfg.listen_port == 3333
    assert cfg.relay_timeout_sec == 120.0
    assert cfg.auth.enabled is False
    assert cfg.auth.ephemeral_key_ttl_sec == 300.0

    proxy = cfg.to_proxy_config()
    assert proxy.listen_host == "127.0.0.1"
    assert proxy.listen_port == 3333


def test_ssh_channel_config_parses_auth_block():
    cfg = SshChannelConfig.from_dict(
        {
            "enabled": True,
            "auth": {
                "enabled": True,
                "ephemeral_key_ttl_sec": 120,
                "ephemeral_key_type": "ssh-ed25519",
                "cleanup_interval_sec": 30,
            },
        }
    )
    assert cfg.auth.enabled is True
    assert cfg.auth.ephemeral_key_ttl_sec == 120.0
    assert cfg.auth.ephemeral_key_type == "ssh-ed25519"
    assert cfg.auth.cleanup_interval_sec == 30.0


def test_proxy_config_from_dict_sets_default_host_key_path():
    proxy = proxy_config_from_dict({"listen_port": 2222})
    assert proxy.host_key_path.endswith("ssh_host_key")


def test_key_registry_lookup_and_expiry():
    registry = KeyRegistry()
    now = time.time()
    registry.register(
        KeyRegistryEntry(
            fingerprint="SHA256:alive",
            user_id="u1",
            username="u1",
            source="tui_switch",
            session_id="sess-1",
            expires_at=now + 60,
            created_at=now,
        )
    )
    registry.register(
        KeyRegistryEntry(
            fingerprint="SHA256:expired",
            user_id="u2",
            username="u2",
            source="tui_switch",
            session_id="sess-2",
            expires_at=now - 1,
            created_at=now - 10,
        )
    )

    alive = registry.lookup("SHA256:alive")
    assert alive is not None
    assert alive.user_id == "u1"
    assert registry.lookup("SHA256:expired") is None
    assert registry.lookup("SHA256:missing") is None


def test_key_registry_cleanup_expired():
    registry = KeyRegistry()
    now = time.time()
    registry.register(
        KeyRegistryEntry(
            fingerprint="SHA256:keep",
            user_id="u1",
            username="u1",
            source="tui_switch",
            session_id=None,
            expires_at=None,
            created_at=now,
        )
    )
    registry.register(
        KeyRegistryEntry(
            fingerprint="SHA256:drop",
            user_id="u2",
            username="u2",
            source="tui_switch",
            session_id="s",
            expires_at=now - 5,
            created_at=now - 10,
        )
    )
    assert registry.cleanup_expired() == 1
    assert registry.lookup("SHA256:keep") is not None
    assert registry.lookup("SHA256:drop") is None


def test_proxy_auth_disabled_accepts_any_key_and_password():
    server = ProxySSHServer(
        proxy_config_from_dict({}),
        key_registry=KeyRegistry(),
        auth_enabled=False,
    )
    key = SimpleNamespace(get_fingerprint=lambda: "SHA256:anything")
    assert server.password_auth_supported() is True
    assert server.validate_public_key("alice", key) is True
    assert server.validate_password("alice", "secret") is True
    assert server.authenticated_entry is None


def test_proxy_auth_enabled_rejects_unregistered_key():
    registry = KeyRegistry()
    server = ProxySSHServer(
        proxy_config_from_dict({}),
        key_registry=registry,
        auth_enabled=True,
    )
    key = SimpleNamespace(get_fingerprint=lambda: "SHA256:unknown")
    assert server.password_auth_supported() is False
    assert server.validate_public_key("alice", key) is False
    assert server.validate_password("alice", "secret") is False
    assert server.authenticated_entry is None


def test_proxy_auth_enabled_accepts_registered_key():
    registry = KeyRegistry()
    now = time.time()
    registry.register(
        KeyRegistryEntry(
            fingerprint="SHA256:ok",
            user_id="user-42",
            username="user-42",
            source="tui_switch",
            session_id="sess-1",
            expires_at=now + 60,
            created_at=now,
        )
    )
    server = ProxySSHServer(
        proxy_config_from_dict({}),
        key_registry=registry,
        auth_enabled=True,
    )
    key = SimpleNamespace(get_fingerprint=lambda: "SHA256:ok")
    assert server.validate_public_key("user-42", key) is True
    assert server.authenticated_entry is not None
    assert server.authenticated_entry.user_id == "user-42"


def test_proxy_auth_enabled_rejects_registered_key_for_different_username():
    registry = KeyRegistry()
    now = time.time()
    registry.register(
        KeyRegistryEntry(
            fingerprint="SHA256:ok",
            user_id="user-a",
            username="user-a",
            source="tui_switch",
            session_id="sess-1",
            expires_at=now + 60,
            created_at=now,
        )
    )
    server = ProxySSHServer(
        proxy_config_from_dict({}),
        key_registry=registry,
        auth_enabled=True,
    )
    key = SimpleNamespace(get_fingerprint=lambda: "SHA256:ok")

    assert server.validate_public_key("user-b", key) is False
    assert server.authenticated_entry is None


@pytest.mark.asyncio
async def test_ssh_proxy_excludes_sha1_from_key_exchange_and_macs(monkeypatch, tmp_path):
    asyncssh = pytest.importorskip("asyncssh")
    create_server = AsyncMock()
    monkeypatch.setattr(asyncssh, "create_server", create_server)
    proxy = SSHProxy(proxy_config_from_dict({"host_key_path": str(tmp_path / "host_key")}))
    await proxy.start()

    # Expand the actual server options against the installed AsyncSSH defaults.
    options = asyncssh.SSHServerConnectionOptions(**create_server.await_args.kwargs)
    assert b"curve25519-sha256" in options.kex_algs
    assert b"hmac-sha2-256" in options.mac_algs
    assert not any(b"sha1" in alg for alg in options.kex_algs)
    assert not any(b"sha1" in alg for alg in options.mac_algs)


@pytest.mark.asyncio
async def test_handle_ssh_client_uses_authenticated_identity(monkeypatch):
    asyncssh = pytest.importorskip("asyncssh")

    registry = KeyRegistry()
    now = time.time()
    registry.register(
        KeyRegistryEntry(
            fingerprint="SHA256:ok",
            user_id="auth-user",
            username="auth-user",
            source="tui_switch",
            session_id="sess-1",
            expires_at=now + 60,
            created_at=now,
        )
    )
    proxy_server = ProxySSHServer(
        proxy_config_from_dict({}),
        key_registry=registry,
        auth_enabled=True,
    )
    key = SimpleNamespace(get_fingerprint=lambda: "SHA256:ok")
    assert proxy_server.validate_public_key("auth-user", key) is True

    captured: dict = {}

    async def register_session(**kwargs):
        captured["register"] = kwargs

    async def submit_relay(session_id, metadata):
        captured["session_id"] = session_id
        captured["metadata"] = metadata

    async def wait_relay_done(session_id):
        del session_id
        return 0

    async def unregister_session(session_id):
        captured["unregistered"] = session_id

    hooks = SimpleNamespace(
        register_session=register_session,
        submit_relay=submit_relay,
        wait_relay_done=wait_relay_done,
        unregister_session=unregister_session,
    )
    proxy = SSHProxy(
        proxy_config_from_dict({}),
        agent_hooks=hooks,
        key_registry=registry,
        auth_enabled=True,
    )

    conn = SimpleNamespace(get_extra_info=lambda name: proxy_server if name == "proxy_auth" else None)
    channel = SimpleNamespace(get_connection=lambda: conn)
    process = SimpleNamespace(
        channel=channel,
        get_extra_info=lambda name: "ssh-name" if name == "username" else None,
        subsystem=None,
        command=None,
        stdout=SimpleNamespace(write=lambda data: None),
        exit=lambda code: None,
    )

    # Avoid depending on asyncssh.Error path; keep exception type available.
    monkeypatch.setattr(
        "agent_gateway.channel_manager.protocol.ssh.server.asyncssh",
        asyncssh,
        raising=False,
    )
    await proxy._handle_ssh_client(process)

    assert captured["metadata"]["user_id"] == "auth-user"
    assert captured["metadata"]["username"] == "auth-user"
    assert captured["metadata"]["auth_source"] == "tui_switch"
    assert captured["register"]["username"] == "auth-user"


def test_issue_ephemeral_key_registers_fingerprint():
    asyncssh = pytest.importorskip("asyncssh")

    channel = SshChannel(
        SshChannelConfig(
            enabled=True,
            auth=SshAuthConfig(enabled=True, ephemeral_key_ttl_sec=120),
        ),
        router=SimpleNamespace(),
        key_registry=KeyRegistry(),
    )
    private_key = channel.issue_ephemeral_key(
        user_id="u1",
        username="u1",
        session_id="sess-9",
        ttl_sec=120,
    )
    assert "BEGIN OPENSSH PRIVATE KEY" in private_key
    assert "END OPENSSH PRIVATE KEY" in private_key

    loaded = asyncssh.import_private_key(private_key.encode("utf-8"))
    fingerprint = loaded.get_fingerprint()
    entry = channel.key_registry.lookup(fingerprint)
    assert entry is not None
    assert entry.user_id == "u1"
    assert entry.source == "tui_switch"
    assert entry.session_id == "sess-9"


@pytest.mark.asyncio
async def test_send_accepts_routing_target_keyword():
    channel = SshChannel(
        SshChannelConfig(enabled=True),
        router=SimpleNamespace(),
        key_registry=KeyRegistry(),
    )
    msg = Message(
        id="ssh_out_1",
        type="res",
        channel_id="ssh",
        session_id="sess-1",
        params={},
        timestamp=time.time(),
        ok=True,
    )
    # SessionDispatcher fans out with ``routing_target=``; the PTY relay
    # channel ignores the payload but must accept the keyword.
    await channel.send(msg, routing_target=SimpleNamespace(intent="private"))


@pytest.mark.asyncio
async def test_submit_relay_uses_metadata_user_id():
    channel = SshChannel(
        SshChannelConfig(enabled=True),
        router=SimpleNamespace(),
        key_registry=KeyRegistry(),
    )
    process = SimpleNamespace(stdout=SimpleNamespace(write=lambda data: None))
    await channel._register_session(
        session_id="ssh_abc",
        process=process,
        username="auth-user",
        client_addr="127.0.0.1:1",
    )
    seen: list = []

    def on_message(msg):
        seen.append(msg)

    channel.on_message(on_message)
    await channel._submit_relay(
        "ssh_abc",
        {
            "username": "auth-user",
            "user_id": "auth-user",
            "auth_source": "tui_switch",
        },
    )
    assert len(seen) == 1
    assert seen[0].user_id == "auth-user"




@pytest.fixture
def ssh_entry(monkeypatch):
    pytest.importorskip("asyncssh")
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    server = ProxySSHServer(proxy_config_from_dict({}))
    server.client_username = "claimed-user"
    hooks = SimpleNamespace(
        register_session=AsyncMock(), unregister_session=AsyncMock(),
        submit_relay=AsyncMock(), wait_relay_done=AsyncMock(return_value=0),
    )
    conn = SimpleNamespace(get_extra_info=lambda name: server if name == "proxy_auth" else None)
    process = SimpleNamespace(
        channel=SimpleNamespace(get_connection=lambda: conn),
        get_extra_info=lambda name: {"username": "wire-user", "peername": ("127.0.0.1", 123)}.get(name),
        subsystem=None, command="agent shell", stdout=SimpleNamespace(write=Mock()), exit=Mock(),
    )
    return SSHProxy(proxy_config_from_dict({}), agent_hooks=hooks), server, process, hooks


async def _install_ssh_handlers(monkeypatch, handlers):
    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    for name, handler in handlers.items():
        def wrap(callback):
            async def guarded(event, ops, next_handler):
                return await run_business_handler(callback, SimpleNamespace(_released=False), event, ops, next_handler)
            return guarded
        bus.register_event_handler(name, wrap(handler), {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


@pytest.mark.asyncio
@pytest.mark.parametrize("authenticated", [False, True])
async def test_ssh_boundaries_next_preserves_identity_before_registration(monkeypatch, ssh_entry, authenticated):
    proxy, server, process, hooks = ssh_entry
    if authenticated:
        server.authenticated_entry = KeyRegistryEntry(
            fingerprint="SHA256:verified", user_id="native-id", username="native-name",
            source="tui_switch", session_id=None, expires_at=None, created_at=time.time(),
        )
    order = []

    async def identity(event, ops, next_handler):
        order.append("identity")
        hooks.register_session.assert_not_awaited()
        assert event.event_input.context.protocol == "ssh"
        assert "process" not in event.event_input.hint
        return await next_handler(event)

    async def admission(event, ops, next_handler):
        order.append("admission")
        hooks.register_session.assert_not_awaited()
        assert event.event_input.context.principal_id == ("native-id" if authenticated else "wire-user")
        assert event.event_input.context.provenance == ("authenticated" if authenticated else "claimed")
        return await next_handler(event)

    await _install_ssh_handlers(monkeypatch, {
        "gateway.identity_resolve": identity, "gateway.admission_decide": admission,
    })
    await proxy._handle_ssh_client(process)
    assert order == ["identity", "admission"]
    metadata = hooks.submit_relay.await_args.args[1]
    assert metadata["user_id"] == ("native-id" if authenticated else "wire-user")
    assert metadata["username"] == ("native-name" if authenticated else "wire-user")
    assert metadata["auth_source"] == ("tui_switch" if authenticated else "none")
    assert metadata["command"] == "agent shell"
    hooks.register_session.assert_awaited_once()
    hooks.unregister_session.assert_awaited_once_with(metadata["ssh_session_id"])
    process.exit.assert_called_once_with(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("anonymous", [False, True])
async def test_ssh_identity_takeover_consumes_final_principal(monkeypatch, ssh_entry, anonymous):
    proxy, server, process, hooks = ssh_entry
    server.authenticated_entry = KeyRegistryEntry(
        fingerprint="SHA256:verified", user_id="old-id", username="old-name",
        source="tui_switch", session_id=None, expires_at=None, created_at=time.time(),
    )

    async def identity(event, ops, next_handler):
        return AnonymousPrincipal() if anonymous else ResolvedPrincipal(
            "mapped-id", attributes={"username": "mapped-name", "auth_source": "tui_switch"},
        )

    async def admission(event, ops, next_handler):
        context = event.event_input.context
        assert context.principal_id == (None if anonymous else "mapped-id")
        assert context.provenance == ("anonymous" if anonymous else "extension")
        return await next_handler(event)

    await _install_ssh_handlers(monkeypatch, {
        "gateway.identity_resolve": identity, "gateway.admission_decide": admission,
    })
    await proxy._handle_ssh_client(process)
    metadata = hooks.submit_relay.await_args.args[1]
    assert metadata["user_id"] == ("unknown" if anonymous else "mapped-id")
    assert metadata["username"] == ("unknown" if anonymous else "mapped-name")
    assert metadata["auth_source"] == ("none" if anonymous else "extension")
    assert hooks.register_session.await_args.kwargs["username"] == metadata["username"]
    assert server.authenticated_entry.user_id == "old-id"


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["gateway.identity_resolve", "gateway.admission_decide"])
@pytest.mark.parametrize("raises", [False, True])
async def test_ssh_rejection_or_handler_error_has_no_resource_side_effects(monkeypatch, ssh_entry, boundary, raises):
    proxy, server, process, hooks = ssh_entry

    async def deny(event, ops, next_handler):
        if raises:
            raise RuntimeError("handler failed")
        return Rejected("FORBIDDEN", "denied")

    await _install_ssh_handlers(monkeypatch, {boundary: deny})
    await proxy._handle_ssh_client(process)
    hooks.register_session.assert_not_awaited()
    hooks.submit_relay.assert_not_awaited()
    hooks.wait_relay_done.assert_not_awaited()
    hooks.unregister_session.assert_not_awaited()
    process.exit.assert_called_once_with(1)


@pytest.mark.asyncio
async def test_ssh_boundary_exception_does_not_unregister_unregistered_session(monkeypatch, ssh_entry):
    proxy, server, process, hooks = ssh_entry
    monkeypatch.setattr(
        "agent_gateway.channel_manager.protocol.ssh.server.invoke_business",
        AsyncMock(side_effect=RuntimeError("boundary failed")),
    )
    await proxy._handle_ssh_client(process)
    hooks.register_session.assert_not_awaited()
    hooks.submit_relay.assert_not_awaited()
    hooks.unregister_session.assert_not_awaited()
    process.exit.assert_called_once_with(1)


@pytest.mark.asyncio
async def test_ssh_failed_registration_does_not_unregister(monkeypatch, ssh_entry):
    proxy, server, process, hooks = ssh_entry
    hooks.register_session.side_effect = RuntimeError("registration failed")
    await proxy._handle_ssh_client(process)
    hooks.submit_relay.assert_not_awaited()
    hooks.unregister_session.assert_not_awaited()
    process.exit.assert_called_once_with(1)


@pytest.mark.asyncio
async def test_ssh_relay_failure_unregisters_registered_session(ssh_entry):
    proxy, server, process, hooks = ssh_entry
    hooks.submit_relay.side_effect = RuntimeError("relay failed")
    await proxy._handle_ssh_client(process)
    session_id = hooks.register_session.await_args.kwargs["session_id"]
    hooks.unregister_session.assert_awaited_once_with(session_id)
    hooks.wait_relay_done.assert_not_awaited()
    process.exit.assert_called_once_with(1)


