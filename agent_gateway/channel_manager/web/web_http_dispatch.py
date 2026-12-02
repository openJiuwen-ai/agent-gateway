# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Dispatch Web HTTP calls into WebChannel RPC method pipeline."""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from e2a.message import Message, ReqMethod

from agent_gateway.common.request_ext import attach_to_metadata as _ext_attach
from agent_gateway.common.request_ext import build_ext_from_source as _ext_build
from agent_gateway.enterprise import is_enterprise
from agent_gateway.channel_manager.web.client_trust import trust_client_identity_headers
from agent_gateway.channel_manager.web.invoke import dispatch_web_request as invoke_web_request
from agent_gateway.channel_manager.web.trace_agent_name import USER_ACCESS_TOKEN_COOKIE
from agent_gateway.channel_manager.web.outbound import (
    HttpJsonOutbound,
    HttpSseOutbound,
    bind_http_session,
)

logger = logging.getLogger(__name__)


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
    for chunk in raw.split(";"):
        key, _, value = chunk.strip().partition("=")
        if key == name and value:
            return value.strip().strip('"')
    return ""


def _cluster_id_cookie(headers: dict[str, str]) -> str:
    """Prefer ``cluster_id`` Cookie; fall back to legacy ``jiuwenclaw_id``."""
    return _cookie_value(headers, "cluster_id") or _cookie_value(
        headers, "jiuwenclaw_id"
    )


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
    from agent_gateway.common.request_identity import normalize_routing_identity

    hdrs = _header_map(headers)
    if not trust_client_identity_headers(client_host):
        return {}
    return normalize_routing_identity({
        "user_id": _get_header(hdrs, "X-User-Id"),
        "group_id": _get_header(hdrs, "X-Group-Id"),
        "bot_id": _get_header(hdrs, "X-Bot-Id"),
        "gateway_id": _get_header(hdrs, "X-Gateway-Id"),
    })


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
) -> tuple[Any, str, str]:
    """HTTP adapter: bind request Outbound, then run shared ``invoke.dispatch_web_request``.

    Returns ``(outbound, request_id, session_id)``. Caller must
    ``unregister_request_outbound`` when finished consuming frames.
    Does **not** call ``register_ws``.

    ``use_sse=True`` selects ``HttpSseOutbound`` (SSE / history collectors);
    otherwise ``HttpJsonOutbound`` (unary ``wait_response``). ``is_stream`` only
    sets Message.is_stream for downstream handlers.
    """
    hdrs = _header_map(headers)
    params = dict(params or {})
    req_id = (request_id or _get_header(hdrs, "X-Request-Id") or uuid.uuid4().hex).strip()
    session_id, params = bind_http_session(
        method,
        params,
        header_session_id=_get_header(hdrs, "X-Session-Id"),
        bind_param=bind_session_param,
    )
    trust_tenant_headers = trust_client_identity_headers(client_host)
    user_id = _get_header(hdrs, "X-User-Id") if trust_tenant_headers else None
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
    _routing = resolve_http_routing_identity(hdrs, client_host)

    # P4：会话绑定之后、租户头信任判断之前触发，既能拿到 session 又能回填身份。
    # deny/consume 由扩展向 outbound 注入合成 res 帧，调用方现有 wait_response
    # 会把它转成标准响应；一期任何异常都回落到原生逻辑。
    handled, params, verified_user_id = await _intercept_http_dispatch(
        channel=channel,
        method=method,
        params=params,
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
    if verified_user_id:
        # 扩展已校验的身份同时是 metadata/路由身份的权威来源，避免同一次请求里
        # Message.user_id 与 metadata.user_id 出现两个不同值。
        user_id = verified_user_id
        _routing = dict(_routing)
        _routing["user_id"] = verified_user_id

    setattr(outbound, _WEB_CONNECTION_USER_ID_ATTR, user_id)
    setattr(outbound, "_jiuwen_app_id", app_id)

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
            if hv:
                query[hk] = [hv]

    ext = _build_http_ext(hdrs, query if trust_tenant_headers else {})

    mode = str(params.get("mode") or "agent")
    agent_id = str(params.get("agent_id") or "default")

    from agent_gateway.common.request_identity import (
        apply_agent_identity_metadata,
        apply_routing_metadata,
        normalize_agent_identity,
    )

    setattr(outbound, "_web_routing", _routing)
    # 展示身份是企业版能力：个人版入口不采信（回环或显式开启信任开关
    # 只影响路由身份，展示身份仍不下发）。
    _agent_identity = (
        normalize_agent_identity(
            {
                "agent_name": _get_header(hdrs, "X-Agent-Name"),
                "agent_id": _get_header(hdrs, "X-Agent-Identity-Id"),
                "runtime_template_id": _get_header(hdrs, "X-Runtime-Template-Id"),
                "agent_template_id": _get_header(hdrs, "X-Agent-Template-Id"),
            }
        )
        if trust_tenant_headers and is_enterprise()
        else {}
    )
    _meta = apply_agent_identity_metadata(
        apply_routing_metadata(
            {
                "query": query,
                "method": method,
                "ws_id": getattr(outbound, "_jiuwen_ws_id", ""),
                "transport": "web-http",
            },
            _routing,
        ),
        _agent_identity,
    )

    from agent_gateway.channel_manager.web.web_connect import WebChannel

    parse_mode = getattr(channel, "parse_mode", None) or WebChannel.parse_mode
    # 与 WS 入站保持一致：协议包未发布的业务方法动态登记，避免被转发门禁短路。
    parse_req_method = getattr(channel, "parse_req_method", None) or WebChannel.parse_req_method

    authorization = _get_header(hdrs, "authorization")
    cluster_id = _cluster_id_cookie(hdrs)
    metadata = _ext_attach(_meta, ext=ext)
    if method == ReqMethod.CHAT_SEND.value and trust_tenant_headers:
        metadata = await channel.trace_agent_names.attach(
            params=params,
            metadata=metadata,
            routing=_routing,
            cluster_id=cluster_id,
            authorization=authorization,
            access_token=_cookie_value(hdrs, USER_ACCESS_TOKEN_COOKIE),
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
