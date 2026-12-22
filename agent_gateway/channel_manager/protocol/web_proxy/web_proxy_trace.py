# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Trace one authenticated proxy exchange, independently of the sandbox lease."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect

from agent_gateway.telemetry import (
    TraceOperation,
    bind_request_trace,
    inject_request_headers,
    start_gateway_trace,
)
from agent_gateway.trace_context import TRACE_ID_HEADER, trace_context_from_headers


def start_proxy_trace(
    headers: Mapping[str, str] | None, *, protocol: str, user_id: str, method: str,
) -> TraceOperation | None:
    carrier = trace_context_from_headers(headers)
    attributes: dict[str, str | bool] = {"protocol": protocol, "user_id": user_id, "http.request.method": method}
    # Avoid turning automatic browser asset loads into new sampled roots. Keep
    # an unsampled wire context so the next hop will not start its own trace.
    if protocol == "http" and headers and method in {"GET", "HEAD"}:
        if headers.get("sec-fetch-dest") in {"font", "image", "script", "style"}:
            attributes["web_proxy.asset"] = True
    return start_gateway_trace("gw.web_proxy.request", root=True, trace_context=carrier, attributes=attributes)


def proxy_headers(headers: Headers, operation: TraceOperation | None) -> Headers:
    """Replace the inbound carrier only if we have a real outbound context.

    HTTP and WS then use the same filtering and ADX flag normalization as
    transparent forwarding. Never generate a parent from a bare trace ID here.
    """
    if operation is None:
        return headers
    with bind_request_trace(operation):
        injected = inject_request_headers({})
    if not injected.get("traceparent"):
        return headers
    # Preserve repeated Cookie lines until the proxy applies its IAM filter.
    forwarded = headers.mutablecopy()
    # An old tracestate must not survive when the new context has none.
    del forwarded["tracestate"]
    if TRACE_ID_HEADER in headers:
        injected.pop(TRACE_ID_HEADER, None)
    forwarded.update(injected)
    return forwarded


def record_proxy_status(operation: TraceOperation | None, status: int) -> None:
    if operation is None:
        return
    operation.set_attribute("http.response.status_code", status)
    if status == 504:
        operation.record_outcome("timeout", reason="upstream_timeout")
    elif status >= 400:
        operation.record_outcome("failed", reason="http_error")


def finish_proxy_error(operation: TraceOperation | None, exc: BaseException) -> None:
    if operation is None or operation.finished:
        return
    if isinstance(exc, (asyncio.CancelledError, ClientDisconnect)):
        outcome = "cancelled"
    elif isinstance(exc, TimeoutError):
        outcome = "timeout"
    else:
        outcome = "failed"
    operation.finish(outcome, reason=type(exc).__name__)
