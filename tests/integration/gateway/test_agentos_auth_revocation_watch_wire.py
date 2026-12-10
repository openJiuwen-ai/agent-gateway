# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The revocation subscription over real HTTP against a loopback stand-in for etcd's JSON gateway.

The stand-in speaks the wire format etcd's gateway uses: a range answered with
``Content-Length``, and one watch request whose body carries ``WatchRequest``
objects in chunked encoding while its response streams ``WatchResponse``
objects. These tests are what proves that progress really travels on the same
request as the events, which the socket-free unit tests cannot show. They do
not replace a run against a real etcd.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
import json
import socket
from typing import Any

import httpx
import pytest
import pytest_asyncio

from agent_gateway.common.etcd.client import EtcdError, EtcdJsonClient
from agent_gateway.extensions.agentos.auth_revocation.service import RevocationSubscription, SubscriptionState
from agent_gateway.extensions.agentos.auth_revocation.watch import EtcdRevocationStore

DOMAIN = "agentos-prod-01"
PREFIX = f"/mindagent/{DOMAIN}/auth/revocations/"
ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
EVENT_KEY = f"{PREFIX}event-1".encode("utf-8")
FAST = {
    # Short enough to exercise the liveness paths quickly, long enough that a
    # busy CI machine is not mistaken for a silent stream.
    "progress_interval_seconds": 0.1,
    "progress_timeout_seconds": 1.5,
    "reconnect_delays": (0.01, 0.02, 0.05),
}


def _notification() -> bytes:
    return json.dumps(
        {
            "schema_version": 1,
            "event_id": "event-1",
            "user_id": ALICE,
            "event_type": "USER_DELETED",
            "occurred_at": "2026-12-09T08:00:00Z",
        }
    ).encode("utf-8")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _chunk(data: bytes) -> bytes:
    return f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n"


class GatewayServer:
    """Loopback stand-in for the ``/v3/kv/range`` and ``/v3/watch`` endpoints of etcd's JSON gateway."""

    def __init__(self) -> None:
        self.revision = 7
        self.kvs: dict[bytes, bytes] = {}
        self.watch_requests: list[dict[str, Any]] = []
        self.answer_progress = True
        self.endpoint = ""
        self._server: asyncio.AbstractServer | None = None
        self._watchers: set[asyncio.StreamWriter] = set()
        self._outbox: asyncio.Queue[bytes] = asyncio.Queue()

    async def start(self) -> "GatewayServer":
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.endpoint = f"http://127.0.0.1:{port}"
        return self

    async def stop(self) -> None:
        for writer in list(self._watchers):
            writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def push(self, *messages: dict[str, Any]) -> None:
        """Write messages to every open watch response, as etcd would."""
        for message in messages:
            self._outbox.put_nowait(_chunk(json.dumps(message).encode("utf-8")))

    def drop_watches(self) -> None:
        """Close every watch response without a terminating chunk, as a dead peer would."""
        for writer in list(self._watchers):
            writer.transport.close()
            self._watchers.discard(writer)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            method, path, _version = head.split("\r\n", 1)[0].split(" ")
            if method != "POST":
                raise ValueError(method)
            headers = dict(
                (name.strip().lower(), value.strip())
                for name, _, value in (line.partition(":") for line in head.split("\r\n")[1:-2])
            )
            if path == "/v3/kv/range":
                await self._range(reader, writer, headers)
            elif path == "/v3/watch":
                await self._watch(reader, writer, headers)
            else:
                raise ValueError(path)
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass  # A client that went away or an unexpected request ends the connection.
        finally:
            self._watchers.discard(writer)
            writer.close()

    async def _range(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, headers: dict[str, str]) -> None:
        await reader.readexactly(int(headers["content-length"]))
        kvs = [
            {"key": _b64(key), "value": _b64(value), "mod_revision": "3", "create_revision": "3", "version": "1"}
            for key, value in sorted(self.kvs.items())
        ]
        body = json.dumps({"header": {"revision": str(self.revision)}, "kvs": kvs}).encode("utf-8")
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
            + str(len(body)).encode("ascii")
            + b"\r\n\r\n"
            + body
        )
        await writer.drain()

    async def _watch(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, headers: dict[str, str]) -> None:
        assert "chunked" in headers.get("transfer-encoding", ""), headers
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"
        )
        await writer.drain()
        self._watchers.add(writer)
        sending = asyncio.create_task(self._send_responses(writer))
        try:
            buffer = ""
            decoder = json.JSONDecoder()
            async for data in self._request_chunks(reader):
                buffer += data.decode("utf-8")
                while buffer.strip():
                    request, end = decoder.raw_decode(buffer.lstrip())
                    buffer = buffer.lstrip()[end:]
                    await self._answer(request)
            sending.cancel()  # The client ended its request body: etcd closes the watch.
        finally:
            self._watchers.discard(writer)
            sending.cancel()
            await asyncio.gather(sending, return_exceptions=True)

    async def _request_chunks(self, reader: asyncio.StreamReader) -> AsyncIterator[bytes]:
        while True:
            size = int((await reader.readline()).split(b";")[0].strip() or b"0", 16)
            if size == 0:
                await reader.readline()
                return
            data = await reader.readexactly(size)
            await reader.readexactly(2)
            yield data

    async def _answer(self, request: dict[str, Any]) -> None:
        self.watch_requests.append(request)
        header = {"revision": str(self.revision)}
        if "create_request" in request:
            self.push({"result": {"header": header, "created": True, "watch_id": "0"}})
        elif "progress_request" in request and self.answer_progress:
            self.push({"result": {"header": header, "watch_id": "-1"}})

    async def _send_responses(self, writer: asyncio.StreamWriter) -> None:
        while True:
            writer.write(await self._outbox.get())
            await writer.drain()


def _put_event() -> dict[str, Any]:
    return {
        "result": {
            "header": {"revision": "8"},
            "watch_id": "0",
            "events": [
                {
                    "type": "PUT",
                    "kv": {"key": _b64(EVENT_KEY), "value": _b64(_notification()), "mod_revision": "8"},
                }
            ],
        }
    }


@pytest_asyncio.fixture
async def gateway() -> AsyncIterator[GatewayServer]:
    server = await GatewayServer().start()
    try:
        yield server
    finally:
        await server.stop()


@pytest_asyncio.fixture
async def make_subscription(gateway: GatewayServer) -> AsyncIterator[Any]:
    made: list[RevocationSubscription] = []

    def make(**overrides: Any) -> RevocationSubscription:
        # httpx otherwise follows system proxies, which must not stand between
        # a test and the loopback server it started.
        kv_client = EtcdJsonClient([gateway.endpoint])
        kv_client._client = httpx.AsyncClient(trust_env=False)
        store = EtcdRevocationStore([gateway.endpoint], kv_client=kv_client)
        subscription = RevocationSubscription(
            auth_domain=DOMAIN, store=store, **{**FAST, **overrides}
        )
        made.append(subscription)
        return subscription

    yield make
    for subscription in made:
        await subscription.stop()


async def _until(condition: Any, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


async def _confirm(gateway: GatewayServer, subscription: RevocationSubscription) -> None:
    await _until(lambda: any("create_request" in request for request in gateway.watch_requests))
    assert await subscription.wait_until_ready(5.0)


async def test_subscription_reaches_ready_over_http_and_follows_events(
    gateway: GatewayServer, make_subscription: Any
) -> None:
    gateway.kvs[EVENT_KEY] = _notification()
    subscription = make_subscription()
    await subscription.start()

    await _confirm(gateway, subscription)
    assert subscription.is_revoked(ALICE)  # Applied from the range snapshot.
    create = next(request for request in gateway.watch_requests if "create_request" in request)["create_request"]
    assert base64.b64decode(create["key"]) == PREFIX.encode("utf-8")
    assert create["start_revision"] == "8"

    gateway.push(_put_event())
    await _until(lambda: subscription.applied_revision == 8)
    assert subscription.is_revoked(ALICE)
    assert subscription.state is SubscriptionState.READY


async def test_progress_is_requested_and_answered_on_the_watch_request(
    gateway: GatewayServer, make_subscription: Any
) -> None:
    subscription = make_subscription()
    await subscription.start()
    await _confirm(gateway, subscription)

    await _until(lambda: sum("progress_request" in request for request in gateway.watch_requests) >= 3)

    kinds = [next(iter(request)) for request in gateway.watch_requests]
    assert kinds[0] == "create_request"
    assert kinds[1:] and set(kinds[1:]) == {"progress_request"}


async def test_an_unanswered_progress_request_pauses_the_subscription(
    gateway: GatewayServer, make_subscription: Any
) -> None:
    subscription = make_subscription()
    await subscription.start()
    await _confirm(gateway, subscription)

    gateway.answer_progress = False
    await _until(lambda: subscription.state is SubscriptionState.PAUSED)

    assert "no verifiable progress" in subscription.reason


async def test_a_dropped_connection_pauses_the_subscription_and_a_new_watch_is_opened(
    gateway: GatewayServer, make_subscription: Any
) -> None:
    subscription = make_subscription()
    await subscription.start()
    await _confirm(gateway, subscription)
    watches = sum("create_request" in request for request in gateway.watch_requests)

    gateway.drop_watches()
    await _until(lambda: subscription.state is SubscriptionState.PAUSED)
    await _until(
        lambda: sum("create_request" in request for request in gateway.watch_requests) > watches
    )
    assert subscription.epoch == 2

    await _until(lambda: subscription.state is SubscriptionState.READY)
    assert subscription.epoch == 2


async def test_store_reports_an_endpoint_that_refuses_connections() -> None:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    endpoint = f"http://127.0.0.1:{probe.getsockname()[1]}"
    probe.close()
    kv_client = EtcdJsonClient([endpoint])
    kv_client._client = httpx.AsyncClient(trust_env=False)
    store = EtcdRevocationStore([endpoint], kv_client=kv_client, open_timeout=2.0)
    try:
        with pytest.raises(EtcdError):
            await store.snapshot(PREFIX.encode("utf-8"))
        with pytest.raises(EtcdError):
            async with store.open_watch(PREFIX.encode("utf-8"), start_revision=1):
                pass
    finally:
        await store.aclose()


async def test_a_watch_that_is_never_answered_fails_to_open() -> None:
    held = asyncio.Event()

    async def hold(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await held.wait()  # Accept the connection and never answer, as a wedged peer would.

    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    endpoint = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    kv_client = EtcdJsonClient([endpoint])
    kv_client._client = httpx.AsyncClient(trust_env=False)
    store = EtcdRevocationStore([endpoint], kv_client=kv_client, open_timeout=0.3)
    try:
        with pytest.raises(EtcdError, match="TimeoutError"):
            async with store.open_watch(PREFIX.encode("utf-8"), start_revision=1):
                pass
    finally:
        held.set()
        server.close()
        await server.wait_closed()
        await store.aclose()
