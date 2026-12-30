# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Call the public SDK factory rather than only importing it."""
import asyncio
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.extensions.sdk.peer import (
    PeerBindingError, PeerMessage, PeerParty, PeerProvider, PeerRoute, create_private_port,
)


def components():
    local = PeerParty("alice", "org", "a", 1, "a")
    remote = PeerParty("bob", "org", "b", 1, "b")
    parts = dict(
        identity=SimpleNamespace(acquire=lambda subject: local),
        presence=SimpleNamespace(open=lambda: None, close=lambda: None),
        resolver=SimpleNamespace(resolve=AsyncMock(return_value=PeerRoute(remote, "b", (), time() + 60))),
        key_resolver=object(), signer=SimpleNamespace(sign=AsyncMock(return_value=b"signature")),
        verifier=object(), link_auth=object(),
        protocol=SimpleNamespace(prepare=lambda *args: SimpleNamespace(signed=b"body"),
                                 seal=lambda prepared, signature: b"sealed-" + signature),
        driver=SimpleNamespace(start=AsyncMock(), stop=AsyncMock(), write=AsyncMock()),
    )
    providers = [PeerProvider(kind, "demo", lambda opts, scope, part=part: part)
                 for kind, part in parts.items()]
    spec = {kind: "demo" for kind in parts}
    spec.update(owner="app", trust_domain="org", protocol=dict(id="demo", wire="v1"),
                driver=dict(id="demo", node="a", role="custom", peers={"b": {}}))
    return local, parts, providers, spec


def test_public_factory_reaches_binding_validation():
    with pytest.raises(KeyError):
        create_private_port({}, [])


@pytest.mark.asyncio
async def test_private_port_assembles_and_sends_without_an_application_registry():
    local, parts, providers, spec = components()
    port = create_private_port(spec, providers)
    port.on_message(AsyncMock())
    try:
        await port.start()
        parts["driver"].start.assert_awaited_once_with(port.links, parts["link_auth"])
        socket = SimpleNamespace(closed=False, close=AsyncMock())
        port.links.ready(port.links.opened("b", socket, 4096))
        await port.send(local, "bob", PeerMessage("event", None, {}),
                        deadline=asyncio.get_running_loop().time() + 1)
        parts["driver"].write.assert_awaited_once_with(socket, b"sealed-signature")
    finally:
        await port.close()
    assert port.closed
    parts["driver"].stop.assert_awaited_once()


def test_private_factory_rejects_duplicate_builtin_providers():
    with pytest.raises(PeerBindingError, match="Duplicate"):
        create_private_port({}, [PeerProvider("driver", "direct-ws", lambda *args: None)])


@pytest.mark.asyncio
async def test_private_factory_can_select_the_builtin_direct_ws_driver():
    from agent_gateway.peer.drivers.direct_ws import DirectWS

    _, parts, providers, spec = components()
    providers = [provider for provider in providers if provider.kind != "driver"]
    spec["driver"] = dict(id="direct-ws", node="a", role="listen", peers={"b": {}},
                          url="wss://127.0.0.1:9443/peer")
    port = create_private_port(spec, providers)
    assert isinstance(port.links.driver, DirectWS)
    assert port.links.auth is parts["link_auth"]
    await port.close()
