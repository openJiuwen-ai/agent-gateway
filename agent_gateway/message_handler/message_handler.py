# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""MessageHandler - 消息处理抽象与双队列实现（入队经 AgentServerClient 发往 AgentServer）."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import time
from abc import ABC
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from enum import Enum
from html import escape
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, Literal

from e2a.constants import (
    E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
    E2A_INTERNAL_CANCEL_SOURCE_KEY,
    E2A_WIRE_INTERNAL_METADATA_KEYS,
)
from e2a.hooks import GatewayChatHookContext, GatewayHookEvents
from e2a.message import (
    PROMPT_SUGGESTION_READY_EVENT,
    SESSION_REQUEST_COMPLETED_EVENT,
    TEAM_ATTACH_ONLY_PARAM,
    TOPIC_STARTERS_CONTROL_CHANGED_EVENT,
    TOPIC_STARTERS_READY_EVENT,
    EventType,
)

from agent_gateway.telemetry import (
    attach_message_trace, bind_agent_request_trace, bind_message_trace,
    bind_request_trace, complete_request_trace, current_request_trace,
    get_message_trace, queue_request_trace, queue_response_trace,
    release_message_trace, release_queued_message_traces, release_request_continuation,
    release_response_trace, retain_request_continuation, trace_stage,
)
from agent_gateway.channel_manager.base import ChannelType
from agent_gateway.common.hooks_config import load_hooks_config
from agent_gateway.common.host_services import (
    install_runtime_wake_handler,
    restore_runtime_wake_handler,
)
from agent_gateway.common.interrupt_resume import answers_paused_calls
from agent_gateway.common.mode_matrix import (
    DEPRECATION_MAP,
    MODE_ALIASES,
    NEW_AGENT_CODE_NORMAL,
    NEW_AGENT_CODE_PLAN,
    NEW_AGENT_WORK_NORMAL,
    NEW_AGENT_WORK_PLAN,
    NEW_CANONICAL_MODES,
    NEW_TEAM_CODE_NORMAL,
    deprecate_mode,
    is_ptc_mode,
    is_team_mode,
)
from agent_gateway.common.cron_events import CRON_SESSION_STREAM_KEY
from agent_gateway.common.revision_watermark import RevisionWatermark, read_revision
from agent_gateway.channel_manager.im_platforms.message_dedup import MessageDeduplicator
from agent_gateway.hooks.handler import GatewayHookHandler
from agent_gateway.im_pipeline.session_input import (
    prepare_im_session_input,
    steer_busy_im_chat,
)
from agent_gateway.message_handler.command_parser.slash_command import (
    ParsedControlAction,
    parse_channel_control_text,
)
from agent_gateway.message_handler.evolution_approval import (
    EvolutionApprovalCoordinator,
    ensure_regular_evolution_approval_metadata,
    is_evolution_approval_payload,
    is_interrupt_evolution_approval_answer_payload,
)
from agent_gateway.message_handler.join_exit_handlers import JoinExitHandlers
from agent_gateway.message_handler.inline_attachments import (
    DEFAULT_TOTAL_INLINE_BYTES,
    file_reference,
    read_inline_file,
)
from agent_gateway.message_handler.prompts.review_prompt import build_review_prompt
from agent_gateway.message_handler.prompts.security_review_prompt import (
    GitPreExecError,
    _run_security_review_git,
    build_security_review_prompt,
)
from agent_gateway.message_handler.web_status_recovery import WebChatStatus, WebStatusRecovery
from agent_gateway.routing.agent_request_timeout import (
    send_agent_request_with_timeout,
)
from agent_gateway.routing.keys import AgentRef, RoutingKey, make_delivery_target
from agent_gateway.routing.session_map import SessionMap
from agent_gateway.routing.session_sharing import SessionSharingRegistry, SubRole
from agent_gateway.runtime.events import is_failed_agent_chunk
from agent_gateway.runtime.session_input import (
    resolve_session_input_mode,
    validate_session_input,
)

from agent_gateway.channel_manager.persistent_events import FeishuInboundEvent, InboundDisposition
from agent_gateway.extensions_v2.business_models import (
    BoundSession, BusinessContext, BusinessMessage, DirectResponse, Dropped, NormalizedMessages,
    NormalizeInput, Rejected, SessionBindInput,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business

logger = logging.getLogger(__name__)


def _audit_chat_interrupt(msg: Any, *, success: bool, message: str) -> None:
    """真正取消生成之后记一条。成功 UA，取消失败或抛错 EVT。"""
    try:
        from agent_gateway.enterprise.capabilities.audit.audit_emit import (
            emit_audit_evt,
            emit_audit_ua,
        )

        fields = {
            "UID": str(getattr(msg, "user_id", None) or "").strip() or "-",
            "session_id": str(getattr(msg, "session_id", None) or ""),
            "request_id": str(getattr(msg, "id", None) or ""),
            "MSG": message,
        }
        if success:
            emit_audit_ua(
                SUBMDL="gateway", PROC="chat_interrupt", UA="chat_interrupt", **fields,
            )
        else:
            emit_audit_evt(
                SUBMDL="gateway", PROC="chat_interrupt", EVT="chat_interrupt", **fields,
            )
    except Exception:  # noqa: BLE001
        logger.debug("[MessageHandler] chat_interrupt audit skipped", exc_info=True)


def _audit_agent_push_handle(wire: dict[str, Any], exc: BaseException) -> None:
    """push 帧解析失败记 EVT。成功转发不打。"""
    try:
        from agent_gateway.enterprise.capabilities.audit.audit_emit import emit_audit_evt

        emit_audit_evt(
            SUBMDL="gateway",
            PROC="agent_push_handle",
            MSG=str(exc),
            EVT="agent_push_parse_failed",
            request_id=str(wire.get("request_id") or ""),
            session_id=str(wire.get("session_id") or ""),
        )
    except Exception:  # noqa: BLE001
        logger.debug("[MessageHandler] agent_push_handle audit skipped", exc_info=True)

_DEFER_SESSION_BIND_COMMIT: ContextVar[bool] = ContextVar(
    "defer_session_bind_commit", default=False,
)
_DIAGNOSIS_PUSH_EVENTS = frozenset({"trajectory.diagnosis.progress", "trajectory.diagnosis.status"})
_ACP_CHANNEL_ID = "acp"
_ACP_ORIGINAL_SESSION_ID_KEY = "acp_original_session_id"
# \mode 切换合法输入集：新 canonical + 旧 canonical（DEPRECATION_MAP.keys()）
# + 正式别名（MODE_ALIASES.keys()，如 team.plan / team.code）。
# 单一事实源，前置校验与分发同源，避免和 ModeSubcommand/_VALID_MODE_LINES 漂移。
# team.plan / team.code 不在 DEPRECATION_MAP 里（它们经 canonicalize_mode_text
# 先归一到 team.plan.normal / code.team，再 deprecate_mode 映到新 canonical），
# 故白名单必须显式并入 MODE_ALIASES.keys()，否则会被前置校验判「非法指令」。
_VALID_MODE_INPUTS: frozenset[str] = frozenset(
    NEW_CANONICAL_MODES | set(DEPRECATION_MAP.keys()) | set(MODE_ALIASES.keys())
)
# issue #4168: an unknown "team.*" mode is refused with the valid values
# listed. The gateway would treat it as a plain chat while the AgentServer
# runs it as a team round, leaving the client spinning forever.
_KNOWN_TEAM_MODE_INPUTS: tuple[str, ...] = tuple(
    sorted(mode for mode in _VALID_MODE_INPUTS if is_team_mode(mode))
)
_UNKNOWN_TEAM_MODE_NOTICE = (
    "不支持的模式 '{mode}'：以 team 开头的 mode 必须是已知的 Team 模式"
    "（{valid}）。请修正 mode 后重试。"
)
_KNOWN_PTC_MODE_INPUTS: tuple[str, ...] = tuple(
    sorted(mode for mode in _VALID_MODE_INPUTS if is_ptc_mode(mode))
)
_UNKNOWN_PTC_MODE_NOTICE = (
    "不支持的模式 '{mode}'：以 ptc 开头的 mode 必须是已知的 PTC 模式"
    "（{valid}）。请修正 mode 后重试。"
)
_TUI_DISCONNECT_CANCEL_GRACE_SECONDS = 60.0
_DEFAULT_INLINE_FILE_SIZE_LIMIT = 128 * 1024
# 停机收尾时单个后台任务等待取消的上限，与 ChannelManager 的同类常量一致。
_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS = 5.0
# 匹配消息文本中的 ``@path`` / ``@"quoted path"`` 文件引用，可带 ``#L10-20``
# 行号后缀（当前实现忽略行号，按整文件读取）。
_AT_FILE_REFERENCE_PATTERN = re.compile(
    r'(?P<prefix>(?:^|(?<=\s)))@(?:"(?P<quoted>[^"]+)"|(?P<plain>[^\s#]+))(?:#[^#\s]*)?'
)
# 定时任务会话里点允许之后，如果这一轮又冒出新的提问，纸条先留着。
_CRON_RESUME_PAUSE_EVENTS = frozenset({
    "chat.ask_user_question",
    "plan.approval_required",
    "harness.activate_interaction",
    "chat.invocation_paused",
})
_A2UI_OPEN_TAG_MARKER = "<a2ui-json>"
# A2UI 表单提交等结构化入站是 dict；BusinessMessage.text 合同要求 str。
# 规范化时用占位 text + metadata 暂存原文，转发 Agent 前再还原为 dict。
_STRUCTURED_CHAT_QUERY_META = "_gateway_structured_query"
# before_chat_request 钩子可改写的用户可见参数：变更时实时回推前端
# （chat.message_updated），避免前端气泡/模型显示停留在改写前的值。
_BEFORE_CHAT_HOOK_WATCH_PARAM_KEYS = ("query", "model_name")
# Shown when a channel with streaming disabled asks for a team round. The team
# runtime streams member events as they happen and has no non-streaming entry
# point, so the request is refused rather than silently downgraded.
_SESSION_OWNER_AUTH_WAIT_S = 20.0
# A cancelled ACP prompt receipt is best effort: never let a full outbound
# queue or a stalled channel delay local cancellation and cleanup.
_ACP_CANCEL_RECEIPT_TIMEOUT_S = 1.0
# Local consumer governance must not wait for the full AgentServer RPC timeout
# when an interrupt response or an extension handler stalls.
_CANCEL_GOVERNANCE_TIMEOUT_S = 2.0
# The "session owner not logged in or login expired" hint fires on every
# chat.send for a free-model session without a login, so it is logged at most
# once per session per window. Module-level state on purpose: MessageHandler is
# a singleton and the gate is testable on its own.
_LOGIN_EXPIRED_LOG_WINDOW_S = 60.0
_login_expired_log_last: dict[str, float] = {}


def _session_model_lookup_identity(env: "E2AEnvelope") -> dict[str, Any]:
    """Keep AG-UI's internal session.get_metadata on the verified chat.send route."""
    from agent_gateway.enterprise.user_plane_auth.enabled import user_plane_enabled

    lookup: dict[str, Any] = {"user_id": str(getattr(env, "user_id", "") or "").strip() or None}
    if getattr(env, "channel", None) != "ag-ui" or not user_plane_enabled():
        return lookup

    from agent_gateway.common.request_identity import (
        USER_GROUPS_METADATA_KEY, build_message_metadata, web_routing_identity,
    )

    # Copy the tenant and membership only. Never forward credentials or app state.
    context = env.channel_context or {}
    identity = web_routing_identity(context)
    groups = context.get(USER_GROUPS_METADATA_KEY)
    lookup["route_metadata"] = build_message_metadata(
        user_id=lookup["user_id"],
        routing={key: identity[key] for key in ("group_id", "bot_id") if key in identity},
        extra={USER_GROUPS_METADATA_KEY: dict(groups)} if isinstance(groups, dict) else None,
    )
    return lookup


def _login_expired_log_allowed(session_id: str) -> bool:
    """Whether the login-expired hint may be logged now for ``session_id``."""
    key = session_id or ""
    now = time.monotonic()
    last = _login_expired_log_last.get(key)
    if last is not None and now - last < _LOGIN_EXPIRED_LOG_WINDOW_S:
        return False
    # Keep the table bounded: prune expired entries once it grows past 256.
    if len(_login_expired_log_last) > 256:
        for stale in [
            k for k, t in _login_expired_log_last.items()
            if now - t >= _LOGIN_EXPIRED_LOG_WINDOW_S
        ]:
            _login_expired_log_last.pop(stale, None)
    _login_expired_log_last[key] = now
    return True


_LOGIN_HINT_NO_OWNER = (
    "该会话使用的是登录华为账号获得的限时免费模型。"
    "请先在网页端打开这个会话，用该模型发送一条消息，之后即可在这里继续使用。"
)
_LOGIN_HINT_OWNER_LOGGED_OUT = (
    "该会话的免费模型使用网页端登录的华为账号额度，但该账号已退出或登录已过期。"
    "请在网页端重新登录后再试。"
)
_LOGIN_HINT_RETRY = "暂时无法获取网页端登录的华为账号凭据，请稍后重试。"
_NON_STREAM_TEAM_NOTICE = (
    "集群模式需要开启流式输出才能运行（成员协作事件是流式下发的）。"
    "请在该通道配置中开启 enable_streaming，或改用单 Agent 模式。"
)
_NON_STREAM_PTC_NOTICE = (
    "PTC 模式需要开启流式输出才能运行（run_code/wait_code 执行事件是流式下发的）。"
    "请在该通道配置中开启 enable_streaming，或改用单 Agent 模式。"
)
_DELIVERY_IDENTITY_METADATA_KEYS = frozenset({
    "app_id",
    "chat_type",
    "im_chat_type",
    "feishu_chat_id",
    "feishu_open_id",
    "open_id",
    "im_sender_user_id",
    "im_thread_id",
})

_SESSION_BIND_PARAM_KEYS = frozenset({
    "mode",
    "project_id",
    "project_dir",
    "work_mode",
    "model_name",
})

_SESSION_BIND_METADATA_KEYS = _DELIVERY_IDENTITY_METADATA_KEYS | frozenset({
    "external_session_id",
    "member_name",
})


def apply_a2ui_text_fallback_to_gateway_payload(
    payload: dict[str, Any],
    *,
    channel_id: str,
) -> dict[str, Any]:
    """Convert A2UI blocks to text for non-Web channel payloads."""
    if not any(_A2UI_OPEN_TAG_MARKER in value for value in payload.values() if isinstance(value, str)):
        return payload

    from agent_gateway.runtime.a2ui_text import apply_non_web_text_fallback_to_payload

    return apply_non_web_text_fallback_to_payload(payload, channel_id=channel_id)


def normalize_legacy_health_check_relay_payload(
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Normalize the pre-split probe relay before channel fan-out."""
    if payload.get("event_type") != "heartbeat.relay":
        return payload
    payload["event_type"] = "health_check.relay"
    if "health_check" not in payload and "heartbeat" in payload:
        payload["health_check"] = payload["heartbeat"]
    return payload



class ChannelMode(str, Enum):
    AGENT = "agent"
    # 历史值：plan / fast 已合并为 agent，保留以兼容旧持久化 channel state。
    AGENT_PLAN = "agent.plan"
    AGENT_FAST = "agent.fast"
    CODE_PLAN = "code.plan"
    CODE_NORMAL = "code.normal"
    CODE_TEAM = "code.team"
    TEAM = "team"
    TEAM_PLAN = "team.plan.normal"
    TEAM_PLAN_NORMAL = "team.plan.normal"
    TEAM_PLAN_CODE = "team.plan.code"
    # 新三段命名 canonical（P2 引入；旧成员保留以兼容历史持久化反解析）。
    AGENT_WORK_NORMAL = "agent.work.normal"
    AGENT_WORK_PLAN = "agent.work.plan"
    AGENT_CODE_NORMAL = "agent.code.normal"
    AGENT_CODE_PLAN = "agent.code.plan"
    MINIMAL = "minimal"
    TEAM_WORK_NORMAL = "team.work.normal"
    TEAM_WORK_PLAN = "team.work.plan"
    TEAM_CODE_NORMAL = "team.code.normal"
    TEAM_CODE_PLAN = "team.code.plan"
    PTC_WORK_NORMAL = "ptc.work.normal"
    PTC_WORK_PLAN = "ptc.work.plan"
    PTC_CODE_NORMAL = "ptc.code.normal"
    PTC_CODE_PLAN = "ptc.code.plan"

    @classmethod
    def is_team_mode(cls, mode: str) -> bool:
        """Return True if *mode* resolves to any team variant (case-insensitive)."""
        return is_team_mode(mode)

    @classmethod
    def is_ptc_mode(cls, mode: str) -> bool:
        """Return True if *mode* resolves to any PTC variant (case-insensitive)."""
        return is_ptc_mode(mode)


def channel_mode_from_str(mode_str: str) -> ChannelMode:
    """把任意 mode 字符串归一到 :class:`ChannelMode`。

    与 ``/mode`` 分发同源：``deprecate_mode`` 先把旧 canonical（含 team.plan 等
    别名）静默映射到新 canonical，再用 ``ChannelMode`` 直接构造；不在
    :data:`NEW_CANONICAL_MODES` 的串（如未知值、未迁移值）兜底为
    :attr:`ChannelMode.AGENT`。集中此逻辑避免 ``_get_channel_default_state``、
    ``handle_mode_switch``、``_external_session_aliases`` 等多处手抄。
    """
    new_mode_str = deprecate_mode(mode_str)
    if new_mode_str in NEW_CANONICAL_MODES:
        try:
            return ChannelMode(new_mode_str)
        except ValueError:
            logger.warning(
                "channel_mode_from_str: new canonical '%s' 命中 NEW_CANONICAL_MODES "
                "但 ChannelMode 构造失败，兜底 AGENT (raw=%r)",
                new_mode_str, mode_str,
            )
            pass
    if new_mode_str != (mode_str or "").strip().lower():
        logger.debug(
            "channel_mode_from_str: '%s' -> new canonical '%s' (非 NEW_CANONICAL_MODES，兜底 AGENT)",
            mode_str, new_mode_str,
        )
    else:
        logger.debug(
            "channel_mode_from_str: '%s' 未命中 NEW_CANONICAL_MODES，兜底 AGENT",
            mode_str,
        )
    return ChannelMode.AGENT


# ``/switch`` 子指令判据：``state.mode`` 经 ``handle_mode_switch`` 落定后必为新
# canonical，旧枚举成员（AGENT / AGENT_PLAN / CODE_PLAN / CODE_TEAM …）永不命中，
# 故判据改查新 canonical 字符串集合，行为与旧 ``in (ChannelMode.X, ...)`` 等价。
# 历史等价：``agent`` / ``agent.plan`` / ``agent.fast`` → 新 ``agent.work.*``；
# ``code.plan`` / ``code.normal`` / ``code.team`` → 新 ``agent.code.plan`` /
# ``agent.code.normal`` / ``team.code.normal``。
_SWITCH_AGENT_WORK_MODES: frozenset[str] = frozenset(
    {NEW_AGENT_WORK_NORMAL, NEW_AGENT_WORK_PLAN}
)
_SWITCH_CODE_MODES: frozenset[str] = frozenset(
    {NEW_AGENT_CODE_PLAN, NEW_AGENT_CODE_NORMAL, NEW_TEAM_CODE_NORMAL}
)


@dataclass
class ChannelControlState:
    session_id: str | None = None
    mode: ChannelMode = ChannelMode.AGENT


@dataclass
class NewSessionCancelParams:
    """\\new_session 时取消旧会话并发通知所需的具名参数（避免过长形参列表）。"""

    user_infos: dict[str, Any]
    channel_id: str
    reply_session_id: str | None
    new_sid: str
    old_sid: str | None


@dataclass
class ModeChangeCancelParams:
    """\\mode 切换时取消旧会话并发通知所需的具名参数。"""

    user_infos: dict[str, Any]
    channel_id: str
    reply_session_id: str | None
    old_sid: str | None
    new_mode_label: str


if TYPE_CHECKING:
    from agent_gateway.auth.credential_access import CredentialAccess
    from agent_gateway.auth.session_login_bindings import SessionLoginBindings
    from e2a.agent_models import AgentResponse, AgentResponseChunk
    from e2a.models import E2AEnvelope
    from e2a.message import Message

    from agent_gateway.routing.agent_client import AgentServerClient


def _queue_maxsize_from_env(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if value <= 0:
        logger.warning(
            "[MessageHandler] %s=%s is invalid; using default %d",
            name,
            raw,
            default,
        )
        return default
    return value


# Bounded by default. A full user queue is surfaced as "busy" on the Web
# channel; robot_messages applies backpressure to the dispatch loop.
_USER_MESSAGE_QUEUE_MAXSIZE = _queue_maxsize_from_env(
    "GATEWAY_USER_MESSAGE_QUEUE_MAXSIZE", 1000,
)
_ROBOT_MESSAGE_QUEUE_MAXSIZE = _queue_maxsize_from_env(
    "GATEWAY_ROBOT_MESSAGE_QUEUE_MAXSIZE", 1000,
)


# ---------- 双队列实现：入队经 AgentServerClient 发往 AgentServer ----------
class MessageHandler(ABC):
    """
    维护两个异步消息队列，入队消息通过 AgentServerClient 发送给 AgentServer：

    - _user_messages：Channel 发来的消息，由内部转发循环消费并调用 agent_client.send_request
    - _robot_messages：AgentServer 的响应，由 ChannelManager 消费并派发到对应 Channel

    AgentServer 经 WebSocket 下行 **E2AResponse** 线 JSON；``WebSocketConnection`` 内
    （``e2a.wire_codec``）解析并还原为 ``AgentResponse`` / ``AgentResponseChunk``，
    本类仍通过 ``_response_to_message`` / ``_chunk_to_message`` 转为 ``Message`` 供 Channel 消费。

    单例模式：全局仅存在一个 MessageHandler 实例，可通过
    MessageHandler(client, session_login_bindings=...) 或 MessageHandler.get_instance(
        client, session_login_bindings=...
    ) 获取。
    """

    _instance: "MessageHandler | None" = None

    def __new__(cls, agent_client: "AgentServerClient", *args: Any, **kwargs: Any) -> "MessageHandler":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(
        self,
        agent_client: "AgentServerClient",
        *,
        session_login_bindings: "SessionLoginBindings",
    ) -> None:
        if getattr(self, "_singleton_initialized", False):
            return
        self._singleton_initialized = True
        self.agent_client = agent_client
        self._runtime_wake_handler = None
        self._previous_runtime_wake_handler = None
        self.on_chat_completed: Callable[[str, str], None] | None = None
        # (session_id, request_id, payload) of a next-input suggestion AgentServer generated.
        self.on_prompt_suggestion: Callable[[str, str, dict[str, Any]], Awaitable[None]] | None = None
        self.on_recommendation_event: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None
        # Chat requests that ended here before AgentServer answered: request_id -> session_id.
        self._awaiting_host_completion: dict[str, str] = {}
        self._user_messages: asyncio.Queue["Message"] = asyncio.Queue(
            maxsize=_USER_MESSAGE_QUEUE_MAXSIZE,
        )
        self._robot_messages: asyncio.Queue["Message"] = asyncio.Queue(
            maxsize=_ROBOT_MESSAGE_QUEUE_MAXSIZE,
        )
        self._running = False
        self._credential_access: CredentialAccess | None = None
        self._session_login_bindings = session_login_bindings
        self._forward_task: asyncio.Task | None = None
        self._deferred_put_tasks: set[asyncio.Task] = set()
        self._scheduler_stream_ids: set[str] = set()
        self._stream_tasks: dict[str, asyncio.Task] = {}  # request_id -> task
        self._stream_channels: dict[str, str] = {}  # request_id -> channel_id
        self._stream_sessions: dict[str, str | None] = {}  # request_id -> session_id
        self._stream_team_ids: dict[str, str] = {}  # request_id -> targeted expert
        self._stream_run_ids: dict[str, str | None] = {}  # request_id -> run_id
        self._stream_metadata: dict[str, dict[str, Any] | None] = {}  # request_id -> request metadata
        self._stream_processing_finished: set[str] = set()
        self._pending_team_pauses: dict[str, asyncio.Task] = {}
        # Session cancel runs off the forward loop. Later messages for the same
        # session wait here; other sessions keep moving.
        self._pending_session_cancels: dict[str, asyncio.Task] = {}
        # Each deferred item keeps the inbound session id from before channel
        # resolution. Republishing the rewritten id would allocate a new session.
        self._session_cancel_deferred: dict[str, list[tuple["Message", str | None]]] = {}
        self._session_cancel_waiters: dict[str, asyncio.Task] = {}
        self._pausing_consumers: set[asyncio.Task] = set()
        self._web_status = WebStatusRecovery()
        # server_push 路径已为本流下发过终态的 request_id。与上面那张表分开：
        # _stream_processing_finished 由 publish_stream_chunk() 对任何
        # is_processing=False 写入（含挂在本次请求上的外部专家终态），不能直接
        # 当作「本流自己的完成证据」，否则会吞掉本该补发的收尾 false。
        self._push_terminal_streams: set[str] = set()
        # Only an owner terminal, not a nested expert's false, suppresses EOF fallback.
        self._owner_terminal_streams: set[str] = set()
        # 版本化状态帧出站去重：同一 (事件, session, app 作用域) 只放行更高 revision，
        # 以及同一 (session, request) 每轮的权威终态只放行一次。这两张表让追加型消费方
        # （飞书等把每条状态帧渲染成一条消息的渠道）不再重复渲染上游重发的状态。
        # AgentServer 三条生产者路径（Front / Worker / Supervisor）都会把同一个会话
        # 投影 revision 附在帧上重发；Web 自己用 revision 单调门丢弃，网关此前是纯透传。
        self._status_frame_watermark = RevisionWatermark()
        self._status_terminal_requests = MessageDeduplicator()
        # AgentServer server_push frames only carry request_id. Keep the
        # authenticated owner so cron mutations and reverse E2A stay routed.
        self._stream_user_ids: dict[str, str] = {}
        self._stream_modes: dict[str, str] = {}  # request_id -> mode
        self._stream_emits_processing_status: dict[str, bool] = {}  # request_id -> emits chat.processing_status
        # request_id -> req_method value（如 chat.send / command.goal / history.get）。
        # 用于 processing_status=false 守卫：仅 chat.send(emit=True) 与 command.goal
        # 长流可挡住补发；history.get 等短只读流不得挡住。
        self._stream_methods: dict[str, str] = {}
        # 非流式 chat.send（如飞书 enable_streaming=False）任务追踪：rid -> mode。
        # 流式任务走 _stream_emits_processing_status；非流式 chat 不产生 processing_status，
        # 但同样是“用户发起的对话任务在跑”，配置保存锁须覆盖，故单列此集合。
        # value 存 mode（与 _stream_modes 同款），供 has_active_streams() 判断 team 排除用。
        self._active_chat_tasks: dict[str, str] = {}
        self._non_stream_chat_tasks: dict[str, asyncio.Task] = {}
        self._non_stream_chat_messages: dict[str, Message] = {}
        self._non_stream_chat_locks: dict[str, asyncio.Lock] = {}
        self._disconnect_cancel_tasks: dict[tuple[str, str], asyncio.Task] = {}
        self._stream_app_ids: dict[str, str] = {}  # request_id -> app_id, 多应用流式精确路由
        self._fire_and_forget_tasks: set[asyncio.Task] = set()  # prevent GC of fire-and-forget tasks
        self._server_push_lock = asyncio.Lock()
        # session_id -> pause request ids whose authoritative interrupt_result
        # has not been published yet. Server-push completion frames for those
        # sessions wait until the result is out so the frontend cannot stop
        # reading at ps{false} before it sees chat.interrupt_result (issue 8378).
        self._pause_result_pending: dict[str, set[str]] = {}
        self._deferred_pause_pushes: dict[str, list[dict[str, Any]]] = {}
        # session_id -> monotonically increasing sequence of session-owning
        # work registrations. A pause result window snapshots this sequence so
        # pre-existing unary chats or other consumers that pause does not cancel
        # are not mistaken for a newer round superseding the pause terminal.
        self._session_work_seq: dict[str, int] = {}
        self._pause_result_work_baseline: dict[str, int] = {}
        self._evolution_approval = EvolutionApprovalCoordinator()
        self._session_last_user_query: dict[str, str] = {}
        # session_id -> 最近一次人类发起请求的 (channel_id, member_name)。
        # team 模式下 file msg 不携带发起者身份（rid 固定为建会话那轮），send_file 定向
        # 投递时按 session_id 取最近发起者兜底（并发时可能取到另一 human，仅投错人不泄漏）。
        self._session_last_originator: dict[str, tuple[str, str]] = {}
        self._acp_session_aliases: dict[str, str] = {}  # external_session_id -> internal_session_id
        # internal_session_id -> every external id bound to it, in write order.
        # Lets a Session deletion drop all of its aliases without scanning the
        # map above, and keeps the reverse lookup constant time on the ACP
        # event hot path. The earliest entry stays first, so the reverse lookup
        # keeps returning the first external id that reached this Session.
        self._acp_alias_by_internal: dict[str, list[str]] = {}
        self._acp_session_alias_lock = asyncio.Lock()
        self._external_session_aliases: dict[tuple[str, str], str] = {}
        self._external_alias_by_internal: dict[str, list[tuple[str, str]]] = {}
        self._external_session_alias_lock = asyncio.Lock()

        # per-channel 控制状态：支持 \new_session / \mode 指令。
        # 使用 ChannelType 的 value 作为标准键，避免散落的硬编码字符串。
        self._control_channel_types = {
            ChannelType.FEISHU.value,
            ChannelType.XIAOYI.value,
            ChannelType.DINGTALK.value,
            ChannelType.WHATSAPP.value,
            ChannelType.WECOM.value,
            ChannelType.WECHAT.value,
        }
        # 使用 SessionMap 的 channel 族（由 config 中 gateway.session_map_scope 决定是否在 key 中含 user）
        # feishu 普通通道同样纳入：否则绑定决策把 msg.session_id 置 None 后，
        # _forward_loop 用 None 做 key 重新 get_or_create_channel_state，sid 写进
        # "feishu:None" 而复用查 "feishu:oc_xxx"，永远对不上，每条消息都新建 session、丢上下文。
        # 走 SessionMap 用 identity_key(provider,chat_id,bot_id[,user_id]) 查找，不依赖
        # msg.session_id，且落盘 session_map.json，顺带支持跨进程重启复用。
        self._session_map_channel_types = frozenset({
            "feishu",
            "feishu_enterprise",
        })
        self._channel_states: Dict[str, ChannelControlState] = {}

        self._session_map = SessionMap()
        self._session_sharing = SessionSharingRegistry()
        # 组合：/join /exit 团队成员管理逻辑（独立文件维护，通过 self._h 访问宿主能力）
        self._join_exit = JoinExitHandlers(self)
        self._cron_controller = None

        # IM Pipeline（数字分身）— None 时不执行，不影响原有逻辑
        self._inbound_pipeline = None   # type: Any  # IMInboundPipeline | None
        self._outbound_pipeline = None  # type: Any  # IMOutboundPipeline | None

        # 初始化 Gateway hooks handler
        try:
            from agent_gateway.common.config import get_config
            config_base = get_config()
            self._gateway_hooks_config = load_hooks_config(config_base)
            self._gateway_hook_handler = GatewayHookHandler(self._gateway_hooks_config)
        except Exception as e:
            logger.warning("[MessageHandler] Failed to init GatewayHookHandler: %s", e)
            self._gateway_hook_handler = None

    def get_session_sharing_registry(self) -> SessionSharingRegistry:
        """返回 SessionSharingRegistry 实例，供 V2 共享会话路由使用."""
        return self._session_sharing

    async def unregister_ws_subscriptions(self, channel_id: str, ws_id: str) -> int:
        """Remove physical subscriptions owned by a disconnected WebSocket."""
        return await self._session_sharing.unregister_by_ws_id(
            ws_id,
            channel_id=channel_id,
        )

    def set_inbound_pipeline(self, pipeline: Any) -> None:
        self._inbound_pipeline = pipeline

    def set_outbound_pipeline(self, pipeline: Any) -> None:
        self._outbound_pipeline = pipeline

        # 直接使用 jiuwenswarm.config 的 get_config_raw/set_config/update_channel_in_config
        # 避免在此处重复实现 config 模块加载逻辑。
        from agent_gateway.common.config import get_config_raw, update_channel_in_config

        self._get_config_raw = get_config_raw
        self._update_channel_in_config = update_channel_in_config

        self._register_agent_server_push_handler()

    def _register_agent_server_push_handler(self) -> None:
        """Attach the side-channel callback for local and routed clients."""
        # Bind by capability so routed AgentServer pushes also reach the Gateway cron store.
        setter = getattr(self.agent_client, "set_server_push_handler", None)
        if callable(setter):
            setter(self._handle_agent_server_push)

    def set_thinking_notice_handler(self, handler: Any | None) -> None:
        self._thinking_notice_handler = handler

    def set_result_delivery_handler(self, handler: Any | None) -> None:
        """Inject the Gateway's exact-app JM-09 delivery route."""
        self._result_delivery_handler = handler

    async def _resolve_response_language(self, msg: Any) -> str | None:
        """Resolve preferred language for review prompts.

        企业：Gateway DB 用户习惯表（按消息 ``user_id``）。
        个人：经 E2A 读 AgentServer；失败时回退本地 config。
        """
        from agent_gateway.enterprise import is_enterprise

        if is_enterprise():
            try:
                from agent_gateway.config.user_preference import get_user_preference_service

                language = await get_user_preference_service().get_language(
                    getattr(msg, "user_id", None)
                )
                return language if language in {"zh", "en"} else None
            except Exception as exc:  # noqa: BLE001 - prompt falls back to local config
                logger.warning(
                    "[MessageHandler] enterprise preferred_language resolve failed: %s",
                    exc,
                )
                return None

        try:
            from e2a.gateway_normalize import e2a_from_agent_fields
            from e2a.message import ReqMethod

            env = e2a_from_agent_fields(
                request_id=f"locale-get-{secrets.token_hex(6)}",
                channel_id=str(getattr(msg, "channel_id", "") or ""),
                req_method=ReqMethod.LOCALE_GET_CONF,
                params={},
                is_stream=False,
                timestamp=time.time(),
                user_id=getattr(msg, "user_id", None),
                session_id=getattr(msg, "session_id", None),
            )
            response = await send_agent_request_with_timeout(
                self.agent_client,
                env,
                label="locale.get_conf",
                timeout_seconds=5.0,
            )
            payload = getattr(response, "payload", None)
            if not getattr(response, "ok", False) or not isinstance(payload, dict):
                return None
            language = str(payload.get("preferred_language") or "").strip().lower()
            return language if language in {"zh", "en"} else None
        except Exception as exc:  # noqa: BLE001 - prompt falls back to local config
            logger.warning("[MessageHandler] locale.get_conf failed: %s", exc)
            return None

    async def _build_security_review_prompt(
        self,
        msg: Any,
        extra_arg: str,
        cwd: str | None,
    ) -> str:
        """Build the security-review prompt without serializing git and locale RPC."""
        if cwd is None:
            language = await self._resolve_response_language(msg)
            return build_security_review_prompt(extra_arg, cwd, language=language)

        loop = asyncio.get_running_loop()
        language_task = asyncio.create_task(self._resolve_response_language(msg))
        git_task = loop.run_in_executor(None, _run_security_review_git, cwd)
        try:
            language, git_outputs = await asyncio.gather(language_task, git_task)
        except GitPreExecError:
            language_task.cancel()
            raise
        return build_security_review_prompt(
            extra_arg,
            cwd,
            language=language,
            git_outputs=git_outputs,
        )

    def set_feishu_group_handler(self, handler: Any | None) -> None:
        self._feishu_group_handler = handler

    async def handle_persistent_feishu_event(
        self, event: FeishuInboundEvent
    ) -> InboundDisposition:
        """Hand a bound Feishu event to AgentServer before personal message handling."""
        if not isinstance(event, FeishuInboundEvent) or not (
            isinstance(event.expected_agent_id, str) and event.expected_agent_id.strip()
        ):
            return InboundDisposition.UNCLAIMED

        from uuid import uuid4

        from e2a.models import E2AEnvelope
        from e2a.message import ReqMethod

        response = await self.agent_client.send_request(
            E2AEnvelope(
                request_id=f"jm08_{uuid4().hex}",
                channel="feishu",
                user_id=event.sender_id,
                chat_id=event.chat_id,
                method=ReqMethod.JIUWENMATE_FEISHU_INBOUND.value,
                params={"event": event.to_payload()},
            )
        )
        payload = getattr(response, "payload", None)
        if not getattr(response, "ok", False) or not isinstance(payload, dict):
            return InboundDisposition.REJECTED
        try:
            return InboundDisposition(payload.get("disposition"))
        except (TypeError, ValueError):
            return InboundDisposition.REJECTED

    async def handle_persistent_dingtalk_event(self, event) -> InboundDisposition:
        """Forward a claimed DingTalk event without entering ordinary chat routing."""
        from uuid import uuid4
        from e2a.models import E2AEnvelope
        from e2a.message import ReqMethod

        response = await self.agent_client.send_request(E2AEnvelope(
            request_id=f"jm21_{uuid4().hex}", channel="dingtalk", user_id=event.sender_staff_id,
            chat_id=event.conversation_id, method=ReqMethod.JIUWENMATE_DINGTALK_INBOUND.value,
            params={"event": event.to_payload()},
        ))

        payload = getattr(response, "payload", None)
        if not getattr(response, "ok", False) or not isinstance(payload, dict):
            return InboundDisposition.REJECTED
        try:
            return InboundDisposition(payload.get("disposition"))
        except (TypeError, ValueError):
            return InboundDisposition.REJECTED

    async def handle_persistent_welink_event(self, event: dict[str, Any]) -> InboundDisposition:
        """Hand one polled WeLink group message to the bound colleague."""
        from uuid import uuid4

        from e2a.models import E2AEnvelope
        from e2a.message import ReqMethod
        from agent_gateway.channel_manager.im_platforms.welink.facts import WelinkInboundEvent

        try:
            parsed = event if isinstance(event, WelinkInboundEvent) else WelinkInboundEvent.from_payload(event)
        except (TypeError, ValueError):
            return InboundDisposition.REJECTED
        response = await self.agent_client.send_request(
            E2AEnvelope(
                request_id=f"welink_{uuid4().hex}",
                channel="welink",
                user_id=parsed.sender_id,
                chat_id=parsed.chat_id,
                method=ReqMethod.JIUWENMATE_WELINK_INBOUND.value,
                params={"event": parsed.to_payload()},
            )
        )
        payload = getattr(response, "payload", None)
        if not getattr(response, "ok", False) or not isinstance(payload, dict):
            return InboundDisposition.RETRYABLE
        try:
            return InboundDisposition(payload.get("disposition"))
        except (TypeError, ValueError):
            return InboundDisposition.RETRYABLE

    async def _handle_feishu_group_push(self, payload: dict[str, Any]) -> None:
        from e2a.models import E2AEnvelope
        from e2a.message import ReqMethod

        query_id = payload.get("query_id")
        if not isinstance(query_id, str) or not query_id:
            return
        handler = getattr(self, "_feishu_group_handler", None)
        result = {"status": "unknown"}
        try:
            if callable(handler):
                candidate = await handler(payload)
                statuses = {"ok", "unknown"} if payload.get("message_ids") else {"active", "left", "unknown"}
                if isinstance(candidate, dict) and candidate.get("status") in statuses:
                    result = candidate
            await self.agent_client.send_request(E2AEnvelope(
                request_id=f"jm11_{query_id}", channel="feishu", method=ReqMethod.JIUWENMATE_GROUP_RESPONSE.value,
                params={**result, "query_id": query_id, "app_id": payload.get("app_id"),
                        "chat_id": payload.get("chat_id")},
            ))
        except Exception:
            logger.warning("[JM-11] membership response unavailable")

    async def _handle_thinking_notice_push(self, payload: dict[str, Any]) -> None:
        """Send a waiting line on the route's channel and return the platform receipt."""
        from uuid import uuid4

        from e2a.models import E2AEnvelope
        from e2a.message import ReqMethod

        idempotency_key = payload.get("idempotency_key")
        channel = payload.get("channel")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            return
        if not isinstance(channel, str) or not channel.strip():
            return
        handler = getattr(self, "_thinking_notice_handler", None)
        if not callable(handler):
            result: dict[str, Any] = {"outcome": "pending", "error_code": "CHANNEL_ROUTE_UNAVAILABLE"}
        else:
            try:
                candidate = await handler(dict(payload))
                result = candidate if isinstance(candidate, dict) else {}
            except Exception as exc:
                logger.warning(
                    "[MessageHandler] thinking notice outcome unknown: key=%s error_type=%s",
                    idempotency_key,
                    type(exc).__name__,
                )
                result = {"outcome": "unknown", "error_code": "THINKING_NOTICE_ERROR"}
        outcome = result.get("outcome")
        if outcome not in {"delivered", "failed", "unknown", "pending"}:
            outcome = "unknown"
        external_message_id = result.get("external_message_id")
        if outcome == "delivered" and not (isinstance(external_message_id, str) and external_message_id.strip()):
            outcome = "unknown"
        envelope = E2AEnvelope(
            request_id=f"jm23_ack_{uuid4().hex}",
            channel=channel,
            method=ReqMethod.JIUWENMATE_THINKING_NOTICE_ACK.value,
            params={
                "idempotency_key": idempotency_key,
                "outcome": outcome,
                "external_message_id": external_message_id if outcome == "delivered" else None,
                "error_code": result.get("error_code") if outcome != "delivered" else None,
            },
        )
        try:
            response = await self.agent_client.send_request(envelope)
            if not getattr(response, "ok", False):
                logger.warning("[MessageHandler] thinking notice ACK was not accepted: key=%s", idempotency_key)
        except Exception as exc:
            logger.warning(
                "[MessageHandler] thinking notice ACK failed: key=%s error_type=%s",
                idempotency_key,
                type(exc).__name__,
            )

    async def _handle_result_delivery_push(self, payload: dict[str, Any]) -> None:
        """Send a persistent result through Gateway and return its platform receipt over E2A."""
        from uuid import uuid4

        from e2a.models import E2AEnvelope
        from e2a.message import ReqMethod

        delivery_id = payload.get("delivery_id")
        stage = payload.get("stage")
        if not isinstance(delivery_id, str) or not delivery_id.strip() or stage != "send":
            return

        handler = getattr(self, "_result_delivery_handler", None)
        if not callable(handler):
            result: dict[str, Any] = {"outcome": "pending", "error_code": "CHANNEL_ROUTE_UNAVAILABLE"}
        else:
            try:
                candidate = await handler(dict(payload))
                result = candidate if isinstance(candidate, dict) else {}
            except Exception as exc:  # the platform may have accepted the send before an error surfaced
                logger.warning(
                    "[MessageHandler] JM-09 delivery outcome unknown: delivery_id=%s error_type=%s",
                    delivery_id,
                    type(exc).__name__,
                )
                result = {"outcome": "unknown", "error_code": "GATEWAY_DELIVERY_ERROR"}

        outcome = result.get("outcome")
        if payload.get("operation") == "reconcile" and outcome == "pending":
            outcome = "unknown"
        if outcome not in {"delivered", "failed", "unknown", "pending"}:
            outcome = "unknown"
        external_message_id = result.get("external_message_id")
        if outcome == "delivered" and not (
            isinstance(external_message_id, str) and external_message_id.strip()
        ):
            outcome = "unknown"
        ack = {
            "delivery_id": delivery_id,
            "stage": stage,
            "outcome": outcome,
            "external_message_id": external_message_id if outcome == "delivered" else None,
            "error_code": result.get("error_code") if outcome != "delivered" else None,
        }
        if payload.get("operation") == "validate_handoff":
            ack["operation"] = "validate_handoff"
            if isinstance(result.get("handoff_target_valid"), bool):
                ack["handoff_target_valid"] = result["handoff_target_valid"]
        file_key = result.get("file_key")
        if isinstance(file_key, str) and file_key.strip():
            ack["file_key"] = file_key
        envelope = E2AEnvelope(
            request_id=f"jm09_ack_{uuid4().hex}",
            channel=payload.get("channel", "feishu"),
            method=ReqMethod.JIUWENMATE_DELIVERY_ACK.value,
            params=ack,
        )
        try:
            response = await self.agent_client.send_request(envelope)
            if not getattr(response, "ok", False):
                logger.warning("[MessageHandler] JM-09 ACK was not persisted: delivery_id=%s", delivery_id)
        except Exception as exc:
            logger.warning(
                "[MessageHandler] JM-09 ACK request failed: delivery_id=%s error_type=%s",
                delivery_id,
                type(exc).__name__,
            )

    @classmethod
    def get_instance(
        cls,
        agent_client: "AgentServerClient | None" = None,
        *,
        session_login_bindings: "SessionLoginBindings | None" = None,
    ) -> "MessageHandler":
        """获取单例实例。

        - 若实例已存在：可直接调用 get_instance() 或 get_instance(None)，无需传入 client。
        - 若尚未创建：需同时传入 agent_client 和 session_login_bindings。
        """
        if cls._instance is not None:
            return cls._instance
        if agent_client is None:
            raise RuntimeError(
                "MessageHandler 尚未初始化，请先使用 MessageHandler(client, session_login_bindings=...) 创建"
            )
        if session_login_bindings is None:
            raise TypeError("get_instance() missing required keyword-only argument: 'session_login_bindings'")
        return cls(agent_client, session_login_bindings=session_login_bindings)

    @classmethod
    def try_get_instance(cls) -> "MessageHandler | None":
        """已创建则返回单例；尚未初始化返回 ``None``，不抛。"""
        return cls._instance

    @staticmethod
    def extract_session_id_from_ref(session_ref: str | None) -> str | None:
        """从 session_ref 提取 session_id。

        支持两种格式：
        - 完整: team_<name>_session_<id> → 提取 <id>
        - 简化: <session_id> → 直接返回
        """
        if not session_ref:
            return None
        parts = session_ref.split("_session_")
        if len(parts) == 2:
            return parts[1]
        # 简化格式：直接就是 session_id（如 sess_xxx）
        return session_ref

    @staticmethod
    def extract_team_name_from_ref(session_ref: str | None) -> str:
        if not session_ref:
            return "unknown"
        prefix = session_ref.replace("team_", "", 1)
        return prefix.split("_session_")[0]

    @staticmethod
    def resolve_app_id(msg: "Message") -> str:
        """从 Message 提取有效的 app_id。

        msg.app_id 是 V2 新增字段，渠道尚未迁移填充（始终为 None）；
        兜底读 msg.bot_id——渠道已将其设为 channel.config.app_id。
        修复后后续可将 msg.bot_id 逐步迁移为 msg.app_id。
        """
        return getattr(msg, "app_id", None) or getattr(msg, "bot_id", None) or "default"

    async def handle_message(self, msg: "Message") -> None:
        """Channel 同步回调：将消息放入 user_messages 队列，由转发循环发给 AgentServer."""
        # 非控制指令: 反查发送者身份
        result = self._session_sharing.resolve_member_by_user(
            msg.channel_id,
            MessageHandler.resolve_app_id(msg),
            msg.user_id or (msg.metadata or {}).get("im_sender_user_id", ""),
            chat_id=(msg.metadata or {}).get("im_thread_id", "") if isinstance(msg.metadata, dict) else "",
        )
        if result:
            sid, mname = result
            # V2: whoami 命中时始终覆盖为 team session_id，
            # 因为 IM 消息的 session_id 是 chat_id（如 oc_xxx），
            # 不加覆盖则消息发到错误 session，LLM 视为普通对话。
            msg.session_id = sid
            msg.metadata = dict(msg.metadata or {})
            msg.metadata["member_name"] = mname

        self._remember_user_query_context(msg)
        attach_message_trace(msg)
        queue_request_trace(msg)
        if getattr(self, "_trace_request_stopped", False):
            release_message_trace(msg, requests=True)
        await self._user_messages.put(msg)
        logger.debug(
            "[MessageHandler] _user_messages 入队: id=%s channel_id=%s session_id=%s",
            msg.id, msg.channel_id, msg.session_id,
        )

    async def _maybe_register_godview(self, msg: "Message") -> None:
        """V2: auto-register a GodView subscriber for the channel.

        Called from _forward_loop after _decide_channel_session, so msg.session_id is
        already the real team session_id (not the inbound chat_id like oc_xxx) and
        msg.params.mode has been injected. Registering here ensures GodView lands
        under the same session_id that team-event dispatch uses, so fan_out's
        godview intent can resolve.

        Trigger when:
        - params.mode is a team variant (team / code.team / team.plan), or
        - session already has subscribers (already a team session; web mode may be "agent")
        """
        if not msg.session_id:
            return
        req_method = str(getattr(getattr(msg, "req_method", None), "value", "") or "")
        # External publishers share the Web/TUI transport endpoint but are not
        # observers. Registering their short-lived socket as GodView leaves a
        # dead delivery target as soon as the publish command exits.
        if req_method == "team.mq.publish":
            return
        # member 已通过 /join 认领席位（resolve_member_by_user 命中），其消息走
        # mention/private intent 精确投递即可，无需再为本 channel 注册 GodView
        # （否则 member 会多收一份 godview 全量输出，飞书端还会与 mention/private
        # 拼到同一 buffer 串台）。单人 /mode team 无 member_name，正常注册 GodView。
        if isinstance(msg.metadata, dict) and msg.metadata.get("member_name"):
            return
        _params = msg.params if isinstance(msg.params, dict) else {}
        _mode = str(_params.get("mode") or "")
        _session_has_subs = bool(self._session_sharing.lookup_all(msg.session_id))
        if not (ChannelMode.is_team_mode(_mode) or _session_has_subs):
            return
        godview_subs = self._session_sharing.lookup_member(msg.session_id, SubRole.GODVIEW)
        _ch = msg.channel_id or "web"
        _kind = "ws" if _ch in ("web", "tui") else "group"
        _ws_id = (msg.metadata or {}).get("ws_id", "")
        _has_godview_for_this_channel = any(
            s.routing_key.channel_id == _ch
            and (
                _kind != "ws"
                or getattr(s.delivery, "ws_id", "") == _ws_id
            )
            for s in godview_subs
        )
        if _has_godview_for_this_channel:
            logger.info(
                "[MessageHandler] GodView already registered for channel %s: session=%s count=%d",
                _ch, msg.session_id, len(godview_subs),
            )
            return
        _app = MessageHandler.resolve_app_id(msg)
        # ws_id is generated by Channel handshake and injected into msg.metadata;
        # send resolves by delivery.ws_id first. IM channel has no ws_id, uses chat_id
        # as container.
        _user = (
            (msg.metadata or {}).get("user_id")
            or msg.user_id
            or str(getattr(msg, "chat_id", None) or _ch)
        )
        # V2: tui 同 web 走 ws 物理寻址——TuiChannel 持有 _ws_by_id，GodView 订阅
        # 需带真 ws_id 才能让 team 出站 dispatch_to_session → TuiChannel.send 命中 ws。
        # GatewayServer forward 分支已把 ws_id 注入 msg.metadata（委托 TuiChannel._register）。
        # 阶段2: GodView RoutingKey.agent_ref 与入站 _register 的 rk.agent_ref 同源
        # （用 msg.agent_ref，tui 已在 GatewayServer forward 分支按 mode/agent_id 合成），
        # 使出站 routing_keys 兜底能命中 _clients_by_key。msg.agent_ref 缺失/非 AgentRef
        # 时回退 AgentRef("team","default")（IM 等非 ws_channel 路径原语义）。
        _godview_agent_ref = getattr(msg, "agent_ref", None)
        if not isinstance(_godview_agent_ref, AgentRef):
            _godview_agent_ref = AgentRef("team", "default")
        rk = RoutingKey(
            user_id=_user,
            channel_id=_ch,
            app_id=_app,
            agent_ref=_godview_agent_ref,
            session_id=msg.session_id,
        )
        dt = make_delivery_target(
            _ch,
            chat_id=getattr(msg, "chat_id", None) or "",
            ws_id=_ws_id if _kind == "ws" else "",
            thread_ts=(msg.metadata or {}).get("slack_thread_ts", ""),
            chat_type=(msg.metadata or {}).get("slack_channel_type", "group"),
        )
        await self._session_sharing.register(msg.session_id, SubRole.GODVIEW, rk, dt)
        logger.info(
            "[MessageHandler] GodView auto-registered: session=%s channel=%s user=%s app=%s kind=%s"
            " rk_full=%s",
            msg.session_id, _ch, _user, _app, _kind,
            {"user_id": rk.user_id, "channel_id": rk.channel_id, "app_id": rk.app_id,
             "agent_ref": str(rk.agent_ref), "session_id": rk.session_id},
        )

    # ---------- Channel 控制状态：\new_session / \mode ----------

    def _remember_user_query_context(self, msg: "Message") -> None:
        if not self._is_chat_send_message(msg):
            return
        if not isinstance(msg.params, dict) or msg.params.get("is_supplement") is True:
            return
        session_id = str(msg.session_id or "").strip()
        if not session_id:
            return
        raw = msg.params.get("query")
        if raw is None:
            raw = msg.params.get("content")
        if isinstance(raw, str):
            query = raw.strip()
        elif isinstance(raw, dict):
            # A2UI 等结构化入站：只记 type，避免把整份表单塞进 last-query 缓存。
            kind = str(raw.get("type") or "").strip() or "structured"
            query = f"[{kind}]"
        else:
            query = str(raw or "").strip()
        if not query:
            return
        self._session_last_user_query[session_id] = query[:8000]
        # 记录最近人类发起者身份（member_name 由 resolve_member_by_user 注入 msg.metadata），
        # 供 send_file 在 file msg 不携带发起者时按 session_id 反查定向。
        # 排除 GodView：它是通道级自动注册的伪 member，非真实 /join 人类席位，不应作为发起者定向。
        # 无 member_name 的入站（如 web：web 不 /join，resolve_member_by_user 不命中）→ 清空
        # last-originator，避免 web 发起时残留上一次 feishu 用户导致文件误投到 feishu。
        origin_member = str((msg.metadata or {}).get("member_name") or "").strip()
        if origin_member and origin_member != SubRole.GODVIEW:
            self._session_last_originator[session_id] = (
                str(msg.channel_id or "").strip(),
                origin_member,
            )
        else:
            self._session_last_originator.pop(session_id, None)

    def _get_session_last_user_query(self, session_id: str | None) -> str:
        if not session_id:
            return ""
        return self._session_last_user_query.get(str(session_id), "")

    def get_session_last_originator(self, session_id: str | None) -> tuple[str, str] | None:
        """返回该 session 最近一次人类发起请求的 (channel_id, member_name)，供 send_file 定向。"""
        if not session_id:
            return None
        return self._session_last_originator.get(str(session_id))

    def forget_session_context(self, session_id: str | None) -> None:
        """Drop cached query/originator and external-id aliases for a deleted session.

        Keep this method synchronous: no ``await`` may split the reverse-index
        removal from the forward-alias check that guards a rebound entry.
        """
        sid = str(session_id or "").strip()
        if not sid:
            return
        self._session_last_user_query.pop(sid, None)
        self._session_last_originator.pop(sid, None)
        work_seq = getattr(self, "_session_work_seq", None)
        if work_seq is not None:
            work_seq.pop(sid, None)
        work_baseline = getattr(self, "_pause_result_work_baseline", None)
        if work_baseline is not None:
            work_baseline.pop(sid, None)
        for external in self._acp_alias_by_internal.pop(sid, None) or ():
            if self._acp_session_aliases.get(external) == sid:
                self._acp_session_aliases.pop(external, None)
        for key in self._external_alias_by_internal.pop(sid, None) or ():
            if self._external_session_aliases.get(key) == sid:
                self._external_session_aliases.pop(key, None)

    def _bind_acp_alias(self, external: str, internal: str) -> None:
        """Record ``external -> internal`` and keep the reverse index in step."""
        previous = self._acp_session_aliases.get(external)
        if previous is not None and previous != internal:
            self._unbind_acp_alias(previous, external)
        self._acp_session_aliases[external] = internal
        bound = self._acp_alias_by_internal.setdefault(internal, [])
        if external not in bound:
            bound.append(external)

    def _unbind_acp_alias(self, internal: str, external: str) -> None:
        bound = self._acp_alias_by_internal.get(internal)
        if bound is None or external not in bound:
            return
        bound.remove(external)
        if not bound:
            self._acp_alias_by_internal.pop(internal, None)

    def _bind_external_alias(self, key: tuple[str, str], internal: str) -> None:
        """Record ``(channel, external) -> internal`` and keep the reverse index in step."""
        previous = self._external_session_aliases.get(key)
        if previous is not None and previous != internal:
            self._unbind_external_alias(previous, key)
        self._external_session_aliases[key] = internal
        bound = self._external_alias_by_internal.setdefault(internal, [])
        if key not in bound:
            bound.append(key)

    def _unbind_external_alias(self, internal: str, key: tuple[str, str]) -> None:
        bound = self._external_alias_by_internal.get(internal)
        if bound is None or key not in bound:
            return
        bound.remove(key)
        if not bound:
            self._external_alias_by_internal.pop(internal, None)

    def _attach_original_request_to_ask_user_answer(self, msg: "Message") -> "Message":
        if not isinstance(msg.params, dict):
            return msg
        if str(msg.params.get("source") or "").strip() != "ask_user_interrupt":
            return msg
        if msg.params.get("original_request"):
            return msg
        original_request = self._get_session_last_user_query(msg.session_id)
        if not original_request:
            return msg

        params = dict(msg.params)
        params["original_request"] = original_request
        return replace(msg, params=params)

    @staticmethod
    def _is_chat_send_message(msg: "Message") -> bool:
        method = getattr(msg, "req_method", None)
        value = getattr(method, "value", method)
        return value == "chat.send" or str(value) == "ReqMethod.CHAT_SEND"

    @staticmethod
    def _is_team_chat_send(msg: "Message") -> bool:
        if not isinstance(msg.params, dict):
            return False
        return ChannelMode.is_team_mode(str(msg.params.get("mode") or ""))

    @staticmethod
    def _is_ptc_chat_send(msg: "Message") -> bool:
        if not isinstance(msg.params, dict):
            return False
        return ChannelMode.is_ptc_mode(str(msg.params.get("mode") or ""))

    @classmethod
    def _is_unknown_mode_send(
        cls,
        msg: "Message",
        *,
        prefix: Literal["team", "ptc"],
        is_known_mode: Callable[[str], bool],
    ) -> bool:
        """Reject only unknown chat.send modes whose first segment names this family."""
        if not cls._is_chat_send_message(msg):
            return False
        params = msg.params if isinstance(msg.params, dict) else {}
        mode = str(params.get("mode") or "").strip().lower()
        return mode.partition(".")[0] == prefix and not is_known_mode(mode)

    @classmethod
    def _is_unknown_team_mode_send(cls, msg: "Message") -> bool:
        """True when a chat.send mode starts with "team" but is not a known team mode."""
        return cls._is_unknown_mode_send(
            msg, prefix="team", is_known_mode=ChannelMode.is_team_mode
        )

    async def _publish_mode_rejection(
        self,
        msg: "Message",
        *,
        mode: Literal["team", "ptc"],
        event_type: Literal[EventType.CHAT_ERROR, EventType.CHAT_FINAL],
    ) -> None:
        """Unknown modes are errors; a valid mode on a non-streaming channel gets a final notice."""
        from e2a.message import Message

        requested_mode = msg.params.get("mode") if isinstance(msg.params, dict) else None
        if event_type == EventType.CHAT_ERROR:
            requested_mode = str(requested_mode or "").strip()
            reason = f"unknown {mode}.*"
            if mode == "team":
                template, valid, code = _UNKNOWN_TEAM_MODE_NOTICE, _KNOWN_TEAM_MODE_INPUTS, "UNKNOWN_TEAM_MODE"
            else:
                template, valid, code = _UNKNOWN_PTC_MODE_NOTICE, _KNOWN_PTC_MODE_INPUTS, "UNKNOWN_PTC_MODE"
            fields = {"error": template.format(mode=requested_mode, valid=", ".join(valid)), "code": code}
        else:
            reason = "non-streaming team" if mode == "team" else "non-streaming PTC"
            fields = {"content": _NON_STREAM_TEAM_NOTICE if mode == "team" else _NON_STREAM_PTC_NOTICE}
        metadata = msg.metadata if isinstance(msg.metadata, dict) else None
        out = Message(
            id=msg.id,
            type="event",
            channel_id=msg.channel_id,
            session_id=msg.session_id,
            params={},
            timestamp=time.time(),
            ok=event_type == EventType.CHAT_FINAL,
            payload={"event_type": event_type.value, **fields, "is_complete": True},
            event_type=event_type,
            metadata=metadata,
            enable_streaming=False,
        )
        operation = get_message_trace(msg)
        if operation is not None:
            attach_message_trace(out, operation)
        await self.publish_robot_messages(out)
        logger.warning(
            "[MessageHandler] rejected %s chat.send: channel_id=%s session_id=%s mode=%s",
            reason, msg.channel_id, msg.session_id, requested_mode,
        )

    async def _reject_unknown_team_mode_send(self, msg: "Message") -> None:
        """Reply with an error listing the known team modes."""
        await self._publish_mode_rejection(msg, mode="team", event_type=EventType.CHAT_ERROR)

    @classmethod
    def _is_unknown_ptc_mode_send(cls, msg: "Message") -> bool:
        """True when a chat.send mode starts with "ptc" but is not a known PTC mode."""
        return cls._is_unknown_mode_send(
            msg, prefix="ptc", is_known_mode=ChannelMode.is_ptc_mode
        )

    async def _reject_unknown_ptc_mode_send(self, msg: "Message") -> None:
        """Reply with an error listing the known PTC modes."""
        await self._publish_mode_rejection(msg, mode="ptc", event_type=EventType.CHAT_ERROR)

    @classmethod
    def _is_unsupported_non_stream_send(
        cls,
        msg: "Message",
        *,
        is_mode_chat_send: Callable[["Message"], bool],
    ) -> bool:
        """Whether this is a guarded-family ``chat.send`` on a non-streaming channel.

        Team rounds only exist on the streaming path: ``process_message_impl``
        has no team branch, so a non-streaming request would silently run as a
        single agent. PTC execution activity and the PTC rail are delivered by
        the streaming AgentServer path; the unary path has no PTC branch and
        would otherwise execute the same request as a regular single Agent
        turn. Rejecting at the gateway keeps that surprise out of the
        conversation instead of answering as the wrong runtime.

        Args:
            msg: The inbound message, after session binding injected mode.
            is_mode_chat_send: Whether the message is a ``chat.send`` of the
                guarded family.

        Returns:
            True when the request must be refused.
        """
        if getattr(msg, "enable_streaming", True):
            return False
        return cls._is_chat_send_message(msg) and is_mode_chat_send(msg)

    @classmethod
    def _is_unsupported_non_stream_team_send(cls, msg: "Message") -> bool:
        """Whether this is a team ``chat.send`` on a non-streaming channel."""
        return cls._is_unsupported_non_stream_send(
            msg, is_mode_chat_send=cls._is_team_chat_send
        )

    @classmethod
    def _is_unsupported_non_stream_ptc_send(cls, msg: "Message") -> bool:
        """Whether this is a PTC ``chat.send`` on a non-streaming channel."""
        return cls._is_unsupported_non_stream_send(
            msg, is_mode_chat_send=cls._is_ptc_chat_send
        )

    async def _reject_non_stream_team_send(self, msg: "Message") -> None:
        """Answer a non-streaming team request with an explanation."""
        await self._publish_mode_rejection(msg, mode="team", event_type=EventType.CHAT_FINAL)

    async def _reject_non_stream_ptc_send(self, msg: "Message") -> None:
        """Answer a non-streaming PTC request with an explanation."""
        await self._publish_mode_rejection(msg, mode="ptc", event_type=EventType.CHAT_FINAL)

    @classmethod
    def _is_interrupt_resume_chat_send(cls, msg: "Message") -> bool:
        if not isinstance(msg.params, dict):
            return False
        if answers_paused_calls(msg.params):
            return True
        return cls._is_interrupt_evolution_approval_answer_payload(msg.params)

    @classmethod
    def _should_cancel_existing_stream_before_chat_send(cls, msg: "Message") -> bool:
        params = msg.params if isinstance(msg.params, dict) else {}
        group_id = params.get("group_id")
        if isinstance(group_id, str) and group_id.strip():
            return False
        # 主动推荐消息不取消现有流式任务，避免干扰用户当前对话
        if isinstance(msg.params, dict) and msg.params.get("source") == "proactive_recommendation":
            return False
        return (
            cls._is_chat_send_message(msg)
            and not cls._is_team_chat_send(msg)
            and not cls._is_interrupt_resume_chat_send(msg)
            and not cls._is_interaction_managed_chat_send(msg)
        )

    @staticmethod
    def _is_interaction_managed_chat_send(msg: "Message") -> bool:
        """Whether this input must reach DeepAgent without host stream replacement.

        Ordinary chat keeps JiuwenSwarm's established replace flow: Gateway
        finishes the previous host stream before starting the next request.
        Clients that explicitly set ``input_mode`` / ``runtime_mode`` to
        ``steer`` or ``follow_up``, or set ``attach_goal=true`` for the second
        step of goal set/resume, must not cancel the existing host stream —
        OpenJiuwen routes those inputs atomically while the output consumer
        remains attached.

        Requests without those fields still cancel-then-start (pre-Goal
        behavior).
        """
        params = msg.params if isinstance(msg.params, dict) else {}
        if params.get("attach_goal") is True:
            return True
        return resolve_session_input_mode(params) is not None

    @classmethod
    def _is_session_input_message(cls, msg: "Message") -> bool:
        return (
            cls._is_chat_send_message(msg)
            and not cls._is_interrupt_resume_chat_send(msg)
            and resolve_session_input_mode(msg.params) is not None
        )

    def _get_channel_default_state(self, channel_id: str) -> ChannelControlState:
        """从 config.yaml 读取 Channel 的默认 session_id / mode."""
        try:
            cfg: Dict[str, Any] = self._get_config_raw()
        except Exception:  # noqa: BLE001
            cfg = {}
        channels_cfg = cfg.get("channels") or {}
        ch_cfg = channels_cfg.get(channel_id) or {}
        sid_raw = ch_cfg.get("default_session_id") or ""
        sid = str(sid_raw).strip() or None
        mode_raw = str(ch_cfg.get("default_mode") or "agent").strip().lower()
        # 与 /mode 分发同源：deprecate_mode 把旧 canonical（含 team.plan 等别名）
        # 静默映射到新 canonical，再以 ChannelMode 直接构造（P2 已加 8 个新成员）。
        # 历史值 plan / fast 经 deprecate_mode 归一到 agent.work.normal；agent.plan
        # 是真实 plan 模式，经 deprecate_mode 落到 agent.work.plan；裸 code 归一到
        # agent.code.normal；不在 NEW_CANONICAL_MODES 的串（如未来未迁移值）兜底为
        # AGENT，与旧 mode_map.get(mode_raw, ChannelMode.AGENT) 一致。
        mode = channel_mode_from_str(mode_raw)
        return ChannelControlState(session_id=sid, mode=mode)

    def _get_channel_state_key(self, channel_id: str, conversation_id: str | None) -> str:
        """生成 channel 状态的复合键：channel_id:conversation_id."""
        if conversation_id:
            return f"{channel_id}:{conversation_id}"
        return channel_id

    def get_or_create_channel_state(self, msg: "Message") -> ChannelControlState:
        """获取或创建消息对应 channel 状态（使用复合键）。

        conversation_id 从 msg.metadata 获取，如 feishu 的 feishu_chat_id。
        """
        ch = msg.channel_id
        # 获取 conversation_id：从不同平台的 metadata 中提取会话标识
        # feishu: feishu_chat_id, xiaoyi: xiaoyi_session_id, 其他用 session_id
        key = self._get_channel_state_key(ch, msg.session_id)

        # 如果状态已存在，直接返回
        state = self._channel_states.get(key)
        if state is not None:
            return state

        # 否则从 config 加载默认值，并缓存
        state = self._get_channel_default_state(ch)
        identity_key = self._extract_identity_tuple(msg)
        if identity_key and self._channel_id_matches_session_map_types(str(ch or "")):
            state.session_id = self._session_map.find_session_id(*identity_key)
        self._channel_states[key] = state
        return state

    def _message_business_context(self, msg: "Message", phase: str) -> BusinessContext:
        identity = (msg.metadata or {}).get("gateway_identity")
        if identity is None:
            identity = {
                "principal_id": msg.user_id,
                "provenance": "authenticated" if msg.user_id else "anonymous",
            }
        return BusinessContext(
            protocol=self._resolve_control_channel_type(msg) or "unknown", phase=phase,
            session_id=msg.session_id, principal_id=identity.get("principal_id"),
            tenant_id=identity.get("tenant_id"), provenance=identity.get("provenance", "anonymous"),
            attributes=dict(identity.get("attributes") or {}),
        )

    async def _decide_channel_session(
        self, msg: "Message", intent: str, state: ChannelControlState | None = None,
        *, persist_session: bool = False,
    ) -> str:
        from dataclasses import replace

        original_params = dict(msg.params or {})
        original_metadata = dict(msg.metadata or {})
        bind_params = {
            key: value for key, value in original_params.items()
            if key in _SESSION_BIND_PARAM_KEYS
        }
        bind_metadata = {
            key: value for key, value in original_metadata.items()
            if key in _SESSION_BIND_METADATA_KEYS
        }
        value = SessionBindInput(
            self._message_business_context(msg, "session_bind"),
            intent, msg.session_id if intent == "alias" else None,
            metadata={
                "conversation_id": msg.session_id,
                "params": dict(bind_params),
                "metadata": dict(bind_metadata),
                "persist_session": persist_session,
                "mode": state.mode.value if state else None,
            },
        )
        candidate = replace(
            msg,
            params=dict(bind_params),
            metadata=dict(bind_metadata),
        )
        binding_state = state
        binding_key = None
        alias_key = None
        alias_locked = False
        allocated = False
        binding_input = value

        def prepare_inbound(conversation_id):
            nonlocal binding_state, binding_key
            binding_key = self._get_channel_state_key(candidate.channel_id, conversation_id)
            binding_state = self._channel_states.get(binding_key)
            if binding_state is None:
                binding_state = self._get_channel_default_state(candidate.channel_id)
            identity_key = self._extract_identity_tuple(candidate)
            if identity_key and self._channel_id_matches_session_map_types(str(candidate.channel_id or "")):
                return self._session_map.find_session_id(*identity_key)
            return binding_state.session_id

        async def native(current: SessionBindInput):
            nonlocal alias_key, alias_locked, allocated, binding_input
            binding_input = current
            candidate.session_id = current.session_id
            raw_params = current.metadata.get("params")
            if isinstance(raw_params, Mapping):
                candidate.params = {
                    key: value for key, value in raw_params.items()
                    if key in _SESSION_BIND_PARAM_KEYS
                }
            else:
                candidate.params = dict(bind_params)
            raw_metadata = current.metadata.get("metadata")
            if isinstance(raw_metadata, Mapping):
                candidate.metadata = {
                    key: value for key, value in raw_metadata.items()
                    if key in _SESSION_BIND_METADATA_KEYS
                }
            else:
                candidate.metadata = dict(bind_metadata)
            if current.intent == "create":
                mode = current.metadata.get("mode") or candidate.params.get("mode") or "agent"
                create_state = ChannelControlState(mode=channel_mode_from_str(mode))
                sid = current.session_id
                if not sid:
                    persist = bool(current.metadata.get("persist_session"))
                    if persist:
                        sid = await self._allocate_channel_session(
                            candidate, create_state, persist_session=True,
                        )
                    else:
                        sid = await self._allocate_channel_session(candidate, create_state)
                return BoundSession(sid, created=not bool(current.session_id))
            if current.intent == "alias":
                external_id = str(candidate.session_id or "").strip()
                alias_key = (str(candidate.channel_id or "").strip(), external_id)
                await self._external_session_alias_lock.acquire()
                alias_locked = True
                sid = self._external_session_aliases.get(alias_key)
                if sid is None:
                    mode = channel_mode_from_str(str(candidate.params.get("mode") or "agent"))
                    sid = await self._allocate_channel_session(
                        candidate, ChannelControlState(mode=mode),
                    )
                candidate.metadata.setdefault("external_session_id", external_id)
                candidate.session_id = sid
            elif current.intent == "inbound":
                sid = prepare_inbound(current.metadata.get("conversation_id"))
                if current.session_id:
                    sid = current.session_id
                elif candidate.metadata.get("member_name"):
                    sid = current.metadata.get("conversation_id")
                    candidate.params["mode"] = "team"
                else:
                    candidate.params.setdefault("mode", binding_state.mode.value)
                if not sid:
                    sid = await self._allocate_channel_session(
                        candidate, ChannelControlState(mode=binding_state.mode),
                    )
                    allocated = True
                candidate.session_id = sid
            else:
                return Rejected("NOT_SUPPORTED", "Unknown channel binding intent")
            return BoundSession(candidate.session_id or "")

        defer_token = _DEFER_SESSION_BIND_COMMIT.set(True)
        try:
            result = await invoke_business("gateway.session_bind_decide", value, native)
            if isinstance(result, Rejected):
                raise RuntimeError(result.message or result.code)
            if not result.session_id:
                raise RuntimeError("session binding returned empty session_id")
            if binding_input.intent == "inbound" and binding_key is None:
                prepare_inbound(binding_input.metadata.get("conversation_id"))
            if binding_input.intent == "inbound":
                if candidate.metadata.get("member_name"):
                    candidate.params["mode"] = "team"
                else:
                    candidate.params.setdefault(
                        "mode", binding_state.mode.value if binding_state else "agent",
                    )
            if binding_input.intent == "alias" and alias_key is None:
                external_id = str(binding_input.session_id or "").strip()
                alias_key = (str(candidate.channel_id or "").strip(), external_id)
                await self._external_session_alias_lock.acquire()
                alias_locked = True
                candidate.metadata.setdefault("external_session_id", external_id)
            # Remote allocations cannot be undone here. Publish local pointers only
            # after the complete handler chain accepts the final binding.
            if binding_state is not None:
                binding_state.session_id = result.session_id
            if binding_key is not None:
                self._channel_states[binding_key] = binding_state
                if allocated:
                    self._channel_states.setdefault(self._resolve_control_channel_type(candidate), binding_state)
            if alias_key is not None:
                bind_external = getattr(self, "_bind_external_alias", None)
                if callable(bind_external):
                    bind_external(alias_key, result.session_id)
                else:
                    self._external_session_aliases[alias_key] = result.session_id
            identity_key = self._extract_identity_tuple(candidate)
            if identity_key and self._channel_id_matches_session_map_types(str(candidate.channel_id or "")):
                self._session_map.set_session_id(*identity_key, result.session_id)
            merged_params = dict(original_params)
            for key, item in candidate.params.items():
                if key in _SESSION_BIND_PARAM_KEYS:
                    merged_params[key] = item
            msg.params = merged_params
            merged_metadata = dict(original_metadata)
            for key, item in candidate.metadata.items():
                if key in _SESSION_BIND_METADATA_KEYS:
                    merged_metadata[key] = item
            msg.metadata = merged_metadata
            return result.session_id
        finally:
            _DEFER_SESSION_BIND_COMMIT.reset(defer_token)
            if alias_locked:
                self._external_session_alias_lock.release()

    async def _allocate_channel_session(
        self,
        msg: "Message",
        state: ChannelControlState,
        *,
        persist_session: bool = False,
    ) -> str:
        """Allocate and persist a real AgentServer-owned session for a channel."""
        from e2a.gateway_normalize import e2a_from_agent_fields
        from e2a.message import ReqMethod

        channel_type = self._resolve_control_channel_type(msg)
        mode = state.mode.value
        params = dict(msg.params or {})
        create_params = {
            "create_token": secrets.token_hex(16),
            "mode": mode,
            "is_swarm": ChannelMode.is_team_mode(mode),
        }
        if persist_session:
            create_params["persist_session"] = True
        for name in ("project_id", "project_dir", "work_mode", "model_name"):
            if params.get(name) is not None:
                create_params[name] = params[name]
        env = e2a_from_agent_fields(
            request_id=f"session-create-{int(time.time() * 1000):x}-{secrets.token_hex(3)}",
            channel_id=channel_type,
            req_method=ReqMethod.SESSION_CREATE,
            params=create_params,
            is_stream=False,
            timestamp=time.time(),
        )
        resp = await self._send_non_stream_agent_request(env)
        payload = dict(resp.payload or {}) if isinstance(resp.payload, dict) else {}
        if not resp.ok:
            raise RuntimeError(str(payload.get("error") or "session.create failed"))
        sid = str(payload.get("session_id") or payload.get("sessionId") or "").strip()
        if not sid:
            raise RuntimeError("session.create returned empty session_id")
        if not _DEFER_SESSION_BIND_COMMIT.get():
            state.session_id = sid
            identity_key = self._extract_identity_tuple(msg)
            if identity_key and self._channel_id_matches_session_map_types(str(msg.channel_id or "")):
                self._session_map.set_session_id(*identity_key, sid)
        return sid

    async def _resolve_external_channel_session(self, msg: "Message") -> None:
        channel_id = str(msg.channel_id or "").strip()
        external_id = str(msg.session_id or "").strip()
        if channel_id != "a2a" or not external_id:
            return
        decide = getattr(self, "_decide_channel_session", None)
        if callable(decide):
            msg.session_id = await decide(msg, "alias")
            return
        key = (channel_id, external_id)
        resolved = self._external_session_aliases.get(key)
        if resolved is None:
            async with self._external_session_alias_lock:
                resolved = self._external_session_aliases.get(key)
                if resolved is None:
                    raw_mode = str((msg.params or {}).get("mode") or "agent")
                    mode = channel_mode_from_str(raw_mode)
                    resolved = await self._allocate_channel_session(
                        msg, ChannelControlState(mode=mode),
                    )
                    bind_external = getattr(self, "_bind_external_alias", None)
                    if callable(bind_external):
                        bind_external(key, resolved)
                    else:
                        self._external_session_aliases[key] = resolved
        metadata = dict(msg.metadata or {})
        metadata.setdefault("external_session_id", external_id)
        msg.metadata = metadata
        msg.session_id = resolved

    @staticmethod
    def _extract_identity_tuple(msg: "Message") -> tuple[str, str, str, str] | None:
        provider = str(getattr(msg, "provider", None) or "").strip()
        chat_id = str(getattr(msg, "chat_id", None) or "").strip()
        bot_id = str(getattr(msg, "bot_id", None) or "").strip()
        user_id = str(getattr(msg, "user_id", None) or "").strip()
        identity_parts = (provider, chat_id, bot_id, user_id)
        if all(identity_parts):
            return (provider, chat_id, bot_id, user_id)
        return None

    def _channel_id_matches_session_map_types(self, channel_id: str) -> bool:
        """channel_id 是否属于 _session_map_channel_types 中某一族（精确匹配或 base: 前缀）."""
        cid = str(channel_id or "").strip()
        for base in self._session_map_channel_types:
            if cid == base or cid.startswith(f"{base}:"):
                return True
        return False

    def _resolve_control_channel_type(self, msg: "Message") -> str:
        """Resolve control channel type key: prefer provider, fallback to channel_id."""
        provider_raw = getattr(msg, "provider", None)
        provider = str(getattr(provider_raw, "value", provider_raw) or "").strip()
        if provider:
            return provider
        return str(getattr(msg, "channel_id", "") or "")

    async def send_channel_notice(
        self,
        user_infos: dict,
        channel_id: str,
        session_id: str | None,
        text_or_payload: str | dict[str, Any],
    ) -> None:
        """向指定 channel 发送一条系统提示消息.

        - str: 兼容历史行为，封装为 {"content": text, "is_complete": True}
        - dict: 透传给 channel（仅确保 is_complete=True）

        小艺 channel 按 payload.is_complete 判定任务结束（True → WS final=true，
        关闭「处理中」接收周期）。CLI 控制指令等 notice 均为终态回包，必须默认 True；
        若确需多帧未完结，调用方显式传入 is_complete=False。
        """
        from e2a.message import EventType, Message

        if isinstance(text_or_payload, dict):
            payload = dict(text_or_payload)
            payload.setdefault("is_complete", True)
        else:
            payload = {"content": text_or_payload, "is_complete": True}

        _app_id = user_infos.get("app_id") or user_infos.get("bot_id", "")
        msg = Message(
            id=user_infos['id'],
            type="event",
            channel_id=channel_id,
            session_id=session_id,
            params={},
            timestamp=time.time(),
            ok=True,
            payload=payload,
            event_type=EventType.CHAT_FINAL,
            metadata=user_infos['meta_data'],
            app_id=_app_id or None,
        )
        await self.publish_robot_messages(msg)

    def _start_traced_notice(self, msg: "Message", text: str) -> None:
        """Preserve asynchronous notices while their response is enqueued."""
        operation = get_message_trace(msg)
        if operation is not None:
            operation.retain_delivery()
        try:
            task = self.spawn_background_task(
                self.send_channel_notice(
                    {"id": msg.id, "meta_data": msg.metadata},
                    msg.channel_id,
                    msg.session_id,
                    text,
                ),
                name="traced-channel-notice",
            )
        except BaseException:
            if operation is not None:
                operation.release_delivery(reason="task_start_failed")
            raise
        if operation is not None:
            def release(done: asyncio.Task) -> None:
                reason = "task_cancelled" if done.cancelled() else ""
                if not done.cancelled() and done.exception() is not None:
                    reason = "task_failed"
                    error = done.exception()
                    logger.error("Channel notice task failed", exc_info=(type(error), error, error.__traceback__))
                operation.release_delivery(reason=reason)
            task.add_done_callback(release)

    def _pop_stream_tracking(self, rid: str) -> None:
        """Remove all per-request stream tracking entries for *rid*."""
        self._scheduler_stream_ids.discard(rid)
        self._stream_tasks.pop(rid, None)
        self._stream_channels.pop(rid, None)
        self._stream_sessions.pop(rid, None)
        self._stream_team_ids.pop(rid, None)
        self._stream_run_ids.pop(rid, None)
        self._stream_metadata.pop(rid, None)
        self._stream_processing_finished.discard(rid)
        self._push_terminal_streams.discard(rid)
        self._owner_terminal_streams.discard(rid)
        self._stream_user_ids.pop(rid, None)
        self._stream_emits_processing_status.pop(rid, None)
        self._stream_methods.pop(rid, None)
        self._stream_app_ids.pop(rid, None)
        self._stream_modes.pop(rid, None)

    async def _pop_stream_tracking_and_broadcast(self, rids: list[str]) -> None:
        """Pop per-request stream tracking for *rids* then refresh the global
        running snapshot to all web windows.

        Centralizes the pop+broadcast sequence so every cancel/interrupt exit
        path stays in sync. The broadcast is best-effort and never breaks the
        surrounding cancel flow.
        """
        for rid in rids:
            self._pop_stream_tracking(rid)
        if not rids:
            return
        try:
            await self._broadcast_task_global_running()
        except Exception:
            logger.debug(
                "[task.global_running] broadcast after cancel failed",
                exc_info=True,
            )

    async def _cancel_stream_tasks_for_channel(
        self,
        msg: "Message",
        *,
        reason: str = "new_chat_send",
    ) -> int:
        """Replace an ordinary chat stream only within the same channel and session."""
        channel_id = msg.channel_id
        session_id = msg.session_id
        if not channel_id or not session_id:
            return 0

        candidates = [
            (rid, task)
            for rid, task in self._stream_tasks.items()
            if self._stream_channels.get(rid) == channel_id
            and self._stream_sessions.get(rid) == session_id
            and not task.done()
        ]
        if not candidates:
            return 0

        rids_cancelled = [rid for rid, _ in candidates]
        mode = self._stream_modes.get(rids_cancelled[0])
        logger.info(
            "[MessageHandler] 取消 session 已有流式任务 (reason=%s): channel_id=%s session_id=%s "
            "cancelled_rids=%s 当前并发=%d",
            reason,
            channel_id,
            session_id,
            rids_cancelled,
            len(self._stream_tasks),
        )

        if channel_id == _ACP_CHANNEL_ID:
            await self._notify_cancelled_acp_prompts(session_id, rids_cancelled)

        # Stop gateway consumers before awaiting the AgentServer interrupt.
        for _, task in candidates:
            task.cancel()
        await asyncio.gather(*(task for _, task in candidates), return_exceptions=True)
        await self._pop_stream_tracking_and_broadcast(rids_cancelled)

        params = dict(msg.params) if isinstance(msg.params, dict) else {}
        if mode:
            params["mode"] = mode
        await self._cancel_agent_work_for_session(
            replace(msg, params=params),
            session_id,
            publish_interrupt_result=False,
            channel_id=channel_id,
            cancel_gateway_tasks=False,
            agent_notify="await",
        )
        return len(candidates)

    def _snapshot_team_pause_streams(
        self, msg: "Message", env: "E2AEnvelope", session_mode: str,
    ) -> dict[str, asyncio.Task]:
        if not msg.session_id or not ChannelMode.is_team_mode(session_mode):
            return {}
        params = env.params if isinstance(env.params, dict) else {}
        target_rid = params.get("target_request_id")
        return {
            rid: task for rid, task in self._stream_tasks.items()
            if self._stream_sessions.get(rid) == msg.session_id
            and self._stream_channels.get(rid) == msg.channel_id
            and (not target_rid or rid == target_rid)
            and ChannelMode.is_team_mode(self._stream_modes.get(rid, ""))
            and not self._stream_team_ids.get(rid)
            and not task.done()
        }

    async def _notify_cancelled_acp_prompts(self, session_id: str, request_ids: list[str]) -> None:
        """Finish each cancelled prompt by its own ID before stream cleanup emits idle.

        This acknowledges local prompt cancellation, not AgentServer termination.
        The subsequent AgentServer interrupt is best-effort: a failed interrupt
        cannot revise a prompt that has already received its cancelled result.
        Publishing the receipt is bounded: a full outbound queue or a stalled
        channel must not block the local cancellation that follows.
        """
        for rid in request_ids:
            if self._stream_channels.get(rid) != _ACP_CHANNEL_ID:
                continue
            try:
                await asyncio.wait_for(
                    self._send_interrupt_result_notification(
                        rid, _ACP_CHANNEL_ID, session_id, "cancel",
                        metadata=self._stream_metadata.get(rid),
                    ),
                    timeout=_ACP_CANCEL_RECEIPT_TIMEOUT_S,
                )
            except Exception:
                logger.warning(
                    "[MessageHandler] cancelled ACP prompt receipt failed: session_id=%s request_id=%s",
                    session_id, rid, exc_info=True,
                )

    async def _cancel_streams_for_paused_session(
        self, session_id: str | None, snapshot: dict[str, asyncio.Task],
    ) -> bool:
        """Distinguish active work from observation-only consumers during cleanup."""
        victims = {
            rid: task for rid, task in snapshot.items()
            if self._stream_tasks.get(rid) is task and not task.done()
        }
        had_active_work = any(self._stream_owns_session_work(rid) for rid in victims)
        sse_ids: list[str] = []
        for rid in victims:
            metadata = self._stream_metadata.get(rid) or {}
            outbound_id = metadata.get("ws_id")
            if (self._stream_channels.get(rid) == "web" and metadata.get("transport") == "web-http"
                    and isinstance(outbound_id, str) and outbound_id):
                sse_ids.append(outbound_id)
        if victims:
            logger.info(
                "[MessageHandler] pause 治理同 session 流式任务: session_id=%s "
                "cancelled_rids=%s 当前并发=%d",
                session_id, list(victims), len(self._stream_tasks),
            )
            self._pausing_consumers.update(victims.values())
            try:
                for task in victims.values():
                    task.cancel()
                await asyncio.gather(*victims.values(), return_exceptions=True)
            finally:
                self._pausing_consumers.difference_update(victims.values())
            await self._pop_stream_tracking_and_broadcast([
                rid for rid, task in victims.items() if self._stream_tasks.get(rid) is task
            ])
        if sse_ids and session_id:
            channel = self._resolve_web_channel()
            if channel is not None:
                for outbound_id in sse_ids:
                    await channel.finish_chat_sse(outbound_id, session_id)
        return had_active_work

    def _note_session_work_registered(self, session_id: str | None) -> None:
        """Advance the session work sequence after registering owning work."""
        sid = str(session_id or "").strip()
        if not sid:
            return
        seq = getattr(self, "_session_work_seq", None)
        if seq is None:
            seq = self._session_work_seq = {}
        seq[sid] = seq.get(sid, 0) + 1

    def _begin_pause_result_window(
        self, session_id: str | None, request_id: str,
    ) -> str:
        """Hold pause completion pushes until the authoritative result is sent."""
        sid = str(session_id or "").strip()
        if not sid:
            return ""
        pending = getattr(self, "_pause_result_pending", None)
        if pending is None:
            pending = self._pause_result_pending = {}
        if sid not in pending:
            baseline = getattr(self, "_pause_result_work_baseline", None)
            if baseline is None:
                baseline = self._pause_result_work_baseline = {}
            seq = getattr(self, "_session_work_seq", None) or {}
            baseline.setdefault(sid, seq.get(sid, 0))
        pending.setdefault(sid, set()).add(request_id)
        return sid

    def _pause_result_window_superseded(
        self, session_id: str, *, check_busy: bool = True,
        work_baseline: int | None = None,
    ) -> bool:
        """Whether a newer pause or active round owns the session now.

        ``check_busy`` is disabled for directed or refused pauses: those
        requests intentionally leave existing stream consumers alive, so an
        active stream is not evidence that the deferred completion is stale.
        ``work_baseline`` narrows the active-round check to session-owning work
        registered after the pause result window opened.
        """
        pending_pauses = getattr(self, "_pending_team_pauses", None) or {}
        current_pause = pending_pauses.get(session_id)
        if current_pause is not None and current_pause is not asyncio.current_task():
            return True
        if not check_busy:
            return False
        if work_baseline is not None:
            seq = getattr(self, "_session_work_seq", None) or {}
            return seq.get(session_id, 0) > work_baseline
        return self._session_has_streams_blocking_processing_false(session_id)

    async def _end_pause_result_window(
        self, session_id: str, request_id: str, *, check_busy: bool = True,
    ) -> None:
        """Release deferred pause completion pushes in original order."""
        if not session_id:
            return
        lock = getattr(self, "_server_push_lock", None)
        if lock is None:
            lock = self._server_push_lock = asyncio.Lock()
        async with lock:
            pending = getattr(self, "_pause_result_pending", None)
            work_baseline = None
            if pending:
                request_ids = pending.get(session_id)
                if request_ids is not None:
                    request_ids.discard(request_id)
                    if not request_ids:
                        pending.pop(session_id, None)
                        baseline = getattr(self, "_pause_result_work_baseline", None)
                        if baseline is not None:
                            work_baseline = baseline.pop(session_id, None)
            if pending and session_id in pending:
                return
            deferred = getattr(self, "_deferred_pause_pushes", None)
            if not deferred:
                return
            wires = deferred.pop(session_id, [])
            if not wires:
                return
            if self._pause_result_window_superseded(
                session_id, check_busy=check_busy, work_baseline=work_baseline,
            ):
                logger.info(
                    "[MessageHandler] dropped stale deferred pause completion pushes: "
                    "session_id=%s count=%d", session_id, len(wires),
                )
                return
            for index, wire in enumerate(wires):
                if self._pause_result_window_superseded(
                    session_id, check_busy=check_busy, work_baseline=work_baseline,
                ):
                    logger.info(
                        "[MessageHandler] dropped remaining stale deferred pause pushes: "
                        "session_id=%s dropped=%d", session_id, len(wires) - index,
                    )
                    break
                try:
                    await self._handle_agent_server_push_ordered(wire)
                except Exception:
                    logger.warning(
                        "[MessageHandler] deferred pause completion push failed: "
                        "session_id=%s", session_id, exc_info=True,
                    )

    async def _send_pause_and_govern_streams(
        self,
        env: "E2AEnvelope",
        msg: "Message",
        session_mode: str,
        snapshot: dict[str, asyncio.Task],
    ) -> None:
        """Confirm the Team pause before touching its stream consumers or UI state.

        The AgentServer response is the only source of truth for pause state.
        Only team consumers are cancelled after the backend confirms that the
        work actually stopped, and the user-facing pause copy is normalized.
        AgentServer pause completion pushes travel on a side channel and can
        arrive before that response; hold them until the result is published
        so the frontend observes ``chat.interrupt_result`` before the terminal
        ``ps{false}`` frame (issue 8378).
        """
        pause_task = asyncio.current_task()

        def is_current() -> bool:
            return not msg.session_id or self._pending_team_pauses.get(msg.session_id) is pause_task

        defer_session_id = self._begin_pause_result_window(msg.session_id, msg.id)
        check_busy_on_release = False
        try:
            resp = await self._send_interrupt_to_agent(
                env,
                channel_id=msg.channel_id,
                session_id=msg.session_id,
                metadata=msg.metadata if isinstance(msg.metadata, dict) else None,
            )
            payload = resp.payload if resp is not None and isinstance(resp.payload, dict) else {}
            params = env.params if isinstance(env.params, dict) else {}
            metadata = dict(msg.metadata) if isinstance(msg.metadata, dict) else {}
            metadata["mode"] = session_mode
            target = params.get("target_request_id")
            response_ok = resp is not None and resp.ok is True
            is_interrupt_result = (
                payload.get("event_type") in (None, "chat.interrupt_result")
                and payload.get("intent") in (None, "pause")
                and payload.get("queued") is not True
            )
            if target:
                confirmed = (
                    response_ok and is_interrupt_result and isinstance(target, str) and bool(target.strip())
                    and payload.get("target_request_id") == target
                    and payload.get("success") is True and payload.get("stop_confirmed") is True
                )
                await self._send_interrupt_result_notification(
                    msg.id, msg.channel_id, msg.session_id, "pause", metadata=metadata,
                    message="指定请求已停止" if confirmed else "未确认指定请求停止",
                    success=confirmed, work_stopped=False, resumable=False,
                    target_request_id=target if isinstance(target, str) else None,
                )
                return
            is_pause_result = (
                is_interrupt_result and "stop_confirmed" not in payload and not payload.get("target_request_id")
            )
            success = (
                response_ok and is_pause_result and payload.get("success") is True
                and payload.get("work_stopped", True) is True
            )
            reported = is_pause_result and (success or payload.get("success") is False)
            message = payload.get("message") if reported else None
            if not isinstance(message, str) or not message.strip():
                message = None
            if not success and not response_ok and message is None:
                error_message = payload.get("error")
                if isinstance(error_message, str) and error_message.strip():
                    message = error_message
            if (
                success
                and message == "团队已暂停"
                and payload.get("work_stopped") is True
                and payload.get("resumable") is True
            ):
                message = "任务已暂停"
            outcome = payload.get("outcome") if reported else None
            if not success:
                logger.warning(
                    "[MessageHandler] pause 治理跳过: AgentServer 未确认暂停, "
                    "session_id=%s request_id=%s ok=%s success=%s work_stopped=%s outcome=%s",
                    msg.session_id, msg.id, getattr(resp, "ok", None),
                    payload.get("success"), payload.get("work_stopped"), payload.get("outcome"),
                )
                await self._send_interrupt_result_notification(
                    msg.id, msg.channel_id, msg.session_id, "pause",
                    message=message or "未确认暂停", success=False, metadata=metadata,
                    work_stopped=False, resumable=False, outcome=outcome,
                    should_publish=is_current,
                )
                return

            check_busy_on_release = True
            had_active_work = await self._cancel_streams_for_paused_session(
                msg.session_id, snapshot,
            )

            def session_still_idle() -> bool:
                return is_current() and not self._session_has_streams_blocking_processing_false(msg.session_id)

            resumable = payload.get("resumable")
            has_active_task = payload.get("has_active_task")
            if not isinstance(has_active_task, bool):
                has_active_task = resumable
            if not isinstance(has_active_task, bool):
                has_active_task = outcome != "already_idle" and had_active_work
            await self._send_interrupt_result_notification(
                msg.id, msg.channel_id, msg.session_id, "pause", message=message,
                success=True, has_active_task=has_active_task, metadata=metadata,
                work_stopped=True, resumable=resumable if isinstance(resumable, bool) else has_active_task,
                outcome=outcome,
                should_publish=session_still_idle,
            )

            web_interrupt = msg.channel_id == "web" and metadata.get("method") in ("chat.interrupt", "chat.cancel")
            if not web_interrupt and session_still_idle():
                await self._send_processing_status(
                    msg.id, msg.session_id, msg.channel_id, is_processing=False,
                    app_id=msg.app_id or "", metadata=metadata, should_publish=session_still_idle,
                )
        finally:
            await self._end_pause_result_window(
                defer_session_id, msg.id, check_busy=check_busy_on_release,
            )

    def _snapshot_interrupt_work(self, session_id, channel_id=None):
        """Capture identities before dispatch; never rediscover victims after an ACK."""
        streams = {}
        for rid, task in list(self._stream_tasks.items()):
            if self._stream_sessions.get(rid) != session_id or task.done():
                continue
            if channel_id is not None and self._stream_channels.get(rid) != channel_id:
                continue
            if rid in self._scheduler_stream_ids:
                continue
            streams[rid] = (task, self._stream_run_ids.get(rid))
        unary = {}
        for rid, task in list(self._non_stream_chat_tasks.items()):
            message = self._non_stream_chat_messages.get(rid)
            if message is None or message.session_id != session_id or task.done():
                continue
            if channel_id is not None and message.channel_id != channel_id:
                continue
            params = message.params if isinstance(message.params, dict) else {}
            unary[rid] = (task, params.get("run_id"))
        return streams, unary

    async def _interrupt_and_govern(
        self, env, *, snapshot, channel_id=None, session_id=None, metadata=None,
        publish_tools=True, notify_acp=False, cancel_gateway_tasks=True, errors=None,
    ):
        """Govern gateway consumers whatever AgentServer answered for the cancel.

        The final business result may only narrow the snapshot; no outcome —
        rejection, not-found, already-terminal, transport failure, timeout or
        outer cancellation — may leave a gateway consumer running.
        """
        from agent_gateway.extensions_v2.business_runtime import _CANCEL_RECEIPT, _CancelReceipt

        receipt = _CancelReceipt()
        token = _CANCEL_RECEIPT.set(receipt)
        resp = None
        final_result = None
        try:
            try:
                async with asyncio.timeout(_CANCEL_GOVERNANCE_TIMEOUT_S):
                    resp = await self._send_interrupt_to_agent(
                        env, channel_id=channel_id, session_id=session_id, metadata=metadata,
                        publish_tools=publish_tools, errors=errors,
                    )
            except asyncio.TimeoutError:
                logger.warning(
                    "[MessageHandler] cancel governance timed out: session_id=%s timeout=%ss",
                    session_id or getattr(env, "session_id", None),
                    _CANCEL_GOVERNANCE_TIMEOUT_S,
                )
                if errors is not None:
                    errors.append(TimeoutError("cancel response timed out"))
                resp = None
            if resp is not None:
                sid = session_id or getattr(env, "session_id", None)
                context = getattr(receipt.value, "context", None)
                final_result = receipt.result if context is not None and context.session_id == sid else None
                resp = self._reconcile_cancel_response(env, resp, final_result)
        finally:
            _CANCEL_RECEIPT.reset(token)
            # Timeout, missing response and outer cancellation all govern the
            # snapshot conservatively rather than depending on the RPC timing.
            await self._govern_interrupt_consumers(
                env, snapshot=snapshot, session_id=session_id,
                result=final_result,
                notify_acp=notify_acp, cancel_gateway_tasks=cancel_gateway_tasks,
            )
        if resp is not None:
            await self._finish_cancelled_cron_session_runs(env, resp, result=final_result)
        return resp

    @staticmethod
    def _reconcile_cancel_response(env, response, result):
        """Reflect the final business cancel result in the interrupt response."""
        if result is None:
            return response
        from e2a.agent_models import AgentResponse
        from agent_gateway.extensions_v2.business_models import (
            AlreadyTerminal, Cancelled, CancelNotFound, Rejected,
        )

        request_id = str(
            getattr(response, "request_id", None) or getattr(env, "request_id", None) or ""
        )
        channel_id = str(
            getattr(response, "channel_id", None) or getattr(env, "channel", None) or ""
        )
        if isinstance(result, Rejected):
            return AgentResponse(
                request_id=request_id, channel_id=channel_id, ok=False,
                payload={"code": result.code, "error": result.message},
            )
        if isinstance(result, (Cancelled, AlreadyTerminal, CancelNotFound)):
            payload = getattr(response, "payload", None)
            if getattr(response, "ok", False) and isinstance(payload, Mapping) and payload.get("success") is True:
                return response
            reply = {
                "event_type": "chat.interrupt_result", "success": True,
                "session_id": str(getattr(env, "session_id", None) or ""),
            }
            if isinstance(result, AlreadyTerminal):
                reply["already_terminal"] = True
            elif isinstance(result, CancelNotFound):
                reply["not_found"] = True
            else:
                targets = result.targets
                if isinstance(targets, (list, tuple)) and all(
                    isinstance(target, Mapping) for target in targets
                ):
                    reply["cancelled_runs"] = [dict(target) for target in targets]
            return AgentResponse(
                request_id=request_id, channel_id=channel_id, ok=True, payload=reply,
            )
        return response

    async def _govern_interrupt_consumers(
        self, env, *, snapshot, session_id=None, result=None,
        notify_acp=False, cancel_gateway_tasks=True,
    ):
        """Stop the snapshot's gateway consumers for one cancel.

        Local consumers always stop: scope keys from the client or from the
        extension result only narrow consumers the gateway can attribute, and an
        empty, unscoped or malformed scope keeps the session scope.
        """
        from collections.abc import Mapping
        from agent_gateway.extensions_v2.business_models import AlreadyTerminal, Cancelled

        params = env.params if isinstance(env.params, dict) else {}
        sid = session_id or getattr(env, "session_id", None)

        def scoped(value):
            return value.strip() if isinstance(value, str) else ""

        requested_run = scoped(params.get("run_id"))
        requested_rid = scoped(params.get("target_request_id"))
        requested_team = scoped(params.get("target_team_id"))

        def normalize(target):
            """Return validated scope keys; ``None`` marks an unusable target."""
            if not isinstance(target, Mapping):
                return None
            target_session = target.get("session_id")
            if target_session is not None and target_session != sid:
                return None
            scope = {}
            for key in ("run_id", "request_id", "target_request_id", "team_id"):
                value = target.get(key)
                if value is None:
                    continue
                if not isinstance(value, str):
                    return None
                if value.strip():
                    scope[key] = value.strip()
            return scope

        scopes = None
        if isinstance(result, Cancelled):
            targets = result.targets
            if isinstance(targets, (tuple, list)):
                normalized = [normalize(target) for target in targets]
                if normalized and all(normalized):
                    scopes = normalized
        elif isinstance(result, AlreadyTerminal):
            run_id = scoped(result.run_id)
            if run_id:
                scopes = [{"run_id": run_id}]
        # Rejected, CancelNotFound and unknown results keep the session scope.

        def team_id_for(rid, tracked):
            if tracked is self._stream_tasks:
                return scoped(self._stream_team_ids.get(rid))
            message = self._non_stream_chat_messages.get(rid)
            message_params = message.params if isinstance(getattr(message, "params", None), dict) else {}
            return scoped(self._expert_stream_route(message_params).get("team_id"))

        def matches(rid, run_id, team_id):
            tracked_run = scoped(run_id)
            if requested_rid and rid != requested_rid:
                return False
            # An untracked scope cannot be attributed locally: keep it in scope.
            if requested_run and tracked_run and tracked_run != requested_run:
                return False
            if requested_team and team_id and team_id != requested_team:
                return False
            if scopes is None:
                return True
            for scope in scopes:
                if scope.get("run_id") and tracked_run and scope["run_id"] != tracked_run:
                    continue
                scope_rid = scope.get("request_id") or scope.get("target_request_id")
                if scope_rid and scope_rid != rid:
                    continue
                if scope.get("team_id") and team_id and scope["team_id"] != team_id:
                    continue
                return True
            return False

        streams, unary = snapshot
        if cancel_gateway_tasks:
            selected = []
            for tracked, candidates in ((self._stream_tasks, streams), (self._non_stream_chat_tasks, unary)):
                for rid, (task, run_id) in candidates.items():
                    if tracked.get(rid) is task and matches(rid, run_id, team_id_for(rid, tracked)):
                        selected.append((tracked, rid, task))
            cancel_rids = [rid for tracked, rid, task in selected
                           if tracked is self._stream_tasks and tracked.get(rid) is task]
            try:
                if notify_acp and cancel_rids:
                    await self._notify_cancelled_acp_prompts(sid, cancel_rids)
            finally:
                try:
                    for _, _, task in selected:
                        task.cancel()
                finally:
                    try:
                        if selected:
                            await asyncio.gather(
                                *(task for _, _, task in selected), return_exceptions=True,
                            )
                    finally:
                        # A consumer may already have finalized; do not pop a replacement task.
                        await self._pop_stream_tracking_and_broadcast([
                            rid for tracked, rid, task in selected
                            if tracked is self._stream_tasks and tracked.get(rid) is task
                        ])

        def has_active_session_work():
            for rid, task in self._stream_tasks.items():
                if rid in self._scheduler_stream_ids:
                    continue
                if self._stream_sessions.get(rid) == sid and not task.done():
                    return True
            for rid, message in self._non_stream_chat_messages.items():
                task = self._non_stream_chat_tasks.get(rid)
                if task is not None and message.session_id == sid and not task.done():
                    return True
            # Snapshot tasks that were not selected by a narrowed result may
            # still be running even if their tracking entry was already dropped.
            for task, _ in (*streams.values(), *unary.values()):
                if not task.done():
                    return True
            return False

        # Session-level cleanup is only safe for a session-wide cancel request
        # whose final result did not narrow the scope, and only when no active
        # work for the session remains (including unselected snapshot tasks).
        session_level = scopes is None and not (requested_run or requested_rid or requested_team)
        if session_level and not has_active_session_work():
            self._clear_session_evolution_states(sid)

    async def _cancel_agent_work_for_session(
        self,
        msg: "Message",
        old_sid: str | None,
        *,
        publish_interrupt_result: bool = True,
        channel_id: str | None = None,
        cancel_gateway_tasks: bool = True,
        agent_notify: Literal["await", "fire_and_forget"] = "await",
        cancel_source: str | None = None,
    ) -> bool:
        """Cancel gateway and AgentServer work for a session.

        Args:
            msg: The gateway message that triggered cancellation.
            old_sid: The session ID whose in-flight work should be cancelled.
            publish_interrupt_result: Whether to publish user-visible interrupt
                results returned by AgentServer. Control commands use this as an
                internal cleanup step, so they suppress the intermediate result
                and only publish their own command notice.
            cancel_gateway_tasks: Whether to cancel in-flight gateway tasks for the
                session. ``False`` means the caller already owns that cleanup.
            agent_notify: ``await`` blocks on AgentServer; ``fire_and_forget`` does not.

        Returns:
            ``True`` when the AgentServer interrupt succeeded (or there was no
            in-flight work to forward); ``False`` when the interrupt request to
            AgentServer failed. Gateway-task cancellation is best-effort and
            does not affect the return value.
        """
        from e2a.message import Message, ReqMethod

        snapshot = self._snapshot_interrupt_work(old_sid, channel_id)
        if not (old_sid or "").strip():
            streams, unary = snapshot
            local_streams = [
                (rid, task) for rid, (task, _) in streams.items()
                if self._stream_tasks.get(rid) is task and not task.done()
            ]
            # Unary targets stay the ones captured before cancelling or awaiting:
            # work started while the governance is in flight is not part of it.
            local_unary = [
                (rid, task) for rid, (task, _) in unary.items()
                if self._non_stream_chat_tasks.get(rid) is task and not task.done()
            ]
            local_rids = [
                rid for rid, task in local_streams if self._stream_tasks.get(rid) is task
            ]
            try:
                # Cancel every snapshot target before awaiting any of them so a
                # cancelled governance can never leave part of the snapshot alive.
                for _, task in local_streams:
                    task.cancel()
                for _, task in local_unary:
                    task.cancel()
            finally:
                try:
                    if local_streams or local_unary:
                        await asyncio.gather(
                            *(task for _, task in local_streams),
                            *(task for _, task in local_unary),
                            return_exceptions=True,
                        )
                finally:
                    try:
                        await self._pop_stream_tracking_and_broadcast(local_rids)
                    finally:
                        self._clear_session_evolution_states(old_sid)
            return True
        sid_for_agent = old_sid.strip()

        # 即使网关侧已无活跃流式拉取任务（例如 Agent 正在执行 shell/工具），也必须通知 AgentServer，
        # 否则仅断开 CLI WebSocket 无法停止已派发的工作。

        # 从 msg.params（已被会话绑定注入 mode）或 channel_states
        # 获取 mode 信息，注入到 cancel params 以确保 AgentServer 找到正确的 agent
        cancel_params = {
            "intent": "cancel",
            "session_id": sid_for_agent,
        }
        cancel_mode = None
        if isinstance(msg.params, dict) and msg.params.get("mode"):
            # 会话绑定已将 mode 写入 msg.params
            cancel_mode = msg.params["mode"]
        else:
            # 回退到 channel_states（按被 cancel 的 session，而非触发消息的 session）
            state = self._channel_states.get(
                self._get_channel_state_key(msg.channel_id, sid_for_agent)
            ) or self._channel_states.get(msg.channel_id)
            if state is not None:
                cancel_mode = state.mode.value if hasattr(state.mode, 'value') else str(state.mode)
        if cancel_mode:
            cancel_params["mode"] = cancel_mode
        # 前端 cancel/supplement 请求可能带 team 标识，确保传递到 AgentServer
        # 以便 _handle_cancel 能正确走 team runtime 清理路径
        if isinstance(msg.params, dict) and msg.params.get("team"):
            cancel_params["team"] = msg.params["team"]
        if isinstance(msg.params, dict) and msg.params.get("trusted_dirs"):
            cancel_params["trusted_dirs"] = msg.params["trusted_dirs"]
        # Preserve the same Runtime agent identity used by the original request.
        # This is required for code/work composition and project-scoped caches.
        if isinstance(msg.params, dict):
            for key in ("work_mode", "project_dir"):
                value = msg.params.get(key)
                if value is not None and str(value).strip():
                    cancel_params[key] = value
            # Client scope keys drive local selection: only text is forwarded.
            for key in ("run_id", "target_request_id", "target_team_id"):
                value = msg.params.get(key)
                if isinstance(value, str) and value.strip():
                    cancel_params[key] = value
        cancel_metadata = dict(msg.metadata or {})
        cancel_metadata.pop(E2A_INTERNAL_CANCEL_SOURCE_KEY, None)
        cancel_source_value = (
            cancel_source.strip() if isinstance(cancel_source, str) else ""
        )

        cancel_req = Message(
            id=f"interrupt_{int(time.time() * 1000):x}_{secrets.token_hex(3)}",
            type="req",
            channel_id=msg.channel_id,
            session_id=sid_for_agent,
            params=cancel_params,
            timestamp=time.time(),
            ok=True,
            req_method=ReqMethod.CHAT_CANCEL,
            metadata=cancel_metadata or None,
            provider=getattr(msg, "provider", None),
            chat_id=getattr(msg, "chat_id", None),
            user_id=getattr(msg, "user_id", None),
            bot_id=getattr(msg, "bot_id", None),
        )
        agent_msg = await self._prepare_agent_dispatch_message(cancel_req)
        env_interrupt = self.message_to_e2a(agent_msg)
        if cancel_source_value:
            env_interrupt.channel_context[E2A_INTERNAL_CANCEL_SOURCE_KEY] = cancel_source_value
        notify_acp = (
            cancel_gateway_tasks and publish_interrupt_result and msg.channel_id == _ACP_CHANNEL_ID
        )

        if agent_notify == "fire_and_forget":
            # Still forward cancelled_tools once AgentServer responds — otherwise
            # the UI keeps spinning until refresh (history was written, live push not).
            self._start_interrupt_task(
                env_interrupt,
                channel_id=msg.channel_id,
                session_id=sid_for_agent,
                metadata=cancel_metadata or None,
                governance={
                    "snapshot": snapshot,
                    "notify_acp": notify_acp,
                    "cancel_gateway_tasks": cancel_gateway_tasks,
                },
            )
            logger.info(
                "[MessageHandler] 已 fire-and-forget 发送 AgentServer 中断: session_id=%s",
                sid_for_agent,
            )
            if publish_interrupt_result:
                await self._send_interrupt_result_notification(
                    msg.id,
                    msg.channel_id,
                    sid_for_agent,
                    "cancel",
                    success=True,
                    metadata=cancel_metadata or None,
                )
            return True

        interrupt_errors: list[Exception] = []
        resp = await self._interrupt_and_govern(
            env_interrupt, snapshot=snapshot, channel_id=msg.channel_id,
            session_id=sid_for_agent, metadata=cancel_metadata or None, publish_tools=False,
            notify_acp=notify_acp, cancel_gateway_tasks=cancel_gateway_tasks,
            errors=interrupt_errors,
        )
        if resp is None:
            if publish_interrupt_result:
                await self._send_interrupt_result_notification(
                    msg.id, msg.channel_id, sid_for_agent, "cancel",
                    message=f"任务终止失败: {interrupt_errors[-1]}" if interrupt_errors else None,
                    success=False, metadata=cancel_metadata or None,
                )
            return False

        payload = resp.payload if isinstance(resp.payload, dict) else {}
        if payload.get("event_type") == "chat.interrupt_result":
            if not publish_interrupt_result:
                logger.info(
                    "[MessageHandler] 已静默 AgentServer 中断结果: request_id=%s ok=%s",
                    resp.request_id,
                    resp.ok,
                )
                return bool(resp.ok)
            out = self._response_to_message(
                resp,
                sid_for_agent,
                request_metadata=msg.metadata,
                app_id=msg.app_id or "",
            )
            operation = get_message_trace(msg)
            if operation is not None:
                attach_message_trace(out, operation)
            await self.publish_robot_messages(out)
            logger.info(
                "[MessageHandler] 已转发 AgentServer 中断结果: request_id=%s ok=%s "
                "killed=%s cancelled_tools=%s ws_id=%s",
                resp.request_id,
                resp.ok,
                payload.get("killed"),
                len(payload.get("cancelled_tools") or []),
                (msg.metadata or {}).get("ws_id", "") if isinstance(msg.metadata, dict) else "",
            )

            # 发送被中断工具的 tool_result 给前端
            await self._send_cancelled_tool_results(
                msg.channel_id, sid_for_agent, payload, msg.metadata
            )
            return bool(resp.ok)

        error_message = "任务终止失败"
        if isinstance(payload, dict):
            raw_error = payload.get("error") or payload.get("message")
            if isinstance(raw_error, str) and raw_error.strip():
                error_message = raw_error.strip()
        elif not resp.ok:
            error_message = "任务终止失败"

        if publish_interrupt_result:
            await self._send_interrupt_result_notification(
                msg.id,
                msg.channel_id,
                sid_for_agent,
                "cancel",
                message=error_message,
                success=False,
                metadata=cancel_metadata or None,
            )
        return False

    async def cancel_agent_sessions_on_disconnect(
        self,
        session_keys: list[tuple[str, ...]],
        *,
        stale_request_keys: list[tuple[str, ...]] | None = None,
        user_id: str | None = None,
    ) -> bool:
        """取消仍绑定在断开连接上的会话（与显式 chat.interrupt 对齐）。

        Args:
            session_keys: ``(channel_id, session_id[, agent_ref])`` 元组，来自
                GatewayServer ``_session_to_client`` 中 ``client is ws`` 的反查。
                当用户在同一 ``session_id`` 上重连导致旧 WS 在该映射中被覆盖时，
                这里可能为空。
            stale_request_keys: ``(channel_id, request_id[, agent_ref])`` 元组，来自
                GatewayServer ``_request_to_client`` 中 ``client is ws`` 的反查。即使
                ``session_keys`` 为空，这里仍能让我们通过 ``_stream_sessions``
                找出该 WS 上 in-flight stream 对应的 session_id，避免漏取消。

        Returns:
            ``True`` 表示所有会话的 AgentServer 中断均成功（或无可取消的会话）；
            ``False`` 表示至少有一个会话中断失败。已成功的会话不会被回滚。
        """
        merged, recovered_via_requests = self._merge_disconnect_session_keys(
            session_keys,
            stale_request_keys=stale_request_keys,
        )

        logger.info(
            "[MessageHandler] WS 断开触发 cancel: session_keys=%s recovered_from_requests=%s",
            session_keys,
            recovered_via_requests,
        )

        if not merged:
            return True

        seen: set[str] = set()
        all_cleaned = True
        for _channel_id, session_id in merged:
            sid = (session_id or "").strip()
            if not sid or sid in seen:
                continue
            seen.add(sid)
            self.cancel_scheduled_disconnect_cancel(_channel_id, sid)
            cleaned = await self._cancel_disconnect_session(_channel_id, sid, user_id=user_id)
            all_cleaned = cleaned and all_cleaned
        return all_cleaned

    async def schedule_cancel_agent_sessions_on_disconnect(
        self,
        session_keys: list[tuple[str, ...]],
        *,
        stale_request_keys: list[tuple[str, ...]] | None = None,
        delay_seconds: float = _TUI_DISCONNECT_CANCEL_GRACE_SECONDS,
        user_id: str | None = None,
        mode: str | None = None,
    ) -> None:
        """Schedule a disconnect cancel unless the same session reconnects first."""
        merged, recovered_via_requests = self._merge_disconnect_session_keys(
            session_keys,
            stale_request_keys=stale_request_keys,
        )
        logger.info(
            "[MessageHandler] WS 断开延迟 cancel: delay_seconds=%s session_keys=%s recovered_from_requests=%s",
            delay_seconds,
            session_keys,
            recovered_via_requests,
        )
        if not merged:
            return

        seen: set[tuple[str, str]] = set()
        for channel_id, session_id in merged:
            sid = (session_id or "").strip()
            if not sid:
                continue
            task_key = (channel_id, sid)
            if task_key in seen:
                continue
            seen.add(task_key)
            self.cancel_scheduled_disconnect_cancel(channel_id, sid)
            task = asyncio.create_task(
                self._delayed_disconnect_cancel(
                    channel_id, sid, delay_seconds, user_id=user_id, mode=mode
                )
            )
            self._disconnect_cancel_tasks[task_key] = task

    def cancel_scheduled_disconnect_cancel(self, channel_id: str, session_id: str) -> bool:
        """Cancel a pending disconnect-triggered cancel for a reconnected session."""
        sid = (session_id or "").strip()
        if not channel_id or not sid:
            return False
        task = self._disconnect_cancel_tasks.pop((channel_id, sid), None)
        if task is None:
            return False
        if not task.done():
            task.cancel()
        logger.info(
            "[MessageHandler] 已撤销 WS 断开延迟 cancel: channel_id=%s session_id=%s",
            channel_id,
            sid,
        )
        return True

    def _merge_disconnect_session_keys(
        self,
        session_keys: list[tuple[str, ...]],
        *,
        stale_request_keys: list[tuple[str, ...]] | None = None,
    ) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        merged: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()

        def add(channel_id: str, session_id: str) -> bool:
            sid = (session_id or "").strip()
            if not channel_id or not sid:
                return False
            entry = (channel_id, sid)
            if entry in seen:
                return False
            seen.add(entry)
            merged.append(entry)
            return True

        for route_key in session_keys or []:
            if len(route_key) >= 2:
                add(route_key[0], route_key[1])

        recovered_via_requests: list[tuple[str, str]] = []
        for route_key in stale_request_keys or []:
            if len(route_key) < 2:
                continue
            channel_id, request_id = route_key[:2]
            task_session = (self._stream_sessions.get(request_id) or "").strip()
            if add(channel_id, task_session):
                recovered_via_requests.append((channel_id, task_session))

        return merged, recovered_via_requests

    def _build_disconnect_cancel_message(
        self,
        channel_id: str,
        session_id: str,
        user_id: str | None = None,
        mode: str | None = None,
    ) -> "Message":
        from e2a.message import Message, ReqMethod

        disconnect_params = {
            "intent": "cancel",
            "session_id": session_id,
        }
        # mode decides whether AgentServer routes the cancel into the team
        # interrupt path (workflow_disposition=pause for disconnects). An
        # explicit mode (the TUI's tui.disconnect request carries the live
        # client mode) wins; the channel-state table is the fallback for
        # passive transport-close cancels — for TUI/web the table is never
        # populated (they are not control channels), and a mode-less cancel
        # falls into the non-team terminate path, hard-stopping running
        # workflows instead of pausing them.
        cancel_mode = (mode or "").strip()
        if not cancel_mode:
            disconnect_state = self._channel_states.get(
                self._get_channel_state_key(channel_id, session_id)
            ) or self._channel_states.get(channel_id)
            if disconnect_state is not None:
                cancel_mode = (
                    disconnect_state.mode.value
                    if hasattr(disconnect_state.mode, "value")
                    else str(disconnect_state.mode)
                )
        if cancel_mode:
            disconnect_params["mode"] = cancel_mode
        return Message(
            id=f"ws_drop_{int(time.time() * 1000):x}_{secrets.token_hex(4)}",
            type="req",
            channel_id=channel_id,
            session_id=session_id,
            params=disconnect_params,
            timestamp=time.time(),
            ok=True,
            req_method=ReqMethod.CHAT_CANCEL,
            is_stream=False,
            user_id=user_id,
        )

    async def _cancel_disconnect_session(
        self,
        channel_id: str,
        session_id: str,
        user_id: str | None = None,
        mode: str | None = None,
    ) -> bool:
        stub = self._build_disconnect_cancel_message(
            channel_id, session_id, user_id=user_id, mode=mode
        )
        try:
            return bool(
                await self._cancel_agent_work_for_session(
                    stub,
                    session_id,
                    cancel_source=E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
                )
            )
        except Exception:
            logger.warning(
                "[MessageHandler] disconnect cancel failed: channel_id=%s session_id=%s",
                channel_id,
                session_id,
                exc_info=True,
            )
            return False

    async def _delayed_disconnect_cancel(
        self,
        channel_id: str,
        session_id: str,
        delay_seconds: float,
        user_id: str | None = None,
        mode: str | None = None,
    ) -> None:
        task_key = (channel_id, session_id)
        try:
            await asyncio.sleep(max(0.0, delay_seconds))
            await self._cancel_disconnect_session(
                channel_id, session_id, user_id=user_id, mode=mode
            )
        finally:
            if self._disconnect_cancel_tasks.get(task_key) is asyncio.current_task():
                self._disconnect_cancel_tasks.pop(task_key, None)

    async def _new_session_cancel_and_notice(
        self,
        params: NewSessionCancelParams,
        msg: "Message",
    ) -> None:
        """先完成旧会话取消与 AgentServer 中断，再下发 session 已变更提示。"""
        await self._cancel_agent_work_for_session(
            msg,
            params.old_sid,
            publish_interrupt_result=False,
        )
        await self.send_channel_notice(
            params.user_infos,
            params.channel_id,
            params.reply_session_id,
            f"[收到 CLI 指令], session_id 已变更为 {params.new_sid}",
        )

    async def _mode_change_cancel_and_notice(
        self,
        params: ModeChangeCancelParams,
        msg: "Message",
    ) -> None:
        """与 /new_session 一致：先取消当前会话在网关与 Agent 侧的任务，再下发 mode 已变更提示。"""
        await self._cancel_agent_work_for_session(
            msg,
            params.old_sid,
            publish_interrupt_result=False,
        )
        await self.send_channel_notice(
            params.user_infos,
            params.channel_id,
            params.reply_session_id,
            self._build_mode_change_notice_text(params.new_mode_label),
        )

    @staticmethod
    def _build_mode_change_notice_text(mode_label: str) -> str:
        return f"[收到 CLI 指令], mode 已变更为 {mode_label}"

    def handle_mode_switch(
        self,
        mode_str: str,
        *,
        state: "ChannelControlState",
        user_infos: dict[str, Any] | None = None,
        channel_id: str = "",
        reply_session_id: str | None = None,
        msg: "Message | None" = None,
    ) -> bool:
        """校验并应用 \\mode 指令切换运行模式（P3 抽出，降低 MODE_OK 分支耦合）。

        把原内联在 MODE_OK 分支里的「前置白名单校验 + deprecate_mode 查表分发 +
        通知调度」三段集中到本方法，单一事实源::

            _VALID_MODE_INPUTS = NEW_CANONICAL_MODES | DEPRECATION_MAP.keys()

        - 前置校验：mode_str 不在 ``_VALID_MODE_INPUTS`` 时下发「非法指令」通知并
          返回 True（消息已被消费，无需转发给 Agent）。
        - 分发：``deprecate_mode(mode_str)`` 把旧 canonical 静默映射到新 canonical，
          再用 ``ChannelMode(new_mode_str)`` 直接构造（P2 已加 8 个新成员）。新串
          不在 NEW_CANONICAL_MODES 时兜底为 ``ChannelMode.AGENT``。
        - 通知：mode 实际变更时调度 ``_mode_change_cancel_and_notice``（取消旧
          会话任务 + 下发变更提示），否则下发普通变更提示。``user_infos`` 为 None
          时跳过通知调度（仅供单测直接喂状态用）。

        Returns:
            True：消息已被消费（无论合法与否），调用方 ``return True`` 即可。
        """
        if mode_str not in _VALID_MODE_INPUTS:
            logger.warning(
                "handle_mode_switch: 非法指令 mode_str=%r channel=%s sid=%s",
                mode_str, channel_id, reply_session_id,
            )
            if user_infos is not None:
                self.spawn_background_task(
                    self.send_channel_notice(
                        user_infos,
                        channel_id,
                        reply_session_id,
                        "非法指令",
                    )
                )
            return True
        old_mode = state.mode
        old_sid = state.session_id
        state.mode = channel_mode_from_str(mode_str)
        new_label = state.mode.value
        logger.info(
            "handle_mode_switch: channel=%s mode '%s' -> '%s' (old_sid=%s)",
            channel_id, mode_str, new_label, old_sid,
        )
        if user_infos is None:
            return True
        if old_mode != state.mode:
            self.spawn_background_task(
                self._mode_change_cancel_and_notice(
                    ModeChangeCancelParams(
                        user_infos=user_infos,
                        channel_id=channel_id,
                        reply_session_id=reply_session_id,
                        old_sid=old_sid,
                        new_mode_label=new_label,
                    ),
                    msg,
                )
            )
        else:
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos,
                    channel_id,
                    reply_session_id,
                    self._build_mode_change_notice_text(new_label),
                )
            )
        return True

    def _schedule_session_transition(
        self,
        msg: "Message",
        *,
        new_sid: str,
        old_sid: str | None,
        user_infos: dict[str, Any],
        channel_id: str,
        reply_session_id: str | None,
        channel_type: str,
    ) -> None:
        """调度 /new_session 与 /persist 共用的会话切换收尾。

        SessionStart hook 先于旧会话取消通知调度；``reply_session_id`` 由调用方按
        各自时机取值（/persist 在改写消息之后取新 session_id）。
        """
        if self._gateway_hook_handler:
            self.spawn_background_task(
                self._gateway_hook_handler.on_session_start(new_sid, source=channel_type)
            )
        self.spawn_background_task(
            self._new_session_cancel_and_notice(
                NewSessionCancelParams(
                    user_infos=user_infos,
                    channel_id=channel_id,
                    reply_session_id=reply_session_id,
                    new_sid=new_sid,
                    old_sid=old_sid,
                ),
                msg,
            )
        )

    async def _handle_channel_control(self, msg: "Message") -> bool:
        r"""处理 \new_session / \mode / \skills 指令.

        Returns:
            True: 该消息是控制指令，已处理完毕，不需要转发给 Agent。
            False: 非控制指令，继续正常处理。
        """
        user_infos = {
            "id": msg.id,
            "meta_data": msg.metadata,
            "app_id": getattr(msg, "app_id", None) or getattr(msg, "bot_id", None) or "",
            "bot_id": getattr(msg, "bot_id", None) or "",
        }

        ch = msg.channel_id
        channel_type = self._resolve_control_channel_type(msg)
        if channel_type not in self._control_channel_types:
            return False

        params = msg.params or {}
        text = str(params.get("query") or params.get("content") or "").strip()
        if not text:
            return False

        parsed = parse_channel_control_text(text)
        if parsed.action is ParsedControlAction.NONE:
            return False

        logger.info(
            "[MessageHandler] _handle_channel_control channel=%s text=%s action=%s",
            channel_type,
            text,
            parsed.action.value,
        )

        if parsed.action is ParsedControlAction.SKILLS_OK:
            self.spawn_background_task(
                self._skills_slash_notice(user_infos, ch, msg.session_id, msg)
            )
            return True

        # 获取当前会话的状态（使用复合键）
        state = self.get_or_create_channel_state(msg)

        # /join 已认领 team 席位后，除白名单（/exit、只读 /skills list 等）外的控制指令
        # 一律拒绝——执行类指令会改 session/mode/分支/历史或注入 query，破坏席位绑定
        # 或扰乱 team 流程。必须先 /exit。白名单与判定收敛在 JoinExitHandlers，见该类。
        if (
            not self._join_exit.is_allowed_when_joined(parsed.action)
            and self._join_exit.sender_has_joined(msg)
        ):
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos,
                    ch,
                    msg.session_id,
                    "⚠️ 当前已加入 team session，不能执行该指令。请先执行 **/exit** 退出后再试。",
                )
            )
            return True

        if parsed.action is ParsedControlAction.NEW_SESSION_OK:
            old_sid = state.session_id
            try:
                state.session_id = None
                new_sid = await self._decide_channel_session(msg, "create", state)
            except Exception:  # noqa: BLE001
                state.session_id = old_sid
                logger.exception(
                    "[MessageHandler] 创建新会话失败 channel=%s message_id=%s",
                    channel_type,
                    msg.id,
                )
                self.spawn_background_task(
                    self.send_channel_notice(
                        user_infos,
                        ch,
                        msg.session_id,
                        {"error": "创建新会话失败，请稍后重试"},
                    )
                )
                return True
            self._schedule_session_transition(
                msg,
                new_sid=new_sid,
                old_sid=old_sid,
                user_infos=user_infos,
                channel_id=ch,
                reply_session_id=msg.session_id,
                channel_type=channel_type,
            )
            return True
        if parsed.action is ParsedControlAction.PERSIST_OK:
            old_sid = state.session_id
            try:
                state.session_id = None
                new_sid = await self._decide_channel_session(
                    msg,
                    "create",
                    state,
                    persist_session=True,
                )
            except Exception:  # noqa: BLE001
                state.session_id = old_sid
                logger.exception(
                    "[MessageHandler] 创建永续会话失败 channel=%s message_id=%s",
                    channel_type,
                    msg.id,
                )
                self.spawn_background_task(
                    self.send_channel_notice(
                        user_infos,
                        ch,
                        msg.session_id,
                        {"error": "创建永续会话失败，请稍后重试"},
                    )
                )
                return True

            task = parsed.persist_task or ""
            msg.session_id = new_sid
            msg.params = dict(msg.params or {})
            msg.params["query"] = task
            msg.params.setdefault("mode", state.mode.value)
            if (msg.metadata or {}).get("member_name"):
                msg.params["mode"] = "team"
            if "content" in msg.params:
                msg.params["content"] = task
            msg.metadata = dict(msg.metadata or {})
            msg.metadata["persist_session_first_task"] = True

            self._schedule_session_transition(
                msg,
                new_sid=new_sid,
                old_sid=old_sid,
                user_infos=user_infos,
                channel_id=ch,
                reply_session_id=msg.session_id,
                channel_type=channel_type,
            )
            # 与 /review 相同：控制动作已经完成，改写后的正文继续作为首条任务。
            return False
        if parsed.action is ParsedControlAction.PERSIST_BAD:
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos,
                    ch,
                    msg.session_id,
                    "指令格式错误。正确格式：/persist <第一条任务>",
                )
            )
            return True
        if parsed.action is ParsedControlAction.NEW_SESSION_BAD:
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos,
                    ch,
                    msg.session_id,
                    "非法指令",
                )
            )
            return True

        if parsed.action is ParsedControlAction.MODE_OK:
            mode_str = parsed.mode_subcommand or ""
            return self.handle_mode_switch(
                mode_str,
                state=state,
                user_infos=user_infos,
                channel_id=ch,
                reply_session_id=msg.session_id,
                msg=msg,
            )
        if parsed.action is ParsedControlAction.SWITCH_OK:
            switch_str = parsed.switch_subcommand or ""
            target_mode: ChannelMode | None = None
            # state.mode 经 handle_mode_switch 落定后必为新 canonical，故判据查新
            # canonical 字符串集合（与旧 ``in (ChannelMode.X, ...)`` 等价，见
            # ``_SWITCH_AGENT_WORK_MODES`` / ``_SWITCH_CODE_MODES``）。
            if switch_str == "plan":
                # agent 下 plan / fast 已合并：/switch plan 保持 agent.work.normal。
                if state.mode.value in _SWITCH_AGENT_WORK_MODES:
                    target_mode = ChannelMode.AGENT_WORK_NORMAL
                elif state.mode.value in _SWITCH_CODE_MODES:
                    target_mode = ChannelMode.AGENT_CODE_PLAN
            elif switch_str == "fast":
                # agent 下 plan / fast 已合并：/switch fast 保持 agent.work.normal。
                if state.mode.value in _SWITCH_AGENT_WORK_MODES:
                    target_mode = ChannelMode.AGENT_WORK_NORMAL
            elif switch_str == "normal":
                if state.mode.value in _SWITCH_CODE_MODES:
                    target_mode = ChannelMode.AGENT_CODE_NORMAL
            elif switch_str == "team":
                if state.mode.value in _SWITCH_CODE_MODES:
                    target_mode = ChannelMode.TEAM_CODE_NORMAL
            if target_mode is None:
                self.spawn_background_task(
                    self.send_channel_notice(
                        user_infos,
                        ch,
                        msg.session_id,
                        "非法指令",
                    )
                )
                return True
            old_mode = state.mode
            old_sid = state.session_id
            state.mode = target_mode
            new_label = state.mode.value
            if old_mode != state.mode:
                self.spawn_background_task(
                    self._mode_change_cancel_and_notice(
                        ModeChangeCancelParams(
                            user_infos=user_infos,
                            channel_id=ch,
                            reply_session_id=msg.session_id,
                            old_sid=old_sid,
                            new_mode_label=new_label,
                        ),
                        msg,
                    )
                )
            else:
                self.spawn_background_task(
                    self.send_channel_notice(
                        user_infos,
                        ch,
                        msg.session_id,
                        self._build_mode_change_notice_text(new_label),
                    )
                )
            return True
        if parsed.action in (ParsedControlAction.MODE_BAD, ParsedControlAction.SWITCH_BAD):
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos,
                    ch,
                    msg.session_id,
                    "非法指令",
                )
            )
            return True

        if parsed.action is ParsedControlAction.BRANCH_OK:
            self.spawn_background_task(
                self._branch_slash_notice(
                    user_infos, ch, msg.session_id, msg,
                    branch_name=parsed.branch_name or "",
                )
            )
            return True

        if parsed.action is ParsedControlAction.REWIND_OK:
            # 两步确认：先发送确认提示，不立即执行
            turn_index = parsed.rewind_turn or 1
            self.spawn_background_task(
                self._rewind_slash_confirm_prompt(
                    user_infos, ch, msg.session_id, msg,
                    turn_index=turn_index,
                )
            )
            return True

        if parsed.action is ParsedControlAction.REWIND_CONFIRM:
            # 用户确认执行 rewind
            self.spawn_background_task(
                self._rewind_slash_notice(
                    user_infos, ch, msg.session_id, msg,
                    turn_index=parsed.rewind_turn or 1,
                )
            )
            return True

        if parsed.action is ParsedControlAction.REWIND_CANCEL:
            # 用户取消 rewind
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos, ch, msg.session_id,
                    "[收到 /rewind cancel] 已取消回退操作。",
                )
            )
            return True

        if parsed.action is ParsedControlAction.REWIND_BAD:
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos,
                    ch,
                    msg.session_id,
                    "非法指令，/rewind 须带正整数轮次编号，如 /rewind 2",
                )
            )
            return True

        # ── origin/develop: /review / /security-review 指令 ──
        if parsed.action is ParsedControlAction.REVIEW_BAD:
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos,
                    ch,
                    msg.session_id,
                    "非法指令，/review 参数过长或含有非法控制字符",
                )
            )
            return True

        # ── V2: /join / /exit 共享会话指令 ──
        if parsed.action is ParsedControlAction.JOIN_OK:
            self.spawn_background_task(
                self._join_exit.join_slash_handler(user_infos, ch, msg, parsed)
            )
            return True
        if parsed.action is ParsedControlAction.JOIN_BAD:
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos, ch, msg.session_id,
                    "⚠️ join 指令格式错误",
                )
            )
            return True
        if parsed.action is ParsedControlAction.EXIT_OK:
            self.spawn_background_task(
                self._join_exit.exit_slash_handler(user_infos, ch, msg, parsed)
            )
            return True
        if parsed.action is ParsedControlAction.EXIT_BAD:
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos, ch, msg.session_id,
                    "exit 指令格式错误。正确格式：/exit <session_id>",
                )
            )
            return True

        # ── origin/develop: /review / /security-review 指令 ──
        if parsed.action is ParsedControlAction.REVIEW_OK:
            # /review [args]：注入 review prompt，转发 Agent 执行 gh pr list/view/diff 并分析
            pr_arg = parsed.pr_arg or ""
            language = await self._resolve_response_language(msg)
            review_prompt = build_review_prompt(pr_arg, language=language)
            if msg.params is None:
                msg.params = {}
            msg.params["query"] = review_prompt
            logger.info(
                "[MessageHandler] /review prompt injected channel=%s pr_arg=%s",
                channel_type,
                pr_arg or "<none>",
            )
            return False  # 继续转发给 AgentServer，让 Agent 执行审查

        if parsed.action is ParsedControlAction.SECURITY_REVIEW_BAD:
            self.spawn_background_task(
                self.send_channel_notice(
                    user_infos,
                    ch,
                    msg.session_id,
                    "非法指令，/security-review 参数过长或含有非法控制字符",
                )
            )
            return True

        if parsed.action is ParsedControlAction.SECURITY_REVIEW_OK:
            extra_arg = parsed.security_review_arg or ""
            cwd = (
                msg.metadata.get("cwd")
                if isinstance(msg.metadata, dict)
                else None
            )
            try:
                # 在注入阶段预执行只读 git 命令并把输出内联进 prompt；
                # 任一命令非零退出（如 origin/HEAD 未设置 / 无共同历史）即中止，
                # 不转发给 Agent。git 与语言查询并发，避免 5s E2A 阻塞预执行。
                security_prompt = await self._build_security_review_prompt(
                    msg, extra_arg, cwd,
                )
            except GitPreExecError as exc:
                await self.send_channel_notice(
                    user_infos,
                    ch,
                    msg.session_id,
                    f"/security-review 无法执行：{exc}",
                )
                return True
            if msg.params is None:
                msg.params = {}
            msg.params["query"] = security_prompt
            logger.info(
                "[MessageHandler] /security-review prompt injected channel=%s extra_arg=%s",
                channel_type,
                extra_arg or "<none>",
            )
            return False

        return False

    async def _skills_slash_notice(
        self,
        user_infos: dict[str, Any],
        channel_id: str,
        reply_session_id: str | None,
        msg: "Message",
    ) -> None:
        """受控通道整行 /skills list：请求 skills.list 并以 CHAT_FINAL 通知透传。

        skills.list 响应载荷形如 ``{"skills": [...]}`` / ``{"error": "..."}``，
        不含 ``content`` 字段。多数 IM 通道（微信/钉钉/企微/WhatsApp 等）的 ``send``
        仅从 ``payload.content`` / ``params.content`` 取文本，缺 ``content`` 即被当作
        空消息丢弃，导致 /skills list 无返回（/skills 本身不经此分支故不受影响）。
        因此这里用 ``format_skills_list_for_notice`` 把载荷渲染成纯文本放入 ``content``，
        同时保留原始字段：飞书仍可经 ``_build_skills_list_card_content`` 识别 ``skills``
        键渲染为卡片，其它 IM 通道则回退到读取 ``content`` 文本。
        """
        from e2a.message import Message, ReqMethod

        from agent_gateway.message_handler.command_parser.slash_command import (
            format_skills_list_for_notice,
        )

        req_id = f"skills_slash_{int(time.time() * 1000):x}_{secrets.token_hex(3)}"
        skills_req = Message(
            id=req_id,
            type="req",
            channel_id=msg.channel_id,
            session_id=msg.session_id,
            params={},
            timestamp=time.time(),
            ok=True,
            req_method=ReqMethod.SKILLS_LIST,
            is_stream=False,
            metadata=msg.metadata,
            provider=getattr(msg, "provider", None),
            chat_id=getattr(msg, "chat_id", None),
            user_id=getattr(msg, "user_id", None),
            bot_id=getattr(msg, "bot_id", None),
        )
        try:
            env = self.message_to_e2a(skills_req)
            resp = await self._send_non_stream_agent_request(env)
            if resp.ok:
                if isinstance(resp.payload, dict):
                    notice_payload: dict[str, Any] = dict(resp.payload)
                else:
                    notice_payload = {"data": resp.payload}
            else:
                err = ""
                if isinstance(resp.payload, dict):
                    err = str(resp.payload.get("error") or "").strip()
                notice_payload = {
                    "error": f"获取技能列表失败{(': ' + err) if err else ''}",
                }
            # 渲染纯文本 content，供只读 content 的 IM 通道（微信等）下发。
            notice_payload["content"] = format_skills_list_for_notice(
                notice_payload if isinstance(notice_payload, dict) else None
            )
            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id, notice_payload
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[MessageHandler] /skills list 请求失败: %s", exc)
            await self.send_channel_notice(
                user_infos,
                channel_id,
                reply_session_id,
                {"content": f"获取技能列表失败：{exc}", "error": f"获取技能列表失败：{exc}"},
            )

    async def _branch_slash_notice(
        self,
        user_infos: dict[str, Any],
        channel_id: str,
        reply_session_id: str | None,
        msg: "Message",
        *,
        branch_name: str = "",
    ) -> None:
        """受控通道 /branch：分叉当前会话，切换到新 session 并通知。

        Sends session.fork to AgentServer so both filesystem copy (history.json,
        metadata) and in-memory context copy (DeepAgent checkpointer + context
        engine) are performed atomically.
        """
        from e2a.gateway_normalize import e2a_from_agent_fields
        from e2a.message import ReqMethod

        state = self.get_or_create_channel_state(msg)
        source_sid = state.session_id
        if not source_sid:
            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id,
                {"error": "当前无活跃会话，无法分叉"},
            )
            return

        channel_type = self._resolve_control_channel_type(msg)

        try:
            env = e2a_from_agent_fields(
                request_id=f"branch-{int(time.time() * 1000):x}-{secrets.token_hex(3)}",
                channel_id=channel_type,
                session_id=source_sid,
                req_method=ReqMethod.SESSION_FORK,
                params={
                    "source_session_id": source_sid,
                    "title": branch_name,
                },
                is_stream=False,
                timestamp=time.time(),
            )
            resp = await self._send_non_stream_agent_request(env)
            if not resp.ok:
                payload = dict(resp.payload or {}) if isinstance(resp.payload, dict) else {}
                raise ValueError(str(payload.get("error") or "session.fork failed"))

            result = dict(resp.payload or {}) if isinstance(resp.payload, dict) else {}
            fork_sid = str(result.get("session_id") or "").strip()
            if not fork_sid:
                raise ValueError("session.fork returned empty session_id")
            fork_title = result.get("title", branch_name or "Branched conversation")

            old_sid = state.session_id
            state.session_id = fork_sid

            await self._cancel_agent_work_for_session(msg, old_sid)

            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id,
                f"[收到 /branch 指令] 已分叉会话「{fork_title}」，当前已切换到新会话。",
            )
            logger.info(
                "[MessageHandler] /branch 完成: source=%s fork=%s title=%s",
                source_sid, fork_sid, fork_title,
            )
        except ValueError as e:
            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id,
                {"error": f"分叉失败：{e}"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[MessageHandler] /branch 失败: %s", exc)
            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id,
                {"error": f"分叉失败：{exc}"},
            )

    async def _rewind_slash_confirm_prompt(
        self,
        user_infos: dict[str, Any],
        channel_id: str,
        reply_session_id: str | None,
        msg: "Message",
        *,
        turn_index: int = 1,
    ) -> None:
        """受控通道 /rewind N：发送确认提示（两步确认第一步）。

        IM 渠道 /rewind 是不可逆操作，需要确认后才执行。
        """
        state = self.get_or_create_channel_state(msg)
        target_sid = state.session_id
        if not target_sid:
            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id,
                {"error": "当前无活跃会话，无法回退"},
            )
            return

        await self.send_channel_notice(
            user_infos, channel_id, reply_session_id,
            f"[收到 /rewind {turn_index} 指令] 确认要回退到第 {turn_index} 轮吗？\n"
            f"此操作不可逆，将删除第 {turn_index} 轮及之后的所有对话。\n"
            f"请回复 /rewind confirm {turn_index} 确认，或 /rewind cancel 取消。\n"
            f"注意：回退不影响手动编辑的文件或通过 bash 执行的命令。",
        )

    async def _rewind_slash_notice(
        self,
        user_infos: dict[str, Any],
        channel_id: str,
        reply_session_id: str | None,
        msg: "Message",
        *,
        turn_index: int = 1,
    ) -> None:
        """受控通道 /rewind N：回退当前会话到指定轮次并通知。

        转发到 AgentServer（原子性截断 history + context + checkpointer）；
        E2A 不可达时直接返回错误，不回退 Gateway 本地目录
        （方案 §8：禁止用部署侧目录代替用户目录）。
        """
        from e2a.gateway_normalize import e2a_from_agent_fields
        from e2a.message import ReqMethod

        state = self.get_or_create_channel_state(msg)
        target_sid = state.session_id
        if not target_sid:
            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id,
                {"error": "当前无活跃会话，无法回退"},
            )
            return

        try:
            await self._cancel_agent_work_for_session(msg, target_sid)

            # --- E2A-first: 转发到 AgentServer 原子性处理 ---
            context_ok = False
            try:
                env = e2a_from_agent_fields(
                    request_id=f"rewind-{int(time.time() * 1000):x}-{secrets.token_hex(3)}",
                    channel_id=channel_id,
                    session_id=target_sid,
                    req_method=ReqMethod.SESSION_REWIND,
                    params={"session_id": target_sid, "turn_index": turn_index},
                    is_stream=False,
                    timestamp=time.time(),
                )
                resp = await self._send_non_stream_agent_request(env)
                if resp.ok:
                    pl = resp.payload if isinstance(resp.payload, dict) else {}
                    preview = pl.get("content_preview", "")
                    remaining = pl.get("remaining_records", 0)
                    removed = pl.get("removed_records", 0)
                    context_ok = pl.get("rewind_context", False)

                    await self.send_channel_notice(
                        user_infos, channel_id, reply_session_id,
                        f"[收到 /rewind 指令] 已回退到第 {turn_index} 轮"
                        f'（"{preview[:50]}"）'
                        f"，删除 {removed} 条记录，剩余 {remaining} 条。",
                    )
                    logger.info(
                        "[MessageHandler] /rewind 完成(E2A): session=%s turn=%s context=%s",
                        target_sid, turn_index, context_ok,
                    )
                    return
                # AgentServer 已返回业务错误，说明传输可用。远程/AgentOS 模式
                # 不能以“不可达”覆盖真实错误；也不回退到 Gateway 本地目录。
                error_payload = resp.payload if isinstance(resp.payload, dict) else {}
                logger.warning("[MessageHandler] /rewind E2A failed: %s", error_payload)
                await self.send_channel_notice(
                    user_infos, channel_id, reply_session_id,
                    error_payload or {"error": "回退失败"},
                )
                return
            except Exception as e2a_exc:
                logger.warning("[MessageHandler] /rewind E2A failed: %s", e2a_exc)

            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id,
                {"error": "AgentServer 不可达，无法回退"},
            )
        except ValueError as e:
            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id,
                {"error": f"回退失败：{e}"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[MessageHandler] /rewind 失败: %s", exc)
            await self.send_channel_notice(
                user_infos, channel_id, reply_session_id,
                {"error": f"回退失败：{exc}"},
            )

    # ---------- user_messages ----------

    def is_user_queue_full(self) -> bool:
        """Return whether the inbound message queue has reached its limit."""
        return self._user_messages.full()

    async def publish_user_messages(self, msg: "Message") -> None:
        """将消息放入 user_messages 队列（异步）."""
        queue_request_trace(msg)
        if getattr(self, "_trace_request_stopped", False):
            release_message_trace(msg, requests=True)
        await self._user_messages.put(msg)

    async def _publish_runtime_wake(self, msg: "Message") -> None:
        """Accept Runtime wakeups only while the forwarding host is live."""
        if not self._running:
            raise RuntimeError("runtime wake host is not forwarding")
        await self.publish_user_messages(msg)

    def _defer_queue_put(
        self,
        queue: asyncio.Queue["Message"],
        msg: "Message",
        *,
        kind: str,
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        async def _put() -> None:
            await queue.put(msg)

        task = asyncio.create_task(
            _put(),
            name=f"agentos-{kind}-deferred-{getattr(msg, 'id', '')}",
        )
        tasks = getattr(self, "_deferred_put_tasks", None)
        if tasks is None:
            tasks = set()
            self._deferred_put_tasks = tasks
        tasks.add(task)

        def _done(done: asyncio.Task) -> None:
            tasks.discard(done)
            if done.cancelled() and on_cancel is not None:
                try:
                    on_cancel()
                except Exception:  # noqa: BLE001 - trace cleanup is best-effort
                    logger.debug(
                        "[MessageHandler] deferred put trace cleanup failed",
                        exc_info=True,
                    )

        task.add_done_callback(_done)

    def publish_user_messages_nowait(self, msg: "Message") -> None:
        """将消息放入 user_messages 队列（同步）.

        队列有界后不能再假定 put_nowait 必然成功。满了就转入后台 put，
        保留消息并形成背压，避免在同步调用点抛出 QueueFull。
        """
        queue_request_trace(msg)
        if getattr(self, "_trace_request_stopped", False):
            release_message_trace(msg, requests=True)
        try:
            self._user_messages.put_nowait(msg)
        except asyncio.QueueFull:
            logger.warning(
                "[MessageHandler] user queue full, deferring nowait publish: id=%s",
                getattr(msg, "id", ""),
            )
            self._defer_queue_put(
                self._user_messages,
                msg,
                kind="inbound",
                on_cancel=lambda: release_message_trace(msg, requests=True),
            )

    async def consume_user_messages(self, timeout: float | None = None) -> "Message | None":
        """消费一条 user_messages；timeout 为 None 则阻塞，否则超时返回 None."""
        if timeout is not None and timeout <= 0:
            try:
                return self._user_messages.get_nowait()
            except asyncio.QueueEmpty:
                return None
        try:
            if timeout is None:
                return await self._user_messages.get()
            return await asyncio.wait_for(self._user_messages.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    # ---------- robot_messages ----------

    def _is_chat_stream(self, rid: str) -> bool:
        """``rid`` 是否为计入运行态的对话流（``chat.send``）。

        计数口径与 ``_should_emit_processing_status_for_stream`` 对齐：只有
        会发 processing_status 的流式任务（emit=True，即 chat.send）算“对话
        任务在跑”。``history.get`` / ``chat.error`` 等只读/异常流登记在
        ``_stream_modes`` 供取消取 mode 与 cron 回填 mode 用，但**不计入运行态**，
        否则它们退出时会让保存锁计数悬空在最后一次广播值。emit 标志在启动时
        先于 mode 写入、两者成对 pop（见 ``_pop_stream_tracking``），故
        ``_stream_modes`` 中的 rid 必有对应标志项。
        """
        return bool(self._stream_emits_processing_status.get(rid))

    def _iter_active_stream_modes(self) -> list[str]:
        """计入运行态的活跃对话任务 mode 快照（流式 chat + 非流式 chat）。

        流式只取对话流（见 ``_is_chat_stream``），``_active_chat_tasks`` 天然
        都是对话任务，二者合并即覆盖全部“需触发配置保存锁”的任务。
        """
        return [
            mode
            for rid, mode in self._stream_modes.items()
            if self._is_chat_stream(rid)
        ] + [*self._active_chat_tasks.values()]

    def has_active_streams(self) -> bool:
        """是否有非 team 模式的用户对话任务正在运行（配置保存锁用，只读）。

        team 任务用隔离 cron_* 会话、不受配置热更新影响，故配置保存锁
        （前端禁用 + ack task_running + 后端拒绝）只看非 team 任务。
        覆盖流式（``_stream_modes``）与非流式 chat（``_active_chat_tasks`` 存 mode）。

        default fallback mode（如 ``"plan"``）经 ``is_team_mode`` 返回 False，
        不会误判为 team，故历史无 mode 的路径仍计入锁。
        """
        return any(
            not ChannelMode.is_team_mode(mode)
            for mode in self._iter_active_stream_modes()
        )

    async def _broadcast_task_global_running(self) -> None:
        """向所有 web ws 客户端广播当前全局运行态快照（task.global_running）。

        running/count 只计非 team 任务（team 任务不受配置热更新影响，不触发
        配置保存锁），保证多任务并发时计数准确、幂等。
        任何 chat 任务的起止点都应调用，让跨窗口配置保存锁感知运行态变化。
        """
        try:
            web_channel = self._resolve_web_channel()
            if web_channel is not None:
                all_modes = self._iter_active_stream_modes()
                count = sum(
                    1 for mode in all_modes
                    if not ChannelMode.is_team_mode(mode)
                )
                # 非团队活跃 mode 明细，供排查“保存锁卡禁用”时定位是哪个 rid 残留。
                non_team_modes = [m for m in all_modes if not ChannelMode.is_team_mode(m)]
                team_modes = [m for m in all_modes if ChannelMode.is_team_mode(m)]
                await web_channel.broadcast_event("task.global_running", {
                    "event_type": "task.global_running",
                    "running": bool(count),
                    "count": count,
                })
                # chat_stream_rids 计入运行态的对话流数；stream_rids 为注册流总数
                # （含 history.get 等 emit=False 非对话流），故前者 <= 后者。
                chat_stream_rids = sum(
                    1 for rid in self._stream_modes if self._is_chat_stream(rid)
                )
                logger.debug(
                    "[task.global_running] broadcast: running=%s non_team_count=%d "
                    "non_team_modes=%s team_modes=%s chat_stream_rids=%d "
                    "stream_rids=%d active_chat_rids=%d",
                    bool(count), count, non_team_modes, team_modes, chat_stream_rids,
                    len(self._stream_modes), len(self._active_chat_tasks),
                )
            else:
                logger.info(
                    "[task.global_running] skip broadcast: web channel 未就绪 "
                    "(stream_rids=%d active_chat_rids=%d)",
                    len(self._stream_modes), len(self._active_chat_tasks),
                )
        except Exception:
            logger.debug("[task.global_running] broadcast failed", exc_info=True)

    def set_channel_manager(self, channel_manager: Any) -> None:
        """注入 ChannelManager 引用，供广播全局事件（如 task.global_running）取 web channel 用。

        MessageHandler 在 ChannelManager 之前实例化（ChannelManager 构造需要 message_handler），
        故通过此方法在装配阶段回填引用。
        """
        self._channel_manager = channel_manager

    async def _broadcast_models_updated(self) -> None:
        """把 AgentServer 的 models.updated 推送给所有 Web 连接。"""
        web_channel = self._resolve_web_channel()
        if web_channel is None:
            return
        try:
            await web_channel.broadcast_event("models.updated", {})
            logger.info("[MessageHandler] broadcasted models.updated")
        except Exception as exc:  # noqa: BLE001
            # 与 _broadcast_push_terminated 一致：models.updated 是前端刷新可用
            # 模型列表的唯一通道，失败须在生产 INFO 级日志可查。
            logger.warning("[MessageHandler] broadcast models.updated failed: %s", exc)

    async def _broadcast_push_terminated(self, payload: dict[str, Any]) -> None:
        """把 ``gateway.push_terminated`` 推送给所有 Web 连接。

        来源：``HttpSseAgentServerClient._push_loop`` 在 events/stream 连续失败
        达到 ``_PUSH_MAX_CONNECT_FAILURES`` 次后，停止推送循环前合成的 frame
        （issue #115 现象 1）。

        **事件性质与前端契约**：这是 **pod 级** 事件——只表示 gateway 失去对
        某个 agentserver pod 的 push 订阅（载荷 ``affected_scope="pod"``，
        ``api_root`` 标识具体 pod），不代表整个 gateway 不可用。受影响会话的
        后续 server_push 可能延迟或丢失，但前端→gateway 的 WS 仍然健康。

        因此前端收到此事件后 **应当只显示提示**（"推送通道暂时不可用，新消息
        可能延迟"），**不得无条件重建 SSE/WS**——否则单个 pod 故障会引发所有
        不相关会话的连接抖动，且 reconnect 不会触发 gateway 重新订阅 pod 的
        push 通道（gateway 自身的 _push_loop 退避重连逻辑会处理）。

        广播范围：载荷是 pod 级的，但当前实现仍广播给所有 Web 连接，因为
        前端按 ``api_root`` 过滤的成本高于直接广播（连接数有限），事件本身
        的处理成本（显示一条 toast）也极低。若未来 Web 连接数显著增长或
        pod 数量增加，可在 payload 补 ``affected_sessions`` 列表做精确路由。
        """
        web_channel = self._resolve_web_channel()
        if web_channel is None:
            return
        try:
            await web_channel.broadcast_event("gateway.push_terminated", payload)
            logger.info(
                "[MessageHandler] broadcasted gateway.push_terminated: reason=%s api_root=%s",
                payload.get("reason"),
                payload.get("api_root"),
            )
        except Exception as exc:  # noqa: BLE001
            # gateway.push_terminated 是通知前端「推送已永久终止」的唯一通道；
            # 失败时若只 DEBUG 级记录，生产 INFO 日志下无任何痕迹，前端会
            # 静默挂等在已断开的 SSE 上（issue #115 现象 1 原样重现）。故提
            # 升到 WARNING 并带异常信息，便于排查。
            #
            # 广播失败不能向上抛——_handle_agent_server_push_ordered 调用方
            # （_push_loop / RuntimeRoutedAgentClient._handle_pod_push）不期望
            # 一条通知帧的转发失败把推送通道整条链路炸掉。
            logger.warning(
                "[MessageHandler] broadcast gateway.push_terminated failed: %s", exc
            )

    def _resolve_web_channel(self) -> Any:
        """从 ChannelManager 取 web channel 实例（广播用）；取不到返回 None。"""
        cm = getattr(self, "_channel_manager", None)
        if cm is None:
            return None
        try:
            return cm.get_channel("web")
        except Exception:
            return None

    def _set_trace_dispatch_stopped(self, stopped: bool) -> None:
        """Release observational state for responses produced after dispatch stops."""
        self._trace_dispatch_stopped = stopped

    @staticmethod
    def _attach_derived_response_owner(msg: "Message") -> None:
        operation = current_request_trace()
        if operation is None:
            return
        owner = getattr(operation, "parent_operation", None)
        if owner is None:
            return
        if getattr(msg, "_gateway_trace_operation", None) is not None:
            return
        if getattr(msg, "id", "") != operation.request_id:
            return
        if getattr(msg, "channel_id", "") != owner.channel:
            return
        attach_message_trace(msg, owner)

    #: 进入出站去重的状态帧事件类型。两者共用上游会话投影 revision，
    #: 因此可以放在同一水位里比较；key 里带事件类型，不影响其它 revision 空间。
    _STATUS_FRAME_EVENTS = frozenset({"chat.processing_status", "runtime.snapshot"})

    def _admit_status_frame(self, msg: "Message") -> bool:
        """判断一条出站帧是否值得发布（只对状态帧生效）。

        返回 False 表示这条帧是上游重发或同一 request 的重复终态，应直接丢弃。
        非状态帧一律放行，且不产生任何状态，保证其它事件的行为不受影响。

        判定分两层：
        - revision 单调门：同一 (事件, session, app 作用域) 只放行更高的会话投影
          revision。缺失或非法的 revision 放行且不推进水位——team / 专家团 /
          auto_harness / heartbeat / mailbox / cron 的帧本来就不带这个字段，伪造
          水位会把随后到达的真实帧挡住。
        - 权威终态去重：上游一轮内可能产生多条 (state, reason) 不同的终态帧，
          revision 各不相同，单调门拦不住；但它们对追加型消费方完全是噪音。
          裸 false（is_processing=False 但 is_complete 不为 True）不参与，它表示
          「单个执行结束」，team 并行成员各自结束都会发一条。同一 request 重新
          变忙（续跑/补问/team 常驻流新一轮）时撤销登记，新一轮终态照常放行。

        只投给 Web 消费方的状态帧（channel_id=web 且无 fan_out_targets）不做
        进程级裁决：Web 客户端自带 revision 单调门，且上游 Front 的恢复回放
        只对 channel_id=web 触发，入队前吞掉同 revision 重放会堵死恢复通道。
        """
        # 出站帧构造方包含 SimpleNamespace 等桩对象，可能没有 payload 属性；
        # 缺属性或非 dict 一律按非状态帧放行，与其它事件的行为保持一致。
        payload = getattr(msg, "payload", None)
        if not isinstance(payload, dict):
            return True
        event_type = payload.get("event_type")
        if event_type not in self._STATUS_FRAME_EVENTS:
            return True
        metadata = getattr(msg, "metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
        if getattr(msg, "channel_id", "") == "web" and not metadata.get("fan_out_targets"):
            return True
        try:
            session_id = str(msg.session_id or payload.get("session_id") or "")
            # 同一 session 会 fan-out 到多个渠道 / 多个飞书 app，也可能同时投给
            # 会话主链路与 session_live 旁路订阅，分区键必须带上投递作用域，
            # 否则先到的投递会挡掉后到投递的同一 revision 终态。
            app_scope = msg.app_id or msg.channel_id or ""
            delivery_scope = str(metadata.get("delivery_scope") or "")
            if delivery_scope:
                app_scope = f"{app_scope}\0{delivery_scope}"
            revision = read_revision(payload, metadata)
            status_key = ("status", event_type, session_id, app_scope)
            if not self._status_frame_watermark.admit(status_key, revision):
                logger.debug(
                    "[MessageHandler] 丢弃重复状态帧: event=%s request_id=%s session_id=%s "
                    "app_scope=%s revision=%s",
                    event_type, msg.id, session_id, app_scope, revision,
                )
                return False
            # cron 补帧没有显式 request_id，不能用 msg.id 兜底。
            request_id = str(payload.get("request_id") or "")
            if not request_id or not session_id:
                return True
            terminal_key = f"{session_id}\0{request_id}\0{app_scope}"
            marker = payload.get("runtime_event")
            if (
                event_type == "chat.processing_status"
                and payload.get("is_processing") is True
                # 兼容从未发过版本的旧渠道；已有水位后，无版本忙态不能重开。
                and (revision is not None or self._status_frame_watermark.peek(status_key) is None)
                and payload.get("live_replay") is not True
                and not (isinstance(marker, dict) and marker.get("replayed") is True)
            ):
                self._status_terminal_requests.forget(terminal_key)
                if (
                    request_id in self._stream_tasks
                    and self._stream_sessions.get(request_id) == session_id
                    and not delivery_scope
                    and (self._stream_app_ids.get(request_id) or self._stream_channels.get(request_id)) == app_scope
                ):
                    self._push_terminal_streams.discard(request_id)
                    self._owner_terminal_streams.discard(request_id)
                    self._stream_processing_finished.discard(request_id)
            elif payload.get("is_processing") is False and payload.get("is_complete") is True:
                if self._status_terminal_requests.is_duplicate(terminal_key):
                    logger.debug(
                        "[MessageHandler] 丢弃重复权威终态: request_id=%s session_id=%s "
                        "app_scope=%s",
                        request_id, session_id, app_scope,
                    )
                    return False
        except Exception:  # pylint: disable=broad-exception-caught
            # 判定失败不能吞帧：退回纯透传语义并留下告警。
            logger.warning(
                "[MessageHandler] 状态帧去重判定失败，按放行处理: id=%s", msg.id, exc_info=True,
            )
        return True

    async def publish_robot_messages(
        self, msg: "Message", *, should_publish: Callable[[], bool] | None = None,
    ) -> bool:
        """Return whether the response passed the post-routing guard and was queued."""
        # Outbound Pipeline（数字分身出站路由）— 在入队前运行
        if self._outbound_pipeline is not None:
            try:
                await self._outbound_pipeline.apply(msg)
            except Exception:
                logger.exception("Outbound pipeline error, message queued without routing")
        if should_publish is not None and not should_publish():
            return False
        if not self._admit_status_frame(msg):
            return False
        self._attach_derived_response_owner(msg)
        msg = queue_response_trace(msg)
        if getattr(self, "_trace_dispatch_stopped", False):
            release_message_trace(msg)
        try:
            await self._robot_messages.put(msg)
        except BaseException:
            release_response_trace(msg, reason="queue_failed")
            raise
        return True

    def publish_robot_messages_nowait(self, msg: "Message") -> None:
        """将 Agent 响应放入 robot_messages 队列（同步）."""
        if not self._admit_status_frame(msg):
            return
        self._attach_derived_response_owner(msg)
        msg = queue_response_trace(msg)
        if getattr(self, "_trace_dispatch_stopped", False):
            release_message_trace(msg)
        try:
            self._robot_messages.put_nowait(msg)
        except asyncio.QueueFull:
            logger.warning(
                "[MessageHandler] robot queue full, deferring nowait publish: id=%s",
                getattr(msg, "id", ""),
            )
            self._defer_queue_put(
                self._robot_messages,
                msg,
                kind="robot",
                on_cancel=lambda: release_response_trace(msg, reason="queue_failed"),
            )
        except BaseException:
            release_response_trace(msg, reason="queue_failed")
            raise

    async def consume_robot_messages(self, timeout: float | None = None) -> "Message | None":
        """消费一条 robot_messages；timeout 为 None 则阻塞，否则超时返回 None."""
        if timeout is not None and timeout <= 0:
            try:
                return self._robot_messages.get_nowait()
            except asyncio.QueueEmpty:
                return None
        try:
            if timeout is None:
                return await self._robot_messages.get()
            return await asyncio.wait_for(self._robot_messages.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def _ensure_acp_agent_session(self) -> str:
        from e2a.gateway_normalize import e2a_from_agent_fields
        from e2a.message import ReqMethod

        env = e2a_from_agent_fields(
            request_id=f"acp-session-create-{int(time.time() * 1000):x}-{secrets.token_hex(3)}",
            channel_id=_ACP_CHANNEL_ID,
            req_method=ReqMethod.SESSION_CREATE,
            params={
                "create_token": secrets.token_hex(16),
                "mode": "agent",
                "is_swarm": False,
            },
            is_stream=False,
            timestamp=time.time(),
        )
        resp = await self._send_non_stream_agent_request(env)
        if not resp.ok:
            payload = dict(resp.payload or {}) if isinstance(resp.payload, dict) else {}
            raise RuntimeError(str(payload.get("error") or "acp session.create failed"))
        payload = dict(resp.payload or {}) if isinstance(resp.payload, dict) else {}
        resolved = payload.get("sessionId") or payload.get("session_id")
        resolved_str = str(resolved or "").strip()
        if not resolved_str:
            raise RuntimeError("acp session.create returned empty session_id")
        return resolved_str

    async def _resolve_acp_internal_session_id(
        self,
        external_session_id: str | None,
    ) -> tuple[str | None, bool]:
        external = str(external_session_id or "").strip()
        if not external:
            return None, False

        cached = self._acp_session_aliases.get(external)
        if cached:
            return cached, cached != external

        async with self._acp_session_alias_lock:
            cached = self._acp_session_aliases.get(external)
            if cached:
                return cached, cached != external

            ensured = await self._ensure_acp_agent_session()
            self._bind_acp_alias(external, ensured)
            return ensured, ensured != external

    async def _prepare_agent_dispatch_message(self, msg: "Message") -> "Message":
        with trace_stage("preprocess.session"):
            return await self._prepare_agent_dispatch_message_impl(msg)

    async def _prepare_agent_dispatch_message_impl(self, msg: "Message") -> "Message":
        from e2a.message import ReqMethod

        msg = self._attach_original_request_to_ask_user_answer(msg)
        if msg.channel_id != _ACP_CHANNEL_ID:
            return msg
        if msg.req_method in (ReqMethod.INITIALIZE, ReqMethod.SESSION_CREATE):
            return msg

        internal_session_id, aliased = await self._resolve_acp_internal_session_id(msg.session_id)
        if not internal_session_id:
            return msg

        params = dict(msg.params or {})
        params["session_id"] = internal_session_id

        metadata = dict(msg.metadata or {})
        if aliased:
            metadata.setdefault(_ACP_ORIGINAL_SESSION_ID_KEY, str(msg.session_id or ""))

        return replace(
            msg,
            session_id=internal_session_id,
            params=params,
            metadata=metadata or None,
        )

    def _resolve_acp_external_session_id(
        self,
        session_id: str | None,
        metadata: dict[str, Any] | None = None,
    ) -> str | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None

        original = ""
        if isinstance(metadata, dict):
            original = str(metadata.get(_ACP_ORIGINAL_SESSION_ID_KEY) or "").strip()
        if original:
            return original

        bound = self._acp_alias_by_internal.get(sid)
        return bound[0] if bound else sid

    @staticmethod
    def resolve_at_file_references(
        content: str,
        cwd: str | None = None,
        max_file_size: int | None = _DEFAULT_INLINE_FILE_SIZE_LIMIT,
        *,
        max_total_inline_bytes: int = DEFAULT_TOTAL_INLINE_BYTES,
    ) -> str:
        """Parse ``@path`` references in *content* and inline the file text.

        Supported forms:
        - ``@relative/path`` / ``@/absolute/path`` — resolved against *cwd*
        - ``@"path with spaces"`` — quoted paths
        - ``@path#L10-20`` — line-range suffix (ignored for now, whole file read)

        Only UTF-8 text is inlined, bounded by per-file and per-message byte
        limits. Other files retain escaped absolute-path references for tools.
        The message budget bounds file body text; truncation notices also
        consume the remaining budget. XML wrappers, path attributes and
        deferred file references are excluded, so rendered output may be larger.
        ``max_file_size=None`` disables only the per-file limit. If a file
        cannot be read, the original ``@path`` is kept unchanged.
        """
        if not content:
            return content

        working_dir = cwd or os.getcwd()
        remaining_bytes = max(0, max_total_inline_bytes)
        seen_paths: dict[str, str] = {}

        # Match @path or @"quoted path", optionally followed by #L... line range
        pattern = _AT_FILE_REFERENCE_PATTERN

        def _replacer(m: re.Match[str]) -> str:
            nonlocal remaining_bytes
            raw = m.group("quoted") or m.group("plain") or ""
            if not raw:
                return m.group(0)

            # Skip @agent-xxx mentions (not file references)
            if raw.startswith("agent-") or raw.startswith("agent:"):
                return m.group(0)

            # Resolve path
            if raw.startswith("~/"):
                home = os.path.expanduser("~")
                resolved = os.path.join(home, raw[2:])
            elif MessageHandler._is_absolute_reference_path(raw):
                resolved = raw
            else:
                resolved = os.path.join(working_dir, raw)

            try:
                path = Path(resolved).resolve()
            except (OSError, ValueError, RuntimeError) as exc:
                logger.warning("Failed to resolve file reference %r: %s", raw, exc)
                return m.group(0)

            try:
                if not path.is_file():
                    return m.group(0)
                path_key = os.path.normcase(str(path))
                if path_key in seen_paths:
                    return file_reference(path, seen_paths[path_key], "already_inlined")
                file_limit = remaining_bytes if max_file_size is None else max(0, max_file_size)
                limit = min(file_limit, remaining_bytes)
                message_limited = remaining_bytes <= file_limit
                result = read_inline_file(path, limit)
                seen_paths[path_key] = result.file_type
                if result.text is None:
                    return file_reference(path, result.file_type, result.reason)
                if result.truncated and not result.text:
                    reason = "inline_budget_exhausted" if message_limited else "truncated_empty"
                    return file_reference(path, "text", reason)
                text = result.text
                suffix = ""
                reason = ""
                if result.truncated:
                    if message_limited:
                        reason = ' reason="inline_budget_exhausted"'
                    suffix = (
                        f"\n... (truncated, original_size={result.original_size} bytes; "
                        f"use a file reading tool to continue: {escape(str(path), quote=True)})"
                    )
                inline_bytes = len(text.encode("utf-8")) + len(suffix.encode("utf-8"))
                remaining_bytes = max(0, remaining_bytes - inline_bytes)
                text = f"{text}{suffix}"
                return (
                    f'\n<file-content path="{escape(raw, quote=True)}"{reason}>\n{text}\n</file-content>\n'
                )
            except (OSError, ValueError):
                return m.group(0)

        return pattern.sub(_replacer, content)

    @staticmethod
    def extract_agent_mentions(content: str) -> list[str]:
        """Parse ``@agent-xxx`` and ``@"xxx (agent)"`` mentions from content.

        Returns list of agent type names (without "agent-" prefix), deduplicated.
        """
        if not content:
            return []

        results: list[str] = []

        # Match quoted format: @"<type> (agent)"
        for m in re.finditer(r'(^|\s)@"([\w:.@-]+)\s+\(agent\)"', content):
            results.append(m.group(2))

        # Match unquoted format: @agent-<type>
        for m in re.finditer(r'(^|\s)@(agent-[\w:.@-]+)', content):
            full = m.group(2)
            results.append(full[len("agent-"):])

        # Deduplicate preserving order
        seen: set[str] = set()
        unique: list[str] = []
        for name in results:
            if name not in seen:
                seen.add(name)
                unique.append(name)
        return unique

    @staticmethod
    def _is_absolute_reference_path(raw: str) -> bool:
        return raw.startswith("/") or (len(raw) >= 3 and raw[1] == ":" and raw[2] == "\\")

    @staticmethod
    def _resolve_reference_path(raw: str, cwd: str | None = None) -> str:
        working_dir = cwd or os.getcwd()
        if raw.startswith("~/"):
            return os.path.join(os.path.expanduser("~"), raw[2:])
        if MessageHandler._is_absolute_reference_path(raw):
            return raw
        return os.path.join(working_dir, raw)

    @classmethod
    def _normalize_structured_attachments(
        cls,
        attachments: Any,
        cwd: str | None = None,
    ) -> list[dict[str, Any]]:
        if not isinstance(attachments, list):
            return []

        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in attachments:
            if not isinstance(item, dict):
                continue
            raw_path = str(item.get("path") or "").strip()
            if not raw_path:
                continue
            resolved_path = cls._resolve_reference_path(raw_path, cwd)
            if resolved_path in seen:
                continue
            seen.add(resolved_path)
            normalized.append(
                {
                    "path": resolved_path,
                    "type": str(item.get("type") or "file").strip() or "file",
                    "filename": str(item.get("filename") or Path(resolved_path).name).strip(),
                }
            )
        return normalized

    @classmethod
    def strip_attached_mentions(
        cls,
        content: str,
        attachments: list[dict[str, Any]],
        cwd: str | None = None,
    ) -> str:
        if not content or not attachments:
            return content

        attached_paths = {
            cls._resolve_reference_path(str(item.get("path") or ""), cwd)
            for item in attachments
            if str(item.get("path") or "").strip()
        }
        if not attached_paths:
            return content

        pattern = _AT_FILE_REFERENCE_PATTERN

        def _replacer(match: re.Match[str]) -> str:
            raw = match.group("quoted") or match.group("plain") or ""
            if not raw:
                return match.group(0)
            # Skip @agent-xxx mentions (not file references)
            if raw.startswith("agent-") or raw.startswith("agent:"):
                return match.group(0)
            resolved = cls._resolve_reference_path(raw, cwd)
            if resolved not in attached_paths:
                return match.group(0)
            return f"{match.group('prefix')}{raw}"

        return pattern.sub(_replacer, content)

    @classmethod
    def _resolve_structured_attachments(
        cls,
        content: str,
        attachments: Any,
        cwd: str | None = None,
    ) -> str:
        normalized = cls._normalize_structured_attachments(attachments, cwd)
        if not normalized:
            return content

        prefix = " ".join(f'@"{item["path"]}"' for item in normalized)
        cleaned_content = cls.strip_attached_mentions(content, normalized, cwd)
        merged_content = f"{prefix} {cleaned_content}".strip()
        return cls.resolve_at_file_references(merged_content, cwd=cwd)

    @staticmethod
    def message_to_e2a(msg: "Message") -> "E2AEnvelope":
        from e2a.gateway_normalize import message_to_e2a_or_fallback

        return message_to_e2a_or_fallback(msg)


    @staticmethod
    def _merge_agent_metadata(
        request_metadata: dict[str, Any] | None,
        response_metadata: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """合并 Agent 响应 metadata 与网关请求 metadata。

        send_push / 工具链返回的响应常不带 metadata，通道（如钉钉 batchSend）需要
        请求侧的 dingtalk_sender_id、conversation_type 等；响应中有同名字段时优先响应。
        """
        req_md = request_metadata or {}
        resp_md = response_metadata or {}
        if not req_md and not resp_md:
            return None
        merged: dict[str, Any] = {**req_md, **resp_md}
        for key in _DELIVERY_IDENTITY_METADATA_KEYS:
            if key in req_md:
                merged[key] = req_md[key]
        return merged

    @staticmethod
    def _normalize_agent_error_event(
        payload: dict[str, Any],
        *,
        legacy_failed: bool,
    ) -> str | None:
        """Normalize Runtime and legacy Agent errors for Channel delivery."""
        source_event = payload.get("event_type")
        runtime_error = source_event in ("runtime.error", "chat.error")
        legacy_error = (
            legacy_failed
            and source_event in (None, "")
            and "error" in payload
        )
        if runtime_error or legacy_error:
            payload["event_type"] = "chat.error"
            payload["is_complete"] = True
            return "chat.error"
        return source_event if isinstance(source_event, str) else None

    @staticmethod
    def _uses_legacy_chat_error_protocol(
        request_method: Any,
        request_params: dict[str, Any] | None = None,
    ) -> bool:
        """Whether a source-less unary failure belongs to the chat event flow."""
        from e2a.message import ReqMethod

        method = getattr(request_method, "value", request_method)
        if method in {
            ReqMethod.CHAT_SEND.value,
            ReqMethod.CHAT_RESUME.value,
            ReqMethod.CHAT_ANSWER.value,
            ReqMethod.CHAT_SWARMFLOW_REPLY.value,
        }:
            return True
        return (
            method == ReqMethod.CHAT_CANCEL.value
            and isinstance(request_params, dict)
            and request_params.get("intent") == "resume"
        )

    @staticmethod
    def _response_to_message(
        resp: "AgentResponse",
        session_id: str | None,
        *,
        request_metadata: dict[str, Any] | None = None,
        app_id: str | None = None,
        request_method: Any = None,
        request_params: dict[str, Any] | None = None,
    ) -> "Message":
        from e2a.message import EventType, Message

        metadata = MessageHandler._merge_agent_metadata(request_metadata, resp.metadata)

        # ── V2: 合并 resp 的 agent_ref ──
        resp_agent_ref = getattr(resp, "agent_ref", None)

        # 从 metadata 中提取 group_digital_avatar 和 enable_memory 字段
        # 这些字段在 message_to_e2a 中被放入 metadata，需要在这里提取出来
        group_digital_avatar = bool(metadata.get("group_digital_avatar", False)) if metadata else False
        enable_memory = bool(metadata.get("enable_memory", True)) if metadata else True

        # 检查 payload 中是否包含 event_type，如果包含则创建事件消息
        event_type = None
        payload = resp.payload
        if resp.payload and isinstance(resp.payload, dict):
            payload = apply_a2ui_text_fallback_to_gateway_payload(
                dict(resp.payload),
                channel_id=resp.channel_id,
            )
            payload = normalize_legacy_health_check_relay_payload(payload)
            event_type_str = MessageHandler._normalize_agent_error_event(
                payload,
                legacy_failed=(
                    not bool(resp.ok)
                    and MessageHandler._uses_legacy_chat_error_protocol(
                        request_method,
                        request_params,
                    )
                ),
            )
            if isinstance(event_type_str, str):
                try:
                    event_type = EventType(event_type_str)
                    # 如果是事件类型，创建事件消息而不是响应消息
                    return Message(
                        id=resp.request_id,
                        type="event",
                        channel_id=resp.channel_id,
                        session_id=session_id,
                        params={},
                        timestamp=time.time(),
                        ok=event_type != EventType.CHAT_ERROR,
                        payload=payload,
                        event_type=event_type,
                        metadata=metadata,
                        app_id=app_id,
                        agent_ref=resp_agent_ref,
                        group_digital_avatar=group_digital_avatar,
                        enable_memory=enable_memory,
                    )
                except ValueError:
                    # 不是有效的 EventType，继续作为普通响应处理
                    pass

        # 普通响应消息
        return Message(
            id=resp.request_id,
            type="res",
            channel_id=resp.channel_id,
            session_id=session_id,
            params={},
            timestamp=time.time(),
            ok=resp.ok,
            payload=payload,
            event_type=EventType.CHAT_FINAL,
            metadata=metadata,
            app_id=app_id,
            agent_ref=resp_agent_ref,
            group_digital_avatar=group_digital_avatar,
            enable_memory=enable_memory,
        )

    def set_credential_access(self, credential_access: CredentialAccess) -> None:
        """Bind the local credential port before forwarding starts."""
        self._credential_access = credential_access

    async def _handle_login_credential_refresh_push(self, chunk: Any) -> bool:
        """AgentServer 请求给在用的登录模型凭据续期。是这类消息返回 ``True``。

        续期是同步 HTTP，放线程里跑；结果用 ``auth.credentials.update`` 推回去。
        全程失败都只记日志：AgentServer 会按自己的重试间隔再来要。
        """
        from agent_gateway.auth.login_credentials import CREDENTIAL_REFRESH_EVENT

        payload = chunk.payload if isinstance(chunk.payload, dict) else None
        if payload is None or payload.get("event_type") != CREDENTIAL_REFRESH_EVENT:
            return False
        from agent_gateway.auth.passthrough import refreshed_credential_for_ref

        credential_ref = str(payload.get("credential_ref") or "")
        try:
            access = getattr(self, '_credential_access', None)
            if access is None:
                update = await asyncio.to_thread(refreshed_credential_for_ref, credential_ref)
            else:
                result = await access.credential_update_for_ref(credential_ref)
                update = result.to_params() if result is not None else None
        except Exception:  # noqa: BLE001 — 续期失败不能影响 push 通道上的其他消息
            logger.warning("[MessageHandler] 登录凭据续期失败", exc_info=True)
            return True
        if update is not None:
            await self.push_login_credential_update(update)
        return True

    async def _handle_workspace_usage_report_push(self, payload: dict[str, Any]) -> None:
        """Agent 校准上报用量。Gateway 自己写 ``workspace_quota_usage``，不转给前端。"""
        user_id = str(payload.get("user_id") or "").strip()
        group_id = str(payload.get("group_id") or "").strip()
        bot_id = str(payload.get("bot_id") or "").strip()
        raw = payload.get("used_bytes")
        if not user_id or not bot_id:
            logger.warning("[workspace.usage] ignore usage report: missing user_id/bot_id")
            return
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            logger.warning(
                "[workspace.usage] ignore usage report: invalid used_bytes=%r",
                raw,
            )
            return
        try:
            from agent_gateway.enterprise.capabilities.workspace.quota import (
                upsert_usage_cache,
            )

            await upsert_usage_cache(
                user_id=user_id,
                group_id=group_id,
                bot_id=bot_id,
                used_bytes=raw,
            )
        except Exception:  # noqa: BLE001
            logger.warning("[workspace.usage] usage report upsert failed", exc_info=True)

    async def push_login_credential_update(self, params: dict[str, Any]) -> bool:
        """把登录凭据的新 token（或撤销）推给 AgentServer。返回是否被接受。"""
        from e2a.gateway_normalize import e2a_from_agent_fields
        from e2a.message import ReqMethod

        env = e2a_from_agent_fields(
            request_id=f"auth-credentials-update-{secrets.token_hex(6)}",
            req_method=ReqMethod.AUTH_CREDENTIALS_UPDATE,
            params=dict(params),
            timestamp=time.time(),
        )
        try:
            resp = await self._send_non_stream_agent_request(env)
        except Exception:  # noqa: BLE001
            logger.warning("[MessageHandler] 登录凭据推送失败", exc_info=True)
            return False
        return bool(getattr(resp, "ok", False))

    async def _handle_agent_server_push(self, wire: dict[str, Any]) -> None:
        """Serialize server-push handling so a final cannot overtake its deltas."""
        lock = getattr(self, "_server_push_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._server_push_lock = lock
        async with lock:
            await self._handle_agent_server_push_ordered(wire)

    async def _handle_agent_server_push_ordered(self, wire: dict[str, Any]) -> None:
        """AgentServer ``send_push`` 下行：与 RPC 共用连接但不得占用 unary/stream 等待队列。"""
        from e2a.wire_codec import parse_agent_server_wire_chunk

        try:
            chunk = parse_agent_server_wire_chunk(wire)
        except Exception as e:
            logger.exception("[MessageHandler] server_push 解析失败: %s", e)
            _audit_agent_push_handle(wire, e)
            return
        if (
            isinstance(chunk.payload, dict)
            and chunk.payload.get("event_type") == "jiuwenmate.group.inspect"
        ):
            # Feishu membership and message reads can take seconds. They must not
            # hold the ordered push lock, or the next colleague's check times out.
            self.spawn_background_task(
                self._handle_feishu_group_push(chunk.payload),
                name="feishu-group-inspect",
            )
            return
        if (
            isinstance(chunk.payload, dict)
            and chunk.payload.get("event_type") == "jiuwenmate.thinking_notice"
        ):
            await self._handle_thinking_notice_push(chunk.payload)
            return
        if (
            isinstance(chunk.payload, dict)
            and chunk.payload.get("event_type") == "jiuwenmate.delivery.send"
        ):
            if isinstance(chunk.payload.get("file"), dict):
                # An upload may take minutes; it must not hold the ordered push lock.
                self.spawn_background_task(
                    self._handle_result_delivery_push(chunk.payload),
                    name="result-delivery",
                )
            else:
                await self._handle_result_delivery_push(chunk.payload)
            return
        if (
            isinstance(chunk.payload, dict)
            and chunk.payload.get("event_type") == "workspace.quota.usage_report"
        ):
            await self._handle_workspace_usage_report_push(chunk.payload)
            return
        rid = str(chunk.request_id or "")
        if await self._handle_login_credential_refresh_push(chunk):
            return
        sid_raw = wire.get("session_id")
        if sid_raw is not None and str(sid_raw).strip():
            session_id: str | None = str(sid_raw)
        else:
            session_id = self._stream_sessions.get(rid)

        push_payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        push_session_id = (
            session_id
            or str(push_payload.get("session_id") or "").strip()
            or None
        )
        pending_pauses = getattr(self, "_pause_result_pending", None)
        if (
            push_session_id
            and pending_pauses
            and push_session_id in pending_pauses
            and push_payload.get("event_type") == "chat.processing_status"
            and push_payload.get("is_processing") is False
        ):
            deferred = getattr(self, "_deferred_pause_pushes", None)
            if deferred is None:
                deferred = self._deferred_pause_pushes = {}
            deferred.setdefault(push_session_id, []).append(wire)
            logger.info(
                "[MessageHandler] deferred pause completion push until interrupt_result: "
                "session_id=%s request_id=%s",
                push_session_id, rid,
            )
            return

        from agent_gateway.extensions.video_duplex.backend.tasks.bridge import (
            EVENT,
            handle_checkpoint_push,
        )

        if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "models.updated":
            await self._broadcast_models_updated()
            return
        if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "gateway.push_terminated":
            # ``HttpSseAgentServerClient._push_loop`` synthesises this frame
            # right before it gives up on an agentserver pod (issue #115
            # 现象 1): without it, the frontend SSE stays attached to a
            # gateway that has no source to push, so the user must refresh
            # manually. Broadcast it so the web client can show a reconnect
            # prompt / rebuild the SSE.
            await self._broadcast_push_terminated(chunk.payload)
            return
        if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == EVENT:
            await handle_checkpoint_push(self.agent_client, chunk, session_id)
            return
        if await self._handle_trajectory_update_push(chunk, session_id):
            return
        if await self._handle_diagnosis_push(chunk, session_id):
            return
        
        # 获取原始请求的 metadata，用于合并
        request_metadata = self._stream_metadata.get(rid)
        
        # 获取 AgentServer 返回的 metadata
        wmd = wire.get("metadata")
        if isinstance(wmd, dict):
            resp_md = {
                k: v
                for k, v in wmd.items()
                if k not in E2A_WIRE_INTERNAL_METADATA_KEYS
            }
        else:
            resp_md = None

        # 合并 metadata：请求 metadata 在前，响应 metadata 在后（响应优先）
        bus_metadata = MessageHandler._merge_agent_metadata(request_metadata, resp_md)

        if chunk.channel_id == _ACP_CHANNEL_ID:
            session_id = self._resolve_acp_external_session_id(session_id, bus_metadata)
        if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == SESSION_REQUEST_COMPLETED_EVENT:
            pending_session_id = self._awaiting_host_completion.pop(rid, None)
            if pending_session_id is not None:
                self._call_chat_completed(pending_session_id, rid)
            return
        if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") in {
            TOPIC_STARTERS_READY_EVENT,
            TOPIC_STARTERS_CONTROL_CHANGED_EVENT,
        }:
            if self.on_recommendation_event is not None:
                body = {
                    key: value
                    for key, value in chunk.payload.items()
                    if key != "event_type"
                }
                await self.on_recommendation_event(str(chunk.payload.get("event_type")), body)
            return
        if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == PROMPT_SUGGESTION_READY_EVENT:
            if session_id and self.on_prompt_suggestion is not None:
                await self.on_prompt_suggestion(session_id, rid, dict(chunk.payload))
            return
        if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "cron.response":
            # Cron tool mutations are server-push frames.  They may be handled
            # after the chat stream finalizer has removed ``_stream_user_ids``.
            # CronTools therefore carries this internal value from the
            # authenticated AgentServer request context.  Prefer the live
            # Gateway mapping when it still exists; reject a disagreement rather
            # than letting a stale/malformed frame cross user boundaries.
            mapped_owner = str(self._stream_user_ids.get(rid) or "").strip()
            wire_metadata = wire.get("metadata")
            pushed_owner = (
                str(wire_metadata.get("_jiuwenswarm_cron_owner_user_id") or "").strip()
                if isinstance(wire_metadata, dict)
                else ""
            )
            if mapped_owner and pushed_owner and mapped_owner != pushed_owner:
                logger.warning(
                    "[MessageHandler] discard cron push with mismatched owner: request_id=%s",
                    rid,
                )
                return
            # Agent 侧会把路由 group/bot 放进 wire metadata（与 owner user 同级），
            # 避免仅依赖 _stream_metadata.routing（权限续跑 request_id 可能对不上）。
            cron_payload = dict(chunk.payload)
            body_data = cron_payload.get("data")
            if not isinstance(body_data, dict):
                body_data = {}
                cron_payload["data"] = body_data
            else:
                body_data = dict(body_data)
                cron_payload["data"] = body_data
            owner_routing: dict[str, str] = {}
            if isinstance(wire_metadata, dict):
                for src_key, dst_key in (
                    ("_jiuwenswarm_cron_owner_group_id", "group_id"),
                    ("_jiuwenswarm_cron_owner_bot_id", "bot_id"),
                ):
                    pushed = str(wire_metadata.get(src_key) or "").strip()
                    if pushed:
                        owner_routing[dst_key] = pushed
                        if not str(body_data.get(dst_key) or "").strip():
                            body_data[dst_key] = pushed
            await self._handle_cron_push_payload(
                payload=cron_payload,
                request_id=rid,
                channel_id=chunk.channel_id,
                session_id=session_id,
                metadata=bus_metadata,
                user_id=mapped_owner or pushed_owner or None,
                owner_routing=owner_routing,
            )
            return
        if self._is_terminal_stream_chunk(chunk):
            if isinstance(chunk.payload, dict) and "execution_id" in chunk.payload:
                # Execution completion is bookkeeping, not a stream-abort command.
                # The RPC consumer still owns its remaining frames and cleanup.
                return
            # AgentServer 通过 send_push 发来流的终止哨兵 chunk（例如
            # session.delete 连带取消流时）。不能只丢弃——否则网关侧
            # process_stream 协程仍挂在 queue.get() 上等待更多 chunk，形成
            # 僵尸流，导致该会话被生命周期守卫永久锁定。取消对应的 Task，
            # 触发 process_stream 的 CancelledError → finally 清理 _stream_modes。
            task = self._stream_tasks.get(rid)
            if task is not None and not task.done():
                logger.info(
                    "[MessageHandler] server_push 终止 chunk → 取消流式 Task: request_id=%s",
                    rid,
                )
                task.cancel()
            else:
                logger.debug(
                    "[MessageHandler] server_push 终止 chunk（无活跃 Task）: request_id=%s",
                    rid,
                )
            return

        # Track evolution state on the server_push path as well.
        if not await self._handle_evolution_chunk(chunk, session_id, bus_metadata):
            return

        # 多应用：push 重建 Message 时补 app_id，否则 _resolve_app_id 兜底 "default"，
        # channel_manager 精确路由 ChannelKey(channel_id, "default") 在多 app 场景拿不到
        # 正确 channel 实例（feishu config.app_id 非空时注册 key 是真实 app_id），
        # 退到 _get_channel_by_id 扫描会命中第一个实例，导致 send_user_file 等工具 push
        # 投递到错误 app 的 channel（config.chat_id/last_chat_id 不符）→ 文件发错人或发不出。
        # 流式请求取 _stream_app_ids[rid]（与 process_stream 一致）；非流式请求
        # _stream_app_ids 未注册，回退 request_metadata["app_id"]（入站已透传）。
        _push_app_id = (
            self._stream_app_ids.get(rid, "")
            or (request_metadata.get("app_id") if isinstance(request_metadata, dict) else "")
            or (resp_md.get("app_id") if isinstance(resp_md, dict) else "")
        )
        out = self._chunk_to_message(
            chunk, session_id=session_id, metadata=bus_metadata,
            app_id=_push_app_id,
        )
        # 企业版 cron 执行页只订 /live，不挂会话 WS；send_file 的 chat.file
        # 若只进 WebChannel 会被丢掉。旁路抄进 CronLiveBus。
        self._mirror_cron_live_file_push(out)
        if await self.publish_robot_messages(out) is False:
            return
        if isinstance(chunk.payload, dict):
            if chunk.channel_id == "web" and chunk.payload.get("event_type") == "chat.processing_status":
                self._web_status.observe(rid, session_id, chunk.payload, wmd)
            self._note_push_processing_terminal(rid, chunk.payload)
            self._maybe_release_team_busy_affinity(session_id, chunk.payload)
        logger.debug(
            "[MessageHandler] server_push 已写入 robot_messages: request_id=%s channel_id=%s app_id=%s",
            rid,
            chunk.channel_id,
            _push_app_id,
        )

    async def _handle_trajectory_update_push(
        self,
        chunk: Any,
        session_id: str | None,
    ) -> bool:
        """Forward one AgentServer trajectory watermark to the browser channel."""
        payload = chunk.payload
        if not isinstance(payload, dict) or payload.get("event_type") != "trace.updated":
            return False
        resolved_session_id = str(payload.get("session_id") or session_id or "").strip()
        trace_id = str(payload.get("trace_id") or "").strip()
        if not resolved_session_id or not trace_id:
            logger.warning("[MessageHandler] invalid trajectory update push ignored")
            return True
        try:
            revision = int(payload.get("revision", 0))
        except (TypeError, ValueError, OverflowError):
            logger.warning("[MessageHandler] invalid trajectory update revision ignored")
            return True
        if revision < 1:
            logger.warning("[MessageHandler] non-positive trajectory update revision ignored")
            return True
        web_channel = self._resolve_web_channel()
        if web_channel is None:
            logger.debug(
                "[MessageHandler] trajectory update skipped because web channel is unavailable"
            )
            return True
        from agent_gateway.channel_manager.web.trace_update import CommittedTraceUpdate

        try:
            frame_seq = int(payload.get("frame_seq", 0))
        except (TypeError, ValueError, OverflowError):
            # A malformed frame watermark must not cost the record watermark
            # that arrived with it; the reader recovers frames on its next read.
            logger.warning("[MessageHandler] invalid trajectory frame_seq ignored")
            frame_seq = 0
        web_channel.schedule_trajectory_updates(
            (
                CommittedTraceUpdate(
                    session_id=resolved_session_id,
                    trace_id=trace_id,
                    revision=revision,
                    store_epoch=payload.get("store_epoch"),
                    lifecycle=str(payload.get("lifecycle") or "final"),
                    frame_seq=max(0, frame_seq),
                ),
            )
        )
        return True

    async def _handle_diagnosis_push(
        self,
        chunk: Any,
        session_id: str | None,
    ) -> bool:
        """Forward one AgentServer diagnosis event to the browser connections of its session."""
        payload = chunk.payload
        if not isinstance(payload, dict):
            return False
        event = payload.get("event_type")
        if event not in _DIAGNOSIS_PUSH_EVENTS:
            return False
        resolved_session_id = str(payload.get("session_id") or session_id or "").strip()
        if not resolved_session_id:
            logger.warning("[MessageHandler] diagnosis push without session_id ignored")
            return True
        web_channel = self._resolve_web_channel()
        if web_channel is None:
            logger.debug("[MessageHandler] diagnosis push skipped because web channel is unavailable")
            return True
        body = {key: value for key, value in payload.items() if key != "event_type"}
        try:
            await web_channel.send_session_event(resolved_session_id, str(event), body)
        except Exception:  # noqa: BLE001
            logger.warning("[MessageHandler] diagnosis push forward failed", exc_info=True)
        return True

    def set_cron_controller(self, controller: Any) -> None:
        self._cron_controller = controller

    def _mirror_cron_live_file_push(self, msg: "Message") -> None:
        """cron 执行会话上的 chat.file / chat.media 抄进 CronLiveBus。"""
        payload = msg.payload if isinstance(getattr(msg, "payload", None), dict) else {}
        event = str(
            payload.get("event_type")
            or getattr(getattr(msg, "event_type", None), "value", None)
            or getattr(msg, "event_type", None)
            or ""
        ).strip()
        if event not in ("chat.file", "chat.media"):
            return
        sid = str(
            getattr(msg, "session_id", None) or payload.get("session_id") or ""
        ).strip()
        # 不在这里用 cron_/__cron__ 前缀过滤：web「立即执行」的 exec_session_id
        # 可能是 AgentServer 返回的任意 id；是否属于活跃 cron 跑次由
        # scheduler.mirror_exec_session_live_event → exec_session_id 精确匹配判定。
        if not sid:
            return
        controller = getattr(self, "_cron_controller", None)
        scheduler = getattr(controller, "scheduler", None) if controller is not None else None
        mirror = getattr(scheduler, "mirror_exec_session_live_event", None)
        if not callable(mirror):
            return
        try:
            mirror(sid, event, payload)
        except Exception:  # noqa: BLE001 — 直播旁路失败不挡主投递
            logger.warning(
                "[MessageHandler] cron live file mirror failed session_id=%s event=%s",
                sid,
                event,
                exc_info=True,
            )

    @staticmethod
    def _is_permission_resume(env: Any, session_id: str | None) -> bool:
        """Recognize approval replies independently of the session ID format.

        The scheduler releases a hold only when one exists for this session,
        including when the reply lands on a different Gateway replica.
        """
        sid = str(session_id or "").strip()
        if not sid:
            return False
        return answers_paused_calls(getattr(env, "params", None))

    @staticmethod
    def _cron_permission_resume_settled(
        *,
        tracking: bool,
        cancelled: bool,
        request_error: BaseException | None,
        saw_another_pause: bool,
    ) -> bool:
        """点允许的这一轮写完、并且没有再冒出新提问，才擦纸条。"""
        if not tracking or cancelled or saw_another_pause:
            return False
        return request_error is None

    def _release_cron_permission_hold(self, session_id: str | None) -> None:
        """续跑写完了：通知调度器擦掉「还在等」的纸条。"""
        controller = self._cron_controller
        mark = getattr(controller, "mark_permission_resume_succeeded", None)
        if not callable(mark):
            return
        try:
            mark(str(session_id or ""))
        except Exception:  # noqa: BLE001
            logger.warning(
                "[MessageHandler] release cron permission hold failed session_id=%s",
                session_id,
                exc_info=True,
            )

    def create_cron_scheduler(
        self,
        store: Any,
        agent_client: Any | None = None,
    ) -> Any:
        """Build the Gateway-owned scheduler for an explicitly injected host."""
        from agent_gateway.cron.scheduler import CronSchedulerService

        return CronSchedulerService(
            store=store,
            agent_client=(
                self.agent_client if agent_client is None else agent_client
            ),
            message_handler=self,
        )

    async def _handle_cron_push_payload(
        self,
        *,
        payload: dict[str, Any],
        request_id: str,
        channel_id: str,
        session_id: str | None,
        metadata: dict[str, Any] | None,
        user_id: str | None = None,
        owner_routing: dict[str, str] | None = None,
    ) -> None:
        cc = self._cron_controller
        if cc is None:
            return
        session_id = self._stream_sessions.get(request_id) or session_id
        action = str(payload.get("action") or "").strip()
        command_id = str(payload.get("command_id") or "").strip()
        params = payload.get("data") or {}
        if not isinstance(params, dict):
            params = {}
        # 对话里的 cron 工具也使用原始请求的华为登录会话。只读 Gateway
        # 保存的请求上下文，不信任工具参数或响应 metadata 里的登录身份。
        request_metadata = self._stream_metadata.get(request_id)
        if not isinstance(request_metadata, dict):
            original_message = getattr(
                self, "_non_stream_chat_messages", {}
            ).get(request_id)
            request_metadata = getattr(original_message, "metadata", None)
        auth_session = (
            str(request_metadata.get("auth_session") or "").strip()
            if isinstance(request_metadata, dict)
            else ""
        )
        owner_user_id = str(user_id or "").strip()

        # 对话里的 cron 工具（list/get/update/…）通常不带 group_id/bot_id；
        # 空值会被 controller normalize 成 default，企业版任务筛不中 → 列表空。
        # 查询类：override=False，只补洞，保留 wire/body 已带的真实租户。
        # create 使用下方从会话上下文和 AgentServer 属主字段解析的可信租户。
        from agent_gateway.common.request_identity import (
            merge_routing_into_params,
            web_routing_identity,
        )
        from agent_gateway.enterprise import is_enterprise

        identity_meta = (
            request_metadata if isinstance(request_metadata, dict) else None
        )
        if identity_meta is None and isinstance(metadata, dict):
            identity_meta = metadata
        # 先保留 body/push 已带的 group/bot，再用 stream routing 补洞；
        # 不要用空的 stream identity 把已有租户盖成 default。
        params = merge_routing_into_params(
            dict(params),
            identity_meta,
            override=False,
        )
        if is_enterprise():
            identity = web_routing_identity(identity_meta)
            for key in ("group_id", "bot_id"):
                routed = str(identity.get(key) or "").strip()
                current = str(params.get(key) or "").strip()
                if routed and current in {"", "default"}:
                    params[key] = routed
                    continue
                if current in {"", "default"} and not routed:
                    params.pop(key, None)
        chat_routing = web_routing_identity(request_metadata)
        fallback_routing = owner_routing or {}
        # Conflicting tenant fields make the push an unsafe source for missing values.
        if any(
            chat_routing.get(key) and fallback_routing.get(key)
            and chat_routing[key] != fallback_routing[key]
            for key in ("group_id", "bot_id")
        ):
            fallback_routing = {}
        route_group_id = chat_routing.get("group_id") or fallback_routing.get("group_id", "")
        route_bot_id = chat_routing.get("bot_id") or fallback_routing.get("bot_id", "")
        enterprise_create = action == "create" and is_enterprise()
        tenant_group_id = route_group_id if enterprise_create else str(params.get("group_id") or "")
        tenant_bot_id = route_bot_id if enterprise_create else str(params.get("bot_id") or "")
        logger.info(
            "[MessageHandler] cron push tenant: action=%s user=%s group=%s bot=%s",
            action,
            owner_user_id,
            tenant_group_id or "(empty)",
            tenant_bot_id or "(empty)",
        )

        async def _get_owned_job(job_id: str) -> dict[str, Any] | None:
            job = await cc.get_job(
                job_id,
                project_id=(
                    str(params.get("project_id") or "")
                    if "project_id" in params
                    else None
                ),
                user_id=owner_user_id,
                group_id=tenant_group_id,
                bot_id=tenant_bot_id,
            )
            if job is None:
                return None
            job_owner = (
                job.get("user_id", "")
                if isinstance(job, dict)
                else getattr(job, "user_id", "")
            )
            if owner_user_id and str(job_owner or "").strip() != owner_user_id:
                return None
            return job

        try:
            # Only the originating server-side route may identify a cron session.
            if channel_id == "__cron__" or (
                session_id and session_id.startswith(("__cron__", "cron_"))
            ):
                raise PermissionError("Cron commands are unavailable in cron execution sessions")
            if session_id:
                from agent_gateway.common.external_providers import provider
                from e2a.provider_domains import PROVIDER_DOMAIN_SESSION_METADATA

                route_metadata = None
                if route_group_id or route_bot_id:
                    route_metadata = self._cron_ack_route_metadata(
                        user_id=owner_user_id or None,
                        group_id=route_group_id,
                        bot_id=route_bot_id,
                    )
                session_metadata = await provider(
                    PROVIDER_DOMAIN_SESSION_METADATA
                ).get_session_metadata_async(
                    session_id, enable_writeback=False, user_id=owner_user_id or None,
                    metadata=route_metadata,
                )
                if session_metadata.get("cron_id"):
                    raise PermissionError("Cron commands are unavailable in cron execution sessions")
            if action == "list":
                # 无 user 时传空串，只列空身份任务，不传 None（None 会跳过用户维，
                # 把本机其他用户的任务也列出来）。有 user 时按属主筛。
                # 企业版额外带 project/group/bot；控制器若忽略筛选，下面再兜一层归属。
                data = await cc.list_jobs(
                    project_id=(
                        str(params.get("project_id") or "")
                        if "project_id" in params
                        else None
                    ),
                    user_id=owner_user_id,
                    group_id=tenant_group_id,
                    bot_id=tenant_bot_id,
                )
                if owner_user_id:
                    data = [
                        job
                        for job in data
                        if str(job.get("user_id") or "").strip() == owner_user_id
                    ]
            elif action == "get":
                job_id = str(params.get("job_id") or "")
                if params.get("authoritative") is True:
                    if not isinstance(params.get("job_id"), str) or not job_id.strip():
                        raise ValueError("authoritative cron query requires a nonempty job_id")
                    # 权威查询要区分「没有这条」和「不是这个用户的」。
                    # 控制器的 get_job 对不上身份就返回空，所以这里直接问存储器。
                    store = getattr(cc, "store", None)
                    raw_job = await store.get_job(job_id.strip()) if store is not None else None
                    data = raw_job.to_dict() if hasattr(raw_job, "to_dict") else raw_job
                    if data is not None:
                        if (
                            not isinstance(data, dict)
                            or data.get("id") != job_id.strip()
                            or not isinstance(data.get("user_id", ""), str)
                        ):
                            raise ValueError("invalid authoritative cron job")
                        job_owner = data.get("user_id", "")
                        if str(job_owner or "").strip() != owner_user_id:
                            data = {"status": "forbidden", "code": "FORBIDDEN"}
                        else:
                            data = {"status": "found", "job": data}
                    else:
                        data = {"status": "missing"}
                else:
                    data = await _get_owned_job(job_id)
                    if data is None:
                        raise KeyError("job not found")
            elif action == "create":
                params = dict(params)
                params.pop("_auth_session", None)
                if auth_session:
                    params["_auth_session"] = auth_session
                params = merge_routing_into_params(params, identity_meta, override=True)
                if owner_user_id:
                    params["user_id"] = owner_user_id
                if enterprise_create:
                    if not (tenant_group_id and tenant_bot_id and owner_user_id):
                        raise PermissionError("enterprise cron requires group_id, bot_id and user_id")
                    params.update(group_id=tenant_group_id, bot_id=tenant_bot_id)
                else:
                    tenant_group_id = str(params.get("group_id") or "")
                    tenant_bot_id = str(params.get("bot_id") or "")
                # 从原始请求中获取 mode，覆盖 LLM 工具调用的默认值
                request_mode = self._stream_modes.get(request_id)
                if request_mode:
                    params["mode"] = request_mode
                # A3g：agent 工具链路的 project 已由目标 AgentServer 在其目录
                # 完成解析（CronTools 校验），controller 跳过本地反查——不再
                # 区分 AgentOS/legacy，gateway 本地 project_store 反查已删除。
                params["_agentos_project_binding_verified"] = True
                data = await cc.create_job(params)
            elif action == "update":
                job_id = str(params.get("job_id") or "")
                if await _get_owned_job(job_id) is None:
                    raise KeyError("job not found")
                patch = dict(params.get("patch") or {})
                patch.pop("_auth_session", None)
                if auth_session:
                    patch["_auth_session"] = auth_session
                patch["_agentos_project_binding_verified"] = True
                data = await cc.update_job(
                    job_id,
                    patch,
                    user_id=owner_user_id,
                    group_id=tenant_group_id,
                    bot_id=tenant_bot_id,
                )
            elif action == "delete":
                job_id = str(params.get("job_id") or "")
                if await _get_owned_job(job_id) is None:
                    raise KeyError("job not found")
                data = {
                    "deleted": await cc.delete_job(
                        job_id,
                        user_id=owner_user_id,
                        group_id=tenant_group_id,
                        bot_id=tenant_bot_id,
                    )
                }
            elif action == "toggle":
                job_id = str(params.get("job_id") or "")
                if await _get_owned_job(job_id) is None:
                    raise KeyError("job not found")
                data = await cc.toggle_job(
                    job_id,
                    bool(params.get("enabled")),
                    user_id=owner_user_id,
                    group_id=tenant_group_id,
                    bot_id=tenant_bot_id,
                )
            elif action == "preview":
                job_id = str(params.get("job_id") or "")
                if await _get_owned_job(job_id) is None:
                    raise KeyError("job not found")
                data = await cc.preview_job(
                    job_id,
                    int(params.get("count", 5)),
                    user_id=owner_user_id,
                    group_id=tenant_group_id,
                    bot_id=tenant_bot_id,
                )
            elif action == "run_now":
                job_id = str(params.get("job_id") or "")
                if await _get_owned_job(job_id) is None:
                    raise KeyError("job not found")
                data = {
                    "run_id": await cc.run_now(
                        job_id,
                        user_id=owner_user_id,
                        group_id=tenant_group_id,
                        bot_id=tenant_bot_id,
                    )
                }
                # P2：把 Gateway 生成的 run_id 经 E2A 回传目标 AgentServer，让
                # CronTools.run_now 能拿到非空 run_id（异步确认；失败不影响下方
                # 面向 web 的 chat.tool_result 推送，AgentServer 侧等待方超时降级）。
                await self._push_cron_run_now_ack(
                    request_id=request_id,
                    job_id=str(params.get("job_id") or ""),
                    run_id=str(data.get("run_id") or ""),
                    user_id=owner_user_id or None,
                    session_id=session_id,
                    group_id=tenant_group_id or None,
                    bot_id=tenant_bot_id or None,
                )
            else:
                data = {"error": f"unknown cron action: {action}"}
        except Exception as exc:  # noqa: BLE001
            data = {"error": str(exc)}

        if command_id:
            await self._push_cron_command_ack(
                command_id=command_id,
                data=data,
                user_id=owner_user_id or None,
                session_id=session_id,
                group_id=tenant_group_id or None,
                bot_id=tenant_bot_id or None,
            )

        if not channel_id:
            return

        from e2a.message import EventType, Message
        out = Message(
            id=request_id,
            type="event",
            channel_id=channel_id,
            session_id=session_id,
            params={},
            timestamp=time.time(),
            ok=True,
            payload={
                "event_type": "chat.tool_result",
                "tool_name": "cron",
                "result": data,
            },
            event_type=EventType.CHAT_TOOL_RESULT,
            metadata=metadata,
            enable_streaming=False,  # 工具结果不开启流式，避免被发送到群聊
        )
        await self.publish_robot_messages(out)

    @staticmethod
    def _cron_ack_route_metadata(
        *,
        user_id: str | None = None,
        group_id: str | None = None,
        bot_id: str | None = None,
    ) -> dict[str, Any] | None:
        """ACK 必须带对话租户，否则企业版 identity_from_envelope 会 FORBIDDEN。

        develop 已补 session_id（粘 Pod）；企业版还要求真实 group/bot，
        不能退回 ``default``。个人版缺省时仍可由 Runtime 填 default。
        """
        from agent_gateway.common.request_identity import apply_routing_metadata

        uid = str(user_id or "").strip()
        gid = str(group_id or "").strip()
        bid = str(bot_id or "").strip()
        if not (uid or gid or bid):
            return None
        routing: dict[str, str] = {}
        if uid:
            routing["user_id"] = uid
        if gid:
            routing["group_id"] = gid
        if bid:
            routing["bot_id"] = bid
        return apply_routing_metadata({}, routing)

    async def _push_cron_command_ack(
        self,
        *,
        command_id: str,
        data: Any,
        user_id: str | None = None,
        session_id: str | None = None,
        group_id: str | None = None,
        bot_id: str | None = None,
    ) -> None:
        """Return a Gateway cron command result to the waiting Agent tool."""
        try:
            from e2a.gateway_normalize import e2a_from_agent_fields
            from e2a.message import ReqMethod

            env = e2a_from_agent_fields(
                request_id=f"cron-command-ack-{command_id}", channel_id="",
                req_method=ReqMethod.CRON_COMMAND_ACK,
                params={"command_id": command_id, "data": data},
                is_stream=False, timestamp=time.time(), user_id=user_id,
                session_id=session_id,
                metadata=self._cron_ack_route_metadata(
                    user_id=user_id, group_id=group_id, bot_id=bot_id,
                ),
            )
            await send_agent_request_with_timeout(
                self.agent_client, env, label="cron.command.ack"
            )
        except Exception:
            logger.warning("[Cron] command ack delivery failed: command_id=%s", command_id, exc_info=True)

    async def _push_cron_run_now_ack(
        self,
        *,
        request_id: str,
        job_id: str,
        run_id: str,
        user_id: str | None = None,
        session_id: str | None = None,
        group_id: str | None = None,
        bot_id: str | None = None,
    ) -> None:
        """把 Gateway 生成的 run_id 经 E2A 回传目标 AgentServer（P2）。

        AgentServer 侧 ``CronTools.run_now`` 按 request_id 等待该确认；回传失败
        时 AgentServer 侧等待方超时降级，不影响本方法调用方（web 推送）。
        """
        if not request_id:
            return
        try:
            from e2a.gateway_normalize import e2a_from_agent_fields
            from e2a.message import ReqMethod

            env = e2a_from_agent_fields(
                request_id=f"cron-run-ack-{request_id}",
                channel_id="",
                req_method=ReqMethod.CRON_RUN_NOW_ACK,
                params={
                    "ack_request_id": request_id,
                    "job_id": job_id,
                    "run_id": run_id,
                },
                is_stream=False,
                timestamp=time.time(),
                user_id=user_id,
                session_id=session_id,
                metadata=self._cron_ack_route_metadata(
                    user_id=user_id, group_id=group_id, bot_id=bot_id,
                ),
            )
            await send_agent_request_with_timeout(
                self.agent_client,
                env,
                label="cron.run_now.ack",
            )
        except Exception as exc:  # noqa: BLE001 - ack failure degrades to timeout
            logger.warning(
                "[Cron] run_now ack push failed: request_id=%s error=%s", request_id, exc
            )

    @staticmethod
    def _chunk_to_message(
        chunk: AgentResponseChunk,
        session_id: str | None,
        *,
        metadata: dict[str, Any] | None = None,
        app_id: str | None = None,
    ) -> Message:
        """将 AgentResponseChunk 转换为 Message（用于流式处理）。
        metadata 传入 request 的 metadata，供 Feishu/Xiaoyi 等通道回发时使用平台身份。
        """
        from e2a.message import EventType, Message

        # 从 metadata 中提取 group_digital_avatar 和 enable_memory 字段
        # 这些字段在 message_to_e2a 中被放入 metadata，需要在这里提取出来
        group_digital_avatar = bool(metadata.get("group_digital_avatar", False)) if metadata else False
        enable_memory = bool(metadata.get("enable_memory", True)) if metadata else True

        # ── V2: 合并 chunk.metadata（含 fan_out_targets）+ chunk.agent_ref ──
        chunk_md = getattr(chunk, "metadata", None) or {}
        merged_metadata: dict[str, Any] | None = None
        if metadata or chunk_md:
            merged_metadata = {**(metadata or {}), **chunk_md}

        chunk_agent_ref = getattr(chunk, "agent_ref", None)

        # 从 payload 中提取 event_type（如果存在）
        event_type = None
        payload = chunk.payload
        if chunk.payload and isinstance(chunk.payload, dict):
            payload = apply_a2ui_text_fallback_to_gateway_payload(
                dict(chunk.payload),
                channel_id=chunk.channel_id,
            )
            payload = normalize_legacy_health_check_relay_payload(payload)
            event_type_str = MessageHandler._normalize_agent_error_event(
                payload,
                legacy_failed=bool(getattr(chunk, "is_complete", False)),
            )
            if isinstance(event_type_str, str):
                try:
                    event_type = EventType(event_type_str)
                except ValueError:
                    logger.debug("未知的 event_type: %s", event_type_str)

        return Message(
            id=chunk.request_id,
            type="event",
            channel_id=chunk.channel_id,
            session_id=session_id,
            params={},
            timestamp=time.time(),
            ok=event_type != EventType.CHAT_ERROR,
            payload=payload,
            event_type=event_type,
            metadata=merged_metadata,
            app_id=app_id,
            agent_ref=chunk_agent_ref,
            group_digital_avatar=group_digital_avatar,
            enable_memory=enable_memory,
        )

    @staticmethod
    def _enterprise_parked_read_timeout(exc: BaseException, forwarded_processing_false: bool) -> bool:
        """企业版结束灯已转发后，队长流空挂导致的读超时。

        个人版不走这条路径，超时仍按原来的流错误发布。
        """
        if not forwarded_processing_false:
            return False
        from agent_gateway.enterprise.edition import is_enterprise

        if not is_enterprise():
            return False
        try:
            import httpx
        except ImportError:
            return False
        return isinstance(exc, httpx.ReadTimeout)

    @staticmethod
    def _is_terminal_stream_chunk(chunk: AgentResponseChunk) -> bool:
        """识别仅用于结束流的哨兵 chunk，避免被当作业务事件继续下发。"""
        if not bool(getattr(chunk, "is_complete", False)):
            return False
        payload = getattr(chunk, "payload", None)
        if not payload:
            return True
        if not isinstance(payload, dict):
            return False
        if payload.get("event_type"):
            return False
        if payload.get("content") not in (None, ""):
            return False
        if payload.get("error") not in (None, ""):
            return False
        # Runtime attaches execution identity to the transport completion marker.
        # Other fields may carry business data and must still reach the channel.
        return payload.get("is_complete") is True and set(payload.keys()) <= {
            "is_complete", "execution_id",
        }

    async def publish_stream_chunk(
        self,
        chunk: AgentResponseChunk,
        *,
        session_id: str | None,
        request_metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Publish one AgentServer stream chunk (evolution + robot_messages).

        Returns False when the chunk should not be forwarded to robot_messages
        (terminal sentinel or filtered control message like keepalive).
        """
        if self._is_terminal_stream_chunk(chunk):
            return False
        # getattr：部分 UT 用 object.__new__ 构造，可能未跑 __init__。
        stream_meta = getattr(self, "_stream_metadata", None) or {}
        request_metadata = {
            **(stream_meta.get(chunk.request_id) or {}),
            **(request_metadata or {}),
        }
        # 跳过 keepalive chunk — 仅用于 WebSocket 保活，不投递到 IM 通道
        payload = getattr(chunk, "payload", None)
        if isinstance(payload, dict) and payload.get("event_type") == "keepalive":
            return False
        if isinstance(payload, dict) and (request_metadata or {}).get(CRON_SESSION_STREAM_KEY):
            payload = {"request_id": chunk.request_id, **payload, CRON_SESSION_STREAM_KEY: True}
            chunk.payload = payload
            if (
                payload.get("event_type") == "chat.processing_status"
                and payload.get("is_processing") is False
                and self._session_has_streams_blocking_processing_false(session_id, exclude_rid=chunk.request_id)
            ):
                return False
        if not await self._handle_evolution_chunk(chunk, session_id, request_metadata):
            return False
        out = self._chunk_to_message(
            chunk,
            session_id=session_id,
            metadata=request_metadata,
            app_id=self._stream_app_ids.get(chunk.request_id, ""),
        )
        if await self.publish_robot_messages(out) is False:
            return False
        if (
            isinstance(payload, dict)
            and payload.get("event_type") == "chat.processing_status"
            and payload.get("is_processing") is False
        ):
            self._stream_processing_finished.add(chunk.request_id)
        self._maybe_release_team_busy_affinity(session_id, payload)
        return True

    def _note_push_processing_terminal(self, request_id: str, payload: Any) -> None:
        """Record a terminal that the server_push path already published for a stream.

        ``_process_stream_impl`` decides whether to synthesise a last
        ``is_processing=false`` from a local flag that only covers chunks read
        by its own ``async for`` loop. Terminals delivered over server_push
        never pass through that loop, so without this the finally block adds a
        second identical terminal after the round is already complete - one
        extra "已完成" bubble per conversation for append-only channels.

        Only frames that belong to a stream this handler is tracking are
        recorded: Supervisor recovery frames carry the execution id in
        ``request_id``, and treating that as a stream id would suppress the
        real stream's own terminal.
        """
        if not isinstance(payload, dict):
            return
        rid = str(request_id or "")
        if not rid or rid not in self._stream_tasks:
            return
        if payload.get("event_type") != "chat.processing_status":
            return
        if payload.get("is_processing") is not False:
            return
        # 与 _maybe_release_team_busy_affinity / owner_round_terminal 同口径：
        # 只有权威终态（is_complete=True 且不是等待用户输入的暂停帧）才算本流
        # 已下发终态；裸 false / 暂停帧登记进来会吞掉 finally 本该补发的收尾 false。
        if payload.get("is_complete") is not True or payload.get("awaiting_user_input") is True:
            return
        self._push_terminal_streams.add(rid)

    def _maybe_release_team_busy_affinity(
        self,
        session_id: str | None,
        payload: Any,
    ) -> None:
        """Stop enterprise-team Runtime busy hold when a round truly ends.

        Only Runtime-routed clients implement the hold (personal WS → no-op).
        Release mirrors ``owner_round_terminal`` in ``_process_stream_impl``:
        ``team.completed``, ``chat.error``, or ``is_processing=False`` with
        ``is_complete=True``. Bare false / ``awaiting_user_input`` keep the hold.
        """
        if not session_id or not isinstance(payload, dict):
            return
        event_type = str(payload.get("event_type") or "")
        should_release = False
        if event_type == "team.completed":
            should_release = True
        elif event_type == "chat.error":
            should_release = True
        elif event_type == "chat.processing_status" and payload.get("is_processing") is False:
            # Pause for user input: AS still owns the team stream.
            if payload.get("awaiting_user_input") is True:
                return
            # Bare false can be a mid-round member/short-stream finish — same
            # contract as owner_round_terminal (needs is_complete=True).
            if payload.get("is_complete") is not True:
                return
            should_release = True
        if not should_release:
            return
        release = getattr(self.agent_client, "release_busy_session_affinity", None)
        if not callable(release):
            return
        self.spawn_background_task(
            release(str(session_id)),
            name="team-busy-affinity-release",
        )

    async def _publish_stream_error(
        self,
        env: "E2AEnvelope",
        session_id: str | None,
        request_metadata: dict[str, Any] | None,
        error: Exception,
    ) -> None:
        """Finish a failed stream with a visible error, preserving its routing."""
        from e2a.message import EventType, Message

        request_id = env.request_id or ""
        code = getattr(error, "code", None)
        if not isinstance(code, str) or not code:
            code = "AGENT_SERVER_ERROR"
            if isinstance(error, TimeoutError):
                code = "AGENT_SERVER_TIMEOUT"
            elif "AgentServer WebSocket connection closed" in str(error):
                code = "AGENT_SERVER_CONNECTION_CLOSED"
        out = Message(
            id=request_id,
            type="event",
            channel_id=env.channel or "",
            session_id=session_id,
            params={},
            timestamp=time.time(),
            ok=False,
            payload={
                "event_type": EventType.CHAT_ERROR.value,
                "request_id": request_id,
                **self._expert_stream_route(env.params),
                "error": str(error) or type(error).__name__,
                "code": code,
                "is_complete": True,
            },
            event_type=EventType.CHAT_ERROR,
            metadata=request_metadata,
            app_id=self._stream_app_ids.get(request_id, ""),
        )
        await self.publish_robot_messages(out)

    @staticmethod
    def _non_stream_rpc_may_run_parallel(env: "E2AEnvelope") -> bool:
        """可与其它非流式 RPC 并发，不阻塞 _forward_loop。

        网关队列否则串行 await Agent，慢请求（如 SkillNet 搜索）会堵住后续的 skills.list 刷新。
        普通非流式聊天由独立的 Session 顺序队列管理。
        """
        from e2a.message import ReqMethod

        m = getattr(env.method, "value", env.method)
        if not m:
            return False
        return m not in (
            ReqMethod.CHAT_SEND.value,
            ReqMethod.CHAT_RESUME.value,
            ReqMethod.CHAT_CANCEL.value,
            ReqMethod.CHAT_ANSWER.value,
        )

    @staticmethod
    def _should_trigger_before_chat_request_hook(msg: "Message") -> bool:
        from e2a.message import ReqMethod

        return msg.req_method in (
            ReqMethod.CHAT_SEND,
            ReqMethod.CHAT_RESUME,
            ReqMethod.CHAT_ANSWER,
        )

    @staticmethod
    def _uses_agent_session_status(channel: str, metadata: dict[str, Any] | None) -> bool:
        # Both WebSocket and HTTP ingress record the original method. Internal
        # producers (cron, approval replies, etc.) can also use the Web channel.
        return channel == "web" and isinstance(metadata, dict) and metadata.get("method") == "chat.send"

    @staticmethod
    def _should_emit_processing_status_for_stream(msg: "Message") -> bool:
        from e2a.message import ReqMethod
        from agent_gateway.runtime.session_input import SessionInputMode

        if msg.req_method != ReqMethod.CHAT_SEND:
            return False
        # An attach-only stream is a pure observation subscription: it must
        # neither raise the Session's processing state on start nor block the
        # authoritative is_processing=False of the streams that actually own
        # the turn (a blocked terminal leaves the busy map stuck on True).
        params = msg.params if isinstance(msg.params, dict) else {}
        if params.get(TEAM_ATTACH_ONLY_PARAM) is True:
            return False
        # STEER 是注入已有 execution 的短回执流：正文仍走父流。若对本请求发
        # processing_status=true，HTTP SSE 上父流仍在时又常被挡住补 false，
        # 前端会卡在「执行中」；强行补 false 又会误清父轮（WS/正常场景回归）。
        # 因此 STEER 不抬 session busy，交给父流的 true/false 管理。
        if resolve_session_input_mode(params) is SessionInputMode.STEER:
            return False
        return True

    def _stream_owns_session_work(self, rid: str) -> bool:
        from e2a.message import ReqMethod

        return not self._stream_team_ids.get(rid) and (
            self._stream_emits_processing_status.get(rid, True)
            or self._stream_methods.get(rid) == ReqMethod.COMMAND_GOAL.value
        )

    def _session_has_streams_blocking_processing_false(
        self, session_id: str | None, *, exclude_rid: str | None = None
    ) -> bool:
        """同 session 是否还有应挡住 ``is_processing=false`` 补发的流.

        - ``chat.send``（emit=True）：正常对话仍在跑
        - ``command.goal``（emit=False 长流）：权限同意短流结束时不得误清前端，
          否则会出现「前端已结束、后端 Goal 还在跑、后续 delta 收不到」

        ``history.get`` 等短只读流不计入，否则 chat 结束时若并发拉历史，会永远
        等不到 false（这些流自身 emit=False，退出时也不会补发）。
        """
        if any(
            msg.session_id == session_id and not self._expert_stream_route(msg.params)
            for msg in self._non_stream_chat_messages.values()
        ):
            return True
        return any(
            sid == session_id and rid != exclude_rid and self._stream_owns_session_work(rid)
            for rid, sid in self._stream_sessions.items()
        )

    @staticmethod
    def _expert_stream_route(params: dict[str, Any] | None) -> dict[str, str]:
        """Derive expert routing from the request, independent of UI selection."""
        params = params if isinstance(params, dict) else {}
        team_id = str(params.get("target_team_id") or "").strip()
        if not team_id or not ChannelMode.is_team_mode(params.get("mode")):
            return {}
        return {"team_id": team_id, "team_name": team_id, "source": "org_expert_direct"}

    async def _is_targeted_expert_cancel(self, msg: "Message") -> bool:
        route = self._expert_stream_route(msg.params)
        if not route or not msg.session_id:
            return False
        from agent_gateway.routing.session_metadata_remote import (
            SessionMetadataRemoteUnavailable,
        )

        try:
            from agent_gateway.common.external_providers import provider
            from e2a.provider_domains import (
                PROVIDER_DOMAIN_SESSION_METADATA,
            )

            metadata = await provider(
                PROVIDER_DOMAIN_SESSION_METADATA
            ).get_session_metadata_async(
                msg.session_id, enable_writeback=False, user_id=msg.user_id,
            )
            owner_id = str((metadata or {}).get("team_name") or "").strip()
        except SessionMetadataRemoteUnavailable:
            # 传输失败≠读为空：owner 未知时宁可照常走定向取消分支（成员
            # 校验由 AgentServer 权威执行，最坏是被拒），绝不放大成会话级
            # 取消——该分支上方的约束是"Never enter the session-wide path"。
            logger.warning(
                "[MessageHandler] expert cancel owner lookup unavailable; "
                "forwarding as targeted cancel: session=%s",
                msg.session_id,
            )
            return True
        except Exception:
            logger.warning(
                "[MessageHandler] expert cancel owner lookup failed: session=%s",
                msg.session_id,
                exc_info=True,
            )
            return False
        # **owner 未知时保守判为「定向」**：这条分支的替代路径是会话级中断，会把 owner
        # 团队正在跑的 turn 一起取消（AgentServer 侧 `_is_targeted_expert_cancel_request`
        # 与本处同向；只有给 chat.send 路由用的 `_is_targeted_expert_request` 兜底方向相反，
        # 那是另一套语义）。
        # 交给 AgentServer 裁决更安全：它会因 owner 未知明确返回 success=false 并给出原因，
        # 而不会取消别人的 turn。查表抛异常时不走这条（元数据服务不可用 ≠ owner 未知，
        # 那时连 target 是否合法都无从判断，维持原有的会话级行为）。
        return not owner_id or route["team_id"] != owner_id

    async def _trigger_before_chat_request_hook(self, msg: "Message") -> None:
        if not self._should_trigger_before_chat_request_hook(msg):
            return

        params = msg.params if isinstance(msg.params, dict) else {}
        if not isinstance(msg.params, dict):
            msg.params = params

        ctx = GatewayChatHookContext(
            request_id=msg.id,
            channel_id=msg.channel_id,
            session_id=msg.session_id,
            req_method=(
                getattr(msg.req_method, "value", msg.req_method)
                if msg.req_method is not None else None
            ),
            params=params,
        )
        from agent_gateway.extensions.registry import ExtensionRegistry

        await ExtensionRegistry.get_instance().trigger(GatewayHookEvents.BEFORE_CHAT_REQUEST, ctx)

    @staticmethod
    def _snapshot_hook_watch_params(msg: "Message") -> dict[str, Any]:
        """钩子触发前拍下用户可见参数快照，用于事后 diff。"""
        params = msg.params if isinstance(msg.params, dict) else {}
        return {k: params.get(k) for k in _BEFORE_CHAT_HOOK_WATCH_PARAM_KEYS}

    async def _publish_hook_params_update_if_changed(
        self,
        msg: "Message",
        pre_params: dict[str, Any],
    ) -> None:
        """before_chat_request 钩子改写 params 后，将变更实时回推前端。

        Agent 侧收到的本就是改写后的值，且会随请求落入会话元数据/历史；
        但 Gateway 此前没有任何实时通知，前端要手动刷新才能看到改写结果
        （issue #2792）。这里检测 query/model_name 是否被钩子改写，改了就
        发一条 chat.message_updated 事件，前端按 request_id 原地更新。
        """
        from e2a.message import EventType, Message

        params = msg.params if isinstance(msg.params, dict) else {}
        changed = {
            k: params.get(k)
            for k in _BEFORE_CHAT_HOOK_WATCH_PARAM_KEYS
            if params.get(k) != pre_params.get(k)
        }
        if not changed:
            return

        update_msg = Message(
            id=msg.id,
            type="event",
            channel_id=msg.channel_id,
            app_id=msg.app_id or "",
            session_id=msg.session_id,
            params={},
            timestamp=time.time(),
            ok=True,
            payload={
                "event_type": "chat.message_updated",
                "request_id": msg.id,
                "session_id": msg.session_id,
                "updates": changed,
            },
            event_type=EventType.CHAT_MESSAGE_UPDATED,
            metadata=msg.metadata,
        )
        operation = get_message_trace(msg)
        if operation is not None:
            attach_message_trace(update_msg, operation)
        await self.publish_robot_messages(update_msg)
        logger.info(
            "[MessageHandler] before_chat hook modified params, update pushed: "
            "request_id=%s session_id=%s keys=%s",
            msg.id,
            msg.session_id,
            sorted(changed),
        )

    @staticmethod
    def _is_evolution_approval_payload(payload: Any) -> bool:
        return is_evolution_approval_payload(payload)

    def _is_current_pending_evolution_approval(
        self,
        session_id: str | None,
        request_id: Any,
    ) -> bool:
        return self._evolution_approval.is_current_pending(session_id, request_id)

    def _is_interrupt_evolution_approval_chat_send(
        self,
        msg: "Message",
        *,
        method: Any | None = None,
    ) -> bool:
        effective_method = getattr(method, "value", method)
        if effective_method is None:
            if not self._is_chat_send_message(msg):
                return False
        elif effective_method != "chat.send":
            return False
        if not isinstance(msg.params, dict):
            return False
        return self._is_interrupt_evolution_approval_answer_payload(msg.params)

    @staticmethod
    def _is_interrupt_evolution_approval_answer_payload(payload: Any) -> bool:
        return is_interrupt_evolution_approval_answer_payload(payload)

    async def _dispatch_interrupt_evolution_approval_as_chat_send(
        self,
        msg: "Message",
    ) -> bool:
        from e2a.message import ReqMethod

        if self._is_current_pending_evolution_approval(
            msg.session_id,
            (msg.params or {}).get("request_id") if isinstance(msg.params, dict) else None,
        ):
            forwarded = replace(msg, req_method=ReqMethod.CHAT_SEND, is_stream=True)
            attach_message_trace(forwarded, get_message_trace(msg))
            self.publish_user_messages_nowait(forwarded)
            return True
        logger.info(
            "[MessageHandler] stale interrupt evolution approval answer ignored: "
            "session_id=%s request_id=%s",
            msg.session_id,
            (msg.params or {}).get("request_id") if isinstance(msg.params, dict) else None,
        )
        return False

    @staticmethod
    def _ensure_regular_evolution_approval_metadata(payload: dict[str, Any]) -> dict[str, Any]:
        return ensure_regular_evolution_approval_metadata(payload)

    async def _complete_evolution_approval_if_current(
        self,
        msg: "Message",
        answered_request_id: str | None,
    ) -> None:
        finish_result = self._evolution_approval.finish_if_current(
            msg.session_id,
            answered_request_id,
        )
        if finish_result is None:
            return

        promoted_approval = finish_result.promoted_approval
        if promoted_approval is not None:
            promoted_chunk = SimpleNamespace(
                request_id=promoted_approval.chunk_request_id,
                channel_id=promoted_approval.channel_id,
                payload=promoted_approval.payload,
            )
            out = self._chunk_to_message(
                promoted_chunk,
                session_id=msg.session_id,
                metadata=promoted_approval.metadata,
                app_id=msg.app_id or "",
            )
            await self.publish_robot_messages(out)
            logger.info(
                "[MessageHandler] evolution approval answered (resolved), "
                "deferred approval published: request_id=%s session_id=%s",
                promoted_approval.request_id,
                msg.session_id,
            )
            await self._send_processing_status(
                msg.id,
                msg.session_id,
                msg.channel_id,
                is_processing=False,
                app_id=msg.app_id or "",
                metadata=msg.metadata if isinstance(msg.metadata, dict) else None,
            )
            return

        queued_payload = finish_result.queued_supplement
        queued_input = str((queued_payload or {}).get("new_input") or "").strip()
        queued_attachments = (queued_payload or {}).get("attachments")
        if queued_input:
            queued_msg = self._build_queued_chat_send_message(
                msg,
                queued_input,
                queued_attachments if isinstance(queued_attachments, list) else None,
                self._get_session_last_user_query(msg.session_id),
            )
            self._enqueue_supplement_continuation(queued_msg, msg)
            logger.info(
                "[MessageHandler] evolution approval answered (resolved), "
                "queued supplement dispatched: id=%s session_id=%s",
                queued_msg.id,
                msg.session_id,
            )
        else:
            logger.info(
                "[MessageHandler] evolution approval answered (resolved), "
                "no queued supplement: request_id=%s session_id=%s",
                answered_request_id,
                msg.session_id,
            )
        await self._send_processing_status(
            msg.id,
            msg.session_id,
            msg.channel_id,
            is_processing=False,
            app_id=msg.app_id or "",
            metadata=msg.metadata if isinstance(msg.metadata, dict) else None,
        )

    @staticmethod
    def _approval_response_resolved(resp: Any) -> bool:
        return (
            resp is not None
            and hasattr(resp, "payload")
            and isinstance(resp.payload, dict)
            and resp.payload.get("resolved", False) is True
        )

    async def _handle_evolution_chunk(
        self,
        chunk,
        session_id: str | None,
        request_metadata: dict[str, Any] | None = None,
    ) -> bool:
        """处理 chunk 中的演进状态和审批事件，更新 Gateway 状态机。

        在 process_stream 和 _handle_agent_server_push 两条路径中复用。
        返回 False 表示该 chunk 已被延后处理，不应继续发布给前端。
        """
        decision = self._evolution_approval.handle_chunk(
            chunk,
            session_id,
            request_metadata,
        )
        return decision.should_publish_chunk

    def _clear_session_evolution_states(self, session_id: str | None) -> None:
        self._evolution_approval.clear_session(session_id)

    def _enqueue_supplement_continuation(self, msg: "Message", source: "Message") -> None:
        """Retain the originating operation until the continuation exits."""
        operation = get_message_trace(source) or current_request_trace()
        if operation is not None:
            operation = operation.parent_operation or operation
            retain_request_continuation(msg, operation)
        try:
            self.publish_user_messages_nowait(msg)
        except BaseException:
            release_request_continuation(msg, reason="queue_failed")
            raise

    @staticmethod
    def _build_supplement_continuation_query(
        new_input: str,
        original_request: str = "",
    ) -> str:
        trimmed = str(new_input or "").strip()
        original = str(original_request or "").strip()
        original_section = (
            f"\n\n原始任务请求如下，请以它作为继续执行 todo 时的上下文，尤其要保留其中的文件路径、目录、约束和目标：\n{original[:8000]}"
            if original
            else ""
        )
        return (
            "用户在当前任务执行中追加了补充/调整请求：\n"
            f"{trimmed}\n\n"
            "请先处理这个补充/调整请求，然后检查并继续执行当前会话 todo 列表中仍未完成的 "
            "in_progress 或 pending 任务。不要因为补充请求本身处理完成就询问用户下一步；"
            "只有在确认 todo 列表没有未完成任务时，才可以总结或询问后续方向。\n\n"
            "注意：追加补充请求会中断上一轮流式输出，用户界面上上一轮正在输出的任务结果可能只展示了一部分。"
            "如果补充请求发生时某个 todo 正在输出结果，或者 todo 状态已经前进但该任务结果可能没有完整展示，"
            "继续执行时请先补全或简要重述这个被中断任务的完整结果，再推进后续 todo；"
            "不要仅因为 todo 状态已经变为 completed 就跳过用户尚未完整看到的任务结果。"
            f"{original_section}"
        )

    @staticmethod
    def _build_queued_chat_send_message(
        msg: "Message",
        new_input: str,
        attachments: list[dict[str, Any]] | None = None,
        original_request: str = "",
    ) -> "Message":
        from e2a.message import Message, ReqMethod

        new_req_id = f"req_{int(time.time() * 1000):x}_{msg.id}"
        params: dict[str, Any] = {
            "query": MessageHandler._build_supplement_continuation_query(
                new_input,
                original_request,
            ),
            "supplement_input": new_input,
            "original_request": original_request,
            "session_id": msg.session_id,
            "is_supplement": True,
        }
        if attachments:
            params["attachments"] = attachments
        return Message(
            id=new_req_id,
            type="req",
            channel_id=msg.channel_id,
            session_id=msg.session_id,
            params=params,
            timestamp=time.time(),
            ok=True,
            req_method=ReqMethod.CHAT_SEND,
            is_stream=True,
            user_id=getattr(msg, "user_id", None),
        )

    async def _effective_session_model(
        self, session_id: str, params: dict[str, Any], user_id: str | None = None,
        *, route_metadata: dict[str, Any] | None = None,
    ) -> str | None:
        """返回会话生效模型名；``None`` 表示读取失败（未知），空串表示明确无模型。

        登录提示判定消费 ``None`` 跳过结论——传输失败时把"未知"当"无模型"
        会产生假登录提示（"" != owner.model_name 恒成立）。
        """
        if isinstance(params.get("model_selection"), dict):
            return ""
        explicit = str(params.get("model_name") or "").strip()
        if explicit:
            return explicit
        from agent_gateway.routing.session_metadata_remote import (
            SessionMetadataRemoteUnavailable,
        )

        try:
            from agent_gateway.common.external_providers import provider
            from agent_gateway.common.model_selection_store import (
                get_session_model_selection,
            )
            from e2a.provider_domains import (
                PROVIDER_DOMAIN_SESSION_METADATA,
            )

            if get_session_model_selection(session_id) is not None:
                return ""
            metadata = await provider(
                PROVIDER_DOMAIN_SESSION_METADATA
            ).get_session_metadata_async(
                session_id, cache_bust=True, enable_writeback=False, user_id=user_id,
                **({"metadata": route_metadata} if route_metadata is not None else {}),
            )
        except SessionMetadataRemoteUnavailable:
            # 传输失败≠读为空：模型未知，调用方应跳过登录提示判定
            logger.warning(
                "[MessageHandler] 会话模型读取不可用，跳过登录提示判定 session=%s",
                session_id,
            )
            return None
        except Exception:  # noqa: BLE001 — 读不到就当没有
            logger.debug("[MessageHandler] 读取会话模型失败 session=%s", session_id, exc_info=True)
            return ""
        stored = metadata.get("model") if isinstance(metadata, dict) else None
        return stored.strip() if isinstance(stored, str) else ""

    async def _apply_session_login_owner(self, env: "E2AEnvelope") -> None:
        from e2a.constants import (
            E2A_LOGIN_REQUIRED_HINT_PARAM_KEY,
            E2A_MODEL_AUTH_PARAM_KEY,
        )

        params = getattr(env, "params", None)
        session_id = str(getattr(env, "session_id", None) or "").strip()
        if not isinstance(params, dict) or getattr(env, "method", None) != "chat.send":
            return
        params.pop(E2A_LOGIN_REQUIRED_HINT_PARAM_KEY, None)
        if not session_id:
            return
        auth = params.get(E2A_MODEL_AUTH_PARAM_KEY)
        if isinstance(auth, dict):
            # 凭据是 Gateway 按登录会话挂的：记下会话主人
            try:
                await self._session_login_bindings.remember(
                    session_id,
                    str(auth.get("credential_ref") or ""),
                    str(params.get("model_name") or ""),
                )
            except Exception:  # noqa: BLE001
                logger.warning("[MessageHandler] 记录会话主人失败 session=%s", session_id, exc_info=True)
            return
        if str(getattr(env, "channel", None) or "") == "web":
            return

        try:
            from agent_gateway.auth.login_credentials import bare_model_name

            owner = await self._session_login_bindings.lookup(session_id)
            effective_model = await self._effective_session_model(
                session_id, params, **_session_model_lookup_identity(env),
            )
            if effective_model is None:
                # 模型未知（传输失败）：不下登录结论，放行本条
                return
            if owner is None or (
                bare_model_name(effective_model) != owner.model_name
            ):
                params[E2A_LOGIN_REQUIRED_HINT_PARAM_KEY] = _LOGIN_HINT_NO_OWNER
                return
            value = await asyncio.wait_for(
                self._session_login_bindings.model_auth_for_binding(owner),
                timeout=_SESSION_OWNER_AUTH_WAIT_S,
            )
            auth = value.to_params() if value is not None else None
        except asyncio.TimeoutError:
            logger.warning("[MessageHandler] 取会话主人的登录凭据超时 session=%s", session_id)
            params[E2A_LOGIN_REQUIRED_HINT_PARAM_KEY] = _LOGIN_HINT_RETRY
            return
        except Exception:  # noqa: BLE001 — 凭据取不到照常转发，由 AgentServer 提示
            logger.warning("[MessageHandler] 取会话主人的登录凭据失败 session=%s", session_id, exc_info=True)
            params[E2A_LOGIN_REQUIRED_HINT_PARAM_KEY] = _LOGIN_HINT_RETRY
            return
        if auth is None:
            if _login_expired_log_allowed(session_id):
                logger.info("[MessageHandler] 会话主人未登录或登录已过期，免费模型不可用 session=%s", session_id)
            params[E2A_LOGIN_REQUIRED_HINT_PARAM_KEY] = _LOGIN_HINT_OWNER_LOGGED_OUT
            return
        params[E2A_MODEL_AUTH_PARAM_KEY] = auth
        params.setdefault("model_name", owner.model_name)

    async def _send_non_stream_agent_request(
        self,
        env: "E2AEnvelope",
    ) -> "AgentResponse":
        with trace_stage("preprocess.login_owner"):
            await self._apply_session_login_owner(env)
        with bind_agent_request_trace(env):
            return await send_agent_request_with_timeout(
                self.agent_client,
                env,
                label="MessageHandler",
            )

    def _notify_chat_completed(
        self,
        env: "E2AEnvelope",
        session_id: str | None,
        *,
        before_host_answer: bool = False,
    ) -> None:
        """Tell the completion hook a chat request reached its terminal row.

        Cancelled and failed requests end with a terminal history row as well,
        so they are completion boundaries for pool replenishment. A request that
        ended here before AgentServer answered may still be unwinding there; it
        is announced once more when AgentServer reports its terminal row durable.
        """
        method = getattr(env, "method", None)
        if getattr(method, "value", method) != "chat.send" or not session_id:
            return
        if before_host_answer:
            self._awaiting_host_completion[env.request_id or ""] = session_id
        self._call_chat_completed(session_id, env.request_id or "")

    def _call_chat_completed(self, session_id: str, request_id: str) -> None:
        if not self.on_chat_completed:
            return
        try:
            self.on_chat_completed(session_id, request_id)
        except Exception:
            logger.warning("Chat completion callback failed: session_id=%s", session_id, exc_info=True)

    def release_session_completion_waits(self, session_id: str) -> int:
        """Drop host-completion waits owned by a closed Session.

        ``_awaiting_host_completion`` deliberately outlives the local request:
        the AgentServer may still report its terminal row.  A Session that has
        been archived or deleted will never report one, so its waits must end
        with the Session instead of accumulating for the process lifetime.
        """
        owner = str(session_id or "")
        if not owner:
            return 0
        stale = [
            rid
            for rid, waiting_session in self._awaiting_host_completion.items()
            if waiting_session == owner
        ]
        for rid in stale:
            self._awaiting_host_completion.pop(rid, None)
        return len(stale)

    async def _process_non_stream_request(
        self, msg: "Message", env: "E2AEnvelope", *, complete_trace: bool = False,
    ) -> Any:
        """执行单次非流式 Agent 请求并将结果写入 robot_messages（供串行或后台任务复用）。"""
        with bind_message_trace(msg):
            outcome = "success"
            try:
                resp = await self._send_non_stream_agent_request(env)
                operation = get_message_trace(msg)
                if operation is not None and getattr(resp, "ok", True) is False:
                    operation.record_outcome("failed")
                out = self._response_to_message(
                    resp,
                    session_id=msg.session_id,
                    request_metadata=msg.metadata,
                    app_id=msg.app_id or "",
                    request_method=msg.req_method,
                    request_params=msg.params if isinstance(msg.params, dict) else None,
                )
                if operation is not None:
                    attach_message_trace(out, operation)
                await self.publish_robot_messages(out)
                logger.debug(
                    "[MessageHandler] Agent 响应已写入 robot_messages: request_id=%s channel_id=%s",
                    resp.request_id,
                    resp.channel_id,
                )
                if (
                    self._is_interrupt_evolution_approval_chat_send(msg, method=env.method)
                    and self._approval_response_resolved(resp)
                ):
                    answer_payload = msg.params if isinstance(msg.params, dict) else {}
                    answer_request_id = answer_payload.get("request_id")
                    await self._complete_evolution_approval_if_current(
                        msg,
                        str(answer_request_id or ""),
                    )
                self._notify_chat_completed(env, msg.session_id)
                return resp
            except asyncio.CancelledError:
                outcome = "cancelled"
                operation = get_message_trace(msg)
                if operation is not None:
                    operation.record_outcome(outcome)
                raise
            except Exception as e:
                outcome = "failed"
                operation = get_message_trace(msg)
                if operation is not None:
                    operation.record_outcome(outcome)
                logger.exception("AgentServer send_request failed for %s: %s", msg.id, e)
                err_msg = self._build_error_out_message(msg, e)
                if operation is not None:
                    attach_message_trace(err_msg, operation)
                await self.publish_robot_messages(err_msg)
                logger.info(
                    "[MessageHandler] 错误响应已写入 robot_messages: id=%s channel_id=%s",
                    msg.id,
                    msg.channel_id,
                )
                self._notify_chat_completed(env, msg.session_id, before_host_answer=True)
                return None
            finally:
                # A non-stream AgentServer call can still emit cron server_push
                # frames while it is awaited.  Release its owner mapping only after
                # the request completes.
                self._stream_user_ids.pop(env.request_id or "", None)
                operation = get_message_trace(msg)
                if operation is not None and complete_trace:
                    complete_request_trace(msg, outcome)

    # ---------- 入队 -> AgentServer -> 出队 转发循环 ----------

    async def _start_non_stream_chat_task(self, msg: "Message", env: "E2AEnvelope") -> None:
        """Keep ordinary unary turns FIFO while input/control bypass that lane."""
        rid = env.request_id or msg.id
        key = msg.session_id or msg.channel_id
        lock = self._non_stream_chat_locks.setdefault(key, asyncio.Lock())
        bypass = self._is_interaction_managed_chat_send(msg) or self._is_interrupt_resume_chat_send(msg)

        def cleanup(task: asyncio.Task) -> None:
            # Also runs when cancellation wins before the coroutine starts.
            self._non_stream_chat_tasks.pop(rid, None)
            self._non_stream_chat_messages.pop(rid, None)
            self._active_chat_tasks.pop(rid, None)
            self._stream_user_ids.pop(rid, None)
            if not any((item.session_id or item.channel_id) == key
                       for item in self._non_stream_chat_messages.values()):
                self._non_stream_chat_locks.pop(key, None)
            if self._running:
                self.spawn_background_task(
                    self._broadcast_task_global_running(),
                    name="task-global-running-status",
                )

        async def run() -> None:
            if bypass:
                await self._process_non_stream_request(msg, env, complete_trace=True)
            else:
                lock_started = time.monotonic()
                async with lock:
                    operation = get_message_trace(msg)
                    if operation is not None:
                        operation.event("queue.lock_acquired", {
                            "queue_wait_ms": round((time.monotonic() - lock_started) * 1000, 3),
                        })
                    await self._process_non_stream_request(msg, env, complete_trace=True)

        self._active_chat_tasks[rid] = (
            msg.params.get("mode", "plan") if isinstance(msg.params, dict) else "plan"
        )
        self._non_stream_chat_messages[rid] = msg
        if msg.session_id and not self._expert_stream_route(msg.params):
            self._pending_team_pauses.pop(msg.session_id, None)
            self._note_session_work_registered(msg.session_id)
        operation = get_message_trace(msg)
        if operation is not None:
            operation.accepted = True
        task = asyncio.create_task(run(), name=f"gw-chat-{rid[:24]}")
        if operation is not None:
            task.add_done_callback(lambda done: complete_request_trace(msg, "cancelled") if done.cancelled() else None)
        task.add_done_callback(lambda done: release_request_continuation(
            msg, reason="task_cancelled" if done.cancelled() else "",
        ))
        self._non_stream_chat_tasks[rid] = task
        task.add_done_callback(cleanup)
        await self._broadcast_task_global_running()

    async def _cancel_non_stream_chat_tasks(
        self, session_id: str | None, *, channel_id: str | None = None,
    ) -> None:
        tasks = []
        for rid, task in list(self._non_stream_chat_tasks.items()):
            msg = self._non_stream_chat_messages.get(rid)
            if msg is None or msg.session_id != session_id:
                continue
            if channel_id is not None and msg.channel_id != channel_id:
                continue
            tasks.append(task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _message_normalize_context(self, msg: "Message"):
        return self._message_business_context(msg, "message_normalize")

    @staticmethod
    def _chat_inbound_payload(params: dict) -> Any:
        if not isinstance(params, dict):
            return ""
        # 真值回退：空串等假值 query 不挡住 content；非空 A2UI dict 仍为真值。
        return params.get("query") or params.get("content") or ""

    @classmethod
    def _business_message_from_inbound(
        cls,
        *,
        payload: Any,
        parts: tuple[Any, ...] = (),
        metadata: dict | None = None,
    ) -> BusinessMessage:
        """Build a contract-safe BusinessMessage for chat normalize.

        Structured inbound (A2UI ``a2ui.client_event`` dict) cannot be stored in
        ``text`` (must be ``str``). Keep a short placeholder in ``text`` and stash
        the original object under ``_STRUCTURED_CHAT_QUERY_META``.
        """
        meta = dict(metadata or {})
        meta.pop(_STRUCTURED_CHAT_QUERY_META, None)
        if isinstance(payload, dict):
            kind = str(payload.get("type") or "").strip() or "structured"
            meta[_STRUCTURED_CHAT_QUERY_META] = payload
            return BusinessMessage(text=f"[{kind}]", parts=parts, metadata=meta)
        if isinstance(payload, str):
            return BusinessMessage(text=payload, parts=parts, metadata=meta)
        return BusinessMessage(text=str(payload or ""), parts=parts, metadata=meta)

    @staticmethod
    def _structured_chat_payload_from_message(message: BusinessMessage) -> dict | None:
        meta = message.metadata if isinstance(message.metadata, dict) else {}
        structured = meta.get(_STRUCTURED_CHAT_QUERY_META)
        return structured if isinstance(structured, dict) else None

    @staticmethod
    def _apply_chat_payload_to_params(params: dict, payload: Any) -> None:
        params["query"] = payload
        if "content" in params:
            params["content"] = payload

    async def _normalize_chat_message(self, msg: "Message", is_session_input: bool):
        from copy import deepcopy

        params = deepcopy(dict(msg.params or {}))
        inbound = self._chat_inbound_payload(params)
        value = NormalizeInput(
            context=self._message_normalize_context(msg),
            message=self._business_message_from_inbound(
                payload=inbound,
                parts=tuple(params.get("attachments") or ()),
                metadata=dict(msg.metadata or {}),
            ),
        )

        native_params = {}

        async def native(request: NormalizeInput):
            request_meta = dict(request.message.metadata or {})
            structured = request_meta.pop(_STRUCTURED_CHAT_QUERY_META, None)
            candidate = replace(
                msg,
                params=deepcopy(params),
                metadata=request_meta,
            )
            payload = (
                deepcopy(structured)
                if isinstance(structured, dict)
                else request.message.text
            )
            self._apply_chat_payload_to_params(candidate.params, payload)
            # Keep the forwarded payload as the client sent it: add the key only
            # when there are parts or the caller already had one.
            if request.message.parts or "attachments" in candidate.params:
                candidate.params["attachments"] = deepcopy(list(request.message.parts))
            if self._inbound_pipeline is not None:
                try:
                    should_forward = await self._inbound_pipeline.apply(candidate)
                except Exception:
                    logger.exception("Inbound pipeline error, fallback to forwarding")
                else:
                    if not should_forward:
                        return Dropped("inbound_pipeline")
            result = await self._enrich_chat_message(candidate, is_session_input)
            if result is not None:
                return result
            # Preserve native resume/control parameters privately, not in the public payload.
            candidate_params = dict(candidate.params or {})
            message = self._business_message_from_inbound(
                payload=self._chat_inbound_payload(candidate_params),
                parts=tuple(candidate_params.get("attachments") or ()),
                metadata=dict(candidate.metadata or {}),
            )
            # 以对象 id 关联原生入参；同时持有消息引用，避免对象回收后 id 被
            # 扩展新建的 BusinessMessage 复用而误命中旧条目。
            native_params[id(message)] = (candidate_params, message)
            return NormalizedMessages((message,))

        result = await invoke_business("gateway.message_normalize", value, native)
        return result, params, native_params

    async def _enrich_chat_message(self, msg: "Message", is_session_input: bool):
        from agent_gateway.extensions_v2.business_models import DirectResponse

        if msg.params and not is_session_input:
            content = msg.params.get("query") or msg.params.get("content") or ""
            attachments = msg.params.get("attachments")
            if isinstance(content, str):
                stripped = content.strip()
                if stripped:
                    parsed = parse_channel_control_text(stripped)
                    if parsed.action is ParsedControlAction.REVIEW_BAD:
                        return DirectResponse("非法指令，/review 参数过长或含有非法控制字符", "invalid_command")
                    if parsed.action is ParsedControlAction.REVIEW_OK:
                        language = await self._resolve_response_language(msg)
                        content = build_review_prompt(parsed.pr_arg or "", language=language)
                        msg.params["query"] = content
                        if "content" in msg.params:
                            msg.params["content"] = content
                    elif parsed.action is ParsedControlAction.SECURITY_REVIEW_BAD:
                        return DirectResponse("非法指令，/security-review 参数过长或含有非法控制字符", "invalid_command")
                    elif parsed.action is ParsedControlAction.SECURITY_REVIEW_OK:
                        cwd = msg.metadata.get("cwd") if isinstance(msg.metadata, dict) else None
                        try:
                            content = await self._build_security_review_prompt(msg, parsed.security_review_arg or "", cwd)
                        except GitPreExecError as exc:
                            return DirectResponse(f"/security-review 无法执行：{exc}", "command_failed")
                        msg.params["query"] = content
                        if "content" in msg.params:
                            msg.params["content"] = content
                cwd = msg.metadata.get("cwd") if isinstance(msg.metadata, dict) else None
                enriched = content
                if attachments:
                    enriched = self._resolve_structured_attachments(content, attachments, cwd=cwd)
                elif content and "@" in content:
                    enriched = self.resolve_at_file_references(content, cwd=cwd)
                agent_mentions = self.extract_agent_mentions(content)
                if agent_mentions:
                    agent_hint = "\n".join(
                        f'用户表达了调用智能体 "{name}" 的意图。请按需调用该智能体，并向其传递所需的上下文。'
                        for name in agent_mentions
                    )
                    enriched += "\n\n<system-reminder>\n" + agent_hint + "\n</system-reminder>"
                if enriched != content:
                    msg.params["query"] = enriched
                    if "content" in msg.params:
                        msg.params["content"] = enriched
        return None

    async def _consume_normalized_messages(self, msg: "Message", result, params: dict, native_params: dict) -> None:
        """Dispatch child copies. The forward loop still owns the original producer."""
        acp_prompt = (
            isinstance(msg.metadata, dict)
            and isinstance(msg.metadata.get("acp"), dict)
            and msg.metadata["acp"].get("method") == "session/prompt"
        )
        if acp_prompt and isinstance(result, Rejected):
            from e2a.message import EventType, Message

            rejection = result
            operation = get_message_trace(msg)
            if operation is not None:
                operation.record_outcome("failed", reason=rejection.code)
            await self.publish_robot_messages(Message(
                id=msg.id, type="event", channel_id=msg.channel_id,
                session_id=msg.session_id, params={}, timestamp=time.time(), ok=False,
                payload={"error": rejection.message or rejection.code, "code": rejection.code},
                event_type=EventType.CHAT_ERROR, metadata=msg.metadata,
            ))
            return
        if isinstance(result, DirectResponse):
            operation = get_message_trace(msg)
            if operation is not None:
                if result.reason is None:
                    operation.record_outcome("success")
                else:
                    operation.record_outcome("failed", reason=result.reason)
            if acp_prompt:
                # Enqueue the visible answer before the idle status. ACP completes the
                # prompt as soon as idle arrives, so a deferred notice would be lost.
                await self.send_channel_notice(
                    {"id": msg.id, "meta_data": msg.metadata}, msg.channel_id, msg.session_id, result.value,
                )
            else:
                self._start_traced_notice(msg, result.value)
        if acp_prompt and (
            isinstance(result, (DirectResponse, Dropped))
            or isinstance(result, NormalizedMessages) and not result.messages
        ):
            from e2a.message import EventType, Message

            await self.publish_robot_messages(Message(
                id=msg.id, type="event", channel_id=msg.channel_id,
                session_id=msg.session_id, params={}, timestamp=time.time(), ok=True,
                payload={"is_processing": False},
                event_type=EventType.CHAT_PROCESSING_STATUS, metadata=msg.metadata,
            ))
        if isinstance(result, DirectResponse):
            return
        if isinstance(result, (Dropped, Rejected)):
            operation = get_message_trace(msg)
            if operation is not None:
                operation.record_outcome(
                    "failed" if isinstance(result, Rejected) else "success",
                    reason=result.code if isinstance(result, Rejected) else result.reason,
                )
            if isinstance(result, Rejected):
                error = RuntimeError(result.message or result.code)
                error.code = result.code
                await self.publish_robot_messages(
                    self._build_error_out_message(msg, error)
                )
            return
        if not isinstance(result, NormalizedMessages):
            raise TypeError("invalid message normalization result")
        operation = get_message_trace(msg)
        if acp_prompt and len(result.messages) > 1:
            from e2a.message import EventType, Message

            await self.publish_robot_messages(Message(
                id=msg.id, type="event", channel_id=msg.channel_id,
                session_id=msg.session_id, params={}, timestamp=time.time(), ok=True,
                payload={"normalized_request_ids": [
                    f"{msg.id}:normalized:{index}" for index in range(len(result.messages))
                ]},
                event_type=EventType.CHAT_PROCESSING_STATUS, metadata=msg.metadata,
            ))
        fallback_params = next(iter(native_params.values()))[0] if len(native_params) == 1 else params
        started_streams: list[str] = []
        for index, message in enumerate(result.messages):
            matched = native_params.get(id(message))
            child_params = dict(matched[0] if matched else fallback_params)
            structured = self._structured_chat_payload_from_message(message)
            # 仅原生消息且仍带结构化元数据时保留 candidate 里的 dict；
            # 扩展改写/拆分出的新消息跟 structured 或 text，避免被原始 dict 吞掉。
            if matched is not None and isinstance(structured, dict):
                pass
            elif isinstance(structured, dict):
                self._apply_chat_payload_to_params(child_params, structured)
            else:
                self._apply_chat_payload_to_params(child_params, message.text)
            if message.parts or "attachments" in child_params:
                child_params["attachments"] = list(message.parts)
            child_metadata = {
                **dict(msg.metadata or {}),
                **dict(message.metadata or {}),
                **({"acp": msg.metadata["acp"]} if acp_prompt and msg.metadata and "acp" in msg.metadata else {}),
            }
            child_metadata.pop(_STRUCTURED_CHAT_QUERY_META, None)
            child = replace(
                msg,
                id=msg.id if len(result.messages) == 1 else f"{msg.id}:normalized:{index}",
                params=child_params,
                metadata=child_metadata,
            )
            retain_request_continuation(child, operation)
            before_streams = set(self._stream_tasks)
            handed_off = False
            try:
                handed_off = await self._dispatch_agent_message(child, cancel_existing=index == 0)
            except Exception:
                # 后续子消息派发失败时，已启动的兄弟子流不会再收到收尾事件，
                # 先取消并清理，再由 forward loop 统一向父消息发布 CHAT_ERROR。
                failed_streams = [
                    rid for rid in self._stream_tasks if rid not in before_streams
                ]
                await self._abort_normalized_child_streams(
                    [*started_streams, *failed_streams]
                )
                raise
            finally:
                if not handed_off:
                    release_request_continuation(child)
            started_streams.extend(
                rid for rid in self._stream_tasks if rid not in before_streams
            )

    async def _abort_normalized_child_streams(self, request_ids: list[str]) -> None:
        """Cancel child streams started before a normalized dispatch failed."""
        unique_ids = list(dict.fromkeys(request_ids))
        tasks = [
            self._stream_tasks[request_id]
            for request_id in unique_ids
            if request_id in self._stream_tasks
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        remaining = [
            request_id for request_id in unique_ids
            if request_id in self._stream_tasks
        ]
        if remaining:
            await self._pop_stream_tracking_and_broadcast(remaining)

    async def _dispatch_agent_message(self, msg: "Message", *, cancel_existing: bool = True) -> bool:
        if self._is_interrupt_evolution_approval_chat_send(msg):
            if not self._is_current_pending_evolution_approval(
                msg.session_id,
                (msg.params or {}).get("request_id") if isinstance(msg.params, dict) else None,
            ):
                return False
            original_msg = msg
            msg = replace(msg, is_stream=True)
            attach_message_trace(msg, get_message_trace(original_msg))
            continuation = getattr(original_msg, "_gateway_trace_continuation", None)
            if continuation is not None:
                setattr(msg, "_gateway_trace_continuation", continuation)
        agent_msg = await self._prepare_agent_dispatch_message(msg)
        pre_hook_params = self._snapshot_hook_watch_params(agent_msg)
        with trace_stage("preprocess.hook"):
            await self._trigger_before_chat_request_hook(agent_msg)
        await self._publish_hook_params_update_if_changed(agent_msg, pre_hook_params)
        env = self.message_to_e2a(agent_msg)
        stream_rid = env.request_id or msg.id
        self._stream_user_ids[stream_rid] = str(env.user_id or "").strip()
        try:
            if env.is_stream:
                if cancel_existing and self._should_cancel_existing_stream_before_chat_send(msg):
                    await self._cancel_stream_tasks_for_channel(msg)
                await self._start_stream_task(msg, env, stream_rid)
            elif self._non_stream_rpc_may_run_parallel(env):
                operation = get_message_trace(msg)
                if operation is not None:
                    operation.accepted = True
                task = self.spawn_background_task(
                    self._process_non_stream_request(msg, env, complete_trace=True),
                    name=f"gw-nonstr-{env.method or 'none'}-{stream_rid[:24]}",
                )
                if operation is not None:
                    task.add_done_callback(
                        lambda done, source=msg: (
                            complete_request_trace(source, "cancelled") if done.cancelled() else None
                        )
                    )
                task.add_done_callback(lambda done, queued_msg=msg: release_request_continuation(
                    queued_msg, reason="task_cancelled" if done.cancelled() else "",
                ))
            else:
                await self._start_non_stream_chat_task(msg, env)
            return True
        except Exception:
            if stream_rid in self._stream_modes and stream_rid not in self._stream_tasks:
                await self._pop_stream_tracking_and_broadcast([stream_rid])
            raise

    async def _forward_loop(self) -> None:
        # This long-lived consumer must not inherit its creator's request.
        with bind_request_trace(None):
            await self._forward_loop_impl()

    async def _forward_loop_impl(self) -> None:
        """循环：从 user_messages 取消息，经 AgentServerClient 发往 AgentServer，将响应写入 robot_messages.
        支持流式和非流式两种模式。使用 timeout=None 阻塞等待，保证有消息时第一时间被唤醒处理；
        stop 时 task 被 cancel 会打断 get() 并退出。

        支持中断机制：当收到 CHAT_CANCEL 请求时，会立即取消正在执行的流式任务。
        """
        from e2a.message import ReqMethod

        while self._running:
            msg = None
            trace_scope = None
            handed_off = False
            outcome = "success"
            try:
                msg = await self.consume_user_messages(timeout=None)
                if msg is None:
                    continue

                trace_scope = bind_message_trace(msg)
                trace_scope.__enter__()

                # Explicit steer/follow_up is normalized before slash commands.
                # Busy-session chat.send is classified later, after the target
                # Session id is known.
                if prepare_im_session_input(msg):
                    logger.debug(
                        "[MessageHandler] IM session input uses public delivery: "
                        "id=%s channel_id=%s session_id=%s",
                        msg.id,
                        msg.channel_id,
                        msg.session_id,
                    )

                # 先处理受控通道的 Channel 控制指令（如 /new_session、/mode、/skills list）
                if not self._is_session_input_message(msg) and await self._handle_channel_control(msg):
                    # 该消息仅用于修改 session/mode，已给 Channel 回复提示，不再转发给 Agent
                    continue

                # 解析外部渠道会话；受控通道按绑定决策解析会话与 mode，
                # persist 首条消息沿用 /persist 已写入的新会话与 mode。
                inbound_session_id = msg.session_id
                await self._resolve_external_channel_session(msg)
                if (
                    self._resolve_control_channel_type(msg) in self._control_channel_types
                    and not (msg.metadata or {}).get("persist_session_first_task")
                ):
                    msg.session_id = await self._decide_channel_session(msg, "inbound")

                # A single-agent cancel is waiting on AgentServer in the
                # background. Hold only this session's later messages so the
                # forward loop can still dispatch other sessions.
                if self._defer_until_pending_session_cancel(msg, inbound_session_id):
                    handed_off = True
                    continue

                # IM chat.send has no steer control. A message that arrives
                # while this Session is processing joins that turn instead of
                # cancelling it and starting another.
                session_busy = self._session_has_streams_blocking_processing_false(msg.session_id)
                if session_busy and steer_busy_im_chat(msg):
                    logger.debug(
                        "[MessageHandler] IM busy session chat.send uses steer: "
                        "id=%s channel_id=%s session_id=%s",
                        msg.id,
                        msg.channel_id,
                        msg.session_id,
                    )

                # Common to all channels, before optional avatar rewriting or
                # pending-answer consumption. Explicit supplements remain text.
                is_session_input = self._is_session_input_message(msg)
                if is_session_input:
                    validate_session_input(msg.params)
                    msg.params = dict(msg.params)
                    msg.params["input_mode"] = resolve_session_input_mode(msg.params).value
                    msg.params.pop("runtime_mode", None)

                # mode is only known after session binding, so the team/PTC
                # guards (unknown mode / non-streaming) refuse here —
                # before GodView registration, which would otherwise subscribe
                # for a round that never runs.
                if self._is_unknown_team_mode_send(msg):
                    await self._reject_unknown_team_mode_send(msg)
                    continue
                if self._is_unknown_ptc_mode_send(msg):
                    await self._reject_unknown_ptc_mode_send(msg)
                    continue
                if self._is_unsupported_non_stream_team_send(msg):
                    await self._reject_non_stream_team_send(msg)
                    continue
                if self._is_unsupported_non_stream_ptc_send(msg):
                    await self._reject_non_stream_ptc_send(msg)
                    continue

                # V2: session binding has resolved msg.session_id to the real team
                # session_id and injected params.mode; register GodView now so it lands
                # under the same session team-event dispatch uses.
                await self._maybe_register_godview(msg)

                # Gateway hook: UserPromptSubmit
                if self._gateway_hook_handler:
                    try:
                        params = msg.params if isinstance(msg.params, dict) else {}
                        prompt_text = str(params.get("query") or params.get("content") or "")
                        await self._gateway_hook_handler.on_user_prompt_submit(
                            msg.session_id or "",
                            prompt_text,
                        )
                    except Exception:
                        logger.debug("Gateway hook UserPromptSubmit failed", exc_info=True)


                if msg.req_method == ReqMethod.CHAT_ANSWER:
                    answer_payload = msg.params if isinstance(msg.params, dict) else {}
                    is_evolution_approval_answer = self._is_evolution_approval_payload(answer_payload)
                    if is_evolution_approval_answer:
                        msg.params = self._ensure_regular_evolution_approval_metadata(answer_payload)
                        if self._is_interrupt_evolution_approval_answer_payload(msg.params):
                            handed_off = await self._dispatch_interrupt_evolution_approval_as_chat_send(msg)
                            continue
                    agent_msg = await self._prepare_agent_dispatch_message(msg)
                    env = self.message_to_e2a(agent_msg)
                    resp = await self._process_non_stream_request(msg, env)
                    answer_payload = msg.params if isinstance(msg.params, dict) else {}
                    answer_request_id = answer_payload.get("request_id")
                    if is_evolution_approval_answer:
                        if self._approval_response_resolved(resp):
                            await self._complete_evolution_approval_if_current(
                                msg,
                                str(answer_request_id or ""),
                            )
                        else:
                            logger.info(
                                "[MessageHandler] evolution approval answered but not resolved: "
                                "id=%s session_id=%s request_id=%s",
                                msg.id,
                                msg.session_id,
                                answer_request_id,
                            )
                    continue

                if msg.req_method == ReqMethod.CHAT_SWARMFLOW_REPLY:
                    # Forward a swarmflow human reply to the agent adapter
                    # (non-stream). Unlike CHAT_ANSWER, no evolution-approval
                    # machinery; unlike CHAT_SEND, no cancel-existing-stream.
                    agent_msg = await self._prepare_agent_dispatch_message(msg)
                    env = self.message_to_e2a(agent_msg)
                    await self._process_non_stream_request(msg, env)
                    continue

                if msg.req_method == ReqMethod.CHAT_CANCEL:
                    await self._handle_chat_cancel(msg)
                    continue

                if msg.req_method == ReqMethod.CHAT_SEND:
                    result, params, native_params = await self._normalize_chat_message(msg, is_session_input)
                    # Each child holds a continuation, even for a single normalized message.
                    # Only the original producer can mark dispatch complete in finally.
                    await self._consume_normalized_messages(msg, result, params, native_params)
                    continue

                logger.debug(
                    "[MessageHandler] dispatch: request_id=%s channel=%s session_id=%s user_id=%s is_stream=%s",
                    msg.id,
                    msg.channel_id,
                    msg.session_id,
                    getattr(msg, "user_id", "") or "",
                    msg.is_stream,
                    extra={"session_id": msg.session_id} if msg.session_id else {},
                )
                handed_off = await self._dispatch_agent_message(msg)
            except asyncio.CancelledError:
                outcome = "cancelled"
                break
            except Exception as exc:  # noqa: BLE001
                outcome = "failed"
                # One malformed channel message must not terminate the single
                # forwarding loop shared by TUI/Web/IM/A2A.
                logger.exception(
                    "[MessageHandler] forward loop message failed: id=%s channel_id=%s error=%s",
                    getattr(msg, "id", None),
                    getattr(msg, "channel_id", None),
                    exc,
                )
                if msg is not None:
                    try:
                        await self.publish_robot_messages(
                            self._build_error_out_message(msg, exc)
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "[MessageHandler] failed to publish forward-loop error: id=%s",
                            getattr(msg, "id", None),
                        )
            finally:
                if trace_scope is not None:
                    operation = get_message_trace(msg)
                    task = self._non_stream_chat_tasks.get(getattr(msg, "id", ""))
                    if (task is not None and not task.done()
                            and self._non_stream_chat_messages.get(getattr(msg, "id", "")) is msg):
                        handed_off = True
                    if operation is not None and not handed_off:
                        complete_request_trace(msg, outcome)
                    if not handed_off:
                        # 归一化子任务各自释放持有。这里释放原消息可能携带的续跑引用。
                        release_request_continuation(msg, reason="task_cancelled" if outcome == "cancelled" else "")
                    trace_scope.__exit__(None, None, None)

    async def _handle_chat_cancel(self, msg: "Message") -> None:
        """Dispatch one CHAT_CANCEL request without growing the forward loop."""
        params = msg.params if isinstance(msg.params, dict) else {}
        organization_stop = params.get("organization_owner_stop") is True
        organization_stop = organization_stop or params.get("organization_stop") is True
        if organization_stop or await self._is_targeted_expert_cancel(msg):
            # Preserve Team routing and return the actual AgentServer result.
            agent_msg = await self._prepare_agent_dispatch_message(msg)
            await self._process_non_stream_request(msg, self.message_to_e2a(agent_msg))
            return

        logger.debug(
            "[MessageHandler] 收到中断请求: id=%s channel_id=%s",
            msg.id,
            msg.channel_id,
        )
        new_input = (msg.params or {}).get("new_input")
        raw_attachments = (msg.params or {}).get("attachments")
        supplement_attachments = (
            raw_attachments if isinstance(raw_attachments, list) else None
        )
        intent = (msg.params or {}).get("intent", "cancel")
        if (
            msg.session_id
            and not params.get("target_request_id")
            and intent in ("cancel", "resume")
        ):
            self._pending_team_pauses.pop(msg.session_id, None)

        if isinstance(new_input, str) and new_input.strip():
            await self._handle_chat_cancel_supplement(
                msg,
                new_input,
                supplement_attachments,
            )
        elif intent == "cancel":
            # The real AgentServer result still has to reach the requester.
            # Waiting for it on the forward loop blocks every other session,
            # so the wait runs in the background and the loop continues.
            # 先推 success=True 会让 UI 以为已停，但亲和漂走时实际
            # killed=0；等真实结果再反馈（含 ws_id 寻址）。
            self._start_session_cancel_task(msg)
        elif intent in ("pause", "resume"):
            await self._handle_chat_pause_resume(msg, intent)

    async def _handle_chat_cancel_supplement(
        self,
        msg: "Message",
        new_input: str,
        supplement_attachments: list[Any] | None,
    ) -> None:
        """Cancel the active turn, then enqueue one supplement continuation."""
        if self._evolution_approval.should_queue_supplement(msg.session_id):
            self._evolution_approval.queue_supplement(
                msg.session_id,
                new_input.strip(),
                supplement_attachments,
            )
            logger.info(
                "[MessageHandler] evolution phase pending, queue supplement input: session_id=%s",
                msg.session_id,
            )
            await self._send_interrupt_result_notification(
                msg.id,
                msg.channel_id,
                msg.session_id,
                "supplement",
                message="已加入队列，等待演进完成",
            )
            return

        await self._cancel_session_streams_for_supplement(msg.session_id)
        await self._send_interrupt_result_notification(
            msg.id,
            msg.channel_id,
            msg.session_id,
            "supplement",
        )

        from e2a.gateway_normalize import e2a_from_agent_fields
        from e2a.message import ReqMethod

        agent_msg = await self._prepare_agent_dispatch_message(msg)
        runtime_params = self._supplement_runtime_params(msg)
        supplement_env = e2a_from_agent_fields(
            request_id=f"supplement_{int(time.time() * 1000):x}",
            channel_id=msg.channel_id,
            session_id=agent_msg.session_id,
            req_method=ReqMethod.CHAT_CANCEL,
            params={
                "intent": "supplement",
                "new_input": new_input.strip(),
                "session_id": agent_msg.session_id,
                **runtime_params,
            },
            is_stream=False,
            timestamp=time.time(),
            metadata=msg.metadata,
            user_id=getattr(msg, "user_id", None),
        )
        try:
            resp = await self._send_non_stream_agent_request(supplement_env)
            payload = resp.payload if isinstance(resp.payload, dict) else {}
            await self._send_cancelled_tool_results(
                msg.channel_id,
                msg.session_id,
                payload,
                msg.metadata,
            )
        except Exception:
            pass  # 即使失败也继续启动新任务

        continuation = self._build_supplement_continuation_message(
            msg,
            new_input,
            runtime_params,
            supplement_attachments,
        )
        self._enqueue_supplement_continuation(continuation, msg)
        logger.info(
            "[MessageHandler] supplement: 旧任务已取消，新任务已入队: id=%s session_id=%s",
            continuation.id,
            msg.session_id,
        )

    async def _cancel_session_streams_for_supplement(
        self,
        session_id: str | None,
    ) -> None:
        """Cancel only the active Gateway work owned by one session."""
        await self._cancel_non_stream_chat_tasks(session_id)
        tasks_to_cancel = []
        for rid, task in list(self._stream_tasks.items()):
            if self._stream_sessions.get(rid) != session_id or task.done():
                continue
            logger.info(
                "[MessageHandler] supplement: 取消流式任务 request_id=%s session_id=%s",
                rid,
                session_id,
            )
            task.cancel()
            tasks_to_cancel.append(task)
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

    def _supplement_runtime_params(self, msg: "Message") -> dict[str, Any]:
        """Collect the trusted runtime context shared by both supplement requests."""
        source_params = msg.params if isinstance(msg.params, dict) else {}
        runtime_params: dict[str, Any] = {}
        for key in ("cwd", "trusted_dirs", "mode"):
            value = source_params.get(key)
            if value:
                runtime_params[key] = value
        if "cwd" not in runtime_params and isinstance(msg.metadata, dict):
            metadata_cwd = msg.metadata.get("cwd")
            if isinstance(metadata_cwd, str) and metadata_cwd.strip():
                runtime_params["cwd"] = metadata_cwd.strip()
        if "mode" not in runtime_params:
            mode = self._channel_state_mode(msg)
            if mode is not None:
                runtime_params["mode"] = mode
        return runtime_params

    def _channel_state_mode(self, msg: "Message") -> str | None:
        """Resolve the current channel mode for interrupt-side fallbacks."""
        state = self._channel_states.get(
            self._get_channel_state_key(msg.channel_id, msg.session_id)
        ) or self._channel_states.get(msg.channel_id)
        if state is None:
            return None
        return state.mode.value if hasattr(state.mode, "value") else str(state.mode)

    def _build_supplement_continuation_message(
        self,
        msg: "Message",
        new_input: str,
        runtime_params: dict[str, Any],
        supplement_attachments: list[Any] | None,
    ) -> "Message":
        """Build the single follow-up chat request that resumes the session."""
        from e2a.message import Message, ReqMethod

        original_request = self._get_session_last_user_query(msg.session_id)
        return Message(
            id=f"req_{int(time.time() * 1000):x}_{msg.id}",
            type="req",
            channel_id=msg.channel_id,
            session_id=msg.session_id,
            params={
                "query": self._build_supplement_continuation_query(
                    new_input,
                    original_request,
                ),
                "supplement_input": new_input.strip(),
                "original_request": original_request,
                "session_id": msg.session_id,
                "is_supplement": True,
                **runtime_params,
                **(
                    {"model_name": (msg.params or {}).get("model_name")}
                    if (msg.params or {}).get("model_name")
                    else {}
                ),
                **(
                    {"attachments": supplement_attachments}
                    if supplement_attachments
                    else {}
                ),
            },
            timestamp=time.time(),
            ok=True,
            req_method=ReqMethod.CHAT_SEND,
            is_stream=True,
            provider=msg.provider,
            chat_id=msg.chat_id,
            user_id=msg.user_id,
            bot_id=msg.bot_id,
            metadata=dict(msg.metadata) if msg.metadata else None,
        )

    async def _handle_chat_pause_resume(
        self,
        msg: "Message",
        intent: str,
    ) -> None:
        """Forward pause/resume to AgentServer and publish the resulting state."""
        agent_msg = await self._prepare_agent_dispatch_message(msg)
        if isinstance(agent_msg.params, dict) and not agent_msg.params.get("mode"):
            mode = self._channel_state_mode(msg)
            if mode is not None:
                agent_msg.params["mode"] = mode
        env_interrupt = self.message_to_e2a(agent_msg)
        pause_mode = (
            agent_msg.params.get("mode", "")
            if isinstance(agent_msg.params, dict)
            else ""
        )
        if intent == "pause" and ChannelMode.is_team_mode(pause_mode):
            self._start_pause_task(env_interrupt, msg, pause_mode)
            return

        self._start_interrupt_task(env_interrupt)
        has_active_task = False
        for rid, task in list(self._stream_tasks.items()):
            if self._stream_sessions.get(rid) == msg.session_id and not task.done():
                has_active_task = True
                break
        await self._send_interrupt_result_notification(
            msg.id,
            msg.channel_id,
            msg.session_id,
            intent,
            has_active_task=has_active_task,
        )

    async def stream_application_request(self, env: "E2AEnvelope"):
        """Stream an isolated application run using shared credential preparation.

        HTTP adapters own their event delivery and execution cleanup; they do
        not subscribe to WebSocket broadcasts or rewrite interaction IDs.
        """
        from contextlib import aclosing

        await self._apply_session_login_owner(env)
        async with aclosing(self.agent_client.send_request_stream(env)) as stream:
            async for chunk in stream:
                yield chunk

    async def process_stream(
        self, env: "E2AEnvelope", session_id: str | None,
        request_metadata: dict[str, Any] | None, *, emit_processing_status: bool = True,
    ) -> None:
        operation = getattr(env, "_gateway_trace_operation", None)
        outcome = "success"
        with bind_request_trace(operation), bind_agent_request_trace(env):
            try:
                await self._process_stream_impl(env, session_id, request_metadata,
                                                emit_processing_status=emit_processing_status)
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            except Exception:
                outcome = "failed"
                raise
            finally:
                if operation is not None:
                    inner_outcome = getattr(env, "_gateway_trace_outcome", None)
                    if inner_outcome is not None:
                        operation.record_outcome(inner_outcome)
                    complete_request_trace(env, outcome)

    async def _process_stream_impl(
        self,
        env: "E2AEnvelope",
        session_id: str | None,
        request_metadata: dict[str, Any] | None,
        *,
        emit_processing_status: bool = True,
    ) -> None:
        """处理流式请求，逐个 chunk 写入 robot_messages.

        这个方法被包装为 Task，在后台运行，可以被随时取消。
        遥测可通过替换类上的 ``process_stream`` 进行打点。
        """
        rid = env.request_id or ""
        channel_id = env.channel or ""
        stream_app_id = self._stream_app_ids.get(rid, "")  # 提前捕获，_pop_stream_tracking 后会清除
        cancelled = False
        stream_route = self._expert_stream_route(env.params)
        agent_session_status = not stream_route and self._uses_agent_session_status(channel_id, request_metadata)
        completion_notified = False
        request_error: BaseException | None = None
        has_processing_status_false = False
        track_cron_resume = self._is_permission_resume(env, session_id)
        saw_another_pause = False
        _proc_count = 0
        logger.debug(
            "[MessageHandler] process_stream started: request_id=%s channel=%s session_id=%s",
            rid, channel_id, session_id,
            extra={"session_id": session_id} if session_id else {},
        )
        tracked_session = session_id if agent_session_status and emit_processing_status else None
        if tracked_session:
            self._web_status.active[rid] = WebChatStatus(tracked_session, stream_app_id)
        try:
            with trace_stage("preprocess.login_owner"):
                await self._apply_session_login_owner(env)
            async for chunk in self.agent_client.send_request_stream(env):
                _proc_count += 1
                operation = getattr(env, "_gateway_trace_operation", None)
                if operation is not None and is_failed_agent_chunk(chunk):
                    operation.record_outcome("failed")
                if _proc_count <= 3:
                    _pl = getattr(chunk, "payload", None) or {}
                    _et = _pl.get("event_type", "") if isinstance(_pl, dict) else ""
                    logger.debug(
                        "[MessageHandler] process_stream chunk #%s: request_id=%s event_type=%s",
                        _proc_count, rid, _et,
                    )
                if self._is_terminal_stream_chunk(chunk):
                    continue
                payload = chunk.payload or {}
                if isinstance(payload, dict):
                    event_type = payload.get("event_type")
                    if event_type in ("chat.processing_status", "chat.error"):
                        payload = {"request_id": chunk.request_id, **payload}
                        payload_team = payload.get("team_id") or payload.get("team_name")
                        if stream_route and not payload_team:
                            payload = {**payload, **stream_route}
                        chunk.payload = payload
                owns_status = (
                    isinstance(payload, dict)
                    and str(payload.get("request_id") or chunk.request_id or "") == rid
                    and (
                        str(payload.get("team_id") or payload.get("team_name") or "").strip()
                        == stream_route["team_id"]
                        if stream_route else payload.get("source") != "org_expert_direct"
                    )
                )
                is_processing_false = (
                    isinstance(payload, dict)
                    and payload.get("event_type") == "chat.processing_status"
                    and payload.get("is_processing") is False
                )
                ends_owner_stream = owns_status and not stream_route
                if is_processing_false and ends_owner_stream:
                    # A team PERSISTENT stream outlives its round by design:
                    # sibling live streams prove nothing about whether THIS
                    # round is still running. Only round-authoritative
                    # terminals carry is_complete=True (team.idle /
                    # team.completed / pause broadcast), so those pass
                    # regardless of sibling registrations — withholding them
                    # froze the frontend spinner (issue 5448). A bare false
                    # (e.g. one of several parallel owner works finishing)
                    # is still the end of a single request and must keep
                    # waiting for its siblings.
                    owner_mode = self._stream_modes.get(rid, "")
                    owner_round_terminal = (
                        ChannelMode.is_team_mode(owner_mode)
                        and isinstance(payload, dict)
                        and payload.get("is_complete") is True
                    )
                    # Only the Web chat owner reports committed state for the whole session.
                    committed = agent_session_status and (
                        type(payload.get("runtime_state_revision")) is int
                        or type((chunk.metadata or {}).get("runtime_state_revision")) is int
                    )
                    if not committed and not owner_round_terminal and (
                        self._session_has_streams_blocking_processing_false(
                            session_id, exclude_rid=rid
                        )
                    ):
                        # One request ending cannot mark a sibling's session idle.
                        logger.info(
                            "[MessageHandler] withheld processing_status(false): "
                            "session_id=%s owner_rid=%s blocked_by=%s",
                            session_id, rid,
                            [
                                f"{active_rid}:emit="
                                f"{self._stream_emits_processing_status.get(active_rid)}"
                                f"/method={self._stream_methods.get(active_rid)}"
                                f"/team_route={self._stream_team_ids.get(active_rid) or '-'}"
                                for active_rid, sid in self._stream_sessions.items()
                                if sid == session_id and active_rid != rid
                            ],
                        )
                        continue
                published = await self.publish_stream_chunk(
                    chunk,
                    session_id=session_id,
                    request_metadata=request_metadata,
                )
                if not published:
                    continue
                if isinstance(payload, dict):
                    event_type = payload.get("event_type")
                    if track_cron_resume and (
                        str(event_type or "") in _CRON_RESUME_PAUSE_EVENTS
                        or payload.get("awaiting_user_input") is True
                    ):
                        saw_another_pause = True
                    if event_type == "chat.processing_status":
                        if tracked_session and owns_status:
                            self._web_status.observe(rid, session_id, payload, chunk.metadata)
                        if payload.get("is_processing") is False and owns_status:
                            self._owner_terminal_streams.add(rid)
                    elif event_type == "chat.processing_status_deferred":
                        # Internal placeholder from the cluster-mode
                        # follow-up short stream: the real round-complete
                        # signal will be broadcast by the background team
                        # stream on team.completed. This marker only
                        # prevents the Gateway from auto-emitting
                        # is_processing=False when this short stream
                        # ends, and is NOT forwarded to the frontend.
                        if owns_status:
                            has_processing_status_false = True
                        continue

                _has_fanout = bool((getattr(chunk, "metadata", None) or {}).get("fan_out_targets"))
                logger.debug(
                    "[MessageHandler] Stream chunk 已写入 robot_messages:"
                    " request_id=%s event_type=%s has_fanout=%s",
                    chunk.request_id,
                    payload.get("event_type") if isinstance(payload, dict) else None,
                    _has_fanout,
                )
            # An empty upstream response leaves the HTTP reply waiting forever.
            # End this request with chat.error without declaring the session idle.
            if (
                _proc_count == 0
                and agent_session_status
                and emit_processing_status
                and (request_metadata or {}).get("transport") == "web-http"
            ):
                raise RuntimeError("AgentServer closed the chat stream without a response")
            self._notify_chat_completed(env, session_id)
            completion_notified = True
            logger.info(
                "[MessageHandler] Stream 正常完成: request_id=%s total_chunks=%s",
                rid, _proc_count,
            )
        except asyncio.CancelledError:
            cancelled = True
            setattr(env, "_gateway_trace_outcome", "cancelled")
            logger.info(
                "[MessageHandler] Stream 被取消: request_id=%s total_chunks=%s",
                rid, _proc_count,
            )
        # Background stream failures must reach the client before per-request cleanup.
        except Exception as exc:  # pylint: disable=broad-exception-caught
            request_error = exc
            setattr(env, "_gateway_trace_outcome", "failed")
            if resolve_session_input_mode(env.params) is not None:
                from e2a.message import Message, ReqMethod

                request_message = Message(
                    id=rid, type="req", channel_id=channel_id, session_id=session_id,
                    params=env.params, timestamp=time.time(), ok=True,
                    req_method=ReqMethod.CHAT_SEND, metadata=request_metadata,
                )
                await self.publish_robot_messages(self._build_error_out_message(request_message, exc))
                return
            if self._enterprise_parked_read_timeout(exc, rid in self._owner_terminal_streams):
                # 结束灯已经送到浏览器。队长流空挂到读超时不是用户可见的失败，
                # 补一帧不带 idle 的 false，让企业版 SSE 按现有规则收口。
                logger.warning(
                    "[MessageHandler] enterprise stream read timed out after "
                    "processing_status false: request_id=%s total_chunks=%s",
                    rid, _proc_count,
                )
                await self._send_processing_status(
                    rid, session_id, channel_id,
                    is_processing=False, app_id=stream_app_id,
                )
            else:
                logger.exception(
                    "[MessageHandler] Stream 异常: request_id=%s total_chunks=%s error=%s",
                    rid, _proc_count, exc,
                )
                await self._publish_stream_error(
                    env, session_id, request_metadata, exc,
                )
        finally:
            if tracked_session:
                self._web_status.finish(self, env, request_metadata)
            if self._cron_permission_resume_settled(
                tracking=track_cron_resume,
                cancelled=cancelled,
                request_error=request_error,
                saw_another_pause=saw_another_pause,
            ):
                self._release_cron_permission_hold(session_id)
            if (
                not cancelled
                and self._is_interrupt_evolution_approval_answer_payload(env.params)
            ):
                from e2a.message import Message, ReqMethod

                await self._complete_evolution_approval_if_current(
                    Message(
                        id=rid,
                        type="req",
                        channel_id=channel_id,
                        session_id=session_id,
                        params=dict(env.params or {}),
                        timestamp=time.time(),
                        ok=True,
                        req_method=ReqMethod.CHAT_SEND,
                        is_stream=True,
                        metadata=request_metadata,
                    ),
                    str((env.params or {}).get("request_id") or ""),
                )
                has_processing_status_false = True
            # 完成边界在 pop 之前通知，与正常结束路径一致：补货守卫要看到 rid 仍在
            # 活跃集里，才分得清这次请求是已经写完成行，还是被取消后宿主仍在收尾。
            if not completion_notified:
                self._notify_chat_completed(env, session_id, before_host_answer=True)
            # 清理状态：pop tracking 后必须广播 task.global_running 最新快照。
            # 若只裸 pop（不广播），非 chat.send 流（history.get / chat.error 等
            # emit=False 路径）退出时会让 has_active_streams() 计数悬空，前端保存锁
            # 卡在最后一次广播值（通常为 True），仅靠重连自愈。
            registered_task = self._stream_tasks.get(rid)
            owns_tracking = registered_task is None or registered_task is asyncio.current_task()
            #
            # 补发判定必须在 pop 之前取值：_pop_stream_tracking() 会 discard 掉
            # _push_terminal_streams，晚读恒为假，server_push 路径已下发的终态
            # 就又会被补发一条。
            has_processing_status_false = has_processing_status_false or rid in self._owner_terminal_streams
            push_terminal_published = rid in self._push_terminal_streams
            if owns_tracking:
                await self._pop_stream_tracking_and_broadcast([rid])
            if session_id is not None and session_id not in self._stream_sessions.values():
                # Fallback cleanup when stream exits unexpectedly without evolution end signal.
                self._evolution_approval.clear_session_in_progress(session_id)
            # EOF, cancellation and transport errors only end this request.
            # Web chat recovers missing revisions independently of stream cleanup.
            # 补发判定要把 server_push 路径已直接发布的终态也算上，否则追加型渠道
            # 会为本轮再收到一条重复的「已完成」（见 _note_push_processing_terminal）。
            already_terminal = has_processing_status_false or push_terminal_published
            _will_broadcast = (
                owns_tracking
                and not agent_session_status
                and asyncio.current_task() not in self._pausing_consumers
                and emit_processing_status
                and not already_terminal
                and (bool(stream_route) or not self._session_has_streams_blocking_processing_false(session_id))
            )
            logger.debug(
                "[task.global_running] stream 退出: rid=%s cancelled=%s emit=%s "
                "has_status_false=%s push_terminal=%s remaining_stream=%d remaining_chat=%d "
                "will_broadcast_processing_status=%s",
                rid, cancelled, emit_processing_status, has_processing_status_false,
                push_terminal_published,
                len(self._stream_modes), len(self._active_chat_tasks),
                _will_broadcast,
            )
            logger.debug(
                "[MessageHandler] Stream 任务状态已清理: request_id=%s",
                rid,
            )
            # Legacy channels such as TUI still settle on cancellation without
            # waiting for interrupt_result, unless another owner is running.
            # 补发依据：本循环读到的 chunk 里的 processing_status=false，或
            # server_push 路径直接发布的终态（见 _note_push_processing_terminal）。
            if _will_broadcast:
                def still_idle() -> bool:
                    return not self._session_has_streams_blocking_processing_false(session_id)

                await self._send_processing_status(
                    rid, session_id, channel_id,
                    is_processing=False, app_id=stream_app_id,
                    team_id=stream_route.get("team_id", ""),
                    metadata=(
                        request_metadata
                        if isinstance(request_metadata, dict)
                        else None
                    ),
                    should_publish=still_idle if not stream_route else None,
                )
                logger.debug(
                    "[MessageHandler] 该 session 流式任务已结束（cancelled=%s），已发送 is_processing=false: session_id=%s",
                    cancelled,
                    session_id,
                )

    def _register_stream_consumer(
        self, env: "E2AEnvelope", session_id: str | None, task: asyncio.Task,
        *, metadata: dict | None, app_id: str, emit_processing_status: bool,
    ) -> None:
        """Register an existing consumer without starting a second execution."""
        rid = env.request_id
        route = self._expert_stream_route(env.params)
        self._stream_team_ids[rid] = route.get("team_id", "")
        self._stream_run_ids[rid] = (env.params or {}).get("run_id")
        self._stream_emits_processing_status[rid] = emit_processing_status
        self._stream_methods[rid] = str(getattr(env.method, "value", env.method))
        if session_id and self._stream_owns_session_work(rid):
            self._pending_team_pauses.pop(session_id, None)
            self._note_session_work_registered(session_id)
        self._stream_modes[rid] = (env.params or {}).get("mode", "plan")
        self._stream_tasks[rid] = task
        self._stream_channels[rid] = env.channel
        self._stream_sessions[rid] = session_id
        self._stream_metadata[rid] = metadata
        self._stream_user_ids[rid] = str(env.user_id or "").strip()
        self._stream_app_ids[rid] = app_id

    @staticmethod
    def _uses_agent_team_cron_status(env: "E2AEnvelope") -> bool:
        from agent_gateway.enterprise import is_enterprise

        return env.channel == "web" and is_team_mode((env.params or {}).get("mode")) and is_enterprise()

    async def register_background_stream(self, env: "E2AEnvelope", session_id: str) -> None:
        """Let a scheduler-owned stream use ordinary chat bookkeeping."""
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("background stream requires an owning task")
        metadata = {**(env.channel_context or {}), "user_id": str(env.user_id or "").strip()}
        app_id = str(metadata.get("app_id") or "")
        self._register_stream_consumer(
            env, session_id, task, metadata=metadata, app_id=app_id, emit_processing_status=True,
        )
        self._scheduler_stream_ids.add(env.request_id)
        try:
            if self._uses_agent_team_cron_status(env):
                await self._broadcast_task_global_running()
                return
            await self._send_processing_status(
                env.request_id, session_id, env.channel, is_processing=True, app_id=app_id, metadata=metadata,
            )
        except BaseException:
            await self._pop_stream_tracking_and_broadcast([env.request_id])
            raise

    def background_stream_has_other_work(self, request_id: str, session_id: str) -> bool:
        """Whether a cron terminal must leave a newer execution's UI alone."""
        return self._session_has_streams_blocking_processing_false(session_id, exclude_rid=request_id)

    async def finish_background_stream(self, env: "E2AEnvelope", session_id: str) -> None:
        """Release only this consumer and preserve any newer chat's busy state."""
        app_id = self._stream_app_ids.get(env.request_id, "")
        metadata = self._stream_metadata.get(env.request_id)
        processing_finished = env.request_id in self._stream_processing_finished
        await self._pop_stream_tracking_and_broadcast([env.request_id])
        # An approval pause or lost connection cannot establish session idle.
        if self._uses_agent_team_cron_status(env):
            return
        if not processing_finished and not self._session_has_streams_blocking_processing_false(session_id):
            await self._send_processing_status(
                env.request_id, session_id, env.channel, is_processing=False, app_id=app_id, metadata=metadata,
            )

    async def _start_stream_task(
        self,
        msg: "Message",
        env: "E2AEnvelope",
        stream_rid: str,
    ) -> None:
        """Start a Gateway stream consumer and register stream bookkeeping."""
        emit_processing_status = self._should_emit_processing_status_for_stream(msg)
        stream_route = self._expert_stream_route(env.params)
        operation = get_message_trace(msg)
        if operation is not None:
            operation.accepted = True
            setattr(env, "_gateway_trace_operation", operation)
            continuation = getattr(msg, "_gateway_trace_continuation", None)
            if continuation is not None:
                setattr(env, "_gateway_trace_continuation", continuation)

        ready = asyncio.Event()

        async def consume() -> None:
            await ready.wait()
            await self.process_stream(
                env,
                msg.session_id,
                msg.metadata,
                emit_processing_status=emit_processing_status,
            )

        task = asyncio.create_task(consume())
        self._register_stream_consumer(
            env, msg.session_id, task, metadata=msg.metadata,
            app_id=msg.app_id or "", emit_processing_status=emit_processing_status,
        )
        if operation is not None:
            task.add_done_callback(lambda done: complete_request_trace(msg, "cancelled") if done.cancelled() else None)
        task.add_done_callback(lambda done: release_request_continuation(
            msg, reason="task_cancelled" if done.cancelled() else "",
        ))
        try:
            if (emit_processing_status and not stream_route
                    and self._uses_agent_session_status(msg.channel_id, msg.metadata)):
                await self._broadcast_task_global_running()
            elif emit_processing_status:
                await self._send_processing_status(
                    stream_rid, msg.session_id, msg.channel_id, is_processing=True,
                    app_id=msg.app_id or "", team_id=stream_route.get("team_id", ""),
                    metadata=msg.metadata if isinstance(msg.metadata, dict) else None,
                    trace_operation=operation if operation is not None and msg.id != operation.request_id else None,
                )
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await self._pop_stream_tracking_and_broadcast([stream_rid])
            raise
        ready.set()
        logger.debug(
            "[MessageHandler] Stream 任务已启动（后台运行）: request_id=%s "
            "channel_id=%s 当前并发=%d",
            stream_rid, msg.channel_id, len(self._stream_tasks),
        )

    def _start_interrupt_task(
        self, env: "E2AEnvelope", *, channel_id: str | None = None,
        session_id: str | None = None, metadata: dict | None = None,
        governance: dict | None = None,
    ) -> asyncio.Task:
        """Keep a derived request tracked until its background task exits."""
        operation = current_request_trace()
        if operation is not None and not operation.finished and operation.channel == (env.channel or ""):
            setattr(env, "_gateway_trace_operation", operation)
            operation.retain_delivery()
        else:
            operation = None
        try:
            if governance is None:
                work = self._send_interrupt_to_agent(
                    env, channel_id=channel_id, session_id=session_id, metadata=metadata,
                )
            else:
                work = self._interrupt_and_govern(
                    env, snapshot=governance["snapshot"], channel_id=channel_id,
                    session_id=session_id, metadata=metadata,
                    notify_acp=governance.get("notify_acp", False),
                    cancel_gateway_tasks=governance.get("cancel_gateway_tasks", True),
                )
            task = asyncio.create_task(work)
        except BaseException:
            if operation is not None:
                operation.release_delivery(reason="task_start_failed")
            raise
        if operation is not None:
            task.add_done_callback(lambda done: operation.release_delivery(
                reason="task_cancelled" if done.cancelled() else "",
            ))
        return self._track_background_task(task)

    def _track_background_task(self, task: asyncio.Task) -> asyncio.Task:
        """Keep a message-handler background task owned until shutdown drains it."""
        tasks = getattr(self, "_fire_and_forget_tasks", None)
        if tasks is None:
            tasks = self._fire_and_forget_tasks = set()
        leftovers = getattr(self, "_lingering_background_tasks", None)
        tasks.add(task)

        def _forget(done: asyncio.Task) -> None:
            tasks.discard(done)
            if leftovers is not None:
                leftovers.discard(done)

        task.add_done_callback(_forget)
        return task

    @staticmethod
    def _consume_late_background_task_result(task: asyncio.Task) -> None:
        """取走停机时被留下的任务的异常。

        有界 drain 之后，超时遗留的任务仍登记、仍会继续跑；它们若以异常结束，
        没有任何人 await，解释器会在 GC 时打印 "Task exception was never
        retrieved" 并静默丢掉根因。这里把结果取走并记一条日志，保持"停机不
        因遗留任务挂住"与"遗留任务的错误可见"两件事同时成立。
        """
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning(
                "[MessageHandler] 停机时留下的后台任务以异常结束: %s: %r",
                task.get_name(),
                exc,
                exc_info=exc,
            )

    def spawn_background_task(
        self, coro: Any, *, name: str | None = None,
    ) -> asyncio.Task:
        """Create a background task retained by this handler until it exits."""
        return self._track_background_task(asyncio.create_task(coro, name=name))

    async def _drain_background_tasks(self) -> None:
        """Cancel owned background work, including children spawned by cleanup.

        Bounded per round: a callback that swallows ``CancelledError`` (or is
        blocked in a thread that never returns) must not hang shutdown.  Round
        up the tasks that did finish, warn about the rest, and let the caller
        continue stopping — the leftovers stay registered and keep their strong
        reference.  ``ChannelManager._drain_background_tasks`` uses the same
        contract.
        """
        owned = getattr(self, "_fire_and_forget_tasks", None)
        leftovers = getattr(self, "_lingering_background_tasks", None)
        if leftovers is None:
            leftovers = self._lingering_background_tasks = set()
        while owned:
            # 上一轮超时留下的任务已在登记表里：不再重复 cancel/等待/挂回调，
            # 否则同一次停机里第二次调用还会再等满一个超时窗口。
            tasks = tuple(owned - leftovers)
            if not tasks:
                return
            for task in tasks:
                if not task.done():
                    task.cancel()
            done, pending = await asyncio.wait(
                tasks, timeout=_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS
            )
            owned.difference_update(done)
            # 取走已结束任务的异常，避免 "Task exception was never retrieved"。
            await asyncio.gather(*done, return_exceptions=True)
            if pending:
                logger.warning(
                    "[MessageHandler] %d 个后台任务未在 %ss 内结束，保留登记并继续停机: %s",
                    len(pending),
                    _BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS,
                    sorted(task.get_name() for task in pending),
                )
                # 遗留任务没人 await，异常必须由我们取走，否则 GC 时只剩一行
                # "Task exception was never retrieved"。登记到 leftovers 后再挂
                # 回调，后续 drain 既不重复等待也不重复挂回调。
                for task in pending:
                    if task in leftovers:
                        continue
                    leftovers.add(task)
                    task.add_done_callback(self._consume_late_background_task_result)
                return

    def _defer_until_pending_session_cancel(
        self,
        msg: "Message",
        inbound_session_id: str | None,
    ) -> bool:
        """Park a same-session message until its in-flight cancel finishes."""
        session_id = str(getattr(msg, "session_id", None) or "").strip()
        if not session_id:
            return False
        pending = self._pending_session_cancels.get(session_id)
        deferred = self._session_cancel_deferred.get(session_id)
        cancel_running = pending is not None and not pending.done()
        # Keep later messages behind anything already deferred. Cancel completion
        # clears the pending task before flush republishes those earlier messages.
        if not cancel_running and not deferred:
            return False
        self._session_cancel_deferred.setdefault(session_id, []).append(
            (msg, inbound_session_id)
        )
        self._ensure_session_cancel_flush(session_id, pending)
        return True

    def _ensure_session_cancel_flush(
        self,
        session_id: str,
        pending: asyncio.Task | None,
    ) -> None:
        """Start one flush task for a session that still has deferred messages."""
        waiter = self._session_cancel_waiters.get(session_id)
        if waiter is not None and not waiter.done():
            return
        task = asyncio.create_task(
            self._flush_session_cancel_deferred(session_id, pending),
            name=f"gw-cancel-defer-{session_id[:24]}",
        )
        self._session_cancel_waiters[session_id] = task
        self._track_background_task(task)

    async def _flush_session_cancel_deferred(
        self,
        session_id: str,
        pending: asyncio.Task | None,
    ) -> None:
        """Requeue messages that arrived while this session's cancel was running."""
        try:
            if pending is not None:
                await asyncio.gather(pending, return_exceptions=True)
            while True:
                queued = self._session_cancel_deferred.pop(session_id, [])
                if not queued:
                    break
                for item, inbound_session_id in queued:
                    # Channel resolution already rewrote session_id. Restore the
                    # inbound id so the next loop pass looks up the same state.
                    item.session_id = inbound_session_id
                    await self.publish_user_messages(item)
        finally:
            current = self._session_cancel_waiters.get(session_id)
            if current is asyncio.current_task():
                self._session_cancel_waiters.pop(session_id, None)
                if self._running and self._session_cancel_deferred.get(session_id):
                    self._ensure_session_cancel_flush(session_id, None)

    def _start_session_cancel_task(self, msg: "Message") -> asyncio.Task:
        """Cancel one session without holding the shared forward loop."""
        operation = current_request_trace()
        if operation is not None and not operation.finished:
            operation.retain_delivery()
        else:
            operation = None
        try:
            task = asyncio.create_task(
                self._run_session_cancel(msg),
                name=f"gw-session-cancel-{str(msg.session_id or '')[:24]}",
            )
        except BaseException:
            if operation is not None:
                operation.release_delivery(reason="task_start_failed")
            raise
        session_id = str(msg.session_id or "").strip()
        if session_id:
            self._pending_session_cancels[session_id] = task

            def release_cancel(done: asyncio.Task) -> None:
                if self._pending_session_cancels.get(session_id) is done:
                    self._pending_session_cancels.pop(session_id, None)

            task.add_done_callback(release_cancel)
        if operation is not None:
            task.add_done_callback(lambda done: operation.release_delivery(
                reason="task_cancelled" if done.cancelled() else "",
            ))
        return self._track_background_task(task)

    async def _run_session_cancel(self, msg: "Message") -> None:
        """Wait for the real cancel result and publish it to the requester."""
        try:
            cancel_ok = await self._cancel_agent_work_for_session(
                msg,
                msg.session_id,
                channel_id=(
                    msg.channel_id
                    if msg.channel_id == _ACP_CHANNEL_ID
                    else None
                ),
                agent_notify="await",
            )
        except Exception as exc:
            _audit_chat_interrupt(msg, success=False, message=str(exc))
            logger.exception(
                "[MessageHandler] session cancel failed: id=%s session_id=%s",
                msg.id,
                msg.session_id,
            )
            try:
                await self.publish_robot_messages(self._build_error_out_message(msg, exc))
            except Exception:  # noqa: BLE001
                logger.exception(
                    "[MessageHandler] failed to publish session cancel error: id=%s",
                    msg.id,
                )
            return
        _audit_chat_interrupt(
            msg,
            success=bool(cancel_ok),
            message="intent=cancel",
        )

    def _start_pause_task(
        self,
        env: "E2AEnvelope",
        msg: "Message",
        session_mode: str,
    ) -> asyncio.Task:
        """Run pause governance under the request's delivery lifetime."""
        snapshot = self._snapshot_team_pause_streams(msg, env, session_mode)
        operation = current_request_trace()
        if operation is not None and not operation.finished and operation.channel == (env.channel or ""):
            setattr(env, "_gateway_trace_operation", operation)
            operation.retain_delivery()
        else:
            operation = None
        try:
            task = asyncio.create_task(
                self._send_pause_and_govern_streams(env, msg, session_mode, snapshot),
            )
        except BaseException:
            if operation is not None:
                operation.release_delivery(reason="task_start_failed")
            raise
        session_id = msg.session_id
        if session_id and ChannelMode.is_team_mode(session_mode) and not (env.params or {}).get("target_request_id"):
            self._pending_team_pauses[session_id] = task

            def release_pause(done: asyncio.Task) -> None:
                if self._pending_team_pauses.get(session_id) is done:
                    self._pending_team_pauses.pop(session_id)

            task.add_done_callback(release_pause)
        if operation is not None:
            task.add_done_callback(lambda done: operation.release_delivery(
                reason="task_cancelled" if done.cancelled() else "",
            ))
        return self._track_background_task(task)

    async def _finish_cancelled_cron_session_runs(
        self, env: "E2AEnvelope", response: "AgentResponse", *, result: Any = None,
    ) -> None:
        """Settle cron waiters only after a successful, session-wide cancel ACK."""
        params = env.params if isinstance(env.params, dict) else {}
        if str(params.get("intent", "cancel")).strip().lower() != "cancel":
            return
        if any(params.get(key) for key in (
            "run_id", "target_request_id", "target_team_id",
            "organization_owner_stop", "organization_stop",
        )):
            return
        if result is not None:
            from agent_gateway.extensions_v2.business_models import (
                AlreadyTerminal, Cancelled, CancelNotFound,
            )
            if not isinstance(result, (Cancelled, AlreadyTerminal, CancelNotFound)):
                return
        payload = response.payload if isinstance(response.payload, dict) else {}
        if not response.ok or payload.get("success") is not True:
            return
        controller = getattr(self, "_cron_controller", None)
        finish_runs = getattr(controller, "finish_cancelled_session_runs", None)
        session_id = str(getattr(env, "session_id", None) or "").strip()
        if not callable(finish_runs) or not session_id:
            return
        try:
            await finish_runs(session_id, user_id=getattr(env, "user_id", None))
        except Exception:
            logger.warning(
                "[MessageHandler] cancelled cron waiter cleanup failed: session_id=%s",
                session_id, exc_info=True,
            )

    async def _send_interrupt_to_agent(
        self,
        env: "E2AEnvelope",
        *,
        channel_id: str | None = None,
        session_id: str | None = None,
        metadata: dict | None = None,
        publish_tools: bool = True,
        errors: list[Exception] | None = None,
    ) -> "AgentResponse | None":
        """Fire-and-forget: 发送中断到 AgentServer，不阻塞转发循环.

        返回 AgentServer 的响应，调用方（如 pause 治理）可据此发布权威
        ``interrupt_result`` 并确认中断是否被接受；请求失败时返回 ``None``。
        其余既有调用方忽略返回值，行为不变。传入 ``errors`` 时把失败原因
        回传给调用方。
        同时把响应里的 ``cancelled_tools`` 转成 ``chat.tool_result``，否则前端
        tool 卡片会一直转圈，直到刷新历史才看到 ``[Interrupted]``.
        """
        try:
            resp = await self._send_non_stream_agent_request(env)
            logger.debug(
                "[MessageHandler] AgentServer 中断响应: request_id=%s ok=%s",
                resp.request_id, resp.ok,
            )
            payload = getattr(resp, "payload", None)
            payload = payload if isinstance(payload, dict) else {}
            ch = (channel_id or getattr(env, "channel", None) or "").strip()
            sid = (session_id or getattr(env, "session_id", None) or "").strip()
            if publish_tools and ch and sid and payload.get("cancelled_tools"):
                await self._send_cancelled_tool_results(ch, sid, payload, metadata)
            return resp
        except Exception as e:
            if errors is not None:
                errors.append(e)
            logger.warning("[MessageHandler] AgentServer 中断请求失败: %s", e)
            return None

    async def _send_interrupt_result_notification(
        self,
        request_id: str,
        channel_id: str,
        session_id: str | None,
        intent: str,
        message: str | None = None,
        success: bool = True,
        has_active_task: bool | None = None,
        metadata: dict | None = None,
        *,
        work_stopped: bool | None = None,
        resumable: bool | None = None,
        outcome: str | None = None,
        target_request_id: str | None = None,
        should_publish: Callable[[], bool] | None = None,
    ) -> None:
        """发送 interrupt_result 事件到前端（pause / resume / cancel 等）.

        ``metadata`` 应带上发起停止的 web 连接 ``ws_id``：cron session 往往没有
        挂着的 WebSocket，只按 session_id 投递会被 ``has no connected ws`` 丢掉。
        A superseded HTTP pause still needs a unary receipt without an event type:
        Web clients replay typed responses as session events.
        """
        from e2a.message import EventType, Message

        # 根据 has_active_task 调整 pause/resume 的消息
        success_messages_map = {
            "pause": "任务已暂停" if has_active_task else "任务已完成",
            "resume": "任务已恢复" if has_active_task else "任务已完成",
            "cancel": "任务已取消",
            "supplement": "任务已切换",
        }
        failure_messages_map = {
            "pause": "任务暂停失败",
            "resume": "任务恢复失败",
            "cancel": "任务终止失败",
            "supplement": "任务切换失败",
        }
        payload_dict: dict = {
            "event_type": "chat.interrupt_result",
            "intent": intent,
            "success": success,
            "message": message
            or (
                success_messages_map.get(intent, "任务已中断")
                if success
                else failure_messages_map.get(intent, "任务中断失败")
            ),
        }
        if has_active_task is not None:
            payload_dict["has_active_task"] = has_active_task
        if work_stopped is not None:
            payload_dict["work_stopped"] = work_stopped
        if resumable is not None:
            payload_dict["resumable"] = resumable
        if isinstance(outcome, str) and outcome:
            payload_dict["outcome"] = outcome
        if target_request_id:
            payload_dict["target_request_id"] = target_request_id
            payload_dict["stop_confirmed"] = success
        notify_meta = dict(metadata) if isinstance(metadata, dict) else None
        notify_msg = Message(
            id=request_id,
            type="event",
            channel_id=channel_id,
            session_id=session_id,
            params={},
            timestamp=time.time(),
            ok=True,
            payload=payload_dict,
            event_type=EventType.CHAT_INTERRUPT_RESULT,
            metadata=notify_meta,
        )
        if should_publish is None:
            await self.publish_robot_messages(notify_msg)
        elif not await self.publish_robot_messages(notify_msg, should_publish=should_publish):
            if not notify_meta or notify_meta.get("transport") != "web-http" or not notify_meta.get("ws_id"):
                return
            receipt = dict(payload_dict, session_id=session_id)
            receipt.pop("event_type", None)
            await self.publish_robot_messages(replace(
                notify_msg, type="res", event_type=None, payload=receipt,
                metadata={"ws_id": notify_meta["ws_id"], "transport": "web-http"},
            ))
        logger.debug(
            "[MessageHandler] 已发送 interrupt_result 通知: intent=%s request_id=%s "
            "success=%s ws_id=%s",
            intent,
            request_id,
            success,
            (notify_meta or {}).get("ws_id", ""),
        )

    async def _send_processing_status(
        self, request_id: str, session_id: str | None, channel_id: str, *,
        is_processing: bool, app_id: str = "", team_id: str = "",
        metadata: dict[str, Any] | None = None,
        trace_operation: Any | None = None,
        should_publish: Callable[[], bool] | None = None,
    ) -> None:
        """发送 chat.processing_status 事件到客户端。"""
        from e2a.message import EventType, Message

        _mode = self._stream_modes.get(request_id)
        # 带上入站 ws_id，避免 HTTP cancel-replace 时旧 false 经 session
        # 兜底打进新 SSE（与 chat.delta/final 的 request-scoped 路由对齐）。
        # 同时保留 stream mode，供飞书等通道透传。
        status_metadata: dict[str, Any] = (
            dict(metadata) if isinstance(metadata, dict) else {}
        )
        if _mode:
            status_metadata["mode"] = _mode
        status_msg = Message(
            id=request_id,
            type="event",
            channel_id=channel_id,
            app_id=app_id,
            session_id=session_id,
            params={},
            timestamp=time.time(),
            ok=True,
            payload={
                "event_type": "chat.processing_status",
                "request_id": request_id,
                **({"team_id": team_id, "team_name": team_id, "source": "org_expert_direct"} if team_id else {}),
                "session_id": session_id,
                "is_processing": is_processing,
                "is_complete": not is_processing
            },
            event_type=EventType.CHAT_PROCESSING_STATUS,
            metadata=status_metadata or None,
        )
        if trace_operation is not None:
            attach_message_trace(status_msg, trace_operation)
        if should_publish is None:
            await self.publish_robot_messages(status_msg)
        else:
            await self.publish_robot_messages(status_msg, should_publish=should_publish)
        # 广播全局运行态快照给所有 ws 客户端（不按 session 路由），用于多窗口配置保存锁。
        # running 取当前活跃任务集合快照（任务结束时该 dict 已 pop 对应 rid），
        # 而非本函数的 is_processing 参数，保证多任务并发时计数准确、幂等。
        await self._broadcast_task_global_running()
        logger.debug(
            "[MessageHandler] processing status sent: request_id=%s session_id=%s is_processing=%s",
            request_id,
            session_id,
            is_processing,
        )

    def _build_error_out_message(self, msg: "Message", error: Exception) -> "Message":
        from e2a.message import Message

        payload: dict[str, Any] = {"error": str(error)}
        code = getattr(error, "code", None)
        if isinstance(code, str) and code:
            payload["code"] = code

        return Message(
            id=msg.id,
            type="res",
            channel_id=msg.channel_id,
            session_id=msg.session_id,
            params={},
            timestamp=time.time(),
            ok=False,
            payload=payload,
            metadata=msg.metadata,
            app_id=msg.app_id or "",
        )

    def _build_tool_result_message(
        self,
        channel_id: str,
        session_id: str,
        tool_info: dict,
        metadata: dict | None,
    ) -> "Message":
        """Build tool_result message for cancelled tool execution."""
        from e2a.message import EventType, Message

        return Message(
            id=f"tool_result_{int(time.time() * 1000):x}_{secrets.token_hex(3)}",
            type="event",
            channel_id=channel_id,
            session_id=session_id,
            params={},
            timestamp=time.time(),
            ok=True,
            payload={
                "tool_result": {
                    "tool_name": tool_info.get("tool_name", ""),
                    "tool_call_id": tool_info.get("tool_call_id", ""),
                    "result": tool_info.get("result", ""),
                    "status": tool_info.get("status", "error"),
                },
            },
            event_type=EventType.CHAT_TOOL_RESULT,
            metadata=metadata,
        )

    async def _send_cancelled_tool_results(
        self,
        channel_id: str,
        session_id: str,
        payload: dict,
        metadata: dict | None,
    ) -> None:
        """Send cancelled tool results to frontend from interrupt response payload.

        Args:
            channel_id: Channel ID for the message.
            session_id: Session ID for the message.
            payload: Response payload containing cancelled_tools.
            metadata: Message metadata.
        """
        cancelled_tools = payload.get("cancelled_tools", [])
        for tool_info in cancelled_tools:
            result = self._build_tool_result_message(channel_id, session_id, tool_info, metadata)
            owner = current_request_trace()
            if owner is not None:
                attach_message_trace(result, owner.parent_operation or owner)
            await self.publish_robot_messages(result)

    async def start_forwarding(self) -> None:
        """启动入队 -> AgentServer -> 出队 的转发任务."""
        if self._forward_task is not None:
            return
        self._running = True
        self._trace_request_stopped = False
        manager = getattr(self, "_channel_manager", None)
        if manager is None or getattr(manager, "_running", False):
            self._set_trace_dispatch_stopped(False)
        self._runtime_wake_handler = self._publish_runtime_wake
        self._previous_runtime_wake_handler = install_runtime_wake_handler(
            self._runtime_wake_handler
        )
        self._forward_task = asyncio.create_task(self._forward_loop())
        logger.info("[MessageHandler] 转发循环已启动 (_user_messages -> AgentServer -> _robot_messages)")

    async def _interrupt_in_flight_sessions_on_shutdown(self) -> None:
        """Shutdown 前按 session 通知 AgentServer 取消，避免多副本删 pod 后空跑.

        本地 ``_stream_tasks`` 只是北向 consumer；真正任务在 AgentServer。
        必须先 interrupt（lease 仍在），再拆本地 consumer，否则只会
        ``output_detached``，LLM/工具继续跑到写流失败才停。
        """
        sessions: dict[tuple[str, str], str | None] = {}
        for rid, sid in list(self._stream_sessions.items()):
            sid_s = (sid or "").strip()
            if not sid_s:
                continue
            channel_id = (self._stream_channels.get(rid) or "").strip() or "web"
            key = (channel_id, sid_s)
            if key not in sessions:
                sessions[key] = self._stream_user_ids.get(rid)
        for item in list(self._non_stream_chat_messages.values()):
            sid_s = (getattr(item, "session_id", None) or "").strip()
            if not sid_s:
                continue
            channel_id = (getattr(item, "channel_id", None) or "").strip() or "web"
            key = (channel_id, sid_s)
            if key not in sessions:
                uid = getattr(item, "user_id", None)
                sessions[key] = str(uid).strip() if uid is not None else None

        if not sessions:
            return

        logger.info(
            "[MessageHandler] shutdown interrupt in-flight sessions: count=%d sessions=%s",
            len(sessions),
            [sid for _, sid in sessions.keys()],
        )

        async def _interrupt_one(
            channel_id: str, session_id: str, user_id: str | None
        ) -> None:
            stub = self._build_disconnect_cancel_message(
                channel_id, session_id, user_id=user_id
            )
            try:
                # 不传 CLIENT_DISCONNECT：pod 退出后无法重连续跑，走硬取消而非 pause。
                # 网关侧消费者必须治理：超时或异常时也要停，不能留孤儿拉流。
                await asyncio.wait_for(
                    self._cancel_agent_work_for_session(
                        stub,
                        session_id,
                        publish_interrupt_result=False,
                        channel_id=channel_id,
                        agent_notify="await",
                    ),
                    timeout=5.0,
                )
            except Exception:
                logger.warning(
                    "[MessageHandler] shutdown interrupt failed: "
                    "channel_id=%s session_id=%s",
                    channel_id,
                    session_id,
                    exc_info=True,
                )

        await asyncio.gather(
            *[
                _interrupt_one(channel_id, session_id, user_id)
                for (channel_id, session_id), user_id in sessions.items()
            ],
            return_exceptions=True,
        )

    async def stop_forwarding(self) -> None:
        """停止转发任务."""
        self._running = False
        self._trace_request_stopped = True
        manager = getattr(self, "_channel_manager", None)
        if manager is None or not getattr(manager, "_running", False):
            self._set_trace_dispatch_stopped(True)

        # Stop admission before awaiting task cleanup.
        if self._forward_task is not None:
            self._forward_task.cancel()
            await asyncio.gather(self._forward_task, return_exceptions=True)
            self._forward_task = None

        # 企业版删 gateway 副本前需先 interrupt AgentServer；个人版保持 develop：只拆本地 consumer。
        from agent_gateway.enterprise import is_enterprise

        if is_enterprise():
            await self._interrupt_in_flight_sessions_on_shutdown()

        await self._drain_background_tasks()

        unary_tasks = list(self._non_stream_chat_tasks.values())
        for task in unary_tasks:
            task.cancel()
        if unary_tasks:
            await asyncio.gather(*unary_tasks, return_exceptions=True)
        self._non_stream_chat_tasks.clear()
        self._non_stream_chat_messages.clear()
        self._non_stream_chat_locks.clear()
        self._active_chat_tasks.clear()

        # Detach before awaiting cancellation.  A wake handler already fetched
        # by another task also checks _running and cannot enqueue into a queue
        # with no consumer during the shutdown window.
        runtime_wake_handler = getattr(self, "_runtime_wake_handler", None)
        if runtime_wake_handler is not None:
            restore_runtime_wake_handler(
                runtime_wake_handler,
                getattr(self, "_previous_runtime_wake_handler", None),
            )
            self._runtime_wake_handler = None
            self._previous_runtime_wake_handler = None

        await self._web_status.stop()
        # 取消所有流式任务
        for rid, task in list(self._stream_tasks.items()):
            if not task.done():
                logger.info("[MessageHandler] 停止时取消流式任务: request_id=%s", rid)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._stream_tasks.clear()
        self._stream_channels.clear()
        self._stream_sessions.clear()
        self._stream_team_ids.clear()
        self._stream_run_ids.clear()
        self._stream_metadata.clear()
        self._stream_processing_finished.clear()
        self._push_terminal_streams.clear()
        self._owner_terminal_streams.clear()
        # 出站状态帧去重的两张表是进程内投影，停机后必须与新进程一致地重来，
        # 否则单例复用会把上一轮的 revision 水位带进下一轮。
        self._status_frame_watermark.clear()
        self._status_terminal_requests.clear()
        self._stream_user_ids.clear()
        self._stream_emits_processing_status.clear()
        self._stream_methods.clear()
        self._stream_modes.clear()
        # 这两张表由 _pop_stream_tracking() 与上面十张一起弹；正常路径跑不到
        # pop 时（停机取消）同样需要兜底，否则单例复用后残留 request_id 级的
        # 路由信息。
        self._scheduler_stream_ids.clear()
        self._stream_app_ids.clear()
        pending_disconnect_cancels = list(self._disconnect_cancel_tasks.values())
        for task in pending_disconnect_cancels:
            if not task.done():
                task.cancel()
        if pending_disconnect_cancels:
            await asyncio.gather(*pending_disconnect_cancels, return_exceptions=True)
        self._disconnect_cancel_tasks.clear()
        await self._drain_background_tasks()
        self._pending_session_cancels.clear()
        self._pending_team_pauses.clear()
        self._session_cancel_waiters.clear()
        # 被 drain 取消的 flush 不再排空队列；残留的延迟消息若不清，单例重启后
        # 同会话的第一条消息会把上一轮的消息重放出去。
        self._session_cancel_deferred.clear()
        self._evolution_approval.clear_all()
        self._session_last_user_query.clear()
        # 同族会话级缓存一并清理：MessageHandler 是进程内单例，停机后重新
        # start_forwarding 会复用同一实例，残留的发起者/会话别名会把请求
        # 指回已经消失的会话，也是这些表在运行期唯一的回收点。
        # 两张别名表在运行期由各自的锁保护，停机清空同样持锁，避免在飞协程
        # 在清空之后回填一条残留别名。
        self._session_last_originator.clear()
        async with self._acp_session_alias_lock:
            self._acp_session_aliases.clear()
            self._acp_alias_by_internal.clear()
        async with self._external_session_alias_lock:
            self._external_session_aliases.clear()
            self._external_alias_by_internal.clear()
        # 在飞的 host 请求等不到 SESSION_REQUEST_COMPLETED_EVENT（:4078 是它唯一的
        # 弹出点），停机后这些 request_id 再也不会命中，留着只是残留。
        self._awaiting_host_completion.clear()
        self._pause_result_pending.clear()
        self._deferred_pause_pushes.clear()
        self._session_work_seq.clear()
        self._pause_result_work_baseline.clear()

        # 取消转发循环
        if self._forward_task is not None:
            self._forward_task.cancel()
            try:
                await self._forward_task
            except asyncio.CancelledError:
                pass
            self._forward_task = None

        deferred = list(self._deferred_put_tasks)
        for task in deferred:
            task.cancel()
        if deferred:
            await asyncio.gather(*deferred, return_exceptions=True)
        self._deferred_put_tasks.clear()

        release_queued_message_traces(self._user_messages, requests=True)
        manager = getattr(self, "_channel_manager", None)
        if manager is None or not getattr(manager, "_running", False):
            release_queued_message_traces(self._robot_messages)
        logger.info("[MessageHandler] 转发循环已停止")

    # ---------- 状态 ----------

    @property
    def user_messages_size(self) -> int:
        return self._user_messages.qsize()

    @property
    def robot_messages_size(self) -> int:
        return self._robot_messages.qsize()
