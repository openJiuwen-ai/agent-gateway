# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Identity selection, independent signer and verification providers."""
import hashlib
import re
import ssl
from time import monotonic
from collections import OrderedDict


class MutualTLS:
    def __init__(self, cfg: dict, context):
        self.pins = {name: node.get("sha256") for name, node in context.nodes.items()}
        if (not self.pins or not all(isinstance(pin, str) and re.fullmatch("[0-9a-f]{64}", pin) for pin in self.pins.values())
                or len(set(self.pins.values())) != len(self.pins)):
            raise ValueError("Mutual TLS requires a unique SHA-256 certificate pin for each node")
        purpose = ssl.Purpose.CLIENT_AUTH if context.role == "listen" else ssl.Purpose.SERVER_AUTH
        self.tls = ssl.create_default_context(purpose, cafile=cfg["ca_file"])
        self.tls.verify_mode = ssl.CERT_REQUIRED
        self.tls.hostname_checks_common_name = False
        self.tls.load_cert_chain(cfg["cert_file"], cfg["key_file"])

    def verify_peer(self, transport, expected: str) -> None:
        tls = transport.get_extra_info("ssl_object") if transport else None
        certificate = tls.getpeercert(binary_form=True) if tls else None
        pin = self.pins.get(expected)
        if not pin or not certificate or hashlib.sha256(certificate).hexdigest() != pin:
            raise PermissionError("Unexpected peer certificate")


class InternalPolicy:
    def __init__(self, cfg: dict, context):
        if cfg.get("require_message_signature", True) is not True:
            raise ValueError("Message authentication is mandatory")
        self.domain = context.domain

    def check(self, actor, route) -> None:
        if actor.domain != self.domain or route.party.domain != self.domain:
            raise PermissionError("Cross-domain delivery denied")


class TrustPolicy:
    def __init__(self, parts: dict, limit: int):
        self.identity = parts["identity"]
        self.keys = parts["key_resolver"]
        self.signer = parts["signer"]
        self.verifier = parts["verifier"]
        self.seen = OrderedDict()
        self.limit = max(4096, limit * 32)

    def current(self, actor) -> None:
        if self.identity.acquire(actor.subject) != actor:
            raise PermissionError("Identity changed during exchange")

    async def sign(self, actor, prepared):
        self.current(actor)
        signature = await self.signer.sign(actor, prepared.signed)
        self.current(actor)
        return signature

    async def verify(self, local, remote, envelope) -> None:
        if (envelope.sender != remote.party.wire or envelope.recipient != local.wire
                or envelope.key_id not in remote.keys):
            raise PermissionError("Sender, recipient or key is unbound")
        key = await self.keys.lookup(local, remote, envelope.key_id)
        await self.verifier.verify(key, envelope.signed, envelope.signature)
        self.current(local)

    def remember(self, remote, token: str, seconds: float) -> None:
        now = monotonic()
        for previous, expires_at in list(self.seen.items()):
            if expires_at <= now:
                del self.seen[previous]
        key = (remote.party, token)
        if key in self.seen:
            raise PermissionError("Duplicate frame")
        if len(self.seen) >= self.limit:
            raise PermissionError("Replay window at capacity")
        self.seen[key] = now + seconds
