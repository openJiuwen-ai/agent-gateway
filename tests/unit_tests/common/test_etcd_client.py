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
    EtcdError,
    EtcdJsonClient,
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
    port = server.getsockname()[1]
    accepted = asyncio.Event()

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
        await loop.sock_sendall(conn, b"1c\r\n{\"result\":{\"header\":{}}}\n\r\n")
        # Then stay connected but send nothing: the "false alive" case.
        await asyncio.sleep(5)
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
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_watch_reconciles_periodically_without_raising() -> None:
    """Periodic reconcile ends the stream cleanly instead of raising.

    A healthy stream that keeps answering must still be re-ranged eventually,
    and doing so must not route through the caller's backoff path.
    """
    captured: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        # Keep producing progress notifications so the stream stays "healthy".
        body = '{"result":{"header":{"revision":"1"}}}\n'
        return httpx.Response(200, content=body.encode("utf-8"))

    client = _client(handler)
    try:
        batches = await asyncio.wait_for(
            _drain(client, reconcile_seconds=0.05), 3
        )
    finally:
        await client.aclose()

    assert batches == []
    assert captured, "watch request was not sent"


@pytest.mark.asyncio
async def test_watch_reconcile_can_be_disabled() -> None:
    """``reconcile_seconds=0`` keeps the stream open (opt-out)."""
    chunks = ['{"result":{"header":{"revision":"1"}}}']

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content="".join(chunks).encode("utf-8"))

    client = _client(handler)
    try:
        batches = await asyncio.wait_for(
            _drain(client, reconcile_seconds=0, read_timeout_seconds=5), 3
        )
    finally:
        await client.aclose()

    assert batches == []


def test_default_keepalive_constants_are_bounded() -> None:
    """Defaults must stay finite so no watch can hang silently forever.

    Asserts literal bounds rather than comparing constants to each other, so
    disabling a default cannot make this test pass.
    """
    assert _WATCH_PROGRESS_NOTIFY is True
    assert 0 < _WATCH_READ_TIMEOUT < 3600
    # Reconcile must outlast a read timeout, otherwise the stream would be
    # recycled by the timeout before the reconcile interval is ever reached.
    assert _WATCH_READ_TIMEOUT < _WATCH_RECONCILE_SECONDS < 86400
