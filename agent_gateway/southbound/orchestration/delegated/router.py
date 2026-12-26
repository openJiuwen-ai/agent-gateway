# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Delegated Runtime routing, affinity and request orchestration."""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.common.request_identity import web_routing_identity
from agent_gateway.extensions_v2.business_models import (
    AlreadyTerminal,
    BusinessContext,
    CancelInput,
    Cancelled,
    CancelNotFound,
    Rejected,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business
from agent_gateway.southbound.control.interfaces import TargetControl, TargetRequest
from agent_gateway.southbound.control.runtime import (
    FatalRouteError,
    RetryableRouteError,
    RuntimeSessionRouteClient,
    RuntimeTargetControl,
)
from agent_gateway.southbound.data.http_sse import HttpSseConnection
from agent_gateway.southbound.client import (
    AgentBroadcastResult,
    SouthboundAgentClient,
    clone_envelope,
)
from agent_gateway.southbound.data.push_hub import EndpointPushPool

if TYPE_CHECKING:
    from openjiuwen_runtime.foundation.security.link_profile import LinkProfile

logger = logging.getLogger(__name__)

_ROUTE_ATTEMPTS = 3
_TOUCH_INTERVAL_SECONDS = 20.0
_KEEPALIVE_MAX_BACKOFF_SHIFT = 3
_RPC_ORIGIN_TTL_SECONDS = 30 * 60
_MAX_RPC_ORIGINS = 8192
# Upper bound for team busy-hold after processing_status_deferred. Prevents a
# leaked hold (interrupt/error/AS crash with no terminal frame) from touching
# forever. Follow-up deferred frames refresh the deadline.
_BUSY_HOLD_MAX_SECONDS = 6 * 60 * 60
# 路由阶段总预算（含每次 route 请求本身的耗时）：覆盖 Runtime Manager 默认
# 30s 分配队列后仍有重试余量。
_ROUTE_BUDGET_SECONDS = 60.0
# 单次重试前允许的最长等待。超过这个值的 Retry-After 不做等待，直接放弃重试并
# 把原始可重试错误抛回 —— 提前重试会加重上游拥塞，照睡会挂住用户请求。
_MAX_RETRY_DELAY_SECONDS = 5.0
# 只有 chat.interrupt：协议枚举 ReqMethod.CHAT_CANCEL 的值本身就是
# "chat.interrupt"，全仓没有真实发送 "chat.cancel" 字面量的调用方，
# 留着会让人误以为存在第二条取消路径。
_INTERRUPT_METHODS = frozenset({"chat.interrupt"})
_ROUTELESS_METHODS = frozenset(
    {
        "agent.reload_config",
        "agent.prewarm.sync",
        "agent.prewarm_sync",
        "browser.runtime_restart",
        "initialize",
    }
)


def _mark_undispatched(envelope: E2AEnvelope, error: BaseException) -> None:
    # Only AG-UI can release a pending run on this signal. Never mark a reroute.
    if envelope.channel == "ag-ui":
        setattr(error, "_gateway_undispatched_request_id", envelope.request_id)


def _first_text(*values: Any) -> str:
    for value in values:
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            if not value:
                continue
            value = value[0]
        text = str(value).strip()
        if text:
            return text
    return ""


def _from_maps(key: str, *maps: Any) -> str:
    for mapping in maps:
        if not isinstance(mapping, dict):
            continue
        found = _first_text(mapping.get(key))
        if found:
            return found
        nested = mapping.get("query")
        if isinstance(nested, dict):
            found = _first_text(nested.get(key))
            if found:
                return found
        ext = mapping.get("ext")
        if isinstance(ext, dict):
            found = _first_text(ext.get(key))
            if found:
                return found
    return ""


def _is_heartbeat_envelope(envelope: E2AEnvelope) -> bool:
    if str(envelope.request_id or "").startswith("heartbeat-"):
        return True
    params = envelope.params if isinstance(envelope.params, dict) else {}
    run = params.get("run")
    if isinstance(run, dict) and str(run.get("kind") or "").strip().lower() == "heartbeat":
        return True
    return False


def _is_routeless_envelope(envelope: E2AEnvelope) -> bool:
    """无需 session route 的管理类请求（如启动期 reload_config）。"""
    if _is_heartbeat_envelope(envelope):
        return True
    method = str(envelope.method or "").strip().lower()
    return method in _ROUTELESS_METHODS


def _is_interrupt_envelope(envelope: E2AEnvelope) -> bool:
    """用户停止 / cancel：需打到真正跑任务的 AgentServer，必要时多播。"""
    method = str(envelope.method or "").strip().lower()
    return method in _INTERRUPT_METHODS


def _is_cancel_intent(envelope: E2AEnvelope) -> bool:
    """Only a plain cancel request may enter ``gateway.southbound_cancel``.

    Pause, resume, supplement and organization stop reuse the same
    chat.interrupt protocol and keep their own operation params.
    """
    params = envelope.params if isinstance(envelope.params, Mapping) else {}
    if params.get("organization_owner_stop") is True or params.get("organization_stop") is True:
        return False
    intent = params.get("intent")
    if intent is None:
        return True
    return isinstance(intent, str) and intent.strip().lower() == "cancel"


# Operation params a cancel handler needs to tell requests apart and locate
# targets; ``CancelInput`` cannot carry them, so the trusted context keeps them.
_CANCEL_OPERATION_PARAM_KEYS = (
    "intent",
    "mode",
    "work_mode",
    "target_request_id",
    "target_team_id",
    "wait_for_stop",
    "expected_execution_id",
    "project_id",
    "project_dir",
    "cron_job_id",
    "cron_run_id",
    "request_id",
)


def _cancel_operation_text(params: Mapping[str, Any], key: str) -> str | None:
    value = params.get(key)
    return value if isinstance(value, str) else None


@dataclass(frozen=True, slots=True)
class _CancelOperationContext:
    """Typed read-only cancel operation params pinned by the host."""

    intent: str | None = None
    mode: str | None = None
    work_mode: str | None = None
    target_request_id: str | None = None
    target_team_id: str | None = None
    wait_for_stop: bool | None = None
    expected_execution_id: str | None = None
    project_id: str | None = None
    project_dir: str | None = None
    cron_job_id: str | None = None
    cron_run_id: str | None = None
    request_id: str | None = None

    @classmethod
    def from_params(cls, params: Mapping[str, Any]) -> _CancelOperationContext:
        cron = params.get("cron")
        cron_job_id = None
        cron_run_id = None
        if isinstance(cron, Mapping):
            cron_job_id = _cancel_operation_text(cron, "job_id")
            cron_run_id = _cancel_operation_text(cron, "run_id")
        wait_for_stop = params.get("wait_for_stop")
        return cls(
            intent=_cancel_operation_text(params, "intent"),
            mode=_cancel_operation_text(params, "mode"),
            work_mode=_cancel_operation_text(params, "work_mode"),
            target_request_id=_cancel_operation_text(params, "target_request_id"),
            target_team_id=_cancel_operation_text(params, "target_team_id"),
            wait_for_stop=wait_for_stop if isinstance(wait_for_stop, bool) else None,
            expected_execution_id=_cancel_operation_text(params, "expected_execution_id"),
            project_id=_cancel_operation_text(params, "project_id"),
            project_dir=_cancel_operation_text(params, "project_dir"),
            cron_job_id=cron_job_id,
            cron_run_id=cron_run_id,
            request_id=_cancel_operation_text(params, "request_id"),
        )

    def as_attributes(self) -> dict[str, Any]:
        """Expose both the typed view and flat values for existing handlers."""
        attributes: dict[str, Any] = {
            key: getattr(self, key)
            for key in _CANCEL_OPERATION_PARAM_KEYS
            if getattr(self, key) is not None
        }
        attributes["cancel_operation"] = self
        return attributes


def _consume_task_exception(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()


def _rebind_timeout() -> float:
    try:
        value = float(os.getenv("GATEWAY_RUNTIME_SESSION_REBIND_TIMEOUT", "2"))
    except (TypeError, ValueError):
        return 2.0
    return value if value > 0 else 2.0


class RoutelessTargetMissing(FatalRouteError):
    """routeless 管理请求没有可用的目标地址。

    独立 Pod 部署下 Gateway 与 AgentServer 不在同一主机，回环地址必然连不上；
    与其等到 HTTP 连接失败，不如在发请求前明确报错。
    """

    def __init__(self, method: str) -> None:
        super().__init__(
            f"routeless method {method!r} has no target: set "
            "GATEWAY_RUNTIME_DEFAULT_HTTP_BASE (or AGENT_SERVER_HOST/AGENT_HTTP_PORT) "
            "to the AgentServer HTTP endpoint; for a colocated AgentServer, "
            "set GATEWAY_RUNTIME_COLOCATED_AGENT=1",
            code="SERVICE_UNAVAILABLE",
        )


def _default_http_base() -> str | None:
    """管理类请求（reload_config 等）的 Agent HTTP Base；无法确定时返回 ``None``。

    解析顺序：
    1. ``GATEWAY_RUNTIME_DEFAULT_HTTP_BASE`` —— 显式目标，最可靠；
    2. ``AGENT_SERVER_HOST`` / ``AGENT_HTTP_PORT`` —— 显式主机端口；
    3. 两者都没配时**不再默认回环地址**：只有 Gateway 与 AgentServer 同机
       （``GATEWAY_RUNTIME_COLOCATED_AGENT=1``）才回落到 ``127.0.0.1:8766``。

    须指向 Agent ``http_server``（默认 ``AGENT_HTTP_PORT=8766``），**不要**打 WS 口
    ``AGENT_SERVER_PORT=18092``（对该口发 HTTP 会 426/400 且无 JSON）。
    """
    explicit = os.getenv("GATEWAY_RUNTIME_DEFAULT_HTTP_BASE", "").strip()
    if explicit:
        return explicit.rstrip("/")
    host = os.getenv("AGENT_SERVER_HOST", "").strip()
    port = os.getenv("AGENT_HTTP_PORT", "").strip()
    if host or port:
        return f"http://{host or '127.0.0.1'}:{port or '8766'}"
    if os.getenv("GATEWAY_RUNTIME_COLOCATED_AGENT", "").strip().lower() in {
        "1", "true", "yes", "on",
    }:
        # Gateway 与 AgentServer 同机的显式确认。
        return "http://127.0.0.1:8766"
    return None


def _routeless_base_or_raise(method: str) -> str:
    """解析 routeless 目标；缺失时抛 ``RoutelessTargetMissing``（fail-fast）。"""
    base = _default_http_base()
    if base is None:
        raise RoutelessTargetMissing(method)
    return base


def _origin_http_base(raw: Any) -> str | None:
    text = str(raw or "").strip().rstrip("/")
    if not text:
        return None
    parsed = urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def identity_from_envelope(
    envelope: E2AEnvelope,
    *,
    authorized_identity: tuple[str, str, str] | None = None,
) -> tuple[str, str, str, str, str | None]:
    """返回 ``session_id, group_id, bot_id, request_id, user_id``。"""
    params = envelope.params if isinstance(envelope.params, dict) else {}
    ctx = envelope.channel_context if isinstance(envelope.channel_context, dict) else {}
    # Web 进站把 group_id/bot_id 放在 channel_context.routing，不摊到顶层。
    # session.create 不走聊天授权，这里必须自己读 routing，否则 group 会落到
    # default，企业版按组织准入的 scope 匹配不上，创建对话直接失败。
    routed = web_routing_identity(ctx)
    request_id = _first_text(envelope.request_id)
    user_id = _first_text(
        envelope.user_id,
        params.get("user_id"),
        _from_maps("user_id", params, ctx),
        routed.get("user_id"),
    ) or None
    group_id = (
        _from_maps("group_id", params, ctx)
        or routed.get("group_id")
        or _first_text(envelope.chat_id)
    )
    bot_id = _from_maps("bot_id", params, ctx) or routed.get("bot_id")
    if not bot_id:
        bot_id = _from_maps("app_id", params, ctx)
    if not bot_id and isinstance(envelope.agent_ref, dict):
        bot_id = _first_text(
            envelope.agent_ref.get("bot_id"),
            envelope.agent_ref.get("agent_id"),
            envelope.agent_ref.get("id"),
        )
    if not bot_id:
        bot_id = _first_text(envelope.agent_id)
    # 如果 envelope 没带 group_id/bot_id/user_id，用默认值 route 到 wildcard scope
    if not user_id:
        user_id = "default"
    if not group_id:
        group_id = "default"
    if not bot_id:
        bot_id = "default"
    # 企业模式所有会话入口共用可信三元组；params/agent_ref 不能改变路由租户。
    from agent_gateway.enterprise.edition import is_enterprise
    from agent_gateway.extensions.runtime_management_extension.invoke_ids import (
        routing_triple_from_envelope,
    )

    if is_enterprise():
        group_id, bot_id, user_id = (
            authorized_identity
            if authorized_identity is not None
            else routing_triple_from_envelope(envelope)
        )
        if not all((group_id, bot_id, user_id)):
            raise FatalRouteError("Agent routing identity is required", code="FORBIDDEN")
    # 授权身份必须在合成 session key 前生效，不能仅覆盖最终路由参数。
    elif authorized_identity is not None:
        group_id, bot_id, user_id = authorized_identity
    session_id = _first_text(envelope.session_id, params.get("session_id"))
    if not session_id and group_id and bot_id:
        session_id = f"{group_id}:{bot_id}:{user_id or '_'}"
    if not (session_id and group_id and bot_id and request_id):
        raise FatalRouteError(
            "route requires session_id/group_id/bot_id/request_id on envelope",
            code="VALIDATION",
        )
    return session_id, group_id, bot_id, request_id, user_id


def _is_http_retryable(exc: BaseException) -> bool:
    return isinstance(
        exc,
        (httpx.RequestError, httpx.HTTPStatusError, OSError, TimeoutError, asyncio.TimeoutError),
    )


# Only retry an ambiguous business operation if the transport never sent it.
_UNSENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)

# 服务端明确表示「本轮未处理」的状态码：限流与网关层不可用，请求本身没有执行。
# 这类响应重发是安全的，不能和 ReadError（可能已执行）混为一谈。
_SERVER_DID_NOT_RUN_STATUS = frozenset({429, 503, 504})

# 读类方法没有副作用，响应丢失后重发是可接受的。
_IDEMPOTENT_RESEND_METHODS = frozenset(
    {
        "session.list",
        "session.get_metadata",
        "session.archived.list",
        "history.get",
        "history.list_turns",
        "chat.resume",
        "skills.list",
        "skills.installed",
        "agents.list",
        "agents.get",
        "mcp.list",
        "mcp.server.list",
        "project.list",
        "project.info",
        "team.list",
        "team.get",
        "team.members.list",
        "team.quota.get",
    }
)


def _server_skipped_this_request(exc: BaseException) -> bool:
    """服务端明确未执行这条请求（限流 / 网关层不可用）。"""
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response is not None
        and exc.response.status_code in _SERVER_DID_NOT_RUN_STATUS
    )


def _may_resend(exc: BaseException, method: str) -> bool:
    """能否把同一个业务信封重发到另一个 Pod。

    分三档：
    1. 确认未送达（建连失败）—— 任何方法都可重发；
    2. 服务端明确未执行（429/503/504）—— 任何方法都可重发；
    3. 读类方法 —— 无副作用，可重发。
    其余（尤其是 ReadError/ReadTimeout 对应的非幂等方法）一律不重发。
    """
    if isinstance(exc, _UNSENT_ERRORS):
        return True
    if _server_skipped_this_request(exc):
        return True
    return str(method or "") in _IDEMPOTENT_RESEND_METHODS


@dataclass(frozen=True)
class _RpcOrigin:
    base_url: str
    expires_at: float


@dataclass
class _StreamKeepalive:
    task: asyncio.Task[None]
    users: int = 1


@dataclass
class _BusyHoldState:
    key: tuple[str, str, str, str | None]
    expires_at: float  # time.monotonic() deadline


class DelegatedRouter(SouthboundAgentClient):
    """查 Runtime Manager 路由，再用 HTTP 客户端把信封发到对应 Pod。"""

    agent_client_mode = "runtime"
    shared_directory_layout = False

    def __init__(
        self,
        *,
        route_client: RuntimeSessionRouteClient | None = None,
        link_profile: LinkProfile | None = None,
        authorize: Callable[[E2AEnvelope], Awaitable[tuple[str, str, str] | None]],
        prepare_envelope: Callable[[E2AEnvelope], Any],
        http_factory: Callable[..., HttpSseConnection],
        http_client: HttpSseConnection | None = None,
        touch_interval_seconds: float = _TOUCH_INTERVAL_SECONDS,
        route_attempts: int = _ROUTE_ATTEMPTS,
    ) -> None:
        self._route = route_client or RuntimeSessionRouteClient(link_profile=link_profile)
        self._target_control: TargetControl = RuntimeTargetControl(self._route)
        self._owns_route = route_client is None
        self._authorize = authorize
        self._prepare_envelope = prepare_envelope
        self._http = http_client if http_client is not None else http_factory()
        self._owns_http = http_client is None
        self._touch_interval_seconds = max(0.0, float(touch_interval_seconds))
        self._route_attempts = max(1, int(route_attempts))
        self._connected = False
        self._on_server_push: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self._push_pool = EndpointPushPool(lambda: http_factory(retry_push_connect=False))
        self._pod_clients = self._push_pool.clients  # compatibility with readiness observers
        self._rpc_origins: OrderedDict[tuple[str, str], _RpcOrigin] = OrderedDict()
        self._last_rebind_warn = 0.0   # rebind 降级告警节流（滚动期旧 runtime 404 防刷屏）
        # session_id → active stream tokens and their AgentServer URLs.
        # 长工具无 chunk 时
        # Runtime 亲和可能过期；interrupt 多播时带上这里，避免杀错 Pod。
        self._session_stream_bases: dict[str, dict[object, str]] = {}
        self._stream_keepalives: dict[tuple[str, str, str, str | None], _StreamKeepalive] = {}
        # Enterprise team short streams end with ``processing_status_deferred``
        # while AS keeps running on a background waiter. Hold one extra keepalive
        # user per session so Runtime affinity (1 session slot) survives until
        # the team round actually finishes. Personal / ordinary chat never set this.
        self._busy_holds: dict[str, _BusyHoldState] = {}
        self._busy_hold_max_seconds = float(_BUSY_HOLD_MAX_SECONDS)

    def set_server_push_handler(
        self, handler: Callable[[dict[str, Any]], Awaitable[None]] | None
    ) -> None:
        self._on_server_push = handler

    def _prune_rpc_origins(self, now: float) -> None:
        while self._rpc_origins:
            oldest = next(iter(self._rpc_origins.values()))
            if oldest.expires_at > now:
                break
            self._rpc_origins.popitem(last=False)

    def _remember_rpc_origin(self, key: tuple[str, str], base_url: str) -> _RpcOrigin:
        now = time.monotonic()
        self._prune_rpc_origins(now)
        origin = _RpcOrigin(base_url, now + _RPC_ORIGIN_TTL_SECONDS)
        self._rpc_origins[key] = origin
        self._rpc_origins.move_to_end(key)
        if len(self._rpc_origins) > _MAX_RPC_ORIGINS:
            self._rpc_origins.popitem(last=False)
        return origin

    async def _handle_pod_push(self, base_url: str, wire: dict[str, Any]) -> None:
        from e2a.wire_codec import parse_agent_server_wire_chunk

        handler = self._on_server_push
        if handler is None:
            return
        chunk = parse_agent_server_wire_chunk(wire)
        payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        rpc = payload.get("jsonrpc", payload)
        key = None
        origin = None
        if isinstance(rpc, dict) and rpc.get("id") is not None and rpc.get("method"):
            # session_id 与读取侧（acp.tool_response 分支）同口径：先取推送
            # wire 顶层，缺失时回退 payload（部分 Pod 推送帧不带顶层键）。
            key = (
                _first_text(wire.get("session_id"), payload.get("session_id")),
                str(rpc["id"]),
            )
            origin = self._remember_rpc_origin(key, base_url)
        try:
            await handler(wire)
        except BaseException:
            if key is not None and self._rpc_origins.get(key) is origin:
                self._rpc_origins.pop(key, None)
            raise

    async def _ensure_pod_push(self, base_url: str) -> None:
        if self._on_server_push is None:
            return
        self._ensure_connected()
        await self._push_pool.ensure(base_url, lambda wire: self._handle_pod_push(base_url, wire))


    async def connect(self, uri: str) -> None:
        _ = uri
        self._connected = True
        self._push_pool.start()

    def set_or_update_server_config(
        self,
        *,
        config: dict[str, Any],
        env: dict[str, str] | None = None,
    ) -> None:
        """develop 的客户端接口要求实现这个方法。runtime 客户端不缓存这份配置。"""
        _ = config, env

    @property
    def server_ready(self) -> bool:
        """传输可用：Gateway 能往 Runtime 发请求。

        对动态路由器来说，"连接上了"不等于"已连到某个 Pod"，所以这里只表示
        客户端已就绪可以发起 route，具体 Pod 建连按需进行。
        """
        return self._connected

    @property
    def agent_ready(self) -> bool:
        """Agent 可执行：至少有一个 Pod 的推流通道已连上。

        与 ``WebSocketConnection.agent_ready`` 语义对齐。动态路由器没有
        唯一目标 Pod，因此这里表示"本网关至少握有一个可执行 Pod"，不代表
        **当前会话**已经落在可执行 Pod 上——会话级就绪要靠 route 结果。
        """
        if not self._connected:
            return False
        return bool(self._pod_clients)

    async def disconnect(self) -> None:
        self._connected = False
        self._busy_holds.clear()
        keepalives = [state.task for state in self._stream_keepalives.values()]
        self._stream_keepalives.clear()
        for task in keepalives:
            task.cancel()
        if keepalives:
            await asyncio.gather(*keepalives, return_exceptions=True)
        await self._push_pool.close()
        self._rpc_origins.clear()
        if self._owns_http:
            try:
                await self._http.disconnect()
            except Exception as exc:
                logger.warning("Failed to disconnect HTTP client: %s", exc)
        if self._owns_route:
            try:
                await self._route.aclose()
            except Exception as exc:
                logger.warning("Failed to close route client: %s", exc)

    def _ensure_connected(self) -> None:
        if not self._connected:
            raise RuntimeError("client not connected")

    def _heartbeat_response(self, envelope: E2AEnvelope) -> AgentResponse:
        return AgentResponse(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or "web"),
            ok=True,
            payload={},
        )

    async def _send_request_native(
        self, envelope: E2AEnvelope, *, timeout: float | None = None,
    ) -> AgentResponse:
        self._ensure_connected()
        authorized_identity = await self._authorize(envelope)
        if envelope.method == "acp.tool_response":
            params = envelope.params or {}
            key = (
                _first_text(envelope.session_id, params.get("session_id")),
                str(params["jsonrpc_id"]) if params.get("jsonrpc_id") is not None else "",
            )
            now = time.monotonic()
            origin = self._rpc_origins.pop(key, None)
            self._prune_rpc_origins(now)
            if origin is None and key[1]:
                # Only use the legacy fallback when one side lacks a session ID.
                # A stale/evicted reply with an explicit session must not consume
                # an unrelated session's remaining origin with the same RPC ID.
                matches = [candidate for candidate in self._rpc_origins if candidate[1] == key[1]]
                if len(matches) > 1:
                    # JSON-RPC IDs are only unique within their session. An ambiguous
                    # reply must not pick an arbitrary tenant or drop another session.
                    logger.error(
                        "[RuntimeRouted] reverse RPC origin ambiguous: "
                        "jsonrpc_id=%s candidates=%s",
                        key[1],
                        sorted(self._rpc_origins[c].base_url for c in matches),
                    )
                    raise RuntimeError(
                        "Reverse RPC origin Pod is ambiguous: "
                        f"jsonrpc_id={key[1]} candidates={len(matches)}"
                    )
                if matches and not (key[0] and matches[0][0]):
                    origin = self._rpc_origins.pop(matches[0])
            if origin is None or origin.expires_at <= now:
                raise RuntimeError("Reverse RPC origin Pod is unavailable")
            return await self._http.send_request(
                envelope, base_url=origin.base_url, timeout=timeout,
            )
        if _is_heartbeat_envelope(envelope):
            return self._heartbeat_response(envelope)
        # 对齐旧 RuntimeManagement：发 Agent 前补齐并 MD5 service/agent/workspace。
        self._prepare_envelope(envelope)
        if _is_routeless_envelope(envelope):
            base_url = _routeless_base_or_raise(envelope.method)
            try:
                return await self._http.send_request(
                    envelope, base_url=base_url, timeout=timeout,
                )
            except Exception as exc:  # noqa: BLE001
                # routeless 管理请求没有重路由兜底：5xx/429 原始 httpx 异常
                # 不穿透到 web 层，转成 ok=False 信封（与开源 base_url=None
                # 路径的 _response_json 行为一致）。
                logger.warning(
                    "[RuntimeRouted] routeless request failed: method=%s err=%s",
                    envelope.method,
                    exc,
                )
                return AgentResponse(
                    request_id=str(envelope.request_id or ""),
                    channel_id=str(envelope.channel or "web"),
                    ok=False,
                    payload={"error": str(exc), "code": "ROUTELESS_HTTP_ERROR"},
                )
        session_id, group_id, bot_id, request_id, user_id = identity_from_envelope(
            envelope, authorized_identity=authorized_identity,
        )
        if _is_interrupt_envelope(envelope):
            return await self._send_interrupt_fanout(
                envelope,
                session_id=session_id,
                group_id=group_id,
                bot_id=bot_id,
                request_id=request_id,
                user_id=user_id,
                timeout=timeout,
            )
        base_url, route_id = await self._route_with_retry(
            session_id=session_id,
            group_id=group_id,
            bot_id=bot_id,
            request_id=request_id,
            user_id=user_id,
        )
        # 建推送通道是「发送前」动作：它失败时业务请求还没发出，可以安全重试，
        # 因此放在同一个 except 之外，避免被下面的「可能已执行」门禁误拦。
        await self._ensure_pod_push(base_url)
        try:
            result = await self._http.send_request(
                envelope, base_url=base_url, timeout=timeout,
            )
        except Exception as exc:
            if not _is_http_retryable(exc):
                raise
            if not _may_resend(exc, str(envelope.method or "")):
                # 请求可能已被 Pod 执行，只是响应丢了（ReadError/ReadTimeout/5xx）。
                # 对 session.create、session.rename、command.* 这类方法重发会造成
                # 重复创建/重复执行，宁可把错误交给调用方重试（由人决定）。
                logger.warning(
                    "[RuntimeRouted] unary http failed but NOT resent "
                    "(may have executed): method=%s session=%s err=%s",
                    envelope.method,
                    session_id,
                    exc,
                )
                raise
            logger.warning(
                "[RuntimeRouted] unary http failed, re-route: session=%s err=%s",
                session_id,
                exc,
            )
            base_url, route_id = await self._route_with_retry(
                session_id=session_id,
                group_id=group_id,
                bot_id=bot_id,
                request_id=uuid.uuid4().hex,
                user_id=user_id,
            )
            await self._ensure_pod_push(base_url)
            result = await self._http.send_request(
                envelope, base_url=base_url, timeout=timeout,
            )
        await self._touch_quiet(session_id, route_id)
        await self._rebind_after_create(envelope, result, session_id)
        return result

    async def _rebind_after_create(
        self, envelope: E2AEnvelope, result: AgentResponse, session_id: str,
    ) -> None:
        """session.create 响应返回上层之前，把临时路由 key 原子改绑为真实 id。

        修复（runtime 侧 2026-09-session-create-rebind）：create 以临时 key
        （sess_*/webhttp_*/身份组合串）route 占槽，真实 id 首条 chat.send 会二次
        占槽（双计数）且可能落别的 Pod（亲和断裂）。本方法在 ``send_request``
        返回前 await——**时序保证**：客户端拿到真实 id 时改绑已完成，chat.send
        不可能抢先。

        - 响应 ok 且带真实 id：rebind(临时 key → 真实 id)，亲和钉在 create
          实际服务的 Pod；
        - 响应 ok 但解析不到真实 id：不改绑也不驱逐（字段名/嵌套漂移≠创建
          失败）——驱逐会把刚创建成功的会话当失败逐出，下一条 chat.send
          重新占槽、亲和断裂；临时 key 留给 session_ttl 过期；
        - 响应失败：rebind(临时 key → 空) 驱逐，立即释放槽位（不等 session_ttl）；
        - 失败/超时一律降级（warning 节流 + 照常返回响应）＝旧行为；旧 runtime
          （无 /api/session/rebind 端点）同走降级，滚动期不阻塞 create。
        """
        if str(envelope.method or "") != "session.create":
            return
        payload = result.payload if isinstance(result.payload, dict) else {}
        if result.ok:
            real = str(payload.get("session_id") or payload.get("sessionId") or "").strip()
            if not real:
                logger.warning(
                    "[RuntimeRouted] session.create ok but no session_id in payload, "
                    "skip rebind (keep temp key until session_ttl): session=%s "
                    "payload_keys=%s",
                    session_id,
                    sorted(payload.keys()),
                )
                return
        else:
            real = ""
        if real and real == session_id:
            return
        try:
            action = await asyncio.wait_for(
                self._route.rebind(
                    from_session_id=session_id,
                    to_session_id=real or None,
                    request_id=uuid.uuid4().hex,
                ),
                timeout=_rebind_timeout(),
            )
            logger.info(
                "[RuntimeRouted] session.create rebind: from=%s to=%s action=%s",
                session_id,
                real or "(evict)",
                action,
            )
        except Exception as exc:  # noqa: BLE001 - 降级=现状（临时 key 等 TTL 过期）
            now = time.monotonic()
            if now - self._last_rebind_warn >= 60.0:
                self._last_rebind_warn = now
                logger.warning(
                    "[RuntimeRouted] session.create rebind failed (degraded, "
                    "temp key expires via session_ttl): %s",
                    exc,
                )
            else:
                logger.debug(
                    "[RuntimeRouted] session.create rebind failed: %s", exc,
                )

    async def _send_request_stream_native(
        self, envelope: E2AEnvelope
    ) -> AsyncIterator[AgentResponseChunk]:
        self._ensure_connected()
        try:
            authorized_identity = await self._authorize(envelope)
        except asyncio.CancelledError as exc:
            _mark_undispatched(envelope, exc)
            raise
        if _is_heartbeat_envelope(envelope):
            yield AgentResponseChunk(
                request_id=str(envelope.request_id or ""),
                channel_id=str(envelope.channel or "web"),
                payload={},
                is_complete=True,
            )
            return
        # 对齐旧 RuntimeManagement：发 Agent 前补齐并 MD5 service/agent/workspace。
        self._prepare_envelope(envelope)
        if _is_routeless_envelope(envelope):
            base_url = _routeless_base_or_raise(str(envelope.method or ""))
            async for chunk in self._http.send_request_stream(
                envelope, base_url=base_url
            ):
                yield chunk
            return
        session_id, group_id, bot_id, request_id, user_id = identity_from_envelope(
            envelope, authorized_identity=authorized_identity,
        )
        try:
            base_url, route_id = await self._route_with_retry(
                session_id=session_id,
                group_id=group_id,
                bot_id=bot_id,
                request_id=request_id,
                user_id=user_id,
            )
        except (Exception, asyncio.CancelledError) as exc:
            _mark_undispatched(envelope, exc)
            raise
        yielded = 0
        try:
            async for chunk in self._stream_with_touch(
                envelope,
                base_url=base_url,
                session_id=session_id,
                route_id=route_id,
                group_id=group_id,
                bot_id=bot_id,
                user_id=user_id,
            ):
                yielded += 1
                yield chunk
        except Exception as exc:
            if yielded or not _is_http_retryable(exc):
                raise
            if not _may_resend(exc, str(envelope.method or "")):
                # 与 unary 同口径：首帧前失败也不证明业务没执行。ReadError/
                # ReadTimeout 可能意味着 Pod 已在跑 chat.send，重发会让同一会话
                # 执行两次（模型调用成本翻倍、产生重复副作用）。
                logger.warning(
                    "[RuntimeRouted] stream http failed but NOT resent "
                    "(may have executed): method=%s session=%s err=%s",
                    envelope.method,
                    session_id,
                    exc,
                )
                raise
            logger.warning(
                "[RuntimeRouted] stream http failed before first chunk, re-route: session=%s err=%s",
                session_id,
                exc,
            )
            # 重试复用同一 envelope/request_id：上一次尝试的生成器 finally 已把
            # 该 rid 标记「已取消」（TTL 2s），不清掉的话重试流的全部 chunk 会
            # 被 _should_drop_stream_chunk 当残余帧丢弃——前端只看到空完成。
            await self._http.clear_stream_cancelled(str(envelope.request_id or ""))
            base_url, route_id = await self._route_with_retry(
                session_id=session_id,
                group_id=group_id,
                bot_id=bot_id,
                request_id=uuid.uuid4().hex,
                user_id=user_id,
            )
            async for chunk in self._stream_with_touch(
                envelope,
                base_url=base_url,
                session_id=session_id,
                route_id=route_id,
                group_id=group_id,
                bot_id=bot_id,
                user_id=user_id,
            ):
                yield chunk
        finally:
            await self._touch_quiet(session_id, route_id)

    async def _stream_with_touch(
        self,
        envelope: E2AEnvelope,
        *,
        base_url: str,
        session_id: str,
        route_id: str,
        group_id: str,
        bot_id: str,
        user_id: str | None,
    ) -> AsyncIterator[AgentResponseChunk]:
        """推流并独立保活 Runtime 亲和。

        长工具（如 ``uv pip``）可能数分钟无 stream chunk；若只在收到 chunk 时
        touch，亲和会静默过期，随后 ``chat.interrupt`` 会 route 到别的 Pod，
        杀不到真正在跑的 bash。后台任务按 ``_touch_interval_seconds`` 周期 touch。
        """
        await self._ensure_pod_push(base_url)
        stream_token = object()
        streams = self._session_stream_bases.setdefault(session_id, {})
        streams[stream_token] = base_url
        key = (session_id, group_id, bot_id, user_id)
        keepalive = None
        if self._touch_interval_seconds > 0:
            keepalive = self._acquire_stream_keepalive(
                key, route_id=route_id, base_url=base_url, task_name="runtime-stream-keepalive",
            )
        try:
            async for chunk in self._http.send_request_stream(envelope, base_url=base_url):
                payload = getattr(chunk, "payload", None)
                if (
                    isinstance(payload, dict)
                    and payload.get("event_type") == "chat.processing_status_deferred"
                ):
                    # Team short stream: keep the same session slot occupied while
                    # the background team producer continues (leader or members).
                    self.hold_busy_session_affinity(
                        session_id=session_id,
                        route_id=route_id,
                        base_url=base_url,
                        group_id=group_id,
                        bot_id=bot_id,
                        user_id=user_id,
                    )
                yield chunk
        finally:
            streams.pop(stream_token, None)
            if not streams:
                self._session_stream_bases.pop(session_id, None)
            if keepalive is not None:
                await self._release_stream_keepalive(key, keepalive)

    def _acquire_stream_keepalive(
        self, key: tuple[str, str, str, str | None], route_id: str, base_url: str, task_name: str,
    ) -> _StreamKeepalive:
        keepalive = self._stream_keepalives.get(key)
        if keepalive is None:
            task = asyncio.create_task(self._keep_stream_affinity(key, route_id, base_url), name=task_name)
            keepalive = self._stream_keepalives[key] = _StreamKeepalive(task)
        else:
            keepalive.users += 1
        return keepalive

    async def _release_stream_keepalive(
        self, key: tuple[str, str, str, str | None], keepalive: _StreamKeepalive,
    ) -> int:
        keepalive.users -= 1
        remaining = keepalive.users
        if remaining > 0:
            return remaining
        if self._stream_keepalives.get(key) is keepalive:
            self._stream_keepalives.pop(key, None)
        # Timeout can call release from inside the keepalive task itself.
        # Cancelling/awaiting the current task recurses on runner shutdown.
        if asyncio.current_task() is not keepalive.task:
            keepalive.task.cancel()
            await asyncio.gather(keepalive.task, return_exceptions=True)
        return remaining

    def hold_busy_session_affinity(
        self,
        *,
        session_id: str,
        route_id: str,
        base_url: str,
        group_id: str,
        bot_id: str,
        user_id: str | None,
    ) -> None:
        """Keep Runtime session affinity after a team deferred short stream ends.

        Per ``session_id``: leader/member work share one chat session, so this
        adds at most one extra keepalive user (still one SM session slot).
        A later deferred on the same session only refreshes the hold deadline.
        No-op when touch is disabled. Ordinary enterprise chat never emits
        ``processing_status_deferred``, so it never enters this path.
        """
        if self._touch_interval_seconds <= 0:
            return
        sid = str(session_id or "").strip()
        if not sid:
            return
        expires_at = time.monotonic() + max(0.0, self._busy_hold_max_seconds)
        existing = self._busy_holds.get(sid)
        if existing is not None:
            existing.expires_at = expires_at
            logger.debug(
                "[RuntimeRouted] team busy affinity hold refreshed: session=%s",
                sid,
            )
            return
        # Same key shape as ``_stream_with_touch`` so we bump that keepalive
        # instead of starting a second touch loop for one session slot.
        key = (session_id, group_id, bot_id, user_id)
        keepalive = self._acquire_stream_keepalive(
            key, route_id=route_id, base_url=base_url, task_name="runtime-team-busy-keepalive",
        )
        self._busy_holds[sid] = _BusyHoldState(key=key, expires_at=expires_at)
        logger.info(
            "[RuntimeRouted] team busy affinity hold: session=%s users=%s ttl=%.0fs",
            sid,
            keepalive.users,
            self._busy_hold_max_seconds,
        )

    async def release_busy_session_affinity(self, session_id: str) -> None:
        """Drop the deferred-stream busy hold for ``session_id`` (idempotent)."""
        sid = str(session_id or "").strip()
        if not sid:
            return
        hold = self._busy_holds.pop(sid, None)
        if hold is None:
            return
        key = hold.key
        keepalive = self._stream_keepalives.get(key)
        if keepalive is None:
            logger.info(
                "[RuntimeRouted] team busy affinity release (no keepalive): session=%s",
                sid,
            )
            return
        remaining = await self._release_stream_keepalive(key, keepalive)
        logger.info("[RuntimeRouted] team busy affinity release: session=%s users=%s", sid, remaining)

    async def _keep_stream_affinity(
        self, key: tuple[str, str, str, str | None], route_id: str, base_url: str,
    ) -> None:
        session_id, group_id, bot_id, user_id = key
        failures = 0
        while True:
            shift = min(failures, _KEEPALIVE_MAX_BACKOFF_SHIFT)
            await asyncio.sleep(self._touch_interval_seconds * 2**shift)
            hold = self._busy_holds.get(session_id)
            if hold is not None and hold.key == key and time.monotonic() >= hold.expires_at:
                logger.warning(
                    "[RuntimeRouted] team busy affinity hold timed out: session=%s",
                    session_id,
                )
                await self.release_busy_session_affinity(session_id)
                # Hold-only keepalive exits here; shared stream keepalives continue.
                if self._stream_keepalives.get(key) is None:
                    return
            if await self._touch_quiet(session_id, route_id) is True:
                failures = 0
                continue
            failures += 1
            # A route result alone does not prove touch recovered. Keep backing off
            # until a touch succeeds; never stop probing a long-running stream.
            new_route_id = await self._restore_stream_affinity(
                session_id=session_id,
                group_id=group_id,
                bot_id=bot_id,
                user_id=user_id,
                stream_base_url=base_url,
            )
            if new_route_id:
                route_id = new_route_id

    async def _restore_stream_affinity(
        self,
        *,
        session_id: str,
        group_id: str,
        bot_id: str,
        user_id: str | None,
        stream_base_url: str,
    ) -> str | None:
        """touch 失效后重新 route，尽量让亲和表重新指向当前仍在推流的 Pod。

        Runtime 无「钉死指定 Pod」API 时，新 route 可能漂到别的 Pod；此时仍记录
        警告，并依赖 ``_session_stream_bases`` + interrupt 多播杀到真正跑任务的机器。
        返回可用于后续 touch 的 ``route_id``；失败返回 ``None``。
        """
        try:
            new_base, new_route_id = await self._route_with_retry(
                session_id=session_id,
                group_id=group_id,
                bot_id=bot_id,
                request_id=uuid.uuid4().hex,
                user_id=user_id,
            )
        except Exception as exc:  # noqa: BLE001 - 亲和恢复失败不打断推流
            logger.warning(
                "[RuntimeRouted] affinity restore failed: session=%s stream_base=%s err=%s",
                session_id,
                stream_base_url,
                exc,
            )
            return None
        if new_base != stream_base_url:
            logger.warning(
                "[RuntimeRouted] affinity restore drifted: session=%s "
                "stream_base=%s routed_base=%s — interrupt will fan out",
                session_id,
                stream_base_url,
                new_base,
            )
        else:
            logger.info(
                "[RuntimeRouted] affinity restored to stream pod: session=%s base=%s",
                session_id,
                stream_base_url,
            )
        return new_route_id

    async def _interrupt_target_bases(self, session_id: str, routed_base: str) -> list[str]:
        """interrupt 目标顺序：推流中的 Pod → route 结果 → 本 GW 已连接的其它 Pod。"""
        ordered: list[str] = []
        streams = self._session_stream_bases.get(session_id, {})
        for candidate in (*reversed(streams.values()), routed_base):
            text = (candidate or "").strip()
            if text and text not in ordered:
                ordered.append(text)
        pooled = await self._push_pool.endpoints()
        for base in pooled:
            if base and base not in ordered:
                ordered.append(base)
        return ordered

    async def _send_interrupt_fanout(
        self,
        envelope: E2AEnvelope,
        *,
        session_id: str,
        group_id: str,
        bot_id: str,
        request_id: str,
        user_id: str | None,
        timeout: float | None = None,
    ) -> AgentResponse:
        response: AgentResponse | None = None
        native_result: Cancelled | AlreadyTerminal | CancelNotFound | Rejected | None = None
        native_exception: Exception | None = None
        native_task: asyncio.Task[Cancelled | AlreadyTerminal | CancelNotFound | Rejected] | None = None
        source_params = dict(envelope.params) if isinstance(envelope.params, Mapping) else {}
        initial_run_id = source_params.get("run_id")
        if not _is_cancel_intent(envelope):
            # Pause, resume, supplement and organization stop keep their plain
            # native fan-out and never become a cancel business event.
            return await self._send_interrupt_fanout_native(
                envelope, session_id=session_id, group_id=group_id, bot_id=bot_id,
                request_id=request_id, user_id=user_id, timeout=timeout,
            )
        if initial_run_id is not None and not isinstance(initial_run_id, str):
            return AgentResponse(
                request_id=str(envelope.request_id or request_id),
                channel_id=str(envelope.channel or "web"), ok=False,
                payload={"code": "INVALID_ARGUMENT", "error": "cancel run_id must be text"},
            )
        initial_reason_raw = source_params.get("reason")
        if initial_reason_raw is not None and not isinstance(initial_reason_raw, str):
            return AgentResponse(
                request_id=str(envelope.request_id or request_id),
                channel_id=str(envelope.channel or "web"), ok=False,
                payload={"code": "INVALID_ARGUMENT", "error": "cancel reason must be text"},
            )
        initial_reason = initial_reason_raw or ""

        async def execute_native(
            value: CancelInput,
        ) -> Cancelled | AlreadyTerminal | CancelNotFound | Rejected:
            nonlocal response, native_exception
            run_id = value.run_id
            reason = value.reason
            if run_id is not None and not isinstance(run_id, str):
                return Rejected("INVALID_ARGUMENT", "cancel run_id must be text")
            if not isinstance(reason, str):
                return Rejected("INVALID_ARGUMENT", "cancel reason must be text")
            if initial_run_id is not None and run_id is None:
                return Rejected("FORBIDDEN", "a targeted cancel cannot widen to the whole session")
            current = envelope
            try:
                if run_id != initial_run_id or reason != initial_reason:
                    params = deepcopy(source_params)
                    if run_id != initial_run_id:
                        if run_id is not None:
                            params["run_id"] = run_id
                        else:
                            params.pop("run_id", None)
                    if reason != initial_reason:
                        params["reason"] = reason
                    current = replace(envelope, params=params)
                response = await self._send_interrupt_fanout_native(
                    current, session_id=session_id,
                    group_id=group_id, bot_id=bot_id, request_id=request_id,
                    user_id=user_id, timeout=timeout,
                )
                native_exception = None
            except Exception as exc:
                native_exception = exc
                logger.warning(
                    "[RuntimeRouted] interrupt failed: session=%s err=%s",
                    current.session_id or session_id,
                    exc,
                )
                code = str(getattr(exc, "code", None) or "CANCEL_FAILED")
                return Rejected(code, str(exc))
            payload = response.payload if isinstance(response.payload, dict) else {}
            if not response.ok or payload.get("success") is False:
                return Rejected(str(payload.get("code") or "CANCEL_REJECTED"), str(payload.get("error") or "cancel rejected"))
            if payload.get("already_terminal"):
                return AlreadyTerminal(run_id)
            if payload.get("not_found"):
                return CancelNotFound(run_id)
            return Cancelled(({"session_id": session_id, "run_id": run_id},))

        async def native(
            value: CancelInput,
        ) -> Cancelled | AlreadyTerminal | CancelNotFound | Rejected:
            nonlocal native_result, native_task
            if native_task is None:
                # ``ops.gateway.cancel`` bypasses the runtime result cache, so
                # every re-entrant caller shares the first cancel fan-out.
                native_task = asyncio.ensure_future(execute_native(value))
                native_task.add_done_callback(_consume_task_exception)
            native_result = await asyncio.shield(native_task)
            return native_result

        principal = str(user_id or "").strip() or None
        operation_context = _CancelOperationContext.from_params(source_params)
        context = BusinessContext(
            protocol=str(envelope.channel or "e2a"), phase="southbound_cancel",
            principal_id=principal, tenant_id=group_id or None, session_id=session_id,
            provenance="transport" if principal else "anonymous",
            attributes=operation_context.as_attributes(),
        )
        result = await invoke_business(
            "gateway.southbound_cancel",
            CancelInput(context, source="delegated_router", run_id=initial_run_id,
                        request_id=str(envelope.request_id or request_id), reason=initial_reason),
            native,
        )
        if response is not None and result is native_result:
            return response
        if not isinstance(result, (Cancelled, AlreadyTerminal, CancelNotFound, Rejected)):
            result = Rejected("INVALID_ARGUMENT", "unsupported cancel result")
        if isinstance(result, Rejected):
            if native_exception is not None and result is native_result:
                raise native_exception
            return AgentResponse(request_id=str(envelope.request_id or request_id), channel_id=str(envelope.channel or "web"),
                                 ok=False, payload={"code": result.code, "error": result.message})
        payload = {"event_type": "chat.interrupt_result", "success": True, "session_id": session_id}
        if isinstance(result, AlreadyTerminal):
            payload["already_terminal"] = True
        elif isinstance(result, CancelNotFound):
            payload["not_found"] = True
        else:
            targets = result.targets
            if not isinstance(targets, (list, tuple)) or not all(
                isinstance(target, Mapping) for target in targets
            ):
                return AgentResponse(
                    request_id=str(envelope.request_id or request_id),
                    channel_id=str(envelope.channel or "web"), ok=False,
                    payload={"code": "INVALID_ARGUMENT", "error": "invalid cancel targets"},
                )
            payload["cancelled_runs"] = [dict(target) for target in targets]
        verdict = response.payload if response is not None and isinstance(response.payload, Mapping) else {}
        for key in ("intent", "target_request_id", "stop_confirmed", "work_stopped", "outcome",
                    "message", "has_active_task", "resumable", "cancelled_tools"):
            if key in verdict:
                payload[key] = verdict[key]
        return AgentResponse(request_id=str(envelope.request_id or request_id), channel_id=str(envelope.channel or "web"),
                             ok=True, payload=payload)

    async def _send_interrupt_fanout_native(
        self,
        envelope: E2AEnvelope,
        *,
        session_id: str,
        group_id: str,
        bot_id: str,
        request_id: str,
        user_id: str | None,
        timeout: float | None = None,
    ) -> AgentResponse:
        """先按 session route 打一枪，再对其它已连接 AgentServer 多播（幂等 no-op）。"""
        base_url, route_id = await self._route_with_retry(
            session_id=session_id,
            group_id=group_id,
            bot_id=bot_id,
            request_id=request_id,
            user_id=user_id,
        )
        targets = await self._interrupt_target_bases(session_id, base_url)
        logger.info(
            "[RuntimeRouted] interrupt fanout: session=%s targets=%s",
            session_id,
            targets,
        )
        primary: AgentResponse | None = None
        last_error: Exception | None = None
        for target in targets:
            try:
                await self._ensure_pod_push(target)
                result = await self._http.send_request(
                    envelope, base_url=target, timeout=timeout,
                )
            except Exception as exc:  # noqa: BLE001 - 单 Pod 失败继续打其它
                last_error = exc
                logger.warning(
                    "[RuntimeRouted] interrupt to %s failed: session=%s err=%s",
                    target,
                    session_id,
                    exc,
                )
                continue
            payload = result.payload if isinstance(result.payload, dict) else {}
            logger.info(
                "[RuntimeRouted] interrupt to %s: session=%s ok=%s killed=%s "
                "event=%s",
                target,
                session_id,
                result.ok,
                payload.get("killed"),
                payload.get("event_type"),
            )
            if primary is None:
                primary = result
            # 已有明确杀进程计数则不必再扫（其余 Pod 无会话会 no-op，但可省 RTT）
            killed = payload.get("killed")
            if isinstance(killed, int) and killed > 0:
                break
            cancelled_tools = payload.get("cancelled_tools")
            if cancelled_tools:
                break
        await self._touch_quiet(session_id, route_id)
        if primary is not None:
            return primary
        if last_error is not None:
            raise last_error
        return AgentResponse(
            request_id=str(envelope.request_id or request_id),
            channel_id=str(envelope.channel or "web"),
            ok=True,
            payload={"event_type": "chat.interrupt_result", "success": True},
        )

    async def _route_with_retry(
        self,
        *,
        session_id: str,
        group_id: str,
        bot_id: str,
        request_id: str,
        user_id: str | None,
        budget_seconds: float = _ROUTE_BUDGET_SECONDS,
    ) -> tuple[str, str]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget_seconds
        budget = asyncio.timeout_at(deadline)
        last_error: RetryableRouteError | None = None
        try:
            async with budget:
                for attempt in range(1, self._route_attempts + 1):
                    try:
                        result = await self._target_control.resolve_target(TargetRequest(
                            session_id=session_id,
                            group_id=group_id,
                            bot_id=bot_id,
                            request_id=request_id,
                            user_id=user_id,
                        ))
                    except RetryableRouteError as exc:
                        last_error = exc
                        delay = exc.retry_after
                        if delay is None or delay <= 0:
                            delay = 1.0
                        # Do not retry earlier than the server requested. Return the
                        # original retryable error when we cannot afford the wait.
                        if (
                            attempt >= self._route_attempts
                            or delay > _MAX_RETRY_DELAY_SECONDS
                            or delay >= deadline - loop.time()
                        ):
                            raise
                        logger.warning(
                            "[RuntimeRouted] route retry: code=%s attempt=%s/%s sleep=%.1fs",
                            exc.code, attempt, self._route_attempts, delay,
                        )
                        await asyncio.sleep(delay)
                    else:
                        return result.target.endpoint, result.route_request_id or request_id
        except TimeoutError as exc:
            if not budget.expired():
                raise
            if last_error is not None:
                # 预算到点前服务端已经给过退避提示（retry_after），直接重抛原错误，
                # 让调用方能按服务端建议的时长退避；换成通用错误会丢掉这个信息。
                logger.warning(
                    "[RuntimeRouted] route budget exhausted (%.1fs), "
                    "re-raising last retryable error: code=%s retry_after=%s",
                    budget_seconds,
                    last_error.code,
                    last_error.retry_after,
                )
                raise last_error from exc
            raise RetryableRouteError("route deadline exceeded", code="TRANSPORT") from exc
        raise RetryableRouteError("route failed", code="TRANSPORT")

    async def _touch_quiet(self, session_id: str, request_id: str) -> bool | None:
        try:
            return await self._route.touch(session_id=session_id, request_id=request_id)
        except Exception:
            logger.warning(
                "[RuntimeRouted] touch failed: session=%s request_id=%s",
                session_id,
                request_id,
                exc_info=True,
            )
            return None

    async def list_broadcast_targets(self) -> list[str]:
        """本 Gateway 当前能打到的 Agent HTTP 根地址。"""
        bases: set[str] = set()

        def _add(raw: Any) -> None:
            origin = _origin_http_base(raw)
            if origin:
                bases.add(origin)

        try:
            _add(_default_http_base())
        except Exception:  # noqa: BLE001
            logger.debug("[RuntimeRouted] default http base unavailable", exc_info=True)
        for endpoint in await self._push_pool.endpoints():
            _add(endpoint)
        for streams in self._session_stream_bases.values():
            if isinstance(streams, dict):
                for value in streams.values():
                    _add(value)
            else:
                _add(streams)
        self._prune_rpc_origins(time.monotonic())
        for origin in self._rpc_origins.values():
            _add(getattr(origin, "base_url", origin))
        return sorted(bases)

    async def broadcast_request(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> list[AgentBroadcastResult]:
        """向所有已知 Runtime Pod 发送同一管理请求，不走 session route。"""
        targets = await self.list_broadcast_targets()
        if not targets:
            return []

        async def _send_one(target: str) -> AgentBroadcastResult:
            cloned = clone_envelope(envelope)
            try:
                prepare = getattr(self, "_prepare_envelope", None)
                if callable(prepare):
                    prepare(cloned)
                response = await self._http.send_request(
                    cloned, base_url=target, timeout=timeout,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[RuntimeRouted] broadcast to %s failed method=%s error=%s",
                    target,
                    envelope.method,
                    exc,
                )
                return AgentBroadcastResult(target=target, ok=False, error=str(exc))
            return AgentBroadcastResult(
                target=target,
                ok=bool(getattr(response, "ok", False)),
                response=response,
            )

        return list(await asyncio.gather(*[_send_one(target) for target in targets]))
