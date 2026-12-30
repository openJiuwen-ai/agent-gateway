# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The Peer SDK exchange enforces the trust sequence for every configured protocol."""
import asyncio
import logging
from collections import Counter

from agent_gateway.extensions.sdk.peer import (
    NotPublished, PeerInbound, PeerMessage, PeerParty, PeerRoute,
)
from .connections import LinkManager
from .identity import TrustPolicy
from .pending import PendingTable
from .routing import RoutePlanner


class Exchange:
    def __init__(self, scope, parts):
        self.scope = scope
        self.codec = parts["protocol"]
        self.trust = TrustPolicy(parts, scope.limit)
        self.presence = parts["presence"]
        self.routes = RoutePlanner(parts["resolver"], parts["policy"], scope.nodes)
        self.pending = PendingTable(scope.limit)
        self.links = LinkManager(scope, parts, self)
        self.connected = self.links.connected
        self.closed = self.running = False
        self.handler = None
        self.listeners = set()
        self.replies = {}
        self.rejected = self.writes = 0
        self.timeout = scope.timeout
        self.counts = Counter()

    def on_message(self, handler) -> None:
        if self.closed or self.handler or not callable(handler):
            raise RuntimeError("Peer port unavailable or already subscribed")
        self.handler = handler

    def watch(self, handler):
        if self.closed:
            raise RuntimeError("Port closed")
        self.listeners.add(handler)
        return lambda: self.listeners.discard(handler)

    def notify(self, node, generation, up) -> None:
        for handler in tuple(self.listeners):
            try:
                handler(node, generation, up)
            except Exception:
                logging.getLogger(__name__).warning("Peer state listener failed")

    async def start(self) -> None:
        if self.closed or self.handler is None:
            raise RuntimeError("Need a live subscriber before starting")
        if self.running:
            return
        self.running = True
        try:
            self.presence.open()
            self.published = True
            await self.links.start()
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            if self.running:
                await self.links.close()
        finally:
            self.running = False
            if hasattr(self, "published"):
                self.presence.close()
            self.listeners.clear()
            self.handler = None
            self.replies.clear()

    def actor(self, subject: str) -> PeerParty:
        if self.closed or not self.running:
            raise NotPublished("Peer port is not active")
        return self.trust.identity.acquire(subject)

    async def call(self, actor, target, request: PeerMessage, *, deadline: float):
        if request.kind != "request" or type(request.request_id) not in (int, str):
            raise ValueError("Request requires correlation")
        return await self._out(actor, target, request, deadline)

    async def send(self, actor, target, event: PeerMessage, *, deadline: float) -> None:
        if event.kind != "event" or event.request_id is not None:
            raise ValueError("Expected an uncorrelated event")
        await self._out(actor, target, event, deadline)

    async def _out(self, actor, target, message, deadline):
        if not self.running or self.closed or self.writes >= self.scope.limit:
            raise NotPublished("Port offline or full")
        self.writes += 1
        future = None
        try:
            async with asyncio.timeout_at(deadline):
                self.trust.current(actor)
                route = await self.routes.resolve(actor, target)
                link = self.links.get(route.node)
                body = await self._encode(actor, route, message)
                self.links.check(link)
                if message.kind == "request":
                    future = self.pending.reserve(link, message.request_id, actor, route.party)
                await self._publish(link, actor, route, message, body)
                if future is not None:
                    return await future
        finally:
            if future is not None:
                self.pending.discard(link, message.request_id)
            self.writes -= 1

    async def _encode(self, actor, route, message):
        prepared = self.codec.prepare(actor, route.party, message)
        signature = await self.trust.sign(actor, prepared)
        return self.codec.seal(prepared, signature)

    async def _publish(self, link, actor, route, message, body):
        def validate():
            self.trust.current(actor)
            self.routes.check(actor, route)
        await self.links.write(link, body, validate)
        self.counts["sent_" + message.kind] += 1

    async def reply(self, reply_ref, message: PeerMessage) -> None:
        link, local, original, request_id = self.replies.pop(reply_ref)
        if message.kind != "response" or message.request_id != request_id:
            raise PermissionError("Reply does not match original request")
        self.links.check(link)
        route = await self.routes.resolve(local, original.subject)
        if route.node != link.node or route.party != original:
            raise NotPublished("Reply target changed")
        body = await self._encode(local, route, message)
        await self._publish(link, local, route, message, body)

    async def incoming(self, link, data: bytes) -> None:
        async with asyncio.timeout(self.scope.timeout):
            self.links.check(link)
            env = self.codec.inspect(data)
            local = self.trust.identity.recipient(env.recipient)
            route = await self.routes.resolve(local, env.sender[0], inbound=True)
            if route.node != link.node:
                raise PermissionError("Message identity does not belong to TLS peer")
            await self.trust.verify(local, route, env)
            self.links.check(link)
            self.routes.check(local, route)
            message = self.codec.decode_verified(env, route.party, local)
            self.trust.remember(route, env.frame_id, self.codec.replay_window)
            key = message.request_id
            self.counts["received_" + message.kind] += 1
            if message.kind == "response":
                if not self.pending.complete(link, key, local, route.party, message.body):
                    raise PermissionError("Uncorrelated response")
                return
            if message.kind not in ("request", "event"):
                raise ValueError("Unsupported message")
            ref = object() if message.kind == "request" else None
            if ref:
                self.replies[ref] = link, local, route.party, key
            try:
                await self.handler(PeerInbound(local, route.party, message, ref))
            finally:
                self.replies.pop(ref, None)
