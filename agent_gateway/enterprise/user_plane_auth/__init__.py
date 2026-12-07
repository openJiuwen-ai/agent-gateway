# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面的认证与准入：平台会话认证、声明身份对账、实例准入。

判定规则与 user-backend 相同，接入位置见各入口模块。AgentOS 场景和个人版不使用这个包。
"""

from agent_gateway.enterprise.user_plane_auth.identity_center import (
    IdentityCenterClient,
    IdentityCenterDenied,
    IdentityCenterUnavailable,
    IdentityCenterUser,
    platform_credential,
)
from agent_gateway.enterprise.user_plane_auth.platform_session_authenticator import (
    PlatformSessionAuthenticator,
    credential_headers,
)
from agent_gateway.enterprise.user_plane_auth.settings import (
    UserPlaneSettings,
    get_user_plane_settings,
)

__all__ = [
    "IdentityCenterClient",
    "IdentityCenterDenied",
    "IdentityCenterUnavailable",
    "IdentityCenterUser",
    "PlatformSessionAuthenticator",
    "UserPlaneSettings",
    "credential_headers",
    "get_user_plane_settings",
    "platform_credential",
]
