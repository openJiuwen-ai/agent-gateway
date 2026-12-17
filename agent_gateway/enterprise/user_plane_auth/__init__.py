# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面的认证与准入：平台会话认证、声明身份对账、实例准入。

判定规则与 user-backend 相同，接入位置见各入口模块。AgentOS 场景和个人版不使用这个包：
``user_plane_enabled`` 只在企业版且 runtime 模式下为真，各入口据此决定走哪条路径。
"""

from agent_gateway.enterprise.user_plane_auth.enabled import (
    UserPlaneConfigurationError,
    bot_id_required,
    user_plane_enabled,
    validate_user_plane_configuration,
)
from agent_gateway.enterprise.user_plane_auth.grants import (
    GrantRow,
    GrantsUnavailable,
    InstanceGrantSource,
    ManagerDbGrantSource,
)
from agent_gateway.enterprise.user_plane_auth.identity_center import (
    IdentityCenterClient,
    IdentityCenterDenied,
    IdentityCenterUnavailable,
    IdentityCenterUser,
    platform_credential,
)
from agent_gateway.enterprise.user_plane_auth.instance_admission import (
    InstanceAdmissionAuthorizer,
)
from agent_gateway.enterprise.user_plane_auth.platform_session_authenticator import (
    PlatformSessionAuthenticator,
    credential_headers,
)
from agent_gateway.enterprise.user_plane_auth.reconciliation import (
    ScopeConflict,
    check_declared,
    declared_scope,
)
from agent_gateway.enterprise.user_plane_auth.settings import (
    UserPlaneSettings,
    get_user_plane_settings,
)
from agent_gateway.enterprise.user_plane_auth.user_plane_gate import (
    RecheckVerdict,
    RequestFacts,
    UserPlaneGate,
    UserPlaneUnavailable,
    UserPlaneVerdict,
    close_user_plane_gate,
    get_user_plane_gate,
    reset_user_plane_gate,
)

__all__ = [
    "GrantRow",
    "GrantsUnavailable",
    "IdentityCenterClient",
    "IdentityCenterDenied",
    "IdentityCenterUnavailable",
    "IdentityCenterUser",
    "InstanceAdmissionAuthorizer",
    "InstanceGrantSource",
    "ManagerDbGrantSource",
    "PlatformSessionAuthenticator",
    "ScopeConflict",
    "RecheckVerdict",
    "RequestFacts",
    "UserPlaneConfigurationError",
    "UserPlaneGate",
    "UserPlaneSettings",
    "UserPlaneUnavailable",
    "UserPlaneVerdict",
    "bot_id_required",
    "check_declared",
    "close_user_plane_gate",
    "credential_headers",
    "declared_scope",
    "get_user_plane_gate",
    "get_user_plane_settings",
    "platform_credential",
    "reset_user_plane_gate",
    "user_plane_enabled",
    "validate_user_plane_configuration",
]
