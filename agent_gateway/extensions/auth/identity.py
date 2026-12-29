# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""U1 统一身份契约：把主体、作用域、认证方式和身份来源分开记录。

- ``user_id`` 是主体标识，不天然表示已验证；可信度由 ``identity_source`` 决定。
- ``scope`` 是作用域（group_id / bot_id / gateway_id 等），以入口实际提供的维度为准。
  主体通过了认证，不能据此推导它对作用域有权限。
- ``extensions`` 原样透传既有 ``AuthResult.extensions`` 里的键（username、role、
  connection_user_id 等），不新增协议字段。

来源标签只用于审计，不参与一期新增拒绝。本模块只定义契约，不改 ``AuthContext`` /
``AuthResult`` 的字段。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping

from agent_gateway.extensions.auth.credential_authenticator import AuthResult


class IdentitySource(StrEnum):
    """身份从哪里来。"""

    VERIFIED = "verified"  # 当前认证器完成验证
    EXTENSION = "extension"
    UPSTREAM_DECLARED = "upstream-declared"  # 按既有策略接受上游传入值，Gateway 没有验过平台 JWT
    FALLBACK_DECLARED = "fallback-declared"  # 沿用声明身份的兼容路径


class AuthMethod(StrEnum):
    """实际使用的认证方式。"""

    TOKEN = "token"  # AgentOS IAM token；与既有 AuthResult.extensions["auth_method"] 的取值一致
    TRUSTED_HEADER = "trusted-header"  # 按既有信任开关接受客户端传入的身份头
    PLATFORM_SESSION = "platform-session"  # 企业版用户面：身份中心校验通过的平台会话
    DECLARED = "declared"  # 兼容声明路径，没有认证器参与


@dataclass(frozen=True, slots=True)
class IdentityContract:
    """一次门禁得出的身份。

    ``user_id`` 为 None 表示本入口没有取到身份；``identity_source`` 为 None 表示没有身份。
    """

    user_id: str | None = None
    scope: Mapping[str, str] = field(default_factory=dict)
    auth_method: str = ""
    identity_source: IdentitySource | None = None
    extensions: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # 冻结只约束字段本身；两份映射各留一份副本，调用方之后改原对象不影响契约。
        object.__setattr__(self, "scope", dict(self.scope))
        object.__setattr__(self, "extensions", dict(self.extensions))

    def __repr__(self) -> str:
        # extensions 由调用方随意放入内容，不进日志；这里只列键。
        return (
            f"IdentityContract(user_id={self.user_id!r}, "
            f"auth_method={self.auth_method!r}, "
            f"identity_source={self.identity_source!r}, "
            f"scope_keys={sorted(self.scope)!r}, "
            f"extension_keys={sorted(self.extensions)!r})"
        )

    @classmethod
    def from_auth_result(
        cls,
        result: AuthResult,
        *,
        auth_method: str,
        identity_source: IdentitySource,
        scope: Mapping[str, str] | None = None,
    ) -> IdentityContract:
        """把既有 ``AuthResult`` 的成功结果装进契约；``user_id`` 为空串时记为 None。

        失败结果不能成为身份：``success=False`` 时抛 ``ValueError``，避免一个带着错误信息的
        失败结果被调用方标成已验证的身份。
        """
        if not result.success:
            raise ValueError("from_auth_result() requires a successful AuthResult")
        return cls(
            user_id=result.user_id or None,
            scope=scope or {},
            auth_method=auth_method,
            identity_source=identity_source,
            extensions=result.extensions or {},
        )
