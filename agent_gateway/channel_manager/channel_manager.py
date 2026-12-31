# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""ChannelManager - Channel 生命周期管理抽象与实现."""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import logging
import time
from abc import ABC
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from agent_gateway.channel_manager.base import ChannelType
from agent_gateway.channel_manager.catalog import (
    Capability,
    iter_descriptors,
)
from agent_gateway.telemetry import (
    attach_message_trace, bind_message_trace, bind_request_trace, get_message_trace,
    release_queued_message_traces, release_response_trace,
)
from agent_gateway.routing.keys import ChannelKey

logger = logging.getLogger(__name__)

# 同一 session 的 fan_out 回退告警最小间隔（秒），见 _should_warn_fanout_fallback。
_FANOUT_FALLBACK_LOG_INTERVAL_SECONDS = 60.0

# 停机等待已登记回调任务退出的上限（秒）。超时后保留未结束任务的登记并继续停机流程，
# 避免不响应取消的外部回调把 stop_dispatch() 永久挂起。
_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS = 5.0

# 持久结果/思考提示的统一响应契约字段。
_RESPONSE_OUTCOME = "outcome"
_RESPONSE_ERROR_CODE = "error_code"
# 投递结果状态值。unknown 仅限 outcome 语义；inspect 响应的 status 含义不同，保留字面量。
_OUTCOME_FAILED = "failed"
_OUTCOME_PENDING = "pending"
_OUTCOME_UNKNOWN = "unknown"
# fan_out 分发失败原因。
_DELIVERY_FAILED = "delivery_failed"

_MISSING_SECTION = object()


@dataclass(eq=False, repr=False, slots=True)
class _SectionRollback:
    """An in-flight write is identified by the record, not by its value."""

    previous: Any


def _persistent_delivery_channels() -> frozenset[str]:
    """持久结果回投直接接受的载荷 channel，由目录能力派生。

    企业飞书通过 ``feishu`` 载荷通道投递到 ``feishu_enterprise:<app>`` 实例，
    因此不作为独立载荷通道。
    """
    return frozenset(
        descriptor.family
        for descriptor in iter_descriptors()
        if Capability.PERSISTENT_DELIVERY in descriptor.capabilities
        and descriptor.family != ChannelType.FEISHU_ENTERPRISE.value
    )


_PERSISTENT_DELIVERY_CHANNELS = _persistent_delivery_channels()


def _delivery_failed(error_code: str) -> dict[str, Any]:
    return {_RESPONSE_OUTCOME: _OUTCOME_FAILED, _RESPONSE_ERROR_CODE: error_code}


def _delivery_pending(error_code: str) -> dict[str, Any]:
    return {_RESPONSE_OUTCOME: _OUTCOME_PENDING, _RESPONSE_ERROR_CODE: error_code}


def _delivery_unknown(error_code: str) -> dict[str, Any]:
    return {_RESPONSE_OUTCOME: _OUTCOME_UNKNOWN, _RESPONSE_ERROR_CODE: error_code}


if TYPE_CHECKING:
    from e2a.message import Message

    from agent_gateway.channel_manager.base import BaseChannel
    from agent_gateway.message_handler import MessageHandler


def _thinking_notice_message(
    channel_id: str,
    app_id: str | None,
    chat_id: str,
    source_message_id: str | None,
    text: str,
    idempotency_key: str,
):
    """A completed chat event any channel can send without a persistent-result method."""
    from e2a.message import EventType, Message

    return Message(
        id=idempotency_key,
        type="event",
        channel_id=channel_id,
        session_id=None,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"content": text, "is_complete": True},
        event_type=EventType.CHAT_FINAL,
        metadata={"chat_id": chat_id, "source_message_id": source_message_id},
        app_id=app_id,
        chat_id=chat_id,
    )


@dataclass
class ChannelEvent:
    """Channel 连接事件."""

    event_type: str  # "connected" | "disconnected"
    channel_type: str  # "tui" | "web" | ...
    user_id: str
    trace_context: dict[str, str] = field(default_factory=dict)


def _build_mention_target(names: list[str]) -> dict[str, Any]:
    """构造 mention intent 的 fan_out 目标 dict（点名指定 member_names）。"""
    return {
        "intent": "mention",
        "mention_all": False,
        "member_names": tuple(names),
        "speaker": None,
    }




class ChannelManager(ABC):
    """
    负责：
    1. Channel 的注册、注销与查找
    2. 将各 Channel 收到的消息/事件统一通过 MessageHandler.handle_message 转发
    3. 运行出队派发循环：从 MessageHandler 取出 AgentServer 响应并投递到对应 Channel
    """

    def __init__(
        self,
        message_handler: "MessageHandler",
        config: dict[str, Any] | None = None,
        on_config_updated: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        *,
        im_attachment_guard: Callable[[], None] | None = None,
    ) -> None:
        self._message_handler = message_handler
        self._im_attachment_guard = im_attachment_guard
        self._im_attachment_client = getattr(message_handler, "agent_client", None)
        set_delivery_handler = getattr(message_handler, "set_result_delivery_handler", None)
        if callable(set_delivery_handler):
            set_delivery_handler(self.deliver_persistent_result)
        set_notice_handler = getattr(message_handler, "set_thinking_notice_handler", None)
        if callable(set_notice_handler):
            set_notice_handler(self.deliver_thinking_notice)
        set_group_handler = getattr(message_handler, "set_feishu_group_handler", None)
        if callable(set_group_handler):
            set_group_handler(self.inspect_feishu_group)
        self._output_file_resolver = None
        self._channels: dict[ChannelKey, "BaseChannel"] = {}
        # 首次注册顺序：逐实例重启会先注销再注册，保留键的原始位置，避免按
        # channel_id 兜底选择与列表顺序随重启漂移。
        self._channel_order: dict[ChannelKey, int] = {}
        self._next_channel_order = 0
        self._dispatch_task: asyncio.Task | None = None
        self._running = False
        self._background_tasks: set[asyncio.Task] = set()
        self._callbacks_stopped = False
        # 统一管理 Channel 相关配置（例如 FeishuChannel / XiaoyiChannel 等）。
        # 默认仅在网关侧使用；其他简单用法可以忽略该字段。
        self._config: dict[str, Any] = dict(config or {})
        # Per-channel monotonically increasing revisions.  They include writes
        # whose callback later fails and rolls back ``_config``.  Background
        # startup retries use these to distinguish their own reset-to-empty
        # state from a user changing or disabling that same channel while the
        # retry is sleeping.
        self._conf_revisions: dict[str, int] = {}
        self._conf_rollbacks: dict[str, list[_SectionRollback]] = {}
        self._on_config_updated = on_config_updated
        # 下一次 on_config_updated 时强制重启的 channel_id（例如微信解绑：YAML 中 bot_token 本就为空时配置 dict 对比不会变，但内存里仍有旧凭据）
        self._pending_channel_restart: set[str] = set()
        self._inbound_busy = False
        self._dispatch_diag_count: int = 0
        # fan_out 回退告警按 session 限流：流式 chunk 每帧都会回退，避免刷屏。
        self._fanout_fallback_warned_at: dict[str, float] = {}
        # Channel 连接事件订阅回调列表
        self._channel_event_callbacks: list[Callable[[ChannelEvent], Awaitable[None]]] = []

    def channel_wants_stream_keepalive(self, channel_id: str) -> bool:
        """该通道是否希望收到 keepalive 保活帧（默认 False）。"""
        if not channel_id:
            return False
        return any(
            key.channel_id == channel_id
            and bool(getattr(channel, "WANTS_STREAM_KEEPALIVE", False))
            for key, channel in self._channels.items()
        )

    async def inspect_feishu_group(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Read current membership only through the exact connected, bound Feishu application."""
        app_id, chat_id = payload.get("app_id"), payload.get("chat_id")
        if not all(isinstance(value, str) and value.strip() for value in (app_id, chat_id)):
            return {"status": "unknown"}
        matches = [channel for key, channel in self._channels.items()
                   if key.app_id == app_id and callable(getattr(channel, "inspect_persistent_group", None))]
        if len(matches) != 1:
            return {"status": "unknown"}
        try:
            ids = payload.get("message_ids", ())
            if not isinstance(ids, (list, tuple)) or len(ids) > 500 or any(
                    not isinstance(mid, str) or not mid or len(mid) > 512 for mid in ids):
                return {"status": "unknown"}
            # A page of message reads can outlast 8s when the Feishu socket reconnects.
            # The worker wait stays longer so this answer arrives before that wait ends.
            if ids:
                return await asyncio.wait_for(matches[0].inspect_persistent_group(chat_id, tuple(ids)), timeout=20)
            return await asyncio.wait_for(matches[0].inspect_persistent_group(chat_id), timeout=20)
        except Exception:
            return {"status": "unknown"}

    async def deliver_persistent_result(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Resolve exactly one active app of the stored platform; never fall back to another Bot.

        A file delivery names the Agent's shared output by a logical workspace key;
        Gateway resolves and verifies that file without receiving an absolute path.
        """
        channel_id = payload.get("channel", ChannelType.FEISHU.value)
        if channel_id not in _PERSISTENT_DELIVERY_CHANNELS:
            return _delivery_failed("INVALID_DELIVERY_CHANNEL")
        app_id = payload.get("app_id")
        chat_id = payload.get("chat_id")
        text = payload.get("text")
        idempotency_key = payload.get("idempotency_key")
        file = payload.get("file")
        # DingTalk file uploads are group-scoped; @ handoffs are still unsupported.
        if channel_id == ChannelType.DINGTALK.value and payload.get("mention_targets"):
            return _delivery_failed("DINGTALK_DELIVERY_UNSUPPORTED")
        if channel_id == ChannelType.DINGTALK.value and isinstance(file, dict):
            if file.get("share_mode") not in {"upload", "attachment"}:
                return _delivery_failed("DINGTALK_DELIVERY_UNSUPPORTED")
            if file.get("share_mode") == "upload" and payload.get("is_direct_message") is True:
                return _delivery_failed("DINGTALK_GROUP_UPLOAD_REQUIRED")
        required = (app_id, chat_id, idempotency_key)
        if not isinstance(file, dict):
            required = (*required, text)
        if channel_id == ChannelType.WELINK.value:
            return await self._deliver_welink_result(payload, app_id, chat_id, text, idempotency_key, file)
        if not all(isinstance(value, str) and value.strip() for value in required):
            return _delivery_failed("INVALID_DELIVERY_ROUTE")
        file_args: dict[str, Any] = {}
        if isinstance(file, dict):
            file_key = file.get("file_key")
            if isinstance(file_key, str) and file_key.strip():
                file_args = {"file_path": None, "file_key": file_key}
            else:
                resolver = self._output_file_resolver
                path = resolver(file.get("key"), file.get("file_ref"), file.get("size")) if resolver else None
                if inspect.isawaitable(path):
                    path = await path
                if path is None:
                    return _delivery_failed("OUTPUT_FILE_MISSING")
                file_args = {"file_path": str(path), "file_key": None}
            if channel_id == ChannelType.DINGTALK.value:
                file_args["share_mode"] = file.get("share_mode")
                file_args["file_name"] = file.get("name")
            text = text if isinstance(text, str) and text.strip() else None

        if channel_id == ChannelType.DINGTALK.value:
            # The default DingTalk app is keyed "default"; match the receiving application itself.
            matches = [
                channel
                for key, channel in self._channels.items()
                if key.channel_id == ChannelType.DINGTALK.value and getattr(channel, "persistent_app_id", None) == app_id
                and callable(getattr(channel, "send_persistent_result", None))
            ]
            if not matches and not self._dingtalk_app_enabled(app_id):
                # A removed or disabled app will not come back for this delivery; do not retry it.
                return _delivery_failed("DINGTALK_APP_NOT_CONFIGURED")
        else:
            matches = [
                channel
                for key, channel in self._channels.items()
                if (
                    key.channel_id == ChannelType.FEISHU.value
                    or key.channel_id.startswith(f"{ChannelType.FEISHU_ENTERPRISE.value}:")
                )
                and key.app_id == app_id
                and callable(getattr(channel, "send_persistent_result", None))
            ]
        if not matches:
            return _delivery_pending(f"{channel_id.upper()}_APP_NOT_CONNECTED")
        if len(matches) != 1:
            return _delivery_failed(f"{channel_id.upper()}_APP_AMBIGUOUS")

        try:
            mention_targets = (
                await self._feishu_mention_targets(payload.get("mention_targets"), matches[0])
                if channel_id == ChannelType.FEISHU.value else []
            )
            send_kwargs: dict[str, Any] = {
                "chat_id": chat_id,
                "text": text,
                "source_message_id": (
                    None if payload.get("is_direct_message") is True else payload.get("source_message_id")
                ),
                "idempotency_key": idempotency_key,
                **file_args,
            }
            if channel_id == ChannelType.DINGTALK.value:
                send_kwargs["is_direct_message"] = payload.get("is_direct_message", True)
                sender_staff_id = payload.get("sender_staff_id")
                if isinstance(sender_staff_id, str) and sender_staff_id.strip():
                    send_kwargs["sender_staff_id"] = sender_staff_id
            if mention_targets:
                send_kwargs["mention_targets"] = mention_targets
            return await matches[0].send_persistent_result(**send_kwargs)
        except Exception as exc:
            logger.warning(
                "[ChannelManager] JM-09 Feishu send outcome unknown: app_id=%s error_type=%s",
                app_id,
                type(exc).__name__,
            )
            return _delivery_unknown(f"{channel_id.upper()}_SEND_ERROR")

    def _dingtalk_app_enabled(self, app_id: str) -> bool:
        from agent_gateway.channel_manager.im_platforms.dingtalk.configuration import dingtalk_apps

        return any(
            app["client_id"] == app_id and app["enabled"] for app in dingtalk_apps(self.get_conf("dingtalk"))
        )

    async def deliver_thinking_notice(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Send one waiting line through the channel named by the request route.

        A channel that already sends persistent results uses that method. Every
        other connected channel receives the same text through its ordinary send.
        """
        channel_id = payload.get("channel")
        app_id = payload.get("app_id")
        chat_id = payload.get("chat_id")
        text = payload.get("text")
        idempotency_key = payload.get("idempotency_key")
        required = (channel_id, chat_id, text, idempotency_key)
        if not all(isinstance(value, str) and value.strip() for value in required):
            return _delivery_failed("INVALID_THINKING_NOTICE")
        if app_id is not None and not (isinstance(app_id, str) and app_id.strip()):
            return _delivery_failed("INVALID_THINKING_NOTICE")
        # A route names its receiving app; the default DingTalk app is keyed "default" but keeps its client_id.
        matches = [
            channel
            for key, channel in self._channels.items()
            if key.channel_id == channel_id
            and (app_id is None or getattr(channel, "persistent_app_id", key.app_id) == app_id)
        ]
        if not matches:
            return _delivery_pending("CHANNEL_NOT_CONNECTED")
        if len(matches) != 1:
            return _delivery_failed("CHANNEL_AMBIGUOUS")
        channel = matches[0]
        source_message_id = payload.get("source_message_id")
        if source_message_id is not None and not isinstance(source_message_id, str):
            return _delivery_failed("INVALID_THINKING_NOTICE")
        persistent = getattr(channel, "send_persistent_result", None)
        if callable(persistent):
            try:
                send_kwargs = {
                    "chat_id": chat_id,
                    "text": text,
                    "source_message_id": source_message_id,
                    "idempotency_key": idempotency_key,
                }
                if channel_id == ChannelType.DINGTALK.value:
                    send_kwargs["is_direct_message"] = payload.get("is_direct_message", True)
                result = await persistent(**send_kwargs)
            except Exception as exc:
                logger.warning(
                    "[ChannelManager] thinking notice outcome unknown: channel=%s error_type=%s",
                    channel_id,
                    type(exc).__name__,
                )
                return _delivery_unknown("THINKING_NOTICE_SEND_ERROR")
            return result if isinstance(result, dict) else {
                _RESPONSE_OUTCOME: "delivered",
                "external_message_id": idempotency_key,
            }
        try:
            await channel.send(_thinking_notice_message(
                channel_id, app_id if isinstance(app_id, str) else None, chat_id, source_message_id,
                text, idempotency_key,
            ))
        except Exception as exc:
            logger.warning(
                "[ChannelManager] thinking notice outcome unknown: channel=%s error_type=%s",
                channel_id,
                type(exc).__name__,
            )
            return _delivery_unknown("THINKING_NOTICE_SEND_ERROR")
        return {_RESPONSE_OUTCOME: "delivered", "external_message_id": idempotency_key}

    async def _deliver_welink_result(
        self,
        _payload: dict[str, Any],
        app_id: Any,
        chat_id: Any,
        text: Any,
        idempotency_key: Any,
        file: Any,
    ) -> dict[str, Any]:
        """Send a colleague's final text as the configured assistant, never as the reading account."""
        reconcile = _payload.get("operation") == "reconcile"
        validate = _payload.get("operation") == "validate_handoff"
        if validate:
            targets = _payload.get("mention_targets")
            valid = False
            if isinstance(chat_id, str) and chat_id and isinstance(targets, list) and len(targets) == 1 and isinstance(targets[0], dict):
                target_id = targets[0].get("agent_id")
                channels = [channel for key, channel in self._channels.items()
                            if key.channel_id == ChannelType.WELINK.value and getattr(channel.config, "agent_id", "") == target_id]
                if len(channels) == 1:
                    try:
                        valid = bool(await asyncio.to_thread(channels[0]._allowed_assistants, chat_id, force_refresh=True))
                    except Exception:
                        valid = None
            return {_RESPONSE_OUTCOME: _OUTCOME_UNKNOWN, "handoff_target_valid": valid}
        if isinstance(file, dict):
            return _delivery_failed("WELINK_FILE_UNSUPPORTED")
        required = (app_id, chat_id, idempotency_key) if reconcile else (app_id, chat_id, text, idempotency_key)
        if not all(isinstance(value, str) and value.strip() for value in required):
            return _delivery_failed("INVALID_DELIVERY_ROUTE")
        matches = [
            channel
            for key, channel in self._channels.items()
            if key.channel_id == ChannelType.WELINK.value and key.app_id == app_id and callable(getattr(channel, "send_group_text", None))
        ]
        if not matches and reconcile:
            # Legacy account-key rows may only inspect an existing receipt; never send via an alias.
            for key, channel in self._channels.items():
                if key.channel_id != ChannelType.WELINK.value or getattr(channel.config, "account", "").casefold() != app_id.casefold():
                    continue
                journal = getattr(channel, "_delivery_journal", None)
                if callable(journal) and await asyncio.to_thread(journal().get, idempotency_key) is not None:
                    matches.append(channel)
        if not matches:
            return (
                _delivery_unknown("WELINK_ACCOUNT_NOT_CONNECTED")
                if reconcile
                else _delivery_pending("WELINK_ACCOUNT_NOT_CONNECTED")
            )
        if len(matches) != 1:
            return _delivery_failed("WELINK_ACCOUNT_AMBIGUOUS")
        try:
            if _payload.get("is_direct_message") is True and not reconcile:
                source_message_id = _payload.get("source_message_id")
                return await matches[0].send_direct_text(
                    chat_id=chat_id,
                    text=text,
                    idempotency_key=idempotency_key,
                    source_message_id=source_message_id if isinstance(source_message_id, str) else "",
                )
            if reconcile:
                return await matches[0].reconcile_group_text(chat_id=chat_id, idempotency_key=idempotency_key)
            source_message_id = _payload.get("source_message_id")
            return await matches[0].send_group_text(
                chat_id=chat_id,
                text=text,
                idempotency_key=idempotency_key,
                source_message_id=source_message_id if isinstance(source_message_id, str) else "",
                mention_targets=_payload.get("mention_targets") or [],
            )
        except Exception:
            logger.warning("[ChannelManager] WeLink send outcome unknown: account=%s", app_id)
            return _delivery_unknown("WELINK_SEND_ERROR")

    async def _feishu_mention_targets(self, value: Any, sender_channel: Any) -> list[dict[str, Any]]:
        """Map validated employee IDs to one connected Bot identity without guessing."""
        if not isinstance(value, list):
            return []
        sender_id = getattr(getattr(sender_channel, "config", None), "agent_id", None)
        targets: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, dict):
                continue
            agent_id = item.get("agent_id")
            name = item.get("name")
            if not isinstance(agent_id, str) or not agent_id.strip() or agent_id == sender_id:
                continue
            if not isinstance(name, str) or not name.strip():
                continue
            app_ids = item.get("app_ids")
            if not isinstance(app_ids, list):
                app_ids = []
            allowed_app_ids = {value for value in app_ids if isinstance(value, str) and value.strip()}
            candidates = [
                (key, channel)
                for key, channel in self._channels.items()
                if key.app_id in allowed_app_ids
                and getattr(getattr(channel, "config", None), "agent_id", None) == agent_id
            ]
            target: dict[str, Any] = {"agent_id": agent_id, "name": name, "app_ids": sorted(allowed_app_ids)}
            if len(candidates) == 1:
                open_id = await self._feishu_bot_open_id(candidates[0][1])
                if open_id:
                    target["open_id"] = open_id
            targets.append(target)
        return targets

    async def _feishu_bot_open_id(self, channel: Any) -> str:
        """Use the connected Bot identity, loading it from Feishu when this process has not stored one."""
        open_id = self._stored_bot_open_id(channel)
        if open_id:
            return open_id
        fetch = getattr(channel, "_fetch_bot_open_id", None)
        if not callable(fetch):
            return ""
        try:
            await asyncio.to_thread(fetch)
        except Exception as exc:
            logger.warning(
                "[ChannelManager] Feishu bot identity unavailable: app_id=%s error_type=%s",
                getattr(getattr(channel, "config", None), "app_id", ""),
                type(exc).__name__,
            )
            return ""
        return self._stored_bot_open_id(channel)

    @staticmethod
    def _stored_bot_open_id(channel: Any) -> str:
        open_id = getattr(getattr(channel, "config", None), "bot_open_id", None)
        return open_id.strip() if isinstance(open_id, str) else ""

    def _try_wire_persistent_group_fanout(self, channel: Any) -> None:
        """Wire the platform-specific JM callback only for explicitly bound apps."""
        if channel.channel_id == ChannelType.DINGTALK.value:
            setter = getattr(channel, "set_persistent_inbound_callback", None)
            callback = getattr(self._message_handler, "handle_persistent_dingtalk_event", None)
        else:
            setter = getattr(channel, "set_persistent_group_fanout_callback", None)
            callback = getattr(self._message_handler, "handle_persistent_feishu_event", None)
        if not callable(setter):
            return
        config = getattr(channel, "config", None)
        agent_id = getattr(config, "agent_id", "")
        if callable(callback) and isinstance(agent_id, str) and agent_id.strip():
            setter(callback)
        else:
            # Personal-only Feishu apps never make an E2A hop for every message.
            setter(None)

    def set_persistent_output_file_resolver(
        self, resolver: Callable[[str, str, int], Path | None | Awaitable[Path | None]],
    ) -> None:
        """Resolve and verify an output file inline or by awaiting the resolver's result."""
        self._output_file_resolver = resolver

    @staticmethod
    def _resolve_app_id(channel: Any) -> str:
        """从 channel 对象提取 app_id，兜底返回 'default'."""
        app_id = getattr(channel, "app_id", None)
        if app_id is None:
            config = getattr(channel, "config", None)
            if config is not None:
                app_id = getattr(config, "app_id", None)
        return app_id or "default"

    def _get_channel_by_id(self, channel_id: str) -> "BaseChannel | None":
        """按 channel_id 返回首个注册实例；逐实例重启不改变该选择。"""
        candidates = [
            (self._channel_order.get(key, 0), channel)
            for key, channel in self._channels.items()
            if key.channel_id == channel_id
        ]
        return min(candidates, key=lambda item: item[0])[1] if candidates else None

    def _personal_feishu_channels(self) -> list["BaseChannel"]:
        return [
            channel for channel in self.get_channels_by_id(ChannelType.FEISHU.value)
            if not str(getattr(getattr(channel, "config", None), "agent_id", "") or "").strip()
        ]

    def _resolve_dispatch_app_id(self, msg: "Message") -> str:
        """解析出站 app_id；缺失时从消息 metadata 的路由身份兜底。

        ``resolve_app_id`` 只读 ``msg.app_id``/``msg.bot_id``。AgentServer 主动
        推送（心跳、工具输出）可能只在 ``metadata`` 里带 app_id/bot_id；不补这
        一步，精确 ``ChannelKey`` 查不到，多实例场景会退化到第一个注册的实例。
        """
        app_id = self._message_handler.resolve_app_id(msg)
        if app_id != "default":
            return app_id
        meta = getattr(msg, "metadata", None)
        if not isinstance(meta, dict):
            return app_id
        return (
            str(meta.get("app_id") or "").strip()
            or str(meta.get("bot_id") or "").strip()
            or app_id
        )

    def mark_channel_restart_pending(self, channel_id: str) -> None:
        """请求在下次 set_conf / set_config 触发配置应用时，无论配置快照是否变化都重启该 channel。"""
        if channel_id:
            self._pending_channel_restart.add(channel_id)

    def pop_channel_restart_pending(self) -> set[str]:
        """取出并重置待强制重启集合（由网关 _apply_channel_config 调用）。"""
        out = set(self._pending_channel_restart)
        self._pending_channel_restart.clear()
        return out

    def _on_channel_message(self, msg: "Message") -> None:
        """Channel on_message 回调：转异步交给 MessageHandler 处理。

        注意: 回调本身保持同步签名，避免旧 Channel 调用方（如飞书 webhook）
        产生 "coroutine was never awaited" 错误。
        """
        if self._callbacks_stopped:
            logger.info(
                "[ChannelManager] 已停止接收回调，丢弃入站消息: id=%s channel_id=%s",
                msg.id, msg.channel_id,
            )
            return
        # feishu_create_time 为飞书服务端在消息创建（用户发送）时刻打的毫秒时间戳，
        # 与本行日志时间（我方收到回调时刻）的差值即"飞书侧创建→我方收到"的投递延迟，
        # 用于排查飞书延迟补推旧消息造成的幽灵 /join、重复通知等问题。
        # 其他 channel 无此字段时为 None，不影响日志。
        metadata = msg.metadata if isinstance(msg.metadata, dict) else {}
        logger.info(
            "[ChannelManager] Channel 消息 -> MessageHandler: id=%s channel_id=%s feishu_create_time=%s",
            msg.id, msg.channel_id, metadata.get("feishu_create_time"),
        )
        if not self._get_channel_by_id(msg.channel_id):
            logger.info(f"[ChannelManager] Channel: {msg.channel_id} closed, cancel this user message.")
            return

        self._spawn_background_task(
            self._message_handler.handle_message(msg),
            name="channel-inbound-message",
        )

    async def _reject_inbound_busy(
        self, msg: "Message", reject: Callable[..., Any],
    ) -> bool:
        """Let the channel tell the client that the inbound queue is full.

        Returns true only when the channel actually accepted the rejection.
        A missing peer or a failed send returns false so the caller can fall
        back to queue backpressure instead of dropping the message.
        """
        try:
            result = reject(
                msg,
                error="系统繁忙，请稍后重试",
                code="SERVER_BUSY",
            )
            if inspect.isawaitable(result):
                result = await result
            return result is not False
        except Exception:  # noqa: BLE001 - rejecting is best-effort
            logger.exception(
                "[ChannelManager] reject busy inbound failed: id=%s channel_id=%s",
                msg.id,
                msg.channel_id,
            )
            return False

    def resolve_channel_key(self, channel: "BaseChannel") -> ChannelKey:
        """按通道对象推导注册键（兼容入口；统一生命周期应显式传入 ChannelKey）。"""
        return ChannelKey(channel.channel_id, self._resolve_app_id(channel))

    def register_channel(self, channel: "BaseChannel") -> None:
        """注册 Channel，并为其注册「收到消息时转发给 MessageHandler」的回调."""
        self.register_channel_by_key(self.resolve_channel_key(channel), channel)

    def register_channel_by_key(self, key: ChannelKey, channel: "BaseChannel") -> None:
        """按显式 ChannelKey 注册 Channel 并接线默认入站回调。"""
        self._register_channel_entry(key, channel, self._on_channel_message)
        logger.info("[ChannelManager] 已注册 Channel: channel_id=%s, 当前共 %d 个", key.channel_id, len(self._channels))

    def _register_channel_entry(
        self,
        key: ChannelKey,
        channel: "BaseChannel",
        on_message: Callable[["Message"], Any],
    ) -> None:
        """写入注册表并统一装配入站、群扇出、事件上报与附件落盘回调。"""
        self._remember_channel_order(key)
        self._channels[key] = channel
        channel.on_message(on_message)
        self._try_wire_persistent_group_fanout(channel)
        self._try_set_event_reporter(channel)
        self._try_wire_file_persist_hook(channel)

    def _remember_channel_order(self, key: ChannelKey) -> None:
        """首次注册时记录顺序；同键重启保留原位置，不追加到末尾。"""
        if key not in self._channel_order:
            self._channel_order[key] = self._next_channel_order
            self._next_channel_order += 1

    def register_channel_with_inbound(
        self,
        channel: "BaseChannel",
        on_message: Callable[["Message"], Any],
        *,
        key: ChannelKey | None = None,
    ) -> None:
        """登记 Channel 并使用自定义入站回调（不替换为默认 _on_channel_message）。"""
        key = key if key is not None else self.resolve_channel_key(channel)
        self._register_channel_entry(key, channel, on_message)

    def _try_wire_file_persist_hook(self, channel: "BaseChannel") -> None:
        """为 IM 通道注入附件落盘钩子（Phase 3：经 E2A 落盘到目标 AgentServer）。

        仅在通道支持 ``set_file_persist_hook`` 且 MessageHandler 持有 AgentServer
        客户端时注入。钩子把下载字节交给目标 AgentServer 落盘到注入目录的
        ``<平台>_files/downloads/``：小附件经 base64 E2A（``IM_FILE_PERSIST``），
        大附件经 E2A 分块上传（``FILE_UPLOAD_CHUNK``）；失败抛错（决策 D6：按
        可重试错误失败整条消息），不回落到 Gateway 本地写盘。
        """
        setter = getattr(channel, "set_file_persist_hook", None)
        if setter is None:
            return
        agent_client = getattr(self._message_handler, "agent_client", None)
        if agent_client is None:
            return
        from agent_gateway.application.client_policies import select_im_attachment_guard_from_client

        # Bind the guard to the same client captured by the persistence hook.
        guard = self._im_attachment_guard
        if guard is None or agent_client is not self._im_attachment_client:
            guard = select_im_attachment_guard_from_client(agent_client)
        # A1g：legacy 单用户也装真 hook（E2A IM_FILE_PERSIST 落 AgentServer
        # 注入目录，server 侧 docstring 明言"Gateway 不再直写"决策 D6）——
        # 本地回落仅为无 AgentServer 上下文的测试场景保留（hook 未注入时）。
        platform = str(getattr(channel, "channel_id", "") or "").strip()
        # 企业飞书多 Bot 使用 ``feishu_enterprise:<bot_key>`` 作为 channel_id；
        # 冒号不能作为 WorkspaceFileAdapter 的目录标识（Windows 也不允许），
        # 统一投影为稳定、安全的用户目录名。
        storage_platform = "".join(
            char if (char.isalnum() or char in "_-") else "_"
            for char in platform.lower()
        ).strip("_") or "im"

        async def _persist_hook(content: Any, category: str, filename: str) -> dict[str, Any]:
            guard()
            import base64 as _base64

            from e2a.message import ReqMethod

            from agent_gateway.routing.agent_http_bridge import (
                E2A_PAYLOAD_MAX_BYTES,
            )
            from agent_gateway.routing.e2a_proxy import fetch_agent_unary

            content_bytes = bytes(content)
            # 传输取舍（方案 §10.5）：超限的 base64 帧会超过内部 WS 8MB 帧限制
            # （PayloadTooBig 会击穿整个 Gateway↔AgentServer 连接），大附件改走
            # E2A 分块上传（2MB/块，每块一个 FILE_UPLOAD_CHUNK）；小附件与文本
            # 内容走 base64 E2A。不使用 HTTP bridge（upload_file_bytes）——其
            # 上传端口推导仅对已启动独立上传监听器的部署有效，单机模式不监听。
            if len(content_bytes) > E2A_PAYLOAD_MAX_BYTES:
                import mimetypes

                from agent_gateway.routing.agent_http_bridge import (
                    upload_file_bytes_via_e2a,
                )

                rel_path = (
                    f"agent/workspace/{storage_platform}_files/downloads/"
                    f"{category}/{filename}"
                )
                ok, payload = await upload_file_bytes_via_e2a(
                    content_bytes,
                    rel_path,
                    agent_client=agent_client,
                    user_id=None,
                    channel_id=platform or "im",
                    session_id=None,
                )
                if not ok:
                    # 决策 D6：上传失败一律按可重试错误抛出，绝不回退到 Gateway
                    # 本地落盘（否则附件会写进 Gateway 部署目录而非目标
                    # AgentServer 的注入目录）。
                    raise RuntimeError(
                        str(payload.get("error") or "im attachment upload failed")
                    )
                # 补全与 IM_FILE_PERSIST 一致的落盘元数据（name 取实际落盘名，
                # 含 AgentServer 侧同名去重后的后缀）。
                from pathlib import Path as _Path

                persisted_name = _Path(str(payload.get("path") or "")).name or filename
                mime_type, _ = mimetypes.guess_type(persisted_name)
                return {
                    "path": str(payload.get("path") or ""),
                    "name": persisted_name,
                    "filename": persisted_name,
                    "size": int(payload.get("size") or len(content_bytes)),
                    "mime_type": mime_type or "application/octet-stream",
                    "platform": platform,
                    "file_category": category,
                }

            ok, payload = await fetch_agent_unary(
                agent_client=agent_client,
                req_method=ReqMethod.IM_FILE_PERSIST,
                params={
                    "platform": storage_platform,
                    "category": category,
                    "filename": filename,
                    "data": _base64.b64encode(content_bytes).decode("ascii"),
                },
                session_id=None,
                user_id=None,
                channel_id=platform or "im",
                label="im.file_persist",
            )
            if not ok:
                raise RuntimeError(str(payload.get("error") or "im.file_persist failed"))
            return payload

        setter(_persist_hook)

    def register_external_channel(self, channel_id: str | ChannelKey, channel: Any) -> None:
        """登记一个已由外部完成入站装配的 channel 实例。"""
        if isinstance(channel_id, ChannelKey):
            key = channel_id
        else:
            key = ChannelKey(channel_id, self._resolve_app_id(channel))
        self._remember_channel_order(key)
        self._channels[key] = channel

    async def deliver_to_message_handler(self, msg: "Message") -> None:
        """将消息交给 MessageHandler（供自定义入站路径使用）。

        Web/TUI 走这条路径而不是 ``_on_channel_message``。入站队列满时，
        支持 ``reject_inbound`` 的通道（目前是 Web）直接回 ``SERVER_BUSY``；
        其他通道继续走 ``handle_message``，在队列上形成背压而不丢消息。
        """
        queue_full = getattr(self._message_handler, "is_user_queue_full", None)
        if callable(queue_full) and queue_full():
            if not self._inbound_busy:
                logger.warning(
                    "[ChannelManager] inbound queue full: channel_id=%s",
                    msg.channel_id,
                )
                self._inbound_busy = True
            else:
                logger.debug(
                    "[ChannelManager] inbound queue still full: id=%s channel_id=%s",
                    msg.id,
                    msg.channel_id,
                )
            channel = self._get_channel_by_id(msg.channel_id)
            # 可选能力适配：``reject_inbound`` 只有交互式通道（当前为 Web）实现，
            # 且这些通道都是单实例，按 channel_id 取首个实例即可精确回执；
            # 多实例族（IM）不实现该能力，继续在队列上背压而不丢消息。
            reject = getattr(channel, "reject_inbound", None)
            if callable(reject) and await self._reject_inbound_busy(msg, reject):
                return
            # No channel-level busy response (IM, or Web peer already gone):
            # keep the message and apply real backpressure in handle_message.
        elif self._inbound_busy:
            logger.info("[ChannelManager] inbound queue recovered")
            self._inbound_busy = False
        await self._message_handler.handle_message(msg)

    # ── Channel 连接事件 ──

    def subscribe_channel_events(
        self,
        callback: Callable[[ChannelEvent], Awaitable[None]],
    ) -> None:
        """订阅 Channel 连接事件（connected / disconnected）。"""
        self._channel_event_callbacks.append(callback)

    def report_channel_event(
        self,
        event_type: str,
        channel_type: str,
        user_id: str,
        trace_context: dict[str, str] | None = None,
    ) -> None:
        """上报 Channel 连接事件，通知所有订阅者。"""
        if self._callbacks_stopped:
            logger.debug(
                "[ChannelManager] 已停止接收回调，丢弃连接事件: event_type=%s channel_type=%s",
                event_type, channel_type,
            )
            return
        event = ChannelEvent(
            event_type=event_type,
            channel_type=channel_type,
            user_id=user_id,
            trace_context={
                str(key): str(value)
                for key, value in dict(trace_context or {}).items()
            },
        )
        for cb in self._channel_event_callbacks:
            self._spawn_background_task(
                cb(event),
                name="channel-event-callback",
            )

    def _spawn_background_task(
        self, coro: Any, *, name: str | None = None,
    ) -> asyncio.Task | None:
        """Retain callback work until shutdown, rejecting work after stop."""
        if self._callbacks_stopped:
            # 事件订阅契约只保证 Awaitable，非协程 awaitable 没有 close()。
            if inspect.iscoroutine(coro):
                coro.close()
            return None
        task = asyncio.create_task(coro, name=name)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def _drain_background_tasks(self) -> None:
        while self._background_tasks:
            tasks = tuple(self._background_tasks)
            for task in tasks:
                if not task.done():
                    task.cancel()
            done, pending = await asyncio.wait(tasks, timeout=_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS)
            self._background_tasks.difference_update(done)
            # 取走已结束任务的异常，避免 "Task exception was never retrieved"。
            await asyncio.gather(*done, return_exceptions=True)
            if pending:
                # 未响应取消的回调继续登记（保留强引用），下次停机再收尾。
                logger.warning(
                    "[ChannelManager] %d 个回调任务未在 %ss 内结束，保留登记并继续停机: %s",
                    len(pending), _BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS,
                    sorted(task.get_name() for task in pending),
                )
                return

    def _try_set_event_reporter(self, channel: Any) -> None:
        """若 channel 支持 set_channel_event_reporter，则注入上报回调。"""
        setter = getattr(channel, "set_channel_event_reporter", None)
        if callable(setter):
            setter(self.report_channel_event)

    def unregister_channel(self, channel_id: str | ChannelKey) -> None:
        """注销指定 Channel."""
        if isinstance(channel_id, ChannelKey):
            self._channels.pop(channel_id, None)
        else:
            keys_to_remove = [k for k in self._channels if k.channel_id == channel_id]
            for k in keys_to_remove:
                del self._channels[k]
        logger.info("[ChannelManager] 已注销 Channel: channel_id=%s", channel_id)

    def get_channel(self, channel_id: str | ChannelKey) -> "BaseChannel | None":
        """根据 channel_id（字符串）或 ChannelKey 获取 Channel。"""
        if isinstance(channel_id, ChannelKey):
            return self._channels.get(channel_id)
        return self._get_channel_by_id(channel_id)

    def get_by_key(self, channel_key: ChannelKey) -> "BaseChannel | None":
        """按 ChannelKey 精确查找 Channel。"""
        return self._channels.get(channel_key)

    def pop_channels_by_id(self, channel_id: str) -> list["BaseChannel"]:
        """弹出并返回所有匹配 channel_id 的 Channel 实例（多应用场景下同一 channel_id 对应多个 app）。

        先于 _stop_channel / unregister_channel 取出实例，避免后者批量删除字典后
        后续按 key 访问抛 KeyError。
        """
        keys = [k for k in self._channels if k.channel_id == channel_id]
        out: list["BaseChannel"] = []
        for k in keys:
            ch = self._channels.pop(k, None)
            if ch is not None:
                out.append(ch)
        return out

    def get_channels_by_id(self, channel_id: str) -> list["BaseChannel"]:
        """返回所有匹配 channel_id 的 Channel 实例（只读，不删除）。

        多应用场景下同一 channel_id（如 "feishu"）对应多个 app 实例，
        _get_channel_by_id 只返回第一个，此方法返回全部，供 fan-out 使用。
        """
        return [
            channel
            for key, channel in sorted(
                self._channels.items(), key=lambda item: self._channel_order.get(item[0], 0),
            )
            if key.channel_id == channel_id
        ]

    @property
    def enabled_channels(self) -> list[str]:
        """当前已注册的 Channel 标识（channel_id 字符串）列表，按首次注册顺序。"""
        return [
            key.channel_id
            for key in sorted(self._channels, key=lambda key: self._channel_order.get(key, 0))
        ]

    # ----- 配置管理接口 -----

    def get_conf(self, channel_id: str) -> dict[str, Any]:
        """返回指定 channel_id 的配置浅拷贝；不存在则返回空 dict."""
        conf = self._config.get(channel_id)
        return dict(conf) if isinstance(conf, dict) else {}

    def get_conf_section(self, channel_id: str) -> dict[str, Any] | None:
        """返回指定 channel_id 的配置浅拷贝；该族未出现在配置中时返回 None。

        与 get_conf 的区别：get_conf 用空 dict 兜底，无法区分“未配置”与“空段”，
        而 wechat/whatsapp 等族会把空段判为启用，装配方需要按“未配置”停用。
        """
        conf = self._config.get(channel_id)
        return dict(conf) if isinstance(conf, dict) else None

    def get_conf_revision(self, channel_id: str) -> int:
        """Return the revision of configuration writes for one channel."""
        return self._conf_revisions.get(channel_id, 0)

    async def set_conf(self, channel_id: str, new_conf: dict[str, Any]) -> None:
        """更新指定 channel_id 的配置，并在必要时触发重新实例化回调.

        内部仍维护完整的 Channel 配置字典，并将其整体传给 on_config_updated，
        以兼容现有回调实现（如根据 channels.feishu 重建 FeishuChannel）。
        """
        self._conf_revisions[channel_id] = self.get_conf_revision(channel_id) + 1
        merged = dict(self._config)
        merged[channel_id] = dict(new_conf or {})
        try:
            await self._apply_config(merged, {channel_id})
        except Exception:
            self.mark_channel_restart_pending(channel_id)
            raise

    async def set_config(self, new_conf: dict[str, Any]) -> None:
        """兼容保留：整体替换配置的旧接口（不推荐新调用方使用）."""
        replacement = dict(new_conf or {})
        keys = self._config.keys() | replacement.keys()
        for channel_id in keys:
            if isinstance(channel_id, str):
                self._conf_revisions[channel_id] = self.get_conf_revision(channel_id) + 1
        # A full replacement also confirms omissions hidden by an earlier pending removal.
        await self._apply_config(replacement, keys | self._conf_rollbacks.keys())

    async def _apply_config(self, replacement: dict[str, Any], keys: set[str]) -> None:
        writes = {key: _SectionRollback(self._config.get(key, _MISSING_SECTION)) for key in keys}
        for key, write in writes.items():
            self._conf_rollbacks.setdefault(key, []).append(write)
        self._config = replacement
        failed = False
        try:
            if self._on_config_updated is not None:
                await self._on_config_updated(replacement)
        except Exception:
            failed = True
            raise
        finally:
            # Cancellation still propagates without undoing the published configuration.
            self._finish_config_writes(writes, failed=failed)

    def _finish_config_writes(self, writes: dict[str, _SectionRollback], *, failed: bool) -> None:
        restored = dict(self._config) if failed else None
        for key, write in writes.items():
            pending = self._conf_rollbacks.get(key)
            if not pending or write not in pending:
                continue  # A newer write already committed this section.
            index = pending.index(write)
            if restored is None:
                del pending[:index + 1]
            elif index + 1 < len(pending):
                # If the next write also fails, it must not restore a rejected value.
                pending[index + 1].previous = write.previous
                del pending[index]
            else:
                pending.pop()
                if write.previous is _MISSING_SECTION:
                    restored.pop(key, None)
                else:
                    restored[key] = write.previous
            if not pending:
                del self._conf_rollbacks[key]
        if restored is not None:
            self._config = restored

    def commit_conf_snapshot(self, sections: dict[str, Any]) -> dict[str, int]:
        """提交局部配置快照与单调 revision，不触发 on_config_updated 回调。

        供统一挂载循环在自行驱动按族 reconcile 的启动/重试路径中同步可见配置；
        返回各键提交后的新 revision，供后续并发写或重试失效判断使用。
        """
        merged = dict(self._config)
        revisions: dict[str, int] = {}
        for key, section in sections.items():
            merged[key] = dict(section) if isinstance(section, dict) else {}
            self._conf_revisions[key] = self.get_conf_revision(key) + 1
            revisions[key] = self._conf_revisions[key]
        self._config = merged
        for key in revisions:
            self._conf_rollbacks.pop(key, None)
        return revisions

    def set_config_callback(
        self,
        callback: Callable[[dict[str, Any]], Awaitable[None]] | None,
    ) -> None:
        """设置在配置更新时触发的回调，用于由外部实现具体的 Channel 重新实例化逻辑."""
        self._on_config_updated = callback

    async def _dispatch_robot_messages(self) -> None:
        # This long-lived consumer must not inherit its creator's request.
        with bind_request_trace(None):
            await self._dispatch_robot_messages_impl()

    async def _dispatch_robot_messages_impl(self) -> None:
        """出队派发循环：从 MessageHandler 消费 robot_messages，按 channel_id 投递到对应 Channel.

        V2: 支持通过 metadata.fan_out_targets 进行 team 模式多目标分发。
        """
        from agent_gateway.routing.session_sharing import dispatch_to_session

        # 仅当 MessageHandler 提供 consume_robot_messages 时才能派发
        consume = getattr(self._message_handler, "consume_robot_messages", None)
        if not callable(consume):
            logger.warning("MessageHandler has no consume_robot_messages, robot_messages dispatch skipped")
            return
        while self._running:
            msg = None
            trace_scope = None
            delivery_reason = ""
            try:
                msg = await consume(timeout=1.0)
                if msg is None:
                    continue

                trace_scope = bind_message_trace(msg)
                trace_scope.__enter__()

                # payload event_type 供下方 _inject_file_delivery_fanout 判断文件/媒体注入
                _pl = getattr(msg, "payload", None) or {}
                _et = _pl.get("event_type", "") if isinstance(_pl, dict) else ""

                # ── 文件/媒体消息跨 channel 投递注入 ──
                # chat.file / chat.media 默认只投递到发起 channel（msg.channel_id），
                # team 模式下已 /join 的其他 channel（如飞书）收不到。这里在进入
                # fan_out 分发前，依据 SessionSharingRegistry 自动补齐 fan_out_targets，
                # 使文件按发起者定向投递（自动模式 last-originator 精确到人，无则回退 godview），或 send_file_targets 指定的目标。
                # helper 会按需写入 msg.metadata["fan_out_targets"]，下方既有逻辑随之分发。
                await self._inject_file_delivery_fanout(msg, _et)

                # ── V2: fan_out_targets 分发 ──
                fan_out_raw = None
                if isinstance(msg.metadata, dict):
                    fan_out_raw = msg.metadata.get("fan_out_targets")
                if fan_out_raw:
                    # 阶段3: 派发循环 isinstance 取用——本进程内产出的 fan_out_targets
                    # 直接挂完整 LogicalTarget 对象（join_exit_handlers 等），跳过
                    # dict→LogicalTarget 重建；跨进程 E2A 过来的仍是 dict，按 dict 重建。
                    from agent_gateway.routing.session_sharing import LogicalTarget
                    fan_out: list[LogicalTarget] = []
                    for item in fan_out_raw:
                        if isinstance(item, LogicalTarget):
                            fan_out.append(item)
                        elif isinstance(item, dict):
                            fan_out.append(LogicalTarget(
                                intent=item.get("intent", "mention"),
                                mention_all=bool(item.get("mention_all", False)),
                                member_names=tuple(item.get("member_names", ())),
                                speaker=item.get("speaker"),
                            ))
                    if fan_out:
                        registry = self._message_handler.get_session_sharing_registry()
                        delivered = 0
                        try:
                            delivered = await asyncio.wait_for(
                                dispatch_to_session(
                                    msg, msg.session_id or "", fan_out, self, registry,
                                ),
                                timeout=15.0,
                            )
                        except asyncio.TimeoutError:
                            delivery_reason = _DELIVERY_FAILED
                            logger.error(
                                "[ChannelManager] dispatch_to_session timed out after 15s:"
                                " session=%s id=%s — skipping to unblock dispatch loop",
                                msg.session_id, msg.id,
                            )
                            continue
                        except Exception:
                            delivery_reason = _DELIVERY_FAILED
                            logger.exception(
                                "[ChannelManager] dispatch_to_session failed:"
                                " session=%s id=%s",
                                msg.session_id, msg.id,
                            )
                            continue
                        if not self._fanout_needs_origin_fallback(fan_out, delivered):
                            continue
                        # 广播目标没有一个成功送达：继续落到下方常规 channel
                        # 投递，由 channel 按 metadata.ws_id / session_id 回给发起
                        # 连接。否则这条流的所有终态帧都会被静默丢弃，客户端卡死。
                        log = (
                            logger.warning
                            if self._should_warn_fanout_fallback(msg.session_id or "")
                            else logger.debug
                        )
                        log(
                            "[ChannelManager] fan_out delivered to no receiver, falling back to "
                            "origin connection: session=%s id=%s event_type=%s",
                            msg.session_id, msg.id, _et,
                        )

                # ── 飞书 cron 推送 / 心跳 relay fan-out：个人渠道 app 各自投递（各用各的 last_*）。
                # 仅普通飞书（channel_id == "feishu"）：多 app 共享同一 channel_id，精确路由只到创建 app
                # （cron-push 的 app_id）或第一个实例（心跳 relay 无 app_id → resolve_app_id='default'），
                # 其余 app 收不到。fan-out 前清掉 metadata 里创建 app 的 feishu_chat_id，使各 app 走
                # _extract_receive_info 回退链第 3 档（各 app 自己的 last_*）。
                # ── 企业飞书（feishu_enterprise:<app_id>）不进此分支：一 channel_id 一 bot 无需 fan-out，
                # 且其 cron 推送的 feishu_chat_id 是创建任务时绑定的特定群（来自 routing_sid 的
                # feishu::chat_id::bot_id::...，见 scheduler._push_to_targets），清掉会误投到 last_* 的群。
                from agent_gateway.routing.outbound_policy import is_feishu_family_fanout

                if is_feishu_family_fanout(msg):
                    targets = self._personal_feishu_channels()
                    if not targets:
                        delivery_reason = "no_channel"
                        logger.warning(
                            "[ChannelManager] 飞书 fan-out: 无 channel channel_id=%s id=%s",
                            msg.channel_id, getattr(msg, "id", ""),
                        )
                        continue
                    # 清掉创建 app 的平台身份，让每个 app 各走自己的 last_*
                    fanout_meta = dict(getattr(msg, "metadata", None) or {})
                    for _k in (
                        "feishu_chat_id", "feishu_open_id",
                        "reply_candidate_feishu_open_id", "reply_feishu_open_id",
                        "reply_candidate_reason", "reply_target_name",
                    ):
                        fanout_meta.pop(_k, None)
                    fanout_msg = dataclasses.replace(msg, metadata=fanout_meta)
                    attach_message_trace(fanout_msg, get_message_trace(msg))
                    logger.info(
                        "[ChannelManager] 飞书 fan-out: channel_id=%s targets=%d id=%s",
                        msg.channel_id, len(targets), getattr(msg, "id", ""),
                    )
                    for ch in targets:
                        try:
                            await ch.send(fanout_msg)
                        except Exception as e:
                            delivery_reason = _DELIVERY_FAILED
                            logger.error(
                                "[ChannelManager] 飞书 fan-out 投递失败: channel_id=%s app=%s id=%s: %s",
                                msg.channel_id, getattr(ch, "app_id", "?"),
                                getattr(msg, "id", ""), e, exc_info=True,
                            )
                    continue

                # ── 兜底：旧单 channel 投递（非 team 模式）──
                # V2: 优先按 ChannelKey 精确路由（多应用场景下同一 channel_id 对应多个 app）
                channel = None
                app_id = self._resolve_dispatch_app_id(msg)
                if app_id:
                    channel = self.get_by_key(ChannelKey(msg.channel_id, app_id))
                    if channel is not None:
                        logger.debug(
                            "[ChannelManager] 精确路由 ChannelKey(%s, %s) -> %s",
                            msg.channel_id, app_id, getattr(channel, "channel_id", type(channel).__name__),
                        )
                if channel is None and msg.channel_id == ChannelType.FEISHU.value:
                    personal = self._personal_feishu_channels()
                    default_id = next((
                        app.get("app_id")
                        for app in self.get_conf("feishu").get("apps", [])
                        if app.get("is_default")
                    ), None)
                    channel = next(
                        (app for app in personal if self._resolve_app_id(app) == default_id),
                        personal[0] if personal else None,
                    )
                elif channel is None and msg.channel_id != ChannelType.DINGTALK.value:
                    # Multiple DingTalk apps share the channel ID; only the exact key is safe.
                    channel = self._get_channel_by_id(msg.channel_id)
                # 出站派发节点：定位"队列堆积/前端无输出"时，开启 DEBUG 可确认 chunk 是否
                # 被消费、命中哪个 channel 实例（tui 走 GatewayServer、web 走 WebChannel）。
                # 流式回复每个片段都会走到这里，INFO 级别下逐片段写日志的开销不可忽视。
                logger.debug(
                    "[ChannelManager] dispatch robot_messages: channel_id=%s id=%s"
                    " event_type=%s session_id=%s app_id=%s channel=%s channel_type=%s",
                    msg.channel_id, msg.id, _et, getattr(msg, "session_id", None),
                    app_id, bool(channel), type(channel).__name__ if channel else None,
                )
                if channel:
                    try:
                        await channel.send(msg)
                        payload = msg.payload if isinstance(msg.payload, dict) else {}
                        event_type = str(payload.get("event_type") or "").strip()
                        if event_type.startswith("a4p."):
                            logger.info(
                                "[ChannelManager] A4P robot_message delivered: channel_id=%s id=%s event_type=%s",
                                msg.channel_id,
                                msg.id,
                                event_type,
                            )
                    except Exception as e:
                        delivery_reason = _DELIVERY_FAILED
                        logger.error("send to channel %s: %s", msg.channel_id, e, exc_info=True)
                        if msg.id and msg.id.startswith("cron-push-"):
                            await self._notify_cron_delivery_error(msg, e)
                else:
                    delivery_reason = "no_channel"
                    logger.warning(
                        "[ChannelManager] 未找到 Channel，丢弃 robot_messages: channel_id=%s id=%s",
                        msg.channel_id, msg.id,
                    )
            except asyncio.CancelledError:
                delivery_reason = "delivery_cancelled"
                break
            except Exception:
                delivery_reason = _DELIVERY_FAILED
                logger.exception(
                    "[ChannelManager] dispatch loop iteration error (continuing): id=%s channel_id=%s",
                    getattr(msg, "id", None), getattr(msg, "channel_id", None),
                )
                continue
            finally:
                if msg is not None:
                    release_response_trace(msg, reason=delivery_reason)
                if trace_scope is not None:
                    trace_scope.__exit__(None, None, None)

    async def _notify_cron_delivery_error(self, original_msg: "Message", error: Exception) -> None:
        """推送失败时，通过 web channel 发送 chat.error 通知前端。"""
        from e2a.message import EventType, Message

        cron_info = (original_msg.payload or {}).get("cron", {})
        job_name = cron_info.get("job_name", "")
        error_text = f"定时任务「{job_name}」推送到 {original_msg.channel_id} 失败：{error}"
        error_msg = Message(
            id=f"cron-delivery-error-{original_msg.id}",
            type="event",
            channel_id="web",
            session_id=original_msg.session_id,
            params={},
            timestamp=time.time(),
            ok=False,
            payload={"event_type": "chat.error", "error": error_text},
            event_type=EventType.CHAT_ERROR,
        )
        web_channel = self._get_channel_by_id("web")
        if web_channel:
            try:
                await web_channel.send(error_msg)
            except Exception:
                logger.warning("[ChannelManager] 发送 cron 推送失败通知到 web 也失败了")

    @staticmethod
    def _fanout_needs_origin_fallback(fan_out: list, delivered: int) -> bool:
        """广播目标一个接收者都没成功送达时，是否回退给发起连接。

        返回 True 仅当 fan_out 含 godview（会话广播）目标，且成功投递容器数为 0。
        这里的 0 涵盖三种情况：没有订阅者、订阅对应的 channel 已缺失、channel
        send 超时或抛异常。

        godview 无订阅通常意味着观察者登记缺失（例如 web 首次 chat.send 未带
        mode，Gateway 因此没有为该连接注册 GodView）。此时静默丢弃会吞掉整条流
        的 chat.delta / chat.final / chat.processing_status(false)，发起请求的
        连接永远等不到终态。回退后由 channel 按 metadata.ws_id / session_id
        投给发起连接，保证"发了消息的人一定能收到回复"。

        mention / private 目标找不到席位是正常语义（未认领成员），不回退，
        避免把定向消息广播给发起者。
        """
        if delivered:
            return False
        return any(str(getattr(target, "intent", "")) == "godview" for target in fan_out)

    def _should_warn_fanout_fallback(self, session_id: str) -> bool:
        """回退告警按 session 限流。

        流式 chunk 每帧都会走到回退分支，逐帧 warning 会刷屏；同一 session
        在限流窗口内只记一条 warning，其余降为 debug。
        """
        now = time.monotonic()
        last = self._fanout_fallback_warned_at.get(session_id)
        if last is not None and now - last < _FANOUT_FALLBACK_LOG_INTERVAL_SECONDS:
            return False
        self._fanout_fallback_warned_at[session_id] = now
        # 防止长跑进程里 session 只增不减。
        if len(self._fanout_fallback_warned_at) > 1024:
            cutoff = now - _FANOUT_FALLBACK_LOG_INTERVAL_SECONDS
            for sid, ts in list(self._fanout_fallback_warned_at.items()):
                if ts < cutoff:
                    del self._fanout_fallback_warned_at[sid]
        return True

    async def _inject_file_delivery_fanout(self, msg: "Message", event_type_str: str) -> list | None:
        """为 chat.file / chat.media 自动注入 fan_out_targets，实现跨 channel 文件投递。

        背景：send_file_to_user 产出的 chat.file 默认只投递到发起 channel（msg.channel_id），
        team 模式下已 /join 的其他 channel（如飞书/xiaoyi）收不到。本方法在 dispatch 进入
        fan_out 分发前，依据 SessionSharingRegistry 补齐投递目标：

        - 若 msg.metadata 已含 fan_out_targets（上游显式指定）→ 不干预。
        - 若 msg.metadata 含 send_file_targets（工具显式指定目标 channel/席位）→
          按目标反查 Registry 的 *人类成员* 订阅（排除 GodView，避免 godview 全量广播泄漏到
          其他 channel），构造 mention 目标；无匹配则回退 godview。
        - 否则（自动模式）→ 发起者优先定向：按 session_id 反查最近一次人类发起者
          (last-originator) 构造 mention 目标，精确定向到该席位（多 app 不互窜）；
          无发起者（web 发起 / 无人类 /join / 并发覆盖到另一 human）→ 仅 godview
          （不误投 feishu 等 IM channel）。

        非文件类事件、或 Registry 无订阅时返回 None（回退到单 channel 兜底，避免破坏纯 web 会话）。
        """
        if event_type_str not in ("chat.file", "chat.media"):
            return None
        if not isinstance(msg.metadata, dict):
            return None
        if msg.metadata.get("fan_out_targets"):
            # 上游已显式指定，保留原样
            return msg.metadata["fan_out_targets"]
        sid = msg.session_id or ""
        if not sid:
            return None
        try:
            registry = self._message_handler.get_session_sharing_registry()
        except Exception:
            return None
        all_subs = registry.lookup_all(sid) if registry else []
        if not all_subs:
            # 非团队/无订阅：保持单 channel 兜底，避免破坏纯 web 会话
            return None

        _godview_tgt = {"intent": "godview", "mention_all": False, "member_names": [], "speaker": None}

        targets_hint = msg.metadata.get("send_file_targets")
        if isinstance(targets_hint, str):
            targets_hint = [targets_hint]
        if targets_hint and isinstance(targets_hint, list):
            # 显式目标：按 channel_id 或 member_name 反查 *人类成员* 订阅，构造 mention 定向。
            # 不追加 godview intent——godview intent 在 dispatch 层为全 session 广播
            # （lookup_member("GodView") 返回所有 channel 的 godview 订阅），一旦追加会把
            # 文件投给未被点名的 godview（如传 ["feishu"] 却顺带发给 web godview）。故显式
            # 目标只走 mention 精确定向：点名谁、谁收；未点名的 channel 不收。
            # 无人类席位匹配（如只传 ["web"] 而 web 仅有 godview 订阅）→ 回退 godview。
            wanted = {str(x).strip() for x in targets_hint if str(x).strip()}
            matched_names: list[str] = []
            for sub in all_subs:
                if sub.is_godview:
                    continue
                if sub.member_name in wanted or sub.routing_key.channel_id in wanted:
                    if sub.member_name and sub.member_name not in matched_names:
                        matched_names.append(sub.member_name)
            if matched_names:
                fan_out = [_build_mention_target(matched_names)]
            else:
                logger.info(
                    "[ChannelManager] file dispatch: send_file_targets=%s 无匹配人类成员订阅，回退 godview",
                    wanted,
                )
                fan_out = [_godview_tgt]
        else:
            # 自动模式（无显式目标）→ 发起者优先。
            # team 模式下一个 session 复用同一流式任务，file msg 不携带发起者 member_name
            # （rid 固定为建会话那轮）。此处按 session_id 反查最近一次人类发起者兜底：
            # - 有 last-originator → 定向到该席位（多 app 不互窜）。
            # - 无（web 发起 / 无人类 /join / 并发覆盖到另一 human）→ 仅 godview（不误投 feishu）。
            last_origin = self._message_handler.get_session_last_originator(sid)
            target_members = [last_origin[1]] if last_origin else []
            if target_members:
                fan_out = [_build_mention_target(target_members)]
            else:
                fan_out = [_godview_tgt]

        msg.metadata["fan_out_targets"] = fan_out
        logger.info(
            "[ChannelManager] file dispatch: inject fan_out=%s session=%s id=%s origin_channel=%s",
            fan_out, sid, getattr(msg, "id", ""), msg.channel_id,
        )
        return fan_out

    async def start_dispatch(self) -> None:
        """启动出队派发任务（消费 MessageHandler.robot_messages 并发送到各 Channel）."""
        self._callbacks_stopped = False
        if self._dispatch_task is not None:
            return
        self._running = True
        set_stopped = getattr(self._message_handler, "_set_trace_dispatch_stopped", None)
        if callable(set_stopped):
            set_stopped(False)
        self._dispatch_task = asyncio.create_task(self._dispatch_robot_messages())
        logger.info("[ChannelManager] 出队派发循环已启动 (robot_messages -> Channel.send)")

    async def stop_dispatch(self) -> None:
        """停止出队派发任务."""
        self._callbacks_stopped = True
        self._running = False
        set_stopped = getattr(self._message_handler, "_set_trace_dispatch_stopped", None)
        if callable(set_stopped):
            set_stopped(True)
        try:
            if self._dispatch_task is not None:
                self._dispatch_task.cancel()
                try:
                    await self._dispatch_task
                except asyncio.CancelledError:
                    pass
        finally:
            # 派发任务异常结束或本协程被取消时，回调收尾与 trace 释放仍要执行。
            self._dispatch_task = None
            try:
                await self._drain_background_tasks()
            finally:
                release_queued_message_traces(getattr(self._message_handler, "_robot_messages", None))
                logger.info("[ChannelManager] 出队派发循环已停止")
