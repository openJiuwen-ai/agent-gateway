# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""按挂载声明驱动初始通道的阶段化装配与卸载，不改变既有启停顺序。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from agent_gateway.application.channel_runtime import ChannelRuntime, ChannelSpec
from agent_gateway.application.connection import _stop_web_runtime
from agent_gateway.channel_manager.catalog import (
    InboundMode,
    ListenOwnership,
    MountPrecondition,
    StartupStage,
    iter_descriptors,
)
from agent_gateway.routing.keys import ChannelKey


async def _leave_shared_listener(rt: ChannelRuntime) -> None:
    """共享协议运行时的入站注册由协议停机阶段回收，实例卸载不重复 stop。"""


class ChannelMountPlan:
    """按 StartupStage 与 preconditions 驱动 Web / TUI / ACP 挂载项。"""

    def __init__(
        self,
        *,
        owner: Any,
        services: Any,
        log_stage: Callable[[str], None],
    ) -> None:
        self._owner = owner
        self._services = services
        self._log_stage = log_stage
        self._gates: dict[MountPrecondition, asyncio.Event] = {
            p: asyncio.Event() for p in MountPrecondition
        }
        self._web_key: ChannelKey | None = None

    async def mount_web_core(self, web_channel: Any) -> asyncio.Task:
        """装配 Web 挂载项并执行监听就绪与派发启动门禁，返回 Web 服务任务。"""
        base_spec: ChannelSpec = web_channel.mount_spec
        spec = replace(base_spec, on_start=self._start_web_listener, on_stop=self._stop_web_listener)
        rt = await self._owner.mount_runtime(spec)
        if rt is None:
            raise RuntimeError("web channel mount was skipped")
        self._web_key = spec.key
        self._gates[MountPrecondition.WEB_REGISTERED].set()
        return rt.start_task

    async def stop_web(self) -> None:
        """按 Web 运行记录停止监听并注销显式键。"""
        if self._web_key is not None:
            key, self._web_key = self._web_key, None
            await self._owner.unmount_runtime(key)

    async def mount_protocol_channels(self, assembly: Any) -> None:
        """按目录顺序装配 AFTER_WEB_READY 阶段挂载项，再安装路由并回收部分失败。"""
        mounted: list[ChannelKey] = []

        async def _unmount_mounted() -> None:
            for key in reversed(mounted):
                await self._owner.unmount_runtime(key)

        # 先绑定闭包再执行挂载：任意中途失败都能由 assembly.stop() 回收已挂载实例。
        assembly.unmount_instances = _unmount_mounted
        specs_by_family = {spec.key.channel_id: spec for spec in assembly.specs}
        for descriptor in iter_descriptors():
            if descriptor.mount.startup_stage is not StartupStage.AFTER_WEB_READY:
                continue
            base_spec = specs_by_family.get(descriptor.family)
            if base_spec is None:
                continue
            await self._ensure_preconditions(descriptor.mount.preconditions)
            spec = self._with_listener_stop_policy(base_spec)
            rt = await self._owner.mount_runtime(spec)
            if rt is not None:
                mounted.append(spec.key)
            if descriptor.family == "tui":
                self._gates[MountPrecondition.TUI_REGISTERED].set()
        install_routes = getattr(assembly, "install_routes", None)
        if install_routes is not None:
            install_routes()
        self._log_stage("gateway_routes_registered")

    def _with_listener_stop_policy(self, spec: ChannelSpec) -> ChannelSpec:
        # 外部入站共享协议运行时（如 ACP）：只注销精确键，不停止共享运行时。
        if (
            spec.mount.inbound_mode is InboundMode.EXTERNAL
            and spec.mount.listen_ownership is ListenOwnership.PROTOCOL_RUNTIME
        ):
            return replace(spec, on_stop=_leave_shared_listener)
        return spec

    async def _ensure_preconditions(self, preconditions: tuple[MountPrecondition, ...]) -> None:
        for precondition in preconditions:
            gate = self._gates[precondition]
            if gate.is_set():
                continue
            if precondition is MountPrecondition.CLIENT_SUBSCRIBED:
                # Web/TUI 已注册后再订阅连接钩子，否则 get_channel 拿不到实例。
                subscribe = getattr(self._services.client, "set_channel_manager", None)
                if callable(subscribe):
                    subscribe(self._services.channel_manager)
                gate.set()
                continue
            raise RuntimeError(f"channel mount precondition not met: {precondition.value}")

    async def _start_web_listener(self, rt: ChannelRuntime) -> None:
        from agent_gateway.application.single import start_web_core

        rt.start_task = await start_web_core(rt.channel, self._services, self._log_stage)

    @staticmethod
    async def _stop_web_listener(rt: ChannelRuntime) -> None:
        if rt.start_task is None:
            return
        await _stop_web_runtime(rt.channel, rt.start_task)
