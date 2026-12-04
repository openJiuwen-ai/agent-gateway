"""One-time workspace ticket verification for Web/TUI WebSocket handshakes.

AgentOS workspace affinity sends a login to the node that owns the user's
workspace. The PlatformGateway issues a short-lived ticket bound to the login
token and that node; the target AgentGateway redeems it once while accepting
the WebSocket upgrade. A ticket is never retried: a failed or ambiguous verify
rejects the handshake.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from agent_gateway.common.security.ws_origin import get_header_value
from agent_gateway.extensions.agentos.workspace_affinity import workspace_affinity_enabled

logger = logging.getLogger(__name__)

_PLATFORM_GATEWAY_URL_ENV = "AGENTOS_PLATFORM_GATEWAY_URL"
_DEFAULT_PLATFORM_GATEWAY_URL = "http://127.0.0.1:28090"
_VERIFY_PATH = "/api/v1/workspace/connection/verify"
_TICKET_HEADER = "X-Workspace-Ticket"
_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class WorkspaceHandshakeDecision:
    """Outcome of the one-time workspace ticket check for one handshake.

    ``username`` is the IAM-authenticated workspace username, and is set only
    when affinity verification positively succeeded. Callers must not use it as
    an identity when the check was skipped.
    """

    allowed: bool
    reason: str = ""
    username: str = ""


_ALLOWED = WorkspaceHandshakeDecision(allowed=True)


def _deny(reason: str) -> WorkspaceHandshakeDecision:
    return WorkspaceHandshakeDecision(allowed=False, reason=reason)


def _header_values(headers: Any, name: str) -> list[str]:
    """Return every non-empty value for a header, preserving duplicate evidence."""
    items = getattr(headers, "items", None)
    if callable(items):
        try:
            pairs = list(items())
        except Exception:  # noqa: BLE001 - unreadable handshake headers fail closed
            return []
        values: list[str] = []
        for key, value in pairs:
            if str(key).strip().lower() != name.lower():
                continue
            text = str(value).strip()
            if text:
                values.append(text)
        return values
    if isinstance(headers, Mapping):
        value = headers.get(name)
        if value is None:
            value = headers.get(name.lower())
        text = str(value or "").strip()
        return [text] if text else []
    value = get_header_value(headers, name)
    text = str(value or "").strip()
    return [text] if text else []


def _bearer_token(headers: Any) -> str | None:
    """Return the strict ``Authorization: Bearer`` credential.

    Cookies and query parameters are deliberately not accepted: the workspace
    verify request must present the same Bearer token IAM authenticated.
    """
    authorization = _header_values(headers, "authorization")
    if len(authorization) != 1:
        return None
    scheme, _, token = authorization[0].partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


def _authenticated_username(auth_result: Any) -> str:
    """Return the username IAM bound to this handshake, never a declared one."""
    if auth_result is None or not bool(getattr(auth_result, "success", False)):
        return ""
    extensions = getattr(auth_result, "extensions", None)
    if not isinstance(extensions, Mapping):
        return ""
    return str(extensions.get("username") or "").strip()


def _verify_url() -> str:
    base = (
        os.environ.get(_PLATFORM_GATEWAY_URL_ENV, "").strip()
        or _DEFAULT_PLATFORM_GATEWAY_URL
    )
    return base.rstrip("/") + _VERIFY_PATH


def _async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, trust_env=False)


async def _post_verification(*, token: str, ticket: str) -> dict[str, Any]:
    """Post one verify request; no retry is attempted on any failure."""
    async with _async_client() as client:
        response = await client.post(
            _verify_url(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json={"ticket": ticket},
        )
    if response.status_code != 200:
        raise ValueError(f"workspace verify returned HTTP {response.status_code}")
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("workspace verify returned a non-object envelope")
    return body


def _validate_envelope(body: Mapping[str, Any], username: str) -> WorkspaceHandshakeDecision:
    if body.get("code") != 200:
        return _deny("workspace verify envelope did not report success")
    data = body.get("data")
    if not isinstance(data, Mapping):
        return _deny("workspace verify envelope has no data")
    returned_username = str(data.get("username") or "").strip()
    returned_workspace = str(data.get("workspace") or "").strip()
    if returned_username != username:
        return _deny("workspace verify username does not match the authenticated user")
    if returned_workspace != username:
        return _deny("workspace verify workspace does not match the authenticated user")
    return WorkspaceHandshakeDecision(allowed=True, username=username)


async def verify_workspace_handshake(
    *,
    headers: Any,
    auth_result: Any,
    channel: str,
) -> WorkspaceHandshakeDecision:
    """Verify the workspace ticket for one real WebSocket handshake.

    The check is off unless workspace affinity is enabled. When it is enabled,
    every failure rejects the handshake: a missing IAM username (including an
    auth-disabled deployment), a missing or ambiguous ticket, an unavailable
    PlatformGateway, or an envelope that does not bind the returned username and
    workspace to the authenticated user. The IAM result is the only source of
    the connection identity; the verify body is never trusted as a claim.
    """
    try:
        return await _verify_workspace_handshake(
            headers=headers, auth_result=auth_result, channel=channel,
        )
    except Exception:  # noqa: BLE001 - the handshake must fail closed
        logger.exception(
            "workspace ticket verification crashed channel=%s; rejecting handshake",
            channel,
        )
        return _deny("workspace ticket verification failed")


async def _verify_workspace_handshake(
    *,
    headers: Any,
    auth_result: Any,
    channel: str,
) -> WorkspaceHandshakeDecision:
    try:
        enabled = bool(workspace_affinity_enabled())
    except Exception:  # noqa: BLE001 - a broken gate must not admit the handshake
        logger.warning(
            "workspace affinity gate failed channel=%s; rejecting handshake",
            channel,
            exc_info=True,
        )
        return _deny("workspace affinity gate unavailable")
    if not enabled:
        return _ALLOWED

    username = _authenticated_username(auth_result)
    if not username:
        return _deny("authenticated username is unavailable")

    tickets = _header_values(headers, _TICKET_HEADER)
    if len(tickets) != 1:
        return _deny("workspace ticket is missing or ambiguous")
    token = _bearer_token(headers)
    if not token:
        return _deny("Bearer credential is unavailable")

    try:
        body = await _post_verification(token=token, ticket=tickets[0])
    except Exception as exc:  # noqa: BLE001 - verification failure fails closed
        logger.warning(
            "workspace ticket verification failed channel=%s error=%s",
            channel,
            type(exc).__name__,
        )
        return _deny("workspace ticket verification unavailable")

    decision = _validate_envelope(body, username)
    if not decision.allowed:
        logger.warning(
            "workspace ticket rejected channel=%s reason=%s",
            channel,
            decision.reason,
        )
    return decision
