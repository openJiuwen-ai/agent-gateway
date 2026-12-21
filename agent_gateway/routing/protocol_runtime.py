# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""TUI/ACP WebSocket protocol runtime, independent of application startup."""

from __future__ import annotations

import asyncio
from collections import deque
from copy import copy, deepcopy
import inspect
import json
import logging
import time
import uuid as uuid_module
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import parse_qs, urlparse

from e2a.message import Message, Mode
from websockets.exceptions import ConnectionClosedError

from agent_gateway.channel_manager.base import BaseWebChannel
from agent_gateway.channel_manager.web.req_method_routing import (
    ROUTE_DENIED,
    ROUTE_FORWARD_UNKNOWN,
    UNKNOWN_METHOD_FORWARD,
    UnknownMethodPolicy,
    route_req_method,
)
from agent_gateway.common.request_method import parse_request_method
from agent_gateway.common.security.ws_origin import extract_handshake_request, get_header_value
from agent_gateway.common.ws_diagnostics import (
    describe_ws_exception,
    describe_ws_peer,
    format_ws_diagnostics,
)
from agent_gateway.extensions.auth.gate import GateEntry, GateRequest, UnifiedGate
from agent_gateway.routing.agent_request_timeout import (
    AGENT_SERVER_TIMEOUT_CODE,
    AGENT_SERVER_TIMEOUT_ERROR,
    coerce_client_timeout_ms,
    resolve_agent_request_timeout_seconds,
)
from agent_gateway.routing.base_ws_channel import (
    REVOKED_ACCOUNT_CODE,
    REVOKED_ACCOUNT_ERROR,
    is_revoked_account_reply,
)
from agent_gateway.routing.outbound_policy import allows_session_less_broadcast
from agent_gateway.routing.outbound_resolution import (
    REATTACH_GRACE_SECONDS,
    OutboundOutcome,
    OutboundResolution,
    TargetLevel,
    log_outbound_resolution,
)
from agent_gateway.routing.session_sharing import RoutingTarget
from agent_gateway.routing.tui_authenticator import (
    SAFE_USER_ID_RE,
    TuiDeclaredAuthenticator,
    tui_routing_scope,
)
from agent_gateway.runtime.events import TERMINAL_ERROR_EVENT_TYPES

if TYPE_CHECKING:
    from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayBridge
    from agent_gateway.transport.websocket_listener import WebSocketListener

logger = logging.getLogger("gateway")

# Keep gateway idle-finalize fallback aligned with ACP channel default.
_PROMPT_IDLE_FINALIZE_SECONDS = 3.0




_TUI_REQUEST_PREFIX = "tui-forward-"
_REQUEST_REFERENCE_FIELDS = ("request_id", "turn_request_id", "source_request_id", "target_request_id")
# Backstop for a TUI session.switch whose reply never reaches the gateway.
# MessageHandler normally answers within its own unary timeout; the margin lets
# that reply win. The fallback applies when the timeout policy sets no limit.
_TUI_SWITCH_DEADLINE_MARGIN_SECONDS = 10.0
_TUI_SWITCH_DEADLINE_FALLBACK_SECONDS = 55.0
# Answered TUI requests whose correlation is kept per socket, so follow-up
# requests and late events can still reference recent ones. Unary requests settle
# at their reply, streamed ones at their terminal event.
_TUI_ANSWERED_ORIGINS_KEPT = 256
# Events that end a streamed turn. Until one arrives the correlation must stay so
# the turn's output keeps routing; afterwards it moves to the answered window.
_TUI_STREAM_END_EVENTS = TERMINAL_ERROR_EVENT_TYPES | frozenset({"chat.final", "team.completed"})
# A TUI socket that drops mid-turn normally reconnects within seconds. Its Sessions
# and in-flight request correlations are held this long for the same user's next
# socket. Shorter than MessageHandler's 60 s disconnect cancel, so a re-attach that
# is still allowed always comes before that cancel fires.
_TUI_REATTACH_GRACE_SECONDS = REATTACH_GRACE_SECONDS
_TUI_FOREGROUND_METHODS = frozenset({
    "session.create", "session.switch", "history.get", "chat.send", "chat.resume",
})

# TUI 连接身份/作用域门禁。只接 TUI 一个入口，按决策 2 的第一步零行为变化表达；
# 放行日志用 DEBUG，避免每连接多一条 INFO（握手本身已有汇总日志）。
_TUI_DECLARED_GATE = UnifiedGate(TuiDeclaredAuthenticator(), allow_level=logging.DEBUG)


def _build_event_frame(msg) -> dict[str, Any]:
    event_name = "chat.final"
    if msg.event_type is not None:
        event_name = msg.event_type.value
    if isinstance(msg.payload, dict):
        payload = {**msg.payload}
        payload.setdefault("session_id", msg.session_id)
    else:
        payload = {"session_id": msg.session_id, "content": str(msg.payload or "")}
    frame = {"type": "event", "event": event_name, "payload": payload}
    if msg.channel_id == "acp":
        frame["id"] = msg.id
    return frame


@dataclass
class RouteConfig:
    """单条路由的配置（/acp, /cli 等）。"""

    path: str
    channel_id: str
    forward_methods: frozenset[str] = frozenset()
    forward_no_local_handler_methods: frozenset[str] = frozenset()
    local_handlers: dict[str, Callable[..., Awaitable[None]]] = field(default_factory=dict)
    #: 未登记方法的显式策略；ACP/TUI 声明为透传，环境变量只做全局回滚。
    unknown_method: UnknownMethodPolicy = UNKNOWN_METHOD_FORWARD
    inbound_interceptor: Callable[..., Awaitable[bool]] | None = None
    outbound_interceptor: Callable[..., Awaitable[bool]] | None = None
    cleanup_handler: Callable[..., Any] | None = None
    disconnect_handler: Callable[..., Any] | None = None
    session_bind_handler: Callable[..., Any] | None = None
    # V2: 委托 ws 注册的外部 Channel（如 tui 的 TuiChannel）。
    # GatewayServer 仍作 ws 宿主 + 入站帧解析，但把 ws + RoutingKey 委托注册进该
    # Channel 的五维索引（_clients_by_key / _ws_by_id），出站由 ChannelManager 派发
    # 到该 Channel.send（按 delivery.ws_id 物理寻址）。None 表示该 route 无需委托
    # （如 acp 自带 _session_to_client 反查，web 有独立 WebChannel 不经此路径）。
    ws_channel: Any = None


def _forward_route_decision(route: RouteConfig, method: str) -> str | None:
    """ACP/TUI 通道的转发判定。

    这两个通道的方法集合归 AgentServer，网关只回答两个问题：这个方法是不是网关
    自己要处理的、要不要拦截；其余方法由 ``RouteConfig.unknown_method`` 显式声明，
    默认当作不透明字符串传给上游。``AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS`` 只作为
    全局灰度/回滚开关。
    """
    if route.channel_id not in {"acp", "tui"}:
        return None
    return route_req_method(
        method,
        forward_methods=route.forward_methods,
        local_methods=frozenset(route.local_handlers),
        unknown_method=route.unknown_method,
    )


@dataclass(frozen=True)
class _TuiRequestOrigin:
    ws: Any
    client_id: str
    user_id: str | None
    request_key: tuple
    is_stream: bool = False
    session_id: str = ""
    adopted: bool = False  # Taken over from a dropped socket by a reconnected window.


@dataclass
class _DetachedTuiSession:
    """What a dropped TUI socket held for one Session, kept for the re-attach grace."""

    user_id: str | None
    scope: tuple[str, ...]
    expires_at: float
    origins: dict[str, _TuiRequestOrigin]  # By upstream ID; their ws is cleared.
    routing_keys: list[Any]


@dataclass
class _PendingTuiSwitch:
    route: RouteConfig
    session_id: str
    ws: Any
    request_key: tuple  # (channel, upstream ID[, agent_ref])
    routing_key: Any = None
    deadline: asyncio.TimerHandle | None = None


@dataclass
class ProtocolRuntimeConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 19001
    routes: dict[str, RouteConfig] = field(default_factory=dict)
    path: str | None = None
    channel_id: str | None = None

    def __post_init__(self) -> None:
        if self.routes:
            return
        path = str(self.path or "").strip()
        channel_id = str(self.channel_id or "").strip()
        if path and channel_id:
            self.routes[path] = RouteConfig(path=path, channel_id=channel_id)


@dataclass(frozen=True)
class _LocalHandlerContext:
    ws: Any
    req_id: str
    params: dict[str, Any]
    session_id: str
    user_id: str | None


class ProtocolRuntime(BaseWebChannel):
    """通用多路路由 WebSocket Gateway Server。

    支持多个路径（如 /acp、/cli），每条路径可以有独立的 channel_id 和本地 handler。
    本地 handler 优先处理请求，未处理或无匹配则 forward 到 MessageHandler。
    """

    def __init__(self, config: ProtocolRuntimeConfig, router, *, revocation_gate: Any | None = None) -> None:
        from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayBridge

        super().__init__(config, router)
        self.config = config
        self.bus = router
        # 用户删除吊销的连接登记（与 WebChannel 的 revocation_gate 是同一种对象，
        # 见 auth_revocation.ConnectionIndex）；None 表示未启用，握手与写出都不检查。
        self._revocation_gate = revocation_gate
        self._listener: WebSocketListener | None = None
        self._running = False
        self._on_message_cb = None
        self._clients: set[Any] = set()
        # V2: key 升级为 (channel_id, session_id, agent_ref_str|None)，
        # 兼容旧 2-tuple key（agent_ref 为 None 时回退）。
        self._request_to_client: dict[tuple, Any] = {}
        self._tui_request_origins: dict[str, _TuiRequestOrigin] = {}
        self._session_to_client: dict[tuple, Any] = {}
        # ACP 延迟绑定：session 在握手期先挂起，等首个 agent 请求 promote。
        self._pending_session_clients: dict[tuple[str, str], Any] = {}
        self._pending_tui_switches: dict[tuple, _PendingTuiSwitch] = {}
        self._detached_tui_sessions: dict[str, _DetachedTuiSession] = {}
        # Work kept off the send path: deferred bind hooks and switch-deadline replies.
        self._session_bind_tasks: set[asyncio.Task] = set()
        self.message_handler_ref = None
        self._acp_bridge = AcpGatewayBridge(
            self._dispatch_on_message,
            bind_session_client=self._bind_acp_session_client,
            channel_id="acp",
            idle_finalize_seconds=lambda: _PROMPT_IDLE_FINALIZE_SECONDS,
        )
        self._install_default_route_hooks()
        for route in config.routes.values():
            self._bind_tui_ws_channel_handlers(route)

    def _bind_tui_ws_channel_handlers(self, route: RouteConfig) -> None:
        """Bind TUI callbacks that may be injected before or after construction."""
        if route.channel_id != "tui" or route.ws_channel is None:
            return
        route.ws_channel.session_switch_response_handler = self._complete_tui_session_switch
        route.ws_channel.request_outbound_resolver = self._tui_request_outbound

    @staticmethod
    def _extract_ws_user_id(ws: Any) -> str | None:
        """从 WebSocket 握手 Header 或 URL 查询参数读取 user_id。

        优先从 X-User-Id Header 读取（TUI / 代理注入场景）；
        浏览器 ``new WebSocket()`` 无法设置自定义 Header，回退到 URL query string。
        """
        headers = (
            getattr(getattr(ws, "request", None), "headers", None)
            or getattr(ws, "request_headers", None)
        )
        raw = get_header_value(headers, "X-User-Id")
        if raw is not None:
            text = str(raw).strip()
            if text and SAFE_USER_ID_RE.match(text):
                return text

        raw_path = (
            getattr(ws, "path", "")
            or getattr(getattr(ws, "request", None), "path", "")
        )
        if raw_path:
            parsed = urlparse(raw_path)
            qs = parse_qs(parsed.query)
            user_ids = qs.get("user_id", [])
            if user_ids:
                candidate = str(user_ids[0]).strip()
                if candidate and SAFE_USER_ID_RE.match(candidate):
                    return candidate
        return None

    @staticmethod
    def _connection_user_id(ws: Any) -> str | None:
        """返回握手时确定的连接 user_id。"""
        uid = getattr(ws, "_gateway_user_id", None)
        if uid is None:
            return None
        text = str(uid).strip()
        return text or None

    @staticmethod
    def _connection_agent_type(ws: Any) -> str:
        """返回当前 WS 连接绑定的 agent_type（缺省 jiuwenswarm）。"""
        raw = getattr(ws, "_gateway_agent_type", None)
        text = str(raw or "jiuwenswarm").strip().lower()
        return text or "jiuwenswarm"

    @staticmethod
    def _invoke_local_handler(
        handler: Callable[..., Awaitable[None]],
        ctx: _LocalHandlerContext,
    ) -> Awaitable[None]:
        kwargs: dict[str, Any] = {}
        if "user_id" in inspect.signature(handler).parameters:
            kwargs["user_id"] = ctx.user_id
        return handler(ctx.ws, ctx.req_id, ctx.params, ctx.session_id, **kwargs)

    @staticmethod
    def _client_route_key(
        channel_id: str | None,
        scoped_id: str | None,
        agent_ref: Any = None,
    ) -> tuple | None:
        """构造客户端路由键。

        V2: 可选 agent_ref 作为第三维，支撑同 session 多 agent_ref 共存（场景 2）。
        传入 agent_ref 时返回 (channel_id, scoped_id, agent_ref_str) 三元组；
        不传时返回 (channel_id, scoped_id) 二元组，兼容旧路径。
        """
        channel = str(channel_id or "").strip()
        scope = str(scoped_id or "").strip()
        if not channel or not scope:
            return None
        if agent_ref is not None:
            ar_str = ""
            if hasattr(agent_ref, "mode") and hasattr(agent_ref, "id"):
                ar_str = f"{agent_ref.mode}:{agent_ref.id}"
            elif isinstance(agent_ref, dict):
                ar_str = f"{agent_ref.get('mode', '')}:{agent_ref.get('id', '')}"
            elif isinstance(agent_ref, str) and agent_ref.strip():
                ar_str = agent_ref.strip()
            if ar_str:
                return (channel, scope, ar_str)
        return (channel, scope)

    def _find_channel_clients(self, channel_id: str) -> list[Any]:
        return [
            client_ws for key, client_ws in self._session_to_client.items()
            if isinstance(key, tuple) and key[0] == channel_id and not getattr(client_ws, "closed", False)
        ]

    def _lookup_client_resolution(
        self,
        table: dict[tuple, Any],
        channel_id: str | None,
        scope: str | None,
        agent_ref: Any = None,
        *,
        level: TargetLevel = TargetLevel.REQUEST,
    ) -> tuple[Any | None, OutboundResolution]:
        """唯一候选解析：精确 → 3→2 降级 → 2→3 唯一候选。

        不读裸 scope 键；2→3 命中多个开放候选时返回 ``ambiguous`` 而不是任取第一条。
        调用方负责按结果决定是否投递。
        """
        channel = str(channel_id or "")
        key = self._client_route_key(channel_id, scope, agent_ref)
        if key is None:
            return None, OutboundResolution(
                OutboundOutcome.NO_TARGET, level, channel, "invalid-key",
            )
        ws = table.get(key)
        if ws is not None:
            return ws, self._resolution_for_ws(ws, channel, level, "exact")
        if len(key) >= 3:
            ws = table.get((key[0], key[1]))
            if ws is not None:
                return ws, self._resolution_for_ws(ws, channel, level, "3-to-2")
        if len(key) == 2:
            # 同一 socket 可因切 mode 在不同 agent_ref 键下重复出现，候选按目标
            # socket 身份去重后再判歧义，避免单一目标被误判成多目标。
            candidates = {
                id(v): v for k, v in table.items()
                if isinstance(k, tuple) and len(k) == 3 and k[:2] == key
            }
            opened = {i: v for i, v in candidates.items() if self._ws_is_open(v)}
            if len(opened) > 1:
                return None, OutboundResolution(
                    OutboundOutcome.AMBIGUOUS, level, channel,
                    f"2-to-3 candidates={len(opened)}",
                )
            if opened:
                return next(iter(opened.values())), OutboundResolution(
                    OutboundOutcome.DELIVERED, level, channel, "2-to-3",
                )
            if candidates:
                # 候选全部已关闭：按「命中但已断开」返回，调用方不得降级到会话级。
                return next(iter(candidates.values())), OutboundResolution(
                    OutboundOutcome.DISCONNECTED, level, channel, "2-to-3-closed",
                )
        return None, OutboundResolution(OutboundOutcome.NO_TARGET, level, channel, "miss")

    def _resolution_for_ws(
        self, ws: Any, channel: str, level: TargetLevel, detail: str,
    ) -> OutboundResolution:
        outcome = OutboundOutcome.DELIVERED if self._ws_is_open(ws) else OutboundOutcome.DISCONNECTED
        return OutboundResolution(outcome, level, channel, detail)

    @staticmethod
    def _log_outbound_resolution(msg: Any, resolution: OutboundResolution) -> None:
        log_outbound_resolution(logger, "[GatewayServer]", msg, resolution)

    def _session_holder_open(self, channel_id: str, session_id: str) -> bool:
        """会话是否仍被任一开放连接持有（含 3 元组候选）."""
        key = self._client_route_key(channel_id, session_id)
        if key is None:
            return False
        if self._ws_is_open(self._session_to_client.get(key)):
            return True
        return any(
            isinstance(k, tuple) and len(k) == 3 and k[:2] == key and self._ws_is_open(v)
            for k, v in self._session_to_client.items()
        )

    def is_session_bound_to_client(self, channel_id: str, session_id: str, ws: Any) -> bool:
        session_key = self._client_route_key(channel_id, session_id)
        if session_key is None:
            return False
        return self._session_to_client.get(session_key) is ws

    def get_active_session_ids(
        self,
        channel_id: str,
        exclude_ws: Any = None,
    ) -> set[str]:
        """返回在指定 channel 下、仍处于活跃连接绑定的 session_id 集合。

        用于 session.list 标记 active_in_window，供前端在 /resume 前拦截冲突会话。
        排除 exclude_ws（通常是发起 session.list 请求的连接本身），并跳过已关闭的 ws，
        与实时防线（forward 阶段 SESSION_IN_USE 检查）口径保持一致。
        """
        active: set[str] = set()
        for key, client_ws in self._session_to_client.items():
            if not isinstance(key, tuple) or len(key) < 2:
                continue
            if key[0] != channel_id:
                continue
            if client_ws is exclude_ws:
                continue
            if bool(getattr(client_ws, "closed", False)):
                continue
            session_id = key[1]
            if isinstance(session_id, str) and session_id:
                active.add(session_id)
        return active

    @staticmethod
    def _extract_routing_session_id(msg, *, include_top_level: bool = True) -> str | None:
        """Best-effort session id from message fields for outbound event routing."""
        if include_top_level:
            sid = getattr(msg, "session_id", None)
            if sid is not None and str(sid).strip():
                return str(sid).strip()
        payload = getattr(msg, "payload", None)
        if isinstance(payload, dict):
            sid = payload.get("session_id")
            if sid is not None and str(sid).strip():
                return str(sid).strip()
        params = getattr(msg, "params", None)
        if isinstance(params, dict):
            sid = params.get("session_id")
            if sid is not None and str(sid).strip():
                return str(sid).strip()
        return None

    @staticmethod
    def _ws_is_open(ws: Any) -> bool:
        return ws is not None and not bool(getattr(ws, "closed", False))

    def on_message(self, callback) -> None:
        self._on_message_cb = callback

    async def _dispatch_on_message(self, msg) -> bool:
        if self._on_message_cb is None:
            return False
        result = self._on_message_cb(msg)
        if asyncio.iscoroutine(result):
            result = await result
        return bool(result)

    def _bind_acp_session_client(self, session_id: str, ws: Any, agent_ref: Any = None) -> None:
        session_key = self._client_route_key("acp", session_id, agent_ref)
        if session_key is not None:
            self._session_to_client[session_key] = ws

    @staticmethod
    def _tui_routing_scope(ws: Any) -> tuple[str, ...]:
        routing = getattr(ws, "_web_routing", None) or {}
        return tuple(str(routing.get(name) or "") for name in ("group_id", "bot_id", "gateway_id"))

    def _detach_tui_socket(self, route: RouteConfig, ws: Any, session_keys: list[tuple]) -> None:
        """Record what a dropped TUI socket held, before its tables are cleared.

        Must not await: the reconnected socket's first request can arrive while
        the rest of this socket's teardown is still running.
        """
        now = time.monotonic()
        for sid in [sid for sid, record in self._detached_tui_sessions.items() if record.expires_at <= now]:
            del self._detached_tui_sessions[sid]
        own = {uid: origin for uid, origin in self._tui_request_origins.items() if origin.ws is ws}
        # Lets unclaimed_tui_disconnect_keys() tell which requests belong to a
        # Session that another socket holds by the time the cancel is scheduled.
        ws._tui_stale_request_sessions = {origin.request_key: origin.session_id for origin in own.values()}
        if getattr(ws, "_jiuwenswarm_tui_user_exit", False):
            return  # The window quit: nothing will come back for its Sessions.
        routing_keys_for = getattr(route.ws_channel, "routing_keys_for", None)
        routing_keys = routing_keys_for(ws) if callable(routing_keys_for) else []
        for key in session_keys:
            sid = key[1]
            self._detached_tui_sessions[sid] = _DetachedTuiSession(
                user_id=self._connection_user_id(ws),
                scope=self._tui_routing_scope(ws),
                expires_at=now + _TUI_REATTACH_GRACE_SECONDS,
                # All of them: a running stream may be older than any number of later
                # requests. Answered unary ones are already capped per socket.
                origins={
                    uid: replace(origin, ws=None) for uid, origin in own.items() if origin.session_id == sid
                },
                routing_keys=[rk for rk in routing_keys if getattr(rk, "session_id", None) == sid],
            )

    def _detached_tui_session_matches(self, record: _DetachedTuiSession, ws: Any) -> bool:
        user_id = self._connection_user_id(ws)
        return (
            record.expires_at > time.monotonic()
            and user_id is not None
            and record.user_id == user_id
            and record.scope == self._tui_routing_scope(ws)
        )

    def _tui_request_reattaches(self, ws: Any, method: str, session_id: str) -> bool:
        """Whether a non-foreground request re-attaches a reconnected window.

        The TUI reconnects on a new socket without announcing its Session; the
        only hint is the session_id it attaches to every request. The hint is
        ignored for session.* requests, where it can name another Session
        (preview, rename, delete), and for a socket that already holds or is
        switching to a Session.
        """
        if method.startswith("session.") or method == "tui.disconnect":
            return False
        record = self._detached_tui_sessions.get(session_id)
        if record is None or not self._detached_tui_session_matches(record, ws):
            return False
        if any(owner is ws for owner in self._session_to_client.values()):
            return False
        if any(pending.ws is ws for pending in self._pending_tui_switches.values()):
            return False
        return (
            not self._session_holder_open("tui", session_id)
            and self._pending_tui_switch_owner(session_id) is None
        )

    def _adopt_detached_tui_session(self, session_id: str, ws: Any) -> None:
        """A new binding ends a Session's detached state. The same user's socket in
        the same routing scope (a reconnected window) takes over the dropped
        socket's request correlations, so in-flight output reaches it."""
        record = self._detached_tui_sessions.pop(session_id, None)
        if record is None or not self._detached_tui_session_matches(record, ws):
            return
        for upstream_id, origin in record.origins.items():
            if upstream_id in self._tui_request_origins:
                continue
            self._tui_request_origins[upstream_id] = replace(origin, ws=ws, adopted=True)
            self._request_to_client[origin.request_key] = ws
        ws._tui_adopted_routing_keys = list(record.routing_keys)

    def unclaimed_tui_disconnect_keys(
        self, ws: Any, session_keys: list[tuple], request_keys: list[tuple],
    ) -> tuple[list[tuple], list[tuple]]:
        """A dropped socket's keys that no open socket has taken over since.

        The disconnect handler runs after awaits, so the window may already have
        reconnected; scheduling the disconnect cancel for its Session then would
        end a turn that is being watched again. Requests of a Session another
        window holds are left alone for the same reason.
        """
        def held(session_id: str) -> bool:
            return self._session_holder_open("tui", session_id)

        request_sessions = getattr(ws, "_tui_stale_request_sessions", None) or {}
        return (
            [key for key in session_keys if not held(key[1])],
            [
                key for key in request_keys
                if not self._ws_is_open(self._request_to_client.get(key))
                and not held(request_sessions.get(key, ""))
            ],
        )

    async def _register_tui_ws(self, route: RouteConfig, ws: Any, routing_key: Any) -> None:
        try:
            await route.ws_channel.register_ws(ws, routing_key)
        except Exception:
            logger.warning(
                "GatewayServer delegate _register to ws_channel failed: channel_id=%s",
                route.channel_id, exc_info=True,
            )

    async def _bind_request_session(self, route: RouteConfig, session_id: str, ws: Any) -> bool:
        """Bind a Session for an inbound request."""
        ws_channel = route.ws_channel if route.channel_id == "tui" else None
        if ws_channel is not None:
            # The socket needs its writer before the bind can adopt a dropped socket's
            # in-flight output, which may arrive while the bind hook is still running.
            await self._register_tui_ws(route, ws, None)
        bound = await self._bind_route_session_client(route, session_id, ws)
        routing_keys = getattr(ws, "_tui_adopted_routing_keys", None)
        if routing_keys:
            ws._tui_adopted_routing_keys = None
            if bound and ws_channel is not None:
                # A local-only request registers no routing key of its own.
                for routing_key in routing_keys:
                    await self._register_tui_ws(route, ws, routing_key)
        return bound

    async def _bind_route_session_client(
        self,
        route: RouteConfig,
        session_id: str,
        ws: Any,
        *,
        defer_bind_hook: bool = False,
    ) -> bool:
        session_key = self._client_route_key(route.channel_id, session_id)
        if session_key is None:
            return False
        existing_ws = self._session_to_client.get(session_key)
        if route.channel_id == "tui" and self._pending_tui_switch_owner(session_id) is not None:
            return False
        if (
            existing_ws is not None
            and existing_ws is not ws
            and not bool(getattr(existing_ws, "closed", False))
        ):
            if self._ws_is_open(ws):
                self._pending_session_clients[session_key] = ws
            return False
        self._session_to_client[session_key] = ws
        if route.channel_id == "tui" and existing_ws is not ws:
            ws._lifecycle_binding_generation = getattr(ws, "_lifecycle_binding_generation", 0) + 1
            # Before any await, so the first request's references already resolve.
            self._adopt_detached_tui_session(session_id, ws)
        if self._pending_session_clients.get(session_key) is ws:
            self._pending_session_clients.pop(session_key, None)
        if existing_ws is ws or route.session_bind_handler is None:
            return True
        try:
            result = route.session_bind_handler(route.channel_id, session_id)
            if asyncio.iscoroutine(result):
                if defer_bind_hook:
                    # Outbound callers must not stall every connection on the hook's AgentServer calls.
                    task = asyncio.create_task(self._await_session_bind_hook(route.channel_id, session_id, result))
                    self._session_bind_tasks.add(task)
                    task.add_done_callback(self._session_bind_tasks.discard)
                else:
                    await result
        except Exception:
            logger.warning(
                "GatewayServer session bind handler failed: channel_id=%s session_id=%s",
                route.channel_id,
                session_id,
                exc_info=True,
            )
        return True

    @staticmethod
    async def _await_session_bind_hook(channel_id: str, session_id: str, hook: Awaitable[Any]) -> None:
        try:
            await hook
        except Exception:
            logger.warning(
                "GatewayServer session bind handler failed: channel_id=%s session_id=%s",
                channel_id, session_id, exc_info=True,
            )

    def _pending_tui_switch_owner(self, session_id: str) -> Any | None:
        """Return the open socket whose pending ``session.switch`` reserves ``session_id``."""
        return next((
            pending.ws for pending in self._pending_tui_switches.values()
            if pending.session_id == session_id and self._ws_is_open(pending.ws)
        ), None)

    async def _complete_tui_session_switch(self, msg: Any) -> bool:
        if getattr(msg, "type", None) != "res" or getattr(msg, "channel_id", None) != "tui":
            return False
        pending, resolution = self._lookup_client_resolution(
            self._pending_tui_switches, "tui", msg.id, getattr(msg, "agent_ref", None),
        )
        if resolution.outcome is OutboundOutcome.AMBIGUOUS:
            # 任取一条会提交到错误的窗口；该回复已被消费，不再落入通用帧发送。
            logger.warning(
                "GatewayServer ambiguous TUI session.switch reply: id=%s detail=%s",
                msg.id, resolution.detail,
            )
            return True
        if pending is None:
            return False
        # The reply arrived: the deadline must not fire while it is being committed.
        self._cancel_tui_switch_deadline(pending)
        route, session_id, ws = pending.route, pending.session_id, pending.ws
        origin = self._tui_request_origin(msg)
        response_session = getattr(msg, "session_id", None)
        if origin is None or origin.ws is not ws or (response_session and response_session != session_id):
            await self._reject_tui_session_switch(msg, pending)
            return True
        payload = dict(msg.payload or {}) if isinstance(msg.payload, dict) else {}
        accepted = bool(msg.ok) and payload.get("switched") is not False
        registration_failed = False
        try:
            if self._ws_is_open(ws) and accepted and route.ws_channel is not None and pending.routing_key is not None:
                await route.ws_channel.register_ws(ws, pending.routing_key, evict_previous=True)
        except Exception:
            registration_failed = True
            logger.warning(
                "GatewayServer TUI session.switch registration failed: channel_id=%s session_id=%s",
                route.channel_id,
                session_id,
                exc_info=True,
            )
        finally:
            # Keep the target reserved until the subscription commit finishes.
            self._release_pending_tui_switch(pending)
        if not self._ws_is_open(ws):
            return True
        if registration_failed:
            failed_origin = self._settle_failed_tui_switch(pending)
            if failed_origin is not None:
                await self._send_tui_switch_failure(
                    pending,
                    failed_origin,
                    "session switch registration failed",
                    "INTERNAL_ERROR",
                )
            return True
        if accepted:
            # Runs inside the shared outbound dispatcher: defer the hook's
            # metadata lookup rather than stall every connection's output.
            await self._bind_route_session_client(route, session_id, ws, defer_bind_hook=True)
            ws._tui_adopted_routing_keys = None  # The switch registered its own routing key.
        await self._send_tui_reply(route, ws, self._tui_client_message(msg, origin))
        self._note_tui_request_answered(msg.id, origin)
        return True

    @staticmethod
    def _cancel_tui_switch_deadline(pending: _PendingTuiSwitch) -> None:
        if pending.deadline is not None:
            pending.deadline.cancel()
            pending.deadline = None

    def _release_pending_tui_switch(self, pending: _PendingTuiSwitch) -> None:
        self._cancel_tui_switch_deadline(pending)
        if self._pending_tui_switches.get(pending.request_key) is pending:
            del self._pending_tui_switches[pending.request_key]

    def _settle_failed_tui_switch(self, pending: _PendingTuiSwitch) -> _TuiRequestOrigin | None:
        """Release a failed switch's reservation and drop its correlation, so a later
        reply is discarded. Returns the origin if its window is still waiting."""
        self._release_pending_tui_switch(pending)
        self._request_to_client.pop(pending.request_key, None)
        origin = self._tui_request_origins.pop(pending.request_key[1], None)
        if origin is None or origin.ws is not pending.ws or not self._ws_is_open(pending.ws):
            return None
        return origin

    async def _send_tui_switch_failure(
        self, pending: _PendingTuiSwitch, origin: _TuiRequestOrigin, error: str, code: str,
    ) -> None:
        await self._send_tui_reply(pending.route, pending.ws, Message(
            id=origin.client_id, type="res", channel_id="tui", session_id=pending.session_id,
            params={}, timestamp=time.time(), ok=False, payload={"error": error, "code": code},
        ))

    async def _reject_tui_session_switch(self, msg: Any, pending: _PendingTuiSwitch) -> None:
        """Settle a switch whose only reply failed validation: AgentServer answers each
        upstream ID once, so release the reservation and tell the window it failed."""
        origin = self._settle_failed_tui_switch(pending)
        if origin is None:
            return
        logger.warning("GatewayServer rejected TUI session.switch reply: target=%s reply_session=%s",
                       pending.session_id, getattr(msg, "session_id", None))
        await self._send_tui_switch_failure(
            pending, origin, "session switch reply did not match the request", "INTERNAL_ERROR",
        )

    def _expire_tui_session_switch(self, pending: _PendingTuiSwitch) -> None:
        """Deadline callback: no reply reached the gateway. Without this the window
        answers OPERATION_IN_PROGRESS to every later switch and the target stays
        reserved against other windows until the socket disconnects."""
        pending.deadline = None
        if self._pending_tui_switches.get(pending.request_key) is not pending:
            return
        # Settle synchronously so a reply racing the timer is discarded, not delivered twice.
        origin = self._settle_failed_tui_switch(pending)
        if origin is None:
            return
        logger.warning("GatewayServer TUI session.switch got no reply: target=%s", pending.session_id)
        task = asyncio.create_task(self._send_tui_switch_failure(
            pending, origin, AGENT_SERVER_TIMEOUT_ERROR, AGENT_SERVER_TIMEOUT_CODE,
        ))
        self._session_bind_tasks.add(task)
        task.add_done_callback(self._session_bind_tasks.discard)

    async def _send_tui_reply(self, route: RouteConfig, ws: Any, outgoing: Any) -> None:
        """Send a TUI reply in order with the socket's queued outbound frames."""
        enqueue = getattr(route.ws_channel, "enqueue_message", None)
        if callable(enqueue) and enqueue(ws, outgoing):
            return
        payload = outgoing.payload if isinstance(outgoing.payload, dict) else {}
        await self.send_response(
            ws, outgoing.id, ok=bool(outgoing.ok), payload=outgoing.payload,
            error=payload.get("error"), code=payload.get("code"),
        )

    def _tui_request_origin(self, msg: Any) -> _TuiRequestOrigin | None:
        origin = self._tui_request_origins.get(msg.id)
        if origin is None:
            return None
        # 关联条目的持有者由 origin.request_key 精确决定，不再做 2↔3 兜底。
        owner = self._request_to_client.get(origin.request_key)
        if owner is not origin.ws or self._connection_user_id(owner) != origin.user_id:
            return None
        response_user = getattr(msg, "user_id", None)
        if response_user and str(response_user) != str(origin.user_id or ""):
            return None
        return origin

    def _tui_client_message(self, msg: Any, origin: _TuiRequestOrigin) -> Any:
        outgoing = copy(msg)
        outgoing.id = origin.client_id
        if isinstance(getattr(msg, "payload", None), dict):
            outgoing.payload = dict(msg.payload)
            for field in _REQUEST_REFERENCE_FIELDS:
                value = outgoing.payload.get(field)
                referenced = self._tui_request_origins.get(value) if isinstance(value, str) else None
                if referenced is not None and referenced.ws is origin.ws:
                    outgoing.payload[field] = referenced.client_id
        return outgoing

    def _note_tui_request_answered(self, upstream_id: str, origin: _TuiRequestOrigin) -> None:
        """Bound the correlations kept for a socket's settled requests.

        Without this every forwarded request stays in ``_tui_request_origins`` and
        ``_request_to_client`` until disconnect, and the TUI's periodic requests
        make both grow for as long as the window is open. A stream settles at its
        terminal event instead of a reply, and lands in the same window.
        """
        ws = origin.ws
        if ws is None:
            return
        answered = getattr(ws, "_tui_answered_requests", None)
        if answered is None:
            answered = ws._tui_answered_requests = deque()
        if upstream_id not in answered:
            answered.append(upstream_id)
        while len(answered) > _TUI_ANSWERED_ORIGINS_KEPT:
            evicted = self._tui_request_origins.pop(answered.popleft(), None)
            if evicted is not None:
                self._request_to_client.pop(evicted.request_key, None)

    @staticmethod
    def _tui_stream_end_event(msg: Any) -> bool:
        """Whether an outbound frame is the last one of a streamed turn."""
        if getattr(msg, "type", None) != "event":
            return False
        event_type = getattr(msg, "event_type", None)
        name = getattr(event_type, "value", event_type)
        if not isinstance(name, str) or not name:
            payload = getattr(msg, "payload", None)
            if isinstance(payload, dict):
                raw = payload.get("event_type")
                name = getattr(raw, "value", raw)
        return isinstance(name, str) and name in _TUI_STREAM_END_EVENTS

    def _tui_request_outbound(self, msg: Any) -> tuple[Any, Any] | None:
        origin = self._tui_request_origin(msg)
        if origin is not None:
            is_reply = getattr(msg, "type", None) == "res"
            if origin.adopted and is_reply:
                # The reply answers the dropped socket's request table. Whoever
                # holds the Session now may be another process with its own IDs.
                return None, None
            outgoing = self._tui_client_message(msg, origin)
            if is_reply:
                if not origin.is_stream:
                    self._note_tui_request_answered(msg.id, origin)
            elif origin.is_stream and self._tui_stream_end_event(msg):
                self._note_tui_request_answered(msg.id, origin)
            return origin.ws, outgoing
        if str(msg.id or "").startswith(_TUI_REQUEST_PREFIX):
            # Expired or mismatched correlations must never fall back to a
            # Session now owned by another window.
            return None, None
        return None

    async def _promote_pending_session_client(
        self,
        route: RouteConfig,
        session_key: tuple[str, str],
    ) -> None:
        pending_ws = self._pending_session_clients.pop(session_key, None)
        if not self._ws_is_open(pending_ws):
            return
        existing_ws = self._session_to_client.get(session_key)
        if (
            existing_ws is not None
            and existing_ws is not pending_ws
            and self._ws_is_open(existing_ws)
        ):
            return
        if route.channel_id == "tui" and existing_ws is not pending_ws:  # As in _bind_route_session_client.
            pending_ws._lifecycle_binding_generation = getattr(pending_ws, "_lifecycle_binding_generation", 0) + 1
        self._session_to_client[session_key] = pending_ws
        if route.session_bind_handler is None:
            return
        try:
            result = route.session_bind_handler(route.channel_id, session_key[1])
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            logger.warning(
                "GatewayServer pending session bind handler failed: channel_id=%s session_id=%s",
                route.channel_id,
                session_key[1],
                exc_info=True,
            )

    def _install_default_route_hooks(self) -> None:
        for route in self.config.routes.values():
            if route.channel_id != "acp":
                continue
            if route.inbound_interceptor is not None and route.outbound_interceptor is not None:
                continue
            route.inbound_interceptor = route.inbound_interceptor or self._acp_bridge.inbound_intercept
            route.outbound_interceptor = route.outbound_interceptor or self._acp_bridge.outbound_intercept
            route.cleanup_handler = route.cleanup_handler or self._acp_bridge.cleanup

    async def _process_request(self, *args: Any, connection: Any = None) -> Any:
        """Reject failed IAM upgrades or bind the verified username to the TUI connection."""
        path, request_headers = extract_handshake_request(args)
        request_path = urlparse(path or "").path or (path or "")
        route, _matched = self._resolve_route(request_path)
        if route is not None:
            self._bind_tui_ws_channel_handlers(route)
        ws_channel = getattr(route, "ws_channel", None) if route is not None else None
        channel_name = str(getattr(route, "channel_id", "") or "")
        if ws_channel is None:
            return None
        result = await ws_channel.authenticate_handshake(
            path=path, headers=request_headers, channel=channel_name
        )
        if result is None:
            return None
        if bool(getattr(result, "success", True)):
            if connection is None and args and not isinstance(args[0], str):
                connection = args[0]
            if channel_name == "tui" and connection is not None:
                extensions = getattr(result, "extensions", None)
                username = extensions.get("username") if isinstance(extensions, dict) else None
                if isinstance(username, str) and username.strip():
                    connection._gateway_iam_username = username.strip()
                # 握手认证出的 IAM UUID 留在连接上，供吊销登记与检查使用。
                iam_user_id = str(getattr(result, "user_id", "") or "").strip()
                if iam_user_id:
                    connection._gateway_iam_user_id = iam_user_id
            return None
        logger.warning(
            "GatewayServer 握手拒绝 path=%s channel=%s reason=unauthorized",
            request_path,
            channel_name,
        )
        return ws_channel.unauthorized_handshake_response(args)

    def _resolve_route(self, request_path: str) -> tuple[RouteConfig | None, str]:
        """按精确路径匹配路由；支持常见变体（如尾部斜杠）以避免客户端握手失败。"""
        routes = self.config.routes
        p = (request_path or "").strip()
        if not p:
            return None, request_path
        if p in routes:
            return routes[p], p
        if p != "/" and p.endswith("/") and p.rstrip("/") in routes:
            return routes[p.rstrip("/")], p.rstrip("/")
        if not p.endswith("/") and f"{p}/" in routes:
            return routes[f"{p}/"], f"{p}/"
        return None, p

    async def wait_until_closed(self) -> None:
        """阻塞至底层 WebSocket 服务完全关闭（与 :meth:`start` 配对供主循环持有任务）。"""
        if self._listener is None:
            return
        await self._listener.wait_closed()

    def register_local_handler(self, path: str, method: str, handler: Callable[..., Awaitable[None]]) -> None:
        """为指定路径注册本地方法 handler。"""
        route = self.config.routes.get(path)
        if route is None:
            route = RouteConfig(path=path, channel_id=path.strip("/"))
            self.config.routes[path] = route
            self._bind_tui_ws_channel_handlers(route)
        route.local_handlers[method] = handler

    async def send_response(
            self,
            ws: Any,
            req_id: str,
            *,
            ok: bool,
            payload: dict[str, Any] | None = None,
            error: str | None = None,
            code: str | None = None,
    ) -> None:
        """向指定客户端发送 res 帧（供本地 handler 使用）。"""
        frame: dict[str, Any] = {
            "type": "res",
            "id": req_id,
            "ok": ok,
            "payload": payload or {},
        }
        if not ok:
            frame["error"] = error or "request failed"
            if code:
                frame["code"] = code
        if self._revocation_blocks(ws) and not is_revoked_account_reply(frame):
            return
        try:
            await ws.send(json.dumps(frame, ensure_ascii=False))
        except Exception:
            logger.debug("send_response failed (client disconnected?)", exc_info=True)

    async def send_event(
            self,
            ws: Any,
            event: str,
            payload: dict[str, Any],
    ) -> None:
        """向指定客户端发送 event 帧（供本地 handler 使用）。"""
        frame: dict[str, Any] = {"type": "event", "event": event, "payload": payload}
        if self._revocation_blocks(ws):
            return
        try:
            await ws.send(json.dumps(frame, ensure_ascii=False))
        except Exception:
            logger.debug("send_event failed (client disconnected?)", exc_info=True)

    def _revocation_blocks(self, ws: Any) -> bool:
        """已删除账户的连接不再写出任何数据，只有拒绝应答（见 is_revoked_account_reply）除外。

        与握手登记、派发前复核用的是同一个 gate 和握手认证出的 IAM UUID；未启用
        吊销（gate 为 None）、或连接没有认证身份（个人版）时不拦。
        """
        gate = self._revocation_gate
        if gate is None:
            return False
        ws_uuid = getattr(ws, "_gateway_iam_user_id", None)
        return bool(ws_uuid) and gate.is_revoked(ws_uuid)

    def _register_revocation(self, ws: Any) -> bool:
        """向吊销 gate 登记本连接；已删除账户返回 ``False``，由调用方关闭连接。"""
        gate = self._revocation_gate
        ws_uuid = getattr(ws, "_gateway_iam_user_id", None) if gate is not None else None
        return gate is None or not ws_uuid or gate.register(ws_uuid, ws)

    async def start(self) -> None:
        if self._running or not self.config.enabled:
            return
        from agent_gateway.transport.websocket_listener import WebSocketListener

        for route in self.config.routes.values():
            self._bind_tui_ws_channel_handlers(route)

        listener = WebSocketListener(
            self._connection_handler,
            host=self.config.host,
            port=self.config.port,
            process_request=self._process_request,
            legacy_pass_connection=True,
        )
        self._listener = listener
        await listener.start()
        self._running = True
        paths = ", ".join(self.config.routes.keys())
        logger.info(
            "[App] Gateway server started: ws://%s:%s [%s]",
            self.config.host,
            self.config.port,
            paths,
        )

    async def stop(self) -> None:
        self._running = False
        close_tasks = [client.close(code=1001, reason="server shutdown") for client in list(self._clients)]
        if close_tasks:
            await asyncio.gather(*close_tasks, return_exceptions=True)
        self._clients.clear()
        self._request_to_client.clear()
        self._tui_request_origins.clear()
        self._session_to_client.clear()
        self._pending_session_clients.clear()
        for pending_switch in list(self._pending_tui_switches.values()):
            self._release_pending_tui_switch(pending_switch)
        for task in self._session_bind_tasks:
            task.cancel()
        await asyncio.gather(*self._session_bind_tasks, return_exceptions=True)
        if self._listener is not None:
            await self._listener.stop()
        # Connection handlers finish their teardown while the server closes.
        self._detached_tui_sessions.clear()
        logger.info("[App] Gateway server stopped")

    async def send(self, msg, *, routing_target: RoutingTarget | None = None) -> None:
        if await self._complete_tui_session_switch(msg):
            return
        # V2: 提取 agent_ref；目标解析统一走唯一候选，歧义不投递。
        _agent_ref = getattr(msg, "agent_ref", None) or None
        _send_cid = getattr(msg, "channel_id", None)
        _send_sid = getattr(msg, "session_id", None)
        _send_id = getattr(msg, "id", None)
        ws: Any = None
        resolution: OutboundResolution | None = None
        if _send_cid == "tui" and (routing_target is None or getattr(msg, "type", None) == "res"):
            resolved = self._tui_request_outbound(msg)
            if resolved is not None:
                ws, msg = resolved
                if not self._ws_is_open(ws):
                    self._log_outbound_resolution(msg, OutboundResolution(
                        OutboundOutcome.DISCONNECTED, TargetLevel.REQUEST,
                        str(_send_cid or ""), "tui-origin-closed",
                    ))
                    return
                resolution = OutboundResolution(
                    OutboundOutcome.DELIVERED, TargetLevel.REQUEST, str(_send_cid or ""), "tui-origin",
                )
        # 三级级联：routing_target（连接级）→ request_id（请求级）→ session_id（会话级），
        # 任一级命中开放 ws 即短路；歧义一律不投递，未命中才降级。

        # ── 第 1 级：fan_out 投递（team 模式经 dispatch_to_session 调用）──
        if routing_target is not None and ws is None:
            _rt_keys = getattr(routing_target, "routing_keys", None) or []
            for _rk in _rt_keys:
                _rk_sid = getattr(_rk, "session_id", None)
                if not _rk_sid:
                    continue
                _cand, _res = self._lookup_client_resolution(
                    self._session_to_client,
                    getattr(_rk, "channel_id", None) or _send_cid,
                    _rk_sid,
                    getattr(_rk, "agent_ref", None),
                    level=TargetLevel.CONNECTION,
                )
                if _res.outcome is OutboundOutcome.AMBIGUOUS:
                    # 单个 key 歧义只跳过该 key：其余 key 的合法目标与后续层级仍可投递。
                    self._log_outbound_resolution(msg, _res)
                    continue
                if _cand is not None and self._ws_is_open(_cand):
                    ws, resolution = _cand, _res
                    break
        # ── 第 2 级：request_id 精确回响应（回到发起该请求的 ws）──
        if ws is None:
            _cand, _res = self._lookup_client_resolution(
                self._request_to_client, _send_cid, _send_id, _agent_ref,
            )
            if _res.outcome is OutboundOutcome.AMBIGUOUS:
                self._log_outbound_resolution(msg, _res)
                return
            if _cand is not None:
                ws, resolution = _cand, _res
                if _res.outcome is OutboundOutcome.DISCONNECTED:
                    # 请求级目标已关闭：不降级到会话级，否则这条回复会投给并非
                    # 发起者的另一个窗口。
                    self._log_outbound_resolution(msg, _res)
                    return
        # ── 第 3 级：session_id 兜底（同 session 唯一活跃 ws）──
        if ws is None:
            _cand, _res = self._lookup_client_resolution(
                self._session_to_client, _send_cid, _send_sid, _agent_ref,
                level=TargetLevel.SESSION,
            )
            if _res.outcome is OutboundOutcome.AMBIGUOUS:
                self._log_outbound_resolution(msg, _res)
                return
            if _cand is not None:
                ws, resolution = _cand, _res
        if ws is None or not self._ws_is_open(ws):
            if ws is None:
                channel_id = getattr(msg, "channel_id", None)
                # 多 TUI 窗口：有 session_id 时精确路由；无 session_id 时只允许显式广播策略。
                if channel_id and channel_id != "acp":
                    if msg.type == "res":
                        payload_data = dict(msg.payload or {}) if isinstance(msg.payload, dict) else {}
                        frame = {"type": "res", "id": msg.id, "ok": bool(msg.ok), "payload": payload_data}
                    else:
                        frame = _build_event_frame(msg)

                    session_id = self._extract_routing_session_id(msg, include_top_level=False)
                    if session_id:
                        client, _res = self._lookup_client_resolution(
                            self._session_to_client, channel_id, session_id,
                            level=TargetLevel.SESSION,
                        )
                        if _res.outcome is OutboundOutcome.AMBIGUOUS:
                            self._log_outbound_resolution(msg, _res)
                            return
                        if client is not None and self._ws_is_open(client):
                            if self._revocation_blocks(client):
                                return  # 已删除账户的连接不再收到任何数据。
                            data = json.dumps(frame, ensure_ascii=False)
                            try:
                                await client.send(data)
                            except Exception:
                                logger.debug(
                                    "[GatewayServer] session-routed send failed: session_id=%s",
                                    session_id,
                                    exc_info=True,
                                )
                            return
                    elif (
                        not self._extract_routing_session_id(msg, include_top_level=True)
                        and allows_session_less_broadcast(msg)
                    ):
                        clients = self._find_channel_clients(channel_id)
                        if clients:
                            # 广播逐个连接检查：已删除账户的连接不在收件人之列。
                            clients = [item for item in clients if not self._revocation_blocks(item)]
                            if clients:
                                data = json.dumps(frame, ensure_ascii=False)
                                logger.info(
                                    "[GatewayServer] broadcast policy (no session_id): "
                                    "channel_id=%s clients=%d id=%s type=%s",
                                    channel_id, len(clients), getattr(msg, "id", None), msg.type,
                                )
                                await asyncio.gather(
                                    *[c.send(data) for c in clients],
                                    return_exceptions=True,
                                )
                            return
                # delivery target 没注册上：附 sess_table_keys 便于反查为何反查不到 ws
                logger.warning(
                    "[GatewayServer] message dropped: no WebSocket client found for"
                    " channel_id=%s session_id=%s id=%s sess_table_keys=%s",
                    getattr(msg, "channel_id", None),
                    getattr(msg, "session_id", None),
                    getattr(msg, "id", None),
                    [str(k) for k in self._session_to_client.keys()],
                )
            else:
                # 层级取自实际命中的一级（请求级 / 连接级 / 会话级），不再固定报请求级。
                logger.warning(
                    "[GatewayServer] ws already closed, drop: channel_id=%s id=%s session_id=%s"
                    " ws=%s level=%s",
                    _send_cid, _send_id, _send_sid, hex(id(ws)),
                    resolution.level.value if resolution is not None else TargetLevel.REQUEST.value,
                )
            return

        if resolution is None:
            resolution = OutboundResolution(
                OutboundOutcome.DELIVERED, TargetLevel.SESSION,
                str(_send_cid or ""), "resolved",
            )
        self._log_outbound_resolution(msg, resolution)

        if getattr(msg, "channel_id", None) == "acp":
            handled = await self._acp_bridge.send_message(msg, ws)
            if handled:
                return
            logger.info(
                "[GatewayServer] ACP outbound without request context: id=%s session_id=%s",
                _send_id, _send_sid,
            )

        # 让 route 的 outbound_interceptor 有机会拦截
        for route in self.config.routes.values():
            if route.channel_id == msg.channel_id and route.outbound_interceptor is not None:
                try:
                    handled = route.outbound_interceptor(msg, ws)
                    if asyncio.iscoroutine(handled):
                        handled = await handled
                    if handled:
                        return
                except Exception:
                    logger.warning(
                        "GatewayServer outbound interceptor failed: channel_id=%s",
                        msg.channel_id,
                        exc_info=True,
                    )
                break

        # 写出屏障：账户在请求执行期间被删除时，结果不再写到网络。
        if self._revocation_blocks(ws):
            return

        if msg.type == "res":
            payload = dict(msg.payload or {}) if isinstance(msg.payload, dict) else {}
            frame: dict[str, Any] = {
                "type": "res",
                "id": msg.id,
                "ok": bool(msg.ok),
                "payload": payload,
            }
            if not msg.ok:
                frame["error"] = str(payload.get("error") or "request failed")
                # 提升 payload.code 为顶层 code(与本地 handler 的 send_response
                # 错误帧结构一致,设计文档 §1.3 前端按顶层 code 分流)
                code_val = payload.get("code")
                if isinstance(code_val, str) and code_val.strip():
                    frame["code"] = code_val.strip()
            await ws.send(json.dumps(frame, ensure_ascii=False))
            return

        frame = _build_event_frame(msg)
        await ws.send(json.dumps(frame, ensure_ascii=False))

    async def _teardown_connection(
        self,
        route: RouteConfig,
        ws: Any,
        request_path: str,
        *,
        normal_close: bool,
    ) -> None:
        if normal_close:
            logger.info(
                "[App] WebSocket connection closed (normal): channel=%s",
                route.channel_id,
            )
        self._clients.discard(ws)
        # 用户删除吊销：摘除握手后的登记，归还它在订阅上持有的引用。
        gate = self._revocation_gate
        gate_uuid = getattr(ws, "_gateway_iam_user_id", None) if gate is not None else None
        if gate is not None and gate_uuid:
            gate.unregister(gate_uuid, ws)
        stale_request_keys = [
            key for key, client in self._request_to_client.items() if client is ws
        ]
        stale_session_keys = [
            key for key, client in self._session_to_client.items() if client is ws
        ]
        if route.channel_id == "tui":
            self._detach_tui_socket(route, ws, stale_session_keys)
        for request_key in stale_request_keys:
            self._request_to_client.pop(request_key, None)
            self._tui_request_origins.pop(request_key[1], None)
            pending_switch = self._pending_tui_switches.get(request_key)
            if pending_switch is not None:
                self._release_pending_tui_switch(pending_switch)
        for session_key in stale_session_keys:
            self._session_to_client.pop(session_key, None)
        stale_pending_session_keys = [
            key for key, client in self._pending_session_clients.items() if client is ws
        ]
        for session_key in stale_pending_session_keys:
            self._pending_session_clients.pop(session_key, None)
        # Delegate dead-ws removal to the channel. Keep this after
        # _session_to_client cleanup and before disconnect_handler so later
        # deliveries cannot select the dead socket.
        if route.ws_channel is not None:
            try:
                await route.ws_channel.unregister_ws(ws)
            except Exception:
                logger.warning(
                    "GatewayServer delegate unregister_ws to ws_channel failed: path=%s",
                    request_path,
                    exc_info=True,
                )
            reporter = getattr(route.ws_channel, "report_disconnect", None)
            if callable(reporter):
                reporter(ws)
        if route.disconnect_handler is not None:
            try:
                # Pass stale request keys so the handler can recover session IDs
                # from in-flight stream bookkeeping even after a reconnect
                # overwrote _session_to_client for the same session.
                result = route.disconnect_handler(
                    ws,
                    stale_session_keys,
                    stale_request_keys,
                )
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.warning(
                    "GatewayServer disconnect handler failed: path=%s",
                    request_path,
                    exc_info=True,
                )
        elif route.cleanup_handler is not None:
            try:
                route.cleanup_handler(ws)
            except Exception:
                logger.warning(
                    "GatewayServer cleanup handler failed: path=%s",
                    request_path,
                    exc_info=True,
                )
        for session_key in stale_session_keys:
            await self._promote_pending_session_client(route, session_key)

        for hook in self._disconnect_hooks:
            try:
                result = hook(ws, None)
                if inspect.isawaitable(result):
                    await result
            except Exception as e:
                logger.warning(
                    "%s on_disconnect hook error: %s",
                    type(self).__name__,
                    e,
                )

    async def _connection_handler(self, ws: Any, path: str | None = None) -> None:
        raw_path = path if path is not None else (
            getattr(ws, "path", "")
            or getattr(getattr(ws, "request", None), "path", "")
        )
        parsed = urlparse(raw_path)
        request_path = parsed.path or raw_path
        remote = getattr(ws, "remote_address", None)

        route, matched_path = self._resolve_route(request_path)
        if route is None:
            await ws.close(code=1008, reason=f"unsupported path: {request_path}")
            return

        acp_principal_id = None
        if route.channel_id == "acp":
            from agent_gateway.extensions_v2.business_models import Rejected

            acp_connection = await self._acp_bridge.ensure_connection(ws)
            if isinstance(acp_connection, Rejected):
                try:
                    await ws.close(code=1008, reason="ACP connection rejected")
                finally:
                    self._acp_bridge.cleanup(ws)
                return
            acp_principal_id = acp_connection.principal_id
        self._clients.add(ws)
        iam_username = getattr(ws, "_gateway_iam_username", None)
        tui_identity = None
        tui_headers = None
        tui_query: dict[str, str] = {}
        if route.channel_id == "tui":
            # 握手事实快照：头与 query 只在握手时读取一次，连接钩子不得改写它们；
            # 主体与作用域以门禁结论为准，钩子改写连接身份时再按最终主体重算。
            tui_headers = (
                getattr(getattr(ws, "request", None), "headers", None)
                or getattr(ws, "request_headers", None)
            )
            tui_query = {
                name: values[0]
                for name, values in parse_qs(parsed.query).items()
                if values
            }
            try:
                tui_identity = await _TUI_DECLARED_GATE.decide(
                    GateRequest(
                        entry=GateEntry.WS_HANDSHAKE,
                        channel="tui",
                        path=raw_path,
                        query=tui_query,
                        headers=tui_headers,
                        remote=remote,
                        connection_user_id=iam_username if isinstance(iam_username, str) else None,
                    )
                )
            except Exception:
                # 门禁异常按既有语义原样上抛；这里只保证连接不滞留在 _clients。
                self._clients.discard(ws)
                raise
            if not tui_identity.allowed or tui_identity.identity is None:
                logger.warning(
                    "[Gateway] TUI 握手被门禁拒绝 path=%s code=%s",
                    request_path,
                    tui_identity.code,
                )
                self._clients.discard(ws)
                await ws.close(code=1008, reason="unauthorized")
                return
            ws_user_id = tui_identity.identity.user_id
            # 用户删除吊销：TUI 门禁放行后登记本连接（先 retain 再查失效，见
            # ConnectionIndex）。已删除账户的连接在此关闭；连接没有认证身份时不登记。
            if not self._register_revocation(ws):
                logger.warning(
                    "[Gateway] TUI handshake refused: account revoked path=%s",
                    request_path,
                )
                self._clients.discard(ws)
                await ws.close(code=1008, reason=REVOKED_ACCOUNT_ERROR)
                return
        elif route.channel_id != "acp":
            # 非 ACP/TUI 入口保持接入前口径，不经过 TUI 门禁。
            ws_user_id = iam_username if isinstance(iam_username, str) else self._extract_ws_user_id(ws)
        else:
            # ACP 身份只取连接业务决策结果，不信任客户端声明的 Header/query。
            ws_user_id = acp_principal_id
        setattr(ws, "_gateway_user_id", ws_user_id)
        setattr(ws, "_gateway_agent_type", "jiuwenswarm")
        uid_marker = "" if ws_user_id else " uid_empty=yes"
        handshake_sid = ""
        try:
            handshake_sid = str((parse_qs(parsed.query).get("session_id") or [""])[0] or "")
        except Exception:
            handshake_sid = ""
        logger.info(
            "[Gateway] WS handshake: user_id=%r%s channel=%s path=%s session_id=%s",
            ws_user_id,
            uid_marker,
            route.channel_id,
            matched_path,
            handshake_sid,
            extra={"session_id": handshake_sid} if handshake_sid else {},
        )

        # 触发连接钩子（GatewayServer 自身 + 外部 ws_channel，如 TuiChannel 鉴权）
        for hook in self._connect_hooks:
            try:
                result = hook(ws)
                if inspect.isawaitable(result):
                    await result
            except Exception as e:  # pragma: no cover
                logger.warning(
                    "WebChannel on_connect hook error: %s",
                    format_ws_diagnostics(
                        {"remote": remote, "path": request_path},
                        describe_ws_peer(ws),
                        describe_ws_exception(e),
                    ),
                )
        ws_channel = getattr(route, "ws_channel", None)
        if ws_channel is not None:
            for hook in getattr(ws_channel, "_connect_hooks", []):
                try:
                    result = hook(ws)
                    if inspect.isawaitable(result):
                        await result
                except Exception as e:
                    logger.warning(
                        "%s on_connect hook error: %s",
                        type(ws_channel).__name__,
                        format_ws_diagnostics(
                            {"remote": remote, "path": request_path},
                            describe_ws_peer(ws),
                            describe_ws_exception(e),
                        ),
                    )

        try:
            # 上报连接事件
            if route.ws_channel is not None:
                reporter = getattr(route.ws_channel, "report_connect", None)
                if callable(reporter):
                    reporter(ws)

            if route.channel_id == "tui":
                # 作用域以门禁结论为准；连接钩子改写了连接身份时按最终主体重算，
                # 保持接入前「钩子之后取最终身份」的口径。
                identity = tui_identity.identity
                final_user_id = self._connection_user_id(ws)
                if final_user_id == (identity.user_id or None):
                    ws._web_routing = dict(identity.scope)
                else:
                    ws._web_routing = tui_routing_scope(tui_headers, tui_query, final_user_id)
        except Exception:
            logger.warning(
                "GatewayServer pre-ack connection setup failed: channel_id=%s path=%s",
                route.channel_id,
                request_path,
                exc_info=True,
            )
            await self._teardown_connection(route, ws, request_path, normal_close=False)
            raise

        # connection.ack
        # 登记与应答之间账户可能刚好被删除，所以这里同样先检查。
        if not self._revocation_blocks(ws):
            try:
                await ws.send(json.dumps({
                    "type": "event",
                    "event": "connection.ack",
                    "payload": {
                        "protocol_version": "1.0",
                        "transport": route.channel_id,
                    },
                }, ensure_ascii=False))
            except Exception:
                await self._teardown_connection(route, ws, request_path, normal_close=False)
                return

        normal_close = False
        try:
            async for raw in ws:
                await self._handle_raw_message(ws, raw, matched_path, route)
            normal_close = True
        except ConnectionClosedError:
            logger.info("[App] WebSocket connection closed: channel=%s", route.channel_id)
        finally:
            await self._teardown_connection(route, ws, request_path, normal_close=normal_close)

    async def _handle_raw_message(self, ws: Any, raw: str, request_path: str, route: RouteConfig) -> None:

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            if self._revocation_blocks(ws):
                return  # 已删除账户的连接不再收到任何应答，包括格式错误提示。
            await ws.send(
                json.dumps(
                    {"type": "res", "id": "", "ok": False, "error": "invalid json"},
                    ensure_ascii=False,
                )
            )
            return

        # 用户删除吊销：握手可能早于删除，这里在任何处理（含 ACP 桥与原始帧
        # 拦截）之前按 IAM UUID 复核。能取到请求标识时以拒绝应答回复。
        if self._revocation_blocks(ws):
            req_id = str(data.get("id") or "").strip() if isinstance(data, dict) else ""
            method = str(data.get("method") or "").strip() if isinstance(data, dict) else ""
            logger.warning(
                "[Gateway] TUI request from revoked account denied method=%s request_id=%s",
                method,
                req_id,
            )
            await self.send_response(
                ws, req_id, ok=False, error=REVOKED_ACCOUNT_ERROR, code=REVOKED_ACCOUNT_CODE,
            )
            return

        if route.channel_id == "acp":
            handled = await self._acp_bridge.handle_jsonrpc_request(ws, data)
            if handled:
                return

        if route.channel_id == "acp" and self._acp_bridge.is_jsonrpc_request(data):
            return

        # route 级别的原始帧拦截（如 ACP JSON-RPC response）
        if route.inbound_interceptor is not None:
            try:
                handled = route.inbound_interceptor(ws, data)
                if asyncio.iscoroutine(handled):
                    handled = await handled
                if handled:
                    return
            except Exception:
                logger.warning(
                    "GatewayServer inbound interceptor failed: path=%s",
                    request_path,
                    exc_info=True,
                )

        if not isinstance(data, dict) or data.get("type") != "req":
            await ws.send(
                json.dumps(
                    {"type": "res", "id": "", "ok": False, "error": "invalid request"},
                    ensure_ascii=False,
                )
            )
            return

        req_id = str(data.get("id") or "").strip()
        method = str(data.get("method") or "").strip()
        params = data.get("params") if isinstance(data.get("params"), dict) else {}
        if not req_id or not method:
            await ws.send(
                json.dumps(
                    {"type": "res", "id": req_id, "ok": False, "error": "invalid request"},
                    ensure_ascii=False,
                )
            )
            return

        selected_route = None
        if route.channel_id == "tui":
            try:
                from agent_gateway.extensions_v2.business_models import (
                    AuthorizationInput, Authorized, BusinessContext, DirectValue, LocalRoute,
                    MethodRouteInput, Rejected, SouthboundRoute,
                )
                from agent_gateway.extensions_v2.business_runtime import invoke_business
                from agent_gateway.extensions_v2.assembly import get_gateway_runtime

                business_runtime = get_gateway_runtime()

                async def decide(event_type, current, native):
                    if business_runtime is None or not business_runtime.config.enabled:
                        return await native(current)
                    if not business_runtime._started:
                        logger.warning(
                            "Gateway TUI business events skipped: extension runtime is not started"
                        )
                        return await native(current)
                    return await invoke_business(event_type, current, native, runtime=business_runtime)

                principal = self._connection_user_id(ws)
                value = MethodRouteInput(
                    BusinessContext(
                        protocol="tui", phase="method_route", principal_id=principal,
                        session_id=str(params.get("session_id") or "").strip() or req_id,
                        provenance="transport" if principal else "anonymous",
                    ),
                    method, deepcopy(params), {"request_id": req_id, "channel_id": "tui"},
                )

                async def classify(current):
                    decision = _forward_route_decision(route, current.method)
                    if decision == ROUTE_DENIED:
                        return Rejected("METHOD_NOT_ALLOWED", f"method not allowed: {current.method}")
                    if current.method in route.forward_methods or decision == ROUTE_FORWARD_UNKNOWN:
                        return SouthboundRoute(
                            current.method, current.params,
                            continue_local=decision != ROUTE_FORWARD_UNKNOWN
                            and current.method not in route.forward_no_local_handler_methods,
                        )
                    return LocalRoute(current.method, current.params, "tui")

                selected_route = await decide("gateway.method_route", value, classify)
                if isinstance(selected_route, DirectValue):
                    await self.send_response(ws, req_id, ok=True, payload=selected_route.value)
                    return
                if isinstance(selected_route, Rejected):
                    await self.send_response(
                        ws, req_id, ok=False, error=selected_route.message, code=selected_route.code,
                    )
                    return
                if not isinstance(selected_route, (LocalRoute, SouthboundRoute)):
                    await self.send_response(
                        ws, req_id, ok=False, error="invalid method route result", code="INTERNAL_ERROR",
                    )
                    return
                if not isinstance(selected_route.method, str) or not selected_route.method:
                    await self.send_response(
                        ws, req_id, ok=False, error="invalid method route result", code="INTERNAL_ERROR",
                    )
                    return
                if not isinstance(selected_route.params, dict):
                    await self.send_response(
                        ws, req_id, ok=False, error="invalid method route params", code="NOT_SUPPORTED",
                    )
                    return
                method = selected_route.method
                params = deepcopy(dict(selected_route.params))
                pending_resource = {
                    "session_id": str(params.get("session_id") or "").strip() or req_id,
                    "params": deepcopy(params),
                }
                authorization = AuthorizationInput(
                    replace(value.context, phase="authorization", session_id=pending_resource["session_id"]),
                    method, deepcopy(pending_resource),
                )

                async def authorize(current):
                    if current.action != method or current.resource != pending_resource:
                        return Rejected("FORBIDDEN", "authorization does not match the pending action")
                    return Authorized()

                decision = await decide("gateway.authorization_decide", authorization, authorize)
                if isinstance(decision, Rejected):
                    await self.send_response(ws, req_id, ok=False, error=decision.message, code=decision.code)
                    return
                if not isinstance(decision, Authorized):
                    await self.send_response(
                        ws, req_id, ok=False, error="invalid authorization result", code="INTERNAL_ERROR",
                    )
                    return
                if authorization.resource != pending_resource:
                    await self.send_response(
                        ws, req_id, ok=False, error="authorization does not match the pending action", code="FORBIDDEN",
                    )
                    return
            except Exception:
                logger.exception("GatewayServer TUI method route failed: method=%s id=%s", method, req_id)
                await self.send_response(ws, req_id, ok=False, error="internal error", code="INTERNAL_ERROR")
                return

        forward_decision = _forward_route_decision(route, method)
        if route.channel_id != "tui" and forward_decision == ROUTE_DENIED:
            await self.send_response(
                ws, req_id, ok=False,
                error=f"method not allowed: {method}", code="METHOD_NOT_ALLOWED",
            )
            return
        # ACP/TUI 的所有方法都要过版本禁写，已登记转发与未登记透传一视同仁；
        # 判定复用 Web 入口，避免本地通道绕过管理面。
        if forward_decision is not None:
            from agent_gateway.channel_manager.web.invoke import (
                is_enterprise_write_forbidden,
            )

            if is_enterprise_write_forbidden(method):
                await self.send_response(
                    ws, req_id, ok=False,
                    error="企业版配置由管理面统一下发", code="FORBIDDEN",
                )
                return

        explicit_session_id = bool(str(params.get("session_id") or "").strip())
        session_id = (str(params.get("session_id") or "").strip()) or req_id
        session_key = self._client_route_key(route.channel_id, session_id) if explicit_session_id else None

        req_user_id = self._connection_user_id(ws)
        # Only foreground operations select the TUI window's Session. A target
        # ID on preview, rename, or lifecycle requests is not a selection. The one
        # exception is a reconnected window taking back the Session it dropped.
        binds_session = route.channel_id != "tui" or method in _TUI_FOREGROUND_METHODS or (
            explicit_session_id and self._tui_request_reattaches(ws, method, session_id)
        )

        # 1. forward 优先：方法在 forward_methods 中则转发到 MessageHandler。
        # ACP/TUI 的未登记方法也走这里，按不透明字符串透传（除非显式关闭）。
        forward_unknown = forward_decision == ROUTE_FORWARD_UNKNOWN
        should_forward = (
            isinstance(selected_route, SouthboundRoute) if selected_route is not None
            else method in route.forward_methods or forward_unknown
        )
        if should_forward:
            if forward_unknown or (selected_route is not None and method not in route.forward_methods):
                # 方法枚举归 AgentServer；网关不认识时保持原字符串。
                req_method = parse_request_method(method) or method
            else:
                req_method = parse_request_method(method)
                if req_method is None:
                    await ws.send(
                        json.dumps(
                            {"type": "res", "id": req_id, "ok": False, "error": f"unknown method: {method}"},
                            ensure_ascii=False,
                        )
                    )
                    return

            # V2: 提取 agent_ref 用于路由键（支撑场景 2 同 session 切 mode 不串窗）。
            # 客户端未发送 agent_ref 时不合成——保持 2 元组注册，与响应查找侧
            # （AgentServer 普通模式不回带 agent_ref → msg.agent_ref=None → 2 元组）
            # 对称，避免 3/2 元组不匹配导致响应消息被丢弃（设计 §1.1 非 team 零改动）。
            _agent_ref = params.get("agent_ref")

            upstream_id = _TUI_REQUEST_PREFIX + uuid_module.uuid4().hex if route.channel_id == "tui" else req_id
            request_key = self._client_route_key(route.channel_id, upstream_id, _agent_ref)
            # 升级 session_key 为 3 元组（含 agent_ref），与 _session_to_client 键一致。
            session_key = (
                self._client_route_key(route.channel_id, session_id, _agent_ref)
                if explicit_session_id else None
            )
            # 检测 session 是否已在其他窗口打开：若已绑定到另一个仍活跃的连接，
            # 拒绝当前请求，避免多窗口 session 冲突（事件路由串台、binding 被覆盖）。
            # 前端 session.list 的 active_in_window 标记是"事后快照"，此处是实时防线。
            if session_key is not None:
                existing_ws = self._session_to_client.get(session_key)
                if existing_ws is None and route.channel_id == "tui":
                    existing_ws = self._pending_tui_switch_owner(session_id)
                if (
                    existing_ws is not None
                    and existing_ws is not ws
                    and not bool(getattr(existing_ws, "closed", False))
                ):
                    logger.warning(
                        "GatewayServer reject %s: session %s already active in another %s connection",
                        method, session_id, route.channel_id,
                    )
                    await self.send_response(
                        ws, req_id, ok=False,
                        error=f"Session {session_id} is already active in another window. Close that window first.",
                        code="SESSION_IN_USE",
                    )
                    return
            deferred_switch = route.channel_id == "tui" and method == "session.switch" and session_key is not None
            if deferred_switch and any(pending.ws is ws for pending in self._pending_tui_switches.values()):
                await self.send_response(
                    ws, req_id, ok=False, error="Session switch already pending", code="OPERATION_IN_PROGRESS",
                )
                return
            if request_key is not None:
                self._request_to_client[request_key] = ws
            if route.channel_id == "tui":
                self._tui_request_origins[upstream_id] = _TuiRequestOrigin(
                    ws, req_id, req_user_id, request_key=request_key,
                    is_stream=bool(data.get("is_stream", False)),
                    session_id=session_id if explicit_session_id else "",
                )
            if deferred_switch:
                pending_switch = _PendingTuiSwitch(route, session_id, ws, request_key)
                wait_seconds = resolve_agent_request_timeout_seconds(
                    channel_id=route.channel_id, method=method, is_stream=False,
                    client_timeout_ms=data.get("timeout_ms"),
                ) or _TUI_SWITCH_DEADLINE_FALLBACK_SECONDS
                pending_switch.deadline = asyncio.get_running_loop().call_later(
                    wait_seconds + _TUI_SWITCH_DEADLINE_MARGIN_SECONDS,
                    self._expire_tui_session_switch, pending_switch,
                )
                self._pending_tui_switches[request_key] = pending_switch
            elif session_key is not None and binds_session:
                await self._bind_request_session(route, session_id, ws)

            default_mode = Mode.CODE_NORMAL if route.channel_id == "tui" else Mode.AGENT
            mode = Mode.from_raw(params.get("mode"), default=default_mode)

            # 确保 mode 被设置到 params 中，以便后续转发到 AgentServer。
            # Issue #4876: params.mode 传非字符串（数组/对象等）时不能原样透传，
            # 用 from_raw 的解析结果（含默认值兜底）覆盖；字符串值保持原样不动。
            params = dict(params)
            if route.channel_id == "tui" and any(field in params for field in _REQUEST_REFERENCE_FIELDS):
                references = {
                    o.client_id: rid for rid, o in self._tui_request_origins.items() if o.ws is ws and rid != upstream_id
                }
                for field in _REQUEST_REFERENCE_FIELDS:
                    if isinstance(params.get(field), str) and params[field] in references:
                        params[field] = references[params[field]]
            if not isinstance(params.get("mode"), str):
                params["mode"] = mode.value

            # 连接级 agent_type 为 SSOT，注入后续转发请求
            # （3rdagent.switch 由 TUI local_handler 写回 ws._gateway_agent_type）
            params["agent_type"] = self._connection_agent_type(ws)

            # V2: agent_ref 全链路透传（阶段2）。
            # tui 客户端从不发 agent_ref（_agent_ref 恒 None）→ 按 mode/agent_id 合成 AgentRef，
            # 用于：(1) 委托 _register 的 RoutingKey.agent_ref；(2) msg.agent_ref 经 E2A 透传到
            # AgentServer，chunk 回带同 agent_ref；(3) _maybe_register_godview 用 msg.agent_ref 构造
            # GodView RoutingKey.agent_ref（与入站注册同源，routing_keys 兜底能命中）。
            # acp 等非 ws_channel route 不合成（保留原 _agent_ref，走各自路径）。
            from agent_gateway.routing.keys import AgentRef as _AgentRef

            _resolved_agent_ref = _agent_ref
            if route.ws_channel is not None and not isinstance(_resolved_agent_ref, _AgentRef):
                _agent_id_raw = str(params.get("agent_id") or "default").strip() or "default"
                _resolved_agent_ref = _AgentRef(mode=mode.value, id=_agent_id_raw)

            # V2: 委托 ws 注册进 route.ws_channel（tui 的 TuiChannel）的五维索引。
            # GatewayServer 仍保留 _session_to_client/_request_to_client 用于入站响应反查
            # （send_response / local handler 回包），但出站 chunk 的精确路由改由
            # TuiChannel 的 _ws_by_id（物理寻址）/ _clients_by_key（五维逻辑）承担。
            # 同步把 ws_id 注入 metadata，供 _maybe_register_godview 构造带真 ws_id 的
            # TuiDeliveryTarget（修掉原 tui _kind="group" + ws_id 恒空导致投递不到）。
            _ws_id_for_metadata = ""
            if route.ws_channel is not None:
                from agent_gateway.routing.keys import RoutingKey

                # user_id 取 "tui"：与 _maybe_register_godview 的 _user 兜底（... or _ch）
                # 同源，保证 GodView 订阅的 RoutingKey.user_id 与此处入站注册一致。
                _tui_rk = RoutingKey(
                    user_id="tui",
                    channel_id=route.channel_id,
                    app_id="default",
                    agent_ref=_resolved_agent_ref,
                    session_id=session_id,
                )
                if deferred_switch:
                    self._pending_tui_switches[request_key].routing_key = _tui_rk
                try:
                    await route.ws_channel.register_ws(
                        ws, None if deferred_switch or not binds_session else _tui_rk,
                        evict_previous=route.channel_id == "tui" and binds_session,
                    )
                    _ws_id_for_metadata = getattr(ws, "_jiuwen_ws_id", "") or ""
                except Exception:
                    logger.warning(
                        "GatewayServer delegate _register to ws_channel failed: channel_id=%s session_id=%s",
                        route.channel_id, session_id, exc_info=True,
                    )

            # 从 params 中提取 cwd/project_dir 等入口专属键；身份投影统一走
            # build_message_metadata，TUI 的身份事实来自握手缓存 + 头（不接门禁）。
            from agent_gateway.common.request_identity import build_message_metadata

            extra: dict[str, Any] = {"method": method}
            if _ws_id_for_metadata:
                extra["ws_id"] = _ws_id_for_metadata
            cwd = params.get("cwd")
            if cwd and isinstance(cwd, str) and cwd.strip():
                extra["cwd"] = cwd.strip()
            project_dir = params.get("project_dir")
            if project_dir and isinstance(project_dir, str) and project_dir.strip():
                extra["project_dir"] = project_dir.strip()
                # 记录会话首条消息时所在的 git 分支，供 /resume 按分支过滤（Ctrl+B）。
                # 非 git/detached/失败时为哨兵 "HEAD"。
                from agent_gateway.common.paths import resolve_git_branch

                extra["git_branch"] = resolve_git_branch(project_dir.strip())
            client_timeout_ms = coerce_client_timeout_ms(data.get("timeout_ms"))
            if route.channel_id == "tui" and client_timeout_ms is not None:
                extra["client_timeout_ms"] = client_timeout_ms

            metadata = build_message_metadata(
                # 只有 TUI 把连接身份投影进 metadata；ACP 没有主体身份，
                # 不得因 Message.user_id 存在就新增 metadata.user_id。
                user_id=req_user_id if route.channel_id == "tui" else None,
                routing=getattr(ws, "_web_routing", None),
                extra=extra,
            )

            is_stream = bool(data.get("is_stream", False))

            msg = Message(
                id=upstream_id,
                type="req",
                channel_id=route.channel_id,
                session_id=session_id,
                params=params,
                timestamp=time.time(),
                ok=True,
                req_method=req_method,
                mode=mode,
                metadata=metadata,
                is_stream=is_stream,
                # V2: 透传 agent_ref 到请求 Message，经 E2A 线协议传到 AgentServer，
                # 响应侧 chunk/response 回带，gateway 查找侧 3 元组匹配（设计 §6.3）。
                # 阶段2：tui ws_channel route 用合成的 _resolved_agent_ref（与 _register /
                # GodView 同源）；非 ws_channel route 保留原 _agent_ref。
                agent_ref=_resolved_agent_ref,
                user_id=req_user_id,
            )

            if self._on_message_cb is not None:
                try:
                    result = self._on_message_cb(msg)
                    if asyncio.iscoroutine(result):
                        await result
                except BaseException:
                    if deferred_switch:
                        self._release_pending_tui_switch(pending_switch)
                    raise

            # Forwarded unknown methods must not fall through to the generic
            # "unknown method" error after the upstream callback accepted them.
            if selected_route is not None:
                if (
                    not selected_route.continue_local
                    or forward_unknown
                    or method in route.forward_no_local_handler_methods
                ):
                    return
            elif route.channel_id == "acp" or forward_unknown:
                return

            # 如果在 forward_no_local_handler_methods 中，不需要本地 ack
            if selected_route is None and method in route.forward_no_local_handler_methods:
                return

        # 2. 本地 handler：发 ack 或纯本地处理
        local_handler = route.local_handlers.get(method)
        if local_handler is not None:
            if session_key is not None and binds_session:
                await self._bind_request_session(route, session_id, ws)
            try:
                await self._invoke_local_handler(
                    local_handler,
                    _LocalHandlerContext(
                        ws=ws,
                        req_id=req_id,
                        params=params,
                        session_id=session_id,
                        user_id=req_user_id,
                    ),
                )
            except Exception as e:
                ws_closed = bool(getattr(ws, "closed", False))
                if ws_closed:
                    logger.warning("GatewayServer local handler aborted on closed ws (%s): %s", method, e)
                    return
                logger.error("GatewayServer local handler error (%s): %s", method, e)
                try:
                    await self.send_response(
                        ws, req_id, ok=False,
                        error=f"handler error: {e}", code="INTERNAL_ERROR",
                    )
                except Exception:
                    logger.debug(
                        "GatewayServer failed to send handler error response: method=%s id=%s",
                        method,
                        req_id,
                        exc_info=True,
                    )
            return

        # 3. 无 forward 也无本地 handler
        await ws.send(
            json.dumps(
                {"type": "res", "id": req_id, "ok": False, "error": f"unknown method: {method}"},
                ensure_ascii=False,
            )
        )
