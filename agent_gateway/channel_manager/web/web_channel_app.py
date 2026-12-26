# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FastAPI app for WebChannel: WebSocket and HTTP on the same port."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse

from agent_gateway.common.security.ws_origin import (
    get_header_value,
    is_allowed_browser_origin,
    is_origin_check_enabled,
)
from agent_gateway.channel_manager.web.ws_connection_adapter import StarletteWsAdapter
from agent_gateway.enterprise.user_plane_auth.enabled import user_plane_enabled
from agent_gateway.extensions.application_host import (
    iter_websocket_routes,
    mount_application_plugin_http_routes,
)
from agent_gateway.extensions.auth.identity import AuthMethod, IdentitySource

if TYPE_CHECKING:
    from agent_gateway.channel_manager.web.web_connect import WebChannel
    from agent_gateway.extensions_v2.models import GatewayHandshakeOutput

logger = logging.getLogger(__name__)

_FORBIDDEN_ORIGIN_BODY = "Forbidden: Origin not allowed\n"
_UNAUTHORIZED_BODY = "Unauthorized\n"
_GIT_WS_PATH = "/ws/git"


def normalize_web_ws_path(path: str | None) -> str:
    """Normalize WebChannelConfig.path for FastAPI websocket registration."""
    text = str(path or "").strip() or "/ws"
    if not text.startswith("/"):
        text = f"/{text}"
    # Strip trailing slashes except root; keep "/ws" style paths stable.
    if len(text) > 1:
        text = text.rstrip("/")
    return text


def build_web_channel_app(channel: WebChannel) -> FastAPI:
    """Build the same-port HTTP+WS app bound to one WebChannel instance.

    WebSocket endpoints for ``channel.config.path`` (default ``/ws``) and
    hard-coded ``/ws/git``. HTTP routes (e.g. ``/file-api``) register on the
    same ``app`` without changing existing WS JSON-RPC methods.
    """
    app = FastAPI(
        title="JiuwenSwarm WebChannel",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.state.web_channel = channel
    plugin_registry = getattr(channel, "application_plugin_registry", None)

    register_http_routes(app, channel)
    mount_application_plugin_http_routes(app, plugin_registry)

    main_path = normalize_web_ws_path(channel.config.path)

    async def websocket_endpoint(websocket: WebSocket) -> None:
        await _serve_channel_websocket(channel, websocket)

    # Honor WEB_PATH / --web-path (same as handle_connection path check).
    app.add_api_websocket_route(main_path, websocket_endpoint)
    reserved_paths = {main_path, _GIT_WS_PATH}
    for plugin_id, route in iter_websocket_routes(plugin_registry):
        path = normalize_web_ws_path(route.path)
        if path in reserved_paths:
            raise ValueError(
                f"application plugin {plugin_id} websocket route conflicts with {path}"
            )
        reserved_paths.add(path)

        def _plugin_endpoint_factory(plugin_identifier, route_contribution):
            async def _plugin_endpoint(websocket: WebSocket) -> None:
                if route_contribution.check_origin and await _reject_disallowed_origin(websocket):
                    return
                if user_plane_enabled():
                    rejection, identity = await _decide_user_plane_handshake(websocket)
                    if rejection is not None:
                        await websocket.send_denial_response(rejection)
                        return
                    if (
                        identity.auth_method == AuthMethod.PLATFORM_SESSION
                        and identity.identity_source == IdentitySource.VERIFIED
                    ):
                        websocket.enterprise_plugin_scope = dict(
                            identity.scope, user_id=identity.user_id,
                        )
                    original_receive = websocket.receive

                    async def receive_checked():
                        frame = await original_receive()
                        if (
                            frame["type"] == "websocket.receive"
                            and not await channel._recheck_user_plane(websocket, identity)
                        ):
                            return {"type": "websocket.disconnect", "code": 1008}
                        return frame

                    websocket.receive = receive_checked
                plugin = (
                    plugin_registry.get_application_plugin(plugin_identifier)
                    if plugin_registry is not None
                    else None
                )
                if plugin is None or (
                    not route_contribution.available_when_disabled
                    and not plugin.is_enabled()
                ):
                    await websocket.close(code=1008, reason="application plugin is disabled")
                    return
                await route_contribution.endpoint(websocket)

            return _plugin_endpoint

        app.add_api_websocket_route(path, _plugin_endpoint_factory(plugin_id, route))
    if main_path != _GIT_WS_PATH:
        app.add_api_websocket_route(_GIT_WS_PATH, websocket_endpoint)
    else:
        logger.warning(
            "WebChannel config.path=%s conflicts with git WS path; "
            "only registering once (git handler wins in handle_connection)",
            main_path,
        )

    return app


def register_http_routes(app: FastAPI, channel: WebChannel) -> None:
    """Register optional HTTP routes on the WebChannel port.

    Container file APIs are mounted when the deployment profile admits managed
    routing and ``channel.container_file_client`` is available.

    企业版经 ``gateway.enterprise`` 平面增量挂载管理面 + ``/api/v1`` chat/SSE 等；
    个人版不挂，继续主用 WS。不依赖 ``jiuwenswarm.enterprise``（便于 gateway 拆仓）。
    """
    from agent_gateway.channel_manager.web.container_file_http import (
        attach_container_file_routes,
    )
    from agent_gateway.channel_manager.web.diagnosis_http import (
        attach_diagnosis_routes,
    )
    from agent_gateway.channel_manager.web.trajectory_http import (
        attach_trajectory_routes,
    )
    from agent_gateway.channel_manager.web.mcp_oauth_http import (
        attach_mcp_oauth_routes,
    )
    from agent_gateway.channel_manager.web.web_http_auth import register_auth_routes
    from agent_gateway.channel_manager.protocol.ag_ui.http import attach_ag_ui_routes
    from agent_gateway.channel_manager.web.webui_resource_http import (
        attach_webui_resource_routes,
    )
    from agent_gateway.extensions_v2.webui.http import attach_browser_routes

    # 必须先于扩展包静态资源挂载：/extension-assets 的读取、下载与上传
    # 统一由扩展层代理，回落到 Gateway 包自身的静态目录。
    attach_webui_resource_routes(app, channel)
    attach_browser_routes(app)
    attach_container_file_routes(app, channel)
    attach_trajectory_routes(app, channel)
    # 个人版与企业版均需挂载：OAuth 回调不属于企业平面增量能力。
    attach_mcp_oauth_routes(app)
    # The diagnosis service runs in the AgentServer; these routes only proxy to it.
    attach_diagnosis_routes(app, channel)
    # register auth http routes for huawei account login
    auth_service_provider = getattr(channel, 'auth_service_provider', None)
    credential_update_sink = getattr(channel, 'credential_update_sink', None)
    if auth_service_provider is None and credential_update_sink is None:
        register_auth_routes(app)
    else:
        register_auth_routes(
            app, auth_service_provider=auth_service_provider,
            credential_update_sink=credential_update_sink,
        )
    # MCP Apps sandbox proxy (separate origin from the UI for app iframes)
    from agent_gateway.channel_manager.web.mcp_app_sandbox_http import (
        register_mcp_app_sandbox_routes,
    )

    register_mcp_app_sandbox_routes(app)

    # 企业能力：依赖 Gateway 平面。个人版跳过；企业版组装/挂载失败必须报错，
    # 禁止静默回退成个人版行为。
    from agent_gateway.enterprise import is_enterprise, try_build_enterprise_plane

    if is_enterprise():
        plane = try_build_enterprise_plane()
        if plane is None:
            from agent_gateway.enterprise import EnterprisePlaneError

            raise EnterprisePlaneError(
                "Gateway enterprise plane is required but try_build returned None"
            )
        plane.install_web_channel(app, channel)
    else:
        from agent_gateway.channel_manager.web.personal_share_api import register_personal_share_routes

        register_personal_share_routes(app, channel)
    attach_ag_ui_routes(app, channel)


async def _serve_channel_websocket(channel: WebChannel, websocket: WebSocket) -> None:
    if await _reject_disallowed_origin(websocket):
        return
    # 账户吊销：订阅暂停过久时，本进程已不能判断哪些账户被删除（见 ConnectionIndex。
    # is_available）。握手在 accept 之前以 503 结束，客户端保留凭据稍后重连。
    gate = getattr(channel, "_revocation_gate", None)
    if gate is not None and not gate.is_available:
        logger.warning(
            "[WebChannel] WS handshake refused while account status is unavailable path=%s",
            websocket.url.path,
        )
        await websocket.send_denial_response(PlainTextResponse("Service unavailable\n", status_code=503))
        return
    denied, authenticated_user_id, verified_user_id = await _reject_unauthorized_handshake(channel, websocket)
    if denied:
        return

    user_plane_identity = websocket.scope.get("gateway.user_plane_identity")

    adapter = StarletteWsAdapter(
        websocket,
        authenticated_user_id=authenticated_user_id,
        verified_user_id=verified_user_id,
        user_plane_identity=user_plane_identity,
    )
    adapter.business_principal = websocket.scope.get("gateway.business_principal")
    adapter.business_identity_override = websocket.scope.get("gateway.business_identity_override", False)
    await adapter.accept()
    try:
        await channel.handle_connection(adapter, path=adapter.path)
    except Exception:  # noqa: BLE001 — connection-level isolation
        logger.exception(
            "WebChannel WS handler crashed path=%s remote=%s",
            adapter.path,
            adapter.remote_address,
        )
        if not adapter.closed:
            await adapter.close(code=1011, reason="internal error")


async def _decide_user_plane_handshake(
    websocket: WebSocket,
) -> tuple[JSONResponse | None, Any]:
    """企业版用户面的握手门禁。返回 ``(拒绝响应, 身份)``，两者只在其中一边有值。

    依赖不可用时按 503 拒绝这次握手：握手阶段没有既有的连接可以关闭。
    """
    from agent_gateway.enterprise.user_plane_auth.user_plane_gate import (
        RequestFacts,
        UserPlaneUnavailable,
        UserPlaneVerdict,
        get_user_plane_gate,
    )

    try:
        verdict = await get_user_plane_gate().decide(
            RequestFacts(
                path=websocket.url.path,
                headers=websocket.headers,
                query=websocket.query_params,
            ),
            websocket=True,
        )
    except UserPlaneUnavailable as exc:
        logger.warning(
            "WebChannel 握手拒绝 path=%s reason=user_plane_unavailable detail=%s",
            websocket.url.path,
            exc,
        )
        verdict = UserPlaneVerdict.unavailable()
    if verdict.allowed and verdict.identity is not None:
        return None, verdict.identity
    logger.warning(
        "WebChannel 握手拒绝 path=%s reason=user_plane status=%s code=%s",
        websocket.url.path,
        verdict.status,
        verdict.code,
    )
    return JSONResponse({"detail": verdict.message}, status_code=verdict.status), None


async def _reject_disallowed_origin(websocket: WebSocket) -> bool:
    """Return True when the handshake was rejected (HTTP 403)."""
    enable_origin_check = is_origin_check_enabled()
    origin = get_header_value(websocket.headers, "Origin")
    if not enable_origin_check:
        logger.info(
            "WebChannel 握手检查 path=%s origin=%s enable_origin_check=%s allowed=%s",
            websocket.url.path,
            origin,
            enable_origin_check,
            True,
        )
        return False

    allowed = is_allowed_browser_origin(origin)
    logger.info(
        "WebChannel 握手检查 path=%s origin=%s enable_origin_check=%s allowed=%s",
        websocket.url.path,
        origin,
        enable_origin_check,
        allowed,
    )
    if allowed:
        return False

    logger.warning(
        "WebChannel 握手拒绝 path=%s origin=%s reason=origin_not_allowed",
        websocket.url.path,
        origin,
    )
    await websocket.send_denial_response(
        PlainTextResponse(_FORBIDDEN_ORIGIN_BODY, status_code=403),
    )
    return True


def _websocket_handshake_path(websocket: WebSocket) -> str:
    path = str(websocket.url.path or "")
    query = str(websocket.url.query or "")
    return f"{path}?{query}" if query else path


# Credentials and identity inputs read by V1 and the extension runtime must have a
# single authoritative value. The HTTP acceptor rejects duplicates for the same
# headers; the Upgrade path does the same so V1 and V2 cannot disagree.
_SINGLE_VALUE_HANDSHAKE_HEADERS = frozenset({
    "authorization", "x-token", "x-user-id", "x-auth-session",
    "x-group-id", "x-bot-id", "x-gateway-id",
})


def _duplicated_single_value_header(headers: Any) -> str | None:
    """Return the first duplicated credential/identity header name, if any."""

    items = getattr(headers, "items", None)
    if not callable(items):
        return None
    seen: set[str] = set()
    try:
        pairs = list(items())
    except Exception:  # noqa: BLE001 - unreadable headers fall back to V1
        return None
    for name, _value in pairs:
        if not isinstance(name, str):
            continue
        key = name.strip().lower()
        if key not in _SINGLE_VALUE_HANDSHAKE_HEADERS:
            continue
        if key in seen:
            return key
        seen.add(key)
    return None


async def _gateway_handshake_decision(
    channel: WebChannel, websocket: WebSocket, path: str, remote: str
) -> GatewayHandshakeOutput | None:
    """Ask ``gateway.handshake`` for an opinion; ``None`` means "no V2 opinion"."""

    try:
        from agent_gateway.extensions_v2 import authenticate_gateway_handshake
        from agent_gateway.extensions_v2.models import GatewayHandshakeOutput
    except Exception:  # noqa: BLE001 - extensions unavailable keeps the V1 path
        return None
    duplicated = _duplicated_single_value_header(websocket.headers)
    if duplicated:
        logger.warning(
            "WebChannel 握手拒绝 path=%s reason=duplicated-header name=%s",
            path,
            duplicated,
        )
        return GatewayHandshakeOutput(
            handled=True,
            allow=False,
            error={"code": "DUPLICATE_HEADER", "message": f"duplicate {duplicated} header"},
        )
    try:
        query = {str(key): str(value) for key, value in dict(websocket.query_params).items()}
    except Exception:  # noqa: BLE001 - a malformed query means no query facts
        query = {}
    try:
        start = getattr(channel, "start_extensions", None)
        if callable(start):
            await start()
        decision = await authenticate_gateway_handshake(
            channel,
            path=path,
            headers=websocket.headers,
            query=query,
            remote_addr=remote,
            channel_id="web",
            transport="websocket",
        )
    except Exception:  # noqa: BLE001 - handshake must fall back to V1
        return None
    return decision if isinstance(decision, GatewayHandshakeOutput) else None


async def _reject_unauthorized_handshake(
    channel: WebChannel, websocket: WebSocket
) -> tuple[bool, str | None, str | None]:
    """Reject unauthorized Upgrades and retain the authenticated user identity.

    Returns ``(denied, authenticated_user_id, verified_user_id)``. The outer
    ``gateway.handshake`` can deny before business identity resolution. Native
    V1 authentication and the optional user-plane gate run inside identity
    resolution, followed by connection admission before the socket is accepted.
    Only native verification is projected into ``verified_user_id``; extension
    identity and provenance are retained separately on the connection.
    """
    remote = ""
    client = getattr(websocket, "client", None)
    if client is not None:
        host = getattr(client, "host", "") or ""
        port = getattr(client, "port", "")
        remote = f"{host}:{port}" if host else ""
    path = _websocket_handshake_path(websocket)
    decision = await _gateway_handshake_decision(channel, websocket, path, remote)
    if decision is not None and decision.handled and not bool(decision.allow):
        error = decision.error if isinstance(decision.error, Mapping) else {}
        logger.warning(
            "WebChannel 握手拒绝 path=%s reason=unauthorized code=%s message=%s",
            websocket.url.path,
            error.get("code", ""),
            error.get("message", ""),
        )
        await websocket.send_denial_response(
            PlainTextResponse(_UNAUTHORIZED_BODY, status_code=401),
        )
        return True, None, None

    v2_allowed = decision is not None and decision.handled and bool(decision.allow)
    v2_verified: str | None = None
    if v2_allowed:
        v2_user = str(decision.user_id or "").strip()
        # 未声明 bind_connection_identity 时 user_id 仅供扩展链观察，不能写入
        # 适配器身份字段（authenticated_user_id 参与后续授权判定），避免隐式提权。
        if v2_user and decision.bind_connection_identity:
            v2_verified = v2_user

    return await _resolve_websocket_business_identity(channel, websocket, path, remote, v2_verified)


async def _resolve_websocket_business_identity(
    channel: WebChannel, websocket: WebSocket, path: str, remote: str,
    v2_verified: str | None,
) -> tuple[bool, str | None, str | None]:
    from agent_gateway.extensions_v2.business_models import (
        AdmissionInput, AnonymousPrincipal, BusinessContext,
        IdentityInput, Rejected, ResolvedPrincipal,
    )
    from agent_gateway.extensions_v2.business_runtime import (
        invoke_business, make_identity_verify, make_native_admission,
    )

    native_principal = None
    native_authenticated = None
    native_verified = None
    native_plane = None
    native_denial = None
    identity_input = IdentityInput(BusinessContext("web-ws", "identity"), provider="web-ws")

    async def native_identity(value):
        nonlocal native_principal, native_authenticated, native_verified, native_plane, native_denial
        if value.provider != identity_input.provider or value.hint != identity_input.hint:
            return Rejected("NOT_SUPPORTED", "native WS identity does not support input changes")
        result = await channel.authenticate_handshake(
            path=path, headers=websocket.headers, remote=remote, channel="web",
        )
        if result is not None:
            if not bool(getattr(result, "success", True)):
                return Rejected("UNAUTHORIZED", "Unauthorized")
            native_authenticated = str(getattr(result, "user_id", "") or "").strip()
            extensions = getattr(result, "extensions", None)
            verified = extensions.get("connection_user_id") if isinstance(extensions, dict) else None
            native_verified = verified if isinstance(verified, str) else None
        if v2_verified:
            native_authenticated = native_verified = v2_verified
        if user_plane_enabled() and native_verified is None:
            native_denial, native_plane = await _decide_user_plane_handshake(websocket)
            if native_denial is not None:
                return Rejected("UNAUTHORIZED", "user plane rejected")
        user_id = native_plane.user_id if native_plane is not None else native_authenticated
        native_principal = (
            ResolvedPrincipal(user_id, provenance="native") if user_id else AnonymousPrincipal()
        )
        return native_principal

    async def _verified_principal():
        return native_principal if native_principal is not None else await native_identity(identity_input)

    identity_verify = make_identity_verify(
        provider=identity_input.provider, resolve=_verified_principal,
    )

    async def resolve_identity(value):
        if value.provider != identity_input.provider or value.hint != identity_input.hint:
            return Rejected("NOT_SUPPORTED", "native WS identity does not support input changes")
        return native_principal if native_principal is not None else await native_identity(value)

    try:
        principal = await invoke_business(
            "gateway.identity_resolve", identity_input, resolve_identity,
            services={"identity_verify": identity_verify},
        )
        if isinstance(principal, Rejected):
            logger.warning(
                "WebChannel 握手业务身份拒绝 path=%s reason=%s code=%s message=%s",
                websocket.url.path,
                "identity_resolve",
                principal.code,
                principal.message,
            )
            await websocket.send_denial_response(
                native_denial if native_denial is not None else PlainTextResponse(_UNAUTHORIZED_BODY, status_code=401),
            )
            return True, None, None
        resolved = isinstance(principal, ResolvedPrincipal)
        context = BusinessContext(
            "web-ws", "admission",
            principal_id=principal.principal_id if resolved else None,
            tenant_id=principal.tenant_id if resolved else None,
            provenance=principal.provenance if resolved else "anonymous",
            attributes=principal.attributes,
        )
        admission_input = AdmissionInput(context, intent="connection")

        # Native user-plane authentication and admission ran together above.
        native_admission = make_native_admission(
            intent=admission_input.intent, attributes=admission_input.attributes, label="WS",
        )

        admission = await invoke_business("gateway.admission_decide", admission_input, native_admission)
        if isinstance(admission, Rejected):
            await websocket.send_denial_response(PlainTextResponse("Forbidden\n", status_code=403))
            return True, None, None
    except Exception:  # noqa: BLE001 - business decisions fail closed before accept
        logger.warning("WebChannel WS business decision failed path=%s", websocket.url.path)
        await websocket.send_denial_response(PlainTextResponse("Service unavailable\n", status_code=503))
        return True, None, None

    websocket.scope["gateway.business_principal"] = principal
    # Copying a native result is not a new identity binding. Verification remains
    # valid only for the same subject and provenance produced by native auth.
    unchanged = native_principal is not None and principal == native_principal
    websocket.scope["gateway.business_identity_override"] = not unchanged
    websocket.scope["gateway.user_plane_identity"] = native_plane if unchanged else None
    user_id = principal.principal_id if resolved else None
    if unchanged:
        return False, user_id or native_authenticated, native_verified
    return False, user_id, None


def mount_future_http_router(app: FastAPI, router: Any) -> None:
    """Helper for later phases: ``app.include_router(router, prefix=...)``."""
    app.include_router(router)
