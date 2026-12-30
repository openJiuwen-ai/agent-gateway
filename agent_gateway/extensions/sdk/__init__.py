"""Extension SDK exports; transport-specific contracts are lazy imports."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_APPLICATION_PLUGIN_MODULE = "agent_gateway.extensions.sdk.application_plugin"

_EXPORTS = {
    "PeerProvider": ("agent_gateway.extensions.sdk.peer", "PeerProvider"),
    "PeerScope": ("agent_gateway.extensions.sdk.peer", "PeerScope"),
    "PeerParty": ("agent_gateway.extensions.sdk.peer", "PeerParty"),
    "PeerRoute": ("agent_gateway.extensions.sdk.peer", "PeerRoute"),
    "PeerMessage": ("agent_gateway.extensions.sdk.peer", "PeerMessage"),
    "PeerPort": ("agent_gateway.extensions.sdk.peer", "PeerPort"),
    "PeerEnvelope": ("agent_gateway.extensions.sdk.peer", "PeerEnvelope"),
    "PeerInbound": ("agent_gateway.extensions.sdk.peer", "PeerInbound"),
    "PeerBindingError": ("agent_gateway.extensions.sdk.peer", "PeerBindingError"),
    "NotPublished": ("agent_gateway.extensions.sdk.peer", "NotPublished"),
    "AgentServerClientExtension": (
        "agent_gateway.extensions.sdk.agent_server_client",
        "AgentServerClientExtension",
    ),
    "ApplicationPluginExtension": (
        _APPLICATION_PLUGIN_MODULE,
        "ApplicationPluginExtension",
    ),
    "ApplicationPluginServices": (
        _APPLICATION_PLUGIN_MODULE,
        "ApplicationPluginServices",
    ),
    "FrontendContribution": (
        _APPLICATION_PLUGIN_MODULE,
        "FrontendContribution",
    ),
    "ManifestApplicationPlugin": (
        _APPLICATION_PLUGIN_MODULE,
        "ManifestApplicationPlugin",
    ),
    "WebSocketRouteContribution": (
        _APPLICATION_PLUGIN_MODULE,
        "WebSocketRouteContribution",
    ),
    "BaseExtension": ("agent_gateway.extensions.sdk.base", "BaseExtension"),
    "CryptoUtility": (
        "agent_gateway.extensions.sdk.crypto_utility",
        "CryptoUtility",
    ),
    "ThirdAgentExtension": (
        "agent_gateway.extensions.sdk.third_agent",
        "ThirdAgentExtension",
    ),
}


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(name)
    module_name, attribute = target
    value = getattr(import_module(module_name), attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))


__all__ = list(_EXPORTS)
