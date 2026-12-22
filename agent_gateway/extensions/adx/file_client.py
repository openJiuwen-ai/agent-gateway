# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Adapt existing Gateway container-file calls to ADX runtime primitives."""
from __future__ import annotations

import json
import logging
import mimetypes
import shlex
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import PurePosixPath
from urllib.parse import quote

import anyio
import httpx

from agent_gateway.extensions.adx.control_client import AdxControlError, AdxEnvironmentNotFoundError
from agent_gateway.routing import container_files
from agent_gateway.routing.container_files import (
    AgentFileDownloadChunk,
    AgentOSFileTransferError,
    normalize_agent_file_download_path,
    normalize_agent_file_upload_path,
    parse_single_byte_range,
    upload_size_error,
    validate_file_mode,
)
from agent_gateway.extensions.adx.control_client import trace_headers
from agent_gateway.telemetry import trace_operation

logger = logging.getLogger(__name__)

_FILE_TRANSFERS: ContextVar[dict | None] = ContextVar("adx_file_transfers", default=None)
_CHUNK = 64 * 1024


def _file_size(info: dict) -> int:
    try:
        size = info["size"]
        if type(size) not in (int, str):
            raise ValueError
        value = int(size)
        if value < 0:
            raise ValueError
        return value
    except (KeyError, TypeError, ValueError) as error:
        raise AgentOSFileTransferError("Invalid ADX file.stat size", code="INTERNAL_ERROR") from error


async def _check_response(response: httpx.Response) -> None:
    if response.status_code < 300:
        return
    # Never relay an unbounded backend error body or authentication headers.
    body = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=4096):
        body.extend(chunk[:4096 - len(body)])
        if len(body) >= 4096:
            break
    code = {400: 'BAD_REQUEST', 401: 'UNAUTHORIZED', 403: 'FORBIDDEN',
            404: 'NOT_FOUND', 409: 'CONFLICT', 413: 'FILE_TOO_LARGE',
            416: 'BAD_REQUEST'}.get(response.status_code, 'SERVICE_UNAVAILABLE')
    detail = body.decode('utf-8', errors='replace')
    try:
        value = json.loads(detail)
    except ValueError:
        value = None
    payload = value if isinstance(value, dict) else {}
    error = payload.get('error')
    error_code = error.get('code') if isinstance(error, dict) else None
    error_code = error_code or payload.get('error_code')
    structured = error_code.strip() if isinstance(error_code, str) else ''
    if structured.upper() == 'FILE_NOT_FOUND':
        code = 'file_not_found'
    elif structured.upper() in ('NOT_FOUND', 'INSTANCE_NOT_FOUND'):
        code = 'instance_not_found'
    elif structured:
        code = structured
    elif response.status_code == 400 and ('not found' in detail.lower() or 'no such file' in detail.lower()):
        code = 'file_not_found'
    raise AdxControlError(f'ADX file transfer returned HTTP {response.status_code}: {detail}',
                          code=code, status_code=response.status_code)


@asynccontextmanager
async def file_request(control, environment: str, method: str, path: str, *,
                       content=None, byte_range=None, pass_range_error: bool = False):
    """Keep the native response open until the caller finishes or cancels."""
    endpoint = 'upload' if method == 'POST' else 'download'
    url = control.config.ingress_url.rstrip('/') + '/direct/' + quote(environment, safe='') + '/' + endpoint
    try:
        # The context stays open across yield, including the native transfer.
        with trace_operation(
            'adx.file.request',
            attributes={'http.request.method': method, 'adx.endpoint': endpoint, 'adx.environment': environment,
                        'adx.file.phase': 'transfer'},
        ) as operation:
            headers = trace_headers({
                'Authorization': 'Bearer ' + control.config.token,
                'Accept-Encoding': 'identity',
            }, None)

            if method == 'POST':
                headers['Content-Type'] = 'application/octet-stream'
            if byte_range:
                headers['Range'] = byte_range
            async with control.http.stream(method, url, params={'path': path, 'type': 'file'},
                                           headers=headers, content=content) as response:
                if operation is not None:
                    operation.set_attribute('http.response.status_code', response.status_code)
                    if response.status_code == 416:
                        operation.record_outcome('failed', reason='range_not_satisfiable')
                if not (pass_range_error and byte_range and response.status_code == 416):
                    await _check_response(response)
                logger.info('[ADX] file.%s.native environment=%s status=%s', endpoint, environment, response.status_code)
                yield response
    except httpx.RequestError as exc:
        raise AdxControlError('ADX file transfer interrupted; outcome is unknown') from exc


class AdxFileMixin:
    native_file_streaming = True

    @staticmethod
    def _begin_file_transfer() -> None:
        # Called once at the existing file-route entry hook. Streaming tasks
        # inherit this request's pin dictionary; later requests get a new one.
        _FILE_TRANSFERS.set({})

    @asynccontextmanager
    async def _file_environment(self, user: str, agent_type: str | None, instance_id: str | None,
                                session_id: str = ""):
        runtime = None
        try:
            environment, runtime = await self._resolve_file_runtime(
                user_id=user, agent_type=agent_type, session_id=session_id, acquire=True,
            )
            if instance_id and instance_id != environment:
                raise AgentOSFileTransferError(
                    "instance does not belong to the selected user and agent", code="BAD_REQUEST",
                )
            pins = _FILE_TRANSFERS.get()
            identity = (id(self), user, agent_type or self.get_current_agent_type(user), session_id)
            if pins is not None and pins.setdefault(identity, environment) != environment:
                raise AgentOSFileTransferError("Environment changed during transfer", code="SERVICE_UNAVAILABLE")
            yield environment
        except AdxControlError as exc:
            code = "instance_not_found" if isinstance(exc, AdxEnvironmentNotFoundError) else exc.code
            raise AgentOSFileTransferError(str(exc), code=code, status_code=exc.status_code) from exc
        finally:
            if runtime is not None:
                with anyio.CancelScope(shield=True):
                    await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)

    async def _file_invoke(self, environment: str, action: str, args: dict) -> dict:
        try:
            return await self._control.invoke(environment, action, args)
        except AdxControlError as exc:
            raise AgentOSFileTransferError(str(exc), code=exc.code) from exc

    async def upload_container_file(
        self, *, user_id: str, path: str, content: bytes, dir_prefix: str = "",
        agent_type: str | None = None, session_id: str = "", instance_id: str | None = None,
        auth_headers=None, mode: str | None = None,
    ) -> dict:
        async def chunks():
            for offset in range(0, len(content), _CHUNK):
                yield content[offset:offset + _CHUNK]
        return await self.upload_container_file_stream(
            user_id=user_id, path=path, chunks=chunks(), dir_prefix=dir_prefix,
            agent_type=agent_type, session_id=session_id, instance_id=instance_id, mode=mode,
        )

    async def upload_container_file_stream(
        self, *, user_id: str, path: str, chunks, dir_prefix: str = "",
        agent_type: str | None = None, session_id: str = "", instance_id: str | None = None,
        mode: str | None = None,
    ) -> dict:
        mode = validate_file_mode(mode)
        path = normalize_agent_file_upload_path(path, dir_prefix=dir_prefix, user_id=user_id)
        async with self._file_environment(user_id, agent_type, instance_id, session_id) as environment:
            return await self._upload_file_stream(environment, path, chunks, mode=mode)

    async def _upload_file_stream(self, environment: str, path: str, chunks, *, mode: str | None = None) -> dict:
        parent = PurePosixPath(path).parent
        root = PurePosixPath(container_files.AGENT_FILE_PATH_ROOT)
        if not parent.is_relative_to(root):
            raise AgentOSFileTransferError("upload path is outside the workspace", code="BAD_REQUEST")
        new_directories = []
        while parent != root:
            info = await self._file_invoke(environment, "file.exists", {"path": str(parent)})
            exists = info.get("exists") if isinstance(info, dict) else None
            if not isinstance(exists, bool):
                raise AgentOSFileTransferError("Invalid ADX file.exists response", code="INTERNAL_ERROR")
            if exists:
                break
            new_directories.append(str(parent))
            parent = parent.parent
        temporary = str(PurePosixPath(path).parent / (".upload-" + uuid.uuid4().hex))
        size = 0
        async def counted_chunks():
            nonlocal size
            async for chunk in chunks:
                size += len(chunk)
                if error := upload_size_error(size):
                    raise AgentOSFileTransferError(error, code="file_too_large")
                yield chunk
        try:
            async with file_request(self._control, environment, 'POST', temporary,
                                    content=counted_chunks()) as response:
                await response.aread()
                try:
                    result = response.json()
                except ValueError as error:
                    raise AgentOSFileTransferError("Invalid ADX upload response", code="INTERNAL_ERROR") from error
                if not isinstance(result, dict) or result.get('error') or type(result.get('size')) is not int:
                    raise AgentOSFileTransferError("Invalid ADX upload response", code="INTERNAL_ERROR")
                if result['size'] != size:
                    raise AgentOSFileTransferError("Short ADX upload", code="INTERNAL_ERROR")
            # Keep workspace ownership and publish only after a complete upload.
            ownership = await self._file_invoke(environment, "cmd.run", {
                "cmd": shlex.join(['chown', '-h', f'--reference={root}', '--',
                                   temporary, *new_directories]), "timeout": 30,
            })
            if ownership.get("exit_code") != 0:
                raise AgentOSFileTransferError("Cannot apply workspace ownership", code="INTERNAL_ERROR")
            if mode is not None:
                changed = await self._file_invoke(environment, "cmd.run", {
                    "cmd": shlex.join(['chmod', '--', mode, temporary]), "timeout": 30,
                })
                if changed.get("exit_code") != 0:
                    raise AgentOSFileTransferError("Cannot apply file mode", code="INTERNAL_ERROR")
            await self._file_invoke(environment, "file.rename", {"old_path": temporary, "new_path": path})
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await self._file_invoke(environment, "file.remove", {"path": temporary})
                except AgentOSFileTransferError:
                    pass
        return {"success": True, "path": path, "size": size}

    @asynccontextmanager
    async def open_container_file(
        self, *, user_id: str, path: str, agent_type: str | None = None,
        session_id: str = "", instance_id: str | None = None, byte_range: str | None = None,
    ):
        path = normalize_agent_file_download_path(path)
        async with self._file_environment(user_id, agent_type, instance_id, session_id) as environment:
            info = await self._file_invoke(environment, "file.stat", {"path": path})
            if not isinstance(info, dict):
                raise AgentOSFileTransferError("Invalid ADX file.stat response", code="INTERNAL_ERROR")
            if info.get("type") != "file":
                raise AgentOSFileTransferError("path must identify a regular file", code="BAD_REQUEST")
            size = _file_size(info)
            if byte_range:
                bounds = parse_single_byte_range(byte_range.strip(), size)
                if bounds is None:
                    yield httpx.Response(416, headers={
                        'Content-Range': f'bytes */{size}', 'Accept-Ranges': 'bytes',
                    })
                    return
                start, end = bounds
                # Execd accepts an explicit start and end, including for suffix reads.
                byte_range = f'bytes={start}-{end}'
            async with file_request(self._control, environment, 'GET', path,
                                    byte_range=byte_range, pass_range_error=True) as response:
                if byte_range and response.status_code == 200:
                    raise AgentOSFileTransferError("ADX did not honor the requested range", code="SERVICE_UNAVAILABLE")
                # ADX ingress can stream without Content-Length. Preserve stat
                # metadata for HEAD, without imposing a stale length on GET.
                response.extensions['adx_file_size'] = size
                yield response

    async def download_container_file(
        self, *, user_id: str, path: str, offset: int = 0, limit: int = _CHUNK,
        agent_type: str | None = None, session_id: str = "", instance_id: str | None = None,
        auth_headers=None,
    ) -> AgentFileDownloadChunk:
        del auth_headers
        path = normalize_agent_file_download_path(path)
        offset, limit = max(0, int(offset)), min(max(1, int(limit)), _CHUNK)
        async with self._file_environment(user_id, agent_type, instance_id, session_id) as environment:
            info = await self._file_invoke(environment, "file.stat", {"path": path})
            if not isinstance(info, dict):
                raise AgentOSFileTransferError("Invalid ADX file.stat response", code="INTERNAL_ERROR")
            if info.get("type") != "file":
                raise AgentOSFileTransferError("path must identify a regular file", code="BAD_REQUEST")
            size = _file_size(info)
            data = b''
            if offset < size:
                async with file_request(self._control, environment, 'GET', path,
                                        byte_range=f'bytes={offset}-{min(size, offset + limit) - 1}') as response:
                    if response.status_code != 206:
                        raise AgentOSFileTransferError("ADX did not honor the requested range")
                    async for chunk in response.aiter_bytes(chunk_size=_CHUNK):
                        data += chunk
                        if len(data) > limit:
                            raise AgentOSFileTransferError("Invalid ADX file chunk")
                if not data:
                    raise AgentOSFileTransferError("Invalid ADX file chunk")
            return AgentFileDownloadChunk(data, path, offset, len(data), size,
                mimetypes.guess_type(path)[0] or "application/octet-stream", offset + len(data) >= size)

    async def list_container_files(
        self, *, user_id: str, dir_path: str, recursive: bool = False, max_depth: int = 0,
        agent_type: str | None = None, session_id: str = "", instance_id: str | None = None,
        auth_headers=None,
    ) -> list[dict]:
        del auth_headers
        path = normalize_agent_file_download_path(dir_path)
        if max_depth < 0:
            raise AgentOSFileTransferError("max_depth must be >= 0", code="BAD_REQUEST")
        async with self._file_environment(user_id, agent_type, instance_id, session_id) as environment:
            entries = []
            pending = [(path, max_depth)]
            while pending:
                directory, remaining = pending.pop()
                depth = min(remaining or 64, 64) if recursive else 1
                result = await self._file_invoke(environment, "file.list", {"path": directory, "depth": depth})
                batch = result.get("entries")
                if not isinstance(batch, list) or any(not isinstance(item, dict) for item in batch):
                    raise AgentOSFileTransferError("Invalid ADX directory response")
                entries.extend(batch)
                if recursive and (not remaining or remaining > depth):
                    for entry in batch:
                        if entry.get("type") != "dir":
                            continue
                        try:
                            relative = PurePosixPath(entry["path"]).relative_to(directory)
                        except (KeyError, TypeError, ValueError) as exc:
                            raise AgentOSFileTransferError("Invalid ADX directory entry") from exc
                        if len(relative.parts) == depth:
                            pending.append((entry["path"], remaining - depth if remaining else 0))
            entries.sort(key=lambda entry: str(entry.get("path", "")))
            return [{**entry, "is_directory": entry.get("type") == "dir",
                     "type": "directory" if entry.get("type") == "dir" else "file"} for entry in entries]

    async def mkdir_container_dir(
        self, *, user_id: str, path: str, mode: str | None = None, recursive: bool = False,
        agent_type: str | None = None, session_id: str = "", instance_id: str | None = None,
        auth_headers=None,
    ) -> dict:
        del auth_headers
        path = normalize_agent_file_download_path(path)
        if "\x00" in path:
            raise AgentOSFileTransferError("path must not contain NUL", code="BAD_REQUEST")
        mode = validate_file_mode(mode)
        async with self._file_environment(user_id, agent_type, instance_id, session_id) as environment:
            if recursive:
                result = await self._file_invoke(environment, "file.mkdir", {"path": path})
            else:
                # Native file.mkdir always creates parents. Plain mkdir preserves
                # the Gateway's non-recursive contract, including concurrent creates.
                target = shlex.quote(path)
                parent = shlex.quote(str(PurePosixPath(path).parent))
                command = (
                    f"if mkdir -- {target}; then printf created; "
                    f"elif [ -d {target} ]; then printf exists; "
                    f"elif [ -e {target} ] || [ -L {target} ] || [ ! -d {parent} ]; then exit 2; "
                    "else exit 1; fi"
                )
                response = await self._file_invoke(environment, "cmd.run", {"cmd": command, "timeout": 30})
                if response.get("exit_code") != 0:
                    code = "BAD_REQUEST" if response.get("exit_code") == 2 else "INTERNAL_ERROR"
                    raise AgentOSFileTransferError("Cannot create directory", code=code)
                outcome = response.get("stdout", "").strip()
                if outcome not in ("created", "exists"):
                    raise AgentOSFileTransferError("Invalid ADX mkdir response")
                result = {"created": outcome == "created"}
            if not isinstance(result.get("created"), bool):
                raise AgentOSFileTransferError("Invalid ADX mkdir response")
            if mode is not None:
                changed = await self._file_invoke(environment, "cmd.run", {
                    "cmd": shlex.join(['chmod', '--', mode, path]), "timeout": 30,
                })
                if changed.get("exit_code") != 0:
                    raise AgentOSFileTransferError("Cannot apply directory mode", code="INTERNAL_ERROR")
            return {"success": True, "path": path, "created": result["created"]}
