# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compile Peer SDK provider selections before application initialization."""
from copy import deepcopy

from agent_gateway.extensions.sdk.peer import PeerBindingError, PeerProvider, PeerScope
from .drivers.direct_ws import DirectWS
from .exchange import Exchange
from .identity import InternalPolicy, MutualTLS

KINDS = ("identity", "presence", "resolver", "key_resolver", "signer", "verifier",
         "protocol", "link_auth", "driver", "policy")


def builtins() -> dict:
    providers = (
        PeerProvider("driver", "direct-ws", DirectWS, frozenset({"bidirectional", "utf8", "tls-peer"})),
        PeerProvider("link_auth", "mtls", MutualTLS, frozenset({"mutual-tls"}), frozenset({"tls-peer"})),
        PeerProvider("policy", "internal", InternalPolicy),
    )
    return {(p.kind, p.name): p for p in providers}


class BindingCompiler:
    def __init__(self, providers, raw):
        config = deepcopy(raw)
        self.owner = config["owner"]
        domain = config["trust_domain"]
        self.protocol = config["protocol"]["id"]
        wire = config["protocol"]["wire"]
        config.setdefault("driver", {})
        config["driver"].setdefault("id", "direct-ws")
        config.setdefault("policy", {"id": "internal"})
        config.setdefault("link_auth", {"id": "mtls"})
        limits = config.get("limits", {})
        size, limit, ms = (limits.get("max_bytes", 1048576), limits.get("max_inflight", 128),
                           limits.get("deadline_ms", 10000))
        if (set(config) - set(KINDS) - {"owner", "trust_domain", "limits"}
                or set(limits) - {"max_bytes", "max_inflight", "deadline_ms"}
                or not all(type(n) is int and n > 0 for n in (size, limit, ms))
                or not 4096 <= size <= 1048576 or limit > 4096 or ms > 300000):
            raise ValueError("Invalid binding options or limits")
        driver = config["driver"]
        role, node, nodes = driver["role"], driver["node"], driver["peers"]
        if (not isinstance(nodes, dict) or not nodes or node in nodes
                or not all(isinstance(v, dict) for v in nodes.values())
                or not all(isinstance(v, str) and v.strip()
                           for v in (self.owner, domain, node, wire, self.protocol, role, *nodes))):
            raise ValueError("Invalid peer node configuration")
        self.scope = PeerScope(node, domain, self.protocol, wire, role, nodes, size, limit, ms/1000)
        self.selected = {}
        offers, needs = set(), set()
        for kind in KINDS:
            choice = config[kind]
            if isinstance(choice, str):
                choice = {"id": choice}
            provider = providers[kind, choice["id"]]
            offers.update(provider.provides)
            needs.update(provider.requires)
            self.selected[kind] = provider, choice
        if needs - offers:
            raise PeerBindingError("Missing provider capabilities: " + str(sorted(needs-offers)))

    def create(self, services):
        parts = {}
        for kind, (provider, options) in self.selected.items():
            part = provider.create(options, self.scope)
            if part is None:
                raise PeerBindingError(f"Provider {kind} did not create an instance")
            if hasattr(part, "attach"):
                part.attach(services.for_provider(kind) if hasattr(services, "for_provider") else services)
            parts[kind] = part
        return Exchange(self.scope, parts)
