# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""etcd v3 access for account revocations: a linearizable snapshot and one duplex watch stream.

``EtcdJsonClient.watch_prefix`` yields bare KV batches, so a caller cannot tell
a watcher's creation confirmation, a cancel, a compaction or a progress
notification apart, and it cannot request progress on the stream it reads. The
stream defined here keeps those facts, which is what a subscription that gates
traffic needs. Nothing in this module writes to etcd.

etcd's native gRPC ``Watch`` RPC carries the bidirectional watch stream the
subscription needs: create requests and progress requests travel on the same
stream as the watch responses. A non-gRPC endpoint falls back to etcd's HTTP
JSON watch gateway, which needs an HTTP client that can send and receive at the
same time: ``aiohttp`` can, the ``httpx`` client behind ``EtcdJsonClient``
cannot.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
import json
import logging
import ssl
from functools import partial
from types import TracebackType
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlparse

import aiohttp

if TYPE_CHECKING:
    import grpc
    import grpc.aio

from agent_gateway.common.etcd.client import (
    EtcdError,
    EtcdJsonClient,
    EtcdRangeResult,
    _normalize_endpoint,
    etcd_ssl_context,
    prefix_range_end,
)

logger = logging.getLogger(__name__)

_READ_CHUNK_BYTES = 64 * 1024


class EtcdWatchClosed(EtcdError):
    """etcd ended the watch stream."""


class EtcdWatchCanceled(EtcdError):
    """etcd refused or stopped the watch: a required revision was compacted, or access was denied."""

    def __init__(self, *, reason: str = "", compact_revision: int = 0) -> None:
        self.reason = str(reason or "")
        self.compact_revision = int(compact_revision or 0)
        if self.compact_revision:
            detail = f"required revision has been compacted (compact_revision={self.compact_revision})"
        else:
            detail = self.reason or "no reason given"
        super().__init__(f"etcd watch canceled: {detail}")


class EtcdWatchStalled(EtcdError):
    """The stream reported no verifiable progress before a deadline."""


@dataclass(frozen=True)
class WatchCreated:
    """etcd accepted the watcher; its events are delivered under ``watch_id``."""

    watch_id: int
    revision: int


@dataclass(frozen=True)
class WatchProgress:
    """etcd has already sent every event up to ``revision`` on this stream."""

    revision: int


@dataclass(frozen=True)
class WatchPut:
    key: bytes
    value: bytes
    mod_revision: int
    revision: int


@dataclass(frozen=True)
class WatchDeleted:
    key: bytes
    mod_revision: int
    revision: int


WatchMessage = WatchCreated | WatchProgress | WatchPut | WatchDeleted


class WatchResponse(Protocol):
    """The part of an HTTP response a watch stream reads."""

    @property
    def status(self) -> int: ...

    def read(self, size: int) -> Awaitable[bytes]: ...

    def close(self) -> Awaitable[None]: ...


#: Builds a fresh request body for one transport attempt. Each attempt needs
#: its own body: a failed gRPC sender may still be waiting on the previous one.
WatchBodyFactory = Callable[[], AsyncIterator[bytes]]

#: Opens ``POST url`` with a fresh request body and returns the response.
WatchOpener = Callable[[str, WatchBodyFactory], Awaitable[WatchResponse]]


class EtcdWatchStream:
    """One etcd watch on one prefix, opened with ``async with``.

    The request body stays open for the life of the stream. It carries the
    create request and every later progress request, so progress is asked for
    and answered on the same stream whose events are being read.
    """

    def __init__(
        self,
        endpoints: Sequence[str],
        prefix: bytes,
        *,
        start_revision: int,
        opener: WatchOpener,
    ) -> None:
        self._endpoints = list(endpoints)
        self._prefix = prefix
        self._start_revision = int(start_revision)
        self._opener = opener
        self._next_endpoint = 0
        self._progress_requested = asyncio.Event()
        self._response: WatchResponse | None = None
        self._iterating = False

    async def __aenter__(self) -> EtcdWatchStream:
        if not self._endpoints:
            raise EtcdError("etcd endpoints are empty")
        last_error = EtcdError("etcd endpoints are empty")
        for _ in self._endpoints:
            base = self._endpoints[self._next_endpoint % len(self._endpoints)]
            self._next_endpoint += 1
            url = f"{base}/v3/watch"
            response: WatchResponse | None = None
            try:
                response = await self._opener(url, self._request_body)
                if response.status != 200:
                    # Reading the refusal's body can itself fail at the
                    # transport layer; that failure must not escape this loop
                    # with the response still open.
                    detail = await _error_detail(response)
                    raise EtcdError(f"{url}: HTTP {response.status} {detail}"[:300])
                self._response = response
                return self
            except EtcdError as exc:
                if response is not None:
                    await _close_quietly(response)
                last_error = exc
                logger.warning("[RevocationWatch] open failed endpoint=%s error=%s", base, exc)
        raise last_error

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """End the watch. Safe to call more than once."""
        response, self._response = self._response, None
        if response is not None:
            await _close_quietly(response)

    def request_progress(self) -> None:
        """Ask etcd to report the revision this watcher has caught up with.

        The call never blocks: the request is written to the open request body
        by the transport. etcd answers once the watcher has caught up with the
        store; until then it answers nothing.
        """
        self._progress_requested.set()

    async def messages(self) -> AsyncIterator[WatchMessage]:
        """Yield messages in etcd's order until etcd ends the stream.

        A cancel or a compaction raises :class:`EtcdWatchCanceled`, the end of
        the stream :class:`EtcdWatchClosed`, anything unreadable
        :class:`EtcdError`. The stream can be iterated once.
        """
        response = self._response
        if response is None or self._iterating:
            raise EtcdError("etcd watch stream is not open for reading")
        self._iterating = True
        buffer = ""
        decode = codecs.getincrementaldecoder("utf-8")()
        decoder = json.JSONDecoder()
        async for chunk in _chunks(response):
            buffer += decode.decode(chunk)
            while buffer.strip():
                buffer = buffer.lstrip()
                if not buffer.startswith("{"):
                    raise EtcdError("etcd watch sent a message that is not a JSON object")
                try:
                    payload, end = decoder.raw_decode(buffer)
                except json.JSONDecodeError:
                    break  # The rest of the message has not arrived yet.
                buffer = buffer[end:]
                for message in _parse_messages(payload):
                    yield message
        if buffer.strip():
            raise EtcdError("etcd watch ended inside a message")
        raise EtcdWatchClosed("etcd ended the watch stream")

    async def _request_body(self) -> AsyncIterator[bytes]:
        create = {
            "key": _b64(self._prefix),
            "range_end": _b64(prefix_range_end(self._prefix)),
            "start_revision": str(self._start_revision),
        }
        yield _encode({"create_request": create})
        while True:
            await self._progress_requested.wait()
            self._progress_requested.clear()
            yield _encode({"progress_request": {}})


class EtcdRevocationStore:
    """Read-only etcd access to one auth domain's revocation notifications.

    ``snapshot`` is a linearizable range, so it reflects every notification
    committed before etcd answered. ``open_watch`` starts a stream at
    ``start_revision``; a caller that watches from ``snapshot.revision + 1``
    therefore sees every change made after its snapshot.
    """

    def __init__(
        self,
        endpoints: Iterable[str],
        *,
        ssl_context: ssl.SSLContext | None = None,
        grpc_credentials: grpc.ChannelCredentials | None = None,
        request_timeout: float = 10.0,
        open_timeout: float = 10.0,
        kv_client: EtcdJsonClient | None = None,
        opener: WatchOpener | None = None,
    ) -> None:
        endpoint_list = list(endpoints)
        if kv_client is None:
            if ssl_context is None and grpc_credentials is None:
                # Build both transports from the same env-backed TLS material.
                # An explicit custom ssl_context without matching gRPC
                # credentials stays on HTTP below.
                ssl_context = etcd_ssl_context(endpoint_list)
                if ssl_context is not None:
                    grpc_credentials = _grpc_channel_credentials()
            self._kv = EtcdJsonClient(
                endpoint_list, timeout=request_timeout, ssl_context=ssl_context
            )
        else:
            # ``endpoints`` would otherwise be silently ignored; a caller that
            # points the range reads and the watch at different clusters must
            # learn that at construction, not while debugging a watch.
            given = [item for item in (_normalize_endpoint(ep) for ep in endpoint_list) if item]
            if given != list(kv_client.endpoints):
                raise ValueError(
                    "endpoints must match the kv client's endpoints when kv_client is given"
                )
            self._kv = kv_client
        self._endpoints = self._kv.endpoints
        self._opener = opener or partial(
            open_etcd_watch,
            ssl_context=ssl_context,
            grpc_credentials=grpc_credentials,
            open_timeout=open_timeout,
        )

    async def aclose(self) -> None:
        await self._kv.aclose()

    async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
        if not self._endpoints:
            raise EtcdError("etcd endpoints are empty")
        return await self._kv.range(prefix, range_end=prefix_range_end(prefix))

    def open_watch(self, prefix: bytes, *, start_revision: int) -> EtcdWatchStream:
        if not self._endpoints:
            raise EtcdError("etcd endpoints are empty")
        return EtcdWatchStream(
            self._endpoints, prefix, start_revision=start_revision, opener=self._opener
        )


_GRPC_WATCH_METHOD = "/etcdserverpb.Watch/Watch"


def _pb_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _pb_int(field: int, value: int) -> bytes:
    return _pb_varint((field << 3) | 0) + _pb_varint(int(value))


def _pb_bytes(field: int, value: bytes) -> bytes:
    return _pb_varint((field << 3) | 2) + _pb_varint(len(value)) + value


def _pb_read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while True:
        if offset >= len(data):
            raise EtcdError("etcd gRPC message ended inside a varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, offset
        shift += 7
        if shift > 70:
            raise EtcdError("etcd gRPC message has an invalid varint")


def _pb_fields(data: bytes) -> list[tuple[int, int, Any]]:
    fields: list[tuple[int, int, Any]] = []
    offset = 0
    while offset < len(data):
        tag, offset = _pb_read_varint(data, offset)
        field = tag >> 3
        wire = tag & 7
        if wire == 0:
            value, offset = _pb_read_varint(data, offset)
        elif wire == 2:
            length, offset = _pb_read_varint(data, offset)
            end = offset + length
            if end > len(data):
                raise EtcdError("etcd gRPC message ended inside a field")
            value = data[offset:end]
            offset = end
        elif wire == 1:
            end = offset + 8
            if end > len(data):
                raise EtcdError("etcd gRPC message ended inside a fixed64 field")
            value = data[offset:end]
            offset = end
        elif wire == 5:
            end = offset + 4
            if end > len(data):
                raise EtcdError("etcd gRPC message ended inside a fixed32 field")
            value = data[offset:end]
            offset = end
        else:
            raise EtcdError(f"etcd gRPC message has unsupported wire type {wire}")
        fields.append((field, wire, value))
    return fields


def _encode_watch_request(message: dict[str, Any]) -> bytes:
    if "create_request" in message:
        create = message.get("create_request")
        if not isinstance(create, dict):
            raise EtcdError("etcd watch create_request is not an object")
        inner = b""
        key = base64.b64decode(str(create.get("key") or "").encode("ascii"))
        if key:
            inner += _pb_bytes(1, key)
        range_end = base64.b64decode(str(create.get("range_end") or "").encode("ascii"))
        if range_end:
            inner += _pb_bytes(2, range_end)
        start_revision = _as_int(create.get("start_revision")) or 0
        if start_revision:
            inner += _pb_int(3, start_revision)
        if create.get("progress_notify"):
            inner += _pb_int(4, 1)
        if create.get("prev_kv"):
            inner += _pb_int(6, 1)
        watch_id = _as_int(create.get("watch_id")) or 0
        if watch_id:
            inner += _pb_int(7, watch_id)
        return _pb_bytes(1, inner)
    if "cancel_request" in message:
        cancel = message.get("cancel_request")
        if not isinstance(cancel, dict):
            raise EtcdError("etcd watch cancel_request is not an object")
        watch_id = _as_int(cancel.get("watch_id")) or 0
        return _pb_bytes(2, _pb_int(1, watch_id))
    if "progress_request" in message:
        return _pb_bytes(3, b"")
    raise EtcdError("etcd watch request has no known request type")


def _decode_header(data: bytes) -> dict[str, str]:
    header: dict[str, str] = {}
    for field, wire, value in _pb_fields(data):
        if wire != 0:
            continue
        if field == 1:
            header["cluster_id"] = str(value)
        elif field == 2:
            header["member_id"] = str(value)
        elif field == 3:
            header["revision"] = str(value)
        elif field == 4:
            header["raft_term"] = str(value)
    return header


def _decode_kv(data: bytes) -> dict[str, str]:
    kv: dict[str, str] = {}
    for field, wire, value in _pb_fields(data):
        if field == 1 and wire == 2:
            kv["key"] = base64.b64encode(value).decode("ascii")
        elif field == 2 and wire == 0:
            kv["create_revision"] = str(value)
        elif field == 3 and wire == 0:
            kv["mod_revision"] = str(value)
        elif field == 4 and wire == 0:
            kv["version"] = str(value)
        elif field == 5 and wire == 2:
            kv["value"] = base64.b64encode(value).decode("ascii")
        elif field == 6 and wire == 0:
            kv["lease"] = str(value)
    return kv


def _decode_event(data: bytes) -> dict[str, Any]:
    event_type = 0
    kv: dict[str, str] = {}
    for field, wire, value in _pb_fields(data):
        if field == 1 and wire == 0:
            event_type = int(value)
        elif field == 2 and wire == 2:
            kv = _decode_kv(value)
    if event_type == 0:
        kind = "PUT"
    elif event_type == 1:
        kind = "DELETE"
    else:
        kind = str(event_type)
    return {"type": kind, "kv": kv}


def _decode_watch_response(data: bytes) -> bytes:
    result: dict[str, Any] = {"header": {}, "watch_id": "0"}
    events: list[dict[str, Any]] = []
    created = False
    canceled = False
    compact_revision = 0
    cancel_reason = ""
    for field, wire, value in _pb_fields(data):
        if field == 1 and wire == 2:
            result["header"] = _decode_header(value)
        elif field == 2 and wire == 0:
            result["watch_id"] = str(value)
        elif field == 3 and wire == 0:
            created = bool(value)
        elif field == 4 and wire == 0:
            canceled = bool(value)
        elif field == 5 and wire == 0:
            compact_revision = int(value)
        elif field == 6 and wire == 2:
            cancel_reason = value.decode("utf-8", "replace")
        elif field == 11 and wire == 2:
            events.append(_decode_event(value))
    if created:
        result["created"] = True
    if canceled:
        result["canceled"] = True
    if compact_revision:
        result["compact_revision"] = str(compact_revision)
    if cancel_reason:
        result["cancel_reason"] = cancel_reason
    if events:
        result["events"] = events
    return (json.dumps({"result": result}, separators=(",", ":")) + "\n").encode("utf-8")


def _grpc_channel_credentials() -> grpc.ChannelCredentials:
    import grpc

    from pathlib import Path

    from agent_gateway.common.security.link_tls import ClientTLS

    tls = ClientTLS.from_env("etcd")
    try:
        ca = Path(tls.ca_file).read_bytes() if tls.ca_file else None
        cert = Path(tls.cert_file).read_bytes() if tls.cert_file else None
        key = Path(tls.key_file).read_bytes() if tls.key_file else None
    except OSError as exc:
        raise EtcdError(f"etcd gRPC TLS material is unreadable: {exc}") from exc
    return grpc.ssl_channel_credentials(
        root_certificates=ca,
        private_key=key,
        certificate_chain=cert,
    )


def _grpc_target(url: str) -> tuple[str, bool]:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if not host:
        raise EtcdError(f"{url}: watch endpoint has no host")
    secure = parsed.scheme == "https"
    port = parsed.port or (443 if secure else 80)
    target = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
    return target, secure


class _GrpcWatchResponse:
    """Expose one etcd gRPC Watch stream through the JSON watch seam."""

    def __init__(self, *, url: str, channel: grpc.aio.Channel, call: Any) -> None:
        self._url = url
        self._channel = channel
        self._call = call
        self._queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue()
        self._closed = False
        self._first: bytes | None = None
        self._pump_task = asyncio.create_task(
            self._pump(), name="agentos-revocation-grpc-watch"
        )

    @property
    def status(self) -> int:
        return 200

    async def _pump(self) -> None:
        import grpc
        import grpc.aio

        try:
            async for raw in self._call:
                await self._queue.put(_decode_watch_response(raw))
        except asyncio.CancelledError:
            raise
        except grpc.aio.AioRpcError as exc:
            if not self._closed:
                code = exc.code()
                detail = f"{self._url}: gRPC {code.name}: {exc.details() or ''}"[:300]
                if code in (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.UNIMPLEMENTED):
                    await self._queue.put(_GrpcUnavailable(detail))
                else:
                    await self._queue.put(EtcdError(detail))
        except Exception as exc:  # noqa: BLE001 - reported to the stream reader
            if not self._closed:
                await self._queue.put(
                    EtcdError(f"{self._url}: {type(exc).__name__}: {exc}"[:300])
                )
        else:
            await self._queue.put(None)

    async def start(self, timeout: float) -> None:
        try:
            async with asyncio.timeout(timeout):
                item = await self._queue.get()
        except TimeoutError as exc:
            raise EtcdError(f"{self._url}: TimeoutError: watch did not respond") from exc
        if item is None:
            raise EtcdError(f"{self._url}: watch stream closed before the first response")
        if isinstance(item, BaseException):
            if isinstance(item, (EtcdError, _GrpcUnavailable)):
                raise item
            raise EtcdError(f"{self._url}: {type(item).__name__}: {item}"[:300]) from item
        self._first = item

    async def read(self, size: int) -> bytes:
        del size
        if self._first is not None:
            first, self._first = self._first, None
            return first
        item = await self._queue.get()
        if item is None:
            return b""
        if isinstance(item, BaseException):
            if isinstance(item, EtcdError):
                raise item
            raise EtcdError(f"{self._url}: {type(item).__name__}: {item}"[:300]) from item
        return item

    async def close(self) -> None:
        self._closed = True
        self._call.cancel()
        if not self._pump_task.done():
            self._pump_task.cancel()
        await asyncio.gather(self._pump_task, return_exceptions=True)
        await self._channel.close()


class _GrpcUnavailable(Exception):
    """The endpoint is not an etcd gRPC endpoint; let callers try HTTP."""


async def open_grpc_watch(
    url: str,
    body: AsyncIterator[bytes],
    *,
    ssl_context: ssl.SSLContext | None = None,
    grpc_credentials: grpc.ChannelCredentials | None = None,
    open_timeout: float = 10.0,
) -> WatchResponse:
    """Open one etcd Watch stream over gRPC and return after its first response.

    gRPC provides the bidirectional stream the subscription needs: create and
    progress requests travel on the same stream as the watch responses.
    """
    import grpc
    import grpc.aio

    del ssl_context
    target, secure = _grpc_target(url)
    credentials = grpc_credentials
    if secure and credentials is None:
        credentials = _grpc_channel_credentials()
    channel = (
        grpc.aio.secure_channel(target, credentials)
        if secure
        else grpc.aio.insecure_channel(target)
    )

    async def _requests() -> AsyncIterator[bytes]:
        try:
            async for raw in body:
                try:
                    message = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise EtcdError(f"{url}: invalid watch request: {exc}") from exc
                if not isinstance(message, dict):
                    raise EtcdError(f"{url}: watch request is not a JSON object")
                create = message.get("create_request")
                if isinstance(create, dict):
                    start_revision = _as_int(create.get("start_revision")) or 0
                    if start_revision > 1:
                        # etcd 3.5 does not answer progress requests for a watch
                        # whose start_revision is ahead of the current revision.
                        # Anchor at the snapshot revision instead of snapshot+1;
                        # replayed events at that revision are already deduplicated.
                        create = dict(create)
                        create["start_revision"] = str(start_revision - 1)
                        message = {**message, "create_request": create}
                yield _encode_watch_request(message)
        finally:
            aclose = getattr(body, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except (RuntimeError, asyncio.CancelledError):
                    pass

    request_stream = _requests()
    call = channel.stream_stream(
        _GRPC_WATCH_METHOD,
        request_serializer=lambda value: value,
        response_deserializer=lambda value: value,
    )(request_stream)
    response = _GrpcWatchResponse(url=url, channel=channel, call=call)
    try:
        await response.start(open_timeout)
    except BaseException:
        try:
            await response.close()
        finally:
            aclose = getattr(request_stream, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except (RuntimeError, asyncio.CancelledError):
                    pass
        raise
    return response


async def open_etcd_watch(
    url: str,
    body_factory: WatchBodyFactory,
    *,
    ssl_context: ssl.SSLContext | None = None,
    grpc_credentials: grpc.ChannelCredentials | None = None,
    open_timeout: float = 10.0,
) -> WatchResponse:
    """Prefer etcd's native gRPC Watch; use HTTP JSON only for non-gRPC endpoints."""
    parsed = urlparse(url)
    path = parsed.path or ""
    # EtcdWatchStream appends /v3/watch to its endpoint. Strip only that suffix
    # when deciding whether the endpoint itself carries a proxy path prefix.
    watch_suffix = "/v3/watch"
    base_path = path[: -len(watch_suffix)] if path.endswith(watch_suffix) else path
    path_prefixed = base_path not in ("", "/") or bool(parsed.query) or bool(parsed.fragment)
    # A URL prefix is part of the snapshot's service identity. gRPC cannot
    # express that prefix, and a custom SSLContext cannot be translated into
    # gRPC ChannelCredentials; both cases stay on the HTTP path.
    http_only = path_prefixed or (
        parsed.scheme == "https" and ssl_context is not None and grpc_credentials is None
    )
    if http_only:
        return await open_aiohttp_watch(
            url,
            body_factory(),
            ssl_context=ssl_context,
            open_timeout=open_timeout,
        )

    try:
        return await open_grpc_watch(
            url,
            body_factory(),
            ssl_context=ssl_context,
            grpc_credentials=grpc_credentials,
            open_timeout=open_timeout,
        )
    except _GrpcUnavailable:
        pass

    return await open_aiohttp_watch(
        url,
        body_factory(),
        ssl_context=ssl_context,
        open_timeout=open_timeout,
    )


async def open_aiohttp_watch(
    url: str,
    body: AsyncIterator[bytes],
    *,
    ssl_context: ssl.SSLContext | None = None,
    open_timeout: float = 10.0,
) -> WatchResponse:
    """Open a watch request with ``aiohttp`` and return once etcd has answered its status.

    ``open_timeout`` bounds connecting and waiting for that status. Transport
    failures become :class:`EtcdError`, so callers need no knowledge of the HTTP
    client in use. Reads on the returned response never time out: a silent
    stream is the caller's business, detected through progress requests.
    """
    connector = (
        aiohttp.TCPConnector(ssl=ssl_context) if ssl_context is not None else aiohttp.TCPConnector()
    )
    session = aiohttp.ClientSession(
        connector=connector, timeout=aiohttp.ClientTimeout(total=None)
    )
    try:
        async with asyncio.timeout(open_timeout):
            response = await session.post(
                url, data=body, headers={"Content-Type": "application/json"}
            )
    except asyncio.CancelledError:
        await session.close()
        raise
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError) as exc:
        await session.close()
        raise EtcdError(f"{url}: {type(exc).__name__}: {exc}"[:300]) from exc
    return _AiohttpWatchResponse(session, response)


class _AiohttpWatchResponse:
    """Adapt an ``aiohttp`` response to :class:`WatchResponse`."""

    def __init__(self, session: aiohttp.ClientSession, response: aiohttp.ClientResponse) -> None:
        self._session = session
        self._response = response

    @property
    def status(self) -> int:
        return int(self._response.status)

    async def read(self, size: int) -> bytes:
        return await self._response.content.read(size)

    async def close(self) -> None:
        self._response.close()
        await self._session.close()


async def _chunks(response: WatchResponse) -> AsyncIterator[bytes]:
    while True:
        chunk = await response.read(_READ_CHUNK_BYTES)
        if not chunk:
            return
        yield chunk


async def _close_quietly(response: WatchResponse) -> None:
    try:
        await response.close()
    except Exception:  # noqa: BLE001 - closing must not hide the failure that caused it
        logger.warning("[RevocationWatch] close failed", exc_info=True)


async def _error_detail(response: WatchResponse) -> str:
    """Read a short error body; a transport failure becomes part of the message."""
    try:
        return (await response.read(256)).decode("utf-8", "replace").strip()
    except Exception as exc:  # noqa: BLE001 - the refusal itself matters more than its body
        return f"unreadable body ({type(exc).__name__}: {exc})"


def _parse_messages(payload: Any) -> list[WatchMessage]:
    """Turn one ``WatchResponse`` into messages; refuse anything etcd did not mean for us."""
    if not isinstance(payload, dict):
        raise EtcdError("etcd watch sent a message that is not a JSON object")
    failure = payload.get("error") or payload.get("message")
    if failure:
        raise EtcdError(f"etcd watch failed: {_preview(failure)}")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise EtcdError("etcd watch sent a message without a result")
    header = result.get("header")
    revision = _as_int(header.get("revision")) if isinstance(header, dict) else None
    if revision is None:
        raise EtcdError("etcd watch sent a message without a header revision")

    compact_revision = _as_int(result.get("compact_revision")) or 0
    if result.get("canceled") or compact_revision:
        raise EtcdWatchCanceled(
            reason=str(result.get("cancel_reason") or ""), compact_revision=compact_revision
        )
    if result.get("created"):
        watch_id = _as_int(result.get("watch_id"))
        if watch_id is None or watch_id < 0:
            raise EtcdError("etcd watch creation confirmation has no watch id")
        return [WatchCreated(watch_id=watch_id, revision=revision)]
    events = result.get("events") or []
    if not isinstance(events, list):
        raise EtcdError("etcd watch sent events that are not a list")
    if not events:
        # etcd leaves a progress notification unmarked: it is a response with a
        # revision and no events, sent for a watcher that has caught up.
        if revision <= 0:
            raise EtcdError("etcd watch sent an empty message without a revision")
        return [WatchProgress(revision=revision)]
    return [_parse_event(event, revision) for event in events]


def _parse_event(event: Any, revision: int) -> WatchMessage:
    if not isinstance(event, dict):
        raise EtcdError("etcd watch sent an event that is not an object")
    kv = event.get("kv")
    encoded_key = kv.get("key") if isinstance(kv, dict) else None
    if not isinstance(encoded_key, str):
        raise EtcdError("etcd watch sent an event without a key")
    try:
        key = base64.b64decode(encoded_key.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError) as exc:
        raise EtcdError("etcd watch sent an event with an undecodable key") from exc
    mod_revision = _as_int(kv.get("mod_revision")) or 0
    kind = event.get("type")
    if kind == "DELETE":
        return WatchDeleted(key=key, mod_revision=mod_revision, revision=revision)
    if kind == "PUT":
        value = kv.get("value") or ""
        try:
            raw = base64.b64decode(value.encode("ascii"), validate=True) if value else b""
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise EtcdError("etcd watch sent an event with an undecodable value") from exc
        return WatchPut(key=key, value=raw, mod_revision=mod_revision, revision=revision)
    raise EtcdError(f"etcd watch sent an unknown event type {_preview(kind)}")


def _as_int(value: Any) -> int | None:
    """Parse an int64 field; the JSON gateway sends int64 as a decimal string."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _encode(message: dict[str, Any]) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode("utf-8")


def _preview(value: Any) -> str:
    """Short rendering of an untrusted field for an error message."""
    return repr(str(value)[:64])


__all__ = [
    "EtcdRevocationStore",
    "EtcdWatchCanceled",
    "EtcdWatchClosed",
    "EtcdWatchStalled",
    "EtcdWatchStream",
    "WatchBodyFactory",
    "WatchCreated",
    "WatchDeleted",
    "WatchMessage",
    "WatchOpener",
    "WatchProgress",
    "WatchPut",
    "WatchResponse",
    "open_aiohttp_watch",
]
