# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Single-process host retaining the original staged startup and shutdown."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
import logging
import time
import uuid as uuid_module
from typing import TYPE_CHECKING, Any

from e2a.gateway_normalize import e2a_from_agent_fields
from agent_gateway.common.protocol_methods import ReqMethod
from agent_gateway.application._shutdown import run_shutdown
from agent_gateway.application.channel_mount import ChannelMountPlan
from agent_gateway.application.connection import (
    _stop_web_runtime,
    _wait_for_web_channel_listening,
)
from agent_gateway.application.optional_channels import OptionalChannels
from agent_gateway.application.services import assemble_services
from agent_gateway.application.web import assemble_web
from agent_gateway.application.tui_acp import assemble_tui_acp
from agent_gateway.common.security.link_tls import ServerTLS
from agent_gateway.startup.startup_context import StartupContext
from agent_gateway.telemetry import shutdown_gateway_telemetry

if TYPE_CHECKING:
    from agent_gateway.channel_manager.channel_manager import ChannelManager
    from agent_gateway.southbound.client import AgentServerClient

logger = logging.getLogger("gateway")
_AGENT_PREWARM_EXCLUDED_CHANNELS = frozenset({"acp", "a2a"})


def _agent_prewarm_enabled() -> bool:
    """Return whether background session prewarming is switched on.

    Prewarming is opt-in via JIUWENSWARM_AGENT_PREWARM; when off the Gateway
    must not emit agent.prewarm.sync requests or related log noise.
    """
    from agent_gateway.runtime.agent_prewarm import prewarm_enabled_by_env

    return prewarm_enabled_by_env()


@dataclass
class GatewayRestartRequest:
    requested: bool = False
    ready_event: asyncio.Event = field(default_factory=asyncio.Event)


async def _wait_for_gateway_tasks_or_restart(
    tasks_to_wait: list[asyncio.Task],
    restart_request: GatewayRestartRequest,
    shutdown_event: asyncio.Event,
) -> bool:
    restart_task = asyncio.create_task(restart_request.ready_event.wait(), name="gateway-restart")
    shutdown_task = asyncio.create_task(shutdown_event.wait(), name="gateway-shutdown")
    service_tasks = set(tasks_to_wait)
    wait_tasks = set(service_tasks)
    wait_tasks.update((restart_task, shutdown_task))
    primary: BaseException | None = None
    try:
        while wait_tasks:
            done, _ = await asyncio.wait(wait_tasks, return_when=asyncio.FIRST_COMPLETED)
            if shutdown_task in done:
                return False
            if restart_task in done:
                return restart_request.requested or restart_request.ready_event.is_set()
            for task in done:
                wait_tasks.discard(task)
                service_tasks.discard(task)
                if task.cancelled():
                    raise asyncio.CancelledError
                exc = task.exception()
                if exc is not None:
                    if restart_request.requested:
                        logger.warning(
                            "[App] service task failed while Gateway restart is pending: %s", type(exc).__name__,
                        )
                        return True
                    raise exc
            if not service_tasks:
                return restart_request.requested or restart_request.ready_event.is_set()
        return restart_request.requested or restart_request.ready_event.is_set()
    except BaseException as exc:
        primary = exc
        raise
    finally:
        for waiter in (restart_task, shutdown_task):
            if not waiter.done():
                waiter.cancel()
        try:
            await asyncio.gather(restart_task, shutdown_task, return_exceptions=True)
        except asyncio.CancelledError:
            # Cancellation of this caller must not erase a service failure already in flight.
            if primary is None:
                raise


async def _stop_protocol_waiter(task: asyncio.Task[None] | None, observed: BaseException | None) -> None:
    if task is None:
        return
    if not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    if not task.cancelled():
        error = task.exception()
        if error is not None and error is not observed:
            raise error


async def start_web_core(
    web_channel: Any,
    services: Any,
    log_stage: Callable[[str], None],
) -> asyncio.Task[None]:
    """Keep Web ready before dispatch, Cron, and optional TUI/ACP construction."""
    web_task = asyncio.create_task(web_channel.start(), name="web-channel")
    try:
        await _wait_for_web_channel_listening(web_channel, web_task)
        log_stage("web_channel_listening")
        await services.channel_manager.start_dispatch()
        log_stage("message_dispatch_started")
        if services.config_updater is not None:
            await services.config_updater.start()
        log_stage("web_core_ready")
    except BaseException as exc:
        # The mount plan only owns the listener after this function returns.
        await run_shutdown((
            ("web startup rollback", lambda: _stop_web_runtime(web_channel, web_task)),
        ), primary=exc)
        raise
    return web_task


class AgentPrewarmSync:
    """合并并周期执行 agent.prewarm.sync，预热失败不阻断配置回调。"""

    def __init__(self, client: AgentServerClient, channel_manager: ChannelManager) -> None:
        self._client = client
        self._channel_manager = channel_manager
        self._periodic_task: asyncio.Task[None] | None = None
        self._debounce_tasks: set[asyncio.Task[None]] = set()
        # Web saves may arrive before periodic startup. Only stop closes admission.
        self._drain: asyncio.Future[list[object]] | None = None

    async def _sync(self) -> None:
        if not _agent_prewarm_enabled():
            return
        try:
            prewarm_channels = {
                channel
                for channel in self._channel_manager.enabled_channels
                if channel.lower() not in _AGENT_PREWARM_EXCLUDED_CHANNELS
            }
            env = e2a_from_agent_fields(
                request_id=f"agent-prewarm-sync-{uuid_module.uuid4().hex[:8]}",
                channel_id="",
                req_method=ReqMethod.AGENT_PREWARM_SYNC,
                params={"enabled_channels": sorted(prewarm_channels)},
            )
            resp = await self._client.send_request(env)
            if not getattr(resp, "ok", False):
                raise RuntimeError(
                    f"agent.prewarm.sync rejected: {getattr(resp, 'payload', None)}"
                )
        except Exception as exc:  # noqa: BLE001 - prewarm never blocks Gateway config
            logger.warning("[App] agent.prewarm.sync failed (non-fatal): %s", exc)

    async def _periodic(self) -> None:
        while self._drain is None:
            await asyncio.sleep(60)
            await self._sync()

    def start(self) -> None:
        if self._drain is not None:
            if not self._drain.done():
                return
            self._drain = None
        if self._periodic_task is None and _agent_prewarm_enabled():
            self._periodic_task = asyncio.create_task(
                self._periodic(), name="agent-prewarm-periodic-sync",
            )

    def schedule(self, name: str, *, delay_seconds: float = 1.0) -> None:
        if self._drain is not None or not _agent_prewarm_enabled():
            return
        for task in tuple(self._debounce_tasks):
            task.cancel()
        task = asyncio.create_task(self._run_delayed(delay_seconds), name=name)
        self._debounce_tasks.add(task)
        task.add_done_callback(self._debounce_tasks.discard)

    async def _run_delayed(self, delay_seconds: float) -> None:
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(max(0.0, delay_seconds))
            await self._sync()

    async def stop(self) -> None:
        if self._drain is None:
            tasks = [*self._debounce_tasks]
            if self._periodic_task is not None:
                tasks.append(self._periodic_task)
            # A reload can complete while an earlier send is unwinding. Retire
            # this batch before yielding; only an explicit restart can reopen it.
            self._drain = asyncio.gather(*tasks, return_exceptions=True)
            self._debounce_tasks.clear()
            self._periodic_task = None
            for task in tasks:
                task.cancel()
        await asyncio.shield(self._drain)


def _web_tls_contexts(ctx: StartupContext) -> tuple[Any, Any]:
    # 证书先于任何连接加载，配置非法时立即终止启动。
    web_tls = ServerTLS.from_env("web")
    web_ssl_context = web_tls.ssl_context(host=ctx.web_host)
    # 动态代理端口面向浏览器共享证书，但不继承 19000 的可选 mTLS 要求。
    web_proxy_listener_ssl_context = (
        web_tls.ssl_context(host=ctx.web_host, verify_clients=False)
        if web_ssl_context is not None
        else None
    )
    return web_ssl_context, web_proxy_listener_ssl_context


async def _sync_proactive_tick_job(cron_controller: Any) -> None:
    try:
        from agent_gateway.common.config import get_config
        from agent_gateway.cron.proactive_cron_sync import sync_proactive_tick_job

        await sync_proactive_tick_job(cron_controller, get_config())
    except Exception as e:  # noqa: BLE001 - 启动兜底，不阻断 Gateway 启动
        logger.warning("[App] proactive.tick auto-register failed (non-fatal): %s", e)


async def run_single(ctx: StartupContext) -> None:
    agent_server_url = ctx.agent_server_url
    shutdown_event = ctx.shutdown_event
    process_start_t0 = ctx.process_start_t0
    logger.info("[App] Gateway starting, connecting AgentServer: %s", agent_server_url)
    for import_stage, marked_at in ctx.startup_import_phases:
        logger.info(
            "[App] startup import stage=%s process_elapsed=%.2fs",
            import_stage, marked_at - process_start_t0,
        )
    # 阶段耗时基准:冻结 EXE 排查启动超时要用各阶段时间戳对齐 Desktop 日志。
    startup_t0 = time.monotonic()

    def log_startup_stage(stage: str) -> None:
        logger.info(
            "[App] startup stage=%s process_elapsed=%.2fs run_elapsed=%.2fs",
            stage, time.monotonic() - process_start_t0, time.monotonic() - startup_t0,
        )

    ctx.log_stage = log_startup_stage
    ctx.startup_t0 = startup_t0
    log_startup_stage("run_entered")
    web_ssl_context, web_proxy_listener_ssl_context = _web_tls_contexts(ctx)
    restart_request = GatewayRestartRequest()
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    deployment_profile = resolve_deployment_profile()
    web_channel = tui_assembly = optional_channels = mount_plan = prewarm = None
    protocol_runtime_task = config_updater = None
    restart_requested = False
    primary: BaseException | None = None
    restart_error: BaseException | None = None
    services = await assemble_services(deployment_profile, ctx)
    try:
        config_updater = services.config_updater
        deployment_profile = services.deployment_profile
        if deployment_profile is None:
            raise RuntimeError("deployment profile was not finalized during service assembly")
        ctx.preprocessor = ctx.preprocessor.with_credential_access(services.credential_access)
        client = services.client
        cron_controller = services.cron_controller
        channel_manager = services.channel_manager
        prewarm = AgentPrewarmSync(client, channel_manager)
        _on_config_saved = ctx.config_saved_factory(
            client=client, cron_controller=cron_controller,
            schedule_agent_prewarm_sync=prewarm.schedule,
            restart_request=restart_request,
        )

        # 账户吊销先于监听就绪：进程先读完 etcd 里的删除记录，再接受连接。
        if services.revocation is not None:
            await services.revocation.start()
            log_startup_stage("revocation_ready")

        web_channel, homepage_request_dispatched = assemble_web(
            profile=deployment_profile, services=services, ctx=ctx,
            on_config_saved=_on_config_saved,
            ssl_context=web_ssl_context,
            web_proxy_listener_ssl_context=web_proxy_listener_ssl_context,
        )
        optional_channels = OptionalChannels(
            channel_manager=channel_manager, message_handler=services.message_handler,
            im_inbound=services.im_inbound, im_outbound=services.im_outbound,
            agent_server_ext=services.agent_server_ext, web_channel=web_channel,
            deployment_profile=deployment_profile,
            initial_channels_conf=ctx.initial_channels_conf,
            homepage_request_dispatched=homepage_request_dispatched,
            schedule_agent_prewarm_sync=prewarm.schedule,
            log_stage=log_startup_stage,
        )
        mount_plan = ChannelMountPlan(
            owner=optional_channels, services=services, log_stage=log_startup_stage,
        )
        web_task = await mount_plan.mount_web_core(web_channel)
        services.start_preparation()
        tui_assembly = await assemble_tui_acp(
            profile=deployment_profile, services=services, ctx=ctx,
            on_config_saved=_on_config_saved,
        )
        await mount_plan.mount_protocol_channels(tui_assembly)
        protocol_runtime = tui_assembly.protocol_runtime
        optional_channels.start_a2a()
        optional_channels.install()
        prewarm.start()
        await _sync_proactive_tick_job(cron_controller)
        # 先同步完成监听绑定，避免 IDE/ACP 子进程在端口尚未就绪时连接导致多次重试。
        await protocol_runtime.start()
        logger.info(
            "[App] gateway server listening (elapsed %.2fs)", time.monotonic() - startup_t0,
        )
        log_startup_stage("gateway_server_listening")
        protocol_runtime_task = asyncio.create_task(
            protocol_runtime.wait_until_closed(), name="tui-acp-protocol-runtime",
        )
        logger.info(
            "[App] started: Web %s://%s:%s%s  AgentServer: %s  Press Ctrl+C to exit. (elapsed %.2fs)",
            "wss" if web_ssl_context is not None else "ws",
            ctx.web_host, ctx.web_port, ctx.web_path, agent_server_url,
            time.monotonic() - startup_t0,
        )
        log_startup_stage("ready")
        channel_config_task = optional_channels.schedule_initial_configuration()
        tasks_to_wait = [
            task for task in (protocol_runtime_task, web_task, channel_config_task)
            if task is not None
        ]
        if tasks_to_wait:
            restart_requested = await _wait_for_gateway_tasks_or_restart(
                tasks_to_wait, restart_request, shutdown_event,
            )
            # A failure accepted by the restart decision is not a new stop failure.
            if restart_requested and protocol_runtime_task.done() and not protocol_runtime_task.cancelled():
                restart_error = protocol_runtime_task.exception()
    except asyncio.CancelledError:
        pass
    except BaseException as exc:
        primary = exc
        raise
    finally:
        observed = primary if primary is not None else restart_error
        await run_shutdown((
            ("config updater", lambda: config_updater.stop() if config_updater is not None else None),
            ("configuration", lambda: optional_channels.stop_configuration() if optional_channels is not None else None),
            ("prewarm", lambda: prewarm.stop() if prewarm is not None else None),
            ("a2a", lambda: optional_channels.stop_a2a() if optional_channels is not None else None),
            ("protocol waiter", lambda: _stop_protocol_waiter(protocol_runtime_task, observed)),
            ("protocol", lambda: tui_assembly.stop() if tui_assembly is not None else None),
            ("web", lambda: mount_plan.stop_web() if mount_plan is not None else None),
            ("channels", lambda: optional_channels.stop_channels() if optional_channels is not None else None),
            ("services", lambda: services.stop()),
            ("telemetry", shutdown_gateway_telemetry),
        ), primary=primary)

    logger.info("[App] Gateway stopped")
    if restart_requested and not shutdown_event.is_set():
        ctx.restart_gateway()
