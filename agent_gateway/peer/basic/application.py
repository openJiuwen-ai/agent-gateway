# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Opt-in, single-identity OPA mailbox on a loopback-only authenticated HTTP port."""
import asyncio
import hmac
import time
from collections import deque

from aiohttp import web

from agent_gateway.extensions.sdk.peer import NotPublished, PeerMessage
from .trust import StaticDirectory, file_bytes
from .wire import epoch, make_message, parse, require


class BasicPeer:
    def __init__(self, cfg):
        require(set(cfg) <= {"enabled", "local", "driver", "link_auth", "limits", "api"})
        api = cfg["api"]
        require(set(api) == {"port", "token_file"})
        self.token = file_bytes(api["token_file"]).strip()
        require(32 <= len(self.token) <= 256 and all(33 <= b < 127 for b in self.token))
        self.api_port = api["port"]
        require(type(self.api_port) is int and 1 <= self.api_port <= 65535)
        self.directory = StaticDirectory(cfg)
        self.port = self.directory.build_port(cfg)
        self.port.on_message(self.incoming)
        self.local = self.directory.local
        self.nodes = set()
        self.port.watch(self.link_changed)
        self.capacity = self.port.scope.limit
        self.inbox = deque()
        self.requests = {}
        self.sent = {}
        self.seen = {}
        self.replying = set()
        self.runner = None

    def link_changed(self, node, generation, up):
        if up:
            self.nodes.add(node)
        else:
            self.nodes.discard(node)

    async def start(self):
        app = web.Application(client_max_size=65536, middlewares=[self.authorize])
        app.router.add_get("/v1/peer/status", self.status, allow_head=False)
        app.router.add_post("/v1/peer/send", self.send)
        app.router.add_post("/v1/peer/receive", self.receive)
        app.router.add_post("/v1/peer/reply", self.reply)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        try:
            await self.port.start()
            await self.runner.setup()
            await web.TCPSite(self.runner, "127.0.0.1", self.api_port).start()
        except BaseException:
            await self.close()
            raise

    async def close(self):
        try:
            if self.runner:
                await self.runner.cleanup()
                self.runner = None
        finally:
            await self.port.close()

    @web.middleware
    async def authorize(self, request, handler):
        if ("Origin" in request.headers or request.query_string
                or not hmac.compare_digest(request.headers.get("Authorization", "").encode(), b"Bearer " + self.token)):
            raise web.HTTPUnauthorized()
        try:
            self.prune()
            return await handler(request)
        except NotPublished:
            return web.json_response({"error": "not_published"}, status=503)
        except (TimeoutError, ConnectionError):
            return web.json_response({"error": "delivery_unknown"}, status=504)
        except BufferError:
            return web.json_response({"error": "busy"}, status=429)
        except (ValueError, TypeError, KeyError, RecursionError):
            return web.json_response({"error": "invalid_request"}, status=400)

    def prune(self):
        now = time.time()
        for table in (self.sent, self.requests):
            for key, (_, msg) in list(table.items()):
                if epoch(msg["valid_until"]) <= now:
                    del table[key]
        self.seen = {key: value for key, value in self.seen.items() if value[0] > now}
        self.inbox = deque(row for row in self.inbox if epoch(row[1]["valid_until"]) > now)

    async def status(self, request):
        return web.json_response(dict(agent=self.local.subject, connected=sorted(self.nodes),
                                      queued=len(self.inbox), pending=len(self.sent)))

    async def receive(self, request):
        if not self.inbox:
            return web.Response(status=204)
        sender, msg = self.inbox.popleft()
        return web.json_response({"sender": sender, "message": msg})

    async def send(self, request):
        data = parse(await request.read())
        require(isinstance(data, dict) and set(data) == {"to", "text"})
        target = self.directory.targets.get(data["to"])
        if target is None:
            raise web.HTTPForbidden()
        self.prune()
        if len(self.sent) + len(self.inbox) >= self.capacity:
            raise BufferError()
        msg = make_message(self.local, target, data["text"], self.directory.private)
        key = msg["id"]
        self.sent[key] = target, msg
        rpc = dict(jsonrpc="2.0", id=key, method="opa.send", params=dict(message=msg))
        try:
            response = await self.port.call(self.local, target.subject, PeerMessage("request", key, rpc),
                                            deadline=asyncio.get_running_loop().time() + self.port.timeout)
        except (NotPublished, BufferError, ValueError):
            self.sent.pop(key, None)
            raise
        except (ConnectionError, TimeoutError):
            return web.json_response(dict(error="delivery_unknown", request_message_id=key), status=504)
        receipt = response["result"]
        if receipt != self.receipt(key):
            self.sent.pop(key, None)
            raise web.HTTPBadGateway()
        return web.json_response(dict(receipt=receipt, task=msg["task"], conversation_id=msg["conversation_id"]))

    async def reply(self, request):
        data = parse(await request.read())
        require(isinstance(data, dict) and set(data) == {"reply_to", "text"})
        key = data["reply_to"]
        self.prune()
        if key not in self.requests or key in self.replying:
            raise web.HTTPConflict()
        target, original = self.requests[key]
        msg = make_message(self.local, target, data["text"], self.directory.private, original)
        rpc = dict(jsonrpc="2.0", method="opa.event", params=dict(type="message", peer_seq=1, message=msg))
        self.replying.add(key)
        try:
            await self.port.send(self.local, target.subject, PeerMessage("event", None, rpc),
                                 deadline=asyncio.get_running_loop().time() + self.port.timeout)
            self.requests.pop(key, None)
        finally:
            self.replying.discard(key)
        return web.json_response(dict(status="sent", message_id=msg["id"]))

    @staticmethod
    def receipt(key):
        return dict(type="receipt", request_message_id=key, receipt="accepted", task_state="working")

    async def incoming(self, item):
        self.prune()
        rpc = item.message.body
        msg = rpc["params"]["message"]
        sender = item.sender
        if item.message.kind == "request":
            key = msg["id"]
            if key in self.seen:
                require(self.seen[key][1] == msg["sig"]["value"])
            else:
                # Reserve space for one result per outstanding outbound request.
                if (len(self.requests) >= self.capacity or len(self.inbox) + len(self.sent) >= self.capacity
                        or len(self.seen) >= max(4096, self.capacity * 32)):
                    raise BufferError("Mailbox full")
                self.seen[key] = epoch(msg["valid_until"]), msg["sig"]["value"]
                self.requests[key] = sender, msg
                self.inbox.append((sender.subject, msg))
            response = dict(jsonrpc="2.0", id=rpc["id"], result=self.receipt(key))
            await self.port.reply(item.reply_ref, PeerMessage("response", rpc["id"], response))
            return
        key = msg["reply_to"]
        target, original = self.sent[key]
        require(target == sender and original["task"] == msg["task"]
                and original["conversation_id"] == msg["conversation_id"])
        del self.sent[key]
        self.inbox.append((sender.subject, msg))
