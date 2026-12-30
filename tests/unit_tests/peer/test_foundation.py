# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the SDK foundation without a binding compiler or transport driver."""
import ast
import importlib.util
from dataclasses import replace
from pathlib import Path
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.extensions import sdk
from agent_gateway.extensions.sdk.peer import NotPublished, PeerParty, PeerRoute, PeerScope
from agent_gateway.peer.connections import LinkManager
from agent_gateway.peer.identity import InternalPolicy, MutualTLS
from agent_gateway.peer.pending import PendingTable
from agent_gateway.peer.routing import RoutePlanner


def test_peer_internal_imports_include_available_lazy_dependencies():
    import agent_gateway.peer as peer
    from agent_gateway.extensions.sdk import peer as contracts

    directory = Path(peer.__file__).resolve().parent
    root = directory.parents[1]
    assembly = [root / "agent_gateway" / "extensions" / name
                for name in ("manager.py", "registry.py", "loader.py")]
    for source in [*directory.rglob("*.py"), Path(contracts.__file__), *assembly]:
        package = ".".join(source.relative_to(root).with_suffix("").parts[:-1])
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            if node.level:
                target = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
            elif node.module and node.module.startswith("agent_gateway."):
                target = node.module
            else:
                continue
            try:
                found = importlib.util.find_spec(target)
            except ModuleNotFoundError:
                found = None
            assert found is not None, f"{source.name}:{node.lineno} requires missing {target}"


def test_sdk_contract_exports_are_available():
    for name in ("PeerProvider", "PeerScope", "PeerParty", "PeerRoute", "PeerMessage",
                 "PeerPort", "PeerEnvelope", "PeerInbound", "PeerBindingError"):
        assert getattr(sdk, name).__module__ == "agent_gateway.extensions.sdk.peer"


@pytest.mark.parametrize("nodes", [{"b": {}}, {"b": {"sha256": "bad"}},
                                  {"b": {"sha256": "1" * 64}, "c": {"sha256": "1" * 64}}])
def test_certificate_pin_validation_does_not_need_a_driver(nodes):
    with pytest.raises(ValueError, match="unique"):
        MutualTLS({}, SimpleNamespace(nodes=nodes))


@pytest.mark.asyncio
async def test_route_policy_and_request_correlation_are_usable():
    local = PeerParty("alice", "org", "a", 1, "a")
    remote = PeerParty("bob", "org", "b", 1, "b")
    route = PeerRoute(remote, "b", (), time() + 60)
    resolver = SimpleNamespace(resolve=AsyncMock(return_value=route))
    planner = RoutePlanner(resolver, InternalPolicy({}, SimpleNamespace(domain="org")), {"b"})
    assert await planner.resolve(local, "bob") == route
    resolver.resolve.return_value = replace(route, expires_at=time() - 1)
    with pytest.raises(PermissionError, match="Expired"):
        await planner.resolve(local, "bob")
    table = PendingTable(1)
    link = object()
    future = table.reserve(link, "request", local, remote)
    assert not table.complete(object(), "request", local, remote, "wrong link")
    assert not table.complete(link, "request", local, replace(remote, version=2), "stale")
    assert table.complete(link, "request", local, remote, "received")
    assert await future == "received"
    table.discard(link, "request")
    assert not table.items


@pytest.mark.asyncio
async def test_link_manager_supplies_driver_lifecycle_and_rejects_stale_links():
    scope = PeerScope("a", "org", "demo", "v1", "custom", {"b": {}}, 4096, 2, 1)
    driver = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(), write=AsyncMock())
    auth = object()
    owner = SimpleNamespace(closed=False, pending=PendingTable(2), notify=Mock())
    links = LinkManager(scope, {"driver": driver, "link_auth": auth}, owner)
    await links.start()
    driver.start.assert_awaited_once_with(links, auth)
    socket = SimpleNamespace(closed=False, close=AsyncMock())
    link = links.opened("b", socket, 4096)
    links.ready(link)
    assert links.get("b") is link
    await links.write(link, b"payload", lambda: None)
    driver.write.assert_awaited_once_with(socket, b"payload")
    links.lost(link)
    with pytest.raises(NotPublished):
        links.check(link)
    await links.close()
    driver.stop.assert_awaited_once()
