# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bind enterprise publish requests to an authenticated portal identity."""

from __future__ import annotations

import logging
import os
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from agent_gateway.auth.login_credentials import _token_expiry
from agent_gateway.common.request_method import ASSET_PUBLISH_CONTEXT_FIELDS

logger = logging.getLogger(__name__)

AUTH_MODE_METHOD = "marketplace.auth_mode"
PUBLISH_FIELDS = frozenset({
    "kind", "local_id", "metadata", "target_asset_id", "force",
    "draft_id", "operation_id", "request_id", "auth",
})
PUBLISH_KINDS = frozenset({"skill", "agent_template", "agent_group"})
_TRUE_VALUES = frozenset({"1", "true", "yes", "on", "enabled"})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class PublishAuthError(Exception):
    """Carry an error code safe to send to the caller."""


def publish_auth_mode() -> str:
    mode = os.getenv("TEAM_SKILLS_HUB_AUTH_MODE", "gitcode").strip().lower()
    if mode not in {"gitcode", "keycloak"}:
        raise PublishAuthError("AUTH_MODE_UNSUPPORTED")
    return mode


def publish_log_id(value: object) -> str:
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,96}", value):
        return value
    return ""


def _canonical_iam_user_id(value: str) -> str | None:
    if re.fullmatch(r"fuser_[0-9a-f]{32}", value):
        return value
    try:
        return str(UUID(value))
    except ValueError:
        return None


def _allow_insecure_identity_http() -> bool:
    return os.getenv(
        "GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP", ""
    ).strip().lower() in _TRUE_VALUES


def _identity_auth_base(url: str) -> str:
    """Accept only HTTPS, loopback HTTP, or explicitly opted-in plain HTTP."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise PublishAuthError("PUBLISH_AUTH_UNAVAILABLE") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise PublishAuthError("PUBLISH_AUTH_UNAVAILABLE")
    if (
        parsed.scheme == "http"
        and parsed.hostname.lower() not in _LOOPBACK_HOSTS
        and not _allow_insecure_identity_http()
    ):
        raise PublishAuthError("PUBLISH_AUTH_UNAVAILABLE")
    return f"{url.rstrip('/')}/v1/auth"


def _identity_base() -> str:
    identity_url = os.getenv("GATEWAY_IDENTITY_CENTER_URL", "").strip().rstrip("/")
    if identity_url:
        return _identity_auth_base(identity_url)
    # Enterprise deploy config puts Identity Center and Manager Server in the
    # same management namespace, which may differ from the Gateway namespace.
    manager_url = os.getenv("GATEWAY_MANAGER_HTTP_URL", "http://jiuwenswarm-manager-server:8765").strip()
    try:
        hostname = urlsplit(manager_url).hostname or ""
    except ValueError:
        raise PublishAuthError("PUBLISH_AUTH_UNAVAILABLE") from None
    manager = re.fullmatch(
        r"jiuwenswarm-manager-server(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.svc(?:\.cluster\.local)?)?)?",
        hostname,
    )
    if manager is None:
        raise PublishAuthError("PUBLISH_AUTH_UNAVAILABLE")
    scheme = "http" if _allow_insecure_identity_http() else "https"
    return f"{scheme}://jiuwenswarm-identity{manager[1] or ''}:8770/v1/auth"


async def verify_publish_identity(channel, authorization: str | None, remote: str = "") -> tuple[str | None, str | None]:
    """Verify the portal credential even when the Runtime router has no V1 auth hook."""
    if not authorization or not re.fullmatch(r"Bearer [!-~]+", authorization):
        raise PublishAuthError("AUTH_REQUIRED")
    identity = await channel.authenticate_handshake(
        path="/api/v1/marketplace/asset-publish",
        headers={"Authorization": authorization},
        remote=remote,
        channel="web",
    )
    if identity is not None:
        if not identity.success:
            raise PublishAuthError("AUTH_REQUIRED")
        if identity.user_id:
            return identity.user_id, (identity.extensions or {}).get("username")

    base = _identity_base()
    try:
        async with httpx.AsyncClient(
            timeout=8, follow_redirects=False, trust_env=False,
        ) as client:
            response = await client.get(f"{base}/me", headers={"Authorization": authorization})
        if response.status_code in {401, 403}:
            raise PublishAuthError("AUTH_REQUIRED")
        if response.status_code != 200:
            raise PublishAuthError("PUBLISH_AUTH_UNAVAILABLE")
        payload = response.json()
    except PublishAuthError:
        raise
    except (httpx.HTTPError, OSError, ValueError):
        raise PublishAuthError("PUBLISH_AUTH_UNAVAILABLE") from None
    owner = payload.get("user_id") if isinstance(payload, dict) else None
    if not isinstance(owner, str) or not owner:
        raise PublishAuthError("AUTH_REQUIRED")
    return owner, None


async def _check_handoff(authorization: str, token: str, owner: str, connection: str, request_id: str) -> None:
    base = _identity_base()

    from agent_gateway.telemetry import current_request_trace, inject_request_headers

    headers = inject_request_headers({
        "Authorization": authorization,
        "X-User-Token": f"Bearer {token}",
    })
    started = time.monotonic()
    code = "OK"
    status = 0
    try:
        async with httpx.AsyncClient(
            timeout=8, follow_redirects=False, trust_env=False,
        ) as client:
            response = await client.post(f"{base}/federation/{connection}/token-handoff", headers=headers, json={})
        status = response.status_code
        if status == 401:
            raise PublishAuthError("PUBLISH_CREDENTIAL_REQUIRED")
        if status in {403, 404}:
            raise PublishAuthError("IDENTITY_MISMATCH")
        if status != 200:
            raise PublishAuthError("PUBLISH_AUTH_UNAVAILABLE")
        payload = response.json()
        if (
            not isinstance(payload, dict)
            or payload.get("user_id") != owner
            or payload.get("connection_id") != connection
        ):
            raise PublishAuthError("IDENTITY_MISMATCH")
    except PublishAuthError as exc:
        code = str(exc)
        raise
    except (httpx.HTTPError, OSError, ValueError):
        code = "PUBLISH_AUTH_UNAVAILABLE"
        raise PublishAuthError(code) from None
    finally:
        trace = current_request_trace()
        logger.log(
            logging.INFO if code == "OK" else logging.WARNING,
            "event=asset_publish.handoff service=gateway trace_id=%s request_id=%s connection_id=%s result_code=%s "
            "http_status=%s duration_ms=%d",
            trace.trace_id if trace else "", publish_log_id(request_id), connection if code == "OK" else "", code, status,
            (time.monotonic() - started) * 1000,
        )


async def authorize_publish(
    *,
    method: str,
    params: dict,
    routed_username: str | None,
    iam_user_id: str | None,
    iam_username: str | None,
    authorization: str | None,
    request_id: str = "",
    mode: str | None = None,
) -> dict:
    """Strip client claims, verify the bound token, and attach the trusted owner."""
    cleaned = {
        key: value for key, value in params.items()
        if key not in ASSET_PUBLISH_CONTEXT_FIELDS and key.lower() != "x-user-id"
    }
    if (mode if mode is not None else publish_auth_mode()) == "gitcode":
        return cleaned

    if (
        not isinstance(iam_user_id, str)
        or not authorization
        or not re.fullmatch(r"Bearer [!-~]+", authorization)
    ):
        raise PublishAuthError("AUTH_REQUIRED")
    owner = _canonical_iam_user_id(iam_user_id)
    if owner is None:
        raise PublishAuthError("AUTH_REQUIRED")
    # Current Manager routes by the IAM ID. Older portals use the verified username.
    routed_iam_id = _canonical_iam_user_id(routed_username or "")
    if routed_iam_id is None and not iam_username:
        raise PublishAuthError("AUTH_REQUIRED")
    expected_route = iam_username if routed_iam_id is None else owner
    if (routed_iam_id or routed_username) != expected_route:
        raise PublishAuthError("IDENTITY_MISMATCH")
    kind = cleaned.get("kind")
    if kind is not None and (not isinstance(kind, str) or kind not in PUBLISH_KINDS):
        raise PublishAuthError("INVALID_PUBLISH_KIND")

    if not os.getenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "").strip():
        raise PublishAuthError("PUBLISH_AUTH_UNAVAILABLE")
    publish_params = {
        name: cleaned[name] for name in PUBLISH_FIELDS if name in cleaned and name != "auth"
    }
    if method == "assets.publish.commit":
        auth = cleaned.get("auth")
        if not isinstance(auth, dict) or auth.get("oauth_provider") != "keycloak":
            raise PublishAuthError("PUBLISH_CREDENTIAL_REQUIRED")
        token = auth.get("access_token")
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,8192}", token):
            raise PublishAuthError("PUBLISH_CREDENTIAL_REQUIRED")
        expires_at = _token_expiry(token)
        if expires_at is not None and expires_at <= time.time():
            raise PublishAuthError("PUBLISH_CREDENTIAL_REQUIRED")
        connection = auth.get("connection_id")
        if (
            not isinstance(connection, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", connection)
            or connection in {".", ".."}
        ):
            raise PublishAuthError("PUBLISH_CREDENTIAL_REQUIRED")
        await _check_handoff(authorization, token, owner, connection, request_id)
        publish_params["auth"] = {"access_token": token, "oauth_provider": "keycloak"}

    return {
        **publish_params,
        "_publish_owner": {"iam_user_id": owner},
        "_auth_mode": "keycloak",
    }
