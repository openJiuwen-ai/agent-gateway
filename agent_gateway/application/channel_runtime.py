# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""消息通道生命周期运行记录与注册适配器。

把「每族一套私有实例/task 字段」收敛为按 ChannelKey 的运行记录，供统一
reconcile 与挂载/停止循环消费。本模块只含数据结构与注册语义适配，不 import
任何通道实现或可选 SDK，保持装配根冷启动不加载可选依赖。

三种注册适配器显式按调用方给定的 ChannelKey 调用 ChannelManager 入口：
- 共享入站：register_channel_by_key + 默认 _on_channel_message；
- 自带入站：register_channel_with_inbound（Web/TUI）；
- 外部入站/代理：register_external_channel（ACP 等）。
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from agent_gateway.channel_manager.catalog import (
    DEFAULT_CHANNEL_MOUNT,
    ChannelDescriptor,
    ChannelMountDeclaration,
    InboundMode,
    describe,
)
from agent_gateway.routing.keys import ChannelKey


class LifecycleState(str, Enum):
    """一个通道实例的生命周期状态。"""

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    FAILED = "failed"
    STOPPING = "stopping"


@dataclass
class ChannelSpec:
    """一个目标实例（族 + 实例键）的期望描述。

    factory 惰性 import 并构造通道实例，返回 awaitable 以兼容 off-loop 导入。
    mount 默认继承通道目录的挂载声明，显式传入可覆盖单实例语义。
    on_message 供 CUSTOM 入站适配器使用；on_start/on_stop 仅用于需要自定义
    监听就绪或停机顺序的挂载项，其余实例走统一 start 任务与停止流程。
    """

    key: ChannelKey
    config: dict[str, Any]
    factory: Callable[[], Awaitable[Any]]
    mount: ChannelMountDeclaration | None = None
    on_message: Callable[..., Any] | None = None
    on_start: Callable[[ChannelRuntime], Awaitable[None]] | None = None
    on_stop: Callable[[ChannelRuntime], Awaitable[None]] | None = None

    def __post_init__(self) -> None:
        if self.mount is None:
            descriptor = describe(self.key.channel_id)
            self.mount = descriptor.mount if descriptor is not None else DEFAULT_CHANNEL_MOUNT


@dataclass
class ChannelRuntime:
    """一个实例的运行记录，替代各通道的私有字段与 task 字典。"""

    key: ChannelKey
    descriptor: ChannelDescriptor | None
    desired: dict[str, Any]
    effective: dict[str, Any] | None = None
    channel: Any | None = None
    start_task: asyncio.Task | None = None
    retry_task: asyncio.Task | None = None
    state: LifecycleState = LifecycleState.STOPPED
    last_error: str | None = None
    revision: int = 0
    on_stop: Callable[[ChannelRuntime], Awaitable[None]] | None = None
    adapter: ChannelLifecycleAdapter | None = None


def constant_factory(value: Any) -> Callable[[], Awaitable[Any]]:
    """把已构造实例包装为 ChannelSpec 所需的异步工厂。"""

    async def _factory() -> Any:
        return value

    return _factory


class ChannelLifecycleAdapter(ABC):
    """把通道实例接入 ChannelManager，屏蔽三种注册语义的差异。

    注册显式使用调用方给定的 ChannelKey（目录 instance_key 驱动的期望键），
    不再由 Manager 通过属性猜测重新推导；旧 register_channel 保留为兼容入口。
    """

    @abstractmethod
    def register(self, manager: Any, key: ChannelKey, channel: Any) -> None:
        """按本适配器语义把 channel 以显式 key 注册进 manager。"""

    def unregister(self, manager: Any, key: ChannelKey) -> None:
        """按 ChannelKey 精确注销，避免按 channel_id 误删同族新实例。"""
        manager.unregister_channel(key)


class SharedInboundAdapter(ChannelLifecycleAdapter):
    """共享入站：按显式键注册 + 默认 _on_channel_message。"""

    def register(self, manager: Any, key: ChannelKey, channel: Any) -> None:
        # 新装配不得静默覆盖仍登记的另一个实例；同一对象重复注册保持幂等。
        find = getattr(manager, "get_by_key", None)
        existing = find(key) if callable(find) else None
        if existing is not None and existing is not channel:
            raise ValueError(f"channel key {key!r} is already registered with a different instance")
        manager.register_channel_by_key(key, channel)


class CustomInboundAdapter(ChannelLifecycleAdapter):
    """自带入站：register_channel_with_inbound（Web/TUI）。"""

    def __init__(self, on_message: Callable[..., Any]) -> None:
        self._on_message = on_message

    def register(self, manager: Any, key: ChannelKey, channel: Any) -> None:
        manager.register_channel_with_inbound(channel, self._on_message, key=key)


class ProxyAdapter(ChannelLifecycleAdapter):
    """外部入站或非消息代理：register_external_channel（入站已由外部装配）。"""

    def register(self, manager: Any, key: ChannelKey, channel: Any) -> None:
        manager.register_external_channel(key, channel)


def adapter_for_inbound(
    mode: InboundMode,
    on_message: Callable[..., Any] | None = None,
) -> ChannelLifecycleAdapter | None:
    """按挂载声明选择注册适配器；NONE 表示不注册为独立消息通道。

    on_message 供 CUSTOM 模式（如 Web/TUI 自带入站）装配使用。
    """
    if mode is InboundMode.SHARED:
        return SharedInboundAdapter()
    if mode is InboundMode.CUSTOM:
        if on_message is None:
            raise ValueError("custom inbound mode requires an on_message callback")
        return CustomInboundAdapter(on_message)
    if mode is InboundMode.EXTERNAL:
        return ProxyAdapter()
    if mode is InboundMode.NONE:
        return None
    raise ValueError(f"unsupported inbound mode: {mode!r}")
