# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Wire contract for AgentServer-owned, capability-authorized WebUI files."""

from __future__ import annotations

import base64
import binascii
import json
import re
from pathlib import PurePosixPath

from agent_gateway.common import env_names

RESOURCE_PREFIX = "/extension-assets/_agent"
MAX_RESOURCE_BYTES = 1024 * 1024
MAX_RESOURCE_SET_BYTES = 4 * MAX_RESOURCE_BYTES
MAX_RESOURCE_FILES = 64
# Packaged static JS/CSS bundles (for example offline visualization libraries)
# may exceed 1 MiB. 5 MiB encodes to ~6.67 MiB in base64, which fits inside
# the 8 MiB AGENT_WS_MAX_MESSAGE_BYTES unary frame budget with envelope headroom.
MAX_STATIC_RESOURCE_BYTES = 5 * 1024 * 1024
# Legacy name kept for callers/tests; ``static_resource_limit_bytes`` reads the
# registered pair (AGENT_GATEWAY_* first, then this JIUWENSWARM_* name).
MAX_STATIC_RESOURCE_BYTES_ENV = env_names.WEBUI_MAX_STATIC_RESOURCE_BYTES.legacy[0]
STATIC_LARGE_ASSET_SUFFIXES = frozenset({".js", ".css"})
RESOURCE_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
}
_RESOURCE_PATH_PATTERN = re.compile(r"[A-Za-z0-9._/-]+")
_RESERVED_PATH_PART_PATTERN = re.compile(
    r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.IGNORECASE
)
_RESOURCE_ROUTE_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


def static_resource_limit_bytes() -> int:
    """Return the configured per-file cap for packaged static JS/CSS assets."""
    raw = (env_names.get(env_names.WEBUI_MAX_STATIC_RESOURCE_BYTES) or "").strip()
    if not raw:
        return MAX_STATIC_RESOURCE_BYTES
    try:
        configured = int(raw)
    except ValueError:
        return MAX_STATIC_RESOURCE_BYTES
    return max(MAX_RESOURCE_BYTES, min(configured, MAX_STATIC_RESOURCE_BYTES))


def max_resource_bytes_for_path(path: str, *, static_asset: bool = False) -> int:
    """Return the single-file byte limit for a resource path."""
    if static_asset and PurePosixPath(path).suffix.lower() in STATIC_LARGE_ASSET_SUFFIXES:
        return static_resource_limit_bytes()
    return MAX_RESOURCE_BYTES


def resource_path(value: str) -> str:
    """Validate one canonical relative resource path without filesystem guessing."""
    if (not isinstance(value, str) or not value or len(value) > 512
            or _RESOURCE_PATH_PATTERN.fullmatch(value) is None
            or any(part in ("", ".", "..") or part.endswith(".")
                   or _RESERVED_PATH_PART_PATTERN.fullmatch(part)
                   for part in value.split("/"))
            or PurePosixPath(value).suffix.lower() not in RESOURCE_MIME_TYPES):
        raise ValueError("Invalid WebUI resource path")
    return value


def encode_resource_route(user_id: str, session_id: str, connection_id: str) -> str:
    """Encode routing facts; the separate random resource ID grants access.

    Applies the same constraints as decode_resource_route so this function
    cannot emit a route that decoding always rejects.
    """
    parts = (user_id, session_id, connection_id)
    if (any(not isinstance(part, str) or len(part) > 512 for part in parts)
            or bool(session_id) == bool(connection_id)):
        raise ValueError("Invalid WebUI resource route")
    raw = json.dumps(list(parts), ensure_ascii=False, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_resource_route(value: str) -> tuple[str, str, str]:
    """Reject malformed and noncanonical routing information before E2A dispatch."""
    if (
        not isinstance(value, str)
        or len(value) > 4096
        or _RESOURCE_ROUTE_PATTERN.fullmatch(value) is None
    ):
        raise ValueError("Invalid WebUI resource route")
    try:
        parts = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise ValueError("Invalid WebUI resource route") from exc
    if (not isinstance(parts, list) or len(parts) != 3
            or any(not isinstance(part, str) or len(part) > 512 for part in parts)
            or bool(parts[1]) == bool(parts[2]) or encode_resource_route(*parts) != value):
        raise ValueError("Invalid WebUI resource route")
    return parts[0], parts[1], parts[2]
