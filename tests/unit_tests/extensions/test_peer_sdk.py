# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-only peer contracts. No external collaboration library required."""
from unittest.mock import Mock

import pytest

from agent_gateway.extensions.manager import ExtensionManager
from agent_gateway.extensions.registry import ExtensionRegistry
from agent_gateway.extensions.sdk import PeerBindingError, PeerProvider
from agent_gateway.extensions.sdk import peer


@pytest.mark.asyncio
async def test_empty_manager_without_peer_config(monkeypatch, tmp_path):
    monkeypatch.setattr("agent_gateway.extensions.manager.get_config",
                        lambda: {"extensions": {"include_package_extensions": False}})
    monkeypatch.setattr("agent_gateway.extensions.manager.get_application_plugins_dir", lambda: tmp_path)
    registry = ExtensionRegistry(Mock(), {}, Mock())
    manager = ExtensionManager(registry)
    await manager.load_all_extensions()
    assert manager.list_extensions() == []
    await manager.shutdown_all_extensions()
    await registry.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("settings", [
    {"peer_bindings": []}, {"peer_bindings": None}, {"peer_bindings": "bad"}, {"peer_bindings": {"x": {}}},
])
async def test_invalid_config(monkeypatch, settings):
    monkeypatch.setattr("agent_gateway.extensions.manager.get_config", lambda: {"extensions": settings})
    registry = ExtensionRegistry(Mock(), {}, Mock())
    with pytest.raises(PeerBindingError):
        await ExtensionManager(registry).load_all_extensions()
    await registry.aclose()


def test_provider_contract():
    registry = ExtensionRegistry(Mock(), {}, Mock())
    for invalid in (object(), PeerProvider("invalid", "example", Mock()),
                    PeerProvider("driver", "direct-ws", Mock())):
        with pytest.raises(PeerBindingError):
            registry.register_peer_provider(invalid)
    provider = PeerProvider("driver", "new", Mock())
    registry.register_peer_provider(provider)
    with pytest.raises(PeerBindingError):
        registry.register_peer_provider(provider)


def test_port_contract():
    for method in ("actor", "call", "reply", "send", "start", "close", "on_message", "watch"):
        assert callable(getattr(peer.PeerPort, method))
