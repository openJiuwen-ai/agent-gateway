# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Wire TUI and ACP without binding their public listener."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import os
from typing import Any, TYPE_CHECKING

from agent_gateway.application.channel_runtime import ChannelSpec
from agent_gateway.application.inbound import InboundQueue, MessagePreprocessor
from agent_gateway.routing.keys import ChannelKey

if TYPE_CHECKING:
    from agent_gateway.application.services import GatewayServices
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    from agent_gateway.startup.startup_context import StartupContext
from agent_gateway.channel_manager.web.req_method_routing import UNKNOWN_METHOD_FORWARD
from agent_gateway.routing.protocol_runtime import ProtocolRuntime, ProtocolRuntimeConfig, RouteConfig
from agent_gateway.routing.route_binding import GatewayRouteBinding

def _build_acp_route_binding(
        *,
        path: str,
        channel_id: str,
        forward_methods: frozenset[str],
        forward_no_local_handler_methods: frozenset[str],
        on_message_cb,
) -> GatewayRouteBinding:
    return GatewayRouteBinding(
        path=path,
        channel_id=channel_id,
        forward_methods=forward_methods,
        forward_no_local_handler_methods=forward_no_local_handler_methods,
    )


def _build_route_config_map(bindings: list[GatewayRouteBinding]) -> dict[str, RouteConfig]:
    return {
        binding.path: RouteConfig(
            path=binding.path,
            channel_id=binding.channel_id,
            forward_methods=binding.forward_methods,
            forward_no_local_handler_methods=binding.forward_no_local_handler_methods,
            # ACP/TUI 的方法集合归 AgentServer：未登记方法显式声明为透传，
            # AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS 只作为全局回滚开关。
            unknown_method=UNKNOWN_METHOD_FORWARD,
            inbound_interceptor=binding.inbound_interceptor,
            outbound_interceptor=binding.outbound_interceptor,
            cleanup_handler=binding.cleanup_handler,
            disconnect_handler=binding.disconnect_handler,
            session_bind_handler=binding.session_bind_handler,
            ws_channel=binding.ws_channel,
        )
        for binding in bindings
    }



@dataclass
class TuiAcpAssembly:
    tui_channel: Any
    inbound_queue: InboundQueue
    protocol_runtime: ProtocolRuntime
    specs: tuple[ChannelSpec, ...] = ()
    unmount_instances: Callable[[], Awaitable[None]] | None = None

    async def stop(self) -> None:
        await self.protocol_runtime.stop()
        await self.inbound_queue.stop()
        if self.unmount_instances is not None:
            await self.unmount_instances()
        else:
            await self.tui_channel.stop()


async def assemble_tui_acp(
    *,
    profile: DeploymentProfile,
    services: GatewayServices,
    ctx: StartupContext,
    on_config_saved: Callable[..., Any],
) -> TuiAcpAssembly:
    from agent_gateway.channel_manager.web.app_web_handlers import (
        _FORWARD_REQ_METHODS, _FORWARD_NO_LOCAL_HANDLER_METHODS, _DummyBus,
    )
    preprocessor = ctx.preprocessor
    log_stage = ctx.log_stage
    client = services.client
    message_handler = services.message_handler
    channel_manager = services.channel_manager
    third_agent = services.third_agent
    cron_controller = services.cron_controller
    heartbeat_controller = services.heartbeat_controller
    from agent_gateway.channel_manager.tui.tui_channel import (
        TuiChannel,
        TuiChannelConfig,
    )
    from agent_gateway.channel_manager.tui.tui_connect import (
        CliRouteBindParams,
        build_cli_route_binding,
    )

    tui_channel = TuiChannel(TuiChannelConfig(enabled=True), _DummyBus())

    async def tui_inbound(msg: Any) -> None:
        # TuiChannel 只保存该回调，当前无调用点；TUI 实际入站走 protocol_runtime
        # -> InboundQueue -> preprocessor.forward。保留注册用于生命周期与出站接线，
        # 回调按「未知方法 = 透传」声明（forward 不做本地分类），与当前生效行为一致。
        await preprocessor.forward(msg, channel_manager)

    acp_inbound_server = InboundQueue(
        lambda msg: preprocessor.forward(msg, channel_manager)
    )
    await acp_inbound_server.start()

    from agent_gateway.application.client_policies import select_harmonyos_local_execution

    route_bindings = [
        _build_acp_route_binding(
            path="/acp",
            channel_id="acp",
            forward_methods=_FORWARD_REQ_METHODS,
            forward_no_local_handler_methods=_FORWARD_NO_LOCAL_HANDLER_METHODS,
            on_message_cb=acp_inbound_server.handle_message,
        ),
        build_cli_route_binding(
            CliRouteBindParams(
                agent_client=client,
                message_handler=message_handler,
                third_agent=third_agent,
                on_config_saved=on_config_saved,
                path="/tui",
                channel_id="tui",
                cron_controller=cron_controller,
                heartbeat_controller=heartbeat_controller,
                ws_channel=tui_channel,
                harmonyos_local_execution=select_harmonyos_local_execution(profile),
            )
        ),
    ]

    protocol_runtime_config = ProtocolRuntimeConfig(
        enabled=True,
        host=os.getenv("GATEWAY_HOST", "127.0.0.1"),
        port=int(os.getenv("GATEWAY_PORT", "19001")),
        routes=_build_route_config_map(route_bindings),
    )
    protocol_runtime = ProtocolRuntime(protocol_runtime_config, _DummyBus())
    protocol_runtime.message_handler_ref = message_handler
    for binding in route_bindings:
        if binding.install is not None:
            binding.install(protocol_runtime)
    protocol_runtime.on_message(acp_inbound_server.handle_message)
    log_stage("gateway_routes_registered")

    async def _existing_tui_channel() -> Any:
        return tui_channel

    async def _existing_protocol_runtime() -> Any:
        return protocol_runtime

    specs = (
        ChannelSpec(
            key=ChannelKey("tui", "default"),
            config={},
            factory=_existing_tui_channel,
            on_message=tui_inbound,
        ),
        ChannelSpec(
            key=ChannelKey("acp", "default"),
            config={},
            factory=_existing_protocol_runtime,
        ),
    )
    return TuiAcpAssembly(tui_channel, acp_inbound_server, protocol_runtime, specs=specs)
