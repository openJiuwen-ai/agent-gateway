"""Minimal etcd v3 gRPC-gateway JSON client (httpx, no grpc extra).

Shared infrastructure, used by the cron store and AgentOS config updater.
"""

from __future__ import annotations

import base64
import json
import logging
import ssl
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, AsyncIterator
from urllib.parse import urlparse

import httpx

from agent_gateway.common.security.link_tls import ClientTLS, LinkTLSError

logger = logging.getLogger(__name__)

#: etcd answers an idle watcher with event-less progress notifications, but only
#: every ``--experimental-watch-progress-notify-interval`` (etcd default: 10m).
#: The read timeout bounds how long we accept *zero bytes*, so it MUST stay above
#: that server interval: with a 60s timeout a perfectly healthy idle watch would
#: be torn down every minute. Keep this above the etcd default of 600s.
_WATCH_PROGRESS_NOTIFY = True
_WATCH_READ_TIMEOUT = 900.0
#: Periodic reconcile must outlast the read timeout, otherwise a silent stream
#: would be recycled by the timeout before reconcile is ever reached.
_WATCH_RECONCILE_SECONDS = 1800.0


class EtcdError(RuntimeError):
    """etcd request failed."""


class EtcdWatchReconciled(EtcdError):
    """The watch stream ended on purpose for a periodic full re-read.

    Not a failure: the connection looked healthy, we just want the caller's
    reconnect path to re-range the whole prefix. Callers must treat this as a
    normal recycle -- reset their backoff and do not log it as an error.
    """


class EtcdCasError(EtcdError):
    """Compare-and-swap lost (ModRevision mismatch)."""


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str | None) -> bytes:
    if not text:
        return b""
    return base64.b64decode(text.encode("ascii"))


def prefix_range_end(prefix: bytes) -> bytes:
    """etcd range_end for a prefix scan (increment last non-0xFF byte)."""
    arr = bytearray(prefix)
    for i in range(len(arr) - 1, -1, -1):
        if arr[i] < 0xFF:
            arr[i] += 1
            return bytes(arr[: i + 1])
    return b"\x00"


def _normalize_endpoint(url: str) -> str:
    text = str(url or "").strip().rstrip("/")
    if not text:
        return ""
    parsed = urlparse(text if "://" in text else f"http://{text}")
    if parsed.scheme not in ("http", "https"):
        return ""
    if not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}"


def etcd_ssl_context(endpoints: Iterable[str]) -> ssl.SSLContext | None:
    """TLS for *endpoints* from ``AGENT_GATEWAY_ETCD_TLS_*``; raises on bad settings."""
    tls = ClientTLS.from_env("etcd")
    if not tls.configured:
        return None
    try:
        normalized = [_normalize_endpoint(item) for item in endpoints if str(item or "").strip()]
    except ValueError as exc:
        raise LinkTLSError("AGENT_GATEWAY_ETCD_TLS_* requires valid HTTPS endpoints") from exc
    if "" in normalized:
        raise LinkTLSError("AGENT_GATEWAY_ETCD_TLS_* requires valid HTTPS endpoints")
    return tls.ssl_context(*normalized)


@dataclass
class EtcdKv:
    key: bytes
    value: bytes
    mod_revision: int = 0
    create_revision: int = 0
    version: int = 0


@dataclass
class EtcdRangeResult:
    kvs: list[EtcdKv] = field(default_factory=list)
    revision: int = 0


def _parse_kv(item: dict[str, Any]) -> EtcdKv | None:
    if not isinstance(item, dict):
        return None
    try:
        return EtcdKv(
            key=_unb64(str(item.get("key") or "")),
            value=_unb64(str(item.get("value") or "")),
            mod_revision=int(item.get("mod_revision") or 0),
            create_revision=int(item.get("create_revision") or 0),
            version=int(item.get("version") or 0),
        )
    except (TypeError, ValueError):
        return None


class EtcdJsonClient:
    """httpx client for etcd ``/v3/kv/*`` and ``/v3/watch`` JSON APIs."""

    def __init__(
        self,
        endpoints: list[str],
        *,
        timeout: float = 10.0,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._endpoints = [
            ep for ep in (_normalize_endpoint(item) for item in endpoints) if ep
        ]
        self._timeout = float(timeout)
        self._ssl_context = ssl_context
        self._index = 0
        self._client: httpx.AsyncClient | None = None

    @property
    def endpoints(self) -> list[str]:
        return list(self._endpoints)

    def _next_base(self) -> str:
        if not self._endpoints:
            raise EtcdError("etcd endpoints are empty")
        base = self._endpoints[self._index % len(self._endpoints)]
        self._index += 1
        return base

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                verify=self._ssl_context if self._ssl_context is not None else True,
            )
        return self._client

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            await client.aclose()

    async def _post_json(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        client = await self._http()
        for _ in range(max(1, len(self._endpoints))):
            base = self._next_base()
            url = f"{base}{path}"
            try:
                resp = await client.post(url, json=body)
                data = resp.json() if resp.content else {}
                if not isinstance(data, dict):
                    data = {}
                if resp.status_code >= 400 or data.get("error") or data.get("message"):
                    msg = str(
                        data.get("error")
                        or data.get("message")
                        or f"HTTP {resp.status_code}"
                    )
                    raise EtcdError(f"{url}: {msg}")
                return data
            except (httpx.HTTPError, EtcdError, json.JSONDecodeError) as exc:
                last_error = exc
                logger.warning("[etcd] request failed endpoint=%s path=%s error=%s", base, path, exc)
                continue
        raise EtcdError(str(last_error or "etcd request failed"))

    @staticmethod
    def _header_revision(payload: dict[str, Any]) -> int:
        header = payload.get("header") if isinstance(payload, dict) else None
        if not isinstance(header, dict):
            return 0
        try:
            return int(header.get("revision") or 0)
        except (TypeError, ValueError):
            return 0

    async def range(
        self,
        key: bytes,
        *,
        range_end: bytes | None = None,
        strict: bool = False,
    ) -> EtcdRangeResult:
        body: dict[str, Any] = {"key": _b64(key)}
        if range_end is not None:
            body["range_end"] = _b64(range_end)
        payload = await self._post_json("/v3/kv/range", body)
        kvs: list[EtcdKv] = []
        revision = self._header_revision(payload)
        raw_kvs = payload.get("kvs", [])
        if strict and (
            revision <= 0 or not isinstance(raw_kvs, list) or payload.get("more")
            or str(payload.get("count", len(raw_kvs))) != str(len(raw_kvs))
        ):
            raise EtcdError("invalid or incomplete etcd range response")
        if isinstance(raw_kvs, list):
            for item in raw_kvs:
                parsed = _parse_kv(item)
                if strict and (
                    parsed is None or not 0 < parsed.mod_revision <= revision
                    or not (key <= parsed.key < range_end if range_end else parsed.key == key)
                ):
                    raise EtcdError("invalid etcd range entry")
                if parsed is not None:
                    kvs.append(parsed)
        return EtcdRangeResult(kvs=kvs, revision=revision)

    async def put(self, key: bytes, value: bytes) -> int:
        payload = await self._post_json(
            "/v3/kv/put",
            {"key": _b64(key), "value": _b64(value)},
        )
        return self._header_revision(payload)

    async def delete(self, key: bytes) -> int:
        payload = await self._post_json(
            "/v3/kv/deleterange",
            {"key": _b64(key)},
        )
        return self._header_revision(payload)

    async def put_if_mod_revision(
        self,
        key: bytes,
        value: bytes,
        *,
        mod_revision: int,
    ) -> int:
        """CAS put: succeed only when key's ModRevision equals ``mod_revision``.

        ``mod_revision=0`` means the key must not exist.
        """
        return await self.put_and_delete_if_unchanged(key, value, mod_revision=mod_revision)

    async def put_and_delete_if_unchanged(
        self,
        key: bytes,
        value: bytes,
        *,
        mod_revision: int,
        snapshot_prefix: bytes | None = None,
        snapshot_revision: int = 0,
        delete_keys: Iterable[bytes] = (),
    ) -> int:
        """CAS a key and delete selected keys from a scanned prefix atomically.

        The range comparison guards against inserts and replacements since the
        scan. Concurrent removals need no guard: deletes are idempotent.
        """
        compare = [{
            "result": "EQUAL", "target": "MOD", "key": _b64(key),
            "mod_revision": str(int(mod_revision)),
        }]
        if snapshot_prefix is not None:
            if not snapshot_prefix or snapshot_revision <= 0:
                raise ValueError("invalid etcd snapshot")
            compare.append({
                "result": "LESS", "target": "MOD", "key": _b64(snapshot_prefix),
                "range_end": _b64(prefix_range_end(snapshot_prefix)),
                "mod_revision": str(snapshot_revision + 1),
            })
        success = [{"request_put": {"key": _b64(key), "value": _b64(value)}}]
        for target in delete_keys:
            if snapshot_prefix is None or not target.startswith(snapshot_prefix):
                raise ValueError("delete outside etcd snapshot")
            success.append({"request_delete_range": {"key": _b64(target)}})
        payload = await self._post_json(
            "/v3/kv/txn", {"compare": compare, "success": success, "failure": []},
        )
        if payload.get("succeeded") is not True:
            raise EtcdCasError("etcd revision comparison failed")
        revision = self._header_revision(payload)
        if revision <= 0:
            raise EtcdError("missing etcd transaction revision")
        return revision

    async def watch_prefix(
        self,
        prefix: bytes,
        *,
        start_revision: int | None = None,
        read_timeout_seconds: float | None = None,
        reconcile_seconds: float | None = None,
    ) -> AsyncIterator[list[EtcdKv]]:
        """Yield batches of changed kvs until the stream dies.

        ``read_timeout_seconds`` bounds the silence between *any* two reads.
        With ``progress_notify`` enabled etcd answers an idle watcher with
        event-less responses, so a healthy connection keeps producing bytes and
        a silent one is a dead peer rather than an idle one. It defaults to
        :data:`_WATCH_READ_TIMEOUT`; pass ``0`` to disable it entirely.

        ``reconcile_seconds`` ends the stream periodically even when it looks
        healthy, so the caller's reconnect path re-ranges the whole prefix.
        This covers the second kind of "false alive": bytes keep flowing but
        change events are no longer delivered, which no read timeout can see.
        It defaults to :data:`_WATCH_RECONCILE_SECONDS`; pass ``0`` to disable
        it. When it fires, :class:`EtcdWatchReconciled` is raised -- callers
        must treat that as a normal recycle, not a failure.
        """
        if not self._endpoints:
            raise EtcdError("etcd endpoints are empty")
        client = await self._http()
        body = {
            "create_request": {
                "key": _b64(prefix),
                "range_end": _b64(prefix_range_end(prefix)),
                "progress_notify": _WATCH_PROGRESS_NOTIFY,
            }
        }
        if start_revision is not None and int(start_revision) > 0:
            body["create_request"]["start_revision"] = str(int(start_revision))
        read_timeout = (
            _WATCH_READ_TIMEOUT if read_timeout_seconds is None else read_timeout_seconds
        )
        reconcile_after = (
            _WATCH_RECONCILE_SECONDS if reconcile_seconds is None else reconcile_seconds
        )
        last_error: Exception | None = None
        for _ in range(max(1, len(self._endpoints))):
            base = self._next_base()
            url = f"{base}/v3/watch"
            try:
                async with client.stream(
                    "POST",
                    url,
                    json=body,
                    timeout=httpx.Timeout(None, read=read_timeout) if read_timeout else None,
                ) as resp:
                    if resp.status_code >= 400:
                        raise EtcdError(f"{url}: HTTP {resp.status_code}")
                    deadline = (
                        time.monotonic() + reconcile_after if reconcile_after else None
                    )
                    async for events in _iter_watch_events(resp):
                        if deadline is not None and time.monotonic() >= deadline:
                            # Deliberate recycle, not a failure: raise a dedicated
                            # signal so callers can skip backoff and error logs.
                            # Must not be swallowed by the endpoint loop below.
                            logger.info("[etcd] watch reconcile interval reached endpoint=%s", base)
                            raise EtcdWatchReconciled("etcd watch reconcile interval reached")
                        if events:
                            yield events
                return
            except EtcdWatchReconciled:
                raise
            except (httpx.HTTPError, EtcdError, json.JSONDecodeError) as exc:
                last_error = exc
                logger.warning("[etcd] watch failed endpoint=%s error=%s", base, exc)
                continue
        raise EtcdError(str(last_error or "etcd watch failed"))


async def _iter_watch_events(resp: httpx.Response) -> AsyncIterator[list[EtcdKv]]:
    """Yield one batch per decoded watch response, progress ones included.

    Progress notifications carry no events, so the caller receives an empty
    batch for them. Surfacing them (rather than filtering them out) is what
    lets the periodic reconcile deadline advance on an idle-but-healthy stream.
    """
    decoder = json.JSONDecoder()
    buf = ""
    async for chunk in resp.aiter_text():
        buf += chunk
        buf = buf.lstrip()
        while buf:
            try:
                obj, idx = decoder.raw_decode(buf)
            except json.JSONDecodeError:
                break
            buf = buf[idx:].lstrip()
            yield _extract_watch_kvs(obj)


def _extract_watch_kvs(obj: Any) -> list[EtcdKv]:
    if not isinstance(obj, dict):
        return []
    result = obj.get("result") if isinstance(obj.get("result"), dict) else obj
    if not isinstance(result, dict):
        return []
    if result.get("canceled") or result.get("compact_revision"):
        raise EtcdError(str(result.get("cancel_reason") or "watch canceled or compacted"))
    raw_events = result.get("events") or []
    if not isinstance(raw_events, list):
        return []
    out: list[EtcdKv] = []
    for item in raw_events:
        if not isinstance(item, dict):
            continue
        kv = item.get("kv") if isinstance(item.get("kv"), dict) else item
        if not isinstance(kv, dict):
            continue
        parsed = _parse_kv(kv)
        if parsed is not None:
            out.append(parsed)
    return out
