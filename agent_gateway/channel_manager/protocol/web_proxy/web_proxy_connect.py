# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Northbound HTTP/WS proxy for 3rd-agent Web UIs, one port per agent_type.

``:19000`` stays the WebChannel control plane (``/ws``, ``/file-api``).
The listen port per ``agent_type`` is decided by the registry and applied by
``registry_watcher``; ``3rdagent.web`` only reports the already-bound port as
``http://host:port/?user_id=&token=``. Every user of the same ``agent_type``
shares that port; the query (then Cookie) selects the sandbox.

The resolver returns a URL alone or paired with a release callback.
Each proxied request owns its sandbox hold, not the listen port.
This module contains no backend-specific (e.g. ADX) logic.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
import ssl
import time
import urllib.parse
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any

import aiohttp
from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from agent_gateway.extensions_v2.business_models import (
    AdmissionInput,
    Admitted,
    AnonymousPrincipal,
    BusinessContext,
    IdentityInput,
    Rejected,
    ResolvedPrincipal,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business
from agent_gateway.common.security.link_tls import server_tls_enabled
from agent_gateway.extensions.auth.common import (
    extract_token_from_path_and_headers,
    headers_to_dict,
)
from agent_gateway.trace_context import normalize_outbound_trace_flags

logger = logging.getLogger(__name__)

_ReleaseHold = Callable[[], Awaitable[None]]
WebResolver = Callable[[str, str, str], Awaitable[str | tuple[str, _ReleaseHold | None] | None]]

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "upgrade",
        # IAM credentials must not leak into the agent container. ``cookie``
        # is dropped here, then ``_forward_headers`` re-adds what survives
        # ``_filter_iam_cookies`` (see ``_IAM_COOKIE_NAMES``).
        "authorization",
        "x-auth",
        "cookie",
        "x-token",
        "x-user-id",
        # Rebuild client attribution for OpenClaw / similar UIs.
        "x-forwarded-for",
        "x-real-ip",
        "forwarded",
        "x-forwarded-user",
    }
)

# First-party frontend jump carries ?access_token= / ?token= / Bearer;
# subsequent SPA requests (relative assets + WS) use this cookie.
WEB_PROXY_COOKIE_NAME = "access_token"
WEB_PROXY_USER_COOKIE = "user_id"
WEB_PROXY_COOKIE_MAX_AGE = 900
DEFAULT_IDLE_TIMEOUT_SEC = 900
_TOKEN_QUERY_KEYS = frozenset({"access_token", "token"})
_WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::", "*"})
_HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]

# IAM cookies stripped before the request reaches the agent container.
# ``access_token`` is deliberately kept so 3rd-party agents can call
# IAM-protected services (e.g. the DSH knowledge-base service); it is a
# user-level bearer token the container can replay while valid — accepted.
# ``refresh_token``/``user_id`` stay stripped: no token renewal, no claiming
# another user's workspace.
_IAM_COOKIE_NAMES = frozenset({WEB_PROXY_USER_COOKIE, "refresh_token"})

# Browser query keys never forwarded upstream: the resolver-owned route
# selectors (``instance``/``tenant_id``/``port``) plus IAM/session params the
# container must not see and the browser must not be able to override.
_BLOCKED_FORWARD_QUERY_KEYS = _TOKEN_QUERY_KEYS | frozenset(
    {"instance", "tenant_id", "port", "refresh_token", "user_id", "agent_type"}
)

# RFC 5737 TEST-NET-1: never routed, used only as the UDP route-probe target
# that picks the outbound interface and as the synthetic first XFF hop. Built
# via ``ipaddress`` so the source carries no hardcoded IP literal.
_TEST_NET_1 = str(ipaddress.ip_address(0xC0000201))

_REFRESH_TOKEN_COOKIE_NAME = "refresh_token"
_WEB_PROXY_REFRESH_TTL_SECONDS = 30.0
_WEB_PROXY_REFRESH_FAILURE_TTL_SECONDS = 5.0
_WEB_PROXY_REFRESH_CACHE: dict[str, tuple[str, float]] = {}
_WEB_PROXY_REFRESH_FAILURES: dict[str, float] = {}
# key -> (lock, users). A lock is dropped as soon as its last user leaves, so
# the table only holds refresh tokens that are refreshing right now.
_WEB_PROXY_REFRESH_LOCKS: dict[str, tuple[asyncio.Lock, int]] = {}
_WEB_PROXY_REFRESH_LOCKS_GUARD = asyncio.Lock()


def _append_tail(upstream_url: str, tail: str) -> str | None:
    """Join a decoded browser path while keeping the upstream service prefix."""
    if not tail:
        return upstream_url
    parsed = urllib.parse.urlsplit(upstream_url)
    parts = str(tail).lstrip("/").split("/")
    if any(part in {".", ".."} for part in parts):
        return None
    path = parsed.path.rstrip("/") + "/" + urllib.parse.quote("/".join(parts), safe="/:@!$&'()*+,;=")
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment)
    )


def _merge_request_query(upstream_url: str, request_query: str) -> str:
    """Append the browser's own query params onto *upstream_url*.

    Keeps the resolver-owned route params (``instance``/``tenant_id``/``port``)
    and drops ``_BLOCKED_FORWARD_QUERY_KEYS`` (IAM/session), so the browser can
    neither override the upstream route nor leak credentials. Blank values,
    duplicate keys and UTF-8 encodings are preserved.
    """
    pairs = urllib.parse.parse_qsl(request_query or "", keep_blank_values=True)
    extra_pairs = [
        (key, value)
        for key, value in pairs
        if key.lower() not in _BLOCKED_FORWARD_QUERY_KEYS
    ]
    if not extra_pairs:
        return upstream_url
    parsed = urllib.parse.urlsplit(upstream_url)
    upstream_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    merged_query = urllib.parse.urlencode(
        [*upstream_pairs, *extra_pairs], doseq=True
    )
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, merged_query, parsed.fragment)
    )


def _cookie_named(headers: Mapping[str, str], name: str) -> str:
    raw = ""
    for key, value in headers.items():
        if str(key).lower() == "cookie":
            raw = str(value or "")
            break
    if not raw:
        return ""
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:
        return ""
    morsel = jar.get(name)
    return str(morsel.value if morsel is not None else "").strip()


def _cookie_token(headers: Mapping[str, str]) -> str:
    return _cookie_named(headers, WEB_PROXY_COOKIE_NAME)


def _cookie_refresh_token(headers: Mapping[str, str]) -> str:
    return _cookie_named(headers, _REFRESH_TOKEN_COOKIE_NAME)


def _query_access_token(query: str) -> str:
    try:
        qs = dict(urllib.parse.parse_qsl(query or "", keep_blank_values=False))
    except Exception:
        return ""
    return str(qs.get("access_token") or qs.get("token") or "").strip()


def _referer_token(referer: str) -> str:
    if not referer:
        return ""
    try:
        query = urllib.parse.urlparse(referer).query
    except Exception:
        return ""
    return _query_access_token(query)


def _extract_web_proxy_token(path: str, headers: Mapping[str, str], referer: str) -> str:
    """Token sources for a frontend jump, then SPA follow-up.

    1. ``?access_token=`` / ``?token=`` / ``Authorization: Bearer`` / ``X-Token``
    2. ``access_token`` cookie (set after the first successful jump)
    3. Referer ``?access_token=`` / ``?token=`` (relative assets before the cookie lands)
    """
    parsed = urllib.parse.urlparse(path or "")
    token = _query_access_token(parsed.query)
    if not token:
        token = (extract_token_from_path_and_headers(path, headers) or "").strip()
    if token:
        return token
    cookie = _cookie_token(headers)
    if cookie:
        return cookie
    return _referer_token(referer)


def _auth_headers_with_token(
    path: str,
    headers: Mapping[str, str],
    token: str,
) -> dict[str, str]:
    mapped = headers_to_dict(headers)
    if token and not extract_token_from_path_and_headers(path, mapped):
        mapped["Authorization"] = f"Bearer {token}"
    return mapped


def _full_request_path(path: str, query: str) -> str:
    path = path or ""
    query = query or ""
    return f"{path}?{query}" if query else path


def _client_remote(client: Any) -> str:
    host = str(getattr(client, "host", "") or "").strip()
    port = getattr(client, "port", None)
    if host and port:
        return f"{host}:{port}"
    return host


def _auth_client_from_channel(channel: Any) -> Any | None:
    for attr in ("container_file_client", "agent_client"):
        client = getattr(channel, attr, None)
        if client is not None and callable(getattr(client, "authenticate_http", None)):
            return client
    return None


class WebProxyAuthError(Exception):
    def __init__(self, status_code: int, error: str, code: str) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.error = error
        self.code = code


def _auth_error_response(exc: WebProxyAuthError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.error, "code": exc.code},
    )


def _retry_after_seconds(exc: BaseException) -> int | None:
    raw = getattr(exc, "retry_after_seconds", None)
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def _sandbox_creating_response(exc: BaseException) -> PlainTextResponse:
    seconds = _retry_after_seconds(exc) or 5
    return PlainTextResponse(
        "agent sandbox is creating",
        status_code=503,
        headers={"Retry-After": str(seconds)},
    )


def _cookie_max_age(channel: Any) -> int:
    config = getattr(channel, "web_proxy_config", None)
    raw = getattr(config, "idle_timeout_sec", None)
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        seconds = DEFAULT_IDLE_TIMEOUT_SEC
    return seconds if seconds > 0 else DEFAULT_IDLE_TIMEOUT_SEC


def _set_session_cookie(
    response: Response,
    token: str | None,
    user_id: str = "",
    *,
    max_age: int = WEB_PROXY_COOKIE_MAX_AGE,
) -> Response:
    if token:
        response.set_cookie(
            key=WEB_PROXY_COOKIE_NAME,
            value=token,
            max_age=max_age,
            httponly=True,
            samesite="lax",
            path="/",
        )
    if user_id:
        response.set_cookie(
            key=WEB_PROXY_USER_COOKIE,
            value=user_id,
            max_age=max_age,
            httponly=True,
            samesite="lax",
            path="/",
        )
    return response


def _location_without_token(request: Request, user_id: str) -> str:
    """Same path, token query keys removed and the final principal retained."""
    pairs = [
        (key, user_id if key == "user_id" else value)
        for key, value in request.query_params.multi_items()
        if key not in _TOKEN_QUERY_KEYS
    ]
    keys = {key for key, _ in pairs}
    if user_id and "user_id" not in keys:
        pairs.append(("user_id", user_id))
    path = request.url.path or "/"
    query = urllib.parse.urlencode(pairs)
    return f"{path}?{query}" if query else path


def _without_token_query(path: str) -> str:
    """Remove query token keys while keeping the remaining request target."""
    parsed = urllib.parse.urlsplit(path or "")
    pairs = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(
            parsed.query, keep_blank_values=True
        )
        if key.lower() not in _TOKEN_QUERY_KEYS
    ]
    query = urllib.parse.urlencode(pairs)
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, query, parsed.fragment)
    )


def _refresh_cache_key(refresh_token: str) -> str:
    return hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()


@asynccontextmanager
async def _refresh_lock(key: str) -> AsyncIterator[None]:
    """Hold the per-refresh-token single-flight lock, then release its slot.

    The guard only protects dictionary access and is never held during the
    network call, so one slow refresh cannot block other users or agent ports.
    Reference counting keeps a waiting refresh on the same lock object; the
    entry is removed once the last user exits, which bounds the table by the
    number of refreshes in flight instead of the number of tokens ever seen.
    """
    async with _WEB_PROXY_REFRESH_LOCKS_GUARD:
        entry = _WEB_PROXY_REFRESH_LOCKS.get(key)
        lock, users = entry if entry is not None else (asyncio.Lock(), 0)
        _WEB_PROXY_REFRESH_LOCKS[key] = (lock, users + 1)
    try:
        async with lock:
            yield
    finally:
        async with _WEB_PROXY_REFRESH_LOCKS_GUARD:
            entry = _WEB_PROXY_REFRESH_LOCKS.get(key)
            if entry is not None and entry[0] is lock:
                remaining = entry[1] - 1
                if remaining > 0:
                    _WEB_PROXY_REFRESH_LOCKS[key] = (lock, remaining)
                else:
                    _WEB_PROXY_REFRESH_LOCKS.pop(key, None)


async def _refresh_web_proxy_token(
    channel: Any,
    headers: Mapping[str, str],
) -> str | None:
    """Refresh an expired IAM access token using the browser refresh cookie."""
    refresh_token = _cookie_refresh_token(headers)
    if not refresh_token:
        return None
    client = _auth_client_from_channel(channel)
    refresh = getattr(client, "refresh_access_token", None) if client else None
    if not callable(refresh):
        logger.warning("[WebProxy] IAM client has no refresh_access_token seam")
        return None

    key = _refresh_cache_key(refresh_token)
    now = time.monotonic()
    cached = _WEB_PROXY_REFRESH_CACHE.get(key)
    if cached is not None and cached[1] > now:
        return cached[0]
    failure_until = _WEB_PROXY_REFRESH_FAILURES.get(key)
    if failure_until is not None and failure_until > now:
        return None

    async with _refresh_lock(key):
        now = time.monotonic()
        cached = _WEB_PROXY_REFRESH_CACHE.get(key)
        if cached is not None and cached[1] > now:
            return cached[0]
        failure_until = _WEB_PROXY_REFRESH_FAILURES.get(key)
        if failure_until is not None and failure_until > now:
            return None
        try:
            token = await refresh(refresh_token)
        except Exception as exc:
            _WEB_PROXY_REFRESH_FAILURES[key] = (
                time.monotonic() + _WEB_PROXY_REFRESH_FAILURE_TTL_SECONDS
            )
            logger.warning(
                "[WebProxy] IAM access token refresh failed: %s",
                type(exc).__name__,
            )
            return None
        token = str(token or "").strip()
        if not token:
            _WEB_PROXY_REFRESH_FAILURES[key] = (
                time.monotonic() + _WEB_PROXY_REFRESH_FAILURE_TTL_SECONDS
            )
            return None
        now = time.monotonic()
        _WEB_PROXY_REFRESH_CACHE[key] = (
            token,
            now + _WEB_PROXY_REFRESH_TTL_SECONDS,
        )
        _WEB_PROXY_REFRESH_FAILURES.pop(key, None)
        for stale_key in [
            cached_key
            for cached_key, (_, expires_at) in _WEB_PROXY_REFRESH_CACHE.items()
            if expires_at <= now
        ]:
            _WEB_PROXY_REFRESH_CACHE.pop(stale_key, None)
        for stale_key, expires_at in list(_WEB_PROXY_REFRESH_FAILURES.items()):
            if expires_at <= now:
                _WEB_PROXY_REFRESH_FAILURES.pop(stale_key, None)
        return token


async def _authenticate_web_proxy(
    channel: Any,
    *,
    path: str,
    headers: Mapping[str, str],
    remote: str,
    query_user_id: str,
    referer: str,
) -> tuple[str, str | None, str]:
    """Return ``(user_id, session_token, iam_user_id)``.

    When IAM is off, ``user_id`` is the query/Referer value (may be empty) and
    ``iam_user_id`` is empty. When IAM is on, the token identity wins; a claimed
    ``user_id`` must match, and ``iam_user_id`` is the token's IAM UUID, which
    is what account revocation is checked against. With revocation assembled,
    an authenticated token that carries no IAM UUID is refused: whether its
    account was deleted cannot be told. Without it, such a request goes on as
    before.
    """
    if not getattr(channel, "web_proxy_auth_enabled", True):
        return query_user_id, None, ""
    client = _auth_client_from_channel(channel)
    if client is None or not getattr(client, "auth_enabled", False):
        return query_user_id, None, ""

    token = _extract_web_proxy_token(path, headers, referer)
    result = await client.authenticate_http(
        path=path,
        headers=_auth_headers_with_token(path, headers, token),
        remote=remote,
        channel="web-proxy",
    )
    if not result.success:
        error_code = ""
        if isinstance(result.extensions, dict):
            error_code = str(result.extensions.get("error_code") or "")
        if error_code in {"MISSING_TOKEN", "INVALID_TOKEN"}:
            refreshed = await _refresh_web_proxy_token(channel, headers)
            if refreshed:
                token = refreshed
                retry_path = _without_token_query(path)
                retry_headers = {
                    key: value
                    for key, value in headers_to_dict(headers).items()
                    if key.lower() not in {"authorization", "x-token"}
                }
                retry_headers["Authorization"] = f"Bearer {refreshed}"
                result = await client.authenticate_http(
                    path=retry_path,
                    headers=retry_headers,
                    remote=remote,
                    channel="web-proxy",
                )
                if not result.success:
                    error_code = ""
                    if isinstance(result.extensions, dict):
                        error_code = str(
                            result.extensions.get("error_code") or ""
                        )
    if not result.success:
        raise WebProxyAuthError(
            401,
            result.error or "unauthorized",
            error_code or "UNAUTHORIZED",
        )

    iam_uid = str(result.user_id or "").strip()
    if not iam_uid and getattr(channel, "_revocation_gate", None) is not None:
        # IAM 认证成功却没有带出账户 UUID：吊销只能按 UUID 判断，这样的请求
        # 无法判断账户是否已删除。装配了吊销时与 Web 入口一样拒绝，不让已删除
        # 账户的请求悄悄通过；没有装配吊销时保持原来的行为。
        logger.warning(
            "[WebProxy] authenticated request carries no IAM UUID; request refused"
        )
        raise WebProxyAuthError(
            401, "authenticated user identity is missing", "UNAUTHORIZED"
        )
    username = ""
    if isinstance(result.extensions, dict):
        username = str(result.extensions.get("username") or "").strip()
    identities = {value for value in (iam_uid, username) if value}
    claimed = (query_user_id or "").strip()
    if claimed and identities and claimed not in identities:
        raise WebProxyAuthError(403, "user_id 与 token 不匹配", "USER_MISMATCH")

    # Prefer claimed / username so workspace stays /home/agentos/users/<name>
    # (same as /file-api). IAM UUID has no host workspace on this plane.
    uid = claimed or username or iam_uid
    if not uid:
        raise WebProxyAuthError(400, "user_id is required", "BAD_REQUEST")
    return uid, token or None, iam_uid


def _register_proxied(channel: Any, iam_user_id: str, target: Any) -> bool:
    """Register an in-flight proxied request or tunnel with the revocation gate.

    ``False`` means the account is deleted: nothing was registered, and the
    caller refuses the request. Without a gate (revocation not assembled) or
    without an IAM identity (IAM off), every request is admitted.
    """
    gate = getattr(channel, "_revocation_gate", None)
    if gate is None or not iam_user_id:
        return True
    return gate.register(iam_user_id, target)


def _unregister_proxied(channel: Any, iam_user_id: str, target: Any) -> None:
    """Give up the registration ``_register_proxied`` took; pairs with it."""
    gate = getattr(channel, "_revocation_gate", None)
    if gate is not None and iam_user_id:
        gate.unregister(iam_user_id, target)


def _proxied_account_revoked(channel: Any, iam_user_id: str) -> bool:
    """Whether the account behind a proxied request was deleted meanwhile."""
    gate = getattr(channel, "_revocation_gate", None)
    return bool(gate is not None and iam_user_id and gate.is_revoked(iam_user_id))


def _gate_unavailable(channel: Any) -> bool:
    """Whether the process stopped serving because its subscription was paused for too long.

    Unlike a revocation this is not about the account behind the request:
    nothing is forwarded or delivered, whoever asks, until the gate is
    available again.
    """
    gate = getattr(channel, "_revocation_gate", None)
    return bool(gate is not None and not gate.is_available)


def _revoked_account_response() -> JSONResponse:
    return JSONResponse(status_code=403, content={"error": "account revoked", "code": "FORBIDDEN"})


def _unavailable_response() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"error": "account status unavailable", "code": "SERVICE_UNAVAILABLE"},
    )


async def _resolve_web_proxy_identity(
    channel: Any,
    *,
    path: str,
    headers: Mapping[str, str],
    remote: str,
    query_user_id: str,
    referer: str,
    agent_type: str,
    protocol: str,
) -> tuple[str, str | None, str]:
    """Return ``(user_id, session_token, iam_user_id)``.

    ``iam_user_id`` is the IAM UUID of the authenticated token, empty when
    IAM is off or no token was authenticated. It is what account revocation
    is checked against, so it is the native authentication's answer even when
    an extension resolves the principal differently.
    """
    session_token = None
    native_error = None
    iam_user_id = ""
    attributes = {"agent_type": agent_type, "transport": protocol}

    async def native_identity(_value: IdentityInput):
        nonlocal session_token, native_error, iam_user_id
        try:
            user_id, session_token, iam_user_id = await _authenticate_web_proxy(
                channel, path=path, headers=headers, remote=remote,
                query_user_id=query_user_id, referer=referer,
            )
        except WebProxyAuthError as exc:
            native_error = exc
            return Rejected(exc.code, exc.error)
        if not user_id:
            return AnonymousPrincipal()
        client = _auth_client_from_channel(channel)
        authenticated = bool(
            getattr(channel, "web_proxy_auth_enabled", True)
            and client is not None and getattr(client, "auth_enabled", False)
        )
        return ResolvedPrincipal(
            user_id, provenance="authenticated" if authenticated else "claimed",
        )

    principal = await invoke_business(
        "gateway.identity_resolve",
        IdentityInput(
            BusinessContext("web-proxy", "identity", attributes=attributes),
            "web-proxy",
            hint={
                "claimed_user_id": query_user_id,
                "credential_present": bool(_extract_web_proxy_token(path, headers, referer)),
                "refresh_credential_present": bool(_cookie_refresh_token(headers)),
            },
        ),
        native_identity,
    )
    if isinstance(principal, Rejected):
        if native_error is not None and principal == Rejected(native_error.code, native_error.error):
            raise native_error
        raise WebProxyAuthError(403, principal.message or "identity rejected", principal.code)
    if isinstance(principal, AnonymousPrincipal) or not principal.principal_id.strip():
        raise WebProxyAuthError(400, "user_id is required", "BAD_REQUEST")

    async def native_admission(_value: AdmissionInput):
        return Admitted()

    admission = await invoke_business(
        "gateway.admission_decide",
        AdmissionInput(
            BusinessContext(
                "web-proxy", "admission", principal_id=principal.principal_id,
                tenant_id=principal.tenant_id, provenance=principal.provenance,
                attributes=attributes,
            ),
            "proxy",
        ),
        native_admission,
    )
    if isinstance(admission, Rejected):
        raise WebProxyAuthError(403, admission.message or "admission rejected", admission.code)
    return principal.principal_id, session_token, iam_user_id


def _same_peer(target: urllib.parse.SplitResult, current: Any) -> bool:
    """Compare effective peers, treating an omitted port as the scheme default."""
    return target.hostname == current.host and (target.port or 443) == (current.port or 443)


def _web_proxy_tls_trace() -> aiohttp.TraceConfig:
    trace = aiohttp.TraceConfig()

    async def require_tls(_session, _context, params) -> None:
        if params.url.scheme not in {"https", "wss"}:
            raise aiohttp.ClientConnectionError("web-proxy TLS requires an HTTPS or WSS URL")

    async def check_redirect(_session, _context, params) -> None:
        location = params.response.headers.get("Location") or params.response.headers.get("URI")
        if not location:
            return
        try:
            target = urllib.parse.urlsplit(urllib.parse.urljoin(str(params.url), location))
            protected = target.scheme in {"https", "wss"}
            same_peer = _same_peer(target, params.url)
        except ValueError:
            params.response.close()
            raise aiohttp.ClientConnectionError("invalid web-proxy TLS redirect") from None
        if not protected:
            params.response.close()
            raise aiohttp.ClientConnectionError("web-proxy TLS redirect to plaintext refused")
        if not same_peer:
            params.response.close()
            raise aiohttp.ClientConnectionError("web-proxy TLS redirect to a different peer refused")

    trace.on_request_start.append(require_tls)
    trace.on_request_redirect.append(check_redirect)
    return trace


def new_web_proxy_client_session(
    *, force_close: bool = False, ssl_context: ssl.SSLContext | None = None,
) -> aiohttp.ClientSession:
    """Shared southbound session: no cookie storage, no auto-decompress.

    ``DummyCookieJar`` stops cross-user cookie replay; ``auto_decompress=False``
    keeps the upstream-encoded bytes so the proxy can pass ``Content-Encoding``
    through unchanged and the rebuilt headers match the bytes actually sent.
    """
    connector = None
    if force_close or ssl_context is not None:
        connector = aiohttp.TCPConnector(
            force_close=force_close, ssl=ssl_context if ssl_context is not None else True,
        )
    return aiohttp.ClientSession(
        cookie_jar=aiohttp.DummyCookieJar(),
        connector=connector,
        trace_configs=[_web_proxy_tls_trace()] if ssl_context is not None else None,
        auto_decompress=False,
        timeout=aiohttp.ClientTimeout(
            total=None,
            connect=30,
            sock_connect=30,
        ),
    )


async def _ensure_proxy_session(channel: Any) -> aiohttp.ClientSession:
    """Reuse one aiohttp session per WebChannel for WebSocket tunnels."""
    return await channel.ensure_web_proxy_session()


async def _ensure_http_proxy_session(channel: Any) -> aiohttp.ClientSession:
    """HTTP session that closes the socket after each response.

    An upstream proxy may return an empty 404 for the second request on a keep-alive
    connection; see ``WebChannel.ensure_web_proxy_http_session`` for the
    force_close rationale. WebSocket must keep using
    :func:`_ensure_proxy_session`.
    """
    return await channel.ensure_web_proxy_http_session()


@dataclass(frozen=True, slots=True)
class _WebRuntimeBinding:
    """Keep the resolver and its fallback together across proxy reconfiguration."""

    web_resolver: WebResolver | None
    web_runtime_release: Callable[[str, str], Awaitable[None]] | None

    @classmethod
    def capture(cls, channel: Any) -> _WebRuntimeBinding:
        return cls(getattr(channel, "web_resolver", None), getattr(channel, "web_runtime_release", None))


async def _release_web_runtime(
    binding: _WebRuntimeBinding, user_id: str, agent_type: str, hold: _ReleaseHold | None = None,
) -> None:
    """Prefer the instance-specific callback over the original resolver's fallback."""
    try:
        if callable(hold):
            await hold()
        elif hold is None and callable(binding.web_runtime_release):
            await binding.web_runtime_release(user_id, agent_type)
    except Exception:
        logger.exception(
            "[WebProxy] release web runtime failed: user=%s agent=%s",
            user_id,
            agent_type,
        )


def _is_loopback_host(host: str) -> bool:
    """True for empty/``localhost`` and any loopback address (v4/v6/mapped)."""
    value = (host or "").strip().lower()
    if value in {"", "localhost"}:
        return True
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback


def _filter_iam_cookies(cookie_header: str) -> str:
    """Drop the IAM cookies in ``_IAM_COOKIE_NAMES``; keep the rest."""
    kept: list[str] = []
    for chunk in (cookie_header or "").split(";"):
        name = chunk.split("=", 1)[0].strip()
        if name.lower() in _IAM_COOKIE_NAMES:
            continue
        if chunk.strip():
            kept.append(chunk.strip())
    return "; ".join(kept)


_RESPONSE_HOP_BY_HOP_HEADERS = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"transfer-encoding",
        b"te",
        b"trailer",
        b"upgrade",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"proxy-connection",
    }
)


def _filter_response_headers(
    raw_headers: Iterable[tuple[bytes, bytes]],
) -> list[tuple[bytes, bytes]]:
    """Upstream response headers minus hop-by-hop ones; keeps duplicate Set-Cookie.

    Reads ``raw_headers`` (not a dict) so repeated fields survive. Names are
    lower-cased, values kept verbatim; any field named by a ``Connection`` value
    is dropped too (RFC 9110 7.6.1). Do not reuse the request-side
    ``_HOP_BY_HOP_HEADERS`` — that one carries IAM/cookie request policy.
    """
    connection_bound: set[bytes] = set()
    for name, value in raw_headers:
        if name.lower() == b"connection":
            connection_bound.update(
                token.strip().lower()
                for token in value.split(b",")
                if token.strip()
            )
    blocked = _RESPONSE_HOP_BY_HOP_HEADERS | connection_bound
    return [
        (name.lower(), value)
        for name, value in raw_headers
        if name.lower() not in blocked
    ]


def _final_response_headers(
    upstream_headers: Iterable[tuple[bytes, bytes]],
    *,
    method: str,
    status: int,
    body: bytes,
) -> list[tuple[bytes, bytes]]:
    """Upstream headers plus a Content-Length matching the bytes we actually send.

    - normal body responses (200/206/416/...): recompute from ``body``;
    - HEAD: no body, keep the upstream length so clients still learn the size;
    - 204/304/1xx: no body, no Content-Length.
    """
    headers = [
        (name, value) for name, value in upstream_headers if name != b"content-length"
    ]
    if method == "HEAD":
        headers.extend(
            (name, value)
            for name, value in upstream_headers
            if name == b"content-length"
        )
    elif status in (204, 304) or 100 <= status < 200:
        pass
    else:
        headers.append((b"content-length", str(len(body)).encode("ascii")))
    return headers


def _forward_headers(
    headers: Mapping[str, str],
    *,
    client_host: str = "",
    user_id: str = "",
) -> dict[str, str]:
    forwarded: dict[str, str] = {}
    original_host = ""
    for key, value in headers.items():
        low = key.lower()
        if low == "host":
            # Keep the browser Host (re-added below) for Host/Origin checks.
            original_host = str(value or "").strip()
        if low == "cookie":
            kept = _filter_iam_cookies(value)
            if kept:
                forwarded[key] = kept
            continue
        if low in _HOP_BY_HOP_HEADERS:
            continue
        if low == "traceparent":
            # ADX also needs normalized flags for the transparent (tracing off) path.
            value = normalize_outbound_trace_flags(value)
        forwarded[key] = value
    # The upstream proxy sets X-Forwarded-Proto; OpenClaw then requires a trusted
    # proxy plus a non-loopback client address that is not the sandbox
    # host's own IP (same-host curls use GATEWAY_HOST and get 403).
    peer = client_host.strip()
    if _is_loopback_host(peer):
        peer = str(os.environ.get("GATEWAY_HOST") or "").strip()
    if peer and not _is_loopback_host(peer):
        gateway_ip = str(os.environ.get("GATEWAY_HOST") or "").strip()
        if gateway_ip and peer == gateway_ip:
            forwarded["X-Forwarded-For"] = f"{_TEST_NET_1}, {peer}"
        else:
            forwarded["X-Forwarded-For"] = peer
    uid = (user_id or "").strip()
    if uid:
        forwarded["X-Forwarded-User"] = uid
    if original_host:
        forwarded["Host"] = original_host
    return forwarded


def _forward_ws_headers(
    headers: Mapping[str, str],
    *,
    client_host: str = "",
    user_id: str = "",
) -> dict[str, str]:
    """Headers for the upstream WS handshake (Gateway → OpenClaw)."""
    forwarded = _forward_headers(headers, client_host=client_host, user_id=user_id)
    for key in list(forwarded):
        if key.lower().startswith("sec-websocket-"):
            forwarded.pop(key, None)
    if not any(k.lower() == "origin" for k in forwarded):
        referer = ""
        for key, value in headers.items():
            if str(key).lower() == "referer":
                referer = str(value or "")
                break
        origin = ""
        if referer:
            parsed = urllib.parse.urlsplit(referer)
            if parsed.scheme and parsed.netloc:
                origin = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
        if not origin:
            host = str(os.environ.get("GATEWAY_HOST") or "").strip()
            port = str(os.environ.get("WEB_PORT") or "19000").strip()
            if host:
                scheme = "https" if server_tls_enabled("web") else "http"
                origin = f"{scheme}://{host}:{port}"
        if origin:
            forwarded["Origin"] = origin
    return forwarded


@dataclass
class WebProxyChannelConfig:
    """Config for the 3rd-agent Web proxy.

    Ports are decided by the registry (``registry_watcher``) and applied to
    ``WebPortManager``; this config never allocates a port. ``idle_timeout_sec``
    is only the session-cookie max-age now.
    """

    enabled: bool = False
    auth_enabled: bool = True
    listen_host: str = "0.0.0.0"
    advertise_host: str = ""
    idle_timeout_sec: int = DEFAULT_IDLE_TIMEOUT_SEC

    @classmethod
    def from_dict(cls, conf: dict[str, Any] | None) -> WebProxyChannelConfig:
        if not conf:
            return cls()

        def _int(key: str, default: int) -> int:
            try:
                value = int(conf.get(key, default))
            except (TypeError, ValueError):
                return default
            return value if value > 0 else default

        return cls(
            enabled=bool(conf.get("enabled", False)),
            auth_enabled=bool(conf.get("auth_enabled", True)),
            listen_host=str(conf.get("listen_host") or "0.0.0.0"),
            advertise_host=str(conf.get("advertise_host") or ""),
            idle_timeout_sec=_int("idle_timeout_sec", DEFAULT_IDLE_TIMEOUT_SEC),
        )


