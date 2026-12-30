# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Behavior regressions for the latest PR !1511 lifecycle and trust review."""
import asyncio
import hashlib
from dataclasses import replace
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from cryptography.exceptions import InvalidSignature

from agent_gateway.extensions import sdk
from agent_gateway.extensions.sdk.peer import NotPublished, PeerEnvelope, PeerParty, PeerRoute, PeerScope
from agent_gateway.peer.connections import LinkManager
from agent_gateway.peer.identity import InternalPolicy, MutualTLS, TrustPolicy
from agent_gateway.peer.pending import PendingTable
from agent_gateway.peer.routing import RoutePlanner


@pytest.fixture
def trust():
    local, remote = PeerParty("alice", "org", "a", 1, "a"), PeerParty("bob", "org", "b", 1, "b")
    policy = TrustPolicy(dict(identity=SimpleNamespace(acquire=Mock(return_value=local)),
                             signer=SimpleNamespace(sign=AsyncMock(return_value=b"signature")),
                             key_resolver=SimpleNamespace(lookup=AsyncMock(return_value="key")),
                             verifier=SimpleNamespace(verify=AsyncMock())), 1)
    route = PeerRoute(remote, "b", ("kid",), time() + 60)
    envelope = PeerEnvelope(remote.wire, local.wire, "kid", "frame", b"signed", b"signature", {})
    return policy, local, route, envelope


@pytest.fixture
def links():
    owner = SimpleNamespace(closed=False, rejected=0, incoming=AsyncMock(),
                            pending=PendingTable(2), notify=Mock())
    driver = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(), write=AsyncMock())
    manager = LinkManager(PeerScope("a", "org", "test", "v1", "custom", {"b": {}}, 4, 1, 1),
                          dict(driver=driver, link_auth=object()), owner)
    link = manager.opened("b", SimpleNamespace(closed=False, close=AsyncMock()), 4)
    return manager, link


def test_not_published_is_exported_from_the_public_sdk():
    assert sdk.NotPublished is NotPublished
    assert "NotPublished" in sdk.__all__ and "NotPublished" in dir(sdk)


def test_empty_tls_nodes_fail_before_certificate_loading():
    with pytest.raises(ValueError, match="unique"):
        MutualTLS({}, SimpleNamespace(nodes={}, role="listen"))


@pytest.mark.parametrize("expected,certificate", [("b", b"certificate"), ("unknown", b"certificate"),
                                                 ("b", b"wrong"), ("b", None)])
def test_tls_peer_pin_and_unknown_node_errors(expected, certificate):
    policy = MutualTLS.__new__(MutualTLS)
    policy.pins = {"b": hashlib.sha256(b"certificate").hexdigest()}
    transport = SimpleNamespace(get_extra_info=lambda name: SimpleNamespace(getpeercert=lambda **kwargs: certificate))
    if expected == "b" and certificate == b"certificate":
        policy.verify_peer(transport, expected)
    else:
        with pytest.raises(PermissionError, match="certificate"):
            policy.verify_peer(transport, expected)
    with pytest.raises(PermissionError):
        policy.verify_peer(None, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["lost", "replaced", "owner_closed", "socket_closed", "duplicate", "manager_closed"])
async def test_ready_ignores_stale_closed_and_duplicate_notifications(links, state):
    manager, link = links
    if state in ("lost", "replaced"):
        manager.lost(link)
        if state == "replaced":
            manager.opened("b", SimpleNamespace(closed=False, close=AsyncMock()), 4)
    elif state == "owner_closed":
        manager.owner.closed = True
    elif state == "socket_closed":
        link.socket.closed = True
    elif state == "duplicate":
        manager.ready(link)
    else:
        await manager.close()
    manager.owner.notify.reset_mock()
    manager.ready(link)
    manager.owner.notify.assert_not_called()
    assert manager.connected.is_set() is (state == "duplicate")
    assert link.live is (state == "duplicate")
    await manager.close()


@pytest.mark.asyncio
async def test_verified_envelope_uses_bound_key_and_signature(trust):
    policy, local, route, envelope = trust
    assert await policy.sign(local, SimpleNamespace(signed=b"signed")) == b"signature"
    policy.signer.sign.assert_awaited_once_with(local, b"signed")
    await policy.verify(local, route, envelope)
    policy.keys.lookup.assert_awaited_once_with(local, route, "kid")
    policy.verifier.verify.assert_awaited_once_with("key", b"signed", b"signature")
    policy.verifier.verify.side_effect = InvalidSignature
    with pytest.raises(InvalidSignature):
        await policy.verify(local, route, envelope)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [dict(sender=("other", 1)), dict(recipient=("other", 1)), dict(key_id="other")])
async def test_unbound_envelope_is_rejected_before_key_lookup(trust, change):
    policy, local, route, envelope = trust
    with pytest.raises(PermissionError, match="unbound"):
        await policy.verify(local, route, replace(envelope, **change))
    policy.keys.lookup.assert_not_awaited()
    policy.verifier.verify.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["before", "after"])
async def test_sign_rechecks_identity_before_and_after_await(trust, phase):
    policy, local, _, _ = trust
    changed = replace(local, version=2)
    if phase == "before":
        policy.identity.acquire.return_value = changed
    else:
        async def sign(actor, data):
            policy.identity.acquire.return_value = changed
            return b"signature"
        policy.signer.sign.side_effect = sign
    with pytest.raises(PermissionError, match="Identity changed"):
        await policy.sign(local, SimpleNamespace(signed=b"signed"))
    assert policy.signer.sign.await_count == (phase == "after")


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["keys", "verifier"])
async def test_verify_rechecks_identity_after_provider_await(trust, provider):
    policy, local, route, envelope = trust
    async def change(*args):
        policy.identity.acquire.return_value = replace(local, version=2)
        return "key"
    (policy.keys.lookup if provider == "keys" else policy.verifier.verify).side_effect = change
    with pytest.raises(PermissionError, match="Identity changed"):
        await policy.verify(local, route, envelope)


def test_replay_duplicate_capacity_and_expiry_with_mixed_ttls(trust, monkeypatch):
    policy, _, route, _ = trust
    clock = [0.0]
    monkeypatch.setattr("agent_gateway.peer.identity.monotonic", lambda: clock[0])
    policy.limit = 2
    policy.remember(route, "long", 100)
    policy.remember(route, "short", 1)
    with pytest.raises(PermissionError, match="Duplicate"):
        policy.remember(route, "long", 100)
    with pytest.raises(PermissionError, match="capacity"):
        policy.remember(route, "third", 1)
    clock[0] = 2
    policy.remember(route, "short", 1)
    assert policy.seen[(route.party, "long")] == 100
    assert policy.seen[(route.party, "short")] == 3


@pytest.mark.asyncio
async def test_receive_bounds_and_failed_task_accounting(links, caplog):
    manager, link = links
    started, release = asyncio.Event(), asyncio.Event()
    async def incoming(*args):
        started.set()
        await release.wait()
    manager.owner.incoming.side_effect = incoming
    assert not manager.received(link, b"12345")
    assert manager.received(link, b"1234")
    await asyncio.wait_for(started.wait(), 2)
    assert not manager.received(link, b"1")
    assert manager.owner.incoming.await_count == 1
    release.set()
    await asyncio.wait_for(asyncio.gather(*manager.jobs), 2)
    await asyncio.sleep(0)
    manager.owner.incoming.side_effect = RuntimeError("invalid frame")
    assert manager.received(link, b"1")
    await asyncio.wait_for(asyncio.gather(*manager.jobs, return_exceptions=True), 2)
    await asyncio.sleep(0)
    assert manager.owner.rejected == 1 and not manager.jobs
    assert "Rejected peer frame (RuntimeError)" in caplog.text
    manager.owner.closed = True
    assert not manager.received(link, b"1")
    await manager.close()


@pytest.mark.asyncio
async def test_close_cancels_dispatch_closes_socket_and_fails_pending(links):
    manager, link = links
    started, cancelled = asyncio.Event(), asyncio.Event()
    async def incoming(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    manager.owner.incoming.side_effect = incoming
    manager.ready(link)
    future = manager.owner.pending.reserve(link, "request", "local", "remote")
    assert manager.received(link, b"1")
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.wait_for(manager.close(), 2)
    with pytest.raises(ConnectionError, match="Link lost"):
        await future
    assert cancelled.is_set() and not manager.jobs and not manager.links
    assert not manager.connected.is_set()
    link.socket.close.assert_awaited_once_with(code=1001)
    manager.driver.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_inbound_route_and_untrusted_node_boundary():
    local, remote = PeerParty("alice", "org", "a", 1, "a"), PeerParty("bob", "org", "b", 1, "b")
    route = PeerRoute(remote, "b", (), time() + 60)
    resolver = SimpleNamespace(resolve=AsyncMock(return_value=route))
    planner = RoutePlanner(resolver, InternalPolicy({}, SimpleNamespace(domain="org")), {"b"})
    assert await planner.resolve(local, "b", inbound=True) == route
    resolver.resolve.assert_awaited_once_with(local, "b", inbound=True)
    resolver.resolve.return_value = replace(route, node="unknown")
    with pytest.raises(PermissionError, match="trusted node"):
        await planner.resolve(local, "b", inbound=True)
