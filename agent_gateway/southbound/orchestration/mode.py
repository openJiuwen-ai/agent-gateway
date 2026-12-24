# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""按环境变量选出 Gateway 往 Agent 发消息用的客户端。"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any


class AgentClientModeError(RuntimeError):
    """启动时环境变量选的南向客户端不对。"""


# ``gateway.agent_client.type`` 中走 router 扩展（非 WebSocket）的类型。
# 新增 router 扩展时只改这里：Runtime 冲突校验与 SSH 渠道准入共用同一口径。
# 调用方需先自行取 ``.strip().lower()`` 归一化。
ROUTER_CLIENT_TYPES: frozenset[str] = frozenset({"agentos_router", "adx_router"})


def read_agent_client_mode(env: dict[str, str] | None = None) -> str:
    """读 GATEWAY_AGENT_CLIENT_MODE。没写就是空字符串，表示沿用现在的 WebSocket。"""
    source = os.environ if env is None else env
    return str(source.get("GATEWAY_AGENT_CLIENT_MODE") or "").strip().lower()


def is_runtime_agent_client(client: Any) -> bool:
    """显式客户端能力标记；不依赖实现类名，允许子类和装饰适配。"""
    return getattr(client, "agent_client_mode", None) == "runtime"


def validate_agent_client_configuration(
    config: dict[str, Any], *, mode: str, enterprise: bool | None = None,
) -> None:
    """在扩展加载前拒绝不成立/互相冲突的客户端选择。

    两类错误都在启动期暴露，而不是等第一个请求才失败：
    1. 个人版选了 runtime —— 个人版没有 config.*/models.* 的南向端点，
       配置面板必然不可用；
    2. runtime 与配置里的 router 客户端同时命中 —— 谁后加载谁生效。
    """
    gateway = config.get("gateway") or {}
    selected = str((gateway.get("agent_client") or {}).get("type") or "").strip().lower()
    if mode == "runtime":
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


def resolve_agent_server_client(
    extension: Any,
    *,
    mode: str,
    websocket_factory: Callable[[], Any],
) -> Any:
    """按环境变量选出往 Agent 发消息的客户端。

    没写、websocket，以及其他不是 http / runtime 的值：有扩展就用扩展，否则用 WebSocket。
    runtime：注册表里的客户端必须显式声明 agent_client_mode="runtime"，否则启动失败；
    扩展未加载、get_client() 返回空、客户端缺能力标记三种情况分别给出可定位的报错。
    http：没有单独的 HTTP 客户端，启动失败。
    """
    if mode == "http":
        raise AgentClientModeError(
            "GATEWAY_AGENT_CLIENT_MODE=http 不能启动：没有单独的 HTTP 客户端。"
            "发给 Pod 的网页请求由 runtime 客户端在内部完成，请改成 runtime 或 websocket。"
        )
    if mode == "runtime":
        if extension is None:
            raise AgentClientModeError(
                "GATEWAY_AGENT_CLIENT_MODE=runtime，但 runtime 扩展包未加载，启动失败。"
                "请确认 runtime_management_extension 已放在扩展搜索目录里。"
            )
        client = extension.get_client()
        if client is None:
            metadata = getattr(extension, "metadata", None)
            label = str(getattr(metadata, "id", None) or type(extension).__name__)
            raise AgentClientModeError(
                "GATEWAY_AGENT_CLIENT_MODE=runtime，runtime 扩展包已加载但没有返回客户端，启动失败。"
                f"扩展：{label}；请检查该扩展的 get_client() 实现。"
            )
        if not is_runtime_agent_client(client):
            raise AgentClientModeError(
                "GATEWAY_AGENT_CLIENT_MODE=runtime，但已加载的客户端没有声明 "
                f'agent_client_mode="runtime"，启动失败。客户端：{type(client).__name__}'
                f"（{type(client).__module__}）。这通常说明 gateway 与扩展版本不匹配："
                "请升级 runtime_management_extension，或确认该扩展就是 runtime 客户端。"
            )
        return client
    if extension is not None:
        return extension.get_client()
    return websocket_factory()
