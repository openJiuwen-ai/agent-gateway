# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""用户面认证的启用判定和启动校验。

企业版用户面的 Gateway 以 runtime 模式运行，启动校验保证 runtime 模式不与 AgentOS
路由器类型共存。因此“企业版且 runtime 模式”就是用户面场景：HTTP、WS 握手和 WS 上行
消息这三个入口在这一条件下改用平台会话认证；其余部署完全不受影响。

本模块被渠道层的公共代码引用，只在函数内部导入其他模块，避免个人版的导入链
带上企业版的依赖。
"""

from __future__ import annotations

RUNTIME_MODE = "runtime"

# 握手时可以不带 bot_id 的唯一路径。
_WS_PATH_WITHOUT_BOT = "/ws/git"
# AG-UI 在线程占用前必须确定完整的组织、Agent 和用户作用域。
AG_UI_RUN_PATH = "/api/ag-ui/run"
_BOT_ID_HTTP_PATHS = frozenset({"api/v1/sessions", AG_UI_RUN_PATH.lstrip("/")})
_BOT_ID_HTTP_PREFIXES = ("api/v1/chat/", "api/v1/sessions/")
# 不读取用户身份的方法，与 /api/v1/health 一样不经过门禁；就绪探针可以不带会话凭据。
_OPEN_METHODS = frozenset({"connection.status"})


class UserPlaneConfigurationError(RuntimeError):
    """启用了用户面认证，但身份中心或 Manager 库的配置不完整。"""


def user_plane_enabled() -> bool:
    """用户面请求是否由 Gateway 认证和准入。"""
    from agent_gateway.southbound.orchestration.mode import read_agent_client_mode
    from agent_gateway.enterprise.edition import is_enterprise

    return is_enterprise() and read_agent_client_mode() == RUNTIME_MODE


def bot_id_required(path: str, *, websocket: bool = False) -> bool:
    """入口阶段是否必须带 ``bot_id``。规则与 user-backend 相同。"""
    if websocket:
        return str(path or "") != _WS_PATH_WITHOUT_BOT
    normalized = str(path or "").lstrip("/")
    return normalized in _BOT_ID_HTTP_PATHS or normalized.startswith(_BOT_ID_HTTP_PREFIXES)


def full_agent_scope_required(path: str) -> bool:
    """AG-UI 的线程按组织和 Agent 隔离；无组织用户也须显式选择占位组织。"""
    return str(path or "").lstrip("/") == AG_UI_RUN_PATH.lstrip("/")


def user_plane_gates_method(method: str) -> bool:
    """某个 RPC 方法是否经过用户面门禁。"""
    return str(method or "") not in _OPEN_METHODS


def validate_user_plane_configuration(settings=None) -> None:
    """启用用户面认证而配置不完整时抛错，不让进程带着不完整的配置启动。"""
    if not user_plane_enabled():
        return
    if settings is None:
        from agent_gateway.enterprise.user_plane_auth.settings import get_user_plane_settings

        settings = get_user_plane_settings()
    missing = settings.missing_configuration()
    if missing:
        raise UserPlaneConfigurationError(
            "企业版用户面认证缺少配置: " + ", ".join(missing)
        )


__all__ = [
    "AG_UI_RUN_PATH",
    "RUNTIME_MODE",
    "UserPlaneConfigurationError",
    "bot_id_required",
    "full_agent_scope_required",
    "user_plane_enabled",
    "user_plane_gates_method",
    "validate_user_plane_configuration",
]
