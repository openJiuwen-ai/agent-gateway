# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Dispatch Web HTTP calls into WebChannel RPC method pipeline."""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

from e2a.message import Message, ReqMethod

from agent_gateway.common.request_ext import attach_to_metadata as _ext_attach
from agent_gateway.common.request_ext import build_ext_from_source as _ext_build
from agent_gateway.common.protocol_ids import (
    InvalidProtocolId,
    validate_swarmflow_control_params,
)
from agent_gateway.common.protocol_methods import SWARMFLOW_CONTROL_METHODS
from agent_gateway.enterprise import is_enterprise
from agent_gateway.enterprise.user_plane_auth.enabled import user_plane_enabled, user_plane_gates_method
from agent_gateway.channel_manager.web.asset_publish_auth import (
    AUTH_MODE_METHOD,
    PublishAuthError,
    authorize_publish,
    publish_auth_mode,
    verify_publish_identity,
)
from agent_gateway.common.request_method import ASSET_PUBLISH_CONTEXT_FIELDS, ASSET_PUBLISH_PATHS
from agent_gateway.channel_manager.web.trusted_header_authenticator import (
    TrustedHeaderAuthenticator,
    routing_identity_from_headers,
)
from agent_gateway.extensions.auth.gate import GateEntry, GateRequest, UnifiedGate
from agent_gateway.extensions.auth.identity import AuthMethod, IdentityContract
from agent_gateway.channel_manager.web.invoke import dispatch_web_request as invoke_web_request
from agent_gateway.channel_manager.web.trace_agent_name import LEGACY_ACCESS_TOKEN_COOKIE, USER_ACCESS_TOKEN_COOKIE
from agent_gateway.channel_manager.web.outbound import (
    HttpJsonOutbound,
    HttpSseOutbound,
    bind_http_session,
)

logger = logging.getLogger(__name__)


async def decide_user_plane_http(
    *,
    path: str = "",
    headers: Any = None,
    query: Any = None,
    body: dict[str, Any] | None = None,
) -> Any:
    """企业版用户面的门禁：未启用时返回 ``None``，启用时返回 ``UserPlaneVerdict``。

    依赖（身份中心、Manager 库）不可用时返回 503 的结论，调用方按状态码返回；
    这既不是拒绝也不是放行。
    """
    if not user_plane_enabled():
        return None
    from agent_gateway.enterprise.user_plane_auth.user_plane_gate import (
        RequestFacts,
        UserPlaneUnavailable,
        UserPlaneVerdict,
        get_user_plane_gate,
    )

    try:
        return await get_user_plane_gate().decide(
            RequestFacts(path=path, headers=headers, query=query, body=body)
        )
    except UserPlaneUnavailable as exc:
        logger.warning("[WebHTTP] user plane dependencies unavailable reason=%s", exc)
        return UserPlaneVerdict.unavailable()


async def guard_user_plane_request(request: Any) -> Any:
    """不经过 ``dispatch_http_request`` 的 HTTP 入口使用的门禁入口（文件接口、轨迹接口）。

    未启用用户面认证时返回 ``None``，否则返回 ``UserPlaneVerdict``。放行时把身份挂到
    ``request.state.user_plane_identity``：这类入口原本直接采信请求头里声明的用户，
    启用后改用认证出的用户。

    JSON 正文里的身份字段与 ``dispatch_http_request`` 一样参与对账。只读取声明大小不超过
    ``_BODY_LIMIT_BYTES`` 的 JSON 正文：文件上传的正文由处理函数按大小上限分块读取，这里
    不能先把它完整读进内存。超过上限的请求不读取正文，其中声明的身份字段不参与对账；
    这类入口只使用认证出的用户，不采用正文里的身份字段。
    """
    verdict = await decide_user_plane_http(
        path=request.url.path,
        headers=request.headers,
        query=request.query_params,
        body=await _small_json_body(request),
    )
    if verdict is not None and verdict.allowed and verdict.identity is not None:
        request.state.user_plane_identity = verdict.identity
    return verdict


# 门禁阶段读取正文的大小上限；更大的正文留给处理函数按它自己的上限分块读取。
_BODY_LIMIT_BYTES = 64 * 1024


async def _small_json_body(request: Any) -> dict[str, Any] | None:
    """读取较小的 JSON 对象正文；不是 JSON、没有声明大小或超出上限时返回 ``None``。"""
    content_type = str(request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return None
    declared = str(request.headers.get("content-length") or "").strip()
    if not declared.isdigit() or int(declared) > _BODY_LIMIT_BYTES:
        return None
    try:
        body = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return None
    return body if isinstance(body, dict) else None


async def _reject_http(
    channel: Any,
    verdict: Any,
    *,
    req_id: str,
    session_id: str,
    headers: dict[str, str],
    use_sse: bool,
) -> tuple[Any, str, str]:
    """把拒绝结论作为合成的 ``res`` 帧交给出站对象，调用方按错误码映射出状态码。"""
    outbound: HttpJsonOutbound | HttpSseOutbound
    if use_sse:
        outbound = HttpSseOutbound(headers=headers, session_id=session_id)
    else:
        outbound = HttpJsonOutbound(headers=headers, session_id=session_id)
    channel.register_request_outbound(outbound)
    outbound.accept_frame(verdict.frame(req_id))
    if use_sse:
        close = getattr(outbound, "close", None)
        if callable(close):
            await close()
    return outbound, req_id, session_id


def _header_map(headers: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if headers is None:
        return out
    try:
        for k, v in headers.items():
            out[str(k)] = str(v)
    except Exception:  # noqa: BLE001
        pass
    return out


def _get_header(headers: dict[str, str], name: str) -> str:
    want = name.lower()
    for k, v in headers.items():
        if k.lower() == want:
            return str(v).strip()
    return ""


def _cookie_value(headers: dict[str, str], name: str) -> str:
    raw = _get_header(headers, "cookie")
    if not raw:
        return ""
    from agent_gateway.common.request_identity import strip_optional_quotes

    for chunk in raw.split(";"):
        key, _, value = chunk.strip().partition("=")
        if key == name and value:
            return strip_optional_quotes(value.strip())
    return ""


def _cluster_id_cookie(headers: dict[str, str]) -> str:
    return _cookie_value(headers, "cluster_id")


def _build_http_ext(
    hdrs: dict[str, str],
    query: dict[str, list[str]],
) -> dict[str, Any] | None:
    source: dict[str, Any] = dict(hdrs)
    for key, values in query.items():
        if not values:
            continue
        source[key] = values[0]
    ext = _ext_build(source)
    # The enterprise login integration has one built-in credential field.
    # Other extension fields continue to use the existing allowlist.
    if is_enterprise():
        user_token = _get_header(hdrs, "X-User-Token")
        if user_token:
            ext = dict(ext or {}, **{"X-User-Token": user_token})
    return ext


def resolve_http_routing_identity(headers: Any, client_host: str | None) -> dict[str, str]:
    """Resolve notification scope through the same trusted headers as RPC ingress."""
    return routing_identity_from_headers(headers, client_host)


async def _intercept_http_dispatch(
    *,
    channel: Any,
    method: str,
    params: dict[str, Any],
    hdrs: dict[str, str],
    session_id: str,
    req_id: str,
    routing: dict[str, str],
    user_id: str | None,
    outbound: Any,
    channel_id: str,
) -> tuple[bool, dict[str, Any], str | None]:
    """Run the P4 trigger point; extensions unavailable falls back to the native path."""

    try:
        from agent_gateway.extensions_v2 import intercept_gateway_http
    except Exception:  # noqa: BLE001 - extension support is optional
        logger.debug("[WebHTTP] extensions unavailable", exc_info=True)
        return False, params, None
    return await intercept_gateway_http(
        channel=channel,
        method=method,
        params=params,
        headers=hdrs,
        session_id=session_id,
        request_id=req_id,
        routing=routing,
        user_id=user_id,
        connection_id=str(getattr(outbound, "_jiuwen_ws_id", "") or ""),
        channel_id=channel_id,
        outbound=outbound,
    )


async def dispatch_http_request(
    channel: Any,
    *,
    method: str,
    params: dict[str, Any] | None,
    headers: Any = None,
    request_id: str | None = None,
    is_stream: bool = False,
    use_sse: bool = False,
    bind_session_param: bool = True,
    client_host: str | None = None,
    path: str = "",
    query: Any = None,
    user_plane_identity: IdentityContract | None = None,
) -> tuple[Any, str, str]:
    """HTTP adapter: bind request Outbound, then run shared ``invoke.dispatch_web_request``.

    Returns ``(outbound, request_id, session_id)``. Caller must
    ``unregister_request_outbound`` when finished consuming frames.
    Does **not** call ``register_ws``.

    ``use_sse=True`` selects ``HttpSseOutbound`` (SSE / history collectors);
    otherwise ``HttpJsonOutbound`` (unary ``wait_response``). ``is_stream`` only
    sets Message.is_stream for downstream handlers.

    ``path`` and ``query`` (multi-value) are the request's own; the enterprise
    user-plane gate needs them to reconcile declared identity. A caller that has
    already run the gate passes its result as ``user_plane_identity``.
    """
    hdrs = _header_map(headers)
    params = dict(params or {})
    from agent_gateway.common.request_identity import resolve_auth_session

    # 登录会话只用于凭据检索（见 application/inbound.py）。取值口径与 WS 握手一致，
    # 采信与否在门禁给出主体身份之后决定，见下方 ``if not user_id`` 分支。
    auth_session = resolve_auth_session(hdrs)
    req_id = (request_id or _get_header(hdrs, "X-Request-Id") or uuid.uuid4().hex).strip()
    # SwarmFlow 控制入口在转发前先过 run_id 入站契约：与 WS 入口共用同一份
    # 校验（protocol_ids.validate_swarmflow_control_params），超长/错配的
    # run_id 在这里被拒，不再透传给 AgentServer。
    if method in SWARMFLOW_CONTROL_METHODS:
        validate_swarmflow_control_params(params)
    session_id, params = bind_http_session(
        method,
        params,
        header_session_id=_get_header(hdrs, "X-Session-Id"),
        bind_param=bind_session_param,
    )
    identity = user_plane_identity
    if identity is None and user_plane_gates_method(method):
        # 企业版用户面：先过平台会话认证、声明身份对账和实例准入。
        verdict = await decide_user_plane_http(path=path, headers=headers, query=query, body=params)
        if verdict is not None:
            if not verdict.allowed:
                return await _reject_http(
                    channel,
                    verdict,
                    req_id=req_id,
                    session_id=session_id,
                    headers=hdrs,
                    use_sse=use_sse,
                )
            identity = verdict.identity
    if identity is None:
        # 身份取值收在 TrustedHeaderAuthenticator 里。这个入口每个业务请求都会经过，
        # 放行决策只记 DEBUG；is_enterprise 取本模块的名字，既有用例会替换它。
        identity = (
            await UnifiedGate(
                TrustedHeaderAuthenticator(is_enterprise=is_enterprise), allow_level=logging.DEBUG
            ).decide(
                GateRequest(
                    entry=GateEntry.HTTP_REQUEST, channel="web", headers=hdrs, remote=client_host
                )
            )
        ).identity
    trust_tenant_headers = bool(identity.extensions["trusted"])
    user_id = identity.user_id
    channel_id_hdr = _get_header(hdrs, "X-Channel-Id") or "web"
    app_id = _get_header(hdrs, "X-App-Id") or "default"

    outbound: HttpJsonOutbound | HttpSseOutbound
    if use_sse:
        outbound = HttpSseOutbound(headers=hdrs, session_id=session_id)
    else:
        outbound = HttpJsonOutbound(headers=hdrs, session_id=session_id)

    from agent_gateway.channel_manager.web.web_connect import (
        _WEB_CONNECTION_USER_ID_ATTR,
    )

    channel.register_request_outbound(outbound)
    _routing = dict(identity.scope)
    keycloak_publish = False
    if method == AUTH_MODE_METHOD:
        try:
            mode = publish_auth_mode()
        except PublishAuthError as exc:
            await channel.send_response(outbound, req_id, ok=False, code=str(exc), error=str(exc))
        else:
            await channel.send_response(outbound, req_id, ok=True, payload={"auth_mode": mode})
        return outbound, req_id, session_id

    if method in ASSET_PUBLISH_PATHS:
        try:
            auth_mode = publish_auth_mode()
            keycloak_publish = auth_mode == "keycloak"
            authorization = owner = username = None
            if keycloak_publish:
                if identity.auth_method == AuthMethod.PLATFORM_SESSION:
                    from agent_gateway.enterprise.user_plane_auth.user_plane_gate import CREDENTIAL_KEY

                    authorization = identity.extensions.get(CREDENTIAL_KEY)
                    owner = identity.user_id
                else:
                    from agent_gateway.enterprise.user_plane_auth.identity_center import platform_credential

                    authorization = platform_credential(hdrs)
                    owner, username = await verify_publish_identity(channel, authorization, client_host or "")
                raw_user_id = _get_header(hdrs, "X-User-Id")
                if raw_user_id and raw_user_id not in {owner, username}:
                    raise PublishAuthError("IDENTITY_MISMATCH")
            params = await authorize_publish(
                method=method,
                params=params,
                routed_username=user_id or owner,
                iam_user_id=owner,
                iam_username=username,
                authorization=authorization,
                request_id=req_id,
                mode=auth_mode,
            )
            if keycloak_publish:
                user_id = params["_publish_owner"]["iam_user_id"]
                _routing["user_id"] = user_id
        except PublishAuthError as exc:
            code = str(exc)
            await channel.send_response(outbound, req_id, ok=False, code=code, error=code)
            return outbound, req_id, session_id

    # P4：会话绑定之后、租户头信任判断之前触发，既能拿到 session 又能回填身份。
    # deny/consume 由扩展向 outbound 注入合成 res 帧，调用方现有 wait_response
    # 会把它转成标准响应；一期任何异常都回落到原生逻辑。
    extension_params = params
    protected_fields: frozenset[str] = frozenset()
    if keycloak_publish:
        protected_fields = ASSET_PUBLISH_CONTEXT_FIELDS | {"auth"}
        extension_params = {
            key: value
            for key, value in params.items()
            if key not in protected_fields
        }
    handled, intercepted_params, verified_user_id = await _intercept_http_dispatch(
        channel=channel,
        method=method,
        params=extension_params,
        hdrs=hdrs,
        session_id=session_id,
        req_id=req_id,
        routing=_routing,
        user_id=user_id,
        outbound=outbound,
        channel_id=channel_id_hdr,
    )
    if handled:
        if use_sse:
            # The synthetic ``res`` is the only frame for this request; close the
            # stream so the SSE consumer finishes instead of idling to a timeout.
            close = getattr(outbound, "close", None)
            if callable(close):
                await close()
        return outbound, req_id, session_id
    if keycloak_publish:
        extension_result = dict(intercepted_params)
        shadowed = protected_fields.intersection(extension_result)
        if shadowed:
            logger.warning(
                "[WebHTTP] publish extension returned protected fields; ignored: "
                "method=%s fields=%s",
                method,
                ",".join(sorted(shadowed)),
            )
        # The extension may rewrite public publish fields, but the owner/auth
        # context was authorized before interception and must not be replaced.
        # Strip protected keys first, then restore the trusted originals.
        extension_result = {
            key: value
            for key, value in extension_result.items()
            if key not in protected_fields
        }
        params = {
            **extension_result,
            **{key: params[key] for key in protected_fields if key in params},
        }
    else:
        params = intercepted_params
    if keycloak_publish and verified_user_id and verified_user_id != user_id:
        code = "IDENTITY_MISMATCH"
        await channel.send_response(outbound, req_id, ok=False, code=code, error=code)
        return outbound, req_id, session_id
    if verified_user_id:
        # 扩展已校验的身份同时是 metadata/路由身份的权威来源，避免同一次请求里
        # Message.user_id 与 metadata.user_id 出现两个不同值。
        user_id = verified_user_id
        _routing = dict(_routing)
        _routing["user_id"] = verified_user_id

    # 客户端携带的登录会话只在门禁给出主体身份时才采信：主体为空（含信任开关关闭、
    # 头缺失）时按缺失处理。否则任何能访问该端点的客户端只要提供一个已知/泄露的
    # 会话 id，就能让 Gateway 用该会话所属用户的模型凭据发起请求。
    if not user_id:
        auth_session = ""

    setattr(outbound, _WEB_CONNECTION_USER_ID_ATTR, user_id)
    setattr(outbound, "_jiuwen_app_id", app_id)
    setattr(outbound, "_jiuwen_auth_session", auth_session)

    # 仅新建会话且解析到 user_id 时打 http_resolve_identity UA。
    if method == "session.create" and user_id:
        try:
            from agent_gateway.enterprise.capabilities.audit.audit_emit import emit_audit_ua

            emit_audit_ua(
                SUBMDL="gateway",
                PROC="http_resolve_identity",
                UID=user_id,
                session_id=session_id,
                request_id=req_id,
            )
        except Exception:  # noqa: BLE001
            logger.debug(
                "[WebHTTP] http_resolve_identity audit skipped",
                exc_info=True,
            )

    query: dict[str, list[str]] = {}
    if trust_tenant_headers:
        for hk, hv in (
            ("user_id", user_id or ""),
            ("group_id", _get_header(hdrs, "X-Group-Id")),
            ("bot_id", _get_header(hdrs, "X-Bot-Id")),
            ("gateway_id", _get_header(hdrs, "X-Gateway-Id")),
        ):
            # 用户面的身份没有 gateway_id：它没有经过核对，不从请求头补进来。
            if hk == "gateway_id" and identity.auth_method == AuthMethod.PLATFORM_SESSION:
                continue
            if hv:
                query[hk] = [hv]

    ext = None if keycloak_publish else _build_http_ext(hdrs, query if trust_tenant_headers else {})

    mode = str(params.get("mode") or "agent")
    agent_id = str(params.get("agent_id") or "default")

    from agent_gateway.common.request_identity import (
        USER_GROUPS_METADATA_KEY,
        build_message_metadata,
    )

    setattr(outbound, "_web_routing", _routing)
    _agent_identity = dict(identity.extensions["agent_identity"])
    # 四个交互式入口共用同一身份投影出口；这里只提供入口专属键。
    # 企业版用户面：把认证得出的组织列表随请求带给 Agent 准入，用于核对组织归属。
    _groups = identity.extensions.get("groups")
    _extra: dict[str, Any] = {
        "query": query,
        "method": method,
        "ws_id": getattr(outbound, "_jiuwen_ws_id", ""),
        "transport": "web-http",
    }
    if isinstance(_groups, dict) and _groups:
        _extra[USER_GROUPS_METADATA_KEY] = dict(_groups)
    _meta = build_message_metadata(
        user_id=user_id,
        routing=_routing,
        agent_identity=_agent_identity,
        auth_session=auth_session,
        extra=_extra,
    )

    from agent_gateway.channel_manager.web.web_connect import WebChannel

    parse_mode = getattr(channel, "parse_mode", None) or WebChannel.parse_mode
    # 与 WS 入站保持一致：协议包未发布的业务方法动态登记，避免被转发门禁短路。
    parse_req_method = getattr(channel, "parse_req_method", None) or WebChannel.parse_req_method

    authorization = _get_header(hdrs, "authorization")
    cluster_id = _cluster_id_cookie(hdrs)
    metadata = _ext_attach(_meta, ext=ext)
    if trust_tenant_headers and method in (ReqMethod.SESSION_CREATE.value, ReqMethod.CHAT_SEND.value):
        metadata = await channel.trace_agent_names.attach(
            params=params,
            metadata=metadata,
            prefetch_only=method == ReqMethod.SESSION_CREATE.value,
            routing=_routing,
            cluster_id=cluster_id,
            authorization=authorization,
            access_token=_cookie_value(hdrs, USER_ACCESS_TOKEN_COOKIE)
            or _cookie_value(hdrs, LEGACY_ACCESS_TOKEN_COOKIE),
        )

    user_message = Message(
        id=req_id,
        type="req",
        channel_id=getattr(channel, "channel_id", None) or channel_id_hdr or "web",
        session_id=session_id,
        params=params,
        timestamp=time.time(),
        ok=True,
        req_method=parse_req_method(method),
        mode=parse_mode(params.get("mode")),
        is_stream=bool(is_stream),
        app_id=app_id,
        agent_ref={"mode": mode, "id": agent_id},
        user_id=user_id,
        metadata=metadata,
    )

    await invoke_web_request(
        channel,
        method=method,
        params=params,
        request_id=req_id,
        outbound=outbound,
        session_id=session_id,
        user_message=user_message,
        authorization=authorization or None,
        cluster_id=cluster_id or None,
    )
    return outbound, req_id, session_id
