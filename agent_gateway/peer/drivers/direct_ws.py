# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""One authenticated WSS stream per remote node. No redirects, proxy or cookie sharing."""
import asyncio
import json
import logging
from random import uniform
from uuid import uuid4
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from agent_gateway.extensions.sdk.peer import NotPublished

log = logging.getLogger(__name__)
SUBPROTOCOL = "gateway-peer-v2"


def endpoint(url: str):
    parsed = urlsplit(url)
    if (parsed.scheme != "wss" or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or parsed.port == 0 or any(c.isspace() for c in url)
            or any(c in url for c in "{}")):
        raise ValueError("An approved WSS endpoint is required")
    return parsed


async def refuse_redirect(*args):
    raise PermissionError("WSS redirects are forbidden")


class DirectWS:
    def __init__(self, options: dict, scope):
        if scope.role not in ("connect", "listen"):
            raise ValueError("Direct WebSocket requires connect or listen")
        self.scope = scope
        self.runner = self.http = None
        self.connectors = []
        self.handshakes = set()
        self.rejected = set()
        self.active = False
        self.backoff = float(options.get("backoff", 1))
        if not 0 < self.backoff <= 30:
            raise ValueError("Invalid reconnect interval")
        if scope.role == "listen":
            self.address = endpoint(options["url"])
        else:
            for node in scope.nodes.values():
                endpoint(node["url"])

    def greeting(self, kind, remote, cid, size):
        ctx = self.scope
        return dict(type=kind, link_version=2, domain=ctx.domain, node_id=ctx.node,
                    peer_node_id=remote, protocol=ctx.protocol, wire_version=ctx.wire,
                    connection_id=cid, max_frame=size)

    async def handshake(self, socket, transport, remote):
        ctx = self.scope
        if remote:
            self.auth.verify_peer(transport, remote)
            cid = uuid4().hex
            await socket.send_json(self.greeting("HELLO", remote, cid, ctx.size))
        packet = await socket.receive()
        if packet.type != aiohttp.WSMsgType.TEXT or len(packet.data) > 4096:
            raise ValueError("Invalid handshake")
        offer = json.loads(packet.data)
        if not isinstance(offer, dict):
            raise ValueError("Bad handshake")
        peer, size = offer["node_id"], offer["max_frame"]
        code = offer["connection_id"]
        if (peer not in ctx.nodes or not isinstance(code, str) or len(code) != 32
                or type(size) is not int or not 1 <= size <= 1048576):
            raise PermissionError("Unsupported peer")
        kind = "ACCEPT" if remote else "HELLO"
        if offer != dict(self.greeting(kind, peer, code, size), node_id=peer, peer_node_id=ctx.node):
            raise PermissionError("Incompatible peer or wire version")
        if remote:
            if remote != peer or cid != code or size > ctx.size:
                raise PermissionError("Mismatched ACCEPT")
        else:
            self.auth.verify_peer(transport, peer)
            size = min(size, ctx.size)
        return peer, code, size

    async def exchange(self, socket, transport, remote=None):
        task = asyncio.current_task()
        self.handshakes.add(task)
        try:
            async with asyncio.timeout(self.scope.timeout):
                peer, cid, size = await self.handshake(socket, transport, remote)
                if not self.active:
                    return
                link = self.sink.opened(peer, socket, size)
        finally:
            self.handshakes.discard(task)
        try:
            if not remote:
                await socket.send_json(self.greeting("ACCEPT", peer, cid, size))
            self.sink.ready(link)
            async for frame in socket:
                if frame.type != aiohttp.WSMsgType.TEXT or not self.sink.received(link, frame.data.encode()):
                    await socket.close(code=1008)
                    break
        finally:
            self.sink.lost(link)

    async def accept(self, request):
        if (not self.active or "Origin" in request.headers or request.query_string
                or len(self.handshakes) >= self.scope.limit):
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(protocols=(SUBPROTOCOL,), heartbeat=20,
                                   max_msg_size=self.scope.size+1, compress=False)
        if ws.can_prepare(request).protocol != SUBPROTOCOL:
            raise web.HTTPBadRequest()
        await ws.prepare(request)
        try:
            await self.exchange(ws, request.transport)
        except (ValueError, KeyError, TypeError, OSError, aiohttp.ClientError):
            await ws.close(code=1008)
        finally:
            await ws.close()
        return ws

    async def connect(self, node: str, url: str) -> None:
        delay = self.backoff
        while self.active:
            try:
                async with asyncio.timeout(self.scope.timeout):
                    ws = await self.http.ws_connect(url, ssl=self.auth.tls, protocols=(SUBPROTOCOL,),
                                                    heartbeat=20, max_msg_size=self.scope.size+1)
                async with ws:
                    if ws.protocol != SUBPROTOCOL:
                        raise PermissionError("Missing peer subprotocol")
                    connection = ws._response.connection
                    if not connection or not connection.transport:
                        raise ConnectionError("Connection closed during upgrade")
                    await self.exchange(ws, connection.transport, node)
                    delay = self.backoff
            except (PermissionError, aiohttp.ClientSSLError, KeyError, TypeError, ValueError):
                self.rejected.add(node)
                log.warning("Peer identity or handshake rejected")
                return
            except (aiohttp.ClientError, OSError):
                log.debug("Peer unavailable")
            await asyncio.sleep(uniform(delay / 2, delay))
            delay = min(30, delay*2)

    async def start(self, sink, auth) -> None:
        self.sink, self.auth, self.active = sink, auth, True
        if self.scope.role == "listen":
            address = self.address
            app = web.Application()
            app.router.add_get(address.path or "/", self.accept, allow_head=False)
            self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=self.scope.timeout)
            await self.runner.setup()
            await web.TCPSite(self.runner, address.hostname, address.port or 443, ssl_context=auth.tls).start()
        else:
            trace = aiohttp.TraceConfig()
            trace.on_request_redirect.append(refuse_redirect)
            self.http = aiohttp.ClientSession(trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
                                              trace_configs=[trace])
            self.connectors = [asyncio.create_task(self.connect(n, v["url"])) for n, v in self.scope.nodes.items()]

    async def write(self, socket, body: bytes) -> None:
        if socket.closed:
            raise NotPublished("Socket already closed")
        await socket.send_str(body.decode("utf-8"))

    async def stop(self) -> None:
        self.active = False
        tasks = [*self.connectors, *self.handshakes]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.http:
            await self.http.close()
        if self.runner:
            await self.runner.cleanup()
