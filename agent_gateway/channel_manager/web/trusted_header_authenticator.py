# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""U3 企业场景的认证器：表达 HTTP 分发与 WS 握手现有的身份信任规则，不做验证。

规则从 ``web_http_dispatch.dispatch_http_request`` 和 ``WebChannel`` 的连接建立代码原样迁入。
它产出的 ``identity_source`` 只会是 ``upstream-declared``，或握手已验证的 ``verified``；
客户端声明的头不会被标成已验证。

- HTTP：来源被 ``GATEWAY_WEB_HTTP_TRUST_CLIENT_HEADERS`` 信任时取 ``X-User-Id`` 与路由身份；
  展示身份另要求企业版。
- WS：握手绑定值优先（空串也算绑定），否则 query ``user_id`` 优先于 ``X-User-Id`` 头；
  路由身份取 query 的 ``group_id`` / ``bot_id`` / ``gateway_id``，不看开关；展示身份另要求
  企业版且来源被信任。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_gateway.channel_manager.web.client_trust import trust_client_identity_headers
from agent_gateway.common.security.ws_origin import get_header_value
from agent_gateway.extensions.auth.gate import GateDecision, GateRequest
from agent_gateway.extensions.auth.identity import AuthMethod, IdentityContract, IdentitySource

_TENANT_HEADERS = (
    ("user_id", "X-User-Id"),
    ("group_id", "X-Group-Id"),
    ("bot_id", "X-Bot-Id"),
    ("gateway_id", "X-Gateway-Id"),
)
_AGENT_HEADERS = (
    ("agent_name", "X-Agent-Name"),
    ("agent_id", "X-Agent-Identity-Id"),
    ("runtime_template_id", "X-Runtime-Template-Id"),
    ("agent_template_id", "X-Agent-Template-Id"),
)


def _header(headers: Any, name: str) -> str:
    """与 ``web_http_dispatch._get_header`` 相同：不分大小写，取到后去空白，缺失给空串。"""
    items = getattr(headers, "items", None)
    if not callable(items):
        return ""
    want = name.lower()
    for key, value in items():
        if str(key).lower() == want:
            return str(value).strip()
    return ""


def routing_identity_from_headers(headers: Any, client_host: Any) -> dict[str, str]:
    """HTTP 入口的路由身份：来源不被信任时为空。"""
    if not trust_client_identity_headers(client_host):
        return {}
    from agent_gateway.common.request_identity import normalize_routing_identity

    return normalize_routing_identity(
        {key: _header(headers, name) for key, name in _TENANT_HEADERS}
    )


def query_user_id(flat_query: dict[str, str]) -> str | None:
    uid = str(flat_query.get("user_id", "") or "").strip()
    return uid or None


def header_user_id(headers: Any) -> str | None:
    raw = get_header_value(headers, "X-User-Id")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def ws_header_source(ws: Any) -> Any:
    """握手头容器：新版适配器放在 ``ws.request.headers``，旧版放在 ``ws.request_headers``。"""
    return (
        getattr(getattr(ws, "request", None), "headers", None)
        or getattr(ws, "request_headers", None)
    )


def declared_connection_user_id(flat_query: dict[str, str], headers: Any) -> str | None:
    return query_user_id(flat_query) or header_user_id(headers)


def connection_user_id(verified_user_id: Any, flat_query: dict[str, str], ws: Any) -> str | None:
    """连接身份：握手已绑定的值优先，否则 query ``user_id`` 优先于 ``X-User-Id`` 头。

    IAM 启用时握手已把声明值绑定到 token，并按同一优先级记下结果；直接使用它，
    不再重读 query 或头，避免读到握手未校验的值。
    """
    if isinstance(verified_user_id, str):
        return verified_user_id or None
    return declared_connection_user_id(flat_query, ws_header_source(ws))


class TrustedHeaderAuthenticator:
    """``scenario="enterprise"``。``is_enterprise`` 由调用方传入，不在模块顶层写死：
    既有用例通过 ``monkeypatch`` 替换 ``dispatch_mod.is_enterprise`` 切换版本。"""

    scenario = "enterprise"

    def __init__(self, *, is_enterprise: Callable[[], bool]) -> None:
        self._is_enterprise = is_enterprise

    async def authenticate_http(self, request: GateRequest) -> GateDecision:
        """``request.headers`` 是请求头映射，``request.remote`` 是客户端主机字符串。"""
        trusted = trust_client_identity_headers(request.remote)
        user_id = _header(request.headers, "X-User-Id") if trusted else None
        routing: dict[str, str] = {}
        agent_identity: dict[str, str] = {}
        if trusted:
            from agent_gateway.common.request_identity import (
                normalize_agent_identity,
                normalize_routing_identity,
            )

            routing = normalize_routing_identity(
                {key: _header(request.headers, name) for key, name in _TENANT_HEADERS}
            )
            if self._is_enterprise():
                # 展示身份是企业版能力：个人版入口不采信（回环或显式开启信任开关
                # 只影响路由身份，展示身份仍不下发）。
                agent_identity = normalize_agent_identity(
                    {key: _header(request.headers, name) for key, name in _AGENT_HEADERS}
                )
        return GateDecision.allow(
            IdentityContract(
                user_id=user_id,
                scope=routing,
                auth_method=AuthMethod.TRUSTED_HEADER if trusted else "",
                identity_source=IdentitySource.UPSTREAM_DECLARED if user_id else None,
                extensions={"trusted": trusted, "agent_identity": agent_identity},
            )
        )

    async def authenticate_handshake(self, request: GateRequest) -> GateDecision:
        """WS 握手：``request.headers`` 是握手头容器，``request.remote`` 是 ``(host, port)``，
        ``request.connection_user_id`` 是握手已绑定的值。"""
        verified = request.connection_user_id
        if isinstance(verified, str):
            user_id = verified or None
        else:
            user_id = declared_connection_user_id(request.query, request.headers)
        from agent_gateway.common.request_identity import (
            normalize_agent_identity_query,
            normalize_routing_identity,
        )

        routing = normalize_routing_identity(
            {"user_id": user_id} if user_id else None, request.query
        )
        display_trusted = bool(
            self._is_enterprise() and trust_client_identity_headers(request.remote)
        )
        agent_identity = normalize_agent_identity_query(request.query) if display_trusted else {}
        if isinstance(verified, str):
            source: IdentitySource | None = IdentitySource.VERIFIED
            method = AuthMethod.TOKEN
        elif user_id:
            source = IdentitySource.UPSTREAM_DECLARED
            method = AuthMethod.TRUSTED_HEADER
        else:
            source = None
            method = ""
        return GateDecision.allow(
            IdentityContract(
                user_id=user_id,
                scope=routing,
                auth_method=method,
                identity_source=source,
                extensions={
                    "agent_identity": agent_identity,
                    "display_trusted": display_trusted,
                },
            )
        )

    async def authenticate_frame(self, request: GateRequest) -> GateDecision:
        # WS 帧沿用握手已绑定的连接身份。
        return GateDecision.allow(IdentityContract(user_id=request.connection_user_id))
