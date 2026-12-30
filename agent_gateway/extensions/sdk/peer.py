# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Peer ports and providers for Gateway hosts. No application dependencies."""
import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


class PeerBindingError(RuntimeError):
    """A configured peer binding could not be assembled safely."""


class NotPublished(Exception):
    """The driver knows the message did not reach a subscriber."""


@dataclass(frozen=True)
class PeerProvider:
    kind: str
    name: str
    create: Callable
    provides: frozenset[str] = frozenset()
    requires: frozenset[str] = frozenset()


@dataclass(frozen=True)
class PeerScope:
    node: str
    domain: str
    protocol: str
    wire: str
    role: str
    nodes: dict
    size: int
    limit: int
    timeout: float


@dataclass(frozen=True)
class PeerParty:
    subject: str
    domain: str
    name: str
    version: int
    route: str
    kid: str = ""

    @property
    def wire(self) -> tuple[str, int]:
        return self.name, self.version


@dataclass(frozen=True)
class PeerRoute:
    party: PeerParty
    node: str
    keys: tuple[str, ...]
    expires_at: float


@dataclass(frozen=True)
class PeerEnvelope:
    sender: tuple[str, int]
    recipient: tuple[str, int]
    key_id: str
    frame_id: str
    signed: bytes
    signature: bytes
    body: object


@dataclass(frozen=True)
class PeerMessage:
    kind: str
    request_id: str | int | None
    body: object


@dataclass(frozen=True)
class PeerInbound:
    local: PeerParty
    sender: PeerParty
    message: PeerMessage
    reply_ref: object | None


class PeerPort(Protocol):
    connected: asyncio.Event
    timeout: float
    def actor(self, subject: str) -> PeerParty: ...
    def on_message(self, handler: Callable) -> None: ...
    def watch(self, handler: Callable) -> Callable: ...
    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def call(self, actor: PeerParty, target: str, request: PeerMessage, *, deadline: float) -> object: ...
    async def send(self, actor: PeerParty, target: str, event: PeerMessage, *, deadline: float) -> None: ...
    async def reply(self, reply_ref: object, message: PeerMessage) -> None: ...


def create_private_port(spec: dict, providers: list[PeerProvider], services=None) -> PeerPort:
    """Compile one isolated port without mutating the application registry."""
    from agent_gateway.peer.bindings import BindingCompiler, builtins

    available = builtins()
    for provider in providers:
        key = provider.kind, provider.name
        if key in available:
            raise PeerBindingError(f"Duplicate private provider: {key}")
        available[key] = provider
    return BindingCompiler(available, spec).create(services)
