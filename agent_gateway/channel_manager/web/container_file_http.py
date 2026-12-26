# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway WebChannel ``/file-api`` HTTP routes (agentos_router, same port as ``/ws``)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Annotated, Any, Mapping
from urllib.parse import quote

import anyio
import httpx
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Receive, Scope, Send

from agent_gateway.telemetry import (
    bind_request_trace,
    current_request_trace,
    start_request_trace,
)
from agent_gateway.trace_context import trace_context_from_headers

from agent_gateway.routing.container_files import (
    AgentOSFileTransferError,
    parse_single_byte_range,
    upload_size_error,
    validate_file_mode,
)

if TYPE_CHECKING:
    from agent_gateway.channel_manager.web.web_connect import WebChannel

logger = logging.getLogger(__name__)

FILE_API_PREFIX = "/file-api"
MAX_UPLOAD_COUNT = 20
_STREAM_CHUNK = 65536
_VERIFIED_ASSET_TOKEN_KIND = "verified_asset_v1"
# Keep the verified-download wire chunk bound aligned with AgentServer.
_VERIFIED_DOWNLOAD_CHUNK_MAX_BYTES = 512 * 1024


def _file_exception_outcome(exc: BaseException) -> str:
    if isinstance(exc, (asyncio.CancelledError, ClientDisconnect)):
        return "cancelled"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    return "failed"


async def _close_file_transfer(transfer):
    try:
        with anyio.CancelScope(shield=True):
            await transfer.__aexit__(None, None, None)
    except Exception:
        logger.warning("Failed to close native file transfer", exc_info=True)


class _FileStreamingResponse(StreamingResponse):
    """Observe stream interruptions. Only native downloads own a transfer to close."""

    def __init__(self, content, *, transfer=None, status_code=200, media_type=None, headers=None):
        super().__init__(content, status_code=status_code, media_type=media_type, headers=headers)
        self._transfer = transfer
        # Starlette may consume the stream in a different task.
        self._transfer_trace = current_request_trace()

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        except BaseException as exc:
            operation = self._transfer_trace
            if operation is not None and operation.channel == "file-api":
                outcome = _file_exception_outcome(exc)
                # Older ASGI versions can consume a cancellation on disconnect.
                operation.record_outcome(outcome, reason="file_stream_interrupted")
                operation.event("file.stream.interrupted", {"outcome": outcome})
            raise

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self._transfer is not None:
                await _close_file_transfer(self._transfer)


class _TransferFileSource:
    def __init__(self, upstream, transfer):
        self.upstream = upstream
        self.transfer = transfer

    def __aiter__(self):
        return self.upstream.aiter_bytes(chunk_size=_STREAM_CHUNK)

    async def aclose(self):
        await _close_file_transfer(self.transfer)


class _ManagedFileResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()


async def _file_read_response(request, result):
    from agent_gateway.extensions_v2.business_models import FileRead, Rejected
    from agent_gateway.extensions_v2.business_streams import ManagedStream

    if isinstance(result, Rejected):
        return _error_json(error=result.message, code=result.code)
    if not isinstance(result, FileRead) or not isinstance(result.content, (bytes, ManagedStream)):
        return _error_json(error='invalid file result', code='INTERNAL_ERROR')
    content = result.content
    streaming = False
    try:
        metadata = result.metadata
        headers = {
            name.lower(): str(value) for name, value in metadata.get('headers', {}).items()
            if name.lower() in {
                'content-range', 'accept-ranges', 'content-length', 'content-type',
                'content-disposition', 'content-security-policy',
            }
        }
        headers['cache-control'] = 'no-store'
        headers['x-content-type-options'] = 'nosniff'
        headers.setdefault('content-security-policy', 'sandbox')
        status = int(metadata.get('status_code', 200))
        media_type = metadata.get('media_type', 'application/octet-stream')
        if request.method == 'HEAD' or status in (204, 304, 416):
            if isinstance(content, bytes):
                headers.setdefault('content-length', str(len(content)))
            return Response(status_code=status, headers=headers, media_type=media_type)
        if isinstance(content, bytes):
            return Response(content, status_code=status, headers=headers, media_type=media_type)
        response = _ManagedFileResponse(content, status_code=status, headers=headers, media_type=media_type)
        streaming = True
        return response
    finally:
        if isinstance(content, ManagedStream) and not streaming:
            with anyio.CancelScope(shield=True):
                await content.aclose()


async def _native_file_response(client, *, request, user_id, path, session_id, agent_type=None,
                                attachment=False):
    from agent_gateway.extensions_v2.business_models import BusinessContext, FileInput, FileRead, Rejected
    from agent_gateway.extensions_v2.business_runtime import invoke_business
    from agent_gateway.extensions_v2.business_streams import wrap_stream
    from agent_gateway.routing.container_files import normalize_agent_file_download_path

    async def native(value):
        if value.operation != 'download' or value.target is not None:
            return Rejected('NOT_SUPPORTED', 'unsupported native file operation')
        try:
            current_path = normalize_agent_file_download_path(value.path)
        except AgentOSFileTransferError as exc:
            return Rejected(exc.code, str(exc))
        if '\x00' in current_path:
            return Rejected('BAD_REQUEST', 'path must not contain NUL')
        transfer = client.open_container_file(
            user_id=user_id, path=current_path, session_id=session_id, agent_type=agent_type,
            byte_range=value.options.get('range'),
        )
        upstream = await transfer.__aenter__()
        retained = False
        try:
            headers = {'Cache-Control': 'no-store'}
            for name in ('Content-Range', 'Accept-Ranges'):
                if name in upstream.headers:
                    headers[name] = upstream.headers[name]
            if upstream.status_code == 416:
                return FileRead(b'', {'status_code': 416, 'headers': headers})
            if 'Content-Length' in upstream.headers:
                headers['Content-Length'] = upstream.headers['Content-Length']
            if attachment:
                filename = current_path.rsplit('/', 1)[-1] or 'download'
                headers['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(filename, safe='')}"
            media_type = mimetypes.guess_type(current_path)[0] or 'application/octet-stream'
            upstream_type = upstream.headers.get('Content-Type', '')
            if upstream_type and upstream_type.split(';', 1)[0].strip().lower() != 'application/octet-stream':
                headers['Content-Type'] = upstream_type
            if request.method == 'HEAD' and 'Content-Length' not in headers:
                if upstream.status_code == 206:
                    content_range = re.fullmatch(r'bytes (\d+)-(\d+)/(?:\d+|\*)', headers.get('Content-Range', ''))
                    if content_range is None or int(content_range[2]) < int(content_range[1]):
                        raise AgentOSFileTransferError('Invalid ADX Content-Range', code='SERVICE_UNAVAILABLE')
                    headers['Content-Length'] = str(int(content_range[2]) - int(content_range[1]) + 1)
                elif 'adx_file_size' in upstream.extensions:
                    headers['Content-Length'] = str(upstream.extensions['adx_file_size'])
            content = wrap_stream(_TransferFileSource(upstream, transfer))
            retained = True
            return FileRead(content, {'status_code': upstream.status_code, 'headers': headers, 'media_type': media_type})
        finally:
            if not retained:
                await _close_file_transfer(transfer)

    with anyio.CancelScope(shield=True):
        result = await invoke_business(
            'gateway.southbound_file',
            FileInput(BusinessContext(protocol='http', phase='southbound_file', principal_id=user_id,
                                      session_id=session_id), 'download', path,
                      options={'range': request.headers.get('Range')}),
            native,
        )
    return await _file_read_response(request, result)


class RawFileQuery(BaseModel):
    """Query bundle for ``GET /file-api/raw-file`` (G.FNM.03)."""

    model_config = ConfigDict(populate_by_name=True)

    path: str = Field(..., min_length=1)
    session_id: str = ""
    user_id: str | None = None
    agent_type: str | None = None
    offset: int | None = None
    limit: int | None = None
    # HTTP query name remains ``format``; avoid shadowing builtin ``format``.
    response_format: str = Field(default="binary", alias="format")


class FileContentGetQuery(BaseModel):
    """Query bundle for ``GET /file-api/file-content`` (G.FNM.03)."""

    path: str = Field(..., min_length=1)
    session_id: str = ""
    user_id: str | None = None
    agent_type: str | None = None
    encoding: str = "utf-8"


class ListFilesQuery(BaseModel):
    """Query bundle for ``GET /file-api/list-files`` and ``/list-markdown``."""

    model_config = ConfigDict(populate_by_name=True)

    # HTTP query name remains ``dir``; avoid shadowing builtin ``dir``.
    dir_path: str = Field(default="", alias="dir")
    session_id: str = ""
    user_id: str | None = None
    agent_type: str | None = None
    recursive: bool = False
    max_depth: int = 0


class UploadForm(BaseModel):
    """Form bundle for ``POST /file-api/upload`` (G.FNM.03)."""

    model_config = ConfigDict(populate_by_name=True)

    # HTTP form name remains ``dir``; avoid shadowing builtin ``dir``.
    dir_prefix: str = Field(default="", alias="dir")
    session_id: str = ""
    user_id: str | None = None
    agent_type: str | None = None
    mode: str | None = None


class MkdirQuery(BaseModel):
    """Query bundle for ``POST /file-api/mkdir``."""

    path: str = ""
    session_id: str = ""
    user_id: str | None = None
    agent_type: str | None = None
    mode: str | None = None
    recursive: bool = False


def _status_for_transfer_code(code: str, upstream_status: int | None = None) -> int:
    normalized = str(code or "").strip().upper()
    if normalized in {
        "BAD_REQUEST",
        "INVALID_PATH",
        "MISSING_FILE_PATH",
        "MISSING_SESSION_ID",
        "MISSING_FILE_CONTENT",
        "ONLY_MARKDOWN_SUPPORTED",
        "FORBIDDEN_DIR",
        "INVALID_ARGUMENT",
        "NOT_SUPPORTED",
    }:
        return 400
    if normalized in {"UNAUTHORIZED", "AUTH_REQUIRED"}:
        return 401
    if normalized in {
        "FORBIDDEN",
        "FORBIDDEN_EXTENSION",
        "FORBIDDEN_PATH",
        "USER_MISMATCH",
    }:
        return 403
    if normalized in {"NOT_FOUND", "INSTANCE_NOT_FOUND", "FILE_NOT_FOUND"}:
        return 404
    if normalized == "CONFLICT":
        return 409
    if normalized == "GONE":
        return 410
    if normalized in {"PAYLOAD_TOO_LARGE", "FILE_TOO_LARGE"}:
        return 413
    if normalized == "RANGE_NOT_SATISFIABLE":
        return 416
    if normalized in {"LIST_NOT_SUPPORTED", "NOT_IMPLEMENTED"}:
        return 501
    return upstream_status if upstream_status is not None and 400 <= upstream_status < 500 else 502


def _transfer_error_response(exc: AgentOSFileTransferError) -> JSONResponse:
    return _error_json(error=str(exc), code=exc.code, status_code=_status_for_transfer_code(exc.code, exc.status_code))


def _error_json(*, error: str, code: str | None = None, status_code: int | None = None) -> JSONResponse:
    payload: dict[str, Any] = {"error": error}
    if code:
        payload["code"] = code
    status = status_code if status_code is not None else _status_for_transfer_code(code or "INTERNAL_ERROR")
    return JSONResponse(status_code=status, content=payload)


def _request_remote(request: Request) -> str:
    client = getattr(request, "client", None)
    host = str(getattr(client, "host", "") or "").strip()
    port = getattr(client, "port", None)
    if host and port:
        return f"{host}:{port}"
    return host


class FileApiUserMismatch(Exception):
    """Request ``user_id`` does not match the IAM identity bound to the token."""


def _header_user_id(request: Request) -> str:
    return str(
        request.headers.get("x-user-id") or request.headers.get("X-User-Id") or ""
    ).strip()


def _token_identities(request: Request) -> frozenset[str]:
    """IAM identities bound after ``authenticate_http`` succeeds.

    Used only for USER_MISMATCH. Routing still uses the request ``user_id``
    (or IAM username when omitted) so workspace paths stay
    ``/home/agentos/users/<claimed>`` instead of the IAM UUID.
    """
    ids: set[str] = set()
    uid = str(getattr(request.state, "agentos_iam_user_id", "") or "").strip()
    if uid:
        ids.add(uid)
    username = str(getattr(request.state, "agentos_username", "") or "").strip()
    if username:
        ids.add(username)
    return frozenset(ids)


def _claimed_user_ids(request: Request, explicit: str | None = None) -> list[str]:
    claimed: list[str] = []
    for raw in (
        explicit,
        request.query_params.get("user_id"),
        _header_user_id(request),
    ):
        value = str(raw or "").strip()
        if value and value not in claimed:
            claimed.append(value)
    return claimed


def _user_mismatch_response() -> JSONResponse:
    return _error_json(
        error="user_id 与 token 不匹配",
        code="USER_MISMATCH",
        status_code=403,
    )


def _user_id_mismatch_against_token(
    request: Request, explicit: str | None = None
) -> JSONResponse | None:
    """Reject when any claimed ``user_id`` is not the token's user_id or username.

    Skipped when auth is off (no IAM identity on the request). An omitted
    ``user_id`` is allowed: routing then uses the request identity (username
    when present), not the IAM UUID.
    """
    identities = _token_identities(request)
    if not identities:
        return None
    for claimed in _claimed_user_ids(request, explicit):
        if claimed not in identities:
            return _user_mismatch_response()
    return None


def _resolve_user_id(request: Request, explicit: str | None = None) -> str:
    denied = _user_id_mismatch_against_token(request, explicit)
    if denied is not None:
        raise FileApiUserMismatch()
    if explicit and str(explicit).strip():
        uid = str(explicit).strip()
    else:
        uid = _header_user_id(request)
    if not uid:
        uid = str(getattr(request.state, "agentos_username", "") or "").strip()
    if uid:
        request.state.agentos_user_id = uid
    return uid


def resolve_request_user_id(request: Request, explicit: str | None = None) -> str:
    """Resolve the caller ``user_id`` for sibling HTTP APIs on this app.

    Same chain as the file API routes: the claimed ``explicit`` value, the
    ``x-user-id`` header, then the token username, checked against the IAM
    identity when authentication ran for the request. Raises
    FileApiUserMismatch when a claim contradicts the token.
    """
    return _resolve_user_id(request, explicit)


def _bind_file_api_session(request: Request, session_id: str) -> None:
    sid = str(session_id or "").strip()
    if sid:
        request.state.agentos_session_id = sid
        operation = current_request_trace()
        if operation is not None and operation.channel == "file-api":
            operation.set_attribute("session_id", sid)


def _file_api_ids(request: Request) -> tuple[str, str]:
    uid = str(getattr(request.state, "agentos_user_id", "") or "").strip()
    if not uid:
        uid = str(request.query_params.get("user_id") or "").strip()
    if not uid:
        uid = str(request.headers.get("x-user-id") or request.headers.get("X-User-Id") or "").strip()
    sid = str(getattr(request.state, "agentos_session_id", "") or "").strip()
    if not sid:
        sid = str(request.query_params.get("session_id") or "").strip()
    return uid, sid


def _incoming_trace_context(request: Request) -> dict[str, str]:
    """Collect caller trace headers; traceparent wins in telemetry extraction."""
    return trace_context_from_headers(request.headers)


def _is_directory_setup(request: Request) -> bool:
    """Match unscoped workspace initialization, preserving normal mkdir."""
    path = request.scope["path"]
    if request.method == "GET" and path == f"{FILE_API_PREFIX}/list-files":
        return not request.query_params.get("session_id") and "recursive" not in request.query_params
    if request.method == "POST" and path == f"{FILE_API_PREFIX}/mkdir":
        return not request.query_params.get("session_id") and request.query_params.get("recursive") == "true"
    return False


@asynccontextmanager
async def _bind_file_api_request_trace(request: Request):
    """Bind one entry for all transfers belonging to a file request.

    The file upload path creates the user sandbox, so the request trace must be
    bound before the route handler runs.  ``start_request_trace`` gives
    ``traceparent`` priority and falls back to ``X-Trace-Id`` / ``trace_id``.
    """
    existing = current_request_trace()
    if existing is not None:
        yield existing
        return
    carrier = _incoming_trace_context(request)
    operation = start_request_trace(
        str(request.headers.get("x-request-id") or "").strip()
        or f"file-api-{uuid.uuid4().hex}",
        request.method.lower(),
        channel="file-api",
        connection_id=_request_remote(request),
        user_id=_header_user_id(request),
        trace_context=carrier,
        control_plane=not carrier and _is_directory_setup(request),
    )
    if operation is None:
        yield None
        return
    operation.set_attribute("http.request.method", request.method)
    with bind_request_trace(operation):
        try:
            yield operation
        except BaseException as exc:
            operation.record_outcome(_file_exception_outcome(exc), reason="file_api_exception")
            raise
        finally:
            operation.complete()


class _FileApiTraceMiddleware:
    """Bind the caller trace outside ``BaseHTTPMiddleware``.

    ``BaseHTTPMiddleware`` runs the endpoint in a child task.  Without an
    outer pure-ASGI bind, ``current_request_trace()`` can be empty in the
    route task even though the access-log middleware saw the header.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope.get("type") != "http"
            or not str(scope.get("path") or "").startswith(FILE_API_PREFIX)
        ):
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        async with _bind_file_api_request_trace(request) as operation:
            if operation is None or operation.channel != "file-api":
                await self.app(scope, receive, send)
                return

            async def send_traced(message):
                if message["type"] == "http.response.start":
                    status = message["status"]
                    operation.set_attribute("http.response.status_code", status)
                    route = getattr(scope.get("route"), "path", None)
                    if route:
                        operation.set_attribute("http.route", route)
                    if status >= 400:
                        outcome = "timeout" if status in (408, 504) else "failed"
                        operation.record_outcome(outcome, reason="file_api_http_error")
                await send(message)

            await self.app(scope, receive, send_traced)


_FILE_API_DONE_KEYS = (
    "user_id",
    "session_id",
    "channel",
    "method",
    "path",
    "status",
    "latency_ms",
    "error",
    "uid_empty",
)


def _format_file_api_done(**fields: Any) -> str:
    parts = ["[WebChannel] file-api.done"]
    for key in _FILE_API_DONE_KEYS:
        if key not in fields:
            continue
        value = fields[key]
        if value in (None, ""):
            continue
        parts.append(f"{key}={value}")
    return " ".join(parts)


def _log_file_api_done(
    request: Request,
    *,
    status: int,
    latency_ms: int,
    error: str = "",
) -> None:
    uid, sid = _file_api_ids(request)
    fields: dict[str, Any] = {
        "user_id": uid,
        "session_id": sid,
        "channel": "file-api",
        "method": request.method,
        "path": request.url.path,
        "status": status,
        "latency_ms": latency_ms,
    }
    if not uid:
        fields["uid_empty"] = "yes"
    if error:
        fields["error"] = error
    level = logging.INFO if status < 400 else logging.WARNING
    logger.log(
        level,
        _format_file_api_done(**fields),
        extra={"session_id": sid} if sid else {},
    )


def _is_markdown_name(name: str) -> bool:
    lower = str(name or "").strip().lower()
    return lower.endswith(".md") or lower.endswith(".mdx")


def _truthy_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "y"}


def map_container_list_entry(item: Mapping[str, Any]) -> dict[str, Any]:
    """Map a remote file entry to Gateway ``list-files`` shape."""
    name = str(item.get("name") or "")
    path = str(item.get("path") or "")
    is_directory = _truthy_bool(item.get("is_directory", item.get("isDirectory")))
    size_raw = item.get("size")
    try:
        size = int(size_raw) if size_raw is not None else 0
    except (TypeError, ValueError):
        size = 0
    modified = item.get("modified_time")
    if modified is None:
        modified = item.get("modifiedTime")
    file_type = item.get("type")
    return {
        "name": name,
        "path": path,
        "isDirectory": is_directory,
        "isMarkdown": (not is_directory) and _is_markdown_name(name),
        "size": size,
        "modifiedTime": modified,
        "type": file_type,
    }


def sort_container_list_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Directories first, then case-insensitive name (host ``/file-api/list-files``)."""
    return sorted(
        entries,
        key=lambda item: (not bool(item.get("isDirectory")), str(item.get("name") or "").lower()),
    )


def map_container_list_files(items: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    mapped = [map_container_list_entry(item) for item in items]
    return sort_container_list_entries(mapped)


def map_container_list_markdown(items: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for item in map_container_list_files(items):
        if item.get("isDirectory") or not item.get("isMarkdown"):
            continue
        files.append(
            {
                "name": item["name"],
                "path": item["path"],
                "size": item["size"],
                "modifiedTime": item.get("modifiedTime"),
            }
        )
    return files


def _decode_text(raw: bytes, encoding: str) -> tuple[str, str]:
    enc = (encoding or "utf-8").strip().lower() or "utf-8"
    if enc != "auto":
        return raw.decode(enc), enc
    try:
        import charset_normalizer

        detected = charset_normalizer.from_bytes(raw).best()
        detected_encoding = (detected.encoding if detected is not None else None) or "utf-8"
        try:
            return raw.decode(detected_encoding), detected_encoding
        except (UnicodeDecodeError, LookupError):
            pass
    except Exception:  # noqa: BLE001
        pass
    for try_encoding in ("utf-8", "gbk", "gb2312", "big5", "shift_jis", "euc_kr"):
        try:
            return raw.decode(try_encoding), try_encoding
        except (UnicodeDecodeError, LookupError):
            continue
    raise OSError("Unable to decode file with any known encoding")


def _decode_download_token_payload(token: str) -> dict[str, Any] | None:
    """Decode routing hints only; authorization remains in AgentServer."""
    try:
        encoded = token.split(".", 1)[0]
        padding = "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(encoded + padding))
    except Exception:  # noqa: BLE001
        return None
    return payload if isinstance(payload, dict) else None


def _decode_download_token_location(token: str) -> tuple[str, str] | None:
    """Read the routing fields from a signed AgentServer download token.

    AgentOS Gateway and the user's AgentServer do not necessarily share the
    download-token secret, so the Gateway cannot validate this HMAC.  The
    request's AgentOS credentials establish the user identity; this helper
    only obtains the container path and session used to select that user's
    runtime.  The token is deliberately never treated as an AgentOS bearer
    credential.
    """
    payload = _decode_download_token_payload(token)
    if payload is None:
        return None
    path = payload.get("path")
    session_id = payload.get("sid")
    if not isinstance(path, str) or not path.strip() or not isinstance(session_id, str):
        return None
    return path.strip(), session_id.strip()


def _decode_verified_chunk(
    payload: Mapping[str, Any],
    *,
    expected_offset: int,
    expected_limit: int,
) -> tuple[bytes, int, str, str, bool] | None:
    """Validate one E2A chunk envelope before exposing it over HTTP."""
    try:
        data = base64.b64decode(str(payload.get("data_base64") or ""), validate=True)
        offset = int(payload.get("offset"))
        chunk_size = int(payload.get("chunk_size"))
        total_size = int(payload.get("size"))
    except (TypeError, ValueError):
        return None
    if offset != expected_offset:
        return None
    if chunk_size != len(data):
        return None
    if len(data) > expected_limit:
        return None
    if total_size < 0:
        return None
    if offset < 0:
        return None
    if offset + len(data) > total_size:
        return None
    name = str(payload.get("name") or "download").rsplit("/", 1)[-1]
    mime_type = str(payload.get("mime_type") or "application/octet-stream")
    return data, total_size, name or "download", mime_type, bool(payload.get("eof"))


async def serve_verified_download(
    request: Request, channel: Any, uid: str, token: str, token_payload: dict[str, Any],
    *, routing_identity: dict[str, str] | None = None,
) -> Response:
    """Stream the existing signed, sealed asset over any AgentServer transport."""
    from e2a.message import ReqMethod
    from agent_gateway.common.request_identity import apply_routing_metadata
    from agent_gateway.routing.e2a_proxy import fetch_agent_unary

    session_id_value = token_payload.get("sid")
    if not isinstance(session_id_value, str):
        return _error_json(
            error="invalid_download_token",
            code="BAD_REQUEST",
            status_code=400,
        )
    _bind_file_api_session(request, session_id_value)
    agent_client = getattr(channel, "agent_client", None)

    async def _verified_chunk(
        offset: int,
        limit: int,
    ) -> tuple[bytes, int, str, str, bool] | JSONResponse:
        ok, result = await fetch_agent_unary(
            agent_client=agent_client,
            req_method=ReqMethod.FILE_DOWNLOAD_VERIFIED_CHUNK,
            params={"token": token, "offset": offset, "limit": limit},
            metadata=apply_routing_metadata(None, routing_identity),
            session_id=session_id_value,
            user_id=uid,
            channel_id=channel.channel_id,
            label="file.download_verified_chunk",
        )
        if not ok:
            return _error_json(
                error=str(result.get("error") or "verified download failed"),
                code=str(result.get("code") or "BAD_REQUEST"),
            )
        decoded = _decode_verified_chunk(
            result,
            expected_offset=offset,
            expected_limit=limit,
        )
        if decoded is None:
            return _error_json(
                error="invalid verified download response",
                code="INTERNAL_ERROR",
                status_code=502,
            )
        return decoded

    from agent_gateway.extensions_v2.business_models import BusinessContext, FileInput, FileRead, Rejected
    from agent_gateway.extensions_v2.business_runtime import invoke_business
    from agent_gateway.extensions_v2.business_streams import wrap_stream

    bound_path = str(token_payload.get('path') or '')

    async def native(value):
        if value.operation != 'download' or value.target is not None:
            return Rejected('NOT_SUPPORTED', 'unsupported verified file operation')
        if value.path != bound_path:
            return Rejected('FORBIDDEN', 'verified asset path cannot be changed')
        response = await serve_file_chunks(request, _verified_chunk, range_header=value.options.get('range'))
        if isinstance(response, JSONResponse):
            payload = json.loads(response.body)
            return Rejected(str(payload.get('code') or 'BAD_REQUEST'), str(payload.get('error') or 'download failed'))
        content = wrap_stream(response.body_iterator) if isinstance(response, StreamingResponse) else response.body
        return FileRead(content, {
            'status_code': response.status_code,
            'headers': dict(response.headers),
            'media_type': response.media_type,
        })

    result = await invoke_business(
        'gateway.southbound_file',
        FileInput(BusinessContext(protocol='http', phase='southbound_file', principal_id=uid,
                                  session_id=session_id_value), 'download', bound_path,
                  options={'range': request.headers.get('Range')}),
        native,
    )
    return await _file_read_response(request, result)


# HTML/XHTML 产物按不可信内容内联渲染：允许脚本渲染（图表类自包含报告依赖内联 JS）。
# 缺省 allow-same-origin 使文档处于不透明来源，读不到应用 Cookie/storage/DOM；
# default-src 'none' + connect-src 'none' + img-src data:/blob: 阻止脚本外发请求与
# 加载外部资源（含跟踪像素），base-uri/form-action 阻断二次跳转与表单提交。
# 已知残余（本响应头无法根治，需独立预览 origin 才能彻底消除）：
#   - allow-popups 允许 window.open，弹窗继承 sandbox 标志但不继承本文档 CSP，
#     可把用户带离到任意外部站点（弹出式钓鱼面）；
#   - 文档自导航（location.href= / <meta http-equiv=refresh>）始终被浏览器允许。
# 严禁加入 allow-same-origin / allow-top-navigation / allow-popups-to-escape-sandbox。
_DOCUMENT_INLINE_CSP = (
    "sandbox allow-scripts allow-popups; "
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "connect-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none'"
)


_UNSET_RANGE = object()


async def serve_file_chunks(
    request: Request,
    read_chunk: Callable[[int, int], Awaitable[tuple[bytes, int, str, str, bool] | JSONResponse]],
    *,
    range_header: str | None | object = _UNSET_RANGE,
    inline: bool | None = None,
    inline_media_by_default: bool = False,
) -> Response:
    """Stream a bounded AgentServer reader with shared HEAD/Range semantics."""

    first_result = await read_chunk(0, 1)
    if isinstance(first_result, JSONResponse):
        return first_result
    _, total_size, file_name, mime_type, _ = first_result
    raw_range = request.headers.get("Range") if range_header is _UNSET_RANGE else range_header
    range_header = str(raw_range or "").strip()
    byte_range = (
        parse_single_byte_range(range_header, total_size)
        if range_header
        else None
    )
    if range_header and byte_range is None:
        return Response(
            status_code=416,
            headers={
                "Content-Range": f"bytes */{total_size}",
                "Content-Length": "0",
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-store",
            },
        )

    start, end = byte_range or (0, max(total_size - 1, 0))
    content_length = 0 if total_size == 0 else end - start + 1
    if inline is None:
        inline = str(request.query_params.get("inline") or "").strip().lower() in {"1", "true"}
    is_document = mime_type in ("text/html", "application/xhtml+xml")
    is_media = (
        mime_type.startswith(("image/", "audio/", "video/"))
        and mime_type != "image/svg+xml"
    )
    safe_inline = is_media or is_document
    # 文档（HTML/XHTML）始终需要显式 inline=1 才内联；安全媒体在 raw-file 语义下可默认内联。
    effective_inline = inline or (inline_media_by_default and is_media)
    disposition = "inline" if effective_inline and safe_inline else "attachment"
    sandbox_csp = _DOCUMENT_INLINE_CSP if effective_inline and is_document else "sandbox"
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": sandbox_csp,
        "Cache-Control": "no-store",
        "Accept-Ranges": "bytes",
        "Content-Length": str(content_length),
        "Content-Disposition": (
            f"{disposition}; filename*=UTF-8''{quote(file_name, safe='')}"
        ),
    }
    status_code = 206 if byte_range is not None else 200
    if byte_range is not None:
        headers["Content-Range"] = f"bytes {start}-{end}/{total_size}"
    if request.method == "HEAD" or total_size == 0:
        return Response(
            status_code=status_code,
            media_type=mime_type,
            headers=headers,
        )

    async def _stream_verified_download():
        offset = start
        while offset <= end:
            limit = min(
                _VERIFIED_DOWNLOAD_CHUNK_MAX_BYTES,
                end - offset + 1,
            )
            result = await read_chunk(offset, limit)
            if isinstance(result, JSONResponse):
                raise RuntimeError("AgentServer file read failed")
            data, size, name, content_type, _ = result
            if size != total_size:
                raise RuntimeError("AgentServer file changed")
            if name != file_name:
                raise RuntimeError("AgentServer file changed")
            if content_type != mime_type:
                raise RuntimeError("AgentServer file changed")
            if not data:
                raise RuntimeError("AgentServer file changed")
            yield data
            offset += len(data)

    return _FileStreamingResponse(
        _stream_verified_download(),
        status_code=status_code,
        media_type=mime_type,
        headers=headers,
    )


def attach_container_file_routes(app: FastAPI, channel: WebChannel) -> None:
    """Mount ``/file-api`` when channel has an AgentOSRouterClient backend."""
    from agent_gateway.extensions.auth.common import headers_to_dict

    from agent_gateway.application.client_policies import (
        select_container_file_backend,
        select_container_file_backend_from_client,
    )

    backend_client = getattr(channel, "container_file_client", None)
    profile = getattr(channel, "deployment_profile", None)
    client = (
        select_container_file_backend(profile, backend_client)
        if profile is not None
        else select_container_file_backend_from_client(backend_client)
    )
    if client is None:
        return

    prefix = FILE_API_PREFIX

    @app.exception_handler(FileApiUserMismatch)
    async def _file_api_user_mismatch(
        _request: Request, _exc: FileApiUserMismatch
    ) -> JSONResponse:
        return _user_mismatch_response()

    @app.middleware("http")
    async def _file_api_access_log(request: Request, call_next):  # type: ignore[no-untyped-def]
        if not str(request.url.path or "").startswith(prefix):
            return await call_next(request)
        started = time.monotonic()
        async with _bind_file_api_request_trace(request):
            denied = await _authenticate_file_api(request)
            if denied is not None:
                status = int(getattr(denied, "status_code", 401) or 401)
                _log_file_api_done(
                    request,
                    status=status,
                    latency_ms=max(0, int((time.monotonic() - started) * 1000)),
                    error="user_mismatch" if status == 403 else "unauthorized",
                )
                return denied
            try:
                response = await call_next(request)
            except Exception as exc:
                _log_file_api_done(
                    request,
                    status=500,
                    latency_ms=max(0, int((time.monotonic() - started) * 1000)),
                    error=type(exc).__name__,
                )
                raise
            _log_file_api_done(
                request,
                status=int(getattr(response, "status_code", 500) or 500),
                latency_ms=max(0, int((time.monotonic() - started) * 1000)),
            )
            return response

    async def _authenticate_file_api(request: Request) -> JSONResponse | None:
        path = str(request.url.path or "")
        full_path = f"{path}?{request.url.query}" if request.url.query else path
        result = await client.authenticate_http(
            path=full_path,
            headers=headers_to_dict(request.headers),
            remote=_request_remote(request),
            channel="file-api",
            allow_query_token=path != f"{prefix}/download",
        )
        if not result.success:
            error_code = ""
            if isinstance(result.extensions, dict):
                error_code = str(result.extensions.get("error_code") or "")
            return _error_json(
                error=result.error or "unauthorized",
                code=error_code or "UNAUTHORIZED",
                status_code=401,
            )
        if client.auth_enabled:
            iam_uid = str(result.user_id or "").strip()
            if iam_uid:
                request.state.agentos_iam_user_id = iam_uid
            username = ""
            if isinstance(result.extensions, dict):
                username = str(result.extensions.get("username") or "").strip()
            if username:
                request.state.agentos_username = username
            return _user_id_mismatch_against_token(request)
        return None

    async def _list_container_dir(
        request: Request,
        params: ListFilesQuery,
        *,
        markdown_only: bool,
    ) -> JSONResponse:
        uid = _resolve_user_id(request, params.user_id)
        if not uid:
            return _error_json(error="user_id is required", code="BAD_REQUEST", status_code=400)
        dir_arg = str(params.dir_path or "").strip()
        if not dir_arg:
            return _error_json(error="missing_dir", code="BAD_REQUEST", status_code=400)
        if int(params.max_depth) < 0:
            return _error_json(error="max_depth must be >= 0", code="BAD_REQUEST", status_code=400)

        sid = str(params.session_id or "").strip()
        _bind_file_api_session(request, sid)
        agent_type = params.agent_type if isinstance(params.agent_type, str) else None
        try:
            items = await client.list_container_files(
                user_id=uid,
                dir_path=dir_arg,
                recursive=bool(params.recursive),
                max_depth=int(params.max_depth),
                agent_type=agent_type,
                session_id=sid,
            )
        except AgentOSFileTransferError as exc:
            return _transfer_error_response(exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[file-api/list] failed: %s", exc)
            return _error_json(error=str(exc), code="INTERNAL_ERROR", status_code=500)

        if markdown_only:
            return JSONResponse({"files": map_container_list_markdown(items)})
        return JSONResponse({"files": map_container_list_files(items)})

    @app.get(f"{prefix}/list-files")
    async def list_files_get(
        request: Request,
        params: Annotated[ListFilesQuery, Query()],
    ) -> JSONResponse:
        return await _list_container_dir(request, params, markdown_only=False)

    @app.get(f"{prefix}/list-markdown")
    async def list_markdown_get(
        request: Request,
        params: Annotated[ListFilesQuery, Query()],
    ) -> JSONResponse:
        return await _list_container_dir(request, params, markdown_only=True)

    @app.api_route(f"{prefix}/raw-file", methods=["GET", "HEAD"])
    async def raw_file_get(
        request: Request,
        params: Annotated[RawFileQuery, Query()],
    ) -> Response:
        uid = _resolve_user_id(request, params.user_id)
        if not uid:
            return _error_json(error="user_id is required", code="BAD_REQUEST", status_code=400)
        sid = str(params.session_id or "").strip()
        _bind_file_api_session(request, sid)
        path = params.path.strip()
        agent_type = params.agent_type if isinstance(params.agent_type, str) else None

        want_json = str(params.response_format or "").strip().lower() == "json"

        async def _one_chunk(off: int, lim: int):
            return await client.download_container_file(
                user_id=uid,
                path=path,
                offset=off,
                limit=lim,
                agent_type=agent_type,
                session_id=sid,
            )

        try:
            if want_json or params.offset is not None or params.limit is not None:
                off = max(0, int(params.offset or 0))
                lim = int(params.limit if params.limit is not None else _STREAM_CHUNK)
                if lim <= 0:
                    return _error_json(error="invalid_offset_or_limit", code="BAD_REQUEST", status_code=400)
                chunk = await _one_chunk(off, lim)
                if want_json:
                    return JSONResponse(
                        {
                            "path": chunk.path,
                            "size": chunk.size,
                            "offset": chunk.offset,
                            "chunk_size": chunk.chunk_size,
                            "data_base64": base64.b64encode(chunk.data).decode("ascii"),
                            "eof": chunk.eof,
                            "content_type": chunk.content_type,
                        }
                    )
                return Response(
                    content=chunk.data,
                    media_type=chunk.content_type or "application/octet-stream",
                    headers={"Cache-Control": "no-store"},
                )

            if getattr(client, 'native_file_streaming', False) is True:
                return await _native_file_response(
                    client, request=request, user_id=uid, path=path, session_id=sid, agent_type=agent_type,
                )

            # Peek first chunk for Content-Type, then stream remaining chunks.
            first = await _one_chunk(0, _STREAM_CHUNK)

            async def _stream_with_first():
                if first.data:
                    yield first.data
                if first.eof:
                    return
                off = first.offset + first.chunk_size
                while True:
                    chunk = await _one_chunk(off, _STREAM_CHUNK)
                    if chunk.data:
                        yield chunk.data
                    if chunk.eof:
                        break
                    off = chunk.offset + chunk.chunk_size

            return StreamingResponse(
                _stream_with_first(),
                media_type=first.content_type or "application/octet-stream",
                headers={"Cache-Control": "no-store"},
            )
        except AgentOSFileTransferError as exc:
            return _transfer_error_response(exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[file-api/raw-file] failed: %s", exc)
            return _error_json(error=str(exc), code="INTERNAL_ERROR", status_code=500)

    @app.api_route(f"{prefix}/download", methods=["GET", "HEAD"])
    async def download_sent_file(request: Request) -> Response:
        """Serve a ``send_file_to_user`` attachment from its owner's container.

        Browser file cards only have the opaque download token, unlike the
        file-browser APIs which receive an explicit path and user id.  In an
        AgentOS deployment this WebChannel port is the public HTTP entrypoint,
        hence it must translate that token to the container-file router call.
        """
        token = str(request.query_params.get("token") or "").strip()
        token_payload = _decode_download_token_payload(token)
        if token_payload is None:
            return _error_json(error="invalid_download_token", code="BAD_REQUEST", status_code=400)
        uid = _resolve_user_id(request, request.query_params.get("user_id"))
        if not uid:
            return _error_json(error="user_id is required", code="BAD_REQUEST", status_code=400)

        if token_payload.get("kind") == _VERIFIED_ASSET_TOKEN_KIND:
            return await serve_verified_download(request, channel, uid, token, token_payload)

        location = _decode_download_token_location(token)
        if location is None:
            return _error_json(error="invalid_download_token", code="BAD_REQUEST", status_code=400)

        file_path, session_id = location
        _bind_file_api_session(request, session_id)
        try:
            if getattr(client, 'native_file_streaming', False) is True:
                return await _native_file_response(
                    client, request=request, user_id=uid, path=file_path, session_id=session_id, attachment=True,
                )
            first = await client.download_container_file(
                user_id=uid,
                path=file_path,
                offset=0,
                limit=_STREAM_CHUNK,
                session_id=session_id,
            )
        except AgentOSFileTransferError as exc:
            return _transfer_error_response(exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[file-api/download] failed: %s", exc)
            return _error_json(error=str(exc), code="INTERNAL_ERROR", status_code=500)

        file_name = file_path.rsplit("/", 1)[-1] or "download"
        mime_type = first.content_type or mimetypes.guess_type(file_name)[0] or "application/octet-stream"
        headers = {
            "Cache-Control": "no-store",
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(file_name, safe='')}",
        }
        if first.size >= 0:
            headers["Content-Length"] = str(first.size)
        if request.method == "HEAD":
            return Response(status_code=200, media_type=mime_type, headers=headers)

        async def _stream_download():
            if first.data:
                yield first.data
            if first.eof:
                return
            offset = first.offset + first.chunk_size
            while True:
                chunk = await client.download_container_file(
                    user_id=uid,
                    path=file_path,
                    offset=offset,
                    limit=_STREAM_CHUNK,
                    session_id=session_id,
                )
                if chunk.data:
                    yield chunk.data
                if chunk.eof:
                    return
                offset = chunk.offset + chunk.chunk_size

        return StreamingResponse(_stream_download(), media_type=mime_type, headers=headers)

    @app.get(f"{prefix}/file-content")
    async def file_content_get(
        request: Request,
        params: Annotated[FileContentGetQuery, Query()],
    ) -> Response:
        uid = _resolve_user_id(request, params.user_id)
        if not uid:
            return _error_json(error="user_id is required", code="BAD_REQUEST", status_code=400)
        sid = str(params.session_id or "").strip()
        _bind_file_api_session(request, sid)
        path = params.path.strip()
        agent_type = params.agent_type if isinstance(params.agent_type, str) else None

        try:
            parts: list[bytes] = []
            off = 0
            while True:
                chunk = await client.download_container_file(
                    user_id=uid,
                    path=path,
                    offset=off,
                    limit=_STREAM_CHUNK,
                    agent_type=agent_type,
                    session_id=sid,
                )
                parts.append(chunk.data)
                if chunk.eof:
                    break
                off = chunk.offset + chunk.chunk_size
            raw = b"".join(parts)
            text, used = _decode_text(raw, params.encoding)
        except AgentOSFileTransferError as exc:
            return _transfer_error_response(exc)
        except OSError as exc:
            return _error_json(error=str(exc), code="INTERNAL_ERROR", status_code=500)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[file-api/file-content GET] failed: %s", exc)
            return _error_json(error=str(exc), code="INTERNAL_ERROR", status_code=500)

        return PlainTextResponse(
            text,
            media_type="text/plain; charset=utf-8",
            headers={"X-Original-Encoding": used, "Cache-Control": "no-store"},
        )

    @app.post(f"{prefix}/upload")
    async def upload_multipart(request: Request) -> JSONResponse:
        form_data = await request.form()
        form = UploadForm.model_validate(
            {
                "dir": str(form_data.get("dir") or ""),
                "mode": str(form_data.get("mode") or ""),
                "session_id": str(form_data.get("session_id") or ""),
                "user_id": (
                    str(form_data.get("user_id")).strip()
                    if form_data.get("user_id") not in (None, "")
                    else None
                ),
                "agent_type": (
                    str(form_data.get("agent_type")).strip()
                    if form_data.get("agent_type") not in (None, "")
                    else None
                ),
            }
        )
        sid = str(form.session_id or "").strip()
        _bind_file_api_session(request, sid)
        uid = _resolve_user_id(request, form.user_id)
        if not uid:
            return _error_json(error="user_id is required", code="BAD_REQUEST", status_code=400)
        upload_dir = str(form.dir_prefix or "").strip()

        uploads = [
            item
            for item in form_data.getlist("file")
            if hasattr(item, "read") and hasattr(item, "filename")
        ]
        if not uploads:
            return _error_json(error="missing_file", code="BAD_REQUEST", status_code=400)
        if len(uploads) > MAX_UPLOAD_COUNT:
            return _error_json(
                error=f"too many files (max {MAX_UPLOAD_COUNT})",
                code="BAD_REQUEST",
                status_code=400,
            )

        ok_files: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []

        for item in uploads:
            filename = str(item.filename or "upload.bin")
            # Multipart parsing records the actual file size; reject before
            # activating an AgentServer or forwarding bytes to its backend.
            if error := upload_size_error(item.size):
                errors.append({"filename": filename, "error": error})
                await item.close()
                continue
            try:
                mode = validate_file_mode(form.mode)
                if getattr(client, 'native_file_streaming', False) is True:
                    stream_upload = getattr(client, 'upload_container_file_stream', None)
                    if not callable(stream_upload):
                        raise AgentOSFileTransferError("File client does not implement upload_container_file_stream")

                    async def chunks():
                        while True:
                            chunk = await item.read(_STREAM_CHUNK)
                            if not chunk:
                                return
                            yield chunk
                    result = await stream_upload(
                        user_id=uid, path=filename, dir_prefix=upload_dir, chunks=chunks(),
                        agent_type=form.agent_type if isinstance(form.agent_type, str) else None, session_id=sid,
                        mode=mode,
                    )
                    size = result.get("size") if isinstance(result, Mapping) else None
                    if type(size) is not int or size < 0:
                        raise AgentOSFileTransferError("Streaming upload response must include a non-negative integer size")
                else:
                    content = await item.read()
                    result = await client.upload_container_file(
                        user_id=uid, path=filename, dir_prefix=upload_dir, content=content,
                        agent_type=form.agent_type if isinstance(form.agent_type, str) else None, session_id=sid,
                    )
                    size = int(result.get('size') or len(content))
                out_path = str(result.get("path") or "")
                mime, _ = mimetypes.guess_type(filename)
                ok_files.append(
                    {
                        "filename": filename,
                        "path": out_path,
                        "mime_type": mime or "application/octet-stream",
                        "size_bytes": size,
                    }
                )
            except AgentOSFileTransferError as exc:
                errors.append({"filename": filename, "error": str(exc), "code": exc.code})
            except Exception as exc:  # noqa: BLE001
                logger.exception("[file-api/upload] failed for %s: %s", filename, exc)
                errors.append({"filename": filename, "error": str(exc)})

        # The multipart protocol reports per-file errors inside a 200 response.
        operation = current_request_trace()
        if operation is not None and operation.channel == "file-api":
            operation.set_attribute("file.upload.succeeded", len(ok_files))
            operation.set_attribute("file.upload.failed", len(errors))
            if errors:
                operation.record_outcome("incomplete" if ok_files else "failed", reason="file_upload_errors")
        return JSONResponse({"ok": True, "files": ok_files, "errors": errors})

    @app.post(f"{prefix}/file-content")
    async def file_content_post(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return _error_json(error="invalid_json", code="BAD_REQUEST", status_code=400)
        if not isinstance(body, dict):
            return _error_json(error="invalid_json", code="BAD_REQUEST", status_code=400)

        request_path = body.get("path")
        if not isinstance(request_path, str) or not request_path.strip():
            return _error_json(error="missing_file_path", code="BAD_REQUEST", status_code=400)
        content = body.get("content")
        if not isinstance(content, str):
            return _error_json(error="missing_file_content", code="BAD_REQUEST", status_code=400)

        lower = request_path.strip().lower()
        if not (lower.endswith(".md") or lower.endswith(".mdx")):
            return _error_json(error="only_markdown_supported", code="BAD_REQUEST", status_code=400)

        sid = str(body.get("session_id") or "").strip()
        _bind_file_api_session(request, sid)
        uid = _resolve_user_id(
            request,
            body.get("user_id") if isinstance(body.get("user_id"), str) else None,
        )
        if not uid:
            return _error_json(error="user_id is required", code="BAD_REQUEST", status_code=400)

        agent_type = body.get("agent_type")
        try:
            await client.upload_container_file(
                user_id=uid,
                path=request_path.strip(),
                content=content.encode("utf-8"),
                agent_type=agent_type if isinstance(agent_type, str) else None,
                session_id=sid,
            )
        except AgentOSFileTransferError as exc:
            return _transfer_error_response(exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[file-api/file-content POST] failed: %s", exc)
            return _error_json(error=str(exc), code="INTERNAL_ERROR", status_code=500)
        return JSONResponse({"ok": True})

    @app.post(f"{prefix}/mkdir")
    async def mkdir_dir(
        request: Request,
        params: Annotated[MkdirQuery, Query()],
    ) -> JSONResponse:
        uid = _resolve_user_id(request, params.user_id)
        if not uid:
            return _error_json(error="user_id is required", code="BAD_REQUEST", status_code=400)
        path = str(params.path or "").strip()
        if not path:
            return _error_json(error="missing_path", code="BAD_REQUEST", status_code=400)

        sid = str(params.session_id or "").strip()
        _bind_file_api_session(request, sid)
        agent_type = params.agent_type if isinstance(params.agent_type, str) else None
        mode = str(params.mode).strip() if params.mode is not None else None
        try:
            result = await client.mkdir_container_dir(
                user_id=uid,
                path=path,
                mode=mode or None,
                recursive=bool(params.recursive),
                agent_type=agent_type,
                session_id=sid,
            )
        except AgentOSFileTransferError as exc:
            return _transfer_error_response(exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[file-api/mkdir] failed: %s", exc)
            return _error_json(error=str(exc), code="INTERNAL_ERROR", status_code=500)
        created = result.get("created")
        if created is None:
            created = True
        return JSONResponse(
            {
                "success": True,
                "path": str(result.get("path") or path),
                "created": bool(created),
            }
        )

    # Keep the caller trace visible to the endpoint task, not only to the
    # BaseHTTPMiddleware access-log task.
    app.add_middleware(_FileApiTraceMiddleware)

    logger.info(
        "WebChannel /file-api enabled: upload, raw-file, file-content, list-files, list-markdown, mkdir",
    )
