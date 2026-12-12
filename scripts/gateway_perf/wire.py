# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Northbound load clients for Gateway's WebSocket and HTTP/SSE endpoints."""

import asyncio
import json
from contextlib import AsyncExitStack
from dataclasses import dataclass
from time import monotonic_ns

import httpx
import websockets
from websockets.exceptions import ConnectionClosed

from .measure import Delivery, Sample


@dataclass(frozen=True)
class Lane:
    session: str
    user: str
    target: int
    token: str = ""


class Clients:
    def __init__(self, url: str, lanes: list[Lane], *, http_connections: int, timeout: float):
        self.url = url.rstrip("/")
        self.lanes = lanes
        self.timeout = timeout
        self.http_connections = http_connections
        self.sockets = {}
        self.stack = AsyncExitStack()
        self.http = None

    async def __aenter__(self):
        if self.http_connections:
            limits = httpx.Limits(max_connections=self.http_connections,
                                  max_keepalive_connections=self.http_connections, keepalive_expiry=None)
            self.http = await self.stack.enter_async_context(httpx.AsyncClient(
                limits=limits, trust_env=False, timeout=None,
            ))
        return self

    async def __aexit__(self, *exc):
        await self.stack.__aexit__(*exc)

    async def _connect(self, lane: Lane):
        headers = {"X-User-Id": lane.user}
        if lane.token:
            headers["Authorization"] = f"Bearer {lane.token}"
        socket = await self.stack.enter_async_context(websockets.connect(
            self.url, additional_headers=headers, open_timeout=self.timeout,
            compression=None, close_timeout=1,
        ))
        self.sockets[lane.session] = socket
        return socket

    async def prepare(self):
        if not self.http:
            for lane in self.lanes:
                await self._connect(lane)

    async def send(self, lane: Lane, tag: str, request_size: int, chunks: int, size: int) -> Sample:
        delivery = Delivery(tag, lane.session, chunks, size)
        query = f"gwperf:{tag}:".ljust(request_size, "x")
        params = {"session_id": lane.session, "query": query, "mode": "agent"}
        started = monotonic_ns()
        try:
            async with asyncio.timeout(self.timeout):
                if self.http:
                    outcome = await self._http_send(lane, tag, params, delivery)
                else:
                    outcome = await self._ws_send(lane, tag, params, delivery)
        except TimeoutError:
            outcome = "timeout"
        except (ConnectionClosed, httpx.TransportError):
            outcome = "disconnect"
        except (ValueError, TypeError, RecursionError, httpx.DecodingError):
            outcome = "protocol_error"
        return Sample(tag, lane.session, lane.target, started, monotonic_ns(), outcome, delivery.received_ns,
                      delivery.error_code, delivery.terminal_ns, lane.user)

    async def _ws_send(self, lane, tag, params, delivery):
        socket = self.sockets[lane.session]
        await socket.send(json.dumps({"type": "req", "id": tag, "method": "chat.send", "params": params}))
        async for raw in socket:
            now = monotonic_ns()
            frame = json.loads(raw)
            if not isinstance(frame, dict):
                return "protocol_error"
            payload = frame.get("payload", {})
            if frame.get("type") == "res" and frame.get("id") == tag and not frame.get("ok"):
                return "busy" if str(frame.get("code", "")).upper() == "BUSY" else "rejected"
            if frame.get("type") != "event":
                continue
            name = frame.get("event", "")
            if name not in {"chat.delta", "chat.final", "chat.processing_status", "chat.error"}:
                continue
            if not isinstance(payload, dict):
                return "protocol_error"
            request_id = payload.get("request_id")
            if request_id and request_id != tag:
                return "wrong_request"
            result = delivery.event(name, payload, now)
            if result:
                return result
        return "disconnect"

    async def _http_send(self, lane, tag, params, delivery):
        headers = {
            "Accept": "text/event-stream", "Authorization": f"Bearer {lane.token}",
            "X-Request-Id": tag, "X-User-Id": lane.user, "X-Group-Id": "perf-group", "X-Bot-Id": "perf-bot",
        }
        async with self.http.stream("POST", self.url, json=params, headers=headers) as response:
            if response.status_code != 200:
                await response.aread()
                if response.status_code == 429:
                    return "busy"
                body = response.json()
                error = body.get("error", {}) if isinstance(body, dict) else None
                if not isinstance(error, dict):
                    return "protocol_error"
                if error.get("code") == "BUSY":
                    return "busy"
                return f"http_{response.status_code}"
            if not response.headers.get("content-type", "").startswith("text/event-stream"):
                return "protocol_error"
            name = event_id = ""
            data = []
            result = None
            async for line in response.aiter_lines():
                if not line:
                    now = monotonic_ns()
                    if data:
                        payload = json.loads("\n".join(data))
                        if not isinstance(payload, dict):
                            return "protocol_error"
                        if event_id not in ("", tag) or payload.get("request_id") not in (None, "", tag):
                            return "wrong_request"
                        if result is not None and name in ("chat.delta", "chat.error", "chat.processing_status"):
                            return "protocol_error"
                        result = delivery.event(name, payload, now) or result
                        if result not in (None, "ok"):
                            return result
                    name = event_id = ""
                    data.clear()
                elif line.startswith("event:"):
                    name = line[6:].lstrip()
                elif line.startswith("id:"):
                    event_id = line[3:].lstrip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
            return result or "incomplete"
