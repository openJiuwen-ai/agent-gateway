# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""etcd v3 access for account revocations: a linearizable snapshot and one duplex watch stream.

``EtcdJsonClient.watch_prefix`` yields bare KV batches, so a caller cannot tell
a watcher's creation confirmation, a cancel, a compaction or a progress
notification apart, and it cannot request progress on the stream it reads. The
stream defined here keeps those facts, which is what a subscription that gates
traffic needs. Nothing in this module writes to etcd.

etcd's JSON gateway carries a whole bidirectional watch stream on a single HTTP
request: the request body is a sequence of ``WatchRequest`` JSON objects and the
response body a sequence of ``WatchResponse`` objects. The request body is kept
open and given ``progress_request`` messages while the response is being read.
That needs an HTTP client which can send and receive at the same time:
``aiohttp`` can, the ``httpx`` client behind ``EtcdJsonClient`` cannot.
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
from typing import Any, Protocol

import aiohttp

from agent_gateway.common.etcd.client import (
    EtcdError,
    EtcdJsonClient,
    EtcdRangeResult,
    _normalize_endpoint,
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


#: Opens ``POST url`` with *body* as a still-open request body and returns the response.
WatchOpener = Callable[[str, AsyncIterator[bytes]], Awaitable[WatchResponse]]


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
                response = await self._opener(url, self._request_body())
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
        request_timeout: float = 10.0,
        open_timeout: float = 10.0,
        kv_client: EtcdJsonClient | None = None,
        opener: WatchOpener | None = None,
    ) -> None:
        if kv_client is None:
            self._kv = EtcdJsonClient(
                list(endpoints), timeout=request_timeout, ssl_context=ssl_context
            )
        else:
            # ``endpoints`` would otherwise be silently ignored; a caller that
            # points the range reads and the watch at different clusters must
            # learn that at construction, not while debugging a watch.
            given = [item for item in (_normalize_endpoint(ep) for ep in endpoints) if item]
            if given != list(kv_client.endpoints):
                raise ValueError(
                    "endpoints must match the kv client's endpoints when kv_client is given"
                )
            self._kv = kv_client
        self._endpoints = self._kv.endpoints
        self._opener = opener or partial(
            open_aiohttp_watch, ssl_context=ssl_context, open_timeout=open_timeout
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
    "WatchCreated",
    "WatchDeleted",
    "WatchMessage",
    "WatchOpener",
    "WatchProgress",
    "WatchPut",
    "WatchResponse",
    "open_aiohttp_watch",
]
