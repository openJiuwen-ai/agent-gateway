# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Authenticated binary file transport over the native ADX data plane."""
from __future__ import annotations

import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import quote

import httpx

from agent_gateway.extensions.adx.control_client import AdxControlError
from agent_gateway.extensions.adx.control_client import trace_headers
from agent_gateway.telemetry import trace_operation


logger = logging.getLogger(__name__)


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
        async with AsyncExitStack() as stack:
            # The span covers connection setup only; the streaming transfer itself
            # is long-lived and is measured by other means. The response stream
            # stays open across yield through the exit stack, while the span and
            # its bound trace context close before the caller starts consuming.
            with trace_operation(
                'adx.file.request',
                attributes={'http.request.method': method, 'adx.endpoint': endpoint, 'adx.environment': environment,
                            'adx.file.phase': 'connect'},
            ) as operation:
                headers = trace_headers({
                    'Authorization': 'Bearer ' + control.config.token,
                    'Accept-Encoding': 'identity',
                }, None)
                if method == 'POST':
                    headers['Content-Type'] = 'application/octet-stream'
                if byte_range:
                    headers['Range'] = byte_range
                response = await stack.enter_async_context(
                    control.http.stream(method, url, params={'path': path, 'type': 'file'},
                                        headers=headers, content=content))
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
