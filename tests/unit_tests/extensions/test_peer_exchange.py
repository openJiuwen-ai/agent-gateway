# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Peer SDK must work without importing OPA or making network calls."""
import asyncio
from dataclasses import replace
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.extensions.registry import ExtensionRegistry
from agent_gateway.extensions.sdk.peer import (
    NotPublished, PeerBindingError, PeerMessage, PeerParty, PeerProvider, PeerRoute,
)
from agent_gateway.peer.pending import PendingTable
from agent_gateway.peer.routing import RoutePlanner

ALICE = PeerParty("alice", "org", "a", 1, "local", "kid")
BOB = PeerParty("bob", "org", "b", 2, "remote")


def setup_registry():
    registry = ExtensionRegistry(Mock(), {}, Mock())
    app = SimpleNamespace(plugin_id="example")
    registry.register_application_plugin(app)
    route = PeerRoute(BOB, "b", ("kid",), time()+60)
    parts = dict(
        protocol=SimpleNamespace(prepare=lambda *args: SimpleNamespace(signed=b"body"),
                                 seal=lambda frame, sig: b"signed-" + sig),
        identity=SimpleNamespace(acquire=lambda subject: ALICE),
        signer=SimpleNamespace(sign=AsyncMock(return_value=b"local")),
        resolver=SimpleNamespace(resolve=AsyncMock(return_value=route)),
        driver=SimpleNamespace(start=AsyncMock(), stop=AsyncMock(), write=AsyncMock()),
        link_auth=object(), presence=SimpleNamespace(open=Mock(), close=Mock()),
        verifier=object(), key_resolver=object())
    for kind, value in parts.items():
        registry.register_peer_provider(PeerProvider(kind, "demo", lambda opts, scope, instance=value: instance))
    spec = {key: "demo" for key in parts}
    spec.update(owner="example", trust_domain="org", protocol=dict(id="demo", wire="v1"),
                driver=dict(id="demo", node="a", role="custom", peers={"b": {}}))
    return registry, app, spec, parts


@pytest.mark.asyncio
async def test_owner_once_substitution_and_revocation():
    registry, app, spec, parts = setup_registry()
    other = SimpleNamespace(sign=AsyncMock(return_value=b"other"))
    registry.register_peer_provider(PeerProvider("signer", "remote", lambda options, scope: other))
    lookup = SimpleNamespace(resolve=AsyncMock(return_value=PeerRoute(BOB, "b", ("kid",), time()+60)))
    registry.register_peer_provider(PeerProvider("resolver", "directory", lambda options, scope: lookup))
    second = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(), write=AsyncMock())
    registry.register_peer_provider(PeerProvider("driver", "second", lambda options, scope: second))
    other_spec = dict(spec, signer="remote", resolver="directory", driver=dict(spec["driver"], id="second"))
    registry.prepare_peer_bindings({"one": spec, "two": other_spec})
    with pytest.raises(PeerBindingError):
        registry.bind_peer(SimpleNamespace(plugin_id="example"), "one", "demo")
    with pytest.raises(PeerBindingError):
        registry.bind_peer(app, "one", "other")
    one = registry.bind_peer(app, "one", "demo")
    with pytest.raises(PeerBindingError):
        registry.bind_peer(app, "one", "demo")
    with pytest.raises(PeerBindingError):
        registry.check_peer_bindings()
    two = registry.bind_peer(app, "two", "demo")
    registry.check_peer_bindings()
    event = PeerMessage("event", None, {})
    for port in (one, two):
        port.on_message(AsyncMock())
        await port.start()
        ws = SimpleNamespace(closed=False, close=AsyncMock())
        link = port.links.opened("b", ws, 4096)
        port.links.ready(link)
        await port.send(ALICE, "bob", event, deadline=asyncio.get_running_loop().time()+1)
    assert parts["driver"].write.await_args.args[1] == b"signed-local"
    assert second.write.await_args.args[1] == b"signed-other"
    lookup.resolve.assert_awaited_once()
    other.sign.assert_awaited_once()
    await one.close()
    assert not two.closed
    with pytest.raises(NotPublished):
        await one.send(ALICE, "bob", event, deadline=asyncio.get_running_loop().time()+1)
    await registry.aclose()
    assert two.closed


@pytest.mark.asyncio
async def test_unknown_delivery_is_never_retried_and_waiter_removed():
    registry, app, spec, parts = setup_registry()
    registry.prepare_peer_bindings({"one": spec})
    port = registry.bind_peer(app, "one", "demo")
    port.on_message(AsyncMock())
    await port.start()
    ws = SimpleNamespace(closed=False, close=AsyncMock())
    link = port.links.opened("b", ws, 4096)
    port.links.ready(link)
    parts["driver"].write.side_effect = OSError("uncertain")
    with pytest.raises(ConnectionError):
        await port.call(ALICE, "bob", PeerMessage("request", 42, {}), deadline=asyncio.get_running_loop().time()+1)
    assert not port.pending.items
    parts["driver"].write.assert_awaited_once()
    await registry.aclose()


@pytest.mark.asyncio
async def test_stale_lease_and_switched_target_denied():
    check = SimpleNamespace(check=Mock())
    resolver = SimpleNamespace(resolve=AsyncMock())
    planner = RoutePlanner(resolver, check, ["b"])
    route = PeerRoute(BOB, "b", (), time()+60)
    for value in (replace(route, expires_at=time()-10), replace(route, node="other"), replace(route, party=ALICE)):
        resolver.resolve.return_value = value
        with pytest.raises(PermissionError):
            await planner.resolve(ALICE, "bob")


@pytest.mark.asyncio
async def test_wrong_link_or_version_cannot_complete_pending():
    pending = PendingTable(2)
    link, other = object(), object()
    reply = pending.reserve(link, "42", ALICE, BOB)
    assert not pending.complete(other, "42", ALICE, BOB, "wrong link")
    assert not pending.complete(link, "42", ALICE, replace(BOB, version=3), "stale")
    assert not reply.done()
    pending.lost(link)
    with pytest.raises(ConnectionError):
        await reply
    assert not pending.items


@pytest.mark.asyncio
async def test_missing_capabilities_or_invalid_factory_fail_closed():
    registry, _, spec, _ = setup_registry()
    with pytest.raises(PeerBindingError):
        registry.register_peer_provider(PeerProvider("signer", "x", None))
    registry.register_peer_provider(PeerProvider("signer", "x", Mock(), requires=frozenset({"missing"})))
    with pytest.raises(PeerBindingError):
        registry.prepare_peer_bindings({"invalid": dict(spec, signer="x")})
    await registry.aclose()


@pytest.mark.parametrize("pins", [{"b": {}}, {"b": {"sha256": "invalid"}},
                                   {"b": {"sha256": "1"*64}, "c": {"sha256": "1"*64}}])
def test_mtls_requires_unique_node_pins(pins):
    from agent_gateway.peer.identity import MutualTLS
    with pytest.raises(ValueError, match="unique"):
        MutualTLS({}, SimpleNamespace(nodes=pins))


@pytest.mark.asyncio
async def test_driver_instance_cannot_be_shared():
    registry, app, spec, parts = setup_registry()
    registry.prepare_peer_bindings({"one": spec, "two": spec})
    port = registry.bind_peer(app, "one", "demo")
    port.on_message(AsyncMock())
    await port.start()
    with pytest.raises(PeerBindingError):
        registry.bind_peer(app, "two", "demo")
    await registry.aclose()
    parts["driver"].stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_second_binding_does_not_leave_a_claimable_port():
    registry, app, spec, _ = setup_registry()
    with pytest.raises(PeerBindingError):
        registry.prepare_peer_bindings({"one": spec, "bad": {}})
    with pytest.raises(PeerBindingError):
        registry.bind_peer(app, "one", "demo")
    registry.prepare_peer_bindings({"one": spec})
    registry.bind_peer(app, "one", "demo")
    await registry.aclose()
