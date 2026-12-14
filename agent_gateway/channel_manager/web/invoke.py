# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Unique WebChannel inbound dispatch (WS and HTTP share this pipeline)."""

from __future__ import annotations

import inspect
import logging
from contextvars import ContextVar
from typing import Any

from e2a.message import Message

from agent_gateway.common.enterprise_methods import ENTERPRISE_TEAM_CONTROL_METHODS
from agent_gateway.common.protocol_methods import (
    SKILL_UPLOAD_FINALIZE,
    SKILL_UPLOAD_STAGE,
)
from agent_gateway.common.request_identity import (
    merge_routing_into_params,
    web_routing_identity,
)
from agent_gateway.enterprise import is_enterprise

logger = logging.getLogger(__name__)
_dispatch_context = ContextVar("web_dispatch_context", default=None)


async def dispatch_changed_local_request(channel: Any, user_message: Message) -> bool:
    context = _dispatch_context.get()
    if context is not None and context[0] is channel and context[4] == user_message.id:
        _, outbound, authorization, cluster_id, _, previous_method, handler_called = context
    else:
        previous_method = None
        handler_called = False
        lookup = getattr(channel, "_lookup_peer", None)
        metadata = user_message.metadata if isinstance(user_message.metadata, dict) else {}
        outbound = lookup(str(metadata.get("ws_id") or "")) if lookup is not None else None
        authorization = None
        cluster_id = None
    if outbound is None:
        return False
    await dispatch_web_request(
        channel, method=str(user_message.req_method), params=user_message.params,
        request_id=user_message.id, outbound=outbound, session_id=user_message.session_id,
        user_message=user_message, authorization=authorization, cluster_id=cluster_id,
        skip_callback=True,
        handler_before_called=handler_called and previous_method == str(user_message.req_method),
    )
    return True

# These methods are handled inside Gateway and therefore do not pass through
# AgentServer's E2A normalization. Local handlers only receive ``params``, so
# merge ``metadata.routing`` into the handler params copy (not Message.params).
_LOCAL_ROUTING_IDENTITY_PREFIXES = ("cron.", "skills.enterprise.", "workspace.")
_LOCAL_ROUTING_IDENTITY_METHODS = frozenset({
    "models.list",
    "project.get_sessions",
    "project.get_cron_sessions",
})

_ENTERPRISE_BLOCKED_EXACT = frozenset({
    # config.get 不拦截：企业版（RuntimeRouted/无 client/legacy 共享目录）由
    # app_web_handlers._register_config_proxy 注册的本地 handler
    # （config_set_handlers.config_get_handler）直接读 gateway 配置下发开关；
    # 只拦写操作——config.set/save_all 仍由管理面统一下发。
    "config.set", "config.save_all", "models.replace_all", "models.save",
    "models.remove", "models.set_active", "path.set", "updater.download",
    "updater.upgrade", "updater.reset_source", "updater.set_conf",
    "multimodal.models.upsert", "multimodal.models.delete",
    "multimodal.tools.update", "multimodal.config.apply",
})
_ENTERPRISE_BLOCKED_PREFIXES = ("agents.", "teams.", "extensions.", "plugins.", "mcp.server.")
_ENTERPRISE_SKILL_ALLOWED = frozenset({
    "skills.list",
    "skills.get",
    "skills.toggle",
    # 技能详情只读接口：文件预览 / 版本列表（与 skills.get 同属查看已安装 skill）。
    "skills.files.list",
    "skills.files.get",
    "skills.versions.list",
    "skills.source.providers",
    "skills.source.search",
    "skills.source.install",
    # 用户安装的 skill 卸载；SkillManager 会拦截 builtin/prebuilt。
    "skills.uninstall",
    "skills.updates.check",
    "skills.update",
    # 聊天产物「保存」走 download_token → import_local；SkillManager 已有企业版路径。
    "skills.import_local",
    # 本地 Skill 包直传：由 skill_upload guard 按 Agent 模板开关校验。
    "skills.import_upload",
    # 按包上传审批：stage 暂存、finalize 安装（finalize 另有 manager 复核）。
    SKILL_UPLOAD_STAGE,
    SKILL_UPLOAD_FINALIZE,
    "skills.enterprise.list",
    "skills.enterprise.install",
    "skills.enterprise.uninstall",
    "skills.enterprise.source.providers",
    "skills.enterprise.source.search",
})


def is_enterprise_write_forbidden(method: str) -> bool:
    """Central write guard shared by Web, ACP and TUI ingress."""
    if not is_enterprise():
        return method in ENTERPRISE_TEAM_CONTROL_METHODS
    if method in _ENTERPRISE_BLOCKED_EXACT or method.startswith(_ENTERPRISE_BLOCKED_PREFIXES):
        return True
    if method.startswith("a2a."):
        return True
    if method.startswith("channel.") and (method.endswith(".set_conf") or method.endswith(".unbind")):
        return True
    if method.startswith("skills.") and method not in _ENTERPRISE_SKILL_ALLOWED:
        return True
    return False


def _method_handlers(channel: Any) -> dict[str, Any]:
    rpc = getattr(channel, "rpc", None)
    if rpc is not None and hasattr(rpc, "method_handlers"):
        return rpc.method_handlers
    return getattr(channel, "_method_handlers", {})


def _on_message_cb(channel: Any) -> Any:
    rpc = getattr(channel, "rpc", None)
    if rpc is not None and hasattr(rpc, "on_message_cb"):
        return rpc.on_message_cb
    return getattr(channel, "_on_message_cb", None)


async def _invoke_handler(
    channel: Any,
    *,
    outbound: Any,
    method: str,
    request_id: str,
    params: dict[str, Any],
    session_id: str,
    handler: Any,
) -> bool:
    from agent_gateway.channel_manager.web.web_connect import (
        _MethodHandlerInvocation,
    )

    invocation = _MethodHandlerInvocation(
        outbound, method, request_id, params, session_id, handler,
    )
    rpc = getattr(channel, "rpc", None)
    if rpc is not None and hasattr(rpc, "invoke_method_handler"):
        return await rpc.invoke_method_handler(invocation)
    return await channel.invoke_method_handler(invocation)


# 门禁实现放在企业版能力包内；HTTP 与 WS 共用同一个入口。
from agent_gateway.enterprise.capabilities.skill_upload.guard import (  # noqa: E402
    enterprise_skill_upload_denial,
)


async def dispatch_web_request(
    channel: Any,
    *,
    method: str,
    params: dict[str, Any],
    request_id: str,
    outbound: Any,
    session_id: str,
    user_message: Message,
    authorization: str | None = None,
    cluster_id: str | None = None,
    skip_callback: bool = False,
    handler_before_called: bool = False,
) -> None:
    """Run HANDLER_BEFORE → on_message (or bus) → local handler / METHOD_NOT_FOUND.

    ``outbound`` is the reply target: a real WebSocket peer or request-scoped
    HTTP Outbound (``HttpJsonOutbound`` / ``HttpSseOutbound``).

    ``authorization`` / ``cluster_id``（Cookie ``cluster_id``）只用于企业版上传资格校验，不写入
    params 或 metadata，因此不会被转发到 AgentServer。
    """
    # 安装结果回写不在这里：finalize 的 res 无论是走 WS 还是 HTTP，都由
    # WebChannel.send() 的 res 分支统一调度 schedule_pending_install_result。
    # Lazy import: avoid import cycle with web_connect.
    from agent_gateway.channel_manager.web.web_connect import (
        _HANDLER_BEFORE_CALLBACK_METHODS,
    )
    from agent_gateway.common.request_identity import read_agent_identity

    agent_identity = read_agent_identity(
        user_message.metadata if isinstance(user_message.metadata, dict) else None
    )
    agent_template_id = agent_identity.get("agent_template_id")

    denial = await enterprise_skill_upload_denial(
        method=method,
        params=params,
        request_id=request_id,
        authorization=authorization,
        cluster_id=cluster_id,
        agent_template_id=agent_template_id,
    )
    if denial is not None:
        error, code = denial
        logger.warning(
            "[WebChannel] skill upload denied method=%s request_id=%s code=%s",
            method,
            request_id,
            code,
        )
        await channel.send_response(
            outbound, request_id, ok=False, error=error, code=code,
        )
        return

    if is_enterprise_write_forbidden(method):
        await channel.send_response(
            outbound, request_id, ok=False,
            error="企业版配置由管理面统一下发", code="FORBIDDEN",
        )
        return

    handler = _method_handlers(channel).get(method)
    if method in getattr(channel, "_local_only_methods", ()):
        if handler is not None:
            await _invoke_handler(
                channel, outbound=outbound, method=method, request_id=request_id,
                params=params, session_id=session_id, handler=handler,
            )
            return
        # local_only 且未注册本地 handler 的请求不应再进入 bus/回调转发。
        await channel.send_response(
            outbound, request_id, ok=False,
            error=f"unknown method: {method}", code="METHOD_NOT_FOUND",
        )
        return
    # 路由身份已由 WS/HTTP 入口写入 metadata.routing；此处只读、不再二次归一化。
    routing = web_routing_identity(
        user_message.metadata if isinstance(user_message.metadata, dict) else None
    )
    if is_enterprise() and not routing.get("bot_id"):
        logger.warning(
            "[WebChannel] missing bot_id in metadata.routing method=%s request_id=%s routing=%s",
            method,
            request_id,
            routing,
        )
    handler_params = params
    if (
        method in _LOCAL_ROUTING_IDENTITY_METHODS
        or method.startswith(_LOCAL_ROUTING_IDENTITY_PREFIXES)
    ):
        # Gateway 本地 handler 只有 params：把 routing 合并进调用副本。
        handler_params = merge_routing_into_params(
            params,
            user_message.metadata,
            override=True,
        )
    handler_already_called = handler_before_called
    if not handler_already_called and method in _HANDLER_BEFORE_CALLBACK_METHODS and handler is not None:
        handler_already_called = await _invoke_handler(
            channel,
            outbound=outbound,
            method=method,
            request_id=request_id,
            params=handler_params,
            session_id=session_id,
            handler=handler,
        )
        if not handler_already_called:
            return

    handled_by_callback = False
    if not skip_callback:
        on_message_cb = _on_message_cb(channel)
        if on_message_cb is not None:
            token = _dispatch_context.set((
                channel, outbound, authorization, cluster_id,
                request_id, method, handler_already_called,
            ))
            try:
                result = on_message_cb(user_message)
                if inspect.isawaitable(result):
                    result = await result
                handled_by_callback = bool(result)
            finally:
                _dispatch_context.reset(token)
        else:
            bus = getattr(channel, "bus", None)
            if bus is not None and hasattr(bus, "publish_user_messages"):
                await bus.publish_user_messages(user_message)

    if handled_by_callback:
        return
    if handler_already_called:
        return

    if handler is not None:
        await _invoke_handler(
            channel,
            outbound=outbound,
            method=method,
            request_id=request_id,
            params=handler_params,
            session_id=session_id,
            handler=handler,
        )
    else:
        await channel.send_response(
            outbound,
            request_id,
            ok=False,
            error=f"unknown method: {method}",
            code="METHOD_NOT_FOUND",
        )
