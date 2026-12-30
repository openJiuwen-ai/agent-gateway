# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Static directory for a private Peer SDK binding. No global provider registration."""
import hashlib
import re
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from agent_gateway.extensions.sdk.peer import PeerParty, PeerProvider, PeerRoute
from .wire import TextCodec, require
from agent_gateway.extensions.sdk.peer import create_private_port


def file_bytes(name):
    path = Path(name)
    require(path.is_absolute())
    return path.read_bytes()


def party(cfg, node, public):
    subject = cfg["agent"]
    match = re.fullmatch(r"([a-z][a-z0-9.-]{0,62})/([a-z][a-z0-9-]{0,62})@([a-z0-9][a-z0-9.-]{0,252})", subject)
    version = cfg.get("version", 1)
    require(match and type(version) is int and 1 <= version <= 9007199254740991)
    raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return PeerParty(subject, match[3], match[2], version, node, hashlib.sha256(raw).hexdigest())


class StaticDirectory:
    def __init__(self, cfg):
        local = cfg["local"]
        self.private = serialization.load_pem_private_key(file_bytes(local["signing_key_file"]), password=None)
        require(isinstance(self.private, Ed25519PrivateKey))
        self.local = party(local, cfg["driver"]["node"], self.private.public_key())
        self.by_name = {}
        self.targets = {}
        self.keys = {}
        self.online = False
        for node, entry in cfg["driver"]["peers"].items():
            key = serialization.load_pem_public_key(file_bytes(entry["public_key_file"]))
            require(isinstance(key, Ed25519PublicKey))
            peer = party(entry, node, key)
            require(peer.domain == self.local.domain and peer.name != self.local.name
                    and peer.name not in self.by_name and peer.kid != self.local.kid
                    and all(p.kid != peer.kid for p in self.targets.values()))
            self.by_name[peer.name] = peer
            self.targets[peer.subject] = peer
            self.keys[peer.subject] = key

    def open(self):
        self.online = True

    def close(self):
        self.online = False

    def acquire(self, subject):
        if not self.online or subject != self.local.subject:
            raise PermissionError("Unavailable identity")
        return self.local

    def recipient(self, wire):
        if wire != self.local.wire:
            raise PermissionError("Wrong recipient or binding version")
        return self.acquire(self.local.subject)

    async def resolve(self, actor, target, *, inbound):
        peer = (self.by_name if inbound else self.targets).get(target)
        if peer is None or actor != self.local:
            raise PermissionError("No trusted route")
        return PeerRoute(peer, peer.route, (peer.kid,), time.time() + 310)

    async def lookup(self, local, remote, kid):
        if local != self.local or kid != remote.party.kid:
            raise PermissionError("Unknown signing key")
        return self.keys[remote.party.subject]

    async def sign(self, actor, data):
        require(actor == self.local)
        return self.private.sign(data)

    async def verify(self, key, data, signature):
        key.verify(signature, data)

    def build_port(self, config):
        driver, tls = config["driver"], config["link_auth"]
        require(driver.get("id", "direct-ws") == "direct-ws" and tls.get("id", "mtls") == "mtls")
        spec = dict(owner="builtin-basic", trust_domain=self.local.domain, driver=driver,
                    link_auth=dict(tls, id="mtls"), limits=config.get("limits", {}),
                    protocol=dict(id="opa", wire="legacy-frame-v3"))
        providers = [PeerProvider("protocol", "opa", lambda *_: TextCodec(self.keys))]
        for kind in ("identity", "presence", "resolver", "key_resolver", "signer", "verifier"):
            spec[kind] = "static"
            providers.append(PeerProvider(kind, "static", lambda *_: self))
        return create_private_port(spec, providers)
