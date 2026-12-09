# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面的平台会话认证器：用身份中心校验凭据，得出已验证的用户和组织列表。

实现一期的 ``GateAuthenticator``。判定规则与 user-backend 的 ``current_user`` 相同：

- 凭据先取 ``Authorization`` 请求头，没有时取 cookie ``openjiuwen_user_access_token``；
  两处都没有时拒绝。
- 身份中心返回 401 或 403 时拒绝，结论的 ``extensions["status"]`` 记下原状态码，
  由接入处按同样的状态码返回。
- 用户不属于任何组织时，组织列表里只有占位组织 ``__none__``（``membership_groups``）：
  user-backend 把这类用户的 Agent 归在它下面，组织归属核对据此接受 ``group_id=__none__``。
- 身份中心不可用时抛出 ``IdentityCenterUnavailable``。门禁的结论只有放行和拒绝两种，
  依赖故障不能用拒绝来表达，否则会被当成“会话无效”。
"""

from __future__ import annotations

from typing import Any

from agent_gateway.enterprise.user_plane_auth.identity_center import (
    IdentityCenterClient,
    IdentityCenterDenied,
    membership_groups,
    platform_credential,
)
from agent_gateway.extensions.auth.gate import GateDecision, GateRequest
from agent_gateway.extensions.auth.identity import AuthMethod, IdentityContract, IdentitySource

# 没有凭据时的错误码；与 HTTP 入口既有的 401 错误码一致。
NOT_AUTHENTICATED = "UNAUTHORIZED"
# 身份中心拒绝会话时的错误码。
SESSION_DENIED = "USER_SESSION_DENIED"
# 身份中心返回的状态码在结论里的键名，与设计文档约定的 extensions["status"] 一致。
STATUS_KEY = "status"
# 组织列表在身份的 extensions 里的键名。
GROUPS_KEY = "groups"


class PlatformSessionAuthenticator:
    """``scenario="enterprise-user-plane"``。HTTP 请求、WS 握手和 WS 上行复核共用。"""

    scenario = "enterprise-user-plane"

    def __init__(self, client: IdentityCenterClient) -> None:
        self._client = client

    async def authenticate_handshake(self, request: GateRequest) -> GateDecision:
        return await self.authenticate_http(request)

    async def authenticate_frame(self, request: GateRequest) -> GateDecision:
        # WS 帧看不到握手时的请求头，凭据由调用方按同样的形状放进 request.headers。
        return await self.authenticate_http(request)

    async def authenticate_http(self, request: GateRequest) -> GateDecision:
        """``request.headers`` 是原始请求头容器，凭据从中提取。"""
        authorization = platform_credential(request.headers)
        if not authorization:
            return GateDecision.deny("not authenticated", NOT_AUTHENTICATED)
        return await self.authenticate_credential(authorization)

    async def authenticate_credential(self, authorization: str) -> GateDecision:
        """校验一份已经提取好的凭据；WS 上行复核直接调用这一方法。

        身份中心不可用时抛出的 ``IdentityCenterUnavailable`` 原样向上抛，由接入处处理。
        """
        try:
            user = await self._client.user_session(authorization)
        except IdentityCenterDenied as exc:
            return GateDecision.deny("user session denied", SESSION_DENIED, {STATUS_KEY: exc.status})
        return GateDecision.allow(_identity(user))

    async def aclose(self) -> None:
        """关闭身份中心客户端的连接池。"""
        await self._client.aclose()


def _identity(user: Any) -> IdentityContract:
    return IdentityContract(
        user_id=user.user_id,
        auth_method=AuthMethod.PLATFORM_SESSION,
        identity_source=IdentitySource.VERIFIED,
        extensions={GROUPS_KEY: membership_groups(user.groups)},
    )


def credential_headers(authorization: str) -> dict[str, str]:
    """把一份凭据包装成认证器能够读取的请求头形状。"""
    return {"authorization": authorization}


__all__ = [
    "GROUPS_KEY",
    "NOT_AUTHENTICATED",
    "SESSION_DENIED",
    "STATUS_KEY",
    "PlatformSessionAuthenticator",
    "credential_headers",
]
