# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Serve AgentServer WebUI files through the existing extension-assets proxy."""

from __future__ import annotations

import base64
import binascii
import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import Response

from e2a.message import ReqMethod
from agent_gateway.common.webui_resources import (
    RESOURCE_MIME_TYPES,
    RESOURCE_PREFIX,
    decode_resource_route,
    max_resource_bytes_for_path,
    resource_path,
)
from agent_gateway.routing.e2a_proxy import fetch_agent_unary

if TYPE_CHECKING:
    from agent_gateway.channel_manager.web.web_connect import WebChannel


_RESOURCE_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads",
}
_RESOURCE_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
_MAX_ERROR_MESSAGE_CHARS = 512


def _safe_limit_error_text(result: object) -> str:
    """Return a bounded, plain-text reason without leaking paths or URLs."""
    if not isinstance(result, dict):
        return "WebUI resource exceeds size limit"
    raw = result.get("error") or result.get("message")
    if not isinstance(raw, str) or not raw.strip():
        return "WebUI resource exceeds size limit"
    cleaned = " ".join(raw.split())[:_MAX_ERROR_MESSAGE_CHARS]
    if "://" in cleaned or RESOURCE_PREFIX in cleaned:
        return "WebUI resource exceeds size limit"
    return cleaned


def attach_webui_resource_routes(app: FastAPI, channel: WebChannel) -> None:
    """Register before Gateway package assets; never read the Gateway filesystem."""

    async def resource(request: Request, route: str, resource_id: str, path: str) -> Response:
        try:
            user_id, session_id, connection_id = decode_resource_route(route)
            resource_path(path)
            if _RESOURCE_ID_PATTERN.fullmatch(resource_id) is None:
                raise ValueError("Invalid resource ID")
        except ValueError:
            return Response(status_code=404, headers=_RESOURCE_HEADERS)
        ok, result = await fetch_agent_unary(
            agent_client=channel.agent_client, req_method=ReqMethod.WEBUI_RESOURCE_READ,
            params={"resource_id": resource_id, "path": path, "connection_id": connection_id},
            session_id=session_id or None, user_id=user_id or None, channel_id="web",
            label="WebUI resources",
        )
        if not ok:
            code = result.get("code") if isinstance(result, dict) else None
            if code == "NOT_FOUND":
                return Response(status_code=404, headers=_RESOURCE_HEADERS)
            if code == "RESOURCE_TOO_LARGE":
                message = _safe_limit_error_text(result)
                headers = {**_RESOURCE_HEADERS, "Content-Type": "text/plain; charset=utf-8"}
                return Response(
                    content=b"" if request.method == "HEAD" else message.encode("utf-8"),
                    status_code=413,
                    headers=headers,
                )
            return Response(status_code=503, headers=_RESOURCE_HEADERS)
        encoded = result.get("data")
        media_type = result.get("media_type")
        is_static_asset = result.get("static_asset") is True
        expected_media_type = RESOURCE_MIME_TYPES[PurePosixPath(path).suffix.lower()]
        max_bytes = max_resource_bytes_for_path(
            path,
            static_asset=is_static_asset and media_type == expected_media_type,
        )
        if (not isinstance(encoded, str) or len(encoded) > 4 * ((max_bytes + 2) // 3)
                or media_type not in RESOURCE_MIME_TYPES.values()):
            return Response(status_code=502, headers=_RESOURCE_HEADERS)
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            return Response(status_code=502, headers=_RESOURCE_HEADERS)
        if len(data) > max_bytes:
            return Response(status_code=502, headers=_RESOURCE_HEADERS)
        headers = {**_RESOURCE_HEADERS, "Content-Type": media_type, "Content-Length": str(len(data))}
        return Response(content=b"" if request.method == "HEAD" else data, headers=headers)

    app.add_api_route(f"{RESOURCE_PREFIX}/{{route}}/{{resource_id}}/{{path:path}}", resource, methods=["GET", "HEAD"])
