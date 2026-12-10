# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""TUI 声明身份的认证器：把接入 ``UnifiedGate`` 前的取值规则原样表达出来。

第一步只做零行为变化：不引入信任开关、不改变 header/query 优先级与字符集校验，
也不处理企业用户面。TUI 没有 HTTP 入口，``authenticate_http`` 显式报错以避免被误用。

门禁结论同时给出主体与作用域；接入方以结论为准，只有连接钩子改写了连接身份时
才用最终主体重新计算作用域。
"""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from agent_gateway.common.request_identity import normalize_routing_identity
from agent_gateway.common.security.ws_origin import get_header_value
from agent_gateway.extensions.auth.gate import GateDecision, GateRequest
from agent_gateway.extensions.auth.identity import AuthMethod, IdentityContract, IdentitySource

#: 声明 user_id 的字符集门禁；``protocol_runtime`` 的 ACP 路径复用同一份，不另立常量。
SAFE_USER_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_ROUTING_FIELDS = ("group_id", "bot_id", "gateway_id")


def _valid_user_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text and SAFE_USER_ID_RE.match(text) else None


def declared_tui_user_id(
    headers: Any,
    query: Mapping[str, str] | None = None,
) -> str | None:
    """``X-User-Id`` 头优先于 query ``user_id``；非法值回退到下一来源。"""
    header = _valid_user_id(get_header_value(headers, "X-User-Id"))
    if header is not None:
        return header
    candidate = (query or {}).get("user_id")
    return _valid_user_id(candidate)


def tui_routing_scope(
    headers: Any,
    query: Mapping[str, str],
    user_id: str | None,
) -> dict[str, str]:
    """连接作用域：主体 + group/bot/gateway，头优先于 query，不读信任开关。

    门禁结论已按握手事实给出作用域；只有连接钩子改写了连接身份时，调用方才用
    最终主体重新计算，保持接入前「钩子之后取最终身份」的口径。
    """
    return normalize_routing_identity(
        {"user_id": user_id or None},
        {
            field: get_header_value(headers, "X-" + field.replace("_", "-").title())
            for field in _ROUTING_FIELDS
        },
        {field: str(query.get(field) or "") for field in _ROUTING_FIELDS},
    )


class TuiDeclaredAuthenticator:
    """``scenario="tui-declared"``。TUI 只有 WS 握手与帧两个入口。"""

    scenario = "tui-declared"

    async def authenticate_handshake(self, request: GateRequest) -> GateDecision:
        verified = request.connection_user_id
        if isinstance(verified, str):
            # IAM 握手已验证的身份优先；空串同样视为“已绑定但为空”，
            # 不再回退到头/query，保持接入前的空串语义。
            user_id: str | None = verified
            source: IdentitySource | None = IdentitySource.VERIFIED
            method: str = AuthMethod.TOKEN
        else:
            user_id = declared_tui_user_id(request.headers, request.query)
            source = IdentitySource.UPSTREAM_DECLARED if user_id else None
            method = AuthMethod.DECLARED if user_id else ""
        return GateDecision.allow(
            IdentityContract(
                user_id=user_id,
                scope=tui_routing_scope(request.headers, request.query, user_id),
                auth_method=method,
                identity_source=source,
            )
        )

    async def authenticate_frame(self, request: GateRequest) -> GateDecision:
        # 帧沿用握手已绑定的连接身份；第一步不对帧做额外判定。
        return GateDecision.allow(IdentityContract(user_id=request.connection_user_id))

    async def authenticate_http(self, request: GateRequest) -> GateDecision:
        raise NotImplementedError("TUI has no HTTP entry; authenticate_http must not be called")


__all__ = [
    "SAFE_USER_ID_RE",
    "TuiDeclaredAuthenticator",
    "declared_tui_user_id",
    "tui_routing_scope",
]
