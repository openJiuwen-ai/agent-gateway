# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web Proxy 代理挂载项：不注册为消息通道，持有自身挂载运行记录。"""

from __future__ import annotations

from collections.abc import Callable
import logging
import ssl
from typing import Any

from agent_gateway.application.channel_runtime import ChannelRuntime, LifecycleState
from agent_gateway.channel_manager.catalog import describe
from agent_gateway.routing.keys import ChannelKey

logger = logging.getLogger("gateway")


def _held_web_resolver(resolve: Callable[..., Any]) -> Callable[..., Any]:
    """无 acquire_web_endpoint 时回退到 resolve_web_endpoint，并持有 sandbox 租约。"""

    async def _resolve_held(
        user_id: str,
        agent_type: str,
        protocol: str,
        *,
        trace_id: str | None = None,
    ) -> str | None:
        from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import (
            resolver_trace_kwargs,
        )

        return await resolve(
            user_id, agent_type, protocol,
            acquire=True,
            **resolver_trace_kwargs(resolve, trace_id or ""),
        )

    return _resolve_held


class WebProxyMount:
    """归属 WebChannel 的代理挂载项（registered=False），不套用消息通道接口。

    配置变更时释放旧 watcher/manager 并按门禁重建；进程停机时最终端口与
    会话清理仍由 WebChannel.stop() 兜底，挂载记录同步生命周期状态供观测。
    """

    def __init__(self, *, web_channel: Any, agent_server_ext: Any, deployment_profile: Any) -> None:
        self._web_channel = web_channel
        self._agent_server_ext = agent_server_ext
        self._deployment_profile = deployment_profile
        self.runtime = ChannelRuntime(
            key=ChannelKey("web_proxy", "default"),
            descriptor=describe("web_proxy"),
            desired={},
        )

    async def reconcile(self, section: Any) -> None:
        """按调用方族锁内读取的最新配置段重建代理运行时，并更新自持运行记录。"""
        self.runtime.desired = dict(section) if isinstance(section, dict) else {}
        self.runtime.state = LifecycleState.STARTING
        self.runtime.last_error = None
        try:
            started = await self._reconcile_section(section)
        except Exception as exc:
            self.runtime.state = LifecycleState.FAILED
            self.runtime.last_error = str(exc)
            raise
        self.runtime.effective = self.runtime.desired
        self.runtime.state = LifecycleState.RUNNING if started else LifecycleState.STOPPED

    async def _reconcile_section(self, section: Any) -> bool:
        from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_connect import (
            WebProxyChannelConfig,
        )
        from agent_gateway.common.config import get_config

        await self._release()
        if not isinstance(section, dict):
            logger.info("[App] channels.web_proxy missing or invalid, web proxy disabled")
            return False
        full_cfg = get_config()
        client_type = self._deployment_profile.agent_client_type
        wp_config = WebProxyChannelConfig.from_dict(section)
        if not wp_config.enabled:
            logger.info("[App] channels.web_proxy.enabled = false, web proxy disabled")
            return False
        if client_type != "agentos_router":
            logger.warning(
                "[App] channels.web_proxy.enabled=true but gateway.agent_client.type=%s "
                "(require agentos_router); web proxy will not start",
                client_type,
            )
            return False
        web_resolver = getattr(self._agent_server_ext, "resolve_web_endpoint", None)
        if not callable(web_resolver):
            logger.warning(
                "[App] channels.web_proxy.enabled=true but agent_server_ext has no "
                "resolve_web_endpoint; web proxy will not start"
            )
            return False
        await self._start(wp_config, full_cfg, web_resolver)
        return True

    def _reset_web_proxy_state(self) -> None:
        self._web_channel.web_proxy_enabled = False
        self._web_channel.web_proxy_auth_enabled = True
        self._web_channel.web_resolver = None
        self._web_channel.web_runtime_release = None
        self._web_channel.web_proxy_ssl_context = None

    async def _release(self) -> None:
        """先复位 Web Proxy 状态，再拆旧 watcher/manager，避免拆除窗口内继续接流量。"""
        self._reset_web_proxy_state()
        previous_watcher = getattr(self._web_channel, "web_registry_watcher", None)
        if previous_watcher is not None:
            await previous_watcher.stop()
            self._web_channel.web_registry_watcher = None
        # 旧 manager 不置空：最终 close_all 仍由 WebChannel.stop() 负责。
        previous_manager = getattr(self._web_channel, "web_port_manager", None)
        if previous_manager is not None:
            await previous_manager.close_all()

    async def _start(self, wp_config: Any, full_cfg: Any, web_resolver: Any) -> None:
        """绑定 resolver/release/ssl 后先启 manager，再由 registry watcher 驱动监听。"""
        from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import WebPortManager

        web_release = getattr(self._agent_server_ext, "release_web_endpoint", None)
        token_resolver = getattr(self._agent_server_ext, "acquire_web_endpoint", None)

        self._web_channel.web_proxy_enabled = wp_config.enabled
        self._web_channel.web_proxy_auth_enabled = wp_config.auth_enabled
        self._web_channel.web_proxy_config = wp_config
        self._web_channel.web_resolver = (
            token_resolver if callable(token_resolver) else _held_web_resolver(web_resolver)
        )
        self._web_channel.web_runtime_release = web_release if callable(web_release) else None
        upstream_ssl = getattr(self._agent_server_ext, "web_ssl_context", None)
        self._web_channel.web_proxy_ssl_context = (
            upstream_ssl if isinstance(upstream_ssl, ssl.SSLContext) else None
        )
        manager = WebPortManager(self._web_channel, wp_config)
        self._web_channel.web_port_manager = manager
        watcher = None
        try:
            manager.start()
            # 保持原有失败顺序：watcher/cron 依赖缺失时 manager 已启动，不得前移这两处导入。
            from agent_gateway.runtime.cron.factory import (
                load_cron_store_settings,
            )
            from agent_gateway.extensions.agentos.registry_watcher.service import (
                RegistryWatcherService,
            )

            endpoints = list(load_cron_store_settings(full_cfg).endpoints)
            watcher = RegistryWatcherService(
                etcd_endpoints=endpoints,
                on_desired=manager.reconcile,
            )
            self._web_channel.web_registry_watcher = watcher
            await watcher.start()
        except Exception:
            await self._cleanup_failed_start(manager, watcher)
            raise
        logger.info(
            "[App] 3rd-agent web proxy: listeners driven by registry_watcher "
            "(listen %s, auth=%s, etcd=%s)",
            wp_config.listen_host,
            "on" if wp_config.auth_enabled else "off",
            "on" if watcher.enabled else "off",
        )

    async def _cleanup_failed_start(self, manager: Any, watcher: Any) -> None:
        """尽力回收本次半启动的新资源并复位开关，不掩盖原始启动异常。"""
        if watcher is not None:
            try:
                await watcher.stop()
            except Exception:  # noqa: BLE001 - cleanup must not mask start failure
                logger.warning("[App] failed to stop partially started web proxy watcher", exc_info=True)
            if getattr(self._web_channel, "web_registry_watcher", None) is watcher:
                self._web_channel.web_registry_watcher = None
        try:
            await manager.close_all()
        except Exception:  # noqa: BLE001 - cleanup must not mask start failure
            logger.warning("[App] failed to close partially started web proxy manager", exc_info=True)
        self._reset_web_proxy_state()
