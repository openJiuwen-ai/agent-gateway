# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Construct the existing single-process service graph without public listeners."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import inspect
import logging
import os
import time
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from agent_gateway.auth.credential_access import CredentialAccess, CredentialUpdate, CredentialUpdateSink
    from agent_gateway.auth.service import AuthService
    from agent_gateway.extensions.agentos.auth_revocation import RevocationRuntime
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    from agent_gateway.startup.startup_context import StartupContext

from agent_gateway.application._shutdown import run_shutdown
from agent_gateway.application.configuration import _load_gateway_runtime_config
from agent_gateway.common.log_sanitize import mask_sensitive
from agent_gateway.config.websocket import configure_websocket_limits
from agent_gateway.telemetry import configure_gateway_telemetry

logger = logging.getLogger("gateway")

_ASSEMBLY_ROLLBACK_ORDER = (
    "background.cleanup",
    "background.hold",
    "revocation",
    "cron_startup",
    "cron",
    "health",
    "forwarding",
    "extensions",
    "registry.close",
    "registry.reset",
    "client",
    "storage",
    "redis",
)


async def _rollback_service_assembly(
    cleanups: dict[str, Callable[[], Any]],
) -> None:
    """Release every resource acquired before a failed service assembly."""
    task = asyncio.current_task()
    cancellation = None
    for name in _ASSEMBLY_ROLLBACK_ORDER:
        cleanup = cleanups.get(name)
        if cleanup is None:
            continue
        cancelling = task.cancelling() if task is not None else 0
        try:
            result = cleanup()
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError as exc:
            # Only a new cancellation of the assembly itself should escape rollback.
            if task is not None and task.cancelling() > cancelling:
                cancellation = cancellation or exc
            else:
                logger.exception("[App] service assembly rollback cancelled: %s", name)
        except Exception:  # noqa: BLE001 - preserve the startup failure
            logger.exception("[App] service assembly rollback failed: %s", name)
        # A cleanup can absorb the caller's cancellation or translate it into another error.
        if cancellation is None and task is not None and task.cancelling() > cancelling:
            cancellation = asyncio.CancelledError()
    if cancellation is not None:
        raise cancellation


class MessageHandlerCredentialUpdateSink:
    """Publish through the exact handler owned by this service graph."""

    def __init__(self, message_handler: Any) -> None:
        self._message_handler = message_handler

    async def publish(self, update: CredentialUpdate) -> bool:
        return await self._message_handler.push_login_credential_update(update.to_params())


@dataclass
class GatewayServices:
    """References to one service graph, not a registry or a second implementation."""

    client: Any
    third_agent: Any
    agent_server_ext: Any
    extension_registry: Any
    extension_manager: Any
    storage_ctx: Any
    message_handler: Any
    im_inbound: Any
    im_outbound: Any
    cron_scheduler: Any
    cron_controller: Any
    heartbeat_controller: Any
    heartbeat_service: Any
    config_updater: Any
    channel_manager: Any
    _hold_release_task: Any
    _cleanup_task: Any
    cron_startup: Any
    auth_service_provider: Callable[[], AuthService] | None = None
    credential_access: CredentialAccess | None = None
    credential_update_sink: CredentialUpdateSink | None = None
    _callback_task: asyncio.Task | None = None
    deployment_profile: DeploymentProfile | None = None
    #: The account-revocation subscription and its executors; ``None`` where
    #: accounts are not deleted through etcd, or in the enterprise edition.
    revocation: RevocationRuntime | None = None
    _stop_redis: Callable[[], Awaitable[None]] | None = None

    def start_preparation(self) -> None:
        self.cron_startup.start()
        if self._callback_task is None and self.extension_registry.has_deferred_callbacks:
            async def prepare():
                try:
                    await asyncio.sleep(1)
                    await self.extension_registry.prepare_callback_framework()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("[App] callback preparation failed", exc_info=True)
            self._callback_task = asyncio.create_task(prepare(), name="gateway-callback-preparation")

    async def stop(self) -> None:
        await run_shutdown((
            ("revocation", self._stop_revocation),
            ("cron preparation", lambda: self.cron_startup.stop()),
            ("callback preparation", lambda: _stop_background_task(self._callback_task)),
            ("cron", lambda: self.cron_scheduler.stop()),
            ("dispatch", lambda: self.channel_manager.stop_dispatch()),
            ("health", lambda: self.heartbeat_service.stop()),
            ("forwarding", lambda: self.message_handler.stop_forwarding()),
            ("extensions", lambda: self.extension_manager.shutdown_all_extensions()),
            ("registry close", lambda: self.extension_registry.aclose()),
            ("user plane gate", self._close_user_plane_gate),
            ("registry reset", self._reset_registry),
            ("client", lambda: self.client.disconnect()),
            ("storage", self._teardown_storage),
            ("abandoned holds", lambda: _stop_background_task(self._hold_release_task, report_failure=True)),
            ("background cleanup", lambda: _stop_background_task(self._cleanup_task)),
            ("redis", self._close_redis),
        ))

    async def _stop_revocation(self) -> None:
        # 先停订阅：之后不会再登记新的清理；手头的清理在吊销自己的收尾里等待，有上限。
        # 订阅要在定时任务和 AgentServer 客户端之前停，清理会用到它们。
        if self.revocation is not None:
            try:
                await self.revocation.stop()
            except Exception:
                logger.exception("[App] revocation stop failed")

    async def _close_user_plane_gate(self) -> None:
        # 用户面门禁持有身份中心的连接池和 Manager 库的连接；关闭失败不影响其余的停止步骤。
        if self.deployment_profile is not None:
            user_plane_on = self.deployment_profile.user_plane_enabled
        else:
            from agent_gateway.enterprise.user_plane_auth.enabled import user_plane_enabled

            user_plane_on = user_plane_enabled()
        if user_plane_on:
            from agent_gateway.enterprise.user_plane_auth.user_plane_gate import close_user_plane_gate

            try:
                await close_user_plane_gate()
            except Exception:  # noqa: BLE001
                logger.exception("[App] user plane gate close failed")

    def _reset_registry(self) -> None:
        from agent_gateway.extensions.registry import ExtensionRegistry

        if ExtensionRegistry._instance is self.extension_registry:
            ExtensionRegistry.reset_instance()

    async def _teardown_storage(self) -> None:
        if self.storage_ctx is not None:
            try:
                from agent_gateway.storage_assembly.setup import (
                    teardown_gateway_storage_repositories,
                )

                await teardown_gateway_storage_repositories(self.storage_ctx)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[App] gateway storage teardown failed: %s", exc)

    async def _close_redis(self) -> None:
        if self._stop_redis is not None:
            try:
                await self._stop_redis()
            except Exception:
                logger.exception("[App] Redis shutdown failed")


async def _stop_background_task(task: asyncio.Task | None, *, report_failure: bool = False) -> None:
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        if not task.cancelled():
            raise
    except Exception:
        if report_failure:
            logger.exception("[App] abandoned hold release task failed")


async def assemble_services(
    profile: DeploymentProfile,
    ctx: StartupContext,
) -> GatewayServices:
    cleanups: dict[str, Callable[[], Any]] = {}
    try:
        return await _assemble_services(profile, ctx, cleanups)
    except BaseException:
        await _rollback_service_assembly(cleanups)
        raise


async def _assemble_services(
    profile: DeploymentProfile,
    ctx: StartupContext,
    cleanups: dict[str, Callable[[], Any]],
) -> GatewayServices:
    from agent_gateway.channel_manager.channel_manager import ChannelManager
    from agent_gateway.cleanup import start_background_cleanup
    from agent_gateway.common.config import get_config
    from agent_gateway.common.config_panel.config_set_handlers import CONFIG_SET_ENV_MAP
    from agent_gateway.cron import CronController, CronSchedulerService, create_gateway_cron_store
    from agent_gateway.extensions.manager import ExtensionManager
    from agent_gateway.extensions.registry import ExtensionRegistry
    from agent_gateway.health_check import GatewayHealthCheckService, HealthCheckConfig
    from agent_gateway.heartbeat import HeartbeatControllerProxy
    from agent_gateway.message_handler.message_handler import MessageHandler
    from agent_gateway.southbound.orchestration.assembly import assemble_client, start_client

    from agent_gateway.common.security.link_tls import ClientTLS

    agent_server_url = ctx.agent_server_url
    log_stage = ctx.log_stage
    startup_t0 = ctx.startup_t0
    connect_with_retry = ctx.connect_with_retry
    required_client_type = ctx.required_client_type
    restart_agentserver = ctx.restart_agentserver
    from agent_gateway.common.protocol_methods import register_edition_req_methods

    register_edition_req_methods(enterprise=profile.is_enterprise)
    from agent_gateway.startup.deployment_profile import (
        finalize_deployment_profile,
        log_deployment_profile_drift,
    )

    from agent_gateway.application.preparation import callback_framework, preload_callback_modules
    extension_registry = ExtensionRegistry.create_instance(
        callback_framework=None,
        callback_framework_factory=callback_framework,
        callback_module_preloader=preload_callback_modules,
        config={},
        logger=logger,
    )
    cleanups["registry.reset"] = ExtensionRegistry.reset_instance
    close_registry = getattr(extension_registry, "aclose", None)
    if callable(close_registry):
        cleanups["registry.close"] = close_registry
    extension_manager = ExtensionManager(registry=extension_registry)
    cleanups["extensions"] = extension_manager.shutdown_all_extensions
    log_stage("extension_manager_created")
    await extension_manager.load_all_extensions()
    logger.info(
        "[App] extensions loaded: %d (elapsed %.2fs)",
        len(extension_manager.list_extensions()),
        time.monotonic() - startup_t0,
    )
    log_stage("extensions_loaded")

    # 企业版在 MessageHandler / config_poll 之前装配存储屏蔽层并注入各配置模块。
    # 个人版不进入该路径，配置读写保持原来的文件直读。
    storage_ctx = None

    if profile.is_enterprise:
        from agent_gateway.extensions.redis import (
            get_gateway_redis_client_if_open,
            init_gateway_redis_from_config,
            shutdown_gateway_redis,
        )
        from agent_gateway.storage_assembly.setup import (
            start_gateway_storage,
            teardown_gateway_storage_repositories,
        )

        try:
            full_cfg = get_config()
            await init_gateway_redis_from_config(dict(full_cfg or {}))
            redis_client = get_gateway_redis_client_if_open()
            if redis_client is not None:
                async def stop_redis() -> None:
                    # A late stop must not shut down a replacement instance.
                    if get_gateway_redis_client_if_open() is redis_client:
                        await shutdown_gateway_redis()

                cleanups["redis"] = stop_redis
            storage_ctx = await start_gateway_storage(full_cfg)
            cleanups["storage"] = lambda: teardown_gateway_storage_repositories(storage_ctx)
        except Exception:
            logger.exception(
                "[App] enterprise Gateway storage wiring failed; aborting startup"
            )
            raise
        log_stage("storage_repositories_wired")

    max_retries = int(os.getenv("AGENT_CONNECT_RETRY", "20"))
    retry_interval = float(os.getenv("AGENT_CONNECT_RETRY_INTERVAL", "3"))

    # 从扩展注册表获取 AgentServerClient（WebSocket 或其他扩展实现）
    agent_server_ext = extension_registry.get_agent_server_client_extension()
    agent_server_tls = ClientTLS.from_env("agent_server")
    if agent_server_ext is None:
        agent_server_ssl_context = agent_server_tls.ssl_context(agent_server_url)
    else:
        agent_server_ssl_context = None
        if agent_server_tls.configured:
            logger.warning(
                "AGENT_GATEWAY_AGENT_SERVER_TLS_* is ignored: %s owns the AgentServer client",
                type(agent_server_ext).__name__,
            )
    full_cfg = get_config()
    configure_websocket_limits(full_cfg or {})
    profile = finalize_deployment_profile(
        profile,
        extension=agent_server_ext,
        required_client_type=required_client_type,
    )
    configure_gateway_telemetry(
        full_cfg or {},
        user_id_formatter=lambda value: mask_sensitive(f"user_id={value}").removeprefix("user_id="),
    )
    client = assemble_client(
        agent_server_ext, profile=profile, uri=agent_server_url,
        ssl_context=agent_server_ssl_context,
        restart_agentserver=restart_agentserver,
    )
    cleanups["client"] = client.disconnect
    log_deployment_profile_drift(profile, client)
    if agent_server_ext is not None:
        logger.info("[App] using extension AgentServerClient: %s", agent_server_ext.metadata.name)

    from agent_gateway.routing.third_agent import get_unsupported_third_agent

    third_agent_ext = extension_registry.get_third_agent_extension()
    if third_agent_ext is not None:
        logger.info("[App] using extension ThirdAgent: %s", third_agent_ext.metadata.name)
        third_agent = third_agent_ext.get_third_agent()
    else:
        third_agent = get_unsupported_third_agent()

    from agent_gateway.application.preparation import preload_web_modules

    connection_task = asyncio.create_task(
        start_client(
            client, agent_server_url, connect_with_retry=connect_with_retry,
            max_retries=max_retries, interval=retry_interval,
            requires_initial_connection=profile.requires_initial_connection,
        ),
        name="gateway-front-connect",
    )
    web_import_task = asyncio.create_task(asyncio.to_thread(preload_web_modules), name="gateway-web-import")
    try:
        await asyncio.gather(connection_task, asyncio.shield(web_import_task))
    except BaseException:
        connection_task.cancel()
        await asyncio.gather(connection_task, web_import_task, return_exceptions=True)
        raise
    log_stage("agent_server_connected")

    from agent_gateway.auth.local_credential_access import LocalCredentialAccess
    from agent_gateway.auth.service import get_auth_service
    from agent_gateway.auth.session_login_bindings import LocalSessionLoginBindings

    auth_service_provider = get_auth_service
    credential_access = LocalCredentialAccess(auth_service_provider)
    session_login_bindings = LocalSessionLoginBindings(auth_service_provider)
    message_handler = MessageHandler(
        client,
        session_login_bindings=session_login_bindings,
    )
    cleanups["forwarding"] = message_handler.stop_forwarding
    message_handler.set_credential_access(credential_access)
    credential_update_sink = MessageHandlerCredentialUpdateSink(message_handler)
    await message_handler.start_forwarding()

    # IM Pipeline 初始化（数字分身）
    from agent_gateway.im_pipeline.inbound import IMInboundPipeline
    from agent_gateway.im_pipeline.outbound import IMOutboundPipeline
    im_inbound = IMInboundPipeline()
    im_outbound = IMOutboundPipeline()
    message_handler.set_inbound_pipeline(im_inbound)
    message_handler.set_outbound_pipeline(im_outbound)

    cron_store = await create_gateway_cron_store()
    cron_scheduler = CronSchedulerService(
        store=cron_store,
        agent_client=client,
        message_handler=message_handler,
    )
    cleanups["cron"] = cron_scheduler.stop
    cron_scheduler.set_credential_access(credential_access)
    cron_controller = CronController.get_instance(store=cron_store, scheduler=cron_scheduler)
    cron_controller.set_credential_access(credential_access)
    cron_controller.bind_agent_client(client)
    from agent_gateway.cron.storage.etcd_store import EtcdCronJobStore
    from agent_gateway.routing.e2a_proxy import is_agentos_routing_client

    cron_config = ((full_cfg or {}).get("gateway") or {}).get("cron") or {}
    if (
        isinstance(cron_store, EtcdCronJobStore) and is_agentos_routing_client(client)
        and cron_config.get("reconcile_owner_on_login", True) is True
    ):
        client.set_cron_owner_reconciler(cron_controller.reconcile_owner)
    from agent_gateway.application.cron_startup import CronStartup
    from agent_gateway.extensions.agentos.auth_revocation import assemble_revocation

    # 账户吊销：订阅 etcd 里的删除记录，并接上关闭连接、清理定时任务、停止实例。
    # 只在通过 etcd 删除账户的部署里装配，其余部署得到 None，行为不变。
    revocation = assemble_revocation(
        config=get_config(), agent_client=client, cron_controller=cron_controller,
    )
    if revocation is not None:
        cleanups["revocation"] = revocation.stop

    cron_startup = CronStartup(cron_store, cron_scheduler, cron_controller, client)
    cleanups["cron_startup"] = cron_startup.stop
    cron_controller.bind_startup_waiter(cron_startup.wait_ready)
    message_handler.set_cron_controller(cron_controller)
    # gateway 自有的 cron 工厂注册进注入点：common 的 model_resource 处理
    # 器经 provider("cron_store_factory") 创建 gateway 侧 cron store
    from agent_gateway.common.external_providers import register as register_provider
    from agent_gateway.cron import factory as cron_factory

    register_provider("cron_store_factory", cron_factory)
    # session_metadata 域 WS 远端实现的客户端绑定（仅远端预演模式消费）
    from agent_gateway.routing.session_metadata_remote import (
        bind_agent_client as _bind_session_meta_client,
    )

    _bind_session_meta_client(client)
    # mcp_registry 域 WS 远端实现（oauth 回调）的客户端绑定，同款装配
    from agent_gateway.routing.mcp_remote import bind_agent_client as _bind_mcp_client

    _bind_mcp_client(client)

    # Heartbeat Store/Controller/Scheduler/Execution live in AgentServer.
    # Gateway keeps only the stable public-interface proxy wired to Web/TUI.
    heartbeat_controller = HeartbeatControllerProxy(client)

    full_cfg, health_check_cfg, channels_cfg = _load_gateway_runtime_config(
        message_handler
    )
    log_stage("runtime_config_loaded")

    client.set_or_update_server_config(
        config=dict(full_cfg or {}),
        env={env_key: (os.getenv(env_key) or "") for env_key in CONFIG_SET_ENV_MAP.values()},
    )

    create_config_updater = getattr(agent_server_ext, "create_config_updater", None)
    config_updater = (
        create_config_updater(full_cfg, config_provider=get_config) if callable(create_config_updater) else None
    )

    if isinstance(health_check_cfg, dict):
        cfg_every = health_check_cfg.get("every")
        cfg_target = health_check_cfg.get("target")
        cfg_active_hours = health_check_cfg.get("active_hours")
    else:
        cfg_every = None
        cfg_target = None
        cfg_active_hours = None

    heartbeat_interval = float(
        os.getenv("HEALTH_CHECK_INTERVAL")
        or os.getenv("HEARTBEAT_INTERVAL")
        or (str(cfg_every) if cfg_every is not None else "60")
    )
    health_check_timeout_raw = os.getenv("HEALTH_CHECK_TIMEOUT") or os.getenv(
        "HEARTBEAT_TIMEOUT"
    )
    heartbeat_timeout = (
        float(health_check_timeout_raw) if health_check_timeout_raw else None
    )
    heartbeat_relay_channel = (
        os.getenv("HEALTH_CHECK_RELAY_CHANNEL_ID")
        or os.getenv("HEARTBEAT_RELAY_CHANNEL_ID")
        or (str(cfg_target) if cfg_target is not None else "web")
    )

    heartbeat_config = HealthCheckConfig(
        interval_seconds=heartbeat_interval,
        timeout_seconds=heartbeat_timeout,
        relay_channel_id=heartbeat_relay_channel,
        active_hours=cfg_active_hours if isinstance(cfg_active_hours, dict) else None,
    )
    heartbeat_service = GatewayHealthCheckService(
        client,
        heartbeat_config,
        message_handler=message_handler,
    )
    cleanups["health"] = heartbeat_service.stop
    await heartbeat_service.start()
    log_stage("heartbeat_started")

    from agent_gateway.enterprise.team.abandoned_hold import (
        run_abandoned_hold_release_loop,
    )

    _hold_release_task = asyncio.create_task(
        run_abandoned_hold_release_loop(),
        name="abandoned-hold-release",
    )
    async def stop_task(task: asyncio.Task) -> None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    cleanups["background.hold"] = lambda: stop_task(_hold_release_task)
    _cleanup_task = start_background_cleanup()
    cleanups["background.cleanup"] = lambda: stop_task(_cleanup_task)

    ctx.initial_channels_conf = channels_cfg if isinstance(channels_cfg, dict) else {}
    # Optional integrations are applied after the Web/Cron core is available.
    # Start with no applied integration config, then install each entry
    # independently below.  This prevents one bad optional channel from
    # suppressing every later channel or terminating the Gateway.
    from agent_gateway.channel_manager.persistent_output import resolve_output_file_async

    from agent_gateway.application.client_policies import select_im_attachment_guard

    channel_manager = ChannelManager(
        message_handler, config={}, im_attachment_guard=select_im_attachment_guard(profile)
    )
    channel_manager.set_persistent_output_file_resolver(resolve_output_file_async)
    # 回填引用：MessageHandler 实例化早于 ChannelManager，广播全局事件时需经它取 web channel。
    message_handler.set_channel_manager(channel_manager)

    return GatewayServices(
        client=client,
        third_agent=third_agent,
        agent_server_ext=agent_server_ext,
        extension_registry=extension_registry,
        extension_manager=extension_manager,
        storage_ctx=storage_ctx,
        message_handler=message_handler,
        im_inbound=im_inbound,
        im_outbound=im_outbound,
        cron_scheduler=cron_scheduler,
        cron_controller=cron_controller,
        heartbeat_controller=heartbeat_controller,
        heartbeat_service=heartbeat_service,
        config_updater=config_updater,
        channel_manager=channel_manager,
        _hold_release_task=_hold_release_task,
        _cleanup_task=_cleanup_task,
        cron_startup=cron_startup,
        auth_service_provider=auth_service_provider,
        credential_access=credential_access,
        credential_update_sink=credential_update_sink,
        deployment_profile=profile,
        revocation=revocation,
        _stop_redis=cleanups.get("redis"),
    )
