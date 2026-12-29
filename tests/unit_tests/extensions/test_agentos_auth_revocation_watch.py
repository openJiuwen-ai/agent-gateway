# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The duplex watch stream of the revocation store, driven at the HTTP seam.

``EtcdWatchStream`` is exercised through a stand-in for etcd's JSON gateway so
that no socket is involved: the stand-in records the request-body messages the
stream writes and feeds it response bytes in whatever shape a test needs.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
import json
from pathlib import Path
import ssl
import subprocess
import sys
from typing import Any

import grpc
import grpc.aio
import httpx
import pytest

from agent_gateway.common.etcd.client import EtcdError, EtcdJsonClient, prefix_range_end
from agent_gateway.extensions.agentos.auth_revocation import watch as watch_module
from agent_gateway.extensions.agentos.auth_revocation.event import DELETION_PREFIX
from agent_gateway.extensions.agentos.auth_revocation.watch import (
    EtcdRevocationStore,
    EtcdWatchCanceled,
    EtcdWatchClosed,
    EtcdWatchStream,
    WatchBodyFactory,
    WatchCreated,
    WatchDeleted,
    WatchMessage,
    WatchProgress,
    WatchPut,
)

PREFIX = DELETION_PREFIX
KEY = PREFIX + b"/" + b"0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b" + b"/generic_1a2b3c4d"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _result(**fields: Any) -> dict[str, Any]:
    return {"result": {"header": {"revision": "12"}, **fields}}


def _put_event(key: bytes = KEY, value: bytes = b"{}", revision: int = 12) -> dict[str, Any]:
    return _result(
        watch_id="0",
        events=[
            {
                "type": "PUT",
                "kv": {
                    "key": _b64(key),
                    "value": _b64(value),
                    "create_revision": str(revision),
                    "mod_revision": str(revision),
                    "version": "1",
                },
            }
        ],
    )


def _delete_event(key: bytes = KEY, revision: int = 13) -> dict[str, Any]:
    return _result(
        watch_id="0",
        events=[{"type": "DELETE", "kv": {"key": _b64(key), "mod_revision": str(revision)}}],
    )


class FakeGateway:
    """etcd's JSON watch gateway as seen by the stream: one request body in, one response body out.

    Like the real gateway it pulls request messages from the open request body
    while the response is being read, and it ends the response when told to.
    """

    def __init__(self, *, status: int = 200, fail_read_after_status: bool = False) -> None:
        self.status = status
        self.fail_read_after_status = fail_read_after_status
        self.urls: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self.close_count = 0
        self.read_error: Exception | None = None
        self._outgoing: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._writer: asyncio.Task[None] | None = None
        if status != 200:  # The gateway explains a refused request in its response body.
            self._outgoing.put_nowait(b'{"error":"etcdserver: permission denied"}')

    async def open(self, url: str, body_factory: WatchBodyFactory) -> "FakeGateway":
        self.urls.append(url)
        self._writer = asyncio.create_task(self._pull_requests(body_factory()))
        return self

    async def _pull_requests(self, body: AsyncIterator[bytes]) -> None:
        async for chunk in body:
            self.requests.append(json.loads(chunk))

    # What the gateway writes on the response body.
    def write(self, data: bytes) -> None:
        self._outgoing.put_nowait(data)

    def send(self, *messages: dict[str, Any]) -> None:
        self.write(b"".join(json.dumps(message).encode("utf-8") + b"\n" for message in messages))

    def end(self) -> None:
        self._outgoing.put_nowait(None)

    async def wait_requests(self, count: int) -> list[dict[str, Any]]:
        async with asyncio.timeout(2.0):
            while len(self.requests) < count:
                await asyncio.sleep(0)
        return [dict(request) for request in self.requests]

    # The WatchResponse surface the stream reads.
    async def read(self, size: int) -> bytes:
        if self.read_error is not None:
            raise self.read_error
        data = await self._outgoing.get()
        return data or b""

    async def close(self) -> None:
        self.close_count += 1
        self.end()
        if self._writer is not None:
            self._writer.cancel()
            await asyncio.gather(self._writer, return_exceptions=True)


def _stream(
    gateway: FakeGateway,
    *,
    start_revision: int = 8,
    endpoints: tuple[str, ...] = ("http://etcd.test:2379",),
) -> EtcdWatchStream:
    async def opener(url: str, body_factory: WatchBodyFactory) -> FakeGateway:
        return await gateway.open(url, body_factory)

    return EtcdWatchStream(endpoints, PREFIX, start_revision=start_revision, opener=opener)


async def _drain(stream: EtcdWatchStream) -> tuple[list[WatchMessage], EtcdError | None]:
    """Read until the stream ends; return what arrived and the error that ended it, if any."""
    received: list[WatchMessage] = []
    try:
        async for message in stream.messages():
            received.append(message)
    except EtcdError as error:
        return received, error
    return received, None


async def _collect(gateway: FakeGateway, *messages: dict[str, Any]) -> list[WatchMessage]:
    received, error = await _collect_with_error(gateway, *messages)
    assert isinstance(error, EtcdWatchClosed)
    return received


async def _collect_with_error(
    gateway: FakeGateway, *messages: dict[str, Any]
) -> tuple[list[WatchMessage], EtcdError | None]:
    async with _stream(gateway) as stream:
        reading = asyncio.create_task(_drain(stream))
        gateway.send(*messages)
        gateway.end()
        return await reading


async def test_create_request_names_the_prefix_and_the_start_revision() -> None:
    gateway = FakeGateway()

    async with _stream(gateway, start_revision=8):
        request = (await gateway.wait_requests(1))[0]["create_request"]

    assert base64.b64decode(request["key"]) == PREFIX
    assert base64.b64decode(request["range_end"]) == prefix_range_end(PREFIX)
    assert request["start_revision"] == "8"
    assert "progress_notify" not in request
    assert gateway.urls == ["http://etcd.test:2379/v3/watch"]


async def test_progress_request_travels_on_the_same_request_body() -> None:
    gateway = FakeGateway()
    async with _stream(gateway) as stream:
        stream.request_progress()
        await gateway.wait_requests(2)

        assert gateway.requests[1] == {"progress_request": {}}


async def test_progress_requests_are_coalesced_until_written() -> None:
    gateway = FakeGateway()
    async with _stream(gateway) as stream:
        stream.request_progress()
        stream.request_progress()
        stream.request_progress()
        await gateway.wait_requests(2)
        stream.request_progress()
        requests = await gateway.wait_requests(3)

    assert [set(request) for request in requests] == [
        {"create_request"}, {"progress_request"}, {"progress_request"},
    ]


async def test_messages_report_creation_progress_puts_and_deletes() -> None:
    gateway = FakeGateway()

    messages = await _collect(
        gateway,
        _result(created=True, watch_id="0"),
        _put_event(value=b'{"a":1}', revision=12),
        _result(watch_id="-1"),
        _delete_event(revision=13),
    )

    assert messages == [
        WatchCreated(watch_id=0, revision=12),
        WatchPut(key=KEY, value=b'{"a":1}', mod_revision=12, revision=12),
        WatchProgress(revision=12),
        WatchDeleted(key=KEY, mod_revision=13, revision=12),
    ]


async def test_messages_survive_split_and_concatenated_frames() -> None:
    gateway = FakeGateway()
    body = (
        json.dumps(_put_event(value="用户".encode("utf-8"))).encode("utf-8")
        + json.dumps(_result(watch_id="-1")).encode("utf-8")
    )
    async with _stream(gateway) as stream:
        reading = asyncio.create_task(_drain(stream))
        for index in range(0, len(body), 7):  # Splits land inside tokens and multi-byte characters.
            gateway.write(body[index:index + 7])
        gateway.end()
        messages, error = await reading

    assert isinstance(error, EtcdWatchClosed)
    assert messages == [
        WatchPut(key=KEY, value="用户".encode("utf-8"), mod_revision=12, revision=12),
        WatchProgress(revision=12),
    ]


async def test_messages_accept_int64_fields_sent_as_numbers() -> None:
    gateway = FakeGateway()
    event = _put_event()
    event["result"]["header"]["revision"] = 40
    event["result"]["events"][0]["kv"]["mod_revision"] = 39

    messages = await _collect(gateway, event, {"result": {"header": {"revision": 41}}})

    assert messages == [
        WatchPut(key=KEY, value=b"{}", mod_revision=39, revision=40),
        WatchProgress(revision=41),
    ]


async def test_compacted_watch_raises_canceled_with_the_compact_revision() -> None:
    gateway = FakeGateway()
    async with _stream(gateway) as stream:
        reading = asyncio.create_task(_drain(stream))
        gateway.send(
            _result(
                watch_id="-1",
                canceled=True,
                compact_revision="9",
                cancel_reason="etcdserver: mvcc: required revision has been compacted",
            )
        )
        _, error = await reading

    assert isinstance(error, EtcdWatchCanceled)
    assert error.compact_revision == 9
    assert "compacted" in str(error)
    assert gateway.close_count == 1


async def test_refused_creation_raises_canceled() -> None:
    gateway = FakeGateway()
    async with _stream(gateway) as stream:
        reading = asyncio.create_task(_drain(stream))
        gateway.send(_result(created=True, canceled=True, watch_id="-1", cancel_reason="permission denied"))
        _, error = await reading

    assert isinstance(error, EtcdWatchCanceled)
    assert error.compact_revision == 0
    assert error.reason == "permission denied"


@pytest.mark.parametrize(
    "payload",
    [
        b"[]",
        b"garbage",
        b'{"error":"etcdserver: permission denied"}',
        b'{"result": "x"}',
        b'{"result": {"created": true}}',
        b'{"result": {"header": {"revision": "x"}}}',
        b'{"result": {"header": {"revision": "5"}, "created": true}}',
        b'{"result": {"header": {"revision": "5"}, "created": true, "watch_id": "-1"}}',
        b'{"result": {"header": {}}}',
        b'{"result": {"header": {"revision": "5"}, "events": "x"}}',
        b'{"result": {"header": {"revision": "5"}, "events": [{"type": "PUT"}]}}',
        b'{"result": {"header": {"revision": "5"}, "events": [{"type": "PUT", "kv": {"key": "%%%"}}]}}',
        b'{"result": {"header": {"revision": "5"}, "events": '
        b'[{"type": "PUT", "kv": {"key": "aGk=", "value": "%%%"}}]}}',
        b'{"result": {"header": {"revision": "5"}, "events": [{"type": "EXPIRE", "kv": {"key": "aGk="}}]}}',
    ],
)
async def test_unreadable_messages_raise_instead_of_being_skipped(payload: bytes) -> None:
    gateway = FakeGateway()
    async with _stream(gateway) as stream:
        reading = asyncio.create_task(_drain(stream))
        gateway.write(payload)
        gateway.end()
        _, error = await reading

    assert isinstance(error, EtcdError)
    assert not isinstance(error, EtcdWatchCanceled)


async def test_end_of_stream_raises_closed() -> None:
    gateway = FakeGateway()
    async with _stream(gateway) as stream:
        reading = asyncio.create_task(_drain(stream))
        gateway.end()
        messages, error = await reading

    assert messages == []
    assert isinstance(error, EtcdWatchClosed)


async def test_stream_ending_inside_a_message_is_an_error() -> None:
    gateway = FakeGateway()
    async with _stream(gateway) as stream:
        reading = asyncio.create_task(_drain(stream))
        gateway.write(json.dumps(_put_event()).encode("utf-8")[:-3])
        gateway.end()
        _, error = await reading

    assert isinstance(error, EtcdError)
    assert not isinstance(error, EtcdWatchClosed)
    assert "inside a message" in str(error)


async def test_non_200_status_moves_on_to_the_next_endpoint() -> None:
    gateways = [FakeGateway(status=403), FakeGateway()]
    attempted: list[FakeGateway] = []

    async def opener(url: str, body_factory: WatchBodyFactory) -> FakeGateway:
        gateway = gateways[len(attempted)]
        attempted.append(gateway)
        return await gateway.open(url, body_factory)

    stream = EtcdWatchStream(
        ("http://etcd-1.test:2379", "http://etcd-2.test:2379"), PREFIX, start_revision=1, opener=opener
    )
    async with stream:
        pass

    assert attempted == gateways
    assert gateways[0].close_count == 1
    assert gateways[1].urls == ["http://etcd-2.test:2379/v3/watch"]


async def test_a_non_200_whose_body_cannot_be_read_still_closes_and_moves_on() -> None:
    # The status line arrives and the connection dies before the body does.
    gateways = [
        FakeGateway(status=403, fail_read_after_status=True),
        FakeGateway(),
    ]
    gateways[0].read_error = RuntimeError("connection reset while reading the error body")
    attempted: list[FakeGateway] = []

    async def opener(url: str, body_factory: WatchBodyFactory) -> FakeGateway:
        gateway = gateways[len(attempted)]
        attempted.append(gateway)
        return await gateway.open(url, body_factory)

    stream = EtcdWatchStream(
        ("http://etcd-1.test:2379", "http://etcd-2.test:2379"), PREFIX, start_revision=1, opener=opener
    )
    async with stream:
        pass

    assert attempted == gateways
    assert gateways[0].close_count == 1  # The failed response is not left open.
    assert gateways[1].urls == ["http://etcd-2.test:2379/v3/watch"]


async def test_every_endpoint_failing_raises_the_last_failure() -> None:
    failures = [EtcdError("etcd-1 unreachable"), EtcdError("etcd-2 unreachable")]
    attempted: list[str] = []

    async def opener(url: str, body_factory: WatchBodyFactory) -> FakeGateway:
        attempted.append(url)
        raise failures[len(attempted) - 1]

    stream = EtcdWatchStream(
        ("http://etcd-1.test:2379", "http://etcd-2.test:2379"), PREFIX, start_revision=1, opener=opener
    )
    with pytest.raises(EtcdError, match="etcd-2 unreachable"):
        async with stream:
            pass

    assert attempted == [
        "http://etcd-1.test:2379/v3/watch", "http://etcd-2.test:2379/v3/watch",
    ]


async def test_close_releases_the_response_once() -> None:
    gateway = FakeGateway()
    stream = _stream(gateway)
    async with stream:
        pass

    await stream.aclose()
    await stream.aclose()

    assert gateway.close_count == 1


async def test_messages_need_an_open_stream_and_read_it_once() -> None:
    gateway = FakeGateway()
    stream = _stream(gateway)
    unopened, error = await _drain(stream)
    assert unopened == []
    assert "not open" in str(error)

    async with stream:
        first = asyncio.create_task(_drain(stream))
        await gateway.wait_requests(1)
        second, error = await _drain(stream)
        assert second == []
        assert "not open" in str(error)
        gateway.end()
        _, error = await first

    assert isinstance(error, EtcdWatchClosed)


async def test_empty_endpoint_list_cannot_open_a_stream() -> None:
    stream = EtcdWatchStream((), PREFIX, start_revision=1, opener=FakeGateway().open)
    with pytest.raises(EtcdError):
        async with stream:
            pass


async def test_the_store_refuses_endpoints_that_disagree_with_the_kv_client() -> None:
    kv_client = EtcdJsonClient(["http://etcd-a.test:2379"])
    with pytest.raises(ValueError):
        EtcdRevocationStore(["http://etcd-b.test:2379"], kv_client=kv_client)


def test_the_store_accepts_matching_endpoints_and_silently_normalizes_them() -> None:
    kv_client = EtcdJsonClient(["http://etcd-a.test:2379"])
    store = EtcdRevocationStore(["http://etcd-a.test:2379/"], kv_client=kv_client)

    assert store._endpoints == ["http://etcd-a.test:2379"]


async def test_store_reads_a_snapshot_over_the_prefix_and_opens_a_watch_after_it() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert request.url.path == "/v3/kv/range"
        assert base64.b64decode(body["key"]) == PREFIX
        assert base64.b64decode(body["range_end"]) == prefix_range_end(PREFIX)
        return httpx.Response(
            200,
            json={"header": {"revision": "7"}, "kvs": [{"key": _b64(KEY), "value": _b64(b"{}"), "mod_revision": "3"}]},
        )

    kv_client = EtcdJsonClient(["http://etcd.test:2379"])
    kv_client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    gateway = FakeGateway()
    store = EtcdRevocationStore(["http://etcd.test:2379"], kv_client=kv_client, opener=gateway.open)
    try:
        snapshot = await store.snapshot(PREFIX)
        async with store.open_watch(PREFIX, start_revision=snapshot.revision + 1):
            request = (await gateway.wait_requests(1))[0]["create_request"]
    finally:
        await store.aclose()

    assert snapshot.revision == 7
    assert [kv.key for kv in snapshot.kvs] == [KEY]
    assert request["start_revision"] == "8"


async def test_path_prefixed_endpoint_stays_on_http_without_trying_grpc(monkeypatch) -> None:
    gateway = FakeGateway()
    grpc_called = False

    async def fail_grpc(*args: Any, **kwargs: Any) -> Any:
        nonlocal grpc_called
        grpc_called = True
        raise AssertionError("path-prefixed endpoint must not try gRPC")

    async def fake_http(url: str, body: AsyncIterator[bytes], **_kwargs: Any) -> FakeGateway:
        return await gateway.open(url, lambda: body)

    monkeypatch.setattr(watch_module, "open_grpc_watch", fail_grpc)
    monkeypatch.setattr(watch_module, "open_aiohttp_watch", fake_http)

    async def opener(url: str, body_factory: WatchBodyFactory) -> Any:
        return await watch_module.open_etcd_watch(
            url, body_factory, ssl_context=ssl.create_default_context()
        )

    stream = EtcdWatchStream(
        ("https://proxy.test/tenant-a",), PREFIX, start_revision=8, opener=opener
    )
    async with stream as opened:
        request = (await gateway.wait_requests(1))[0]["create_request"]
        assert opened is stream

    assert grpc_called is False
    assert base64.b64decode(request["key"]) == PREFIX
    assert gateway.urls == ["https://proxy.test/tenant-a/v3/watch"]


async def test_custom_ssl_context_without_grpc_credentials_stays_on_http(monkeypatch) -> None:
    gateway = FakeGateway()
    grpc_called = False

    async def fail_grpc(*args: Any, **kwargs: Any) -> Any:
        nonlocal grpc_called
        grpc_called = True
        raise AssertionError("custom SSLContext must not silently use gRPC credentials")

    async def fake_http(url: str, body: AsyncIterator[bytes], **_kwargs: Any) -> FakeGateway:
        return await gateway.open(url, lambda: body)

    monkeypatch.setattr(watch_module, "open_grpc_watch", fail_grpc)
    monkeypatch.setattr(watch_module, "open_aiohttp_watch", fake_http)

    async def opener(url: str, body_factory: WatchBodyFactory) -> Any:
        return await watch_module.open_etcd_watch(
            url, body_factory, ssl_context=ssl.create_default_context()
        )

    stream = EtcdWatchStream(
        ("https://etcd.test:2379",), PREFIX, start_revision=8, opener=opener
    )
    async with stream:
        await gateway.wait_requests(1)

    assert grpc_called is False
    assert gateway.urls == ["https://etcd.test:2379/v3/watch"]


async def test_grpc_failure_after_reading_create_falls_back_with_fresh_http_body(monkeypatch) -> None:
    seen_create = asyncio.Event()

    async def watch_handler(request_iterator: AsyncIterator[bytes], context: Any) -> AsyncIterator[bytes]:
        await request_iterator.__anext__()
        seen_create.set()
        await context.abort(grpc.StatusCode.UNIMPLEMENTED, "watch disabled")
        if False:  # pragma: no cover - makes this an async generator
            yield b""

    server = grpc.aio.server()
    server.add_generic_rpc_handlers((
        grpc.method_handlers_generic_handler(
            "etcdserverpb.Watch",
            {
                "Watch": grpc.stream_stream_rpc_method_handler(
                    watch_handler,
                    request_deserializer=lambda value: value,
                    response_serializer=lambda value: value,
                )
            },
        ),
    ))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    gateway = FakeGateway()

    async def fake_http(url: str, body: AsyncIterator[bytes], **_kwargs: Any) -> FakeGateway:
        return await gateway.open(url, lambda: body)

    monkeypatch.setattr(watch_module, "open_aiohttp_watch", fake_http)

    async def opener(url: str, body_factory: WatchBodyFactory) -> Any:
        return await watch_module.open_etcd_watch(url, body_factory, open_timeout=2.0)

    try:
        stream = EtcdWatchStream(
            (f"http://127.0.0.1:{port}",), PREFIX, start_revision=8, opener=opener
        )
        async with stream:
            await asyncio.wait_for(seen_create.wait(), timeout=2.0)
            stream.request_progress()
            await gateway.wait_requests(2)
            assert gateway.requests[0]["create_request"]["start_revision"] == "8"
            assert gateway.requests[1] == {"progress_request": {}}
    finally:
        await server.stop(0)


def test_importing_revocation_package_does_not_load_grpc() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    code = (
        "import sys; "
        "import agent_gateway.extensions.agentos.auth_revocation.event; "
        "assert 'grpc' not in sys.modules; "
        "assert 'grpc.aio' not in sys.modules"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
