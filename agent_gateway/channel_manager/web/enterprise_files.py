# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Enterprise file transport using the existing upstream routing identity."""

from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, unquote

import anyio
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from agent_gateway.channel_manager.web.container_file_http import (
    _DOCUMENT_INLINE_CSP,
    _VERIFIED_ASSET_TOKEN_KIND,
    _decode_download_token_payload,
    _status_for_transfer_code,
    serve_verified_download,
)
from agent_gateway.common.attachment_safety import safe_upload_filename
from agent_gateway.common.obs_files import (
    AttachmentStore,
    MAX_FILE_BYTES,
    _obs_http_client,
    object_prefix,
)
from agent_gateway.common.tenant_key import build_tenant_key
from agent_gateway.common.request_identity import normalize_routing_identity
from agent_gateway.extensions_v2.business_models import (
    BusinessContext,
    FileInput,
    FileMutation,
    FileOperation,
    FileRead,
    FileWritten,
    Rejected,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business
from agent_gateway.extensions_v2.business_streams import ManagedStream, wrap_stream

_READ_OPTION_KEYS = frozenset({"range"})
_MUTATION_OPTION_KEYS: frozenset[str] = frozenset()
_ALLOWED_RESULT_HEADERS = frozenset({
    "accept-ranges", "content-disposition", "content-length", "content-range",
    "content-security-policy", "content-type",
})
_CONTENT_RANGE_RE = re.compile(r"^bytes (?:(?P<start>\d+)-(?P<end>\d+)|\*)/(?:\d+|\*)$")


def _file_options_error(options: Any, allowed: frozenset[str]) -> str | None:
    if not isinstance(options, Mapping):
        return "options must be a mapping"
    if any(not isinstance(key, str) or key not in allowed for key in options):
        return "unsupported file option"
    return None


def _valid_http_text(value: str) -> bool:
    return not any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)


def _valid_content_range(value: str) -> bool:
    match = _CONTENT_RANGE_RE.fullmatch(value)
    if match is None:
        return False
    start, end = match.group("start"), match.group("end")
    return start is None or int(start) <= int(end)


def _content_length_header(external_length: str | None, content: bytes) -> str:
    expected = str(len(content))
    if external_length is not None and external_length != expected:
        raise ValueError("content length mismatch")
    return expected


def _audit_file_upload(
    *, success: bool, user_id: str = "", filename: str = "", message: str = "",
) -> None:
    """upload-obs 独立 HTTP。不补 trace_id / txn_seq。"""
    try:
        from agent_gateway.enterprise.capabilities.audit.audit_emit import (
            emit_audit_evt,
            emit_audit_ua,
        )

        fields: dict[str, Any] = {"MSG": message or ("uploaded" if success else "file_upload_failed")}
        if user_id:
            fields["UID"] = user_id
        if filename:
            fields["filename"] = filename
        if success:
            emit_audit_ua(SUBMDL="file", PROC="file_upload", UA="file_upload", **fields)
        else:
            emit_audit_evt(SUBMDL="file", PROC="file_upload", EVT="file_upload_failed", **fields)
    except Exception:  # noqa: BLE001
        return


def _audit_file_download(
    request: Request,
    *,
    success: bool,
    filename: str = "",
    message: str = "",
    preview: bool = False,
) -> None:
    """只记用户点击的普通 GET。HEAD 过期探测与真正 inline 预览不打。

    ``preview=True`` 仅在响应 Disposition 已判定为 inline（safe_inline）时传入；
    不能只凭 ``inline=1`` 查询参数跳过——非预览类型仍按附件下载审计，失败路径也不跳过。
    """
    if request.method == "HEAD" or preview:
        return
    try:
        from agent_gateway.enterprise.capabilities.audit.audit_emit import (
            emit_audit_evt,
            emit_audit_ua,
        )

        fields: dict[str, Any] = {}
        if filename:
            fields["filename"] = filename
        if success:
            emit_audit_ua(SUBMDL="file", PROC="file_download", UA="file_download", **fields)
        else:
            emit_audit_evt(
                SUBMDL="file",
                PROC="file_download",
                EVT="file_download_failed",
                MSG=message or "file_download_failed",
                **fields,
            )
    except Exception:  # noqa: BLE001
        return


def file_routing_identity(request: Request) -> dict:
    # 企业版用户面：用户取认证出的用户，组织和 Agent 取已经核对过的声明值。
    bound = getattr(request.state, "user_plane_identity", None)
    if bound is not None:
        return normalize_routing_identity(bound.scope)
    return normalize_routing_identity(
        {key: request.headers.get(f"x-{key.replace('_', '-')}")
         for key in ("group_id", "bot_id", "user_id")},
        request.query_params,
    )


class UserPlaneRejected(Exception):
    """用户面门禁拒绝；由文件接口注册的异常处理器按结论里的状态码返回。"""

    def __init__(self, verdict: Any) -> None:
        super().__init__(verdict.message)
        self.verdict = verdict


async def require_user_plane(request: Request) -> None:
    """文件接口的用户面门禁。作为路由依赖统一接入，处理函数不再各自判定。"""
    from agent_gateway.channel_manager.web.web_http_dispatch import guard_user_plane_request

    verdict = await guard_user_plane_request(request)
    if verdict is not None and not verdict.allowed:
        raise UserPlaneRejected(verdict)


class _EnterpriseFileResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()


async def _enterprise_read_content(
    request: Request, result, *, trusted_stream_length: str | None = None,
) -> Response:
    if not isinstance(result, FileRead) or not isinstance(result.content, (bytes, ManagedStream)):
        return JSONResponse({"error": "invalid file result", "code": "INTERNAL_ERROR"}, status_code=502)
    content = result.content
    streaming = False
    try:
        try:
            metadata = result.metadata
            if not isinstance(metadata, Mapping):
                raise ValueError("invalid metadata")
            raw_headers = metadata.get("headers", {})
            if not isinstance(raw_headers, Mapping):
                raise ValueError("invalid headers")
            status = metadata.get("status_code", 200)
            if isinstance(status, bool) or not isinstance(status, int):
                raise ValueError("invalid status")
            # The result becomes the final HTTP response: a 1xx status would let
            # the ASGI server emit an incomplete or protocol-invalid response.
            if status < 200 or status > 599:
                raise ValueError("invalid status")
            media_type = metadata.get("media_type", "application/octet-stream")
            if not isinstance(media_type, str) or not media_type or not _valid_http_text(media_type):
                raise ValueError("invalid media type")
            headers: dict[str, str] = {}
            for name, value in raw_headers.items():
                if not isinstance(name, str):
                    raise ValueError("invalid header name")
                key = name.lower()
                if key not in _ALLOWED_RESULT_HEADERS:
                    continue
                if not isinstance(value, str) or not _valid_http_text(value):
                    raise ValueError("invalid header value")
                headers[key] = value
            if "content-range" in headers and not _valid_content_range(headers["content-range"]):
                raise ValueError("invalid content range")
            headers["cache-control"] = "no-store"
            headers["x-content-type-options"] = "nosniff"
            # Only the known-safe policies may come from an extension result; any
            # other value falls back to the strict sandbox policy.
            if headers.get("content-security-policy") not in ("sandbox", _DOCUMENT_INLINE_CSP):
                headers["content-security-policy"] = "sandbox"
            if status in (204, 304):
                headers.pop("content-length", None)
                return Response(status_code=status, headers=headers, media_type=media_type)
            external_length = headers.pop("content-length", None)
            if external_length is not None and (
                not external_length.isascii() or not external_length.isdigit()
            ):
                raise ValueError("invalid content length")
            if request.method == "HEAD":
                if isinstance(content, bytes) and content:
                    headers["content-length"] = _content_length_header(external_length, content)
                elif external_length is not None:
                    headers["content-length"] = external_length
                elif isinstance(content, bytes):
                    headers["content-length"] = "0"
                return Response(status_code=status, headers=headers, media_type=media_type)
            if status == 416:
                headers["content-length"] = (
                    _content_length_header(external_length, content)
                    if isinstance(content, bytes) else "0"
                )
                return Response(status_code=status, headers=headers, media_type=media_type)
            if isinstance(content, bytes):
                headers["content-length"] = _content_length_header(external_length, content)
                return Response(content, status_code=status, headers=headers, media_type=media_type)
            if trusted_stream_length is not None:
                if (
                    not trusted_stream_length.isascii()
                    or not trusted_stream_length.isdigit()
                    or (external_length is not None and external_length != trusted_stream_length)
                ):
                    raise ValueError("invalid content length")
                headers["content-length"] = trusted_stream_length
            # Extension-provided stream lengths cannot be verified without
            # buffering, so they are omitted and the response stays chunked.
            response = _EnterpriseFileResponse(content, status_code=status, headers=headers, media_type=media_type)
            streaming = True
            return response
        except (TypeError, ValueError, AttributeError, OverflowError):
            return JSONResponse({"error": "invalid file result", "code": "INTERNAL_ERROR"}, status_code=502)
    finally:
        if isinstance(content, ManagedStream) and not streaming:
            with anyio.CancelScope(shield=True):
                await content.aclose()


async def _enterprise_read_result(
    request: Request, result, *, trusted_stream_length: str | None = None,
) -> Response:
    if isinstance(result, Rejected):
        status_code = 503 if result.code == "SERVICE_UNAVAILABLE" else _status_for_transfer_code(result.code)
        return JSONResponse(
            {"error": "file_read_rejected", "code": result.code},
            status_code=status_code,
        )
    return await _enterprise_read_content(request, result, trusted_stream_length=trusted_stream_length)


async def serve_presigned_download(request: Request, url: str, identity: dict) -> Response:
    """Proxy OBS's signed GET inside the typed file boundary."""
    try:
        store = AttachmentStore.from_env()
        tenant = build_tenant_key(identity["group_id"], identity["bot_id"], identity["user_id"])
        key = store.download_key(url, tenant)
    except (ValueError, KeyError):
        _audit_file_download(request, success=False, message="forbidden_download_url")
        return JSONResponse({"error": "forbidden_download_url"}, status_code=403)
    except RuntimeError:
        _audit_file_download(request, success=False, message="object_store_unavailable")
        return JSONResponse({"error": "object_store_unavailable"}, status_code=503)

    failure_body: str | None = None
    failure_status = 502
    display_name = ""
    disposition = "attachment"
    native_called = False
    native_error: BaseException | None = None
    native_file_read: FileRead | None = None
    native_stream_length: str | None = None

    async def execute_native(value):
        nonlocal native_file_read, native_stream_length
        if value.operation not in {FileOperation.READ, FileOperation.DOWNLOAD} or value.target is not None or value.content is not None:
            return Rejected("INVALID_ARGUMENT")
        if _file_options_error(value.options, _READ_OPTION_KEYS) is not None:
            return Rejected("INVALID_ARGUMENT")
        if not isinstance(value.path, str):
            return Rejected("INVALID_ARGUMENT")
        current_url, current_key = url, key
        if value.path != key:
            try:
                current_key = store.download_key(value.path, tenant)
                current_url = value.path
            except (ValueError, TypeError, KeyError):
                return Rejected("FORBIDDEN")
        range_header = value.options.get("range", "")
        if not isinstance(range_header, str):
            return Rejected("INVALID_ARGUMENT")
        transport = _obs_http_client()
        upstream = None
        closed = False

        def close():
            nonlocal closed
            if closed:
                return
            closed = True
            try:
                if upstream is not None:
                    try:
                        upstream.close()
                    finally:
                        upstream.release_conn()
            finally:
                transport.clear()

        def fail(message: str, status_code: int, code: str) -> Rejected:
            nonlocal failure_body, failure_status
            failure_body, failure_status = message, status_code
            _audit_file_download(request, success=False, message=message)
            return Rejected(code)

        retained = False
        try:
            headers = {"Range": range_header} if range_header else {}
            if request.method == "HEAD" and not range_header:
                headers["Range"] = "bytes=0-0"
            upstream = await asyncio.to_thread(
                transport.request, "GET", current_url, headers=headers,
                redirect=False, preload_content=False,
            )
            if request.method == "HEAD" and not range_header and upstream.status == 416:
                try:
                    upstream.close()
                finally:
                    upstream.release_conn()
                upstream = await asyncio.to_thread(
                    transport.request, "GET", current_url, headers={},
                    redirect=False, preload_content=False,
                )
            if upstream.status not in {200, 206}:
                status_code = upstream.status if upstream.status in {403, 404, 410, 416} else 502
                code = {403: "FORBIDDEN", 404: "NOT_FOUND", 410: "GONE", 416: "RANGE_NOT_SATISFIABLE"}.get(
                    upstream.status, "INTERNAL_ERROR",
                )
                return fail("obs_download_failed", status_code, code)
            session_id = request.query_params.get("session_id")
            if session_id and upstream.headers.get("x-amz-meta-session-id") != session_id:
                return fail("download_context_mismatch", 403, "FORBIDDEN")
            object_name = current_key.rsplit("/", 1)[-1]
            displayed_name = safe_upload_filename(
                request.query_params.get("name") or object_name, fallback="download",
            )
            mime = mimetypes.guess_type(object_name)[0] or "application/octet-stream"
            inline = request.query_params.get("inline", "").lower() in {"1", "true"}
            is_document = mime in ("text/html", "application/xhtml+xml")
            safe_inline = ((mime.startswith(("image/", "audio/", "video/")) and mime != "image/svg+xml")
                           or is_document)
            decided_disposition = "inline" if inline and safe_inline else "attachment"
            nonlocal display_name, disposition
            display_name, disposition = displayed_name, decided_disposition
            response_headers = {
                "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(display_name, safe='')}",
                "Accept-Ranges": "bytes", "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": _DOCUMENT_INLINE_CSP if inline and is_document else "sandbox",
            }
            for name in ("Content-Length", "Content-Range"):
                if upstream.headers.get(name):
                    response_headers[name] = upstream.headers[name]

            class Source:
                async def __aiter__(self):
                    try:
                        while True:
                            data = await asyncio.to_thread(upstream.read, 65536)
                            if not data:
                                break
                            yield data
                    finally:
                        close()

                async def aclose(self):
                    close()

            content = wrap_stream(Source())
            retained = True
            upstream_length = response_headers.get("Content-Length")
            native_stream_length = upstream_length if isinstance(upstream_length, str) else None
            native_file_read = FileRead(
                content, {"status_code": upstream.status, "headers": response_headers, "media_type": mime},
            )
            return native_file_read
        finally:
            if not retained:
                close()

    async def native(value):
        nonlocal native_called, native_error
        if native_called:
            # ``ops.gateway.file`` bypasses the runtime result cache, so a second
            # native call would open a second OBS upstream and hand the same
            # single-consumer stream to a second consumer.
            if native_error is not None:
                raise native_error
            return Rejected("FORBIDDEN", "obs download already executed in this scope")
        native_called = True
        try:
            result = await execute_native(value)
        except BaseException as exc:
            native_error = exc
            raise
        native_error = None
        return result

    try:
        result = await invoke_business(
            "gateway.southbound_file",
            FileInput(BusinessContext(protocol="http", phase="southbound_file", principal_id=identity["user_id"],
                                      tenant_id=tenant, session_id=request.query_params.get("session_id")),
                      FileOperation.DOWNLOAD, key, options={"range": request.headers.get("range", "")}),
            native,
        )
    except Exception:
        _audit_file_download(request, success=False, message="obs_download_failed")
        return JSONResponse({"error": "obs_download_failed"}, status_code=502)
    if isinstance(result, Rejected):
        if failure_body is not None:
            return JSONResponse({"error": failure_body}, status_code=failure_status)
        _audit_file_download(request, success=False, message="obs_download_failed")
        status_code = 503 if result.code == "SERVICE_UNAVAILABLE" else _status_for_transfer_code(result.code)
        return JSONResponse({"error": "obs_download_failed"}, status_code=status_code)
    response = await _enterprise_read_result(
        request, result,
        trusted_stream_length=native_stream_length if result is native_file_read else None,
    )
    if isinstance(response, JSONResponse):
        _audit_file_download(request, success=False, message="invalid_file_result")
        return response
    status_code = int(getattr(response, "status_code", 0) or 0)
    if status_code not in (200, 206):
        _audit_file_download(request, success=False, message=f"download_failed_{status_code}")
        return response
    disposition_header = response.headers.get("content-disposition", "")
    audit_name = display_name
    if "filename*=UTF-8''" in disposition_header:
        audit_name = unquote(disposition_header.split("filename*=UTF-8''", 1)[1])
    _audit_file_download(
        request, success=True, filename=audit_name, message="file_download",
        preview=disposition_header.startswith("inline"),
    )
    return response


def register_enterprise_file_routes(app: FastAPI, channel) -> None:
    async def user_plane_rejected(_request: Request, exc: UserPlaneRejected) -> JSONResponse:
        return JSONResponse(
            {"ok": False, "error": exc.verdict.message, "code": exc.verdict.code},
            status_code=exc.verdict.status,
        )

    app.add_exception_handler(UserPlaneRejected, user_plane_rejected)
    router = APIRouter(dependencies=[Depends(require_user_plane)])

    @router.api_route("/file-api/raw-file", methods=["GET", "HEAD"])
    async def raw_file(request: Request) -> Response:
        from agent_gateway.common.request_identity import apply_routing_metadata
        from agent_gateway.common.protocol_methods import ReqMethod
        from agent_gateway.channel_manager.web.container_file_http import (
            _decode_verified_chunk, _error_json, serve_file_chunks,
        )
        from agent_gateway.routing.e2a_proxy import fetch_agent_unary

        identity = file_routing_identity(request)
        session_id = request.query_params.get("session_id", "")
        path = request.query_params.get("path", "")
        if not all(identity.get(key) for key in ("group_id", "bot_id", "user_id")) or not session_id or not path:
            return JSONResponse({"error": "upload_identity_session_path_required"}, status_code=400)

        native_called = False
        native_error: BaseException | None = None
        native_result: FileRead | None = None
        native_stream_length: str | None = None

        async def execute_native(value):
            nonlocal native_result, native_stream_length
            if value.operation not in {FileOperation.READ, FileOperation.DOWNLOAD} or value.target is not None or value.content is not None:
                return Rejected("INVALID_ARGUMENT")
            if not isinstance(value.path, str) or not value.path or "\x00" in value.path:
                return Rejected("INVALID_ARGUMENT")
            if _file_options_error(value.options, _READ_OPTION_KEYS) is not None:
                return Rejected("INVALID_ARGUMENT")
            range_header = value.options.get("range", "")
            if not isinstance(range_header, str):
                return Rejected("INVALID_ARGUMENT")

            async def read_chunk(offset: int, limit: int):
                ok, result = await fetch_agent_unary(
                    agent_client=getattr(channel, "agent_client", None),
                    req_method=ReqMethod.FILE_READ_UPLOAD_CHUNK,
                    params={"path": value.path, "offset": offset, "limit": limit},
                    metadata=apply_routing_metadata(None, identity),
                    session_id=session_id, user_id=identity["user_id"],
                    channel_id=channel.channel_id, label="file.read_upload_chunk",
                )
                if not ok:
                    code = str(result.get("code") or "SERVICE_UNAVAILABLE")
                    return _error_json(error="upload read failed", code=code,
                                       status_code=503 if code == "SERVICE_UNAVAILABLE" else None)
                decoded = _decode_verified_chunk(result, expected_offset=offset, expected_limit=limit)
                if decoded is not None:
                    return decoded
                return JSONResponse({"error": "invalid_upload_response"}, status_code=502)

            scope = dict(request.scope)
            scope["headers"] = [(name, content) for name, content in request.scope["headers"] if name.lower() != b"range"]
            if range_header:
                scope["headers"].append((b"range", range_header.encode("latin-1")))
            response = await serve_file_chunks(Request(scope), read_chunk, inline_media_by_default=True)
            if isinstance(response, JSONResponse):
                payload = json.loads(response.body)
                code = payload.get("code")
                return Rejected(str(code) if code else "", str(payload.get("error") or "upload read failed"))
            content = wrap_stream(response.body_iterator) if isinstance(response, StreamingResponse) else response.body
            response_headers = dict(response.headers)
            native_result = FileRead(content, {"status_code": response.status_code, "headers": response_headers,
                                               "media_type": response.media_type or "application/octet-stream"})
            if isinstance(content, ManagedStream):
                length = {str(name).lower(): value for name, value in response_headers.items()}.get("content-length")
                native_stream_length = length if isinstance(length, str) else None
            return native_result

        async def native(value):
            nonlocal native_called, native_error
            if native_called:
                # ``ops.gateway.file`` bypasses the runtime result cache, so a second
                # native call would pull a second chunk stream from AgentServer and
                # hand the same single-consumer stream to a second consumer.
                if native_error is not None:
                    raise native_error
                return Rejected("FORBIDDEN", "file read already executed in this scope")
            native_called = True
            try:
                result = await execute_native(value)
            except BaseException as exc:
                native_error = exc
                raise
            native_error = None
            return result

        result = await invoke_business(
            "gateway.southbound_file",
            FileInput(BusinessContext(protocol="http", phase="southbound_file", principal_id=identity["user_id"],
                                      tenant_id=build_tenant_key(identity["group_id"], identity["bot_id"], identity["user_id"]),
                                      session_id=session_id),
                      FileOperation.READ, path, options={"range": request.headers.get("range", "")}),
            native,
        )
        if isinstance(result, Rejected):
            if not result.code:
                return JSONResponse({"error": result.message or "upload read failed"}, status_code=502)
            return _error_json(
                error="upload read failed", code=result.code,
                status_code=503 if result.code == "SERVICE_UNAVAILABLE" else None,
            )
        return await _enterprise_read_result(
            request, result,
            trusted_stream_length=native_stream_length if result is native_result else None,
        )

    @router.post("/file-api/upload-obs")
    async def upload(request: Request) -> JSONResponse:
        identity = file_routing_identity(request)
        user_id = str(identity.get("user_id") or "")
        if not all(identity.get(key) for key in ("group_id", "bot_id", "user_id")):
            _audit_file_upload(success=False, user_id=user_id, message="routing_identity_required")
            return JSONResponse(
                {"ok": False, "error": "routing_identity_required"}, status_code=400
            )
        # Bound the body before JSON/base64 decoding, including chunked requests.
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > (MAX_FILE_BYTES * 4 // 3) + 8192:
                _audit_file_upload(success=False, user_id=user_id, message="file_too_large")
                return JSONResponse(
                    {"ok": False, "error": "file_too_large"}, status_code=413
                )
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError("JSON object required")
            filename = safe_upload_filename(
                str(payload.get("filename") or ""), fallback="upload"
            )
            content = base64.b64decode(
                payload.get("content_base64") or "", validate=True
            )
            prefix = object_prefix(
                identity["group_id"],
                identity["bot_id"],
                identity["user_id"],
            )
            if not content or len(content) > MAX_FILE_BYTES:
                raise ValueError("file must contain 1..50 MiB")
        except (ValueError, TypeError):
            _audit_file_upload(success=False, user_id=user_id, message="invalid_upload")
            return JSONResponse(
                {"ok": False, "error": "invalid_upload"}, status_code=400
            )
        native_called = False
        native_result: FileWritten | Rejected | None = None
        native_error: BaseException | None = None

        async def execute_native(value):
            if value.operation != FileOperation.WRITE:
                return Rejected("INVALID_ARGUMENT", "unsupported upload operation")
            if not isinstance(value.path, str) or not isinstance(value.content, bytes):
                return Rejected("INVALID_ARGUMENT", "invalid upload")
            if not value.content or len(value.content) > MAX_FILE_BYTES or value.target is not None:
                return Rejected("INVALID_ARGUMENT", "invalid upload")
            if _file_options_error(value.options, _MUTATION_OPTION_KEYS) is not None:
                return Rejected("INVALID_ARGUMENT", "invalid upload options")
            final_name = safe_upload_filename(value.path, fallback="upload")
            try:
                store = AttachmentStore.from_env()
                uploaded = await asyncio.to_thread(store.upload, value.content, final_name, prefix)
            except Exception:
                return Rejected("SERVICE_UNAVAILABLE", "object store unavailable")
            return FileWritten(final_name, uploaded)

        async def native(value):
            nonlocal native_called, native_result, native_error
            if native_called:
                # ``ops.gateway.file`` bypasses the runtime result cache, so a second
                # native call would upload a second object to OBS.
                if native_error is not None:
                    raise native_error
                if native_result is None:
                    return Rejected("FORBIDDEN", "object upload already in progress in this scope")
                return native_result
            native_called = True
            try:
                native_result = await execute_native(value)
            except BaseException as exc:
                native_error = exc
                raise
            native_error = None
            return native_result

        result: Any = None
        try:
            result = await invoke_business(
                "gateway.southbound_file",
                FileInput(
                    BusinessContext(
                        protocol="http", phase="southbound_file", principal_id=identity["user_id"],
                        tenant_id=build_tenant_key(identity["group_id"], identity["bot_id"], identity["user_id"]),
                    ),
                    FileOperation.WRITE, filename, content,
                ),
                native,
            )
        except Exception:
            if not isinstance(native_result, FileWritten):
                # Never return object-store credentials, signed URLs or upstream error details.
                _audit_file_upload(
                    success=False, user_id=user_id, filename=filename,
                    message="object_store_unavailable",
                )
                return JSONResponse(
                    {"ok": False, "error": "object_store_unavailable"}, status_code=503
                )
        if isinstance(native_result, FileWritten):
            # The upload already committed in the object store; a later handler
            # failure is post-processing and must not be reported as a failed upload.
            result = native_result
        if isinstance(result, Rejected):
            if result.code == "SERVICE_UNAVAILABLE":
                message, error, status = "object_store_unavailable", "object_store_unavailable", 503
            elif result.code == "FORBIDDEN":
                message, error, status = "upload_rejected", "forbidden_upload", 403
            elif result.code == "INVALID_ARGUMENT":
                message, error, status = "upload_rejected", "invalid_upload", 400
            else:
                # Server-side failures (e.g. INTERNAL_ERROR from a handler crash or
                # an invalid result) must not look like client input errors.
                message, error, status = "upload_failed", "upload_failed", 502
            _audit_file_upload(
                success=False, user_id=user_id, filename=filename, message=message,
            )
            return JSONResponse({"ok": False, "error": error}, status_code=status)
        if not isinstance(result, FileWritten) or not isinstance(result.path, str) or not result.path:
            _audit_file_upload(success=False, user_id=user_id, filename=filename, message="invalid_upload_result")
            return JSONResponse({"ok": False, "error": "invalid_upload_result"}, status_code=502)
        if not isinstance(result.metadata, Mapping):
            _audit_file_upload(success=False, user_id=user_id, filename=filename, message="invalid_upload_result")
            return JSONResponse({"ok": False, "error": "invalid_upload_result"}, status_code=502)
        payload = {"ok": True, **result.metadata}
        try:
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError):
            _audit_file_upload(success=False, user_id=user_id, filename=filename, message="invalid_upload_result")
            return JSONResponse({"ok": False, "error": "invalid_upload_result"}, status_code=502)
        final_filename = safe_upload_filename(result.path, fallback=filename)
        _audit_file_upload(
            success=True, user_id=user_id, filename=final_filename, message="uploaded",
        )
        return JSONResponse(payload)

    @router.delete("/file-api/upload-obs")
    async def remove_upload(request: Request) -> JSONResponse:
        identity = file_routing_identity(request)
        if not all(identity.get(key) for key in ("group_id", "bot_id", "user_id")):
            return JSONResponse(
                {"ok": False, "error": "routing_identity_required"}, status_code=400
            )
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 16384:
                return JSONResponse(
                    {"ok": False, "error": "invalid_upload"}, status_code=400
                )
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict) or not isinstance(payload.get("url"), str):
                raise ValueError("attachment URL required")
            prefix = object_prefix(
                identity["group_id"], identity["bot_id"], identity["user_id"]
            )
        except (ValueError, TypeError):
            return JSONResponse(
                {"ok": False, "error": "invalid_upload"}, status_code=400
            )
        native_called = False
        native_result: FileMutation | Rejected | None = None
        native_error: BaseException | None = None

        async def execute_native(value):
            if value.operation != FileOperation.DELETE:
                return Rejected("INVALID_ARGUMENT", "unsupported upload operation")
            if not isinstance(value.path, str) or not value.path:
                return Rejected("INVALID_ARGUMENT", "invalid upload URL")
            if value.content is not None or value.target is not None:
                return Rejected("INVALID_ARGUMENT", "invalid delete input")
            if _file_options_error(value.options, _MUTATION_OPTION_KEYS) is not None:
                return Rejected("INVALID_ARGUMENT", "invalid delete options")
            try:
                store = AttachmentStore.from_env()
                await asyncio.to_thread(store.remove_upload, value.path, prefix)
            except (ValueError, TypeError):
                return Rejected("INVALID_ARGUMENT", "invalid upload URL")
            except Exception:
                return Rejected("SERVICE_UNAVAILABLE", "object store unavailable")
            return FileMutation(value.path, FileOperation.DELETE)

        async def native(value):
            nonlocal native_called, native_result, native_error
            if native_called:
                # ``ops.gateway.file`` bypasses the runtime result cache, so a second
                # native call would remove a second object from OBS.
                if native_error is not None:
                    raise native_error
                if native_result is None:
                    return Rejected("FORBIDDEN", "object removal already in progress in this scope")
                return native_result
            native_called = True
            try:
                native_result = await execute_native(value)
            except BaseException as exc:
                native_error = exc
                raise
            native_error = None
            return native_result

        result: Any = None
        try:
            result = await invoke_business(
                "gateway.southbound_file",
                FileInput(
                    BusinessContext(
                        protocol="http", phase="southbound_file", principal_id=identity["user_id"],
                        tenant_id=build_tenant_key(identity["group_id"], identity["bot_id"], identity["user_id"]),
                    ),
                    FileOperation.DELETE, payload["url"],
                ),
                native,
            )
        except Exception:
            if not isinstance(native_result, FileMutation) or native_result.operation != FileOperation.DELETE:
                return JSONResponse(
                    {"ok": False, "error": "object_store_unavailable"}, status_code=503
                )
        if isinstance(native_result, FileMutation) and native_result.operation == FileOperation.DELETE:
            # Removal already committed; a later handler failure cannot undo it.
            result = native_result
        if isinstance(result, Rejected):
            if result.code == "SERVICE_UNAVAILABLE":
                return JSONResponse({"ok": False, "error": "object_store_unavailable"}, status_code=503)
            if result.code == "FORBIDDEN":
                return JSONResponse({"ok": False, "error": "forbidden_upload"}, status_code=403)
            if result.code == "INVALID_ARGUMENT":
                return JSONResponse({"ok": False, "error": "invalid_upload"}, status_code=400)
            # Server-side failures (e.g. INTERNAL_ERROR from a handler crash or
            # an invalid result) must not look like client input errors.
            return JSONResponse({"ok": False, "error": "upload_failed"}, status_code=502)
        if not isinstance(result, FileMutation) or result.operation != FileOperation.DELETE:
            return JSONResponse({"ok": False, "error": "invalid_upload_result"}, status_code=502)
        return JSONResponse({"ok": True})

    @router.api_route("/file-api/download", methods=["GET", "HEAD"])
    async def download(request: Request) -> Response:
        # Runtime 企业平面不挂 container_file token 路由；导出等 verified
        # 下载与 OBS 附件共用此入口，按 query 分流。
        token = str(request.query_params.get("token") or "").strip()
        if token:
            token_payload = _decode_download_token_payload(token)
            if (
                token_payload is None
                or token_payload.get("kind") != _VERIFIED_ASSET_TOKEN_KIND
            ):
                return JSONResponse(
                    {"error": "invalid_download_token"}, status_code=400
                )
            identity = file_routing_identity(request)
            # Runtime admission needs the full group/bot/user triple.
            if not all(
                str(identity.get(key) or "").strip()
                for key in ("group_id", "bot_id", "user_id")
            ):
                return JSONResponse(
                    {"error": "routing_identity_required"}, status_code=400
                )
            uid = str(identity["user_id"]).strip()
            return await serve_verified_download(
                request,
                channel,
                uid,
                token,
                token_payload,
                routing_identity=identity,
            )
        url = request.query_params.get("url", "")
        if not url or len(url) > 16384:
            return JSONResponse({"error": "invalid_download_url"}, status_code=400)
        return await serve_presigned_download(
            request, url, file_routing_identity(request)
        )

    app.include_router(router)
