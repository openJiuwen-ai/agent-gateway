"""etcd watch keepalive / periodic reconcile behaviour of ``EtcdJsonClient``.

Covers the L3 gap "监听连接假活无法发现": a watch stream that stops producing
bytes must not look healthy forever. These tests drive the real
``EtcdJsonClient.watch_prefix`` through an httpx ``MockTransport`` rather than a
fake client, because the behaviour under test lives inside that method.
"""

from __future__ import annotations

import asyncio
import json
import socket
from typing import Any

import httpx
import pytest

from agent_gateway.common.etcd.client import (
    _WATCH_PROGRESS_NOTIFY,
    _WATCH_READ_TIMEOUT,
    _WATCH_RECONCILE_SECONDS,
    EtcdCasError,
    EtcdError,
    EtcdJsonClient,
    EtcdWatchReconciled,
    _b64,
)


def _client(handler, **kwargs) -> EtcdJsonClient:
    client = EtcdJsonClient(["http://etcd.test:2379"], **kwargs)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


def _watch_body(captured: list[dict[str, Any]], chunks: list[str]):
    """Handler that records the watch request body and streams *chunks*."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v3/watch":
            captured.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, content="".join(chunks).encode("utf-8"))
        raise AssertionError(f"unexpected path {request.url.path}")

    return handler


async def _drain(client: EtcdJsonClient, **kwargs) -> list[list]:
    return [batch async for batch in client.watch_prefix(b"p/", **kwargs)]


@pytest.mark.asyncio
@pytest.mark.parametrize("won", [True, False])
async def test_atomic_snapshot_cas(won):
    def handler(request):
        assert request.url.path == "/v3/kv/txn"
        body = json.loads(request.content)
        assert body["compare"] == [
            {"key": _b64(b"owner"), "target": "MOD", "result": "EQUAL", "mod_revision": "0"},
            {"key": _b64(b"jobs/"), "range_end": _b64(b"jobs0"), "target": "MOD",
             "result": "LESS", "mod_revision": "10"},
        ]
        assert body["success"] == [
            {"request_put": {"key": _b64(b"owner"), "value": _b64(b"value")}},
            {"request_delete_range": {"key": _b64(b"jobs/1")}},
        ]
        assert body["failure"] == []
        return httpx.Response(200, json={"header": {"revision": "11"}, "succeeded": won})

    client = _client(handler)
    txn = client.put_and_delete_if_unchanged(
        b"owner", b"value", mod_revision=0, snapshot_prefix=b"jobs/",
        snapshot_revision=9, delete_keys=[b"jobs/1"],
    )
    if won:
        assert await txn == 11
    else:
        with pytest.raises(EtcdCasError):
            await txn
    await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{}, {"header": {"revision": "9"}, "count": "1"},
                                     {"header": {"revision": "9"}, "kvs": [{}]}])
async def test_strict_range_rejects_incomplete_snapshot(payload):
    client = _client(lambda _: httpx.Response(200, json=payload))
    with pytest.raises(EtcdError):
        await client.range(b"owner", strict=True)
    await client.aclose()


@pytest.mark.asyncio
async def test_watch_enables_progress_notify() -> None:
    """The create_request must ask etcd for progress notifications."""
    captured: list[dict[str, Any]] = []
    client = _client(_watch_body(captured, ['{"result":{"header":{"revision":"1"}}}']))
    try:
        await _drain(client)
    finally:
        await client.aclose()

    assert captured, "watch request was not sent"
    # Assert the literal wire value, not the module constant: comparing against
    # the constant would make this test pass even if the constant were flipped.
    assert captured[0]["create_request"]["progress_notify"] is True


@pytest.mark.asyncio
async def test_progress_notification_is_not_yielded_as_events() -> None:
    """Event-less progress responses must not surface as change batches."""
    captured: list[dict[str, Any]] = []
    chunks = [
        '{"result":{"header":{"revision":"7"},"created":true}}',
        '{"result":{"header":{"revision":"8"}}}',  # progress notification
        json.dumps(
            {
                "result": {
                    "header": {"revision": "9"},
                    "events": [
                        {"kv": {"key": _b64(b"p/a"), "value": _b64(b"v"), "mod_revision": "9"}}
                    ],
                }
            }
        ),
    ]
    client = _client(_watch_body(captured, chunks))
    try:
        batches = await _drain(client)
    finally:
        await client.aclose()

    assert len(batches) == 1
    assert [kv.key for kv in batches[0]] == [b"p/a"]


@pytest.mark.asyncio
async def test_watch_read_timeout_detects_silent_connection() -> None:
    """A stream that goes silent must raise instead of hanging forever.

    Uses a real local socket rather than ``MockTransport``: httpx only applies
    the ``read`` timeout to real streams, so a mock would not prove the
    silent-peer case is actually bounded.
    """
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    # asyncio requires a non-blocking socket for sock_accept / sock_recv.
    server.setblocking(False)
    port = server.getsockname()[1]
    accepted = asyncio.Event()
    release = asyncio.Event()

    async def serve() -> None:
        loop = asyncio.get_running_loop()
        conn, _ = await loop.sock_accept(server)
        accepted.set()
        await loop.sock_recv(conn, 65536)
        await loop.sock_sendall(
            conn,
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n",
        )
        body = b'{"result":{"header":{}}}\n'
        await loop.sock_sendall(conn, b"%x\r\n" % len(body) + body + b"\r\n")
        # Stay connected but send nothing: the "false alive" case. Hold the
        # connection open until the test is done, so the client can only end
        # via its own read timeout rather than a server-side close.
        await release.wait()
        conn.close()

    task = asyncio.create_task(serve())
    client = EtcdJsonClient([f"http://127.0.0.1:{port}"])
    try:
        with pytest.raises(EtcdError):
            await asyncio.wait_for(
                _drain(client, read_timeout_seconds=0.3), 4
            )
        assert accepted.is_set()
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server.close()
        await client.aclose()


def _endless_progress_stream() -> Any:
    """An async byte stream that keeps emitting progress notifications.

    ``MockTransport`` returns a finite body, so the stream would end before any
    reconcile deadline can be reached. This keeps the stream alive and busy so
    the reconcile branch is actually exercised.
    """

    async def gen():
        while True:
            yield b'{"result":{"header":{"revision":"1"}}}\n'
            await asyncio.sleep(0.01)

    return gen()


@pytest.mark.asyncio
async def test_watch_reconcile_raises_dedicated_signal() -> None:
    """A healthy stream must be recycled with ``EtcdWatchReconciled``.

    The signal has to be distinguishable from a real failure, otherwise callers
    log a healthy reconcile as an error and back off for up to 60s.
    """
    captured: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, content=_endless_progress_stream())

    client = _client(handler)
    try:
        with pytest.raises(EtcdWatchReconciled):
            await asyncio.wait_for(_drain(client, reconcile_seconds=0.05), 5)
    finally:
        await client.aclose()

    assert captured, "watch request was not sent"


@pytest.mark.asyncio
async def test_watch_reconcile_can_be_disabled() -> None:
    """``reconcile_seconds=0`` keeps a healthy stream open (opt-out)."""
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_endless_progress_stream())

    client = _client(handler)
    try:
        # Would raise EtcdWatchReconciled if reconcile were still active.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                _drain(client, reconcile_seconds=0, read_timeout_seconds=5), 0.3
            )
    finally:
        await client.aclose()


def test_default_keepalive_constants_are_bounded() -> None:
    """Defaults must stay finite so no watch can hang silently forever.

    Asserts literal bounds rather than comparing constants to each other, so
    disabling a default cannot make this test pass.
    """
    # etcd's default --experimental-watch-progress-notify-interval is 10m.
    # A read timeout below it tears down healthy idle watches every cycle.
    ETCD_DEFAULT_PROGRESS_NOTIFY_INTERVAL = 600.0
    assert _WATCH_PROGRESS_NOTIFY is True
    assert _WATCH_READ_TIMEOUT > ETCD_DEFAULT_PROGRESS_NOTIFY_INTERVAL
    assert _WATCH_READ_TIMEOUT < 3600
    # Reconcile must outlast a read timeout, otherwise the stream would be
    # recycled by the timeout before the reconcile interval is ever reached.
    assert _WATCH_READ_TIMEOUT < _WATCH_RECONCILE_SECONDS < 86400
