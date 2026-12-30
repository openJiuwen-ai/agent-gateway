# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Per-agent_type listen ports and the ``3rdagent.web`` control method."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import os
import socket
import ssl
import urllib.parse
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

import aiohttp
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import (
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.types import Receive, Scope, Send

from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_connect import (
    _HTTP_METHODS,
    _TEST_NET_1,
    _WILDCARD_HOSTS,
    WEB_PROXY_USER_COOKIE,
    WebProxyAuthError,
    WebProxyChannelConfig,
    _append_tail,
    _resolve_web_proxy_identity,
    _auth_error_response,
    _authenticate_web_proxy,
    _client_remote,
    _cookie_max_age,
    _cookie_named,
    _ensure_http_proxy_session,
    _ensure_proxy_session,
    _extract_web_proxy_token,
    _filter_response_headers,
    _final_response_headers,
    _forward_headers,
    _forward_ws_headers,
    _full_request_path,
    _gate_unavailable,
    _location_without_token,
    _merge_request_query,
    _query_access_token,
    _proxied_account_revoked,
    _register_proxied,
    _release_web_runtime,
    _retry_after_seconds,
    _revoked_account_response,
    _sandbox_creating_response,
    _set_session_cookie,
    _unavailable_response,
    _unregister_proxied,
)
from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_trace import (
    finish_proxy_error,
    proxy_headers,
    record_proxy_status,
    start_proxy_trace,
)
from agent_gateway.southbound.orchestration.managed.agent_manager import (
    AgentCreateFailed,
    AgentRuntime,
    AgentSandboxCleanupExhausted,
    is_third_party_agent_type,
)
from agent_gateway.telemetry import TraceOperation, bind_request_trace
from agent_gateway.trace_context import trace_id_from_headers

if TYPE_CHECKING:
    from agent_gateway.transport.uvicorn_listener import WebProxyListener

logger = logging.getLogger(__name__)

# How often the background keeper retries ports that failed to bind.
_BIND_RETRY_INTERVAL = 5.0

# Upstream response phases use separate limits: SSE streams stay unlimited,
# but a black-holed upstream must not hold a runtime or socket forever.
_UPSTREAM_HEADER_TIMEOUT_SECONDS = 60.0
_UPSTREAM_BODY_TIMEOUT_SECONDS = 300.0
_WS_HANDSHAKE_TIMEOUT_SECONDS = 30.0


@dataclass
class _PortBinding:
    agent_type: str
    port: int
    listener: WebProxyListener
    closed: bool = False

    async def begin(self) -> bool:
        return not self.closed


def _proxy_config(channel: Any) -> WebProxyChannelConfig:
    config = getattr(channel, "web_proxy_config", None)
    if isinstance(config, WebProxyChannelConfig):
        return config
    return WebProxyChannelConfig()


def _is_wildcard_host(host: str) -> bool:
    return (host or "").strip().lower() in _WILDCARD_HOSTS


def resolver_trace_kwargs(resolver: Any, trace_id: str) -> dict[str, str]:
    """Pass trace_id only to resolvers that can accept it."""
    if not trace_id:
        return {}
    try:
        parameters = inspect.signature(resolver).parameters.values()
    except (TypeError, ValueError):
        return {}
    if any(
        parameter.name == "trace_id"
        or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    ):
        return {"trace_id": trace_id}
    return {}


def _outbound_ip() -> str:
    """Best-effort non-loopback IPv4 of the outbound interface.

    A UDP ``connect`` only makes the kernel pick a route (no packet is sent);
    ``getsockname()`` then yields the local address of that interface.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((_TEST_NET_1, 9))
        return str(sock.getsockname()[0] or "")
    except OSError:
        return ""
    finally:
        sock.close()


def resolve_advertise_host(channel: Any) -> str:
    """Resolve the direct host for 3rdagent.web, preferring advertise_host."""
    config = _proxy_config(channel)
    advertised = str(config.advertise_host or "").strip()
    if advertised:
        return advertised
    listen_host = str(config.listen_host or "").strip()
    env_host = str(os.environ.get("GATEWAY_HOST") or "").strip()
    if env_host:
        return env_host
    channel_host = str(getattr(getattr(channel, "config", None), "host", "") or "").strip()
    for candidate in (listen_host, channel_host):
        if candidate and not _is_wildcard_host(candidate):
            return candidate
    if listen_host in {"127.0.0.1", "localhost"} or channel_host in {"127.0.0.1", "localhost"}:
        return "127.0.0.1"
    outbound = _outbound_ip()
    if outbound and outbound != "127.0.0.1":
        return outbound
    return "127.0.0.1"


def build_web_url(*, host: str, port: int, user_id: str, token: str = "", secure: bool = False) -> str:
    query: dict[str, str] = {"user_id": user_id}
    if token:
        query["token"] = token
    scheme = "https" if secure else "http"
    return f"{scheme}://{host}:{port}/?{urllib.parse.urlencode(query)}"


def _listener_ssl_context(channel: Any) -> ssl.SSLContext | None:
    """The WebChannel certificate also serves its web-proxy ports.

    The proxy ports are browser-facing, so prefer their one-way context; fall
    back to the 19000 context for callers that only configured one.
    """
    config = getattr(channel, "config", None)
    context = getattr(config, "web_proxy_listener_ssl_context", None)
    if not isinstance(context, ssl.SSLContext):
        context = getattr(config, "ssl_context", None)
    return context if isinstance(context, ssl.SSLContext) else None


class WebPortManager:
    """``agent_type →`` one northbound listen port, shared by every user.

    Ports are decided *outside* the Gateway (the registry writes them to etcd);
    :meth:`reconcile` makes the listeners match a desired ``{agent_type: port}``
    map. A port change closes the old listener and binds the new one. There is
    no idle reclamation: a listener stays until it leaves the desired map or the
    manager is closed.
    """

    def __init__(self, channel: Any, config: WebProxyChannelConfig | None = None) -> None:
        self._channel = channel
        self._config = config or _proxy_config(channel)
        self._bindings: dict[str, _PortBinding] = {}
        self._desired: dict[str, int] = {}
        self._failed: dict[str, int] = {}
        self._lock = asyncio.Lock()
        self._keeper: asyncio.Task[None] | None = None
        self._closed = False

    @property
    def config(self) -> WebProxyChannelConfig:
        return self._config

    def update_config(self, config: WebProxyChannelConfig) -> None:
        self._config = config
        self._channel.web_proxy_config = config

    def start(self) -> None:
        if self._closed:
            self._closed = False
        if self._keeper is None or self._keeper.done():
            self._keeper = asyncio.create_task(
                self._keeper_loop(), name="web-proxy-bind-keeper"
            )

    def port_for(self, agent_type: str) -> int | None:
        """The bound listen port for *agent_type*, or ``None`` if not bound."""
        binding = self._bindings.get(agent_type)
        if binding is None or binding.closed:
            return None
        return binding.port

    def desired_port(self, agent_type: str) -> int | None:
        """The registered port for *agent_type*, whether or not it is bound yet."""
        return self._desired.get(agent_type)

    @property
    def closed(self) -> bool:
        """True once :meth:`close_all` has run; no listener will be bound."""
        return self._closed

    async def reconcile(self, desired: dict[str, int]) -> None:
        """Make listeners match *desired* ``{agent_type: port}``.

        Closes listeners that were removed or whose port changed, then binds the
        missing/changed ones. Idempotent; safe to call on every registry change.
        """
        async with self._lock:
            self._desired = {str(k): int(v) for k, v in desired.items()}
            stale: list[_PortBinding] = []
            for agent_type, binding in list(self._bindings.items()):
                want = self._desired.get(agent_type)
                if binding.closed or want is None or want != binding.port:
                    self._bindings.pop(agent_type, None)
                    stale.append(binding)
            to_bind = [
                (agent_type, port)
                for agent_type, port in self._desired.items()
                if agent_type not in self._bindings
            ]
            # Do not let the keeper or a second update reuse an address mid-stop.
            await _stop_bindings(stale)
        for binding in stale:
            logger.info(
                "[WebProxy] listener closed: agent=%s port=%s",
                binding.agent_type,
                binding.port,
            )
        for agent_type, port in to_bind:
            await self._bind(agent_type, port)
        logger.debug(
            "[WebProxy] reconcile desired=%s bound=%s",
            sorted(self._desired),
            sorted(self._bindings),
        )

    async def _bind(self, agent_type: str, port: int) -> None:
        """Bind *port* for *agent_type* unless it is taken or binding fails."""
        async with self._lock:
            if self._closed or agent_type in self._bindings:
                return
            if self._desired.get(agent_type) != port:
                return
            for other, binding in self._bindings.items():
                if binding.port == port and other != agent_type:
                    logger.error(
                        "[WebProxy] port %s already used by agent=%s; skip agent=%s",
                        port,
                        other,
                        agent_type,
                    )
                    return
            listen_host = str(self._config.listen_host or "0.0.0.0").strip() or "0.0.0.0"
            try:
                binding = await _start_listener(self._channel, agent_type, port, listen_host)
            except Exception as exc:
                self._failed[agent_type] = port
                logger.warning(
                    "[WebProxy] bind failed: agent=%s port=%s (will retry): %s", agent_type, port, exc,
                    exc_info=not isinstance(exc, (OSError, RuntimeError, ValueError)),
                )
                return
            self._bindings[agent_type] = binding
            self._failed.pop(agent_type, None)
        logger.info("[WebProxy] listening: agent=%s addresses=%s", agent_type, binding.listener.bound_addresses)

    async def _keeper_loop(self) -> None:
        """Retry ports that failed to bind, until the manager is closed."""
        while not self._closed:
            try:
                await asyncio.sleep(_BIND_RETRY_INTERVAL)
                if self._closed:
                    return
                for agent_type, port in list(self._failed.items()):
                    if self._desired.get(agent_type) == port:
                        await self._bind(agent_type, port)
            except Exception:
                logger.exception("[WebProxy] bind keeper failed")

    async def close_all(self) -> None:
        async with self._lock:
            self._closed = True
            self._desired = {}
            self._failed = {}
            bindings = list(self._bindings.values())
            self._bindings.clear()
            keeper = self._keeper
            self._keeper = None
            await _stop_bindings(bindings, keeper=keeper, close_session=self._close_session)

    async def _close_session(self, attr: str) -> None:
        owner = getattr(self._channel, "web_port_manager", None)
        if owner is not None and owner is not self:
            return
        session = getattr(self._channel, attr, None)
        if session is not None and not getattr(session, "closed", True):
            await session.close()
            if getattr(self._channel, attr, None) is session:
                setattr(self._channel, attr, None)


async def _stop_keeper(keeper: asyncio.Task[None]) -> None:
    keeper.cancel()
    try:
        await keeper
    except asyncio.CancelledError:
        pass


async def _start_listener(
    channel: Any,
    agent_type: str,
    port: int,
    listen_host: str,
) -> _PortBinding:
    from agent_gateway.transport.uvicorn_listener import WebProxyListener

    app = build_agent_port_app(channel, agent_type)
    listener = WebProxyListener(
        app,
        host=listen_host,
        port=port,
        ws_per_message_deflate=True,
        ssl_context=_listener_ssl_context(channel),
    )
    binding = _PortBinding(agent_type=agent_type, port=port, listener=listener)
    app.state.binding = binding
    await asyncio.wait_for(listener.start(), timeout=5)
    return binding


async def _stop_bindings(
    bindings: list[_PortBinding],
    *,
    keeper: asyncio.Task[None] | None = None,
    close_session: Callable[[str], Awaitable[None]] | None = None,
) -> None:
    """Drain detached listeners, and on full shutdown also the keeper and shared sessions."""
    if not bindings and keeper is None and close_session is None:
        return
    for binding in bindings:
        binding.closed = True
    cancelled: asyncio.CancelledError | None = None
    failure: BaseException | None = None

    async def join(resource: str, *stops: Awaitable[None]) -> None:
        nonlocal cancelled, failure
        closing = asyncio.gather(*stops, return_exceptions=True)
        # A watcher stop and a concurrent shutdown can both cancel the waiter.
        while not closing.done():
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError as exc:
                cancelled = cancelled or exc
        for index, result in enumerate(closing.result()):
            if isinstance(result, asyncio.CancelledError):
                cancelled = cancelled or result
            elif isinstance(result, BaseException):
                if failure is None:
                    failure = result
                logger.warning(
                    "[WebProxy] %s stop failed: index=%d error=%s", resource, index, type(result).__name__,
                )

    if keeper is not None:
        await join("keeper", _stop_keeper(keeper))
    if bindings:
        await join("listener", *(binding.listener.stop() for binding in bindings))
    if close_session is not None:
        await join("session", close_session("web_proxy_session"), close_session("web_proxy_http_session"))
    if cancelled is not None:
        raise cancelled
    if failure is not None:
        raise failure


def build_agent_port_app(channel: Any, agent_type: str) -> FastAPI:
    """ASGI app for one agent_type. Paths are the container Web's own paths."""
    app = FastAPI(
        title=f"JiuwenSwarm Web Proxy {agent_type}",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.state.agent_type = agent_type
    app.state.channel = channel
    app.state.binding = None

    async def http_proxy(request: Request, tail: str = "") -> Response:
        return await _handle_http_proxy(app, request, tail=tail)

    async def ws_proxy(websocket: WebSocket, tail: str = "") -> None:
        await _handle_ws_proxy(app, websocket, tail=tail)

    app.add_api_route("/", http_proxy, methods=_HTTP_METHODS, include_in_schema=False)
    app.add_api_route(
        "/{tail:path}",
        http_proxy,
        methods=_HTTP_METHODS,
        include_in_schema=False,
    )
    app.add_api_websocket_route("/", ws_proxy)
    app.add_api_websocket_route("/{tail:path}", ws_proxy)
    return app


async def _activity_begin(app: FastAPI) -> bool:
    """False once the listener is being torn down (the request then 404s)."""
    binding = getattr(app.state, "binding", None)
    if binding is None:
        return True
    return await binding.begin()


async def _proxy_inbound_active(app: FastAPI, channel: Any) -> bool:
    if not getattr(channel, "web_proxy_enabled", False):
        return False
    return await _activity_begin(app)


async def _resolve_upstream_endpoint(
    resolver: Any,
    *,
    headers: Any,
    protocol: str,
    user_id: str,
    agent_type: str,
    operation: TraceOperation | None,
) -> tuple[str, Any]:
    trace_id = trace_id_from_headers(headers)
    with bind_request_trace(operation):
        if operation is not None and operation.trace_id:
            trace_id = str(UUID(hex=operation.trace_id))
        resolved = await resolver(
            user_id,
            agent_type,
            protocol,
            **resolver_trace_kwargs(resolver, trace_id),
        )
    if isinstance(resolved, tuple):
        endpoint, hold = resolved
        return str(endpoint or ""), hold
    return str(resolved or ""), None


def _build_upstream_target_url(
    endpoint: str,
    tail: str,
    query: str,
) -> str | None:
    upstream_url = _append_tail(endpoint, tail)
    if upstream_url is None:
        return None
    return _merge_request_query(upstream_url, query)


async def _handle_http_proxy(app: FastAPI, request: Request, *, tail: str) -> Response:
    channel = app.state.channel
    agent_type = str(app.state.agent_type or "")
    tail = (tail or "").strip("/")
    if not await _proxy_inbound_active(app, channel):
        return PlainTextResponse("not found", status_code=404)

    prepared = await _prepare_http(channel, request, agent_type=agent_type, tail=tail)
    if isinstance(prepared, Response):
        return prepared
    user_id, session_token, held_tail, iam_user_id = prepared
    return await _proxy_http(
        app,
        channel,
        request,
        agent_type=agent_type,
        user_id=user_id,
        session_token=session_token,
        tail=held_tail,
        iam_user_id=iam_user_id,
    )


async def _prepare_http(
    channel: Any,
    request: Request,
    *,
    agent_type: str,
    tail: str,
) -> Response | tuple[str, str | None, str, str]:
    referer = request.headers.get("referer") or ""
    query_user_id = (request.query_params.get("user_id") or "").strip()
    if not query_user_id:
        query_user_id = _cookie_named(request.headers, WEB_PROXY_USER_COOKIE)
    auth_path = _full_request_path(str(request.url.path or ""), str(request.url.query or ""))
    try:
        user_id, session_token, iam_user_id = await _resolve_web_proxy_identity(
            channel,
            path=auth_path,
            headers=request.headers,
            remote=_client_remote(request.client),
            query_user_id=query_user_id,
            referer=referer,
            agent_type=agent_type,
            protocol="http",
        )
    except WebProxyAuthError as exc:
        return _auth_error_response(exc)
    if _query_access_token(str(request.url.query or "")):
        location = _location_without_token(request, user_id)
        return _set_session_cookie(
            RedirectResponse(url=location, status_code=302),
            session_token,
            user_id,
            max_age=_cookie_max_age(channel),
        )
    if not user_id:
        return PlainTextResponse("user_id query parameter is required", status_code=400)
    # 用户删除吊销：已删除账户的请求不转发。登记一直保持到这次代理结束，
    # 流式响应则保持到流结束（见 _proxy_http）。订阅暂停过久时本进程不再处理
    # 任何请求，直到订阅重新就绪。
    if _gate_unavailable(channel):
        logger.info("[WebProxy] request refused while account status is unavailable")
        return _unavailable_response()
    if not _register_proxied(channel, iam_user_id, request):
        logger.warning("[WebProxy] request from revoked account refused")
        return _revoked_account_response()
    return user_id, session_token, tail, iam_user_id


def _request_has_body(request: Request) -> bool:
    """True when the browser request carries a body to forward upstream."""
    if "transfer-encoding" in request.headers:
        return True
    length = str(request.headers.get("content-length") or "").strip()
    return length.isdigit() and int(length) > 0


async def _iter_request_body(request: Request):
    """Stream the request body upstream instead of buffering it whole."""
    async for chunk in request.stream():
        if chunk:
            yield chunk


_PLUGIN_BUNDLE_PREFIX = "__agentbox_plugins_/"
_TARGET_DIGEST_LENGTH = 12


def _request_target_summary(
    tail: str, upstream_url: str
) -> tuple[str, int, int, str]:
    """Return a log-safe summary instead of the full proxy target.

    Plugin bundle paths embed a multi-KB Base64URL payload. Logging them in
    full is synchronous I/O on the event loop and can stall every request when
    the log backend applies backpressure; keep only kind, lengths and an
    opaque digest for correlation.
    """
    normalized = (tail or "").lstrip("/")
    kind = (
        "plugin_bundle"
        if normalized.startswith(_PLUGIN_BUNDLE_PREFIX)
        else "regular"
    )
    digest = hashlib.sha256(
        (tail or "").encode("utf-8", errors="replace")
    ).hexdigest()[:_TARGET_DIGEST_LENGTH]
    query = urllib.parse.urlsplit(upstream_url).query
    return kind, len(tail or ""), len(query), digest


def _agent_create_failed_response(exc: AgentCreateFailed) -> PlainTextResponse:
    failure = getattr(exc, "failure", None)
    code = str(getattr(failure, "code", "") or "CREATE_FAILED")
    message = str(getattr(failure, "message", "") or exc)
    retryable = bool(getattr(failure, "retryable", False))
    headers = {"Retry-After": "5"} if retryable else None
    return PlainTextResponse(
        f"agent creation failed [{code}]: {message}",
        status_code=503 if retryable else 502,
        headers=headers,
    )


def _sandbox_cleanup_exhausted_response(
    exc: AgentSandboxCleanupExhausted,
) -> PlainTextResponse:
    seconds = _retry_after_seconds(exc) or 60
    return PlainTextResponse(
        "agent sandbox cleanup exhausted",
        status_code=503,
        headers={"Retry-After": str(seconds)},
    )


def _agent_create_failed_ws_reason(exc: AgentCreateFailed) -> str:
    failure = getattr(exc, "failure", None)
    code = str(getattr(failure, "code", "") or "CREATE_FAILED")
    return f"agent creation failed [{code}]"[:120]


class _ProxyEventStream(StreamingResponse):
    """Own the upstream response and span until ASGI finishes, even before the first byte."""

    def __init__(
        self, content: AsyncIterable[bytes], *, status_code: int,
        close: Callable[[], Awaitable[None]], operation: TraceOperation | None,
    ) -> None:
        super().__init__(content, status_code=status_code)
        self._close = close
        self._operation = operation
        self._completed = False

    async def stream_response(self, send: Send) -> None:
        await super().stream_response(send)
        self._completed = True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            try:
                await super().__call__(scope, receive, send)
            finally:
                await self._close()
        except BaseException as exc:
            finish_proxy_error(self._operation, exc)
            raise
        if self._operation is not None:
            # Starlette can handle a disconnect by cancelling only the body task.
            self._operation.finish("success" if self._completed else "cancelled")


async def _proxy_http(
    app: FastAPI,
    channel: Any,
    request: Request,
    *,
    agent_type: str,
    user_id: str,
    session_token: str | None,
    tail: str,
    iam_user_id: str = "",
) -> Response:
    operation = start_proxy_trace(
        getattr(request, "headers", None), protocol="http", user_id=user_id,
        method=getattr(request, "method", "GET"),
    )
    try:
        response = await _forward_http(
            channel, request, agent_type=agent_type, user_id=user_id, session_token=session_token,
            tail=tail, iam_user_id=iam_user_id, operation=operation,
        )
    except BaseException as exc:
        finish_proxy_error(operation, exc)
        raise
    record_proxy_status(operation, response.status_code)
    if operation is not None and not isinstance(response, _ProxyEventStream):
        operation.finish(operation.outcome)
    return response


async def _forward_http(
    channel: Any,
    request: Request,
    *,
    agent_type: str,
    user_id: str,
    session_token: str | None,
    tail: str,
    iam_user_id: str,
    operation: TraceOperation | None,
) -> Response:
    resolver = getattr(channel, "web_resolver", None)

    held = False
    hold = None
    defer_release = False
    headers = getattr(request, "headers", None)
    try:
        if not callable(resolver):
            return PlainTextResponse("web resolver is not configured", status_code=503)
        try:
            endpoint, hold = await _resolve_upstream_endpoint(
                resolver,
                headers=headers,
                operation=operation,
                protocol="http",
                user_id=user_id,
                agent_type=agent_type,
            )
        except AgentSandboxCleanupExhausted as exc:
            return _sandbox_cleanup_exhausted_response(exc)
        except AgentCreateFailed as exc:
            return _agent_create_failed_response(exc)
        except Exception as exc:
            if _retry_after_seconds(exc) is not None:
                return _sandbox_creating_response(exc)
            raise
        if not endpoint:
            return PlainTextResponse(
                f"agent not found or no http endpoint: user={user_id} agent_type={agent_type}",
                status_code=404,
            )
        held = True
        session = await _ensure_http_proxy_session(channel)
        upstream_url = _build_upstream_target_url(
            endpoint,
            tail,
            str(request.url.query or ""),
        )
        if upstream_url is None:
            return PlainTextResponse("invalid service path", status_code=400)
        target_kind, path_length, query_length, target_digest = (
            _request_target_summary(tail, upstream_url)
        )
        logger.info(
            "[WebProxy] HTTP proxy: agent=%s method=%s target_kind=%s "
            "path_len=%d query_len=%d target_digest=%s",
            agent_type,
            request.method,
            target_kind,
            path_length,
            query_length,
            target_digest,
        )
        try:
            ctx = session.request(
                request.method,
                upstream_url,
                headers=_forward_headers(
                    proxy_headers(request.headers, operation),
                    client_host=str(getattr(request.client, "host", "") or ""),
                    user_id=user_id,
                ),
                allow_redirects=False,
                data=(
                    _iter_request_body(request)
                    if _request_has_body(request)
                    else None
                ),
            )
            upstream_resp = await asyncio.wait_for(
                ctx.__aenter__(), timeout=_UPSTREAM_HEADER_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[WebProxy] HTTP proxy header timeout: agent=%s target_kind=%s "
                "path_len=%d query_len=%d target_digest=%s",
                agent_type,
                target_kind,
                path_length,
                query_length,
                target_digest,
            )
            return PlainTextResponse("upstream timeout", status_code=504)
        except aiohttp.ClientError as exc:
            logger.warning(
                "[WebProxy] HTTP proxy failed: agent=%s target_kind=%s "
                "path_len=%d query_len=%d target_digest=%s",
                agent_type,
                target_kind,
                path_length,
                query_length,
                target_digest,
            )
            logger.debug("[WebProxy] HTTP proxy error detail: %s", exc)
            return PlainTextResponse(f"upstream error: {exc}", status_code=502)

        method = request.method.upper()
        status = upstream_resp.status
        content_type = upstream_resp.headers.get("Content-Type", "")
        no_body = method == "HEAD" or status in (204, 304) or 100 <= status < 200

        if not no_body and "text/event-stream" in content_type:
            # 写出前复核，与非流式应答一致：等上游应答期间账户被删除时，流不再
            # 交给客户端，改回 403；否则客户端会先收到 200 的应答头。订阅暂停过久
            # 时同样不交付，改回 503。
            if _gate_unavailable(channel):
                logger.info("[WebProxy] stream dropped while account status is unavailable agent=%s", agent_type)
                await ctx.__aexit__(None, None, None)
                return _unavailable_response()
            if _proxied_account_revoked(channel, iam_user_id):
                logger.warning(
                    "[WebProxy] stream to revoked account dropped agent=%s", agent_type,
                )
                await ctx.__aexit__(None, None, None)
                return _revoked_account_response()
            upstream_headers = [
                (name, value)
                for name, value in _filter_response_headers(upstream_resp.raw_headers)
                if name != b"content-length"
            ]
            if not any(name == b"cache-control" for name, _ in upstream_headers):
                upstream_headers.append((b"cache-control", b"no-cache"))

            async def _stream():
                async for chunk in upstream_resp.content.iter_any():
                    # 订阅暂停过久：之后的块不再写给客户端。
                    if _gate_unavailable(channel):
                        logger.info("[WebProxy] stream stopped while account status is unavailable agent=%s", agent_type)
                        if operation is not None:
                            operation.record_outcome("cancelled", reason="account_status_unavailable")
                        break
                    # 账户在流进行期间被删除：之后的块不再写给客户端。
                    if _proxied_account_revoked(channel, iam_user_id):
                        logger.warning("[WebProxy] stream to revoked account stopped agent=%s", agent_type)
                        if operation is not None:
                            operation.record_outcome("cancelled", reason="account_revoked")
                        break
                    yield chunk

            async def close_stream() -> None:
                try:
                    await ctx.__aexit__(None, None, None)
                finally:
                    await _release_web_runtime(channel, user_id, agent_type, hold)
                    _unregister_proxied(channel, iam_user_id, request)

            response = _ProxyEventStream(
                _stream(), status_code=status, close=close_stream, operation=operation,
            )
            response.raw_headers = upstream_headers
            _set_session_cookie(response, session_token, user_id, max_age=_cookie_max_age(channel))
            defer_release = True
            return response

        try:
            if no_body:
                resp_body = b""
            else:
                resp_body = await asyncio.wait_for(
                    upstream_resp.read(),
                    timeout=_UPSTREAM_BODY_TIMEOUT_SECONDS,
                )
            upstream_headers = _filter_response_headers(upstream_resp.raw_headers)
        except asyncio.TimeoutError:
            logger.warning(
                "[WebProxy] HTTP proxy body timeout: agent=%s target_kind=%s "
                "path_len=%d query_len=%d target_digest=%s",
                agent_type,
                target_kind,
                path_length,
                query_length,
                target_digest,
            )
            return PlainTextResponse("upstream timeout", status_code=504)
        finally:
            await ctx.__aexit__(None, None, None)
        # 写出前复核：等上游应答期间账户被删除，应答内容不再交给客户端。
        # 订阅暂停过久时同样不交付，改回 503。
        if _gate_unavailable(channel):
            logger.info("[WebProxy] response dropped while account status is unavailable agent=%s", agent_type)
            return _unavailable_response()
        if _proxied_account_revoked(channel, iam_user_id):
            logger.warning(
                "[WebProxy] response to revoked account dropped agent=%s", agent_type,
            )
            return _revoked_account_response()
        response = Response(content=resp_body, status_code=status)
        # Upstream business headers are passed through (Set-Cookie included);
        # Content-Length is recomputed to match the bytes we actually send.
        response.raw_headers = _final_response_headers(
            upstream_headers, method=method, status=status, body=resp_body
        )
        return _set_session_cookie(
            response, session_token, user_id, max_age=_cookie_max_age(channel)
        )
    finally:
        if held and not defer_release:
            await _release_web_runtime(channel, user_id, agent_type, hold)
        # 流式响应由 close_stream 在流结束或断连时摘除登记。
        if not defer_release:
            _unregister_proxied(channel, iam_user_id, request)


async def _handle_ws_proxy(app: FastAPI, websocket: WebSocket, *, tail: str) -> None:
    channel = app.state.channel
    agent_type = str(app.state.agent_type or "")
    tail = (tail or "").strip("/")
    if not await _proxy_inbound_active(app, channel):
        await websocket.close(code=1008, reason="not found")
        return
    await _proxy_ws(channel, websocket, agent_type=agent_type, tail=tail)


async def _proxy_ws(
    channel: Any,
    websocket: WebSocket,
    *,
    agent_type: str,
    tail: str,
) -> None:
    referer = websocket.headers.get("referer") or ""
    query_user_id = (websocket.query_params.get("user_id") or "").strip()
    if not query_user_id:
        query_user_id = _cookie_named(websocket.headers, WEB_PROXY_USER_COOKIE)
    auth_path = _full_request_path(str(websocket.url.path or ""), str(websocket.url.query or ""))
    try:
        user_id, _session_token, iam_user_id = await _resolve_web_proxy_identity(
            channel,
            path=auth_path,
            headers=websocket.headers,
            remote=_client_remote(websocket.client),
            query_user_id=query_user_id,
            referer=referer,
            agent_type=agent_type,
            protocol="ws",
        )
    except WebProxyAuthError:
        await websocket.close(code=1008, reason="unauthorized")
        return
    if not user_id:
        await websocket.close(code=1008, reason="user_id is required")
        return
    # 用户删除吊销：已删除账户的隧道不建立；登记保持到隧道结束。
    # 订阅暂停过久时不建立任何隧道。accept 之前以 1013 close 会被 uvicorn 变成
    # HTTP 403（客户端可能因此清凭据），所以用拒绝应答回 503，与 Web 入口一致。
    if _gate_unavailable(channel):
        logger.warning("[WebProxy] tunnel refused while account status is unavailable agent=%s", agent_type)
        try:
            await websocket.send_denial_response(_unavailable_response())
        except Exception:
            logger.debug("[WebProxy] denial response ignored", exc_info=True)
        return
    if not _register_proxied(channel, iam_user_id, websocket):
        logger.warning("[WebProxy] tunnel from revoked account refused agent=%s", agent_type)
        await websocket.close(code=1008, reason="account revoked")
        return
    resolver = getattr(channel, "web_resolver", None)

    held = False
    hold = None
    headers = getattr(websocket, "headers", None)
    operation = start_proxy_trace(headers, protocol="ws", user_id=user_id, method="GET")
    try:
        if not callable(resolver):
            await websocket.close(code=1013, reason="web resolver is not configured")
            return
        try:
            endpoint, hold = await _resolve_upstream_endpoint(
                resolver,
                headers=headers,
                operation=operation,
                protocol="ws",
                user_id=user_id,
                agent_type=agent_type,
            )
        except AgentSandboxCleanupExhausted:
            await websocket.close(
                code=1013, reason="agent sandbox cleanup exhausted",
            )
            return
        except AgentCreateFailed as exc:
            await websocket.close(
                code=1011, reason=_agent_create_failed_ws_reason(exc),
            )
            return
        except Exception as exc:
            if _retry_after_seconds(exc) is not None:
                await websocket.close(code=1013, reason="agent sandbox is creating")
                return
            raise
        if not endpoint:
            await websocket.close(code=1008, reason="agent not found")
            return
        held = True
        session = await _ensure_proxy_session(channel)
        upstream_url = _build_upstream_target_url(
            endpoint,
            tail,
            str(websocket.url.query or ""),
        )
        if upstream_url is None:
            await websocket.close(code=1008, reason="invalid service path")
            return
        ws_headers = _forward_ws_headers(
            proxy_headers(websocket.headers, operation),
            client_host=str(getattr(websocket.client, "host", "") or ""),
            user_id=user_id,
        )
        target_kind, path_length, query_length, target_digest = (
            _request_target_summary(tail, upstream_url)
        )
        logger.info(
            "[WebProxy] WS tunnel: agent=%s target_kind=%s path_len=%d "
            "query_len=%d target_digest=%s",
            agent_type,
            target_kind,
            path_length,
            query_length,
            target_digest,
        )
        try:
            ws_ctx = session.ws_connect(upstream_url, headers=ws_headers)
            ws_upstream = await asyncio.wait_for(
                ws_ctx.__aenter__(), timeout=_WS_HANDSHAKE_TIMEOUT_SECONDS
            )
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if isinstance(exc, aiohttp.WSServerHandshakeError):
                record_proxy_status(operation, exc.status)
            finish_proxy_error(operation, exc)
            logger.warning(
                "[WebProxy] WS proxy failed: agent=%s target_kind=%s "
                "path_len=%d query_len=%d target_digest=%s",
                agent_type,
                target_kind,
                path_length,
                query_length,
                target_digest,
            )
            logger.debug("[WebProxy] WS proxy error detail: %s", exc)
            if websocket.client_state.name != "DISCONNECTED":
                try:
                    await websocket.close(code=1011, reason="upstream websocket failed")
                except Exception:
                    logger.debug("[WebProxy] close client websocket ignored", exc_info=True)
            return
        try:
            await websocket.accept()
            # End the handshake before either long-lived pump starts.
            if operation is not None:
                record_proxy_status(operation, 101)
                operation.finish("success")
            tasks = [
                asyncio.create_task(_pump_starlette_to_upstream(websocket, ws_upstream)),
                asyncio.create_task(
                    _pump_upstream_to_starlette(
                        ws_upstream, websocket,
                        # 账户被删除，或订阅暂停过久（之后由装配方以 1013 关闭这条隧道）。
                        blocked=lambda: _proxied_account_revoked(channel, iam_user_id)
                        or _gate_unavailable(channel),
                    )
                ),
            ]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                # Both pumps borrow the sockets, even when the tunnel itself is cancelled.
                for task in tasks:
                    if not task.done():
                        task.cancel()
                results = await asyncio.gather(*tasks, return_exceptions=True)
                for result in results:
                    if isinstance(result, Exception):
                        logger.debug("[WebProxy] WS pump stopped: %s", type(result).__name__)
        finally:
            try:
                await ws_ctx.__aexit__(None, None, None)
            except Exception:
                logger.debug("[WebProxy] close upstream websocket ignored", exc_info=True)
            if websocket.client_state.name != "DISCONNECTED":
                try:
                    await websocket.close()
                except Exception:
                    logger.debug("[WebProxy] close client websocket ignored", exc_info=True)
    except BaseException as exc:
        finish_proxy_error(operation, exc)
        raise
    finally:
        if operation is not None and not operation.finished:
            operation.finish("failed", reason="handshake_rejected")
        if held:
            await _release_web_runtime(channel, user_id, agent_type, hold)
        _unregister_proxied(channel, iam_user_id, websocket)


async def _pump_starlette_to_upstream(
    src: WebSocket,
    dst: aiohttp.ClientWebSocketResponse,
) -> None:
    try:
        while True:
            msg = await src.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            text = msg.get("text")
            data = msg.get("bytes")
            if text is not None:
                await dst.send_str(text)
            elif data is not None:
                await dst.send_bytes(data)
    except WebSocketDisconnect:
        return


async def _pump_upstream_to_starlette(
    src: aiohttp.ClientWebSocketResponse,
    dst: WebSocket,
    *,
    blocked: Callable[[], bool] | None = None,
) -> None:
    async for msg in src:
        # 账户在隧道存续期间被删除，或订阅暂停过久：上游之后的消息不再转给客户端，隧道随之结束。
        if blocked is not None and blocked():
            logger.warning("[WebProxy] tunnel stopped: account revoked or account status unavailable")
            break
        if msg.type == aiohttp.WSMsgType.TEXT:
            await dst.send_text(msg.data)
        elif msg.type == aiohttp.WSMsgType.BINARY:
            await dst.send_bytes(msg.data)
        elif msg.type in (
            aiohttp.WSMsgType.CLOSE,
            aiohttp.WSMsgType.CLOSING,
            aiohttp.WSMsgType.CLOSED,
        ):
            break


def _session_token(ws: Any) -> str:
    path = str(getattr(ws, "path", "") or "")
    headers = getattr(ws, "request_headers", None) or {}
    return _extract_web_proxy_token(path, headers, "")


def register_3rdagent_web_method(channel: Any) -> None:
    """Register ``3rdagent.web`` on the WebChannel method table."""

    async def _handler(
        ws: Any,
        req_id: str,
        params: dict[str, Any],
        session_id: str,
        user_id: str | None = None,
    ) -> None:
        del session_id
        await handle_3rdagent_web(channel, ws, req_id, params, user_id=user_id or "")

    channel.register_method("3rdagent.web", _handler)


async def handle_3rdagent_web(
    channel: Any,
    ws: Any,
    req_id: str,
    params: dict[str, Any] | None,
    *,
    user_id: str = "",
) -> None:
    """Report the northbound port for ``params.agent_type``.

    The port is decided by the registry and applied by ``registry_watcher``;
    this method never allocates or binds. It reads the live listener table and,
    as a side effect, warms up the current user's sandbox (so the first browser
    open is not a 503). The ``url`` is only returned once the sandbox resolves.
    """
    body = params if isinstance(params, dict) else {}
    raw_type = str(body.get("agent_type") or "").strip()
    if not raw_type:
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error="agent_type is required",
            code="BAD_REQUEST",
        )
        return
    if not getattr(channel, "web_proxy_enabled", False):
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error="web proxy is disabled",
            code="WEB_PROXY_DISABLED",
        )
        return

    uid = str(user_id or "").strip()
    if not uid:
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error="user_id is required",
            code="BAD_REQUEST",
        )
        return

    agent_type = AgentRuntime.normalize_agent_type(raw_type)
    if not is_third_party_agent_type(agent_type):
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error="agent has no http web endpoint",
            code="NO_WEB_ENDPOINT",
        )
        return

    auth_on = bool(getattr(channel, "web_proxy_auth_enabled", True))
    token = _session_token(ws) if auth_on else ""
    if auth_on and not token:
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error="token is required on the web session",
            code="BAD_REQUEST",
        )
        return

    manager = _manager_for(channel)
    desired_port = manager.desired_port(agent_type)
    if desired_port is None:
        logger.debug("[WebProxy] no web endpoint registered for agent=%s", agent_type)
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error="agent has no http web endpoint",
            code="NO_WEB_ENDPOINT",
        )
        return
    bound_port = manager.port_for(agent_type)
    if bound_port is None:
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error="agent web port is not listening yet",
            code="PORT_NOT_LISTENING",
            payload={"agent_type": agent_type, "port": desired_port},
        )
        return

    resolver = getattr(channel, "web_resolver", None)
    held = False
    hold = None
    try:
        if callable(resolver):
            try:
                endpoint = await resolver(uid, agent_type, "http")
            except Exception as exc:
                seconds = _retry_after_seconds(exc)
                if seconds is not None:
                    await channel.send_response(
                        ws,
                        req_id,
                        ok=False,
                        error="agent sandbox is creating",
                        code="AGENT_CREATING",
                        payload={
                            "agent_type": agent_type,
                            "port": bound_port,
                            "retry_after_sec": seconds,
                        },
                    )
                    return
                logger.exception(
                    "[WebProxy] 3rdagent.web resolve failed: agent=%s", agent_type
                )
                await channel.send_response(
                    ws,
                    req_id,
                    ok=False,
                    error="web endpoint resolve failed",
                    code="NO_WEB_ENDPOINT",
                )
                return
            if isinstance(endpoint, tuple):
                endpoint, hold = endpoint
            if not endpoint:
                await channel.send_response(
                    ws,
                    req_id,
                    ok=False,
                    error="agent has no http web endpoint",
                    code="NO_WEB_ENDPOINT",
                )
                return
            held = True

        host = resolve_advertise_host(channel)
        url = build_web_url(
            host=host, port=bound_port, user_id=uid, token=token,
            secure=_listener_ssl_context(channel) is not None,
        )
        logger.info("[WebProxy] 3rdagent.web: agent=%s port=%s", agent_type, bound_port)
        await channel.send_response(
            ws,
            req_id,
            ok=True,
            payload={
                "agent_type": agent_type,
                "host": host,
                "port": bound_port,
                "url": url,
            },
        )
    finally:
        if held:
            await _release_web_runtime(channel, uid, agent_type, hold)


def _manager_for(channel: Any) -> WebPortManager:
    manager = getattr(channel, "web_port_manager", None)
    if isinstance(manager, WebPortManager) and not manager.closed:
        return manager
    created = WebPortManager(channel, _proxy_config(channel))
    channel.web_port_manager = created
    created.start()
    return created
