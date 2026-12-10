# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared HTTP proxy helpers for Gateway WebChannel AgentServer routes."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import SplitResult, urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from agent_gateway.common.security.ws_origin import (
    get_allowed_origin_hosts,
    is_allowed_browser_origin,
    is_origin_check_enabled,
)

logger = logging.getLogger(__name__)

TRAJECTORY_API_PREFIX = "/api/trajectory"
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
_UNAVAILABLE_CODES = frozenset(
    {
        "SERVICE_UNAVAILABLE",
        "RUNTIME_WARMING",
        "RUNTIME_DRAINING",
        "RUNTIME_FAILED",
        "RUNTIME_QUEUE_FULL",
        "REQUEST_CANCELLED",
    },
)
_TIMEOUT_CODE = "AGENT_SERVER_TIMEOUT"


def json_response(content: Any, status_code: int = 200) -> JSONResponse:
    """Build a non-cacheable JSON response for WebChannel proxy endpoints."""
    return JSONResponse(
        content=content,
        status_code=status_code,
        headers=NO_STORE_HEADERS,
    )


def error_response(error: str, code: str, status_code: int) -> JSONResponse:
    """Build a non-cacheable contract error JSON response."""
    return json_response(
        {"error": error, "code": code},
        status_code=status_code,
    )


def error_status(
    code: str,
    reported_status: Any = None,
    *,
    log_logger: logging.Logger = logger,
    log_label: str = "trajectory",
) -> int:
    """Return the HTTP status carried on an AgentServer error payload.

    AgentServer errors include ``status``. Transport failures that never reach
    the target service are mapped from ``code``. Anything else is 500.
    """
    if isinstance(reported_status, int) and not isinstance(reported_status, bool) and 100 <= reported_status <= 599:
        return reported_status
    if code in _UNAVAILABLE_CODES:
        return 503
    if code == _TIMEOUT_CODE:
        return 504
    log_logger.warning("[%s] error payload has no usable status, using 500: code=%s", log_label, code)
    return 500


def _is_malformed_raw_host(raw_host: str) -> bool:
    """Return whether a raw Host header value is unusable before parsing."""
    if not raw_host or len(raw_host) > 512:
        return True
    if not raw_host.isascii() or raw_host.endswith(":"):
        return True
    has_control_character = any(
        character.isspace() or ord(character) < 32 or ord(character) == 127
        for character in raw_host
    )
    if has_control_character:
        return True
    return any(
        separator in raw_host
        for separator in ("/", "\\", "?", "#", "@", ",")
    )


def _has_unexpected_host_parts(parsed_host: SplitResult) -> bool:
    """Return whether a parsed Host authority carries non-authority parts."""
    if parsed_host.username is not None or parsed_host.password is not None:
        return True
    return bool(parsed_host.path or parsed_host.query or parsed_host.fragment)


def _request_host_name(request: Request) -> str | None:
    """Return a canonical Host hostname without trusting forwarding headers."""
    host_values = request.headers.getlist("host")
    if len(host_values) != 1:
        return None
    raw_host = str(host_values[0] or "").strip()
    if _is_malformed_raw_host(raw_host):
        return None
    try:
        parsed_host = urlsplit(f"//{raw_host}")
        hostname = parsed_host.hostname
        _ = parsed_host.port
    except ValueError:
        return None
    if hostname is None or _has_unexpected_host_parts(parsed_host):
        return None
    normalized_hostname = hostname.lower().rstrip(".")
    if not normalized_hostname or not normalized_hostname.isascii():
        return None
    return None if "%" in normalized_hostname else normalized_hostname


def _is_allowed_request_host(request: Request) -> bool:
    """Return whether the browser-facing Host belongs to the configured allowlist."""
    hostname = _request_host_name(request)
    if hostname is None:
        return False
    allowed_hosts = {
        host.lower().rstrip(".")
        for host in get_allowed_origin_hosts()
        if host.lower().rstrip(".") != "none"
    }
    return hostname in allowed_hosts


def validate_http_origin(request: Request) -> Response | None:
    """Apply the WebChannel browser-origin gate; ``None`` means the request may proceed."""
    if not is_origin_check_enabled():
        return None
    fetch_site = str(request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site == "cross-site":
        logger.warning(
            "Web HTTP cross-site request rejected: path=%s host=%s",
            request.url.path,
            request.headers.get("host"),
        )
        return error_response("origin not allowed", "FORBIDDEN_ORIGIN", 403)
    origin = request.headers.get("origin")
    if origin is not None and is_allowed_browser_origin(origin):
        return None
    referer = request.headers.get("referer")
    if origin is None and _is_allowed_request_host(request):
        fetch_metadata_allows = fetch_site in {"same-origin", "none"}
        referer_allows = (
            not fetch_site
            and referer is not None
            and is_allowed_browser_origin(referer)
        )
        non_browser_allows = (
            not fetch_site
            and referer is None
            and is_allowed_browser_origin(None)
        )
        if fetch_metadata_allows or referer_allows or non_browser_allows:
            return None
    logger.warning(
        "Web HTTP request rejected: path=%s host=%s origin=%s fetch_site=%s",
        request.url.path,
        request.headers.get("host"),
        origin,
        fetch_site,
    )
    return error_response("origin not allowed", "FORBIDDEN_ORIGIN", 403)


__all__ = [
    "NO_STORE_HEADERS",
    "TRAJECTORY_API_PREFIX",
    "error_response",
    "error_status",
    "json_response",
    "validate_http_origin",
]
