# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Wire the original WebChannel, handlers and application plugins."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import inspect
import ipaddress
import logging
import os
import ssl
import time
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from agent_gateway.application.services import GatewayServices
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    from agent_gateway.startup.startup_context import StartupContext

from e2a.message import (
    Message, PROMPT_SUGGESTION_READY_EVENT,
    TOPIC_STARTERS_READY_EVENT, TOPIC_STARTERS_CONTROL_CHANGED_EVENT,
)
from agent_gateway.channel_manager.web.media import normalize_chat_media_attachments
from agent_gateway.channel_manager.web.req_method_routing import UNKNOWN_METHOD_FORWARD
from agent_gateway.application.channel_runtime import ChannelSpec
from agent_gateway.application.inbound import MessagePreprocessor
from agent_gateway.routing.keys import ChannelKey

logger = logging.getLogger("gateway")
_PLAINTEXT_HOST_ENV = "AGENT_GATEWAY_WEB_PLAINTEXT_HOST"


def web_plaintext_host(primary_host: str, *, tls_enabled: bool) -> str:
    """Resolve the opt-in HTTP/WS bind address before starting any services."""
    value = os.getenv(_PLAINTEXT_HOST_ENV, "").strip()
    if not value or value.lower() == "off":
        return ""
    if not tls_enabled:
        raise ValueError(
            f"{_PLAINTEXT_HOST_ENV} requires TLS on the primary WebChannel listener. "
            "Set AGENT_GATEWAY_WEB_TLS_CERT_FILE and AGENT_GATEWAY_WEB_TLS_KEY_FILE."
        )
    primary = _bind_ip(primary_host)
    address = _bind_ip(value)
    if primary == address:
        raise ValueError(f"WEB_HOST/--host must be distinct from {_PLAINTEXT_HOST_ENV}")
    return str(address)


def _bind_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ValueError(f"WEB_HOST/--host and {_PLAINTEXT_HOST_ENV} must be IP addresses") from exc
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address.is_unspecified or address.is_multicast or (address.version == 4 and address.is_reserved):
        raise ValueError(f"WEB_HOST/--host and {_PLAINTEXT_HOST_ENV} must be specific unicast IPs")
    return address


def assemble_web(
    *,
    profile: DeploymentProfile,
    services: GatewayServices,
    ctx: StartupContext,
    on_config_saved: Callable[..., Any],
    ssl_context: ssl.SSLContext | None = None,
    web_proxy_listener_ssl_context: ssl.SSLContext | None = None,
    plaintext_host: str = "",
) -> tuple[Any, asyncio.Event]:
    from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import register_3rdagent_web_method
    from agent_gateway.channel_manager.web.app_web_handlers import (
        _FORWARD_NO_LOCAL_HANDLER_METHODS, _FORWARD_REQ_METHODS,
        WebHandlersBindParams, _DummyBus, _register_web_handlers,
    )
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    client = services.client
    message_handler = services.message_handler
    channel_manager = services.channel_manager
    extension_registry = services.extension_registry
    heartbeat_service = services.heartbeat_service
    cron_controller = services.cron_controller
    heartbeat_controller = services.heartbeat_controller
    auth_service_provider = services.auth_service_provider
    credential_update_sink = services.credential_update_sink
    preprocessor = ctx.preprocessor
    log_stage = ctx.log_stage
    web_config = WebChannelConfig(
        enabled=True,
        host=ctx.web_host,
        port=ctx.web_port,
        path=ctx.web_path,
        ws_permessage_deflate=ctx.web_ws_deflate,
        ssl_context=ssl_context,
        web_proxy_listener_ssl_context=web_proxy_listener_ssl_context,
        plaintext_host=plaintext_host,
        # An explicit opt-out retires direct access. Unset keeps older TLS deployments unchanged.
        web_proxy_loopback_only=(
            ssl_context is not None
            and not plaintext_host
            and os.getenv(_PLAINTEXT_HOST_ENV, "").strip().lower() == "off"
        ),
    )
    from agent_gateway.application.client_policies import (
        select_attachment_overwrite,
        select_web_handler_policies,
        select_web_frame_projector,
    )

    web_channel = WebChannel(
        web_config, _DummyBus(), agent_client=client,
        auth_service_provider=auth_service_provider, credential_update_sink=credential_update_sink,
        frame_projector=select_web_frame_projector(profile),
        attachment_overwrite=select_attachment_overwrite(profile),
    )
    web_channel.deployment_profile = profile
    register_3rdagent_web_method(web_channel)

    async def show_prompt_suggestion(session_id: str, request_id: str, payload: dict[str, Any]) -> None:
        """Forward a suggestion AgentServer already checked and recorded."""
        if payload.get("event_type") != PROMPT_SUGGESTION_READY_EVENT:
            return
        await web_channel.send(Message(
            id=f"prompt-suggestion:{payload.get('suggestion_id')}",
            type="event",
            channel_id=web_channel.channel_id,
            session_id=session_id,
            params={},
            timestamp=time.time(),
            ok=True,
            payload=payload,
        ))

    async def show_recommendation_event(event_type: str, payload: dict[str, Any]) -> None:
        if event_type in {TOPIC_STARTERS_READY_EVENT, TOPIC_STARTERS_CONTROL_CHANGED_EVENT}:
            await web_channel.broadcast_event(event_type, payload)

    message_handler.on_prompt_suggestion = show_prompt_suggestion
    message_handler.on_recommendation_event = show_recommendation_event

    # 注入 Git diff 监控注册表(设计文档阶段10):
    # 1. 让 ``_mark_git_watcher_dirty`` 能通过 ``channel.git_watcher_registry`` 唤醒轮询
    # 2. 通过 ``set_channel`` 让 registry 拿到 send_event 的发送句柄
    from agent_gateway.channel_manager.web.git_diff_watcher import (
        get_git_diff_watcher_registry,
    )
    _git_watcher_registry = get_git_diff_watcher_registry()
    web_channel.git_watcher_registry = _git_watcher_registry
    _git_watcher_registry.set_channel(web_channel)

    # Git watch 状态计算委托：diff 状态、项目解析与工作目录访问都在目标
    # AgentServer 注入目录完成，Gateway 只做指纹比对与事件推送（方案 §10.6 C）。
    async def _git_diff_status_fetcher(request: dict):
        from agent_gateway.routing.e2a_proxy import fetch_git_diff_status

        hunk_paths = request.get("hunk_paths")
        return await fetch_git_diff_status(
            agent_client=client,
            project_id=request.get("project_id"),
            session_id=request.get("session_id") or None,
            include_files=request.get("include_files"),
            include_hunks=request.get("include_hunks"),
            hunk_paths=list(hunk_paths) if hunk_paths else None,
            user_id=request.get("user_id"),
            channel_id="web",
        )

    _git_watcher_registry.set_diff_status_fetcher(_git_diff_status_fetcher)

    _register_web_handlers(
        WebHandlersBindParams(
            channel=web_channel,
            agent_client=client,
            message_handler=message_handler,
            channel_manager=channel_manager,
            on_config_saved=on_config_saved,
            heartbeat_service=heartbeat_service,
            cron_controller=cron_controller,
            heartbeat_controller=heartbeat_controller,
            handler_policies=select_web_handler_policies(profile),
        )
    )

    async def _media_normalizer(params: dict[str, Any], session_id: str | None) -> None:
        # A1g：小图落盘经 E2A 到 AgentServer，闭包捕获启动装配的 client
        await normalize_chat_media_attachments(
            params, session_id, agent_client=client, user_id=None
        )

    extension_registry.bind_application_plugins(
        web_channel,
        agent_client=client,
        media_attachment_normalizer=_media_normalizer,
    )
    log_stage("web_handlers_registered")
    homepage_request_dispatched = asyncio.Event()
    web_norm_and_forward = preprocessor.for_channel(
        channel_manager,
        _FORWARD_REQ_METHODS,
        _FORWARD_NO_LOCAL_HANDLER_METHODS,
        "Web",
        # 本地 handler 注册表即本地白名单：不在转发表内的已注册方法留在本地，
        # 其余未知方法默认透传给 AgentServer。视图是实时的，后注册方法同样生效。
        local_methods=web_channel.registered_methods(),
        unknown_method=UNKNOWN_METHOD_FORWARD,
    )
    async def _web_inbound(msg: Message) -> Any:
        # 先完成原回调派发再置首页事件，保持可选通道延迟装配的触发时机不变。
        result = web_norm_and_forward(msg)
        if inspect.isawaitable(result):
            result = await result
        if not homepage_request_dispatched.is_set():
            homepage_request_dispatched.set()
            logger.info(
                "[App] first Web request dispatched; optional channel configuration may proceed"
            )
        return result

    async def _existing_web_channel() -> Any:
        return web_channel

    web_channel.mount_spec = ChannelSpec(
        key=ChannelKey(web_channel.channel_id, "default"),
        config={},
        factory=_existing_web_channel,
        on_message=_web_inbound,
    )
    return web_channel, homepage_request_dispatched
