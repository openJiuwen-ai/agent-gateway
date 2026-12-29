# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""读取南向客户端模式，校验配置和扩展注册。"""

from __future__ import annotations

import os
from collections.abc import Callable
from enum import Enum, auto
from typing import Any


class AgentClientModeError(RuntimeError):
    """启动时环境变量选的南向客户端不对。"""


class RequestedMode(Enum):
    """环境变量对客户端选择的要求，与扩展 ID 和客户端自身的能力声明分开。"""

    PREFER_EXTENSION = auto()
    REQUIRE_RUNTIME = auto()
    UNSUPPORTED_HTTP = auto()

    @classmethod
    def parse(cls, mode: str) -> RequestedMode:
        """解释已归一化的模式。空值、websocket 和未知值都保留扩展优先的行为。"""
        match mode:
            case "runtime":
                return cls.REQUIRE_RUNTIME
            case "http":
                return cls.UNSUPPORTED_HTTP
            case _:
                return cls.PREFER_EXTENSION


# ``gateway.agent_client.type`` 中走 router 扩展（非 WebSocket）的类型。
# 新增 router 扩展时只改这里：Runtime 冲突校验与 SSH 渠道准入共用同一口径。
# 调用方需先自行取 ``.strip().lower()`` 归一化。
ROUTER_CLIENT_TYPES: frozenset[str] = frozenset({"agentos_router", "adx_router"})


def read_agent_client_mode(env: dict[str, str] | None = None) -> str:
    """读取并归一化 GATEWAY_AGENT_CLIENT_MODE，保留未知值，未设置时返回空字符串。"""
    source = os.environ if env is None else env
    return str(source.get("GATEWAY_AGENT_CLIENT_MODE") or "").strip().lower()


def read_requested_mode(env: dict[str, str] | None = None) -> RequestedMode:
    """供没有部署画像的入口按当前环境判断启动要求。"""
    return RequestedMode.parse(read_agent_client_mode(env))


def is_runtime_agent_client(client: Any) -> bool:
    """显式客户端能力标记；不依赖实现类名，允许子类和装饰适配。"""
    return getattr(client, "agent_client_mode", None) == "runtime"


def validate_agent_client_configuration(
    config: dict[str, Any], *, mode: RequestedMode | str, enterprise: bool | None = None,
) -> None:
    """在扩展加载前拒绝不成立/互相冲突的客户端选择。

    两类错误都在启动期暴露，而不是等第一个请求才失败：
    1. 个人版选了 runtime —— 个人版没有 config.*/models.* 的南向端点，
       配置面板必然不可用；
    2. runtime 与配置里的 router 客户端同时命中 —— 谁后加载谁生效。
    """
    gateway = config.get("gateway") or {}
    selected = str((gateway.get("agent_client") or {}).get("type") or "").strip().lower()
    if isinstance(mode, str):
        mode = RequestedMode.parse(mode)
    if mode is RequestedMode.REQUIRE_RUNTIME:
        if selected in ROUTER_CLIENT_TYPES:
            raise AgentClientModeError(
                f"GATEWAY_AGENT_CLIENT_MODE=runtime conflicts with gateway.agent_client.type={selected}"
            )
        if enterprise is None:
            from agent_gateway.enterprise.edition import is_enterprise

            enterprise = is_enterprise()
        if not enterprise:
            raise AgentClientModeError(
                "GATEWAY_AGENT_CLIENT_MODE=runtime 仅支持企业版，启动失败。"
                "个人版没有 config.*/models.* 的南向端点，配置面板会不可用；"
                "请改用默认 websocket 模式（不设置该环境变量）。"
            )


def _validate_agent_client_declaration(
    extension: Any,
    *,
    selected_type: str,
    required_type: str | tuple[str, ...] | None,
    get_client: Callable[[], Any],
) -> None:
    registered = extension.metadata.id if extension is not None else "none"
    if required_type is None and registered == "openjiuwen_runtime_management":
        # The registry installs this override only for an explicit runtime mode.
        if get_client() is not None:
            return
    requirements = (required_type,) if isinstance(required_type, str) else required_type
    if requirements is None and selected_type == "websocket":
        return
    expected = requirements or (selected_type,)
    if (
        extension is None
        or selected_type not in expected
        or registered != selected_type
        or get_client() is None
    ):
        raise RuntimeError(
            f"Configured AgentServerClient {' or '.join(expected)} is not registered (selected: {selected_type}, "
            f"registered: {registered}). Check gateway.agent_client.type and extension loading logs."
        )


def _validate_agent_client_registration(
    config: dict[str, Any] | None,
    extension: Any,
    *,
    required_type: str | tuple[str, ...] | None = None,
) -> None:
    gateway = (config or {}).get("gateway") or {}
    selected = str((gateway.get("agent_client") or {}).get("type") or "websocket").strip().lower()
    _validate_agent_client_declaration(
        extension,
        selected_type=selected,
        required_type=required_type,
        get_client=lambda: extension.get_client() if extension is not None else None,
    )


def __getattr__(name: str) -> Any:
    """兼容旧的选择函数导入，读取模式时无需加载客户端装配依赖。"""
    if name == "resolve_agent_server_client":
        from agent_gateway.southbound.orchestration.assembly import resolve_agent_server_client

        return resolve_agent_server_client
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
