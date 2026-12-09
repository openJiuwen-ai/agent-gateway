# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

import asyncio
import concurrent.futures
import html
import json
import logging
import math
import os
import re
import threading
import time
import types
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Callable

import requests
from e2a.message import EventType, Message, ReqMethod
from pydantic import BaseModel, Field

from agent_gateway.channel_manager.base import (
    BaseChannel,
    RobotMessageRouter,
    is_web_only_telemetry_event,
)
from agent_gateway.channel_manager.im_platforms.errors import (
    AttachmentPersistError,
)
from agent_gateway.channel_manager.im_platforms.inbound_dispatch import dispatch_inbound_message
from agent_gateway.channel_manager.im_platforms.group_ack import (
    DEFAULT_GROUP_ACK,
    generate_group_ack_text,
    normalize_group_ack_text,
)
from agent_gateway.channel_manager.im_platforms.inbound_pipeline import (
    InboundAdmission,
    build_inbound_message,
)
from agent_gateway.channel_manager.im_platforms.message_dedup import MessageDeduplicator
from agent_gateway.channel_manager.im_platforms.feishu.feishu_file_service import (
    FeishuFileService,
    is_audio_file,
    is_image_file,
    is_video_file,
)
from agent_gateway.common.delivery_dedup import (
    DeliveryDedup,
    FRAME_DELIVERY_BUDGET_SECONDS,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_streaming_card import (
    CardKitError,
    FeishuCardKitClient,
    FeishuStreamingSession,
)
from agent_gateway.channel_manager.im_platforms.platform_adapter.message import MessageStore
from agent_gateway.channel_manager.im_platforms.workspace_files import resolve_workspace_files
from agent_gateway.common.mode_matrix import is_team_mode
from agent_gateway.routing.keys import DeliveryTarget
from agent_gateway.routing.session_sharing import RoutingTarget

from agent_gateway.channel_manager.persistent_events import FeishuInboundEvent, InboundDisposition

logger = logging.getLogger(__name__)
#: 配置面板为飞书 app 写入的历史“放行所有”值。
_FEISHU_ALLOW_ALL_SENTINELS = frozenset({"0.0.0.0/0", "::/0"})
_WORKSPACE_FILE_NAME_PATTERN = re.compile(
    r"""['"'《]([^'"'》\n]+\."""
    r"""(?:docx?|xlsx?|pptx?|pdf|csv|txt|md|zip|tar|gz|"""
    r"""png|jpg|jpeg|gif|mp3|mp4|wav|opus))['"'》]""",
    re.IGNORECASE,
)  # noqa: E501


@lru_cache(maxsize=16)
def _workspace_path_pattern(workspace_dir: str) -> re.Pattern[str]:
    return re.compile(re.escape(workspace_dir) + r"[^\s\[\]\"']+\.\w+")

# P1 回显防护（2026-11-06 判例：steering 输入原文被当机器人回复复读）。
# IM 非可视控制事件与未识别事件不得投递；已知可投递事件走白名单。
_IM_UNDELIVERABLE = frozenset({"chat.input_received", "chat.output_phase"})
_IM_DELIVERABLE = frozenset({
    "chat.delta", "chat.final", "chat.error", "chat.interrupt_result",
    "chat.processing_status", "chat.tool_call", "chat.tool_result",
    "chat.tool_update", "chat.subtask_update", "chat.subagent_activity",
    "chat.message_updated", "chat.retract", "chat.symphony_status",
    "todo.updated", "goal.snapshot", "goal.updated", "runtime.accepted",
    "execution.error", "chat.ask_user_question", "plan.approval_required",
    "chat.session_result", "cron.response", "health_check.relay",
    "heartbeat.relay", "team.error",
})
# 白名单臂只拦「未识别」名（round-k/l P2）：payload 形态（event_type=None＋
# payload.event_type）的已知枚举事件（chat.file/chat.media/team.message 等合法
# 可投递值，含 ensure_gateway_event_types 运行期注入成员）放行交下游处置，
# 守卫不吞合法事件——成员集合必须**调用时动态求值**，不得用导入期快照。

# P1 守卫二误杀降级策略（atomgit gw49-2）：最小长度以下不判回声（短确认语「好的」
# 「继续」等正常回复不被整轮吞掉）；入站记录带时间戳，仅窗口内的记录参与比对
# （过期即淘汰，误杀窗口有界）；命中即消费该条记录（后续合法同文回复放行）。
# 评审意见（mingo007 2026-12-08 23:58）：最近终帧指纹容量按「请求号×目标」复合
# 条目计——总量上限沿用 256，单请求号目标数上限 32 防单键膨胀。
_P2_FINGERPRINT_MAX_ENTRIES = 256
_P2_FINGERPRINT_TARGETS_PER_KEY = 32
_ECHO_MIN_CHARS = 6
# 评审意见（12-09 00:13 轮）：长正文被回声守卫整条拦下时，用户侧会「什么都没看到」——
# 达到本门槛的正文命中回声后补一条降级提示，短句仍静默（防复读刷屏反向复活）。
_ECHO_NOTICE_MIN_CHARS = 200
_ECHO_NOTICE_TEXT = "回复内容与你发送的消息完全一致，已省略重复展示。"
_ECHO_WINDOW_SECONDS = 300.0
_ECHO_SESSION_CAP = 200


class _FeishuWebSocketLogHandler(logging.Handler):
    """Forward this channel's Lark SDK connection state into Gateway logs."""

    def __init__(self, channel: "FeishuChannel", thread_id: int):
        super().__init__()
        self._channel = channel
        self._thread_id = thread_id

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self._thread_id:
            return

        message = record.getMessage()
        app_id = self._channel.config.app_id
        if message.startswith("connected to "):
            if not self._channel._websocket_connected.is_set():
                self._channel._websocket_connected.set()
                logger.info("飞书 WebSocket 握手成功 app_id=%s", app_id)
        elif message.startswith("connect failed, err:"):
            self._channel._websocket_connected.clear()
            logger.error("飞书 WebSocket 连接失败 app_id=%s；SDK 错误详情请查看标准输出", app_id)
        elif message.startswith(("receive message loop exit, err:", "disconnected to ")):
            self._channel._websocket_connected.clear()
            logger.warning("飞书 WebSocket 连接已断开 app_id=%s，SDK 将尝试重连", app_id)
        elif message.startswith("trying to reconnect"):
            logger.info("飞书 WebSocket 正在重连 app_id=%s", app_id)


class FeishuConfig(BaseModel):
    """飞书通道配置模型，使用WebSocket长连接接收消息。"""

    enabled: bool = False  # 是否启用飞书通道
    app_id: str = ""  # 飞书开放平台的应用ID
    agent_id: str = ""
    app_secret: str = ""  # 飞书开放平台的应用密钥
    encrypt_key: str = ""  # 事件订阅的加密密钥（可选）
    verification_token: str = ""  # 事件订阅的验证令牌（可选）
    allow_from: list[str] = Field(default_factory=list)  # 允许的用户的open_id列表
    enable_streaming: bool = True  # 是否开启流式/过程消息下发
    chat_id: str = ""  # 可选：固定推送目标 chat_id（群聊 oc_xxx 或个人 open_id）
    channel_id: str = "feishu"  # ChannelManager 路由键，支持多实例
    bot_key: str = ""  # 企业飞书多 bot 配置键（仅 feishu_enterprise 使用）
    # 飞书开放平台 API 域名前缀（由 app_gateway 从 config.yaml 加载并兜底，此处不硬编码默认值）
    api_base: str = ""
    # 收消息时写入 config.yaml，用于无 metadata 时的回发兜底（与 session_id 解耦）
    last_chat_id: str = ""
    last_open_id: str = ""
    bot_open_id: str = ""  # 运行时自动发现：bot 自身的 open_id（从 mention 提取）

    # 文件处理配置
    max_download_size: int = 100 * 1024 * 1024  # 最大下载文件大小（默认100MB）
    download_timeout: int = 60  # 下载超时时间（秒）
    enable_file_upload: bool = True  # 是否启用文件上传功能
    temp_file_dir: str = ""  # 临时文件存储目录，默认使用工作空间

    # 数字分身配置
    my_user_id: str = ""  # 可选：当前数字分身对应的用户open_id
    bot_name: str = ""  # 可选：机器人在群聊中的名称，用于@识别
    group_digital_avatar: bool = False  # 是否启用群聊数字分身功能
    enable_memory: bool = False  # 是否启用群聊记忆功能
    message_merge_window_ms: int = 15000  # 连续消息合并窗口（毫秒）


try:
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import (
        CreateFileRequest,
        CreateFileRequestBody,
        CreateImageRequest,
        CreateImageRequestBody,
        CreateMessageReactionRequest,
        CreateMessageReactionRequestBody,
        CreateMessageRequest,
        CreateMessageRequestBody,
        ReplyMessageRequest,
        ReplyMessageRequestBody,
        Emoji,
        P2ImMessageReceiveV1,
    )
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        P2CardActionTrigger,
        P2CardActionTriggerResponse,
    )

    FEISHU_AVAILABLE = True
except ImportError:
    FEISHU_AVAILABLE = False
    lark = None
    Emoji = None

# 非文本消息类型的显示占位符映射
MSG_TYPE_MAP = {
    "image": "[image]",
    "audio": "[audio]",
    "file": "[file]",
    "sticker": "[sticker]",
}

# 审批卡片上下文有效期，与 PendingInteraction 的 24h 约定保持一致。
_CARD_CONTEXT_TTL_SECONDS = 24 * 60 * 60
_APPROVAL_SOURCE_ASK_USER = "ask_user_interrupt"
_APPROVAL_SOURCE_PERMISSION = "permission_interrupt"
_APPROVAL_PLAN_EXTRA_KEYS = ("plan_approval_kind", "plan_content", "plan_language")

# 飞书交互卡片没有输入框，"Other" 只是自由输入的占位项：点它只会产出一个被
# 服务端归一为空的答案（`interface.py` 把裸 "Other" 置空），中断恢复必然失败。
_OTHER_OPTION_TEXT = "other"


def _is_other_placeholder(option: dict[str, Any]) -> bool:
    """判断选项是否为 "Other" 自由输入占位（卡片内无法作答）。"""
    label = str(option.get("label") or "").strip()
    value = str(option.get("value") or "").strip()
    return (label or value).lower() == _OTHER_OPTION_TEXT


@dataclass
class _ApprovalCardContext:
    """一张待作答审批卡片的上下文事实。

    发卡时保存事件的来源、问题与会话身份，卡片回调按本对象构造回执，
    不再把 ``source`` 写死成 ``ask_user_interrupt``。
    """

    request_id: str
    source: str
    questions: list[dict[str, Any]]
    session_id: str = ""
    interrupt_id: str = ""
    chat_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    plan_extra: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    answers: dict[int, str] = field(default_factory=dict)
    answer_labels: dict[int, str] = field(default_factory=dict)
    message_id: str = ""

    def is_expired(self, now: float | None = None) -> bool:
        """超过 TTL 的上下文不再接受作答。"""
        current = time.time() if now is None else now
        return current - float(self.created_at or 0) > _CARD_CONTEXT_TTL_SECONDS

    def options_of(self, index: int) -> list[dict[str, Any]]:
        """返回指定题目可按钮作答的选项。

        丢弃非 dict 项，以及 "Other" 自由输入占位——卡片不提供输入框，渲染成
        按钮后点出来的答案会被服务端判为空，进而让整轮中断恢复失败。
        """
        if not 0 <= index < len(self.questions):
            return []
        options = self.questions[index].get("options")
        if not isinstance(options, list):
            return []
        return [
            option
            for option in options
            if isinstance(option, dict) and not _is_other_placeholder(option)
        ]

    def answerable_indexes(self) -> list[int]:
        """存在按钮选项、可在飞书卡片内完成的题号。"""
        return [index for index in range(len(self.questions)) if self.options_of(index)]

    def is_answered(self) -> bool:
        """所有可按钮作答的题目都已选择。"""
        indexes = self.answerable_indexes()
        return bool(indexes) and all(index in self.answers for index in indexes)


def _extract_feishu_post_text(content: str) -> str:
    """Parse Feishu rich-text (post) message JSON into plain text.

    Supports both the flat shape ``{"title", "content"}`` and the locale-wrapped
    shape ``{"zh_cn": {...}, "en_us": {...}}`` (zh_cn preferred). On parse failure
    returns a clear placeholder instead of silently dropping the body.
    """
    try:
        data = json.loads(content) if isinstance(content, str) else (content or {})
    except (json.JSONDecodeError, TypeError):
        return "[富文本消息解析失败]"

    if not isinstance(data, dict):
        return "[富文本消息解析失败]"

    # Locale-wrapped payload: prefer zh_cn, then en_us, then first dict with content/title
    if "content" not in data:
        post = None
        for key in ("zh_cn", "en_us"):
            cand = data.get(key)
            if isinstance(cand, dict) and ("content" in cand or "title" in cand):
                post = cand
                break
        if post is None:
            for cand in data.values():
                if isinstance(cand, dict) and ("content" in cand or "title" in cand):
                    post = cand
                    break
        if post is not None:
            data = post

    parts: list[str] = []
    title = data.get("title") or ""
    if isinstance(title, str) and title.strip():
        parts.append(title.strip())

    content_blocks = data.get("content") or []
    if isinstance(content_blocks, list):
        for paragraph in content_blocks:
            if not isinstance(paragraph, list):
                continue
            line_bits: list[str] = []
            for node in paragraph:
                if not isinstance(node, dict):
                    continue
                tag = node.get("tag")
                if tag in ("text", "at", "email"):
                    t = node.get("text") or ""
                    if t:
                        line_bits.append(str(t))
                elif tag == "a":
                    t = node.get("text") or ""
                    href = node.get("href") or ""
                    if t and href:
                        line_bits.append(f"{t}({href})")
                    elif t:
                        line_bits.append(str(t))
                    elif href:
                        line_bits.append(str(href))
                elif tag == "img":
                    line_bits.append("[图片]")
                elif tag == "media":
                    line_bits.append("[视频]")
                elif tag == "emotion":
                    emoji = node.get("emoji_type") or node.get("text") or ""
                    if emoji:
                        line_bits.append(str(emoji))
                else:
                    t = node.get("text")
                    if t:
                        line_bits.append(str(t))
            if line_bits:
                parts.append("".join(line_bits))

    result = "\n".join(parts).strip()
    return result if result else "[富文本消息解析失败]"


def _extract_feishu_post_image_keys(content):
    """Collect image_key values from a Feishu post (rich-text) payload.

    Walks both the flat shape ``{"title", "content"}`` and the locale-wrapped
    shape ``{"zh_cn": {...}, ...}``. Returns keys in document order,
    de-duplicated. Empty list when there is no img node or on parse failure.
    """
    try:
        data = json.loads(content) if isinstance(content, str) else (content or {})
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    if "content" not in data:
        post = None
        for key in ("zh_cn", "en_us"):
            cand = data.get(key)
            if isinstance(cand, dict) and ("content" in cand or "title" in cand):
                post = cand
                break
        if post is None:
            for cand in data.values():
                if isinstance(cand, dict) and ("content" in cand or "title" in cand):
                    post = cand
                    break
        if post is not None:
            data = post
    keys = []
    seen = set()
    content_blocks = data.get("content") or []
    if isinstance(content_blocks, list):
        for paragraph in content_blocks:
            if not isinstance(paragraph, list):
                continue
            for node in paragraph:
                if isinstance(node, dict) and node.get("tag") == "img":
                    image_key = node.get("image_key")
                    if isinstance(image_key, str) and image_key and image_key not in seen:
                        seen.add(image_key)
                        keys.append(image_key)
    return keys



class _ThreadLocalLoopProxy:
    """Provide a thread-local event loop proxy for lark_oapi ws client."""

    @staticmethod
    def _get_loop() -> asyncio.AbstractEventLoop:
        try:
            return asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            return loop

    def run_until_complete(self, coro):
        return self._get_loop().run_until_complete(coro)

    def create_task(self, coro):
        return self._get_loop().create_task(coro)


@dataclass
class FeishuInboundMessage:
    """Feishu 入站消息载体，避免参数列表持续膨胀。"""

    message_id: str
    chat_id: str
    content: str
    user_id: str | None = None
    bot_id: str | None = None
    metadata: dict[str, Any] | None = None
    params: dict[str, Any] | None = None


@dataclass
class FeishuMessageSendRequest:
    """飞书消息发送请求参数封装。"""

    receive_id: str
    id_type: str
    msg_type: str
    content: str
    log_label: str = ""
    max_retries: int = 3


class FeishuChannel(BaseChannel):
    """
    飞书/飞书IM通道实现，基于WebSocket长连接。

    特性：
    - 使用WebSocket接收事件，无需公网IP或webhook
    - 支持群聊和私聊消息
    - 自动添加"已读"反应表情
    - 支持Markdown表格渲染为飞书表格元素

    依赖：
    - 飞书开放平台的应用ID和应用密钥
    - 机器人功能已启用
    - 事件订阅已启用（im.message.receive_v1）
    """

    name = "feishu"
    WS_CONNECT_WARNING_SECONDS = 15
    _ws_loop_proxy_lock = threading.Lock()
    _ws_loop_proxy_installed = False

    def __init__(
        self,
        config: FeishuConfig,
        router: RobotMessageRouter,
        im_platform_adapter: Any | None = None,
    ):
        """
        初始化飞书通道实例。

        Args:
            config: 飞书配置对象
            router: 消息路由器实例
            im_platform_adapter: 平台适配器实例（可选，用于数字分身功能）
        """
        super().__init__(config, router)
        self.config: FeishuConfig = config
        self._channel_id = str(getattr(config, "channel_id", "") or self.name).strip() or self.name
        self._api_client: Any = None  # 飞书API客户端（用于发送消息）
        self._websocket_client: Any = None  # WebSocket客户端（用于接收消息）
        self._websocket_connected = threading.Event()
        self._websocket_thread: threading.Thread | None = None  # WebSocket运行线程
        self._inbound_admission = InboundAdmission()
        # P1 回显防护：每会话最近入站用户输入环形缓存（防复读出站护栏）。
        self._recent_user_inputs: "OrderedDict[str, deque]" = OrderedDict()
        # 守卫一（控制/未识别事件）与守卫二（回声命中）指标分账（round-e P3：
        # 混记导致 stop()「echo suppressed total」口径失真）。
        self._guard_blocked_total = 0
        self._echo_blocked_total = 0
        # 评审意见（12-09 00:13 轮）：长正文回声命中而补发降级提示的次数，与
        # 静默拦截分账，便于线上区分「真复读」与「长文误杀被兜底」。
        self._echo_notice_total = 0
        # 评审意见 #201614734：指纹兜底面独立计数器——与 P1 守卫计数器同口径分账，
        # 终帧面与冲刷面两处指纹抑制均累加，stop() 关停汇总一并上报。
        self._fingerprint_suppressed_total = 0
        # 评审意见 #201852881：wait_settle→重试预留的有界循环轮数上限——结算后若
        # 第三方同文帧再抢预留仍 in-flight，继续等待该新预留结算后重试；到轮次即
        # fail-open 放行（累计等待受外层预算约束，不变量见 _dedup_outer_timeout 处）。
        self._dedup_settle_max_rounds = 2
        # P2 投递端精确重复兜底（同会话 final 全同内容 TTL 内只发一次）。
        self._delivery_dedup = DeliveryDedup()
        # 评审意见 #200722011：stream_key 级最近终帧入账指纹——独立于 cardkit
        # 缓冲生命周期（finalize 弹出后仍留存），供重投帧（缓冲已清、指纹退化为
        # 帧正文）比对，防「终帧仅尾部增量→重投产生第二张尾部卡片」漏拦。
        # 评审意见 #200722042（08:55 轮）：容量上限（淘汰最旧）＋stop() 清理契约——
        # 禁无界增长；键=stream_key，值=最近一次成功投递的合并正文。
        # 评审意见（mingo007 2026-12-08 23:58 行级意见）：入账值升级为「目标→正文」
        # 映射——同请求号扇出多目标时各目标各留一份，先投目标的重放不再被后者覆盖。
        self._p2_final_fingerprints: dict[str, "dict[str, str] | tuple[str, str] | str"] = {}
        # round-n：预留期等待首条结算的有界上限（秒）；超时保守维持抑制。
        # round-u（verdict 200175484）＋评审意见 #201904588/#202434499：外层调用方
        # 对本帧的超时预算为 10s，全部轮次的**累计**等待（轮数×单轮）须严格小于该
        # 预算——仅约束单轮时 2×7.0=14s 仍会越过外层超时，等待超时/轮次耗尽的
        # fail-open 放行分支在外层取消后不可达。单轮等待由外层预算推导
        # （预算/(轮数+1)），断言钉死不变量，防后续调参静默破坏边界。
        # 评审意见 #202536818：外层预算取 delivery_dedup 单源契约常量（含 env 覆写
        # 通道），此处禁止再复制字面量——定义位与消费位的双处漂移由联动回归用例钉死。
        self._dedup_outer_timeout = FRAME_DELIVERY_BUDGET_SECONDS
        self._dedup_settle_wait = round(
            self._dedup_outer_timeout / (self._dedup_settle_max_rounds + 1), 2)  # ≈3.33s
        # 评审意见 #202580557：极小正预算会把 settle_wait 舍入为 0（等待恒超时、
        # 去重静默 fail-open），单轮等待必须为正才算有效预算。
        # 评审意见 #202615213：不变量校验不得用 assert——`python -O` 会整体剥离断言，
        # 非法预算将静默带病上线。此处改为无条件显式校验（-O 同样生效）。
        if self._dedup_settle_wait <= 0:
            raise ValueError(
                "dedup settle wait must be positive; frame budget too small: "
                f"budget={self._dedup_outer_timeout} settle_wait={self._dedup_settle_wait}"
            )
        if self._dedup_settle_max_rounds * self._dedup_settle_wait >= self._dedup_outer_timeout:
            raise ValueError(
                "dedup settle cumulative wait must stay strictly below the outer frame "
                f"timeout: rounds={self._dedup_settle_max_rounds} "
                f"settle_wait={self._dedup_settle_wait} budget={self._dedup_outer_timeout}"
            )
        self._main_loop: asyncio.AbstractEventLoop | None = None  # 主线程事件循环
        self._ws_thread_loop: asyncio.AbstractEventLoop | None = None  # WebSocket线程事件循环
        self._message_callback: Callable[[Message], None] | None = None  # 网关模式回调
        self._persistent_group_fanout_callback: Callable[[FeishuInboundEvent], Any] | None = None
        self._persistent_group_names: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._im_platform_adapter = im_platform_adapter
        self._message_storage = MessageStore(platform_adapter=self._im_platform_adapter)
        self._pending_message_batches: dict[tuple[str, str], dict[str, Any]] = {}
        self._pending_message_lock = asyncio.Lock()
        self._pending_group_progress_tasks: dict[str, asyncio.Task[None]] = {}
        self._sent_group_progress_requests: set[str] = set()
        self._stopping = False
        # 按 request_id 聚合 chat.delta，避免同一任务被拆分成多条消息发送到飞书。
        self._stream_text_buffers: dict[str, str] = {}
        # 已经发过 chat.error 的请求：结束时不再补一句"[状态] 已完成"，避免看起来像是成功了
        self._errored_stream_keys: set[str] = set()
        self._cardkit_sessions: dict[str, FeishuStreamingSession] = {}
        self._cardkit_buffers: dict[str, str] = {}
        self._cardkit_lock = asyncio.Lock()
        self._cardkit_client: FeishuCardKitClient | None = None
        # 已为该 (request, 投递目标, 轮次) 成功渲染过终态。同一轮的上游会重复下发
        # is_processing=False；第一条把卡片 finalize 掉，之后每条都找不到会话，
        # 回落到 "[状态] 已完成" 文本并真的发一条消息——用户看到的就是重复气泡。
        # 这里只拦「回落占位文案」这条路径：缓冲区里还有正文时照常冲刷，不丢内容。
        self._status_terminals = MessageDeduplicator()
        # 文件服务（延迟初始化）
        self._file_service: FeishuFileService | None = None
        # IM 附件落盘钩子（Phase 3）：由 Gateway 注入，经 E2A 落盘到目标 AgentServer。
        self._file_persist_hook: Any = None
        # 按 request_id 记录已通过 chat.file 发送的文件路径，用于兜底去重。
        # key=request_id, value=(最近写入时间, 已发送文件绝对路径集合)。
        # req_id 由上游请求分配，chat.final 发完也不会回调“该请求结束”，
        # 只写不删会让每个发过文件的请求各留一份，常驻到进程退出。
        self._sent_file_paths_by_req: dict[str, tuple[float, set[str]]] = {}
        # 上次全表清扫的时间点，用于给写入路径的清扫做节流。
        self._sent_file_paths_pruned_at: float = 0.0
        # 审批卡片上下文：request_id -> _ApprovalCardContext（内存快路径）。
        self._card_contexts: dict[str, _ApprovalCardContext] = {}

    @property
    def channel_id(self) -> str:
        """返回通道唯一标识符，用于ChannelManager注册与消息派发。"""
        return self._channel_id

    @property
    def app_id(self) -> str:
        """返回飞书应用ID，用于ChannelManager索引（ChannelKey.app_id）。"""
        return self.config.app_id or "default"

    def on_message(self, callback: Callable[[Message], None]) -> None:
        """
        注册消息回调函数，用于Gateway模式。

        当收到消息时调用此回调函数，而非通过router路由。

        Args:
            callback: 消息回调函数
        """
        self._message_callback = callback

    def set_file_persist_hook(self, hook: Any) -> None:
        """注入 IM 附件落盘钩子（Phase 3）；文件服务未创建时缓存，创建后生效。"""
        self._file_persist_hook = hook
        if self._file_service is not None:
            self._file_service.set_persist_hook(hook)

    async def _handle_message(
        self,
        inbound: FeishuInboundMessage,
    ) -> None:
        """
        处理接收到的消息并分发。

        若已通过on_message注册网关回调，则直接回调；否则通过router路由消息。

        Args:
            inbound: Feishu 入站消息
        """
        from agent_gateway.routing.interaction_context import PendingInteraction

        msg_id = f"{self.channel_id}:{inbound.message_id}"
        params = {"content": inbound.content, "query": inbound.content} if inbound.params is None else inbound.params
        _meta = inbound.metadata or {}
        _chat_type = _meta.get("chat_type", "")
        _is_group = _chat_type == "group"
        _msg_enable_streaming = self.config.enable_streaming
        _is_stream = self.config.enable_streaming
        if self.config.group_digital_avatar and _is_group:
            _msg_enable_streaming = False
            _is_stream = False
            _meta = dict(_meta)
            _meta["avatar_mode"] = True
            _meta["principal_user_id"] = self._get_target_user_open_id()
            _meta["triggering_user_id"] = str(inbound.user_id or "")

        if not _is_group and self.config.group_digital_avatar:
            sender_open_id = str(inbound.user_id or "").strip()
            principal_id = self._get_target_user_open_id()
            if sender_open_id and sender_open_id == principal_id:
                pi = PendingInteraction.find_pending(self.channel_id, principal_id)
                if pi is not None:
                    _meta = dict(_meta)
                    _meta["avatar_mode"] = True
                    _meta["is_resume_message"] = True
                    _meta["principal_user_id"] = principal_id
                    _meta["dm_pending_interaction_id"] = pi.interaction_id

                    msg = Message(
                        id=f"{self.channel_id}:resume:{inbound.message_id}",
                        type="req",
                        channel_id=self.channel_id,
                        session_id=pi.origin_session_id,
                        params={"content": inbound.content or "", "query": inbound.content or ""},
                        timestamp=time.time(), ok=True,
                        provider=self.name,
                        chat_id=pi.origin_session_id,
                        user_id=principal_id,
                        bot_id=str(inbound.bot_id or self.config.app_id or ""),
                        app_id=self.config.app_id,
                        req_method=ReqMethod.CHAT_SEND,
                        is_stream=False,
                        metadata=_meta,
                        group_digital_avatar=True,
                        enable_memory=self.config.enable_memory,
                        enable_streaming=False,
                    )
                    await dispatch_inbound_message(
                        msg,
                        router=self.bus,
                        callback=self._message_callback,
                    )
                    return

        _effective_group_digital_avatar = self.config.group_digital_avatar and _is_group
        msg = build_inbound_message(
            channel_id=self.channel_id,
            message_id=msg_id,
            session_id=str(inbound.chat_id),
            content=inbound.content,
            params=params,
            metadata=_meta,
            is_stream=_is_stream,
            provider=self.name,
            chat_id=str(inbound.chat_id or ""),
            user_id=str(inbound.user_id or ""),
            bot_id=str(inbound.bot_id or self.config.app_id or ""),
            app_id=self.config.app_id,
            group_digital_avatar=_effective_group_digital_avatar,
            enable_memory=self.config.enable_memory,
            enable_streaming=_msg_enable_streaming,
        )
        await dispatch_inbound_message(
            msg,
            router=self.bus,
            callback=self._message_callback,
        )

    def _warn_unenforced_allow_from(self) -> None:
        """allow_from 尚未接入入站门禁；任何非全放行配置都无法生效，启动时告警。"""
        entries = [
            str(item).strip() for item in (self.config.allow_from or []) if str(item).strip()
        ]
        if any(item not in _FEISHU_ALLOW_ALL_SENTINELS for item in entries):
            logger.error(
                "[FeishuChannel] allow_from 当前不参与入站校验（配置不生效）: app_id=%s",
                self.config.app_id,
            )

    async def start(self) -> None:
        """启动飞书机器人，使用WebSocket长连接接收消息。"""
        if not self._validate_start_conditions():
            return

        self._warn_unenforced_allow_from()
        self._running = True
        self._main_loop = asyncio.get_running_loop()
        self._websocket_connected.clear()
        self._initialize_api_client()
        connect_started_at = time.monotonic()
        self._start_websocket_in_thread()

        logger.info("飞书 WebSocket 连接尝试已启动 app_id=%s", self.config.app_id)

        # 持续运行直到停止
        initial_handshake_pending = True
        while self._running:
            if self._websocket_connected.is_set():
                initial_handshake_pending = False
            if (
                initial_handshake_pending
                and time.monotonic() - connect_started_at >= self.WS_CONNECT_WARNING_SECONDS
            ):
                logger.warning(
                    "飞书 WebSocket 尚未确认握手成功 app_id=%s；请检查网络、应用凭据及飞书长连接事件订阅",
                    self.config.app_id,
                )
                initial_handshake_pending = False
            await asyncio.sleep(1)

    def _validate_start_conditions(self) -> bool:
        """验证启动所需的条件是否满足。"""
        if not FEISHU_AVAILABLE:
            logger.error("飞书SDK未安装，请先安装 lark_oapi")
            return False

        if not self.config.app_id or not self.config.app_secret:
            logger.error("飞书应用ID或应用密钥未配置")
            return False

        return True

    def _initialize_api_client(self) -> None:
        """初始化飞书API客户端，用于发送消息。"""
        self._api_client = (
            lark.Client.builder()
            .app_id(self.config.app_id)
            .app_secret(self.config.app_secret)
            .log_level(lark.LogLevel.INFO)
            .build()
        )
        if self._im_platform_adapter and hasattr(self._im_platform_adapter, "set_api_client"):
            self._im_platform_adapter.set_api_client(self._api_client)
        if hasattr(self._message_storage, 'set_platform_adapter'):
            self._message_storage.set_platform_adapter(self._im_platform_adapter)
        # 初始化文件服务
        from agent_gateway.common.paths import get_agent_workspace_dir
        workspace_dir = self.config.temp_file_dir or str(get_agent_workspace_dir())
        self._file_service = FeishuFileService(
            api_client=self._api_client,
            config=self.config,
            workspace_dir=workspace_dir,
        )
        if self._file_persist_hook is not None:
            self._file_service.set_persist_hook(self._file_persist_hook)
        # bot_open_id 改为懒加载，在需要时才获取（见 _replace_mentions_with_names）

    def _fetch_bot_open_id(self) -> None:
        """
        获取机器人自身的 open_id（用于 @bot 识别）。

        通过飞书 bot/v3/info API 获取机器人信息。
        API: https://open.feishu.cn/open-apis/bot/v3/info
        """
        if self.config.bot_open_id:  # 已经有值，跳过
            logger.debug("[_fetch_bot_open_id] bot_open_id 已配置: %s", self.config.bot_open_id)
            return

        try:
            # 1. 获取 tenant_access_token
            token_url = f"{self.config.api_base}/open-apis/auth/v3/tenant_access_token/internal"
            token_resp = requests.post(
                token_url,
                json={
                    "app_id": self.config.app_id,
                    "app_secret": self.config.app_secret,
                },
                timeout=10,
            )
            token_data = token_resp.json()
            if token_data.get("code") != 0:
                logger.warning(
                    "[_fetch_bot_open_id] 获取 tenant_access_token 失败: code=%s msg=%s",
                    token_data.get("code"), token_data.get("msg")
                )
                return

            tenant_access_token = token_data.get("tenant_access_token")
            if not tenant_access_token:
                logger.warning("[_fetch_bot_open_id] tenant_access_token 为空")
                return

            # 2. 调用 bot/v3/info 获取机器人信息
            bot_info_url = f"{self.config.api_base}/open-apis/bot/v3/info"
            bot_resp = requests.get(
                bot_info_url,
                headers={"Authorization": f"Bearer {tenant_access_token}"},
                timeout=10,
            )
            bot_data = bot_resp.json()
            if bot_data.get("code") != 0:
                logger.warning(
                    "[_fetch_bot_open_id] 获取机器人信息失败: code=%s msg=%s",
                    bot_data.get("code"), bot_data.get("msg")
                )
                return

            bot_info = bot_data.get("bot", {})
            bot_open_id = bot_info.get("open_id", "")
            if bot_open_id:
                self.config.bot_open_id = bot_open_id
                logger.info(
                    "[_fetch_bot_open_id] 成功获取机器人 open_id: %s (app_name=%s)",
                    bot_open_id, bot_info.get("app_name", "")
                )
                if self.config.channel_id.startswith("feishu_enterprise:") and self.config.bot_key:
                    async def persist_enterprise_identity():
                        from agent_gateway.config.channel.access import update_channel_subsection_in_config

                        try:
                            await update_channel_subsection_in_config(
                                "feishu_enterprise", self.config.bot_key, {"bot_open_id": bot_open_id},
                            )
                        except Exception:
                            logger.warning("飞书企业机器人身份写回失败 app_id=%s", self.config.app_id)

                    # SDK lookup can run in a worker thread. Keep database writes on the Gateway loop.
                    if self._main_loop and self._main_loop.is_running():
                        self._main_loop.call_soon_threadsafe(
                            lambda: asyncio.create_task(persist_enterprise_identity())
                        )
                    else:
                        from agent_gateway.config.channel.access import schedule_channel_config

                        schedule_channel_config(persist_enterprise_identity())
                    return
                # 持久化到配置文件（多应用模式下写入对应 app 条目）
                try:
                    from agent_gateway.common.config import update_channel_app_field
                    ok = update_channel_app_field(
                        "feishu", self.config.app_id,
                        {"bot_open_id": bot_open_id},
                    )
                    if not ok:
                        logger.debug(
                            "[_fetch_bot_open_id] 未找到 app=%s 条目，bot_open_id 未持久化",
                            self.config.app_id,
                        )
                except Exception as e:
                    logger.debug("[_fetch_bot_open_id] 持久化 bot_open_id 失败（不影响运行）: %s", e)
            else:
                logger.warning("[_fetch_bot_open_id] 机器人 open_id 为空")

        except Exception as e:
            logger.warning("[_fetch_bot_open_id] 获取机器人 open_id 异常: %s", e)

    def _start_websocket_in_thread(self) -> None:
        """在独立线程中启动WebSocket客户端，避免事件循环冲突。"""
        config = {
            "app_id": self.config.app_id,
            "app_secret": self.config.app_secret,
            "encrypt_key": self.config.encrypt_key or "",
            "verification_token": self.config.verification_token or "",
        }

        self._websocket_thread = threading.Thread(
            target=self._run_websocket_client,
            args=(config,),
            daemon=True,
        )
        self._websocket_thread.start()

    def _run_websocket_client(self, config: dict) -> None:
        """
        在子线程中运行WebSocket客户端。

        Args:
            config: WebSocket配置参数
        """
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._ws_thread_loop = loop

        # 将 SDK 的模块级 loop 替换为线程内代理，避免多实例时相互覆盖。
        self._ensure_thread_local_ws_loop_proxy()

        ws_client = None
        sdk_logger = logging.getLogger("Lark")
        status_handler = _FeishuWebSocketLogHandler(self, threading.get_ident())
        sdk_logger.addHandler(status_handler)
        try:
            builder = (
                lark.EventDispatcherHandler.builder(
                    config["encrypt_key"],
                    config["verification_token"],
                )
                .register_p2_im_message_receive_v1(self._on_message_sync)
                .register_p2_im_message_message_read_v1(self._on_message_read_event)
                .register_p2_card_action_trigger(self._on_card_action_trigger_sync)
            )
            if getattr(self.config, "agent_id", None):
                builder = (builder
                    .register_p2_im_message_recalled_v1(lambda data: self._on_persistent_change_sync(data, "recalled"))
                    .register_p2_im_chat_member_bot_added_v1(lambda data: self._on_persistent_change_sync(data, "joined"))
                    .register_p2_im_chat_member_bot_deleted_v1(lambda data: self._on_persistent_change_sync(data, "left"))
                    .register_p2_im_chat_disbanded_v1(lambda data: self._on_persistent_change_sync(data, "dissolved"))
                    .register_p2_im_chat_updated_v1(lambda data: self._on_persistent_change_sync(data, "group_updated")))
            event_handler = builder.build()

            ws_client = lark.ws.Client(
                config["app_id"],
                config["app_secret"],
                event_handler=event_handler,
                log_level=lark.LogLevel.INFO,
            )
            self._patch_ws_client_shutdown(ws_client)
            self._websocket_client = ws_client
            if self._running:
                ws_client.start()
        except Exception as e:
            if self._stopping or not self._running:
                logger.info(
                    "飞书 WebSocket 线程退出 app_id=%s error_type=%s",
                    self.config.app_id,
                    type(e).__name__,
                )
            else:
                logger.error(
                    "飞书 WebSocket 线程异常 app_id=%s error_type=%s",
                    self.config.app_id,
                    type(e).__name__,
                )
        finally:
            sdk_logger.removeHandler(status_handler)
            self._websocket_connected.clear()
            self._cleanup_websocket_thread(ws_client, loop)

    @classmethod
    def _ensure_thread_local_ws_loop_proxy(cls) -> None:
        with cls._ws_loop_proxy_lock:
            if cls._ws_loop_proxy_installed:
                return
            import lark_oapi.ws.client as _ws_client_mod
            _ws_client_mod.loop = _ThreadLocalLoopProxy()
            cls._ws_loop_proxy_installed = True

    def _cleanup_websocket_thread(self, ws_client: Any, loop: asyncio.AbstractEventLoop) -> None:
        """清理WebSocket线程资源。"""

        if ws_client is None:
            self._websocket_client = None

        try:
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(asyncio.sleep(0))
        except Exception:
            pass

        try:
            loop.close()
        except Exception:
            pass

        self._ws_thread_loop = None

    async def stop(self) -> None:
        """停止飞书机器人。"""
        self._running = False
        self._stopping = True
        self._websocket_connected.clear()
        self._stream_text_buffers.clear()
        self._errored_stream_keys.clear()
        # P1 守卫二缓存纳入 stop() 清理契约（atomgit gw49 force-scan P3-3）：
        # 重启后 300s 窗口内不残留旧输入导致误拦合法回复；计数器读点＝关停汇总日志。
        # 评审意见 #208190497：长正文回声降级提示计数器必须与其它拦截计数同口径
        # 进关停汇总——否则线上关停日志分不清「静默拦截」与「拦截后补发提示」。
        if (self._guard_blocked_total or self._echo_blocked_total
                or self._fingerprint_suppressed_total or self._echo_notice_total):
            logger.info(
                "[FeishuChannel][P1-guard] lifetime suppressed: guard1_non_deliverable=%s "
                "guard2_echo=%s fingerprint_suffix=%s echo_notice=%s",
                self._guard_blocked_total, self._echo_blocked_total,
                self._fingerprint_suppressed_total, self._echo_notice_total,
            )
        self._recent_user_inputs.clear()
        # round-e P3：去重账本纳入 stop() 清理契约——重启同进程内 300s 窗口的
        # 旧投递指纹不得跨重启误拦新投递（与 _recent_user_inputs 同语义）。
        self._delivery_dedup.clear()
        for session in list(self._cardkit_sessions.values()):
            try:
                await session.finalize()
            except CardKitError:
                logger.warning("停止时关闭飞书流式卡片失败", exc_info=True)
        self._cardkit_sessions.clear()
        self._cardkit_buffers.clear()
        self._card_contexts.clear()
        self._sent_file_paths_by_req.clear()
        self._status_terminals.clear()
        self._p2_final_fingerprints.clear()

        if self._websocket_client and self._ws_thread_loop and self._ws_thread_loop.is_running():
            try:
                await self._shutdown_ws_client()
            except Exception as e:
                logger.warning("停止WebSocket客户端时发生异常: %s", e)

        loop = self._ws_thread_loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                pass  # The worker already closed its loop.

        if self._websocket_thread and self._websocket_thread.is_alive():
            await asyncio.to_thread(self._websocket_thread.join, timeout=2.0)

        logger.info("飞书机器人已停止")
        self._stopping = False

    async def _shutdown_ws_client(self) -> None:
        """在飞书 websocket 线程中执行断连与任务清理."""
        loop = self._ws_thread_loop
        ws_client = self._websocket_client
        if loop is None or ws_client is None or not loop.is_running():
            return

        async def _shutdown() -> None:
            try:
                setattr(ws_client, "_auto_reconnect", False)
            except Exception:
                pass

            conn = getattr(ws_client, "_conn", None)
            if conn is not None:
                try:
                    await conn.close(code=1000, reason="bye")
                except Exception as e:
                    logger.debug("飞书连接关闭时出现异常: %s", e)

            await asyncio.sleep(0.05)

        fut = asyncio.run_coroutine_threadsafe(_shutdown(), loop)
        try:
            await asyncio.wait_for(asyncio.wrap_future(fut), timeout=2.0)
        except concurrent.futures.CancelledError:
            pass
        except asyncio.TimeoutError:
            logger.debug("飞书客户端清理超时，继续停止事件循环")
        except Exception as e:
            logger.debug("飞书客户端清理任务异常: %s", e)

    @staticmethod
    def _patch_ws_client_shutdown(ws_client: Any) -> None:
        """修复 lark_oapi 在并发关闭时可能触发的 Lock release 异常."""
        original_disconnect = getattr(ws_client, "_disconnect", None)
        if not callable(original_disconnect):
            return
        if getattr(ws_client, "_disconnect_patched", False):
            return

        async def _safe_disconnect(self):
            try:
                return await original_disconnect()
            except RuntimeError as e:
                if "Lock is not acquired" in str(e):
                    logger.debug("忽略 lark_oapi 断连并发异常: %s", e)
                    return None
                raise

        ws_client._disconnect = types.MethodType(_safe_disconnect, ws_client)
        ws_client._disconnect_patched = True

    def _add_reaction_sync(self, message_id: str, emoji_type: str) -> None:
        """
        添加消息反应的同步方法（在线程池中运行）。

        Args:
            message_id: 消息ID
            emoji_type: 表情类型
        """
        try:
            request = (
                CreateMessageReactionRequest.builder()
                .message_id(message_id)
                .request_body(
                    CreateMessageReactionRequestBody.builder()
                    .reaction_type(Emoji.builder().emoji_type(emoji_type).build())
                    .build()
                )
                .build()
            )

            response = self._api_client.im.v1.message_reaction.create(request)

            if not response.success():
                logger.warning(
                    f"添加消息反应失败: 错误码={response.code}, 消息={response.msg}"
                )
            else:
                logger.debug("已为消息 %s 添加 %s 表情", message_id, emoji_type)
        except Exception as e:
            logger.warning(f"添加消息反应时发生异常: {e}")

    async def _add_reaction(self, message_id: str, emoji_type: str = "THUMBSUP") -> None:
        """
        为消息添加反应表情符号（非阻塞）。

        常见表情符号类型：
        - THUMBSUP: 点赞
        - OK: 确认
        - EYES: 查看
        - DONE: 完成
        - OnIt: 处理中
        - HEART: 爱心

        Args:
            message_id: 消息ID
            emoji_type: 表情类型
        """
        if not self._api_client or not Emoji:
            return

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._add_reaction_sync, message_id, emoji_type)

    def _get_target_user_open_id(self) -> str:
        """返回当前数字分身对应的用户 open_id。"""
        return str(
            (self.config.my_user_id or "").strip()
            or os.getenv("MY_USER_ID", "").strip()
        )

    @staticmethod
    def _get_mention_open_id(mention: Any) -> str:
        """从飞书 mention 对象中提取 open_id。

        飞书 SDK 的 mention 对象结构可能因版本不同而有差异：
        - mention.id.open_id (对象嵌套)
        - mention.id["open_id"] (字典嵌套)
        - mention.open_id (直接属性)
        - mention.id (字符串形式)

        Args:
            mention: 飞书 mention 对象

        Returns:
            str: open_id，如果无法获取则返回空字符串
        """
        # 方式1: mention.id 是对象，有 open_id 属性
        mention_id = getattr(mention, "id", None)
        if mention_id is not None:
            # 尝试从对象获取 open_id
            open_id = getattr(mention_id, "open_id", None)
            if open_id:
                return str(open_id).strip()
            # 尝试从字典获取 open_id
            if isinstance(mention_id, dict):
                return str(mention_id.get("open_id") or mention_id.get("id") or "").strip()
            # mention.id 本身可能是字符串形式的 open_id
            if isinstance(mention_id, str):
                return mention_id.strip()

        # 方式2: mention 直接有 open_id 属性
        open_id = getattr(mention, "open_id", None)
        if open_id:
            return str(open_id).strip()

        return ""

    @staticmethod
    def _extract_mentioned_users(message: Any) -> list[dict[str, str]]:
        """从飞书消息事件中提取被 @ 用户的 open_id 和姓名。"""
        mentions = getattr(message, "mentions", None) or []
        users: list[dict[str, str]] = []
        for mention in mentions:
            open_id = FeishuChannel._get_mention_open_id(mention)
            name = str(getattr(mention, "name", "") or "").strip()
            if open_id and all(user["open_id"] != open_id for user in users):
                users.append({"open_id": open_id, "name": name})
        return users

    def _resolve_user_display_name(self, open_id: str, fallback_name: str = "") -> str:
        """优先使用已知姓名，必要时再查询飞书联系人信息。"""
        if fallback_name.strip():
            return fallback_name.strip()
        if self._im_platform_adapter and hasattr(self._im_platform_adapter, 'get_user_name_by_open_id'):
            return self._im_platform_adapter.get_user_name_by_open_id(open_id).strip()
        else:
            return ""

    def _replace_mentions_with_names(self, message: Any, text: str) -> str:
        """
        将消息中的 @mentions 占位符（如 @_user_1）替换为真实用户名。

        处理规则：
        - @all → 替换为 @all（保留标记，用于后续判断 mention_all）
        - @机器人 → 剥除占位符/名字（便于后续命令解析，语义等同于 @team_leader）
        - @其他用户 → 替换为真实用户名

        群聊中 @机器人的名字从本次消息的 mentions 列表实时获取（不缓存、不配置）。
        私聊（p2p）中飞书 SDK 不在 mentions 列表包含机器人，不做 @bot 剥除。
        """
        mentions = getattr(message, "mentions", None) or []
        chat_type = str(getattr(message, "chat_type", "") or "")

        result = text
        # 从本次消息的 mentions 列表实时提取 bot 名（局部变量，不缓存）
        bot_name_in_msg = ""

        # 懒加载：如果 bot_open_id 为空且有 mentions，尝试获取
        if not self.config.bot_open_id and mentions:
            self._fetch_bot_open_id()

        # 有效的 bot open_id: 仅使用运行时自动发现的 bot_open_id
        # my_user_id（数字分身配置）不参与 bot 识别——bot 识别只靠 bot_open_id
        _effective_bot_open_id = self.config.bot_open_id or ""

        logger.debug(
            "[_replace_mentions_with_names] chat_type=%s mentions_count=%d"
            " bot_open_id=%s",
            chat_type, len(mentions),
            _effective_bot_open_id or "",
        )

        # 处理 @_all：从 mentions 列表判断 @所有人，替换占位符为 @all 标记
        # 飞书 @所有人 时 mentions 列表中有 key="_all" 的 mention 对象
        mention_all = False
        if mentions:
            for mention in mentions:
                mention_key = getattr(mention, "key", None)
                if mention_key == "_all":
                    mention_all = True
                    break
        # 兜底：mentions 列表可能不包含 @_all 的 mention 对象，从文本判断
        if not mention_all and "@_all" in result:
            mention_all = True
        if mention_all:
            result = result.replace("@_all", "@all")

        # 处理 mentions 列表
        if mentions:
            for mention in mentions:
                mention_key = getattr(mention, "key", None)

                if not mention_key:
                    mention_id = getattr(mention, "id", None)
                    if isinstance(mention_id, dict):
                        mention_key = mention_id.get("key", "")
                    elif isinstance(mention_id, str):
                        if "_" in mention_id:
                            mention_key = mention_id.split("_")[-1]

                if not mention_key:
                    continue

                mention_open_id = self._get_mention_open_id(mention)
                mention_name = str(getattr(mention, "name", "") or "").strip()

                if mention_key.startswith("@"):
                    old_pattern = mention_key
                else:
                    old_pattern = f"@{mention_key}"

                # 判断是否 @ 的是机器人：
                # 仅靠 bot_open_id 精确匹配（运行时自动发现的值）。
                # 如果 bot_open_id 还没记住，则无法识别 @bot，
                # 占位符保留原样发给后端（由后端处理）。
                is_bot = bool(
                    mention_open_id and _effective_bot_open_id and mention_open_id == _effective_bot_open_id
                )

                if is_bot:
                    result = result.replace(old_pattern, "").strip()
                    if mention_name:
                        bot_name_in_msg = mention_name
                    continue

                name = mention_name or mention_key
                new_pattern = f"@{name}"
                result = result.replace(old_pattern, new_pattern)

        # 剥除文本开头的 @bot名（手动输入场景：文本中直接包含 @bot名 而非 @_user_X 占位符）
        if bot_name_in_msg and result.startswith(f"@{bot_name_in_msg}"):
            result = result[len(f"@{bot_name_in_msg}"):].strip()
            logger.debug(
                "[_replace_mentions_with_names] stripped manual @bot: bot_name=%s result=%s",
                bot_name_in_msg, result[:200],
            )

        return result

    _GROUP_PROGRESS_HINT_DELAY_SECONDS = 6.0
    _GROUP_PROGRESS_HINT_TEXTS: tuple[str, ...] = (
        "收到，我先看一下。",
        "我先确认下，马上回复。",
        "这个我在处理，稍等我一下。",
    )

    @staticmethod
    def _should_send_group_ack(metadata: dict[str, Any]) -> bool:
        """仅在待办/提醒类私发场景下，才补发群内短确认。"""
        if bool(metadata.get("is_cron_job")):
            return False
        if str(metadata.get("reply_scope") or "").strip().lower() != "dm":
            return False
        if str(metadata.get("reply_reason") or "").strip() not in {
            "mentioned_target_user",
            "processor_target_user",
        }:
            return False
        if not str(metadata.get("feishu_chat_id") or "").strip():
            return False
        return bool(metadata.get("reply_personal_action"))

    @staticmethod
    def _should_send_interaction_ack(metadata: dict[str, Any]) -> bool:
        """追问场景下，群内补发简短确认。"""
        if bool(metadata.get("is_cron_job")):
            return False
        has_interaction = bool(metadata.get("interaction_mention_user")) or bool(
            metadata.get("interaction_question")
        )
        if not has_interaction:
            return False
        if not str(metadata.get("feishu_chat_id") or "").strip():
            return False
        return True

    async def _send_interaction_ack(self, metadata: dict[str, Any], content: str) -> None:
        """追问场景下在群内补发简短确认。"""
        try:
            group_chat_id = str(metadata.get("feishu_chat_id") or "").strip()
            if not group_chat_id:
                return

            mention_name = str(metadata.get("interaction_mention_user") or "").strip()
            if mention_name:
                ack_text = f"已向 {mention_name} 追问，等回复后继续处理。"
            else:
                ack_text = "已私聊确认，等回复后继续处理。"

            card = self._build_card_content(ack_text)
            await self._send_feishu_message(group_chat_id, "chat_id", card, "interaction_ack")
            logger.info("[FeishuChannel] 追问确认已发送: chat_id=%s", group_chat_id)
        except Exception as e:
            logger.warning("[FeishuChannel] 追问确认发送失败: %s", e)

    @staticmethod
    def _fallback_group_ack() -> str:
        """群内短回复兜底文案，保持第一人称口吻。"""
        return DEFAULT_GROUP_ACK

    @classmethod
    def _normalize_group_ack_text(cls, target_name: str, text: str) -> str:
        """过滤掉机器人旁白式短回复，尽量保留像用户本人说的话。"""
        return normalize_group_ack_text(target_name, text)

    def _generate_group_ack_sync(self, target_name: str, content: str) -> str:
        """调用轻量 LLM 生成群内简短确认文案。"""
        return generate_group_ack_text(
            target_name,
            content,
            platform_name="飞书",
            fallback=self._fallback_group_ack(),
        )

    async def _send_group_ack(self, metadata: dict[str, Any], content: str) -> None:
        """后台生成并发送群内简短确认，不阻塞主回复。"""
        try:
            target_name = str(metadata.get("reply_target_name") or "").strip() or "对方"
            group_chat_id = str(metadata.get("feishu_chat_id") or "").strip()
            if not group_chat_id:
                return

            ack_text = await asyncio.to_thread(
                self._generate_group_ack_sync, target_name, content
            )
            if ack_text:
                card = self._build_card_content(ack_text)
                await self._send_feishu_message(group_chat_id, "chat_id", card, "group_ack")
                logger.info("[FeishuChannel] 群确认已发送: chat_id=%s text=%s", group_chat_id, ack_text[:50])
        except Exception as e:
            logger.warning("[FeishuChannel] 后台群确认发送失败: %s", e)

    @staticmethod
    def _should_send_group_progress_hint(metadata: dict[str, Any]) -> bool:
        """仅对群聊消息展示轻量处理进度。"""
        return (
            str(metadata.get("chat_type") or "").strip() == "group"
            and bool(str(metadata.get("feishu_chat_id") or "").strip())
        )

    def _build_group_progress_hint_text(self, metadata: dict[str, Any]) -> str:
        """根据场景挑选一条尽量自然的群内处理提示。"""
        try:
            merged_count = int(metadata.get("merged_count", 1) or 1)
        except (TypeError, ValueError):
            merged_count = 1

        if str(metadata.get("reply_scope") or "").strip().lower() == "dm":
            return self._GROUP_PROGRESS_HINT_TEXTS[1]
        if merged_count > 1:
            return self._GROUP_PROGRESS_HINT_TEXTS[2]
        return self._GROUP_PROGRESS_HINT_TEXTS[0]

    def _clear_group_progress_state(self, request_id: str) -> None:
        """清理指定请求的延迟提示任务和已发送标记。"""
        pending_task = self._pending_group_progress_tasks.pop(request_id, None)
        if pending_task and not pending_task.done():
            pending_task.cancel()
        self._sent_group_progress_requests.discard(request_id)

    def _should_skip_group_progress_scheduling(self, request_id: str, metadata: dict[str, Any]) -> bool:
        """判断是否应该跳过群内处理提示的调度。"""
        if not request_id:
            return True
        if request_id in self._pending_group_progress_tasks:
            return True
        if request_id in self._sent_group_progress_requests:
            return True
        if not self._should_send_group_progress_hint(metadata):
            return True
        return False

    def _schedule_group_progress_hint(self, request_id: str, metadata: dict[str, Any]) -> None:
        """为慢请求安排一条延迟发送的群内处理提示。"""
        if self._should_skip_group_progress_scheduling(request_id, metadata):
            return

        task = asyncio.create_task(
            self._send_group_progress_hint_after_delay(request_id, dict(metadata)),
            name=f"feishu-progress-{request_id}",
        )
        self._pending_group_progress_tasks[request_id] = task

    async def _send_group_progress_hint_after_delay(
        self, request_id: str, metadata: dict[str, Any]
    ) -> None:
        """仅在请求持续较久时，补发一条极短群内处理提示。"""
        try:
            await asyncio.sleep(self._GROUP_PROGRESS_HINT_DELAY_SECONDS)
            if self._pending_group_progress_tasks.get(request_id) is not asyncio.current_task():
                return
            if request_id in self._sent_group_progress_requests:
                return
            if not self._should_send_group_progress_hint(metadata):
                return

            group_chat_id = str(metadata.get("feishu_chat_id") or "").strip()
            hint_text = self._build_group_progress_hint_text(metadata)
            if not group_chat_id or not hint_text:
                return

            card = self._build_card_content(hint_text)
            await self._send_feishu_message(
                group_chat_id,
                "chat_id",
                card,
                f"group_progress:{request_id}",
            )
            self._sent_group_progress_requests.add(request_id)
            logger.info(
                "[FeishuChannel] 群进度提示已发送: request_id=%s chat_id=%s text=%s",
                request_id,
                group_chat_id,
                hint_text,
            )
        except Exception as e:
            logger.warning("[FeishuChannel] 群进度提示发送失败: %s", e)
        finally:
            if self._pending_group_progress_tasks.get(request_id) is asyncio.current_task():
                self._pending_group_progress_tasks.pop(request_id, None)

    async def _handle_processing_status_event(
        self, msg: Message, metadata: dict[str, Any], payload: dict[str, Any]
    ) -> None:
        """处理网关发出的 processing_status 事件。"""
        request_id = str(msg.id or "").strip()
        if not request_id or not self._should_send_group_progress_hint(metadata):
            return

        if bool(payload.get("is_processing")):
            self._schedule_group_progress_hint(request_id, metadata)
            return

        self._clear_group_progress_state(request_id)

    def _build_reply_metadata(
        self, *, message: Any, sender_open_id: str, base_metadata: dict[str, Any]
    ) -> dict[str, Any]:
        """根据群聊上下文补充默认的回复投递意图。"""
        if not self.config.group_digital_avatar:
            return dict(base_metadata)
        metadata = dict(base_metadata)
        target_user_open_id = self._get_target_user_open_id()
        mentioned_users = self._extract_mentioned_users(message)
        mentioned_open_ids = [user["open_id"] for user in mentioned_users]

        message_content = ""
        try:
            content_obj = json.loads(message.content or "{}")
            message_content = content_obj.get("text", "") or ""
        except Exception:
            message_content = str(message.content or "")

        mention_all = "@all" in message_content
        if mention_all:
            metadata["mention_all"] = True
            if target_user_open_id and target_user_open_id not in mentioned_open_ids:
                mentioned_open_ids.append(target_user_open_id)

        if mentioned_open_ids:
            metadata["mentioned_open_ids"] = mentioned_open_ids
            metadata["im_mentioned_user_ids"] = mentioned_open_ids

        is_group_chat = str(getattr(message, "chat_type", "") or "").strip() == "group"
        if not is_group_chat or not target_user_open_id:
            return metadata

        if target_user_open_id in mentioned_open_ids:
            target_user_name = ""
            for user in mentioned_users:
                if user["open_id"] == target_user_open_id:
                    target_user_name = self._resolve_user_display_name(
                        target_user_open_id, user.get("name", "")
                    )
                    break
            metadata["reply_candidate_feishu_open_id"] = target_user_open_id
            metadata["reply_candidate_reason"] = "mentioned_target_user"
            if target_user_name:
                metadata["reply_target_name"] = target_user_name
            return metadata

        if sender_open_id == target_user_open_id:
            metadata["reply_scope"] = "dm"
            metadata["reply_feishu_open_id"] = target_user_open_id
            metadata["reply_reason"] = "sender_is_target_user"
            return metadata

        return metadata

    @staticmethod
    def _is_control_message(content: str) -> bool:
        from agent_gateway.message_handler.command_parser.slash_command import (
            is_control_like_for_im_batching,
        )

        return is_control_like_for_im_batching(content)

    async def _enqueue_message_batch(
        self,
        *,
        chat_id: str,
        open_id: str,
        content: str,
        timestamp_ms: int,
        metadata: dict[str, Any],
        files: list[dict[str, Any]] | None = None,
    ) -> None:
        """将同一用户的连续消息做短暂聚合，再统一交给 gateway 入站链路。"""
        if self._is_control_message(content):
            if content == "/mode team":
                await self._process_batched_message(
                chat_id=chat_id,
                open_id=open_id,
                merged_content="/new_session",
                timestamp_ms=timestamp_ms,
                metadata=metadata,
                )
            await self._process_batched_message(
                chat_id=chat_id,
                open_id=open_id,
                merged_content=content,
                timestamp_ms=timestamp_ms,
                metadata=metadata,
            )
            return

        merge_window_ms = max(int(self.config.message_merge_window_ms or 0), 0)
        if merge_window_ms <= 0:
            await self._process_batched_message(
                chat_id=chat_id,
                open_id=open_id,
                merged_content=content,
                timestamp_ms=timestamp_ms,
                metadata=metadata,
                files=files,
            )
            return

        batch_key = (chat_id, open_id or "")
        async with self._pending_message_lock:
            batch = self._pending_message_batches.get(batch_key)
            if batch is None:
                batch = {
                    "chat_id": chat_id,
                    "open_id": open_id,
                    "items": [],
                    "flush_task": None,
                }
                self._pending_message_batches[batch_key] = batch

            batch["items"].append(
                {
                    "content": content,
                    "timestamp_ms": timestamp_ms,
                    "metadata": dict(metadata),
                    "files": list(files) if files else None,
                }
            )

            old_task = batch.get("flush_task")
            if old_task and not old_task.done():
                old_task.cancel()

            delay_seconds = merge_window_ms / 1000
            batch["flush_task"] = asyncio.create_task(
                self._flush_message_batch_after_delay(batch_key, delay_seconds)
            )

    async def _flush_message_batch_after_delay(
        self, batch_key: tuple[str, str], delay_seconds: float
    ) -> None:
        try:
            await asyncio.sleep(delay_seconds)
        except asyncio.CancelledError:
            return

        async with self._pending_message_lock:
            batch = self._pending_message_batches.get(batch_key)
            if not batch or batch.get("flush_task") is not asyncio.current_task():
                return
            self._pending_message_batches.pop(batch_key, None)

        items = batch.get("items") or []
        if not items:
            return

        merged_content = "\n".join(
            item["content"].strip() for item in items if item.get("content", "").strip()
        ).strip()
        if not merged_content:
            return

        last_item = items[-1]
        merged_metadata = dict(last_item["metadata"])
        merged_metadata["merged_message_ids"] = [
            item["metadata"].get("message_id", "") for item in items
        ]
        merged_metadata["merged_msg_types"] = [
            item["metadata"].get("msg_type", "") for item in items
        ]
        merged_metadata["merged_count"] = len(items)
        for key in (
            "reply_scope",
            "reply_feishu_open_id",
            "reply_feishu_chat_id",
            "reply_reason",
            "reply_target_name",
        ):
            for item in reversed(items):
                value = item["metadata"].get(key)
                if isinstance(value, str) and value.strip():
                    merged_metadata[key] = value
                    break

        mentioned_open_ids: list[str] = []
        for item in items:
            for open_id in item["metadata"].get("mentioned_open_ids", []) or []:
                if open_id and open_id not in mentioned_open_ids:
                    mentioned_open_ids.append(open_id)
        if mentioned_open_ids:
            merged_metadata["mentioned_open_ids"] = mentioned_open_ids

        if len(items) > 1:
            logger.info(
                "[FeishuChannel] 合并连续消息: chat_id=%s open_id=%s count=%s",
                batch.get("chat_id", ""),
                batch.get("open_id", ""),
                len(items),
            )

        # 文件不合并：取末条带 files 的 item（文本已 merge，文件通常单条携带）。
        merged_files: list[dict[str, Any]] | None = None
        for item in reversed(items):
            if item.get("files"):
                merged_files = list(item["files"])
                break
        await self._process_batched_message(
            chat_id=batch["chat_id"],
            open_id=batch["open_id"],
            merged_content=merged_content,
            timestamp_ms=int(last_item["timestamp_ms"]),
            metadata=merged_metadata,
            files=merged_files,
        )

    async def _process_batched_message(
        self,
        *,
        chat_id: str,
        open_id: str,
        merged_content: str,
        timestamp_ms: int,
        metadata: dict[str, Any],
        files: list[dict[str, Any]] | None = None,
    ) -> None:
        """对单条或合并后的消息做平台整理后转发。"""
        chat_type = metadata.get("chat_type", "")
        is_group_chat = chat_type == "group"

        enriched_metadata = dict(metadata)
        enriched_metadata["timestamp_ms"] = timestamp_ms
        enriched_metadata["im_platform"] = "feishu"
        enriched_metadata["im_chat_type"] = "group" if is_group_chat else "direct"
        enriched_metadata["im_sender_user_id"] = open_id
        enriched_metadata["im_thread_id"] = chat_id

        params: dict[str, Any] = {"content": merged_content, "query": merged_content}
        if files:
            params["files"] = files
        inbound = FeishuInboundMessage(
            message_id=enriched_metadata.get("message_id", ""),
            chat_id=chat_id,
            content=merged_content,
            user_id=open_id,
            bot_id=self.config.app_id or "",
            metadata=enriched_metadata,
            params=params,
        )
        await self._handle_message(inbound)

    # Markdown表格正则表达式（标题行+分隔符行+数据行）
    _TABLE_RE = re.compile(
        r"((?:^[ \t]*\|.+\|[ \t]*\n)(?:^[ \t]*\|[-:\s|]+\|[ \t]*\n)(?:^[ \t]*\|.+\|[ \t]*\n?)+)",
        re.MULTILINE,
    )

    @staticmethod
    def _parse_markdown_table(table_text: str) -> dict | None:
        """
        将Markdown表格解析为飞书表格元素。

        Args:
            table_text: Markdown表格文本

        Returns:
            dict: 飞书表格元素，解析失败返回None
        """
        lines = [
            line.strip() for line in table_text.strip().split("\n") if line.strip()
        ]
        if len(lines) < 3:
            return None

        def split_line(line):
            return [c.strip() for c in line.strip("|").split("|")]

        headers = split_line(lines[0])
        rows = [split_line(line) for line in lines[2:]]

        columns = [
            {"tag": "column", "name": f"c{i}", "display_name": h, "width": "auto"}
            for i, h in enumerate(headers)
        ]

        return {
            "tag": "table",
            "page_size": len(rows) + 1,
            "columns": columns,
            "rows": [
                {f"c{i}": r[i] if i < len(r) else "" for i in range(len(headers))}
                for r in rows
            ],
        }

    def _build_feishu_card_elements(self, content: str) -> list[dict]:
        """
        将内容分割为Markdown和表格元素，用于构建飞书卡片。

        Args:
            content: 要处理的内容

        Returns:
            list[dict]: 飞书卡片元素列表
        """
        elements, last_end = [], 0

        for m in self._TABLE_RE.finditer(content):
            before = content[last_end: m.start()].strip()
            if before:
                # 转换非表格内容为富文本 div 元素
                elements.extend(self._markdown_to_feishu_elements(before))

            elements.append(
                self._parse_markdown_table(m.group(1))
                or self._markdown_to_feishu_elements(m.group(1))
            )
            last_end = m.end()

        remaining = content[last_end:].strip()
        if remaining:
            elements.extend(self._markdown_to_feishu_elements(remaining))

        return elements or self._markdown_to_feishu_elements(content)

    def _markdown_to_feishu_elements(self, md_content: str) -> list[dict]:
        """
        将 Markdown 内容转换为飞书卡片元素列表。

        Args:
            md_content: Markdown 内容

        Returns:
            list[dict]: 飞书卡片元素列表
        """
        elements = []
        lines = md_content.split('\n')
        current_text = []

        for line in lines:
            stripped = line.strip()

            # 处理标题
            if stripped.startswith('## '):
                if current_text:
                    elements.append(self._create_div_element('\n'.join(current_text)))
                    current_text = []
                elements.append({
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": f"**{stripped[3:]}**"
                    }
                })
            elif stripped.startswith('### '):
                if current_text:
                    elements.append(self._create_div_element('\n'.join(current_text)))
                    current_text = []
                elements.append({
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": f"**{stripped[4:]}**"
                    }
                })
            elif stripped.startswith('# '):
                if current_text:
                    elements.append(self._create_div_element('\n'.join(current_text)))
                    current_text = []
                elements.append({
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": f"**{stripped[2:]}**"
                    }
                })
            # 处理分隔线
            elif stripped == '---':
                if current_text:
                    elements.append(self._create_div_element('\n'.join(current_text)))
                    current_text = []
                elements.append({"tag": "hr"})
            # 处理引用块
            elif stripped.startswith('> '):
                current_text.append(stripped[2:])
            elif stripped == '>':
                continue
            # 处理列表项
            elif stripped.startswith('- ') or stripped.startswith('* '):
                current_text.append(f"• {stripped[2:]}")
            elif re.match(r'^\d+\. ', stripped):
                current_text.append(stripped)
            else:
                current_text.append(line)

        if current_text:
            elements.append(self._create_div_element('\n'.join(current_text)))

        return elements if elements else [{"tag": "div", "text": {"tag": "lark_md", "content": md_content}}]

    def _create_div_element(self, content: str) -> dict:
        """
        创建飞书 div 元素。

        Args:
            content: 文本内容

        Returns:
            dict: 飞书 div 元素
        """
        # 处理内联格式：粗体、斜体、代码等
        formatted = content
        # 保留粗体和斜体
        # 处理行内代码
        formatted = re.sub(r'`([^`]+)`', r'`\1`', formatted)
        # 处理链接
        formatted = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'[\1](\2)', formatted)

        return {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": formatted
            }
        }

    def set_persistent_group_fanout_callback(
        self,
        callback: Callable[[FeishuInboundEvent], Any] | None,
    ) -> None:
        """Inject JM-08's pre-personal-route gate; None preserves legacy behavior."""
        self._persistent_group_fanout_callback = callback

    async def inspect_persistent_group(self, chat_id: str, message_ids: tuple[str, ...] = ()) -> dict[str, Any]:
        """Check live membership, or refresh messages between the host's access checks."""
        if not getattr(self.config, "agent_id", None) or self._api_client is None:
            return {"status": "unknown"}
        from lark_oapi.api.im.v1 import IsInChatChatMembersRequest, GetChatRequest, GetMessageRequest

        try:
            if message_ids:
                semaphore = asyncio.Semaphore(4)

                async def read_message(message_id):
                    async with semaphore:
                        try:
                            read = await self._api_client.im.v1.message.aget(
                                GetMessageRequest.builder().message_id(message_id).build())
                            if not read.success():
                                # Quota and transport failures are not proof the message was removed.
                                logger.warning(
                                    "[JM-11] Feishu message check unavailable: app_id=%s message_id=%s code=%s msg=%s",
                                    getattr(self.config, "app_id", ""),
                                    message_id,
                                    getattr(read, "code", None),
                                    getattr(read, "msg", None),
                                )
                                return message_id, {"status": "unknown"}
                            items = getattr(getattr(read, "data", None), "items", None)
                            if not items or len(items) != 1:
                                return message_id, {"status": "unavailable"}
                            item = items[0]
                            if item.message_id != message_id or item.chat_id != chat_id:
                                return message_id, {"status": "unavailable"}
                            if item.deleted is True:
                                return message_id, {"status": "recalled"}
                            if item.deleted is not False:
                                return message_id, {"status": "unavailable"}
                            content = self._persistent_content(item.body)
                            stamp = self._persistent_received_at(item.update_time or item.create_time)
                            if stamp is None:
                                return message_id, {"status": "unavailable"}
                            return message_id, {"status": "edited" if item.updated else "normal",
                                "text": self._persistent_text(content, item),
                                "attachment_refs": list(self._persistent_attachment_refs(message_id, content)),
                                "changed_at": stamp.isoformat()}
                        except Exception as exc:
                            logger.warning(
                                "[JM-11] Feishu message check unavailable: app_id=%s message_id=%s error_type=%s",
                                getattr(self.config, "app_id", ""),
                                message_id,
                                type(exc).__name__,
                            )
                            return message_id, {"status": "unknown"}

                return {"status": "ok", "messages": dict(await asyncio.gather(
                    *(read_message(mid) for mid in message_ids)))}

            response = await self._api_client.im.v1.chat_members.ais_in_chat(
                IsInChatChatMembersRequest.builder().chat_id(chat_id).build()
            )
            present = getattr(getattr(response, "data", None), "is_in_chat", None)
            if not response.success() or type(present) is not bool:
                logger.warning(
                    "[JM-11] Feishu membership check unavailable: app_id=%s code=%s msg=%s",
                    getattr(self.config, "app_id", ""),
                    getattr(response, "code", None),
                    getattr(response, "msg", None),
                )
                return {"status": "unknown"}
            if not present:
                return {"status": "left"}
            result = {"status": "active"}
            cached = self._persistent_group_names.get(chat_id)
            if cached is not None and time.monotonic() - cached[0] < 300:
                result["group_name"] = cached[1]
                return result
            try:
                info = await self._api_client.im.v1.chat.aget(GetChatRequest.builder().chat_id(chat_id).build())
                name = getattr(getattr(info, "data", None), "name", None)
                if info.success() and isinstance(name, str) and name.strip():
                    result["group_name"] = name
                    self._persistent_group_names[chat_id] = (time.monotonic(), name)
                    self._persistent_group_names.move_to_end(chat_id)
                    if len(self._persistent_group_names) > 256:
                        self._persistent_group_names.popitem(last=False)
            except Exception:
                pass
            return result
        except Exception as exc:
            logger.warning(
                "[JM-11] Feishu membership check unavailable: app_id=%s error_type=%s",
                getattr(self.config, "app_id", ""),
                type(exc).__name__,
            )
            return {"status": "unknown"}

    @staticmethod
    def _persistent_event_value(value: Any, name: str, default: Any = None) -> Any:
        if isinstance(value, dict):
            return value.get(name, default)
        return getattr(value, name, default)

    @classmethod
    def _persistent_platform_id(cls, value: Any) -> str | None:
        if isinstance(value, str):
            return value.strip() or None
        for name in ("open_id", "user_id", "union_id"):
            candidate = cls._persistent_event_value(value, name)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return None

    @staticmethod
    def _persistent_received_at(value: Any) -> datetime | None:
        """Convert Feishu's message create_time (milliseconds) without inventing a time."""
        if isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                return None
            return value.astimezone(timezone.utc)
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return None
            try:
                milliseconds = float(raw)
            except ValueError:
                try:
                    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                except ValueError:
                    return None
                if parsed.tzinfo is None or parsed.utcoffset() is None:
                    return None
                return parsed.astimezone(timezone.utc)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            milliseconds = float(value)
        else:
            return None
        if not math.isfinite(milliseconds):
            return None
        try:
            return datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None

    @staticmethod
    def _persistent_content(message: Any) -> dict[str, Any]:
        raw = FeishuChannel._persistent_event_value(message, "content")
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            try:
                decoded = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                return {}
            return decoded if isinstance(decoded, dict) else {}
        return {}

    @staticmethod
    def _persistent_text(content: dict[str, Any], message: Any) -> str | None:
        message_type = str(FeishuChannel._persistent_event_value(message, "message_type", "") or "")
        raw = FeishuChannel._persistent_event_value(message, "content")
        if message_type == "text":
            text = content.get("text")
            if isinstance(text, str):
                resolved = text or None
            else:
                resolved = raw if isinstance(raw, str) and not content else None
            if isinstance(resolved, str):
                resolved = FeishuChannel._replace_persistent_mention_placeholders(resolved, message)
            return resolved

        parts: list[str] = []

        def collect(value: Any) -> None:
            if isinstance(value, dict):
                if value.get("tag") == "at":
                    mention = FeishuChannel._persistent_at_text(value)
                    if mention:
                        parts.append(mention)
                    return
                text = value.get("text")
                if isinstance(text, str):
                    parts.append(text)
                for key, child in value.items():
                    if key != "text":
                        collect(child)
            elif isinstance(value, list):
                for child in value:
                    collect(child)

        collect(content)
        body = "".join(parts)
        text = body or None
        if isinstance(text, str):
            text = FeishuChannel._replace_persistent_mention_placeholders(text, message)
        return text

    @staticmethod
    def _persistent_at_text(node: dict[str, Any]) -> str | None:
        """Keep a rich-text @ in reading order. Feishu stores it beside the text, not inside it."""
        user_id = node.get("user_id")
        token = user_id.strip() if isinstance(user_id, str) else ""
        if token in {"@_all", "all"}:
            return "@all"
        name = node.get("user_name")
        if isinstance(name, str) and name.strip():
            return f"@{name.strip()}"
        if token.startswith("@_"):
            return token
        return None

    @staticmethod
    def _replace_persistent_mention_placeholders(text: str, message: Any) -> str:
        """Show who was @ mentioned. Feishu stores only @_user_N in the body."""
        mentions = FeishuChannel._persistent_event_value(message, "mentions", None) or ()
        replacements: list[tuple[str, str]] = []
        for mention in mentions:
            key = FeishuChannel._persistent_event_value(mention, "key")
            if not isinstance(key, str) or not key.strip():
                continue
            token = key.strip()
            if not token.startswith("@"):
                token = f"@{token}"
            if token == "@_all":
                replacements.append((token, "@all"))
                continue
            name = FeishuChannel._persistent_event_value(mention, "name")
            if isinstance(name, str) and name.strip():
                replacements.append((token, f"@{name.strip()}"))
        for token, label in sorted(set(replacements), key=lambda item: len(item[0]), reverse=True):
            text = text.replace(token, label)
        # Push events often omit the @_all mention object. Refresh reads it back.
        # Both paths must store the same body, or the archive rejects the message.
        return text.replace("@_all", "@all")

    @staticmethod
    def _persistent_attachment_refs(message_id: str | None, content: dict[str, Any]) -> tuple[str, ...]:
        if not message_id:
            return ()
        keys: list[str] = []

        def collect(value: Any) -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    if key in {"image_key", "file_key", "audio_key", "media_key", "video_key"}:
                        if isinstance(child, str) and child.strip() and child not in keys:
                            keys.append(child.strip())
                    else:
                        collect(child)
            elif isinstance(value, list):
                for child in value:
                    collect(child)

        collect(content)
        return tuple(f"feishu:attachment:{message_id}:{key}" for key in keys)

    def _normalize_persistent_event(self, data: Any) -> FeishuInboundEvent:
        """Copy only platform event facts; never invoke the personal file service here."""
        event = self._persistent_event_value(data, "event")
        message = self._persistent_event_value(event, "message")
        sender = self._persistent_event_value(event, "sender")
        content = self._persistent_content(message)
        message_id = self._persistent_event_value(message, "message_id")
        message_id = message_id.strip() if isinstance(message_id, str) and message_id.strip() else None

        sender_id_value = self._persistent_event_value(sender, "sender_id")
        sender_id = self._persistent_platform_id(sender_id_value)
        explicit_name = (
            self._persistent_event_value(sender, "name")
            or self._persistent_event_value(sender, "sender_name")
        )
        explicit_name = explicit_name.strip() if isinstance(explicit_name, str) and explicit_name.strip() else None
        sender_type_value = self._persistent_event_value(sender, "sender_type")
        sender_type_value = sender_type_value.strip().lower() if isinstance(sender_type_value, str) else ""
        resolved_name = ""
        if sender_id and sender_type_value in {"user", "human"} and explicit_name in {None, sender_id}:
            resolved_name = self._resolve_user_display_name(sender_id, "")
        sender_name = explicit_name if explicit_name not in {None, sender_id} else (resolved_name or sender_id)
        sender_name = sender_name.strip() if isinstance(sender_name, str) and sender_name.strip() else None

        mentions: list[str] = []
        for mention in self._persistent_event_value(message, "mentions", None) or ():
            mention_id = self._persistent_platform_id(self._persistent_event_value(mention, "id"))
            if mention_id is None:
                mention_id = self._persistent_platform_id(mention)
            if mention_id and mention_id not in mentions:
                mentions.append(mention_id)

        reply_to = self._persistent_event_value(message, "parent_id") or self._persistent_event_value(
            message, "root_id"
        )
        reply_to = reply_to.strip() if isinstance(reply_to, str) and reply_to.strip() else None
        sender_app_id = self._persistent_event_value(sender, "app_id") or self._persistent_event_value(
            event, "sender_app_id"
        )
        sender_app_id = (
            sender_app_id.strip()
            if isinstance(sender_app_id, str) and sender_app_id.strip()
            else None
        )

        return FeishuInboundEvent(
            receiving_app_id=str(getattr(self.config, "app_id", "") or "").strip(),
            expected_agent_id=str(getattr(self.config, "agent_id", "") or "").strip() or None,
            message_id=message_id,
            chat_id=self._persistent_event_value(message, "chat_id"),
            chat_type=self._persistent_event_value(message, "chat_type"),
            sender_type=self._persistent_event_value(sender, "sender_type"),
            sender_id=sender_id,
            sender_name=sender_name,
            sender_app_id=sender_app_id,
            received_at=self._persistent_received_at(
                self._persistent_event_value(message, "create_time")
            ),
            text=self._persistent_text(content, message),
            mention_ids=tuple(mentions),
            receiver_bot_mentioned=(
                self._persistent_event_value(message, "chat_type") == "group"
                and bool(self.config.bot_open_id)
                and self.config.bot_open_id in mentions
            ),
            reply_to=reply_to,
            attachment_refs=self._persistent_attachment_refs(message_id, content),
        )

    async def send_persistent_result(
        self,
        *,
        chat_id: str,
        text: str | None,
        source_message_id: str | None,
        idempotency_key: str,
        file_path: str | None = None,
        file_key: str | None = None,
        mention_targets: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Send one JM-09 result and return Feishu's message receipt.

        A text result is one Markdown card, without copying inbound mentions.
        An attachment sends its caption, when it has one, then uploads unless
        ``file_key`` names an earlier upload. Images are sent inline; other
        attachments remain file messages. The receipt's ``file_key`` holds either
        the image key (``img_*``) or file key, so retries need no new upload or
        local file. The personal-agent ``send`` path below keeps its
        existing routing and retry semantics; persistent results use this path.
        """
        if not self._api_client:
            return {"outcome": "failed", "error_code": "FEISHU_CLIENT_UNAVAILABLE"}
        has_text = isinstance(text, str) and bool(text.strip())
        has_file = bool(file_path or file_key)
        if not chat_id.strip() or not idempotency_key.strip() or not (has_text or has_file):
            return {"outcome": "failed", "error_code": "INVALID_DELIVERY_PAYLOAD"}
        if not has_file:
            card_text = self._render_persistent_mentions(text or "", mention_targets or [])
            return await self._send_persistent_message(
                chat_id,
                "interactive",
                self._build_card_content(card_text),
                source_message_id,
                idempotency_key,
            )

        if has_text:
            caption_key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{idempotency_key}:caption"))
            card_text = self._render_persistent_mentions(text or "", mention_targets or [])
            caption = await self._send_persistent_message(
                chat_id,
                "interactive",
                self._build_card_content(card_text),
                source_message_id,
                caption_key,
            )
            if caption.get("outcome") != "delivered":
                return caption
        is_image = bool(file_key and file_key.startswith("img_"))
        if not file_key:
            if not file_path:
                return {"outcome": "failed", "error_code": "INVALID_DELIVERY_PAYLOAD"}
            is_image = self._is_image_file(file_path)
            upload = self._upload_image if is_image else self._upload_file
            file_key = await asyncio.get_running_loop().run_in_executor(None, upload, file_path)
            if not file_key:
                return {"outcome": "failed", "error_code": "FEISHU_UPLOAD_FAILED"}
        msg_type = "image" if is_image else "file"
        resource_field = "image_key" if is_image else "file_key"
        result = await self._send_persistent_message(
            chat_id, msg_type, json.dumps({resource_field: file_key}, ensure_ascii=False), source_message_id, idempotency_key
        )
        return {**result, "file_key": file_key}

    @staticmethod
    def _render_persistent_mentions(text: str, targets: list[dict[str, str]]) -> str:
        """Render validated handoff tokens as Feishu-native Bot mentions in JM-09 cards."""
        rendered = text
        for target in targets:
            agent_id = target.get("agent_id")
            name = target.get("name")
            if not isinstance(agent_id, str) or not isinstance(name, str):
                continue
            token = f"[[agent:{agent_id}]]"
            open_id = target.get("open_id")
            if isinstance(open_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,256}", open_id):
                replacement = f"<at id={open_id}></at>"
            else:
                replacement = f"@{html.escape(name)}"
            rendered = rendered.replace(token, replacement)
        return re.sub(r"\[\[agent:[^\]]*\]\]", "", rendered)

    async def _send_persistent_message(
        self,
        chat_id: str,
        msg_type: str,
        content: str,
        source_message_id: str | None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Send or reply with one message under a stable request UUID and return its receipt."""

        def _send():
            if source_message_id:
                body = (
                    ReplyMessageRequestBody.builder()
                    .msg_type(msg_type)
                    .content(content)
                    .reply_in_thread(False)
                    .uuid(idempotency_key)
                    .build()
                )
                request = (
                    ReplyMessageRequest.builder()
                    .message_id(source_message_id)
                    .request_body(body)
                    .build()
                )
                return self._api_client.im.v1.message.reply(request)

            body = (
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type(msg_type)
                .content(content)
                .uuid(idempotency_key)
                .build()
            )
            request = (
                CreateMessageRequest.builder()
                .receive_id_type("chat_id")
                .request_body(body)
                .build()
            )
            return self._api_client.im.v1.message.create(request)

        try:
            response = await asyncio.get_running_loop().run_in_executor(None, _send)
        except Exception as exc:  # the platform may accept the send before transport fails
            logger.warning(
                "[Feishu] JM-09 send outcome unknown: app_id=%s error_type=%s",
                self.config.app_id,
                type(exc).__name__,
            )
            return {"outcome": "unknown", "error_code": "FEISHU_ACK_UNKNOWN"}

        if not response.success():
            code = getattr(response, "code", None)
            logger.warning(
                "[Feishu] JM-09 message rejected: app_id=%s code=%s msg=%s",
                self.config.app_id,
                code,
                getattr(response, "msg", None),
            )
            return {
                "outcome": "failed",
                "error_code": f"FEISHU_{code}" if code is not None else "FEISHU_REJECTED",
            }
        data = getattr(response, "data", None)
        message = getattr(data, "message", None)
        message_id = getattr(message, "message_id", None) or getattr(data, "message_id", None)
        if not isinstance(message_id, str) or not message_id.strip():
            return {"outcome": "unknown", "error_code": "FEISHU_RECEIPT_MISSING"}
        return {"outcome": "delivered", "external_message_id": message_id}

    def _match_recent_user_input(self, cid: str, cand_set: set):
        """回声候选比对（守卫二/冲刷面同源）：过期清理＋命中返回记录（不消费）。"""
        hist = self._recent_user_inputs.get(cid)
        if not hist or not cand_set:
            return None
        now = time.monotonic()
        for entry in list(hist):
            if now - entry[1] > _ECHO_WINDOW_SECONDS:
                hist.remove(entry)
                continue
            if entry[0] in cand_set:
                return entry
        return None

    def _consume_recent_user_input(self, cid: str, entry) -> None:
        """命中消费（同文合法回复后续放行）。"""
        hist = self._recent_user_inputs.get(cid)
        if hist:
            for e in list(hist):
                if e[0] == entry[0]:
                    hist.remove(e)

    async def send(
        self,
        msg: Message,
        *,
        routing_target: RoutingTarget | None = None,
    ) -> None:
        """通过飞书发送消息。

        V2: routing_target 为 team 模式分发元数据（内含 delivery + mention_member_ids）。
        """
        if not self._api_client:
            logger.warning("飞书客户端未初始化")
            return
        dedup_token: "str | None" = None  # D4 预留凭证（finally 兜底 abort）
        _dedup_text = ""  # 最近终帧入账指纹（MF 面构造；非 chat.final 路径为空串）

        try:
            payload = msg.payload if isinstance(msg.payload, dict) else {}
            event_name = getattr(msg.event_type, "value", None) or payload.get("event_type") or ""
            stream_key = str(getattr(msg, "id", "") or "")
            # round-q P3（verdict 200095280）：keepalive 跳过前移至守卫一之前——心跳帧
            # event_type 空且事件名不在白名单，会被白名单臂 WARNING＋计数灌水，且
            # 后段原跳过分支被遮蔽成死代码（行为等价：keepalive 从不投递）。
            if event_name == "keepalive":
                return
            # P1 守卫一：IM 非可视控制事件与未识别事件不得投递（复读判例防护）。
            # 黑名单臂不依赖 event_type is None（round-e P2 解耦）：ensure_gateway_event_types()
            # 动态补枚举后黑名单事件名即便解析成 EventType，本臂照常拦截（守卫不再
            # 静默失效）。白名单臂保留 event_type is None 门控——EventType 合法枚举含
            # chat.file/chat.media/team.message 等合法可投递值不在 _IM_DELIVERABLE 白名单内，
            # 白名单全面化属后续口径收敛（登记 §intake），此处不得盲改。
            if event_name in _IM_UNDELIVERABLE:
                self._guard_blocked_total += 1
                logger.warning(
                    "[FeishuChannel][P1-guard] suppress non-deliverable event: event=%s req=%s",
                    event_name, str(getattr(msg, "id", "") or ""),
                )
                return
            if (msg.event_type is None and event_name
                    and event_name not in _IM_DELIVERABLE
                    and not any(_e.value == event_name for _e in EventType)):
                self._guard_blocked_total += 1
                logger.warning(
                    "[FeishuChannel][P1-guard] suppress unrecognized event: event=%s req=%s",
                    event_name, str(getattr(msg, "id", "") or ""),
                )
                return
            # P2 守卫：被运行时抑制的帧（steering 期间）不得投递（对齐 web 通道）。
            if isinstance(payload, dict) and payload.get("output_suppressed") is True:
                logger.info(
                    "[FeishuChannel][P2-guard] suppressed frame not delivered: event=%s req=%s",
                    event_name, str(getattr(msg, "id", "") or ""),
                )
                await self._cleanup_suppressed_frame(msg, event_name, stream_key, routing_target)
                return
            _msg_streaming = getattr(msg, "enable_streaming", None)
            streaming_enabled = bool(_msg_streaming if _msg_streaming is not None else self.config.enable_streaming)

            meta = dict(getattr(msg, "metadata", None) or {})
            # 评审意见 #201852873：公共投递面指纹归属目标——final 分支以 dedup_session
            # 填充、status 冲刷分支以 _dd_sess 填充；其余事件目标为空串。
            _fp_target = ""
            # P1 守卫二（前移）：出站正文与本会话最近入站用户输入全同则拦截（复读纵深防护）。
            # 位于 cardkit 流式早退之前，保证默认流式配置下守卫在流式/非流式两条路径都生效；
            # 比对用 _extract_message_content 的原始正文（早于 _filter_user_info_for_group 的
            # [已过滤] 改写，避免改写后与入站录制的原文比对失败）；只比对不记账，无重复记账副作用。
            # 会话键与入站录制统一：feishu_chat_id 优先，回退 session_id
            # （/new_session 或 origin_session_id 改写 session_id 后仍与入站 chat_id 对齐）。
            # 误杀降级策略：最小长度以下不判回声；入站记录仅时间窗内参与比对；
            # 命中即消费该记录（同文合法回复后续放行）。命中收尾走 _cleanup_suppressed_frame，
            # 不绕过 cardkit finalize / 增量缓冲弹出 / 群进度状态清理。
            if event_name == "chat.final" and self._recent_user_inputs:
                cid = str(meta.get("feishu_chat_id") or "").strip() or str(getattr(msg, "session_id", "") or "")
                raw_content = self._extract_message_content(msg).strip()
                # W3：比对面＝candidate 集 {裸 final，流缓冲 peek，merge(缓冲, final)}
                # （peek 不 pop；弹出唯一发生在 _cleanup_suppressed_frame / 投递路径
                # 的单次 pop，禁二次 pop 破坏收尾）。
                buffered_peek = self._stream_text_buffers.get(stream_key, "").strip()
                # round-e P2#1：cardkit 流式模式下 delta 只写 _cardkit_buffers
                # （键=req\0receive\0id_type），比对面必须含该缓存文本（按 req
                # 前缀查，peek 不 pop）。
                # 评审意见 #201580060：同一请求扇出多个投递目标时，同请求号
                # 前缀下存在多条 cardkit 缓冲——首条命中即 break 会漏拦靠后
                # 目标的回声正文。逐条全部纳入候选集（任一命中即拦）。
                ck_peeks: list[str] = []
                _req_prefix = f"{stream_key}\x00"
                for _k, _v in self._cardkit_buffers.items():
                    if _k.startswith(_req_prefix) and _v:
                        ck_peeks.append(str(_v).strip())
                merged_candidate = self._merge_stream_and_final_content(
                    buffered_peek, raw_content).strip()
                cand_set = {c for c in (raw_content, buffered_peek, merged_candidate,
                                        *ck_peeks)
                            if c and len(c) >= _ECHO_MIN_CHARS}
                # 评审意见 #200679987：入站记录侧各变体经 _truncate_text(4000) 截断
                # 加省略号，出站候选集须补同口径前缀截断变体——否则 >4000 输入的
                # 逐字回声与截断记录永不精确相等，守卫二在长度边界静默漏拦。
                for _c in list(cand_set):
                    if len(_c) > 4000:
                        cand_set.add(self._truncate_text(_c, max_len=4000))
                matched_entry = self._match_recent_user_input(cid, cand_set)
                if matched_entry is not None:
                    self._echo_blocked_total += 1
                    # 命中消费仅显式终帧生效：is_complete=False 的部分帧拦截但不
                    # 消费记录，同文终帧抵达时仍能命中拦截（force-scan P3-2）。
                    # 评审 #208298600：字段缺失也必须按「非终帧」处理——同函数内的
                    # 合并预览与去重预留都用 .get("is_complete", False)，此处若用
                    # `is not False` 会让缺失字段的部分帧吃掉记录，后续同文真终帧
                    # 不再命中守卫，逐字回声可能漏出投递。
                    if payload.get("is_complete") is True:
                        self._consume_recent_user_input(cid, matched_entry)
                    # 评审意见 #201604038：受抑正文同步入最近终帧入账指纹——回声记录已消费，
                    # 同正文重投帧（P2 双投形态）不再命中回声守卫、去重账对该文也无条目，
                    # 唯有指纹有条目才能让尾缀兜底捕获重投帧。指纹按请求号分键不跨请求，
                    # 「新请求号不被误拦」语义保持。
                    self._store_p2_final_fingerprint(
                        stream_key, merged_candidate or raw_content,
                        self._p2_dedup_session(
                            meta, msg,
                            routing_target.delivery if routing_target is not None else None,
                        ),
                    )
                    logger.warning(
                        "[FeishuChannel][P1-guard] echo suppressed: chat=%s req=%s",
                        cid[:16], str(getattr(msg, "id", "") or ""),
                    )
                    # 评审意见（12-09 00:13 轮）：长正文命中回声不是「无声丢弃」——
                    # 用户侧至少要知道本条被省略；短句维持静默，避免把「复读刷屏」
                    # 缺陷反向复活（两类要求互斥，按长度分界取折中）。
                    if len(raw_content) >= _ECHO_NOTICE_MIN_CHARS:
                        if (routing_target is not None
                                and getattr(routing_target, "delivery", None) is not None
                                and getattr(routing_target.delivery, "chat_id", "")):
                            _n_rcv = routing_target.delivery.chat_id
                            _n_idt = getattr(routing_target.delivery, "id_type", None) or "chat_id"
                        else:
                            _n_rcv, _n_idt = self._extract_receive_info(msg)
                        if _n_rcv:
                            # 评审 #208298613：计数只在确认能发出时自增，否则关停
                            # 汇总里的 echo_notice 会高于实际发出的提示条数。
                            self._echo_notice_total += 1
                            # 评审意见 #208200633：_send_feishu_message 固定以
                            # interactive 类型原样提交 content，纯文本会被平台拒收、
                            # 降级提示形同未发；提示文案须先经 _build_card_content
                            # 包成合法卡片 JSON。
                            await self._send_feishu_message(
                                _n_rcv, _n_idt,
                                self._build_card_content(_ECHO_NOTICE_TEXT), msg.id)
                    await self._cleanup_suppressed_frame(msg, event_name, stream_key, routing_target)
                    return
            # P2 去重兜底（前移，reservation 状态机 D4；覆盖面界定：仅终帧
            # chat.final——流式 delta 属增量渲染非重复投递，双投递的判定面在
            # 终帧正文，delta 层去重会把分片增量误杀，故不入指纹面）。卡片模式边界
            # （round-h/i）：cardkit 重复流在 delta 阶段已增量入卡的部分渠道内不可
            # 收回（cardkit 无撤回语义）；round-i 起终帧去重命中改空文本收尾——重复
            # 正文不再作为卡片最终快照补写，delta 预渲染残余属源头双路流式派发面
            # （网关层，§intake 登记）。
            # 投递前 try_reserve 原子
            # 预留——消除旧两段式 check→await→record 的并发双放行窗口；投递成功
            # commit(token)，异常/提前返回由外层 finally abort(token)（commit 后
            # token 已轮换，abort 幂等），孤儿预留另有 TTL 兜底。会话键与入站录制
            # 统一（feishu_chat_id 优先）。
            if event_name == "chat.final":
                # round-e new P2 / round-o P3 / 评审意见 #200679984：会话键统一
                # 复用单源 `_p2_dedup_session`（三形制消叉）——delivery 存在但
                # chat_id 为空时同样回退 _extract_receive_info 入键，与 cardkit
                # 终帧入账键同形制，跨面同文重投抑制不再静默失效。
                dedup_session = self._p2_dedup_session(
                    meta, msg,
                    routing_target.delivery if routing_target is not None else None,
                )
                _fp_target = dedup_session
                _dedup_text = self._extract_message_content(msg)
                # round-q P2（verdict 200095286）：指纹与实投正文同源——is_complete 时
                # 终帧实际投递「流式缓冲＋终帧正文」合并正文，仅以帧身正文入账会让
                # 同合并文重复帧漏拦。用同源合并预览入账（peek 不 pop，投递路径
                # 随后 pop 并合并同值）。
                # round-s（verdict 200147110）：合并预览条件与「实投正文」逐一对齐——
                # ①is_complete=True：普通路径投递端 merge(缓冲,帧)；②cardkit 会话在席：
                # finalize 文本＝merge(_cardkit_buffers,帧)；两者皆非（is_complete 非
                # True 且无活动卡片会话，含 cardkit 创建失败回退投递）实投＝帧正文，
                # 指纹不得多并缓冲（多并即与实投不同源，同帧文重复帧漏拦）。
                _buf_preview = ""
                _ck_key = ""
                if (routing_target is not None
                        and getattr(routing_target, "delivery", None) is not None
                        and getattr(routing_target.delivery, "chat_id", "")):
                    _rcv = routing_target.delivery.chat_id
                    _idt = getattr(routing_target.delivery, "id_type", None) or "chat_id"
                else:
                    try:
                        _rcv, _idt = self._extract_receive_info(msg)
                    except Exception:
                        _rcv, _idt = "", ""
                if _rcv and _idt:
                    _ck_key = f"{stream_key}\0{_rcv}\0{_idt}"
                _ck_live = bool(_ck_key) and _ck_key in self._cardkit_sessions
                _is_complete = bool(isinstance(payload, dict) and payload.get("is_complete", False))
                if _is_complete:
                    _buf_preview = self._stream_text_buffers.get(stream_key, "")
                if _ck_live:
                    _buf_preview = _buf_preview or self._cardkit_buffers.get(_ck_key, "")
                if _is_complete or _ck_live:
                    _dedup_text = self._merge_stream_and_final_content(
                        _buf_preview, _dedup_text)
                dedup_reason, dedup_token = self._delivery_dedup.try_reserve(
                    dedup_session,
                    str(getattr(msg, "id", "") or ""),
                    _dedup_text,
                )
                # 评审意见 #200722011：重投帧（cardkit 缓冲已被 finalize 清空）的
                # 帧正文是上次入账指纹（merge(缓冲, 帧正文)）的尾部时，等价同帧
                # 重投——按已入账抑制（与 P2 同文守卫同语义，≥min_chars 才入账，
                # 误杀面受同一下限约束）。首条未投出（abort）不记指纹，重投照常放行。
                if dedup_reason is None:  # 判重豁免（同 rid 重放，token=None）与正常预留同受指纹兜底
                    # 评审意见 #201580054：去掉 _fp != _dedup_text——正文与上次入账
                    # 指纹完全相等是重投的最强信号（终帧携完整合并正文，重投时缓冲
                    # 已弹出、入账文本退化为帧正文恰与指纹相等），相等帧经豁免放行
                    # 会二次投递。endswith 对相等情形本就成立，条件删除后同请求号
                    # 且正文全同的重投同样被抑制。
                    _fp = self._p2_fingerprint_for_target(stream_key, dedup_session)
                    # 评审意见 #201614725：补 _dedup_text 非空守卫——空正文终帧（无流式/
                    # cardkit 缓冲可合并）在 endswith("") 恒真下会被误判为上一终帧重复；
                    # 与冲刷面（content_str 非空前提）对齐，兜底仅在非空正文上生效。
                    # 评审意见 #202640934：尾缀兜底加最小长度门——「好的」「收到」
                    # 这类短合法回复极易恰为上一终帧指纹的尾缀，会被 endswith 误判
                    # 为重投整条吞掉；与入站回声守卫 _ECHO_MIN_CHARS 对称，兜底仅
                    # 对达到回声阈值长度的正文生效。
                    if (_fp and len(_dedup_text) >= _ECHO_MIN_CHARS
                            and _fp.endswith(_dedup_text)):
                        self._delivery_dedup.abort(dedup_token)
                        dedup_token = None
                        dedup_reason = "duplicate-suffix-of-last-final"
                        self._fingerprint_suppressed_total += 1
                        logger.warning(
                            "[FeishuChannel][P2-dedup] replayed final suppressed via "
                            "last-final fingerprint: chat=%s req=%s",
                            dedup_session[:16], str(getattr(msg, "id", "") or ""),
                        )
                        await self._cleanup_suppressed_frame(msg, event_name, stream_key, routing_target)
                        return
                if dedup_reason and "in-flight" in dedup_reason:
                    # round-n P3（verdict 200075834）：预留期抑制的双丢角落——首条
                    # 投递失败（abort）时已抑制的重复帧无法回放。等待首条结算
                    # （有界）后重试预留：首条成功→按已投递抑制（原语义）；首条
                    # 失败→本帧放行投递（消除双份丢失）。
                    # 评审意见 #201852881：结算后重试仍 in-flight（第三方同文帧抢
                    # 走预留）→继续等待该新预留结算后重试，有界循环取代单次丢弃；
                    # 等待超时或轮次耗尽→fail-open 放行（round-o 残余风险同口径）。
                    dedup_reason, dedup_token = await self._dedup_settle_retry(
                        dedup_session, str(getattr(msg, "id", "") or ""),
                        _dedup_text, dedup_reason, dedup_token, "final",
                    )
                if dedup_reason:
                    logger.warning(
                        "[FeishuChannel][P2-dedup] duplicate final dropped: chat=%s reason=%s",
                        dedup_session[:16], dedup_reason,
                    )
                    await self._cleanup_suppressed_frame(
                        msg, event_name, stream_key, routing_target, dedup_hit=True)
                    return

            # ── V2: routing_target 覆盖投递地址 ──
            route_delivery: DeliveryTarget | None = None
            route_mention_member_ids: list[str] = []
            route_mention_all: bool = False
            if routing_target is not None:
                route_delivery = routing_target.delivery
                route_mention_member_ids = list(routing_target.mention_member_ids or [])
                route_mention_all = routing_target.mention_all

            # keepalive 跳过已前移至守卫一之前（round-q，见函数入口），此处不再重复

            # 跳过 reasoning 信息
            if msg.event_type == EventType.CHAT_REASONING:
                return

            # 跳过只给 Web/TUI 的运行时遥测，避免重复渲染正文。
            if is_web_only_telemetry_event(msg):
                logger.debug("[Feishu] 跳过 Web/TUI 遥测事件: id=%s", msg.id)
                return

            # 处理文件消息
            if msg.event_type == EventType.CHAT_FILE:
                if self.config.enable_file_upload and self._file_service:
                    await self._send_file_message(msg, delivery=route_delivery)
                return

            # 处理媒体消息
            if msg.event_type == EventType.CHAT_MEDIA:
                if self.config.enable_file_upload and self._file_service:
                    await self._send_media_message(msg, delivery=route_delivery)
                return

            # 处理team message — V2: 传入 routing_target 以提取 mention_member_ids
            if msg.event_type == EventType.TEAM_MESSAGE:
                await self._send_team_message(
                    msg,
                    delivery=route_delivery,
                    mention_member_ids=route_mention_member_ids,
                    mention_all=route_mention_all,
                )
                return

            # 处理用户询问消息（发送确认卡片）。
            # 权限审批与 ask_user 共用该事件；只在权限审批时收尾流式卡，
            # 避免 ask_user 答完后的正文被拆到新卡。
            if msg.event_type == EventType.CHAT_ASK_USER_QUESTION:
                if str(payload.get("source") or "").strip() == _APPROVAL_SOURCE_PERMISSION:
                    # 收尾失败不能挡住审批卡，否则权限中断会一直等到超时。
                    try:
                        await self._finalize_cardkit_for_message(msg, route_delivery)
                    except Exception:
                        logger.warning(
                            "权限审批前收尾飞书流式卡片失败: id=%s",
                            msg.id,
                            exc_info=True,
                        )
                await self._send_ask_user_question_card(msg)
                return

            if streaming_enabled and await self._handle_cardkit_streaming_event(
                msg, event_name, payload, meta, route_delivery
            ):
                self._commit_delivery_dedup(dedup_token)
                # 评审意见 #200722041（08:55 轮）：cardkit 分支投递面同样留存最近
                # 终帧入账指纹——只 commit 即 return 的旧形制漏写，重投帧在缓冲
                # 已 finalize 清空后指纹退化漏拦面补齐。
                self._store_p2_final_fingerprint(stream_key, _dedup_text if dedup_token is not None else "", _fp_target)
                return

            # 流式增量：先缓存；若开启流式则实时发送，否则仅缓存不发送。
            if event_name == "chat.delta":
                delta = self._extract_message_content(msg)
                if delta and stream_key:
                    self._stream_text_buffers[stream_key] = (
                        self._stream_text_buffers.get(stream_key, "") + delta
                    )
                return

            # 非 streaming 模式下仅下发最终结果，屏蔽执行过程类事件。
            if (not streaming_enabled) and event_name in {"chat.tool_call", "chat.tool_result", "todo.updated"}:
                return

            # 流式结束兜底：有些场景不会携带非空 chat.final，使用 processing_status=false 冲刷缓存。
            if event_name == "chat.processing_status":
                is_processing = payload.get("is_processing")
                if is_processing is not False:
                    if not streaming_enabled:
                        await self._handle_processing_status_event(msg, meta, payload)
                        return
                    content_str = self._extract_message_content(msg)
                    if not content_str.strip():
                        return
                else:
                    content_str = self._stream_text_buffers.pop(stream_key, "")
                    errored = stream_key in self._errored_stream_keys
                    self._errored_stream_keys.discard(stream_key)
                    if not content_str.strip():
                        if not streaming_enabled:
                            await self._handle_processing_status_event(msg, meta, payload)
                            return
                        if errored:
                            return
                        content_str = self._extract_message_content(msg)
                        if not content_str.strip():
                            return
                # 评审意见 #200835803: the flushed body (the popped buffer text,
                # or the frame-extracted fallback) is the actually-delivered body
                # on this face — record it as the fingerprint source so a
                # redelivered flush frame is caught by the tail-suffix guard even
                # though the buffer was already popped (the final-face store at
                # the send tail stores an empty string for this face otherwise).
                _dedup_text = content_str
                # round-m P2：终态冲刷投递面与守卫二同源比对——冲刷出的缓冲文本
                # （chat.input_received 回声可经此路径流出）命中入站记录即抑制。
                if self._recent_user_inputs and content_str.strip():
                    _cid = str(meta.get("feishu_chat_id") or "").strip() or str(getattr(msg, "session_id", "") or "")
                    _cand = {c for c in (content_str.strip(),) if len(c) >= _ECHO_MIN_CHARS}
                    # 评审意见 #200679987：冲刷面同源同口径截断变体（守卫二镜像）。
                    for _c in list(_cand):
                        if len(_c) > 4000:
                            _cand.add(self._truncate_text(_c, max_len=4000))
                    _hit = self._match_recent_user_input(_cid, _cand)
                    if _hit is not None:
                        self._echo_blocked_total += 1
                        # round-q P3（verdict 200095280）：冲刷面镜像守卫二「仅终帧消费」——
                        # 中间 processing_status 帧命中只拦不消费记录，同文终态帧抵达
                        # 仍能命中拦截（is_processing=False＝终态）。
                        if payload.get("is_processing") is False:
                            self._consume_recent_user_input(_cid, _hit)
                        # 评审意见 #201604038：final 面镜像——冲刷正文（本面实际可投递正文）
                        # 入账指纹；重投帧回声记录已消费，靠尾缀兜底拦截。
                        self._store_p2_final_fingerprint(
                            stream_key, content_str,
                            self._p2_dedup_session(
                                meta, msg,
                                routing_target.delivery if routing_target is not None else None,
                            ),
                        )
                        logger.warning(
                            "[FeishuChannel][P1-guard] echo suppressed on status flush: chat=%s req=%s",
                            _cid[:16], stream_key,
                        )
                        # round-n P3（gw50 verdict 200075834）：冲刷回声抑制不得绕过
                        # 收尾清理——与守卫二命中同契约（群进度清理、cardkit 会话
                        # finalize、errored 记账均不得旁路）。
                        await self._cleanup_suppressed_frame(msg, event_name, stream_key, routing_target)
                        return
                # round-q P2（verdict 200095286）：终态冲刷投递入去重账——冲刷出的缓冲
                # 正文与 chat.final 投递面同账同链（会话键/路由目标同形制），后到
                # 同文重复帧按账去重丢弃，双向对称。
                if is_processing is False and content_str.strip():
                    # 评审意见 #200679984：冲刷面会话键与 chat.final/cardkit 面同源
                    # 复用 `_p2_dedup_session`，消除 delivery.chat_id 为空的内联分叉。
                    _dd_sess = self._p2_dedup_session(
                        meta, msg,
                        routing_target.delivery if routing_target is not None else None,
                    )
                    _fp_target = _dd_sess
                    # round-t（verdict 200160424）：冲刷面预留携冲刷维度请求号——
                    # 与 chat.final 的 rid 不同形，同 rid 重放豁免不再跨面豁免；
                    # final 已投递与冲刷同文（同 request）互相去重成立。
                    # 评审意见 #200833593：冲刷面同样接指纹兜底——processing_status
                    # 终态重投帧走本面（cardkit 终帧面写入的指纹在此被消费），
                    # 尾部增量重投不再漏拦；判定与 chat.final 面同语义（尾缀等价），
                    # 仅在正常预留未判重时兜底（首条 abort 未入账，重投照常放行）。
                    _dd_reason, dedup_token = self._delivery_dedup.try_reserve(
                        _dd_sess, f"{stream_key}\0flush", content_str,
                    )
                    if _dd_reason is None:  # 豁免形态（token=None）同受指纹兜底
                        # 评审意见 #201580054：与 chat.final 面同修——去掉
                        # _fp != content_str，正文与指纹完全相等的冲刷重投同样抑制。
                        _fp = self._p2_fingerprint_for_target(stream_key, _dd_sess)
                        # 评审意见 #202644735：冲刷面尾缀兜底补最小长度门——与终帧面
                        # （#202640934 同修）对称，「好的」「收到」等短合法回复恰为指纹
                        # 尾缀时不再被 endswith 误判为重投吞掉。
                        if (_fp and len(content_str) >= _ECHO_MIN_CHARS
                                and content_str and _fp.endswith(content_str)):
                            self._delivery_dedup.abort(dedup_token)  # token=None 时幂等空转
                            self._fingerprint_suppressed_total += 1
                            logger.warning(
                                "[FeishuChannel][P2-dedup] replayed flush suppressed via "
                                "last-final fingerprint: chat=%s req=%s",
                                _dd_sess[:16], str(getattr(msg, "id", "") or ""),
                            )
                            await self._cleanup_suppressed_frame(
                                msg, event_name, stream_key, routing_target, dedup_hit=True)
                            return
                    if _dd_reason and "in-flight" in _dd_reason:
                        # 评审意见 #201852881：与 final 面同有界循环（round-r 形制）——
                        # 重试仍 in-flight 继续等待第三方新预留结算，耗尽即 fail-open。
                        _dd_reason, dedup_token = await self._dedup_settle_retry(
                            _dd_sess, f"{stream_key}\0flush", content_str,
                            _dd_reason, dedup_token, "flush",
                        )
                    if _dd_reason:
                        logger.warning(
                            "[FeishuChannel][P2-dedup] duplicate status flush dropped: chat=%s reason=%s",
                            _dd_sess[:16], _dd_reason,
                        )
                        await self._cleanup_suppressed_frame(
                            msg, event_name, stream_key, routing_target, dedup_hit=True)
                        return
            else:
                buffered_text = ""
                if event_name == "chat.final":
                    buffered_text = self._stream_text_buffers.pop(stream_key, "")
                elif event_name in {"chat.error", "chat.interrupt_result"}:
                    self._stream_text_buffers.pop(stream_key, None)
                    if event_name == "chat.error" and stream_key:
                        self._errored_stream_keys.add(stream_key)
                content_str = self._extract_message_content(msg)
                is_complete = msg.payload.get("is_complete", False)
                if is_complete:
                    content_str = self._merge_stream_and_final_content(
                        buffered_text,
                        content_str,
                    )

            # ── V2: routing_target.delivery 优先 ──
            if route_delivery is not None and route_delivery.chat_id:
                receive_id = route_delivery.chat_id
                id_type = route_delivery.id_type or "chat_id"
            else:
                receive_id, id_type = self._extract_receive_info(msg)
            payload = getattr(msg, "payload", None) or {}

            # ── V2: private intent 的 teammate 输出，用卡片格式（不带 @mention）──
            is_private_teammate_output = (
                routing_target is not None
                and routing_target.intent == "private"
                and isinstance(payload, dict)
                and payload.get("role") == "teammate"
                and event_name in ("chat.final", "chat.tool_call", "chat.tool_result")
            )
            if is_private_teammate_output and content_str.strip():
                member_name = str(payload.get("member_name") or "")
                card = {
                    "config": {"wide_screen_mode": True},
                    "header": {
                        "title": {"tag": "plain_text", "content": f"🤖 {member_name}"},
                        "template": "teal",
                    },
                    "elements": self._build_feishu_card_elements(content_str),
                }
                card_json = json.dumps(card, ensure_ascii=False)
                request_id = str(msg.id or "").strip()
                if request_id and msg.event_type != EventType.HEALTH_CHECK_RELAY:
                    self._clear_group_progress_state(request_id)
                await self._create_and_send_message(
                    FeishuMessageSendRequest(
                        receive_id=receive_id,
                        id_type=id_type,
                        msg_type="interactive",
                        content=card_json,
                        log_label=f"teammate_private:{member_name}",
                    )
                )
                self._commit_delivery_dedup(dedup_token)
                # 评审意见 #208200635：特殊成功分支同样入最近终帧指纹——同请求号
                # 重投因 request_seen_before 豁免而不带 token 通过预留，若此面不留
                # 指纹，重投帧会再次走本分支重复发送（普通终帧路径有指纹兜底）。
                self._store_p2_final_fingerprint(
                    stream_key, content_str,
                    self._p2_dedup_session(
                        meta, msg,
                        routing_target.delivery if routing_target is not None else None,
                    ),
                )
                return

            skills_card_content = self._build_skills_list_card_content(payload, event_name)
            if skills_card_content:
                request_id = str(msg.id or "").strip()
                if request_id and msg.event_type != EventType.HEALTH_CHECK_RELAY:
                    self._clear_group_progress_state(request_id)
                await self._send_feishu_message(receive_id, id_type, skills_card_content, msg.id)
                self._commit_delivery_dedup(dedup_token)
                # 评审意见 #208200635：同上一分支——skills 卡片面同样以实际发送正文
                # （content_str）和目标维度入账，堵住重投帧的独立重复投递缺口。
                self._store_p2_final_fingerprint(
                    stream_key, content_str,
                    self._p2_dedup_session(
                        meta, msg,
                        routing_target.delivery if routing_target is not None else None,
                    ),
                )
                return
            if (
                msg.event_type == EventType.HEALTH_CHECK_RELAY
                and isinstance(payload, dict)
                and payload.get("health_check")
            ):
                content_str = str(payload.get("health_check"))

            if not content_str.strip():
                logger.warning("飞书发送：消息内容为空，跳过发送")
                return

            request_id = str(msg.id or "").strip()
            if request_id and msg.event_type != EventType.HEALTH_CHECK_RELAY:
                self._clear_group_progress_state(request_id)

            # 过滤群聊消息中的用户敏感信息
            content_str = self._filter_user_info_for_group(content_str, meta)
            # 兜底：chat.final 中提到了 workspace 文件但 LLM 未调用 send_file_to_user 时，
            # 自动提取文件路径并发送，避免用户收不到文件。
            if (
                event_name == "chat.final"
                and self.config.enable_file_upload
                and self._file_service
            ):
                req_id = str(getattr(msg, "id", "") or "")
                already_sent = self._already_sent_file_paths(req_id)
                detected_files = [
                    fp for fp in self._detect_workspace_files(content_str)
                    if os.path.abspath(fp) not in already_sent
                ]
                if detected_files:
                    logger.info(
                        "飞书兜底文件发送：从 chat.final 中检测到 %d 个未发送文件: %s",
                        len(detected_files),
                        detected_files,
                    )
                    for fp in detected_files:
                        try:
                            if is_image_file(fp):
                                await self._send_image_message(receive_id, id_type, fp)
                            elif is_audio_file(fp):
                                await self._send_audio_message(receive_id, id_type, fp, os.path.basename(fp))
                            elif is_video_file(fp):
                                await self._send_video_message(receive_id, id_type, fp, os.path.basename(fp))
                            else:
                                await self._send_file_card(receive_id, id_type, fp, os.path.basename(fp))
                        except Exception as file_err:
                            logger.error("飞书兜底文件发送失败: %s %s", fp, file_err)

            # 群聊数字分身回复到群聊时，@发送人
            if msg.group_digital_avatar and id_type == "chat_id":
                mention_user_id = str(
                    meta.get("interaction_mention_user_id") or ""
                ).strip()
                sender_open_id = str(
                    meta.get("im_sender_user_id")
                    or meta.get("open_id")
                    or ""
                ).strip()
                at_user_id = mention_user_id or sender_open_id
                if at_user_id and not at_user_id.startswith("bot"):
                    content_str = f"<at id={at_user_id}></at>\n{content_str}"

            # ── V2: routing_target.mention_member_ids 注入 @ 标签 ──
            if id_type == "chat_id":
                if route_mention_all:
                    # @所有人：使用飞书 <at id=all></at> 标签
                    content_str = f"<at id=all></at>\n{content_str}"
                elif route_mention_member_ids:
                    for uid in route_mention_member_ids:
                        if uid and not uid.startswith("bot"):
                            content_str = f"<at id={uid}></at> {content_str}"

            card_content = self._build_card_content(content_str)
            await self._send_feishu_message(receive_id, id_type, card_content, msg.id)
            self._commit_delivery_dedup(dedup_token)
            # 评审意见 #200722011：投递成功后留存最近终帧入账指纹（独立于 cardkit
            # 缓冲生命周期），供缓冲清空后的重投帧比对。
            if dedup_token is not None:
                self._store_p2_final_fingerprint(stream_key, _dedup_text, _fp_target)

            if msg.group_digital_avatar and self._should_send_interaction_ack(meta):
                asyncio.create_task(self._send_interaction_ack(meta, content_str))
            elif msg.group_digital_avatar and self._should_send_group_ack(meta):
                group_chat_id = str(meta.get("feishu_chat_id") or "").strip()
                if group_chat_id and group_chat_id != receive_id:
                    asyncio.create_task(self._send_group_ack(meta, content_str))

            try:
                chat_id = ""

                if not chat_id:
                    meta = getattr(msg, "metadata", None) or {}
                    reply_scope = str(meta.get("reply_scope") or "").strip().lower()

                    if reply_scope == "dm" and id_type == "open_id":
                        chat_id = receive_id
                    elif id_type == "chat_id":
                        chat_id = receive_id
                    else:
                        chat_id = meta.get("feishu_chat_id") or ""

                # 记录机器人回复消息到群聊历史中去（仅数字分身模式）
                if chat_id and self.config.group_digital_avatar:
                    self._message_storage.add_message_to_memory(
                            chat_id=chat_id,
                            message={
                            "message_id": f"bot_{int(time.time() * 1000)}_{msg.id}",
                            "content": content_str,
                            "timestamp": int(time.time() * 1000),
                            "msg_type": "interactive",
                            "open_id": f"bot_{self.config.app_id}",
                            "chat_type": "bot_reply",
                        }
                    )
            except Exception as e:
                logger.warning(f"记录机器人回复消息失败: {e}")

        except Exception as e:
            logger.error(f"发送飞书消息时发生异常: {e}")
            raise
        finally:
            # D4：未 commit 的预留在此回滚（commit 成功路径 token 已轮换为 None，
            # abort 幂等无副作用）；覆盖全部异常与提前返回路径。
            self._abort_delivery_dedup(dedup_token)

    async def _handle_cardkit_streaming_event(
        self,
        msg: Message,
        event_name: str,
        payload: dict[str, Any],
        metadata: dict[str, Any],
        delivery: DeliveryTarget | None,
    ) -> bool:
        """Route model output to one CardKit card while it is being generated."""
        if event_name not in {
            "chat.delta",
            "chat.final",
            "chat.error",
            "chat.interrupt_result",
            "chat.processing_status",
            "chat.tool_call",
            "chat.tool_result",
            "todo.updated",
        }:
            return False
        if event_name in {"chat.tool_call", "chat.tool_result", "todo.updated"}:
            return True
        if (
            event_name == "chat.interrupt_result"
            and payload.get("intent") in {"pause", "resume"}
            and payload.get("has_active_task") is True
        ):
            return True

        if delivery is not None and delivery.chat_id:
            receive_id = delivery.chat_id
            id_type = delivery.id_type or "chat_id"
        else:
            receive_id, id_type = self._extract_receive_info(msg)
        if not receive_id:
            return False
        key = f"{msg.id}\0{receive_id}\0{id_type}"
        session = self._cardkit_sessions.get(key)

        if event_name == "chat.processing_status":
            if payload.get("is_processing") is False:
                # 同一轮可能收到多条终态帧。第一条把卡片 finalize 掉并弹掉会话，
                # 之后每条都拿不到 session，回落到通用的 "[状态] 已完成" 文本并
                # 真的再发一条消息 —— 用户看到的就是重复气泡。这里按
                # (request, 投递目标, 轮次) 只认第一条成功 finalize 的终态：
                # - 标记只在 finalize 成功后写入；session 缺失或 CardKitError
                #   返回 False 时不消耗标记，后续重试/回落不受影响。
                # - 轮次 id（team 帧的 rid）进入标记键：上一轮迟到的 true 只会
                #   撤销上一轮自己的标记，不会放行本轮重复终态。
                terminal_key = self._status_terminal_key(msg, receive_id, id_type, payload)
                if self._status_terminals.contains(terminal_key):
                    return True
                if session is None:
                    return False
                # 评审意见 #200634425（2026-11-13）：卡片会话在席的终态帧此前
                # finalize 后直接返回、全程不经预留——首条终帧正文未入去重账，网关重投
                # 同文帧在会话弹出后按新文放行二次全文投递。修正：与 chat.final 面同形制
                # 入账（会话键含 tgt 路由维度、正文＝merge(cardkit 缓冲, 帧正文)），
                # finalize 成功 commit、失败 abort；同文重复终帧（预留命中）维持空文本
                # 收尾不补写最终快照（round-i 空文本契约），孤儿预留 abort。
                _dd_sess = self._p2_dedup_session(metadata, msg, delivery)
                _dd_text = self._merge_stream_and_final_content(
                    self._cardkit_buffers.get(key, ""),
                    self._extract_message_content(msg),
                )
                _dd_rid = str(getattr(msg, "id", "") or "")
                dd_reason, dd_token = self._delivery_dedup.try_reserve(
                    _dd_sess, _dd_rid, _dd_text
                )
                if dd_reason and "in-flight" in dd_reason:
                    # 评审意见 #201852881：与 final/冲刷面同有界循环——重试仍 in-flight
                    # （第三方同文帧抢预留）继续等该新预留结算再试，耗尽即 fail-open。
                    dd_reason, dd_token = await self._dedup_settle_retry(
                        _dd_sess, _dd_rid, _dd_text, dd_reason, dd_token, "cardkit",
                    )
                ok = await self._finalize_cardkit_session(key, session, "")
                if ok and not dd_reason:
                    self._commit_delivery_dedup(dd_token)
                    # 评审意见 #200722011：cardkit 终帧面投递成功同样留存最近终帧
                    # 入账指纹（键＝msg.id，与 send() 的 stream_key 同源）。
                    if dd_token is not None:
                        self._store_p2_final_fingerprint(str(getattr(msg, "id", "") or ""), _dd_text, _dd_sess)
                else:
                    self._abort_delivery_dedup(dd_token)
                if ok:
                    self._status_terminals.remember(terminal_key)
                return ok
            # team 模式信使流只产 processing_status 没 delta：lazy 不创建 session，
            # 等首个 chat.delta 抵达时再 lazy 创建。否则空卡片永不被 finalize → 白框。
            # mode 由 message_handler._send_processing_status 从 _stream_modes 透传，
            # 随消息在网关进程内流动，分进程/分布式部署同样可靠（不依赖会话磁盘）。
            if is_team_mode(metadata.get("mode")):
                return True
            started = await self._start_cardkit_session(key, receive_id, id_type)
            if started:
                # 同一 request 重新变忙（续跑、补问）并成功打开新卡片会话后，
                # 才撤销该轮终态标记，让新的终态照常渲染。
                self._status_terminals.forget(
                    self._status_terminal_key(msg, receive_id, id_type, payload)
                )
            return started

        if event_name == "chat.delta":
            if not await self._start_cardkit_session(key, receive_id, id_type):
                return False
            session = self._cardkit_sessions[key]
            text = self._cardkit_buffers.get(key, "") + self._extract_message_content(msg)
            self._cardkit_buffers[key] = text
            session.replace(self._filter_user_info_for_group(text, metadata))
            return True

        if event_name == "chat.final" and payload.get("is_complete") is False:
            if not await self._start_cardkit_session(key, receive_id, id_type):
                return False
            session = self._cardkit_sessions[key]
            text = self._merge_stream_and_final_content(
                self._cardkit_buffers.get(key, ""), self._extract_message_content(msg)
            )
            self._cardkit_buffers[key] = text
            session.replace(self._filter_user_info_for_group(text, metadata))
            return True

        if event_name == "chat.final" and session is None:
            if not await self._start_cardkit_session(key, receive_id, id_type):
                return False
            session = self._cardkit_sessions[key]
        if session is None:
            return False

        terminal_text = self._extract_message_content(msg)
        text = self._merge_stream_and_final_content(
            self._cardkit_buffers.get(key, ""), terminal_text
        )
        return await self._finalize_cardkit_session(
            key,
            session,
            self._filter_user_info_for_group(text, metadata),
        )

    async def _start_cardkit_session(
        self,
        key: str,
        receive_id: str,
        id_type: str,
    ) -> bool:
        async with self._cardkit_lock:
            if key in self._cardkit_sessions:
                return True
            if self._cardkit_client is None:
                self._cardkit_client = FeishuCardKitClient(
                    self.config.app_id, self.config.app_secret
                )

            async def send_card(content: str) -> None:
                await self._create_and_send_message(
                    FeishuMessageSendRequest(
                        receive_id=receive_id,
                        id_type=id_type,
                        msg_type="interactive",
                        content=content,
                        log_label="cardkit_stream",
                    )
                )

            session = FeishuStreamingSession(self._cardkit_client, send_card)
            try:
                await session.start()
            except Exception:
                request_id, _, target_type = key.partition("\0")
                logger.warning(
                    "创建飞书流式卡片失败: request_id=%s target_type=%s",
                    request_id,
                    target_type.rsplit("\0", 1)[-1],
                    exc_info=True,
                )
                return False
            self._cardkit_sessions[key] = session
            return True

    async def _finalize_cardkit_for_message(
        self,
        msg: Message,
        delivery: DeliveryTarget | None,
    ) -> None:
        """结束与当前消息 id 绑定的流式 CardKit 会话。

        只由权限审批发卡前调用。ask_user 共用同一事件类型，提前关闭会让
        用户作答后的正文另开一张卡。缓冲区存的是未脱敏原文，写回前按群聊规则过滤。
        """
        if delivery is not None and delivery.chat_id:
            receive_id = delivery.chat_id
            id_type = delivery.id_type or "chat_id"
        else:
            receive_id, id_type = self._extract_receive_info(msg)
        if not receive_id:
            return
        msg_id = str(getattr(msg, "id", "") or "").strip()
        if not msg_id:
            return
        key = f"{msg_id}\0{receive_id}\0{id_type}"
        session = self._cardkit_sessions.get(key)
        if session is None:
            return
        metadata = msg.metadata if isinstance(msg.metadata, dict) else {}
        buffered = self._filter_user_info_for_group(
            self._cardkit_buffers.get(key, ""),
            metadata,
        )
        await self._finalize_cardkit_session(key, session, buffered)

    @staticmethod
    def _status_terminal_key(
        msg: Message, receive_id: str, id_type: str, payload: dict[str, Any],
    ) -> str:
        """终态标记键：request × 投递目标，帧带轮次 rid 时再分轮。"""
        base = f"{msg.id}\0{receive_id}\0{id_type}"
        round_id = str(payload.get("rid") or "")
        return f"{base}\0{round_id}" if round_id else base

    async def _dedup_settle_retry(
        self,
        session: str,
        request_id: str,
        text: str,
        reason: "str | None",
        token: "str | None",
        surface: str,
    ) -> "tuple[str | None, str | None]":
        """评审意见 #202615216：final/冲刷/cardkit 三处「有界等待结算→重试预留→
        耗尽 fail-open」循环语义同源但三份复制，收敛为单一实现防漂移。
        返回 (reason, token)；reason=None 表示 fail-open 放行。"""
        for _round in range(self._dedup_settle_max_rounds):
            if not await self._delivery_dedup.wait_settle(
                session, text, self._dedup_settle_wait):
                # round-o P3（verdict 200088550）：有界等待仅收窄双丢——超时即
                # fail-open 放行投递（at-most-once→at-least-once 切换同口径）。
                logger.warning(
                    "[FeishuChannel][P2-dedup] settle wait timed out on %s, fail-open deliver: chat=%s req=%s",
                    surface, session[:16], request_id,
                )
                return None, token
            reason, token = self._delivery_dedup.try_reserve(session, request_id, text)
            if not (reason and "in-flight" in reason):
                return reason, token
            if _round >= self._dedup_settle_max_rounds - 1:
                logger.warning(
                    "[FeishuChannel][P2-dedup] settle rounds exhausted on %s, fail-open deliver: chat=%s req=%s",
                    surface, session[:16], request_id,
                )
                return None, token
        return reason, token

    async def _finalize_cardkit_session(
        self,
        key: str,
        session: FeishuStreamingSession | None,
        final_text: str,
    ) -> bool:
        if session is None:
            return False
        try:
            await session.finalize(final_text)
            return True
        except Exception:
            # 评审意见 #202615220：finalize 的网络/超时/属性类异常同样会击穿调用方，
            # 导致调用侧 commit/abort 语义二选一被跳过、去重预留泄漏至 TTL。统一在此
            # 兜住并以 False 返回，由调用方走 abort 回收预留。
            request_id, _, target_type = key.partition("\0")
            logger.warning(
                "完成飞书流式卡片失败(异常兜底，预留由调用方 abort 回收): request_id=%s target_type=%s",
                request_id,
                target_type.rsplit("\0", 1)[-1],
                exc_info=True,
            )
            # 评审意见 #202644735：卡片已流出增量时，finalize 异常按「内容已投递」
            # 处理（返回 True）——返回 False 会让调用方回退再投全文，与卡内已实时
            # 展示内容构成二次投递；流式增量用户已见，仅缺收尾快照。未流出任何
            # 增量时仍返回 False，由调用方回退投递全文（恰好一次，无重复）。
            return bool(self._cardkit_buffers.get(key, "").strip())
        finally:
            self._cardkit_sessions.pop(key, None)
            self._cardkit_buffers.pop(key, None)

    async def _cleanup_suppressed_frame(
        self,
        msg: Message,
        event_name: str,
        stream_key: str,
        routing_target: RoutingTarget | None,
        *,
        dedup_hit: bool = False,
    ) -> None:
        """守卫拦截帧的收尾：弹出增量缓冲、回收 cardkit 会话、清理群进度状态。

        守卫提前 return 不得绕过正常 chat.final 路径的收尾，否则增量缓冲按请求
        线性残留、流式卡片永久停在「生成中」、群进度状态泄漏（atomgit gw49-1／
        gw50-4）。cardkit 会话以已流出的 cardkit 缓冲文本 finalize 收尾（无文本产出
        则空文本收尾＝飞书允许的空摘要 close_card），保证卡片不悬停「生成中」、
        内容与已流出一致。口径澄清（round-h P3）：流式路径 delta 已实时推入卡片、
        拦截发生在终帧——已展示增量无法在渠道内收回（飞书 cardkit 无撤回语义），
        本收尾不是「阻止预渲染」手段；非流式路径（无卡片会话）拦截即全文不投递。
        D1：processing_status 仅终态（is_processing is False）收尾——中间帧命中
        抑制时卡片/缓冲保持打开，与正常路径 2770 一带的 is_processing 契约一致。
        P2①：非终态事件集合外帧不弹缓冲（pop 在终态门后），终帧缓冲不丢失。
        """
        if event_name == "chat.processing_status":
            frame_payload = getattr(msg, "payload", None) or {}
            if not isinstance(frame_payload, dict) or frame_payload.get("is_processing") is not False:
                return
        # round-e P2#2：chat.final 的 is_complete=False 部分帧属非终态——不提前
        # finalize 卡片会话（提前 close 会让后续合法终帧新开第二张卡片）。
        # round-w（verdict 200184387）契约收窄：被拦截部分帧的增量缓冲不再保留——
        # 拦截内容本就不得投递，残留缓冲可被终态冲刷面再次投递（回声记录超窗、
        # 缓冲为已投递正文超集等形态）。卡片会话仍不提前收尾，仅清文本缓冲。
        if event_name == "chat.final":
            frame_payload = getattr(msg, "payload", None) or {}
            if isinstance(frame_payload, dict) and frame_payload.get("is_complete") is False:
                self._stream_text_buffers.pop(stream_key, None)
                return
        # round-m P3：群进度状态清理移到终态成员门之后——非终态抑制帧（delta 等）
        # 不得产生终态副作用（与函数「非终态无终态副作用」契约一致，防御性顺序）。
        if event_name not in {"chat.final", "chat.error", "chat.interrupt_result", "chat.processing_status"}:
            return
        request_id = str(getattr(msg, "id", "") or "").strip()
        if request_id and getattr(msg, "event_type", None) != EventType.HEALTH_CHECK_RELAY:
            self._clear_group_progress_state(request_id)
        # round-s P3（verdict 200147104）：终态抑制收尾同步撤销 errored 标记——
        # 与正常终态冲刷路径（discard）清理契约对齐，防 `_errored_stream_keys`
        # 随抑制帧单调增长（chat.error 登记后终帧被拦截则永无 discard 点）。
        self._errored_stream_keys.discard(stream_key)
        # P2①：缓冲弹出必须在终态门之后——非终态抑制帧（如 delta）命中收尾时
        # 缓冲仍要留给后续终帧，此处弹出会永久丢失已流出文本。
        buffered = self._stream_text_buffers.pop(stream_key, "")
        # round-g P2：镜像正常路径（2574-2577）的 errored 记账——被抑制的
        # chat.error 若不登记，后续终态 processing_status 会补发「[状态] 已完成」。
        if event_name == "chat.error" and stream_key:
            self._errored_stream_keys.add(stream_key)
        delivery = routing_target.delivery if routing_target is not None else None
        if delivery is not None and delivery.chat_id:
            receive_id = delivery.chat_id
            id_type = delivery.id_type or "chat_id"
        else:
            try:
                receive_id, id_type = self._extract_receive_info(msg)
            except Exception:
                # 评审意见 #201580058：此时增量缓冲已弹出、群进度状态已清理，
                # 不得再半程返回——cardkit 会话/卡片缓冲须按请求号前缀回收，
                # 以已流出文本收尾，保证流式卡片不永久停留「生成中」。
                await self._reclaim_cardkit_sessions_by_prefix(request_id, buffered, msg)
                logger.debug(
                    "[FeishuChannel][guard-cleanup] receive info unavailable: req=%s", request_id
                )
                return
        key = f"{getattr(msg, 'id', '')}\0{receive_id}\0{id_type}"
        # 评审意见 #208190502：会话在 finalize 之前弹出，会让并发 delta／重投帧
        # 看到键已不存在而新建第二张卡片（且无人收尾）。改为 finalize 期间保留键位
        # （并发帧复用同一会话），弹出统一放 finally，保证「一请求一卡片」。
        session = self._cardkit_sessions.get(key)
        if session is None:
            self._cardkit_buffers.pop(key, None)
            # 评审意见 #201604041：接收解析成功但精确（请求号，接收目标）键未命中任何既有
            # cardkit 会话（重投帧路由目标与创建会话的原始帧漂移、metadata 降级回退接收
            # 目标、多目标扇出下受抑帧归属非精确键目标）——只清缓冲即返回同样是半程清理：
            # 缓冲已弹出、群进度已清，卡片永久「生成中」。与异常分支共用同一清理契约：
            # 按请求号前缀回收会话并以已流出正文收尾。
            await self._reclaim_cardkit_sessions_by_prefix(
                request_id, buffered, msg, dedup_hit=dedup_hit
            )
            return
        card_buffered = self._cardkit_buffers.pop(key, "")
        # round-i P2：去重命中不以重复正文收尾卡片——finalize 空文本只关闭卡片
        # （飞书空摘要 close_card 合法，且不回写内容）；delta 阶段已推送的增量
        # 渠道内不可收回（cardkit 无撤回语义），终帧全文不再补写。
        text = "" if dedup_hit else (card_buffered or buffered)
        try:
            await session.finalize(self._filter_user_info_for_group(
                text, dict(getattr(msg, "metadata", None) or {})
            ))
        except Exception:
            logger.warning(
                "[FeishuChannel][guard-cleanup] cardkit finalize failed: req=%s",
                request_id, exc_info=True,
            )
        finally:
            # 评审意见 #208190502：收尾完成后再摘键（含异常/取消路径），
            # 期间并发帧走 _start_cardkit_session 的「已存在即复用」分支。
            self._cardkit_sessions.pop(key, None)
            # 评审意见 #208200638：finalize 期间并发 delta／重投帧会复用同一会话
            # 重新写入卡片缓冲；此前 finally 只摘会话键不摘缓冲，孤儿文本会被同键
            # 新会话继续拼接。会话与缓冲同生命周期，一并清理。
            self._cardkit_buffers.pop(key, None)

    async def _reclaim_cardkit_sessions_by_prefix(
        self, request_id: str, fallback_text: str, msg: Message, *, dedup_hit: bool = False,
    ) -> None:
        """按请求号前缀回收 cardkit 会话并以已流出正文收尾（评审意见 #201580058/#201604041）。

        两种半程清理形态共用同一清理契约：接收目标解析失败，以及接收解析成功但
        精确键未命中（路由目标漂移／metadata 降级／多目标扇出归属非精确键）——
        均不得在增量缓冲已弹出后把卡片永久留「生成中」。去重命中按终帧契约以空
        文本收尾（重复正文不收卡，与精确键路径 round-i P2 语义一致）。
        """
        if not request_id:
            return
        _req_prefix = f"{request_id}\x00"
        for _k, _s in list(self._cardkit_sessions.items()):
            if not _k.startswith(_req_prefix):
                continue
            _b = self._cardkit_buffers.pop(_k, "")
            text = "" if dedup_hit else (_b or fallback_text)
            try:
                await _s.finalize(self._filter_user_info_for_group(
                    text, dict(getattr(msg, "metadata", None) or {})
                ))
            except Exception:
                logger.warning(
                    "[FeishuChannel][guard-cleanup] prefix finalize failed: req=%s",
                    request_id, exc_info=True,
                )
            finally:
                # 评审意见 #208190502 同契约：前缀回收也在收尾后摘键。
                self._cardkit_sessions.pop(_k, None)

    def _p2_dedup_session(self, metadata: dict, msg: Message,
                          route_delivery: "DeliveryTarget | None") -> str:
        """P2 去重会话键（verdict 200634425 抽单源）：feishu_chat_id 优先回退
        session_id，并入真实投递目标 tgt 维度——与 chat.final/冲刷面既有形制同源。"""
        sess = str(metadata.get("feishu_chat_id") or "").strip() or str(getattr(msg, "session_id", "") or "")
        if route_delivery is not None and getattr(route_delivery, "chat_id", ""):
            # 评审意见 #200900174：跨分支键形制统一——始终含 id_type（缺失默认
            # chat_id），重投帧与原始帧走不同路由分支时同目标同键，账本不静默漏判。
            _ditype = str(getattr(route_delivery, "id_type", "") or "chat_id")
            sess = f"{sess}\x00tgt:{_ditype}:{route_delivery.chat_id}"
        else:
            try:
                _rid, _itype = self._extract_receive_info(msg)
                if _rid:
                    sess = f"{sess}\x00tgt:{_itype}:{_rid}"
            except Exception:
                pass
        # P2（atomgit 2026-11-18）：群去重键补发起人维度——同群不同用户先后
        # 发送同文此前被「同会话已投递」跨用户误去重（甲乙同问一句，乙的
        # 答案被吞）。who 取 triggering/principal metadata，回退 msg.user_id
        # （生产入站每帧携发送者 open_id）；无发送者字段帧（DM 透传/合成帧）
        # 维持原键形制，存量账本不漂移。
        _who = str(
            metadata.get("triggering_user_id") or metadata.get("principal_user_id")
            or getattr(msg, "user_id", "") or ""
        ).strip()
        if _who:
            sess = f"{sess}\x00who:{_who}"
        return sess

    def _store_p2_final_fingerprint(self, stream_key: str, text: str,
                                    target: str = "") -> None:
        """留存最近终帧入账指纹（评审意见 #200722011/#200722041/#200722042）。

        评审意见 #201852873：入账值=(实际投递目标 target, 正文) 二元组——同请求号
        跨目标扇出时，另一目标留存的指纹不得压制本目标；读取端
        _p2_fingerprint_for_target 同维过滤（裸 str 历史/测试形制视为不限目标）。

        独立于 cardkit 缓冲生命周期；容量上限 256 淘汰最旧（禁无界增长）；
        空文本不入账。stop() 清理契约见 stop() 内 clear()。
        """
        if not text:
            return
        # 评审意见 #201904599：重复更新先删后插，使条目移到插入序尾部——容量淘汰
        # 随最近一次刷新滚动，反复重投的热键不会挤掉真正久未更新的条目。
        # 评审意见（mingo007 2026-12-08 23:58）：入账值＝「目标→正文」映射——同
        # 请求号先后扇出 A、B 时 B 的写入不得覆盖 A 的指纹，否则 A 自身重放会因
        # 目标维度不匹配而绕过尾缀兜底再投一次。容量按「请求号×目标」复合条目计
        # （淘汰命中整条 stream_key，禁无界增长；单键目标数另有 32 上限）。
        prev = self._p2_final_fingerprints.pop(stream_key, None)
        if isinstance(prev, dict):
            bucket = dict(prev)
        elif isinstance(prev, str):
            bucket = {"": prev} if prev else {}
        elif isinstance(prev, tuple) and len(prev) == 2:
            # 旧二元组形制（target, text）读入迁移：单目标条目。
            bucket = {prev[0]: prev[1]} if prev[1] else {}
        else:
            bucket = {}
        bucket.pop(target, None)
        bucket[target] = text
        while len(bucket) > _P2_FINGERPRINT_TARGETS_PER_KEY:
            bucket.pop(next(iter(bucket)))  # 同键多目标兜底淘汰最旧
        self._p2_final_fingerprints[stream_key] = bucket
        total = 0
        for value in self._p2_final_fingerprints.values():
            total += len(value) if isinstance(value, dict) else 1
        while total > _P2_FINGERPRINT_MAX_ENTRIES and len(self._p2_final_fingerprints) > 1:
            removed = self._p2_final_fingerprints.pop(next(iter(self._p2_final_fingerprints)))
            total -= len(removed) if isinstance(removed, dict) else 1

    def _p2_fingerprint_for_target(self, stream_key: str, target: str) -> str:
        """评审意见 #201852873：读取端与写入端同维过滤——同请求号多目标扇出时，
        仅目标一致的指纹参与尾缀兜底；其他目标的指纹返回空串（跨目标误杀＝第二
        目标尾缀兜底静默吞帧的修复面）。裸 str（历史/测试形制）视为不限目标原样返回。
        """
        stored = self._p2_final_fingerprints.get(stream_key)
        if not stored:
            return ""
        if isinstance(stored, str):
            return stored  # 历史/测试形制：不限目标
        if isinstance(stored, tuple) and len(stored) == 2:
            tgt, text = stored
            return text if tgt == target else ""
        # 「目标→正文」映射：精确目标优先；空键＝迁移而来的不限目标条目。
        return stored.get(target) or stored.get("") or ""

    def _commit_delivery_dedup(self, token: "str | None") -> None:
        """reservation 第二段：投递成功落库（reserved→delivered，TTL 自 commit 起算）。"""
        if token is None:
            return
        try:
            self._delivery_dedup.commit(token)
        except Exception:
            logger.debug("[FeishuChannel][P2-dedup] commit after delivery failed", exc_info=True)

    def _abort_delivery_dedup(self, token: "str | None") -> None:
        """投递失败/异常回滚预留；commit 成功路径 token 已轮换，此处幂等空转。"""
        if token is None:
            return
        try:
            self._delivery_dedup.abort(token)
        except Exception:
            logger.debug("[FeishuChannel][P2-dedup] abort reservation failed", exc_info=True)

    def _detect_workspace_files(self, text: str) -> list[str]:
        """从文本中提取 workspace 下实际存在的文件路径。

        用于兜底检测 LLM 提到但未通过 send_file_to_user 发送的文件。
        支持两种模式：
        1. 完整绝对路径：/home/xxx/.jiuwenswarm/agent/workspace/xxx.docx
        2. 仅文件名：'xxx.docx' 或 "xxx.docx"——在 workspace 目录下查找
        """
        from agent_gateway.common.paths import get_agent_workspace_dir
        workspace_dir = str(get_agent_workspace_dir())
        return resolve_workspace_files(
            workspace_dir,
            paths=(m.group().rstrip(".,;:!?)") for m in _workspace_path_pattern(workspace_dir).finditer(text)),
            filenames=(m.group(1) for m in _WORKSPACE_FILE_NAME_PATTERN.finditer(text)),
        )

    @staticmethod
    def _merge_stream_and_final_content(stream_text: str, final_text: str) -> str:
        """合并流式累积文本和 final 文本，优先保留信息更完整的一侧。"""
        stream_text = stream_text or ""
        final_text = final_text or ""
        if not stream_text.strip():
            return final_text
        if not final_text.strip():
            return stream_text
        if stream_text == final_text:
            return final_text
        if final_text.startswith(stream_text):
            return final_text
        if stream_text.startswith(final_text):
            return stream_text
        return final_text if len(final_text) >= len(stream_text) else stream_text

    def _extract_receive_info(self, msg: Message) -> tuple[str, str]:
        """
        从消息对象中提取接收者ID和ID类型。
        优先使用 metadata 中的平台身份（feishu_chat_id / feishu_open_id），
        避免 \new_session 覆盖 session_id 后导致 Invalid ids。

        Args:
            msg: 消息对象

        Returns:
            tuple: (接收者ID, ID类型)
        """
        meta = getattr(msg, "metadata", None) or {}
        receive_id = ""
        id_type = "open_id"

        # 0) 群聊数字分身场景：仅当 outbound pipeline 确认 reply_scope=dm 时，
        #    才用 reply_candidate_feishu_open_id 作为私发目标；
        #    否则 candidate 仅作为候选，不影响实际发送路由。
        reply_scope = str(meta.get("reply_scope") or "").strip().lower()
        if reply_scope == "dm":
            # 优先使用 reply_candidate_feishu_open_id（由 outbound pipeline 设置）
            # 兼容 reply_feishu_open_id（由入站阶段 sender_is_target_user 场景设置）
            reply_candidate_open_id = (
                meta.get("reply_candidate_feishu_open_id")
                or meta.get("reply_feishu_open_id")
                or ""
            ).strip()
            if reply_candidate_open_id:
                receive_id = reply_candidate_open_id
                id_type = "open_id"

        # 1) 优先用 metadata 中的平台身份
        if not receive_id:
            feishu_chat_id = (meta.get("feishu_chat_id") or "").strip()
            feishu_open_id = (meta.get("feishu_open_id") or "").strip()

            if feishu_chat_id:
                receive_id = feishu_chat_id
                id_type = "chat_id" if feishu_chat_id.startswith("oc_") else "open_id"
            elif feishu_open_id:
                receive_id = feishu_open_id
                id_type = "open_id"

        # 2) 若 metadata 中没有平台身份，则使用配置中的 chat_id 作为固定推送目标
        if not receive_id:
            cfg_chat_id = getattr(self.config, "chat_id", "") or ""
            cfg_chat_id = cfg_chat_id.strip()
            if cfg_chat_id:
                receive_id = cfg_chat_id
                id_type = "chat_id" if cfg_chat_id.startswith("oc_") else "open_id"

        # 2b) 最近一次会话（收消息时写入 config / 内存），避免 supplement 等路径丢 metadata 后误用 session_id
        if not receive_id:
            last_cid = str(getattr(self.config, "last_chat_id", "") or "").strip()
            last_oid = str(getattr(self.config, "last_open_id", "") or "").strip()
            if last_cid:
                receive_id = last_cid
                id_type = "chat_id" if last_cid.startswith("oc_") else "open_id"
            elif last_oid:
                receive_id = last_oid
                id_type = "open_id"

        # 3) 仍然没有，则回退到 session_id / id（兼容旧逻辑）
        if not receive_id:
            receive_id = getattr(msg, "session_id", None) or msg.id or ""
            if receive_id.startswith("oc_"):
                id_type = "chat_id"
            else:
                id_type = "open_id"
            logger.warning(f"飞书回发未找到有效平台身份，使用回退值: {receive_id}")

        return receive_id, id_type

    def _extract_message_content(self, msg: Message) -> str:
        """
        从消息对象中提取内容字符串。

        Args:
            msg: 消息对象

        Returns:
            str: 消息内容字符串
        """
        payload = msg.payload if isinstance(msg.payload, dict) else {}
        event_name = getattr(msg.event_type, "value", None) or payload.get("event_type") or ""

        if event_name == "chat.tool_call":
            tool_info = payload.get("tool_call", payload)
            if isinstance(tool_info, dict):
                tool_name = tool_info.get("tool_name") or tool_info.get("name") or "unknown_tool"
                args = (
                    tool_info.get("arguments")
                    or tool_info.get("args")
                    or tool_info.get("input")
                    or tool_info.get("params")
                )
                args_text = self._truncate_text(self._extract_preferred_text(args), max_len=240)
                return f"[工具调用] {tool_name}" if not args_text else f"[工具调用] {tool_name}\n参数: {args_text}"
            tool_text = self._extract_preferred_text(tool_info)
            tool_text = self._truncate_text(tool_text, max_len=160)
            return f"[工具调用] {tool_text}" if tool_text else "[工具调用]"

        if event_name == "chat.tool_result":
            tool_name = payload.get("tool_name") or "unknown_tool"
            result_text = self._extract_tool_result_text(payload.get("result"))
            return f"[工具结果] {tool_name}" if not result_text else f"[工具结果] {tool_name}\n{result_text}"

        if event_name == "todo.updated":
            todos = payload.get("todos")
            if not isinstance(todos, list) or not todos:
                return "[待办更新]"
            total = len(todos)
            completed = 0
            running = 0
            pending = 0
            cancelled = 0
            for item in todos:
                if not isinstance(item, dict):
                    continue
                status = str(item.get("status", "")).strip().lower()
                if status == "completed":
                    completed += 1
                elif status == "running":
                    running += 1
                elif status in ("cancelled", "canceled"):
                    cancelled += 1
                else:
                    # waiting/pending/unknown 统一归为待处理
                    pending += 1
            return (
                f"[待办更新] 已完成 {completed}/{total}"
                f"｜进行中 {running}"
                f"｜待处理 {pending}"
                f"｜已取消 {cancelled}"
            )

        if event_name == "chat.error":
            error_text = self._extract_preferred_text(payload.get("error"))
            return f"[错误] {error_text}" if error_text else "[错误] 未知错误"

        if event_name == "chat.processing_status":
            is_processing = payload.get("is_processing")
            if is_processing is True:
                return "[状态] 处理中"
            if is_processing is False:
                return "[状态] 已完成"
            return ""

        if event_name == "chat.interrupt_result":
            return self._extract_preferred_text(payload.get("message")) or "[状态] 任务已中断"

        if event_name in {"health_check.relay", "heartbeat.relay"}:
            return self._extract_preferred_text(payload.get("health_check"))

        # Gateway/Agent 响应在 payload.content，直接发送可能在 params.content
        content_str = (msg.params or {}).get("content") or payload.get("content") or ""
        if isinstance(content_str, dict):
            content_str = content_str.get("output", content_str)
        text = self._truncate_text(self._extract_preferred_text(content_str), max_len=4000)
        if text:
            return text

        # 最后仅尝试提取可读字段，不再整包透传 JSON，避免渠道侧出现原始结构化噪音。
        return self._extract_preferred_text(payload if payload else msg.payload)

    def _extract_tool_result_text(self, value: Any) -> str:
        """提取工具结果可读摘要，限制长度，避免飞书消息过载。"""
        if isinstance(value, dict):
            for key in ("summary", "message", "output", "result", "content", "text", "error"):
                if key in value:
                    text = self._extract_preferred_text(value.get(key))
                    if text:
                        return self._truncate_text(text, max_len=600)
        text = self._extract_preferred_text(value)
        return self._truncate_text(text, max_len=600)

    @staticmethod
    def _extract_preferred_text(value: Any) -> str:
        """从结构化数据中提取可读文本，避免直接发送 JSON."""
        if value is None:
            return ""
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return ""
            if (
                (text.startswith("{") and text.endswith("}"))
                or (text.startswith("[") and text.endswith("]"))
            ):
                try:
                    parsed = json.loads(text)
                except Exception:
                    # 兼容 Python dict 字符串
                    match = re.search(
                        r"['\"](output|content|text|message|result|error|summary)['\"]\s*:\s*['\"](.+?)['\"]",
                        text,
                        flags=re.DOTALL,
                    )
                    return match.group(2).strip() if match else ""
                extracted = FeishuChannel._extract_preferred_text(parsed)
                return extracted or ""
            return text

        if isinstance(value, dict):
            for key in ("output", "content", "text", "message", "result", "error", "summary"):
                if key in value:
                    extracted = FeishuChannel._extract_preferred_text(value.get(key))
                    if extracted:
                        return extracted
            return ""

        if isinstance(value, list):
            parts: list[str] = []
            for item in value[:3]:
                extracted = FeishuChannel._extract_preferred_text(item)
                if extracted:
                    parts.append(extracted)
            return "\n".join(parts).strip()

        return str(value).strip()

    @staticmethod
    def _truncate_text(text: str, max_len: int = 240) -> str:
        text = (text or "").strip()
        if len(text) <= max_len:
            return text
        return text[:max_len].rstrip() + "..."

    _IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp"})

    @staticmethod
    def _is_image_file(path: str) -> bool:
        """Check if file path has an image extension supported by Feishu."""
        ext = os.path.splitext(path)[1].lower()
        return ext in FeishuChannel._IMAGE_EXTENSIONS

    def _upload_image(self, abs_path: str) -> str | None:
        """Upload an image to Feishu and return the image_key, or None on failure."""
        if not self._api_client:
            return None
        try:
            with open(abs_path, "rb") as f:
                request = (
                    CreateImageRequest.builder()
                    .request_body(
                        CreateImageRequestBody.builder()
                        .image_type("message")
                        .image(f)
                        .build()
                    )
                    .build()
                )
                response = self._api_client.im.v1.image.create(request)

            if not response.success():
                logger.warning(
                    "飞书图片上传失败: code=%s msg=%s path=%s",
                    response.code, response.msg, abs_path,
                )
                return None

            image_key = getattr(response.data, "image_key", None)
            if image_key:
                logger.info("飞书图片上传成功: image_key=%s", image_key)
            return image_key
        except FileNotFoundError:
            logger.warning("飞书图片上传失败: 文件不存在 path=%s", abs_path)
            return None
        except Exception as e:
            logger.error("飞书图片上传异常: %s path=%s", e, abs_path)
            return None

    def _upload_file(self, abs_path: str) -> str | None:
        """Upload a file to Feishu and return the file_key, or None on failure."""
        if not self._api_client:
            return None
        try:
            file_name = os.path.basename(abs_path)
            with open(abs_path, "rb") as f:
                request = (
                    CreateFileRequest.builder()
                    .request_body(
                        CreateFileRequestBody.builder()
                        .file_type("stream")
                        .file_name(file_name)
                        .file(f)
                        .build()
                    )
                    .build()
                )
                response = self._api_client.im.v1.file.create(request)

            if not response.success():
                logger.warning(
                    "飞书文件上传失败: code=%s msg=%s path=%s",
                    response.code, response.msg, abs_path,
                )
                return None

            file_key = getattr(response.data, "file_key", None)
            if file_key:
                logger.info("飞书文件上传成功: file_key=%s", file_key)
            return file_key
        except FileNotFoundError:
            logger.warning("飞书文件上传失败: 文件不存在 path=%s", abs_path)
            return None
        except Exception as e:
            logger.error("飞书文件上传异常: %s path=%s", e, abs_path)
            return None

    async def _send_non_stream_team_hint(self, sender: Any, message: Any) -> None:
        """非流式模式下拦截 Team 相关指令（/mode team、/join）的统一提示。

        与 /mode team 完全相同的校验与报错：当 self.config.enable_streaming 为 False 时，
        向用户回发卡片提示并中止处理。/join 桥接 team session 同样依赖流式路径
        （agent_server 端 team 桥接只存在于 process_message_stream），非流式下无法生效，
        故在此一并拦截。
        """
        try:
            # 提取发送者open_id
            open_id = (
                getattr(getattr(sender, "sender_id", None), "open_id", None) or ""
            )
            # 获取chat_id和判断ID类型
            chat_id = getattr(message, "chat_id", None) or ""
            if chat_id.startswith("oc_"):
                receive_id = chat_id
                id_type = "chat_id"
            else:
                # 私聊场景使用open_id
                receive_id = open_id
                id_type = "open_id"
            hint_text = "⚠️ 非流式模式下不支持 Team 模式，已保持原有模式。\n\n" \
                "如需使用 Team 模式，请在配置中开启流式输出 (enable_streaming: true)。"
            card = self._build_card_content(hint_text)
            await self._send_feishu_message(receive_id, id_type, card, message.message_id)
        except Exception as e:
            logger.warning(f"[FeishuChannel] 发送Team模式提示失败: {e}")

    async def _send_attachment_persist_error(self, message: Any, sender: Any) -> None:
        """决策 D6：附件落盘失败时回发可重试错误提示，整条消息按失败处理。"""
        try:
            open_id = (
                getattr(getattr(sender, "sender_id", None), "open_id", None) or ""
            )
            chat_id = getattr(message, "chat_id", None) or ""
            if chat_id.startswith("oc_"):
                receive_id = chat_id
                id_type = "chat_id"
            else:
                receive_id = open_id
                id_type = "open_id"
            hint_text = "⚠️ 附件处理失败（服务暂不可用），请稍后重试。"
            card = self._build_card_content(hint_text)
            await self._send_feishu_message(receive_id, id_type, card, message.message_id)
        except Exception as e:
            logger.warning(f"[FeishuChannel] 发送附件错误提示失败: {e}")

    def _build_card_content(self, content_str: str) -> str:
        """
        构建飞书卡片内容。

        Args:
            content_str: 消息内容字符串

        Returns:
            str: JSON格式的卡片内容
        """
        elements = self._build_feishu_card_elements(content_str)
        card = {
            "config": {"wide_screen_mode": True},
            "elements": elements,
        }
        return json.dumps(card, ensure_ascii=False)

    def _build_skills_list_card_content(self, payload: Any, event_name: str) -> str | None:
        """将 skills.list 返回渲染为飞书卡片；非 skills.list 数据返回 None。"""
        if event_name != "chat.final":
            return None
        if not isinstance(payload, dict):
            return None
        if "skills" not in payload and not self._looks_like_skills_error_payload(payload):
            return None

        skills = payload.get("skills")
        error_text = str(payload.get("error") or "").strip()
        header_title = "技能列表"
        elements: list[dict[str, Any]] = []

        if error_text:
            elements.append({
                "tag": "div",
                "text": {"tag": "lark_md", "content": f"获取技能列表失败：{error_text}"},
            })
        elif not isinstance(skills, list) or not skills:
            elements.append({
                "tag": "div",
                "text": {"tag": "lark_md", "content": "当前无可用技能。"},
            })
        else:
            source_counter: dict[str, int] = {}
            for item in skills:
                if not isinstance(item, dict):
                    continue
                src = str(item.get("source") or "unknown").strip() or "unknown"
                source_counter[src] = source_counter.get(src, 0) + 1

            source_parts = [f"{k}: {v}" for k, v in sorted(source_counter.items(), key=lambda kv: kv[0])]
            if source_parts:
                source_summary = " | ".join(source_parts[:4])
                if len(source_parts) > 4:
                    source_summary += " | ..."
                elements.append({
                    "tag": "note",
                    "elements": [
                        {"tag": "plain_text", "content": f"总数: {len(skills)}"},
                        {"tag": "plain_text", "content": f"来源: {source_summary}"},
                    ],
                })
                elements.append({"tag": "hr"})

            limit = 20
            for i, item in enumerate(skills[:limit], 1):
                if isinstance(item, dict):
                    name = str(item.get("name") or item.get("title") or "?").strip()
                    desc = str(item.get("description") or "").strip()
                    source = str(item.get("source") or "").strip()
                    path = str(item.get("path") or "").strip()
                    title = f"{i}. {name}" + (f" ({source})" if source else "")
                    body = title
                    if desc:
                        short_desc = desc if len(desc) <= 180 else f"{desc[:180]}..."
                        body = f"{title}\n{short_desc}"
                    if path:
                        short_path = path if len(path) <= 120 else f"...{path[-117:]}"
                        body = f"{body}\n`{short_path}`"
                    elements.append({
                        "tag": "div",
                        "text": {"tag": "lark_md", "content": body},
                    })
                else:
                    elements.append({
                        "tag": "div",
                        "text": {"tag": "lark_md", "content": f"{i}. {item}"},
                    })
            if len(skills) > limit:
                elements.append({
                    "tag": "note",
                    "elements": [{"tag": "plain_text", "content": f"共 {len(skills)} 项，仅显示前 {limit} 项"}],
                })

        card = {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "blue",
                "title": {"tag": "plain_text", "content": header_title},
            },
            "elements": elements,
        }
        return json.dumps(card, ensure_ascii=False)

    @staticmethod
    def _looks_like_skills_error_payload(payload: dict[str, Any]) -> bool:
        """判定是否为 skills.list 的错误透传载荷。"""
        if "error" not in payload:
            return False
        # 避免误判 chat.error/chat.final 的普通错误消息
        noisy_keys = {"content", "output", "result", "text", "event_type"}
        return not any(k in payload for k in noisy_keys)

    # ---------- 审批卡片上下文 ----------

    def _save_card_context(self, ctx: _ApprovalCardContext) -> None:
        """保存上下文到内存（request_id 为键）。"""
        self._card_contexts[ctx.request_id] = ctx
        self._prune_card_contexts()

    def _prune_card_contexts(self, now: float | None = None) -> None:
        """回收已过期卡片，避免无人作答的卡片常驻到进程退出。

        过期此前只在 ``_load_card_context`` 里发现，用户不点卡片就永远不会
        触发，因此这里在写入时顺带按 TTL 清扫。
        """
        current = time.time() if now is None else now
        stale = [
            request_id
            for request_id, ctx in self._card_contexts.items()
            if ctx.is_expired(current)
        ]
        for request_id in stale:
            self._card_contexts.pop(request_id, None)

    def _load_card_context(self, request_id: str) -> _ApprovalCardContext | None:
        """读取上下文；过期则清理并返回 None。"""
        ctx = self._card_contexts.get(request_id)
        if ctx is None:
            return None
        if ctx.is_expired():
            self._drop_card_context(request_id)
            return None
        return ctx

    def _drop_card_context(self, request_id: str) -> None:
        """删除上下文（提交、过期、会话结束共用）。"""
        self._card_contexts.pop(request_id, None)

    # ---------- 审批卡片渲染 ----------

    def _approval_card_header(self, ctx: _ApprovalCardContext) -> dict[str, Any]:
        """卡片标题取自首题 header；缺失时给出通用标题。"""
        header_text = ""
        if ctx.questions:
            header_text = str(ctx.questions[0].get("header") or "").strip()
        if not header_text:
            header_text = "审批"
        return {
            "title": {"tag": "plain_text", "content": self._truncate_text(header_text, 120)},
            "template": "blue",
        }

    def _tool_payload_preview(self, question: dict[str, Any]) -> str:
        """权限题的工具参数预览：上游已脱敏，这里只做序列化与截断。

        ``tool_payload`` 由 agents 侧构造问题时统一经
        ``sanitize_permission_ui_payload`` 脱敏并限长，网关是纯展示方，
        不重复脱敏（避免 gateway → agents 跨层依赖）。
        """
        payload = question.get("tool_payload")
        if not isinstance(payload, dict) or not payload:
            return ""
        try:
            text = json.dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""
        return self._truncate_text(text, 240)

    @staticmethod
    def _approval_button(ctx: _ApprovalCardContext, index: int, option: dict[str, Any]) -> dict[str, Any]:
        """按钮回传稳定取值（option.value），缺失时回退展示文案。"""
        label = str(option.get("label") or option.get("value") or "").strip()
        value = str(option.get("value") or label).strip()
        return {
            "tag": "button",
            "text": {"tag": "plain_text", "content": label or value},
            "type": "primary",
            "value": {"ref": {"request_id": ctx.request_id, "index": index}, "value": value},
        }

    @staticmethod
    def _option_label(ctx: _ApprovalCardContext, index: int, value: str) -> str:
        """按取值反查选项文案，用于卡片回显。"""
        for option in ctx.options_of(index):
            option_value = str(option.get("value") or "").strip()
            option_label = str(option.get("label") or "").strip()
            if value and value in (option_value, option_label):
                return option_label or value
        return str(value or "").strip()

    def _build_approval_card_elements(
        self,
        ctx: _ApprovalCardContext,
        *,
        clicked_index: int | None = None,
        clicked_label: str = "",
    ) -> list[dict[str, Any]]:
        """按问题逐条渲染卡片；已答题回显选项，未答题保留按钮。"""
        elements: list[dict[str, Any]] = []
        total = len(ctx.questions)
        for index, question in enumerate(ctx.questions):
            text = str(question.get("question") or "").strip()
            if total > 1:
                title = f"**问题 {index + 1}/{total}**"
                text = f"{title}\n{text}" if text else title
            if text:
                elements.extend(self._build_feishu_card_elements(text))
            preview = self._tool_payload_preview(question)
            if preview:
                elements.append(self._create_div_element(f"参数：{preview}"))

            label = ctx.answer_labels.get(index, "")
            if not label and clicked_index == index:
                label = clicked_label
            if label:
                elements.append(self._create_div_element(f"已选择：**{label}**"))
            else:
                options = ctx.options_of(index)
                if options:
                    elements.append({
                        "tag": "action",
                        "actions": [self._approval_button(ctx, index, option) for option in options],
                    })
                else:
                    elements.append(self._create_div_element("该问题需要文字作答，请在网页端或终端完成。"))
            if index < total - 1:
                elements.append({"tag": "hr"})
        return elements

    async def _send_ask_user_question_card(self, msg: Message) -> None:
        """
        发送用户询问卡片（带选项按钮的确认卡片）。

        发卡时保存卡片上下文（来源 / 问题 / 会话 / 提问人），卡片回调据此
        构造符合中断恢复契约的回执。

        Args:
            msg: 包含 ask_user_question payload 的消息对象
        """
        request_id = ""
        try:
            payload = msg.payload if isinstance(msg.payload, dict) else {}
            raw_questions = payload.get("questions", [])
            questions = (
                [question for question in raw_questions if isinstance(question, dict)]
                if isinstance(raw_questions, list) else []
            )
            request_id = str(payload.get("request_id") or "").strip()
            source = str(payload.get("source") or "").strip()

            if not questions:
                logger.warning("发送用户询问卡片：没有问题数据")
                return
            if not request_id:
                logger.warning("发送用户询问卡片：缺少 request_id，跳过发送")
                return
            if not source:
                logger.warning(
                    "[FeishuChannel] 审批卡片缺少来源，回执将按普通提问处理: request_id=%s",
                    request_id,
                )

            receive_id, id_type = self._extract_receive_info(msg)
            out_meta = msg.metadata if isinstance(msg.metadata, dict) else {}
            plan_extra = {
                key: str(payload[key])
                for key in _APPROVAL_PLAN_EXTRA_KEYS
                if key in payload
            }
            ctx = _ApprovalCardContext(
                request_id=request_id,
                source=source or _APPROVAL_SOURCE_ASK_USER,
                questions=questions,
                session_id=str(msg.session_id or ""),
                interrupt_id=str(payload.get("interrupt_id") or ""),
                chat_id=str(
                    out_meta.get("feishu_chat_id")
                    or msg.chat_id
                    or receive_id
                    or ""
                ),
                metadata={
                    key: value for key, value in out_meta.items()
                    if key in ("feishu_chat_id", "feishu_open_id", "feishu_chat_type")
                },
                plan_extra=plan_extra,
            )
            card = {
                "config": {"wide_screen_mode": True},
                "header": self._approval_card_header(ctx),
                "elements": self._build_approval_card_elements(ctx),
            }
            # 同 request_id 再次发卡（服务端重新中断）时覆盖旧上下文。
            self._save_card_context(ctx)

            try:
                await self._create_and_send_message(
                    FeishuMessageSendRequest(
                        receive_id=receive_id,
                        id_type=id_type,
                        msg_type="interactive",
                        content=json.dumps(card, ensure_ascii=False),
                        log_label=f"ask_user_question:{request_id}",
                    )
                )
            except Exception:
                # 卡片没发出去，用户无法作答，上下文不留残影。
                self._drop_card_context(request_id)
                raise

            logger.info(
                "[FeishuChannel] 发送用户询问卡片: request_id=%s, source=%s, questions=%d, chat_id=%s",
                request_id,
                source,
                len(questions),
                receive_id,
            )

        except Exception as e:
            logger.error(f"发送用户询问卡片时发生异常: {e}", exc_info=True)

    async def _send_feishu_message(
        self, receive_id: str, id_type: str, content: str, msg_id: str,
    ) -> Any:
        """
        发送飞书卡片消息（异步，在线程池中执行同步 SDK 调用）。

        Args:
            receive_id: 接收者ID
            id_type: ID类型
            content: 消息内容（JSON字符串）
            msg_id: 发送消息ID（用于日志）
        """
        await self._create_and_send_message(
            FeishuMessageSendRequest(
                receive_id=receive_id,
                id_type=id_type,
                msg_type="interactive",
                content=content,
                log_label=msg_id,
            )
        )

    def _on_persistent_change_sync(self, data: Any, kind: str) -> None:
        """Confirm before ACK on the shared per-app SDK loop; host effects must be idempotent.

        The wait delays other frames and ACKs for this app by up to three seconds.
        Cancellation after timeout does not undo host writes; redelivery may repeat an event.
        """
        if not getattr(self.config, "agent_id", None):
            return
        if not self._main_loop or not self._main_loop.is_running():
            logger.warning("[FeishuChannel] Lifecycle route unavailable: app_id=%s kind=%s", self.config.app_id, kind)
            raise RuntimeError("Feishu lifecycle route unavailable")
        operation = self._on_persistent_change(data, kind)
        try:
            future = asyncio.run_coroutine_threadsafe(operation, self._main_loop)
        except Exception:
            operation.close()
            raise RuntimeError("Feishu lifecycle scheduling failed") from None
        try:
            # The sync callback blocks this app's shared SDK loop; ACK follows its return.
            future.result(timeout=3)
        except Exception as exc:
            future.cancel()
            logger.warning("[FeishuChannel] Lifecycle not confirmed: app_id=%s kind=%s error_type=%s",
                           self.config.app_id, kind, type(exc).__name__)
            raise RuntimeError("Feishu lifecycle delivery not confirmed") from None

    async def _on_persistent_change(self, data: Any, kind: str) -> None:
        callback = getattr(self, "_persistent_group_fanout_callback", None)
        if not getattr(self.config, "agent_id", None):
            return
        if callback is None:
            raise RuntimeError("Feishu lifecycle callback unavailable")
        value = self._persistent_event_value
        event, header = value(data, "event"), value(data, "header")
        logger.info("[FeishuChannel] Lifecycle received: app_id=%s kind=%s event_id=%s chat_id=%s",
                    self.config.app_id, kind, value(header, "event_id"), value(event, "chat_id"))
        changed_at = self._persistent_received_at(value(header, "create_time"))
        if changed_at is None:
            # P2③：畸形 create_time 属永久失败——重投不可能修复，抛出只会让
            # SDK 永不 ACK 无限重投（挤占共享 loop）；留日志后 ACK 丢弃。
            logger.warning(
                "[FeishuChannel] Lifecycle dropped (invalid create_time): app_id=%s kind=%s event_id=%s",
                self.config.app_id, kind, value(header, "event_id"),
            )
            return
        name = value(value(event, "after_change"), "name") or value(event, "name")
        disposition = await callback(FeishuInboundEvent(
            receiving_app_id=self.config.app_id, expected_agent_id=self.config.agent_id,
            message_id=value(event, "message_id"), chat_id=value(event, "chat_id"), chat_type="group",
            sender_type=None, sender_id=None, sender_name=None, sender_app_id=None, received_at=changed_at,
            text=None, event_kind=kind, event_id=value(header, "event_id"), changed_at=changed_at, group_name=name,
        ))
        status = getattr(disposition, "value", disposition)
        logger.info("[FeishuChannel] Lifecycle handled: app_id=%s kind=%s event_id=%s disposition=%s",
                    self.config.app_id, kind, value(header, "event_id"), status)
        if status == InboundDisposition.HANDLED.value:
            return
        if status == InboundDisposition.RETRYABLE.value:
            # 瞬态失败：抛出→不 ACK→SDK 按策略重投，语义正确。
            raise RuntimeError("Feishu lifecycle event retryable failure")
        # P2③：REJECTED/UNCLAIMED 为永久结局（重投不会改变判定），抛出＝永不
        # ACK→同事件无限重投；改为留日志 ACK。未知取值保守按瞬态处理（抛出）。
        if status in (InboundDisposition.REJECTED.value, InboundDisposition.UNCLAIMED.value):
            logger.warning(
                "[FeishuChannel] Lifecycle permanent outcome, ACK without retry: "
                "app_id=%s kind=%s event_id=%s disposition=%s",
                self.config.app_id, kind, value(header, "event_id"), status,
            )
            return
        raise RuntimeError("Feishu lifecycle event not accepted")

    def _on_message_sync(self, data: "P2ImMessageReceiveV1") -> None:
        """
        传入消息的同步处理器（从WebSocket线程调用）。

        在主事件循环中调度异步处理。

        Args:
            data: 飞书消息事件数据
        """
        if not self._main_loop or not self._main_loop.is_running():
            logger.warning("收到飞书消息回调，但主事件循环不可用，事件无法调度 app_id=%s", self.config.app_id)
            return

        logger.info("收到飞书消息事件回调 app_id=%s", self.config.app_id)
        coroutine = self._on_message(data)
        try:
            asyncio.run_coroutine_threadsafe(coroutine, self._main_loop)
        except RuntimeError as exc:
            coroutine.close()
            logger.warning(
                "飞书消息事件无法调度到主事件循环 app_id=%s error_type=%s",
                self.config.app_id,
                type(exc).__name__,
            )

    def _record_inbound_user_input(self, message: Any) -> None:
        """录制入站用户原文（解析态+原始态双源），供出站回声比对。

        双源录制：解析态文本经 _replace_mentions_with_names 把 @mention 占位符
        替换为用户名，出站原始正文与它比对会失配（atomgit gw49-4），因此
        text 消息同时录制原始 text 字段，两侧口径都能命中。W2/D2 增补第三源＝
        名字形解析态变体：用 message.mentions 的 key→@name 本地替换生成，
        零 HTTP（不走 _parse_message_content／_fetch_bot_open_id），锁定
        模型回声名字形（@张三 …）不再漏拦。会话字典按最近使用淘汰（LRU），
        避免 FIFO 误删当前活跃会话（atomgit gw50-7）。
        """
        try:
            # 零 HTTP 录制（force-scan perf 项）：不走 _parse_message_content——
            # 其 mention 归一化可能触发同步 _fetch_bot_open_id HTTP；录制侧只做
            # 本地 safe-parse（text/post 双源），mention 占位符原样保留。
            u = ""
            msg_type = str(getattr(message, "message_type", None) or "")
            if msg_type == "text":
                try:
                    u = str(json.loads(message.content or "{}").get("text", "") or "")
                except (json.JSONDecodeError, TypeError, ValueError):
                    u = ""
            elif msg_type == "post":
                u = _extract_feishu_post_text(message.content or "")
            # W2/D2：名字形解析态变体（零 HTTP 本地归一化，与 p1 镜像同码）
            src_variants: list = [u]
            keyless = u
            has_mentions = False
            for mention in (getattr(message, "mentions", None) or []):
                m_key = str(getattr(mention, "key", "") or "")
                m_name = str(getattr(mention, "name", "") or "")
                if m_key:
                    has_mentions = True
                    keyless = keyless.replace(m_key, "")
                if m_key and m_name and m_key in u:
                    name_form = u.replace(m_key, "@" + m_name)
                    if name_form != u:
                        src_variants.append(name_form)
            # round-q P2（verdict 200095280）：@机器人解析态变体——模型回声用户文本
            # 通常连头部「@机器人(mention key)」整体剥除，原始态/名字形仍失配，
            # 群聊 @bot 主场景守卫二静默失效。补剔除全部 mention key 并去首尾空
            # 的变体（零 HTTP 纯本地，录制点同源）。
            if has_mentions:
                keyless = keyless.strip()
                if keyless and keyless != u:
                    src_variants.append(keyless)
                # round-r P2（verdict 200136390）：录制面镜像运行时
                # `_replace_mentions_with_names` 各臂——@机器人 占位剥除＋
                # @其他用户→@名字。录制侧无 HTTP 不可识别机器人，逐「仅摘除
                # mention i、其余替 @名字」生成变体＋全替名字变体，混合 @ 场景
                # 命中解析态原文；@_all 标记形态同步补录。
                _ments = []
                for mention in (getattr(message, "mentions", None) or []):
                    _k = str(getattr(mention, "key", "") or "")
                    _n = str(getattr(mention, "name", "") or "").strip()
                    if _k:
                        _ments.append((_k, _n))
                if _ments:
                    def _pat(_k):
                        return _k if _k.startswith("@") else "@" + _k
                    # 评审意见 #201653214：旧 ≤5 整块上限把线性成本形（全量替名、
                    # @_all）一并锁死——mention 数 n≥6 时「全 mention 解析为名字」
                    # 的回声形态（群聊最常见回声形）无任何录制变体，守卫二对
                    # 高 mention 消息静默漏拦。重构：全量替名（_drop=-1）与 @_all
                    # 形无条件生成（线性成本），仅「逐 mention 单独摘除」组合形
                    # 封顶 5（与旧块上界一致），成本有界且覆盖不再缺失。
                    for _drop in [-1] + list(range(min(len(_ments), 5))):
                        _v = u
                        for _i, (_k, _n) in enumerate(_ments):
                            _p = _pat(_k)
                            if _p not in _v:
                                continue
                            if _i == _drop:
                                _v = _v.replace(_p, "")
                            elif _n:
                                _v = _v.replace(_p, "@" + _n)
                        _v = _v.strip()
                        # round-s（verdict 200147104 测试缺口）：占位摘除原位留
                        # 双空格，模型回声常归一为单空格——两形制同录。
                        for _vv in {_v, " ".join(_v.split())}:
                            if _vv and _vv != u and _vv not in src_variants:
                                src_variants.append(_vv)
                    _allv = u.replace("@_all", "@all").strip()
                    if _allv and _allv != u and _allv not in src_variants:
                        src_variants.append(_allv)
            variants = []
            for v in src_variants:
                v = self._truncate_text(str(v or ""), max_len=4000)
                if v and v not in variants:
                    variants.append(v)
            if not variants:
                return
            cid = str(getattr(message, "chat_id", "") or "")
            # 评审意见 #201580065：变体族实际上限 n=5 时约 20 条（(n+1) 个逐摘除
            # 变体 ×2 种空格形制 ＋ 至多 n 个名字形 ＋ 无键形 ＋ @_all 形），旧注释
            # 的 ~11 条估算偏低。容量 32 只容约 1.5 条带 mention 消息的完整变体
            # 族，溢出后最早消息的原始态变体先被淘汰、回声比对静默失效——容量
            # 提高到单族上限 3 倍以上（64），保证 ≥2~3 条消息的完整族共存。
            dq = self._recent_user_inputs.setdefault(cid, deque((), 64))
            now = time.monotonic()
            for v in variants:
                # round-e P3#4：同文二次入站刷新时间戳（先摘旧记录再落新）——
                # 只记首次会让首条超窗/被消费后，第二次入站的回声漏拦。
                for _old in list(dq):
                    if _old[0] == v:
                        dq.remove(_old)
                dq.append((v, now))
            self._recent_user_inputs.move_to_end(cid)
            while len(self._recent_user_inputs) > _ECHO_SESSION_CAP:
                self._recent_user_inputs.popitem(last=False)
        except Exception:
            logger.debug("[FeishuChannel][P1-guard] inbound record failed", exc_info=True)

    async def _on_message(self, data: "P2ImMessageReceiveV1") -> None:
        """
        处理来自飞书的传入消息。

        Args:
            data: 飞书消息事件数据
        """
        try:
            event = data.event
            message = event.message
            sender = event.sender

            # P1 回显防护入站录制（前移）：位于持久化群认领分支之前——被本 bot
            # 认领的消息同样要录制，否则企业持久化群形态下第二道防线形同虚设
            # （atomgit gw49-3）。机器人自身消息不录制；会话级 LRU 淘汰
            # （atomgit gw50-7）；解析态+原始态双源录制（atomgit gw49-4）。
            if sender.sender_type != "bot":
                self._record_inbound_user_input(message)

            # JM-08 gets the raw event before the personal-only in-memory
            # dedup, bot filter, and file download. A claimed or rejected
            # event is terminal here and can never fall through to personal mode.
            if self._persistent_group_fanout_callback is not None:
                try:
                    # Resolve the Feishu-issued Bot identity before JM-08 consumes the event.
                    # The personal route used to do this later, after the persistent callback.
                    if (
                        self.config.agent_id
                        and not self.config.bot_open_id
                        and self._persistent_event_value(message, "mentions", None)
                    ):
                        await asyncio.to_thread(self._fetch_bot_open_id)
                    disposition = await self._persistent_group_fanout_callback(
                        self._normalize_persistent_event(data)
                    )
                except Exception as exc:
                    logger.warning(
                        "[FeishuChannel] Persistent inbound route failed closed: error_type=%s",
                        type(exc).__name__,
                    )
                    return
                if disposition is not InboundDisposition.UNCLAIMED:
                    return
            # A bound app must never enter personal command handling, even if
            # its employee route is temporarily unavailable or unclaimed.
            if self.config.agent_id:
                return

            # 消息去重检查
            if self._inbound_admission.reject_duplicate(message.message_id):
                return

            # 跳过机器人发送的消息
            if sender.sender_type == "bot":
                return
            # 群聊数字分身模式下不自动点赞
            if not self.config.group_digital_avatar:
                asyncio.create_task(self._add_reaction(message.message_id, "THUMBSUP"))

            # 解析消息内容（支持文件类型）
            try:
                content, file_info = await self._parse_message_content_with_file(message)
            except AttachmentPersistError:
                # 决策 D6：目标 AgentServer 不可达，附件落盘失败。不做「附件暂缺」
                # 降级，整条消息按可重试错误失败，回发提示并中止处理。
                logger.warning(
                    "[FeishuChannel] 附件落盘失败（AgentServer 不可达），整条消息按可重试错误失败"
                )
                await self._send_attachment_persist_error(message, sender)
                return
            # 非流式情况下不支持 Team 模式：/mode team 与 /join（桥接 team session 同样依赖流式路径）
            # 两者共用同一套校验与报错，拦截后直接回发提示并中止处理。
            _content_stripped = (content or "").strip()
            if (
                not self.config.enable_streaming
                and (
                    _content_stripped == "/mode team"
                    or _content_stripped.startswith("/join ")
                )
            ):
                await self._send_non_stream_team_hint(sender, message)
                return
            if not content and not file_info:
                return

            # 提取发送者open_id
            open_id = (
                getattr(getattr(sender, "sender_id", None), "open_id", None) or ""
            )

            # 将最近一次可回发的飞书身份写入 config.yaml，供 cron 推送时使用
            # V2 多应用：写入对应 app 条目，避免多 app 争抢同一个平铺字段
            if self.config.channel_id == "feishu" and not self.config.bot_key:
                try:
                    from agent_gateway.common.config import update_channel_app_field

                    update_channel_app_field(
                        "feishu",
                        self.config.app_id,
                        {
                            "last_chat_id": getattr(message, "chat_id", None) or "",
                            "last_open_id": open_id or "",
                            "last_message_id": getattr(message, "message_id", None) or "",
                        },
                    )
                except Exception:
                    # 不影响正常收消息
                    pass
            elif self.channel_id.startswith("feishu_enterprise:") and self.config.bot_key:
                try:
                    from agent_gateway.common.config import (
                        update_channel_subsection_in_config,
                    )

                    update_channel_subsection_in_config(
                        "feishu_enterprise",
                        self.config.bot_key,
                        {
                            "last_chat_id": getattr(message, "chat_id", None) or "",
                            "last_open_id": open_id or "",
                            "last_message_id": getattr(message, "message_id", None) or "",
                        },
                    )
                except Exception:
                    # 不影响正常收消息
                    pass

            # 内存同步 last_*：无 metadata 的回发兜底立即生效，不必等通道重启从 yaml 加载
            lc = str(getattr(message, "chat_id", None) or "").strip()
            lo = str(open_id or "").strip()
            try:
                self.config = self.config.model_copy(
                    update={"last_chat_id": lc, "last_open_id": lo},
                )
            except Exception:
                pass

            # 构建基础 metadata
            # feishu_create_time：飞书服务端在消息创建（用户发送）时刻打的毫秒时间戳，
            # 透传到 ChannelManager 入站日志，与本进程收到回调的时刻对比，即可判断
            # 该入站消息是用户当下新发（差值小）还是飞书延迟补推的旧消息（差值大）。
            base_metadata = {
                "message_id": message.message_id,
                "chat_type": message.chat_type,
                "msg_type": message.message_type,
                "open_id": open_id,
                "feishu_open_id": open_id,
                "feishu_chat_id": getattr(message, "chat_id", None) or "",
                "feishu_create_time": getattr(message, "create_time", None),
                **({"file_info": file_info} if file_info else {}),
            }

            # 记录消息到本地存储（仅数字分身模式）
            if self.config.group_digital_avatar:
                try:
                    self._message_storage.add_message_to_memory(
                        chat_id=message.chat_id,
                        message={
                            "message_id": message.message_id,
                            "content": content,
                            "timestamp": getattr(message, "create_time", int(time.time() * 1000)),
                            "msg_type": message.message_type,
                            "open_id": open_id,
                            "chat_type": message.chat_type,
                        }
                    )
                except Exception as e:
                    logger.warning(f"记录消息到本地存储失败: {e}")

            # 数字分身模式：走消息批次合并；否则直接处理
            _ts = int(getattr(message, "create_time", int(time.time() * 1000)))
            _meta = self._build_reply_metadata(
                message=message,
                sender_open_id=open_id,
                base_metadata=base_metadata,
            )
            if self.config.group_digital_avatar:
                await self._enqueue_message_batch(
                    chat_id=message.chat_id,
                    open_id=open_id or "",
                    content=content,
                    timestamp_ms=_ts,
                    metadata=_meta,
                    files=(file_info if isinstance(file_info, list) else [file_info]) if file_info else None,
                )
            else:
                await self._process_batched_message(
                    chat_id=message.chat_id,
                    open_id=open_id or "",
                    merged_content=content,
                    timestamp_ms=_ts,
                    metadata=_meta,
                    files=(file_info if isinstance(file_info, list) else [file_info]) if file_info else None,
                )

        except Exception as e:
            logger.error(f"处理飞书消息时发生异常: {e}")

    def _on_message_read_event(self, data: Any) -> None:
        """
        处理飞书消息已读事件（空处理器，仅用于消除 SDK 日志警告）。

        飞书会在用户阅读消息后推送 im.message.message_read_v1 事件，
        但当前场景不需要处理此事件，注册空处理器避免 SDK 打印 ERROR 日志。

        Args:
            data: 飞书消息已读事件数据（忽略）
        """
        pass  # 不处理，仅用于消除日志警告

    def _on_card_action_trigger_sync(self, data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
        """
        处理飞书卡片按钮点击事件的同步处理器（从WebSocket线程调用）。

        新卡片按 ref 找到审批上下文并回显作答进度。升级前发出的旧版卡片没有
        ref，按已过期处理并提示用户重新发起：旧版 ``chat.user_answer`` 兜底
        只对 symphony / 技能演进类 ``request_id`` 生效，权限与普通提问类中断
        走该通道不会恢复原回合；且旧卡只在重启后才可能是旧格式，此时提问
        上下文已丢失，回执无处可投，回显"已选择"反而误导用户。

        Args:
            data: 飞书卡片回调事件数据 (P2CardActionTrigger)

        Returns:
            Any: P2CardActionTriggerResponse 响应对象
        """
        try:
            event = data.event
            action = event.action

            token = event.token or ""
            action_value = action.value if isinstance(action.value, dict) else {}
            operator_id = event.operator.open_id if event.operator and event.operator.open_id else ""

            ref = action_value.get("ref")
            if not isinstance(ref, dict):
                logger.info(
                    "[FeishuChannel] 收到无 ref 的卡片回调（旧版卡片），按已过期处理: token=%s",
                    token,
                )
                return self._card_action_response(None, "error", "审批已过期或已处理")

            request_id = str(ref.get("request_id") or "").strip()
            index = ref.get("index")
            if not request_id or not isinstance(index, int):
                logger.warning(
                    "[FeishuChannel] 卡片回调引用无效: token=%s ref=%s",
                    token,
                    ref,
                )
                return self._card_action_response(None, "error", "卡片已失效，请重新发起")

            ctx = self._load_card_context(request_id)
            if ctx is None:
                logger.info(
                    "[FeishuChannel] 卡片回调缺少上下文（过期或已处理）: request_id=%s",
                    request_id,
                )
                return self._card_action_response(None, "error", "审批已过期或已处理")

            value = str(action_value.get("value") or "").strip()
            if value.lower() == _OTHER_OPTION_TEXT:
                # 渲染时已丢弃 "Other" 占位项，这里只做兜底：万一回调仍带回该值，
                # 也不能当答案提交——卡片没有输入框，点它只会产出被服务端归一为
                # 空的答案，白跑一轮中断恢复。
                logger.info(
                    "[FeishuChannel] 拒绝 Other 占位选项: token=%s, request_id=%s, index=%s",
                    token,
                    request_id,
                    index,
                )
                return self._card_action_response(
                    None,
                    "error",
                    "该题需要在网页端或终端填写答案",
                )
            label = self._option_label(ctx, index, value)
            remaining = [
                question_index
                for question_index in ctx.answerable_indexes()
                if question_index not in ctx.answers and question_index != index
            ]
            elements = self._build_approval_card_elements(
                ctx,
                clicked_index=index,
                clicked_label=label,
            )

            logger.info(
                "[FeishuChannel] 收到卡片回调: token=%s, request_id=%s, index=%s, value=%s, user=%s",
                token,
                request_id,
                index,
                value,
                operator_id,
            )
            self._schedule_card_callback(token, request_id, index, value, label, operator_id)

            return self._card_action_response(
                {"header": self._approval_card_header(ctx), "elements": elements},
                "info",
                "已选择，请继续回答剩余问题" if remaining else "已提交，等待处理",
            )
        except Exception as e:
            logger.error(f"处理飞书卡片回调时发生异常: {e}", exc_info=True)
            return self._card_action_response(None, "error", "处理失败")

    def _schedule_card_callback(
        self,
        token: str,
        request_id: str,
        index: int,
        value: str,
        label: str,
        operator_id: str,
    ) -> None:
        """把审批回执处理调度到主事件循环。"""
        if self._main_loop and self._main_loop.is_running():
            asyncio.run_coroutine_threadsafe(
                self._handle_card_callback_async(
                    token, request_id, index, value, label, operator_id,
                ),
                self._main_loop,
            )
        else:
            logger.error(
                "[FeishuChannel] 主事件循环不可用，审批回执未调度: request_id=%s",
                request_id,
            )

    @staticmethod
    def _card_action_response(
        card_parts: dict[str, Any] | None,
        toast_type: str,
        toast_content: str,
    ) -> Any:
        """构造卡片回调响应：toast 必带，卡片更新可选。"""
        response: dict[str, Any] = {
            "toast": {"type": toast_type, "content": toast_content},
        }
        if card_parts is not None:
            # 与发卡保持 1.0 卡片结构：elements/header/config 放顶层。
            # 若声明 schema "2.0" 但元素仍是 1.0 组件（action/div/hr），飞书会
            # 判为非法并回 code=200673「出错了，请稍后重试」。
            response["card"] = {
                "type": "raw",
                "data": {
                    "config": {"update_multi": True},
                    "elements": card_parts.get("elements", []),
                    "header": card_parts.get("header", {}),
                },
            }
        response_type = globals().get("P2CardActionTriggerResponse")
        if response_type is None:
            return response
        return response_type(response)

    async def _handle_card_callback_async(
        self,
        token: str,
        request_id: str,
        index: int,
        value: str,
        label: str,
        operator_id: str,
    ) -> None:
        """
        按卡片上下文构造中断恢复回执并投递。

        回执的 source 取自发卡时的事件来源：权限 / 计划 / 演进审批回传
        结构化确认载荷，普通提问按问题原文回传答案。上下文在投递前置空，
        保证同一次审批只提交一次。投递失败时不回滚：卡片已在同步响应里改写为
        "已选择"且不再有按钮，重试无从触发，故按卡片失效提示重新发起审批。

        Args:
            token: 卡片回调 token
            request_id: 中断关联 ID
            index: 题号
            value: 选项稳定取值
            label: 选项展示文案
            operator_id: 操作者 open_id
        """
        try:
            ctx = self._load_card_context(request_id)
            if ctx is None:
                await self._notify_approval_operator(operator_id, "审批已过期或已处理，请重新发起。")
                return

            ctx.answers[int(index)] = str(value)
            ctx.answer_labels[int(index)] = str(label or value)
            if not ctx.is_answered():
                self._save_card_context(ctx)
                logger.info(
                    "[FeishuChannel] 审批卡片部分作答: request_id=%s answered=%d/%d",
                    request_id,
                    len(ctx.answers),
                    len(ctx.answerable_indexes()),
                )
                return

            params = self._build_resume_params(ctx)
            msg = self._build_approval_resume_message(token, ctx, params, operator_id)
            # 一次性：先删除上下文再投递。宁可丢回执，不可重放授权。
            # 失败分支不恢复上下文：卡片已改写为"已选择"，没有可点的按钮，
            # 保留上下文也换不来可成功的重试，只会让提示语自相矛盾。
            self._drop_card_context(request_id)
            try:
                await dispatch_inbound_message(
                    msg,
                    router=self.bus,
                    callback=self._message_callback,
                )
            except Exception as exc:  # noqa: BLE001 - 投递失败要告知用户
                logger.error(
                    "[FeishuChannel] 审批回执投递失败: request_id=%s error=%s",
                    request_id,
                    exc,
                    exc_info=True,
                )
                await self._notify_approval_operator(
                    operator_id,
                    "审批提交失败，该卡片已失效，请在网页端或终端重新发起审批。",
                )
                return
            logger.info(
                "[FeishuChannel] 审批回执已提交: request_id=%s source=%s session_id=%s",
                request_id,
                params.get("source"),
                msg.session_id,
            )

        except Exception as e:
            logger.error(f"异步处理卡片回调时发生异常: {e}", exc_info=True)

    def _build_resume_params(self, ctx: _ApprovalCardContext) -> dict[str, Any]:
        """按中断来源构造中断恢复回执参数。"""
        answers: list[dict[str, Any]] = []
        if ctx.source == _APPROVAL_SOURCE_ASK_USER:
            for index, question in enumerate(ctx.questions):
                value = ctx.answers.get(index)
                if value is None:
                    continue
                answers.append({
                    "question": str(question.get("question") or ""),
                    "selected_options": [value],
                })
        elif ctx.answers:
            first_index = sorted(ctx.answers)[0]
            answer: dict[str, Any] = {"selected_options": [ctx.answers[first_index]]}
            if ctx.source == _APPROVAL_SOURCE_PERMISSION:
                card_id = ""
                if first_index < len(ctx.questions):
                    card_id = str(ctx.questions[first_index].get("card_id") or "").strip()
                # Smart 队列别名契约：仅当 card_id 与 request_id 一致时才携带 card_id。
                if card_id and card_id == str(ctx.request_id or "").strip():
                    answer["card_id"] = card_id
            answers.append(answer)

        params: dict[str, Any] = {
            "content": "",
            "query": "",
            "request_id": ctx.request_id,
            "answers": answers,
            "source": ctx.source,
            "supports_user_interaction": True,
        }
        # 回传所答中断的 id；升级前挂起的中断没有该字段，服务端按 request_id 兜底。
        # 权限审批走 request_id 路径，勿携带 interrupt_id（避免与 Smart 队列 user_inputs 冲突）。
        if ctx.interrupt_id and ctx.source != _APPROVAL_SOURCE_PERMISSION:
            params["interrupt_id"] = ctx.interrupt_id
        if ctx.plan_extra:
            params.update(ctx.plan_extra)
        return params

    def _build_approval_resume_message(
        self,
        token: str,
        ctx: _ApprovalCardContext,
        params: dict[str, Any],
        operator_id: str,
    ) -> Message:
        """把回执参数包装成网关可消费的 chat.send 消息。"""
        session_id = ctx.chat_id or ctx.session_id or operator_id
        chat_id = ctx.chat_id or operator_id
        metadata: dict[str, Any] = {
            "request_id": ctx.request_id,
            "answers": params.get("answers", []),
        }
        metadata.update(ctx.metadata)
        if operator_id and "feishu_open_id" not in metadata:
            metadata["feishu_open_id"] = operator_id
        return Message(
            id=token or ctx.request_id,
            type="req",
            channel_id=self.channel_id,
            session_id=session_id,
            params=params,
            timestamp=time.time(),
            ok=True,
            req_method=ReqMethod.CHAT_SEND,
            provider=self.name,
            chat_id=chat_id,
            user_id=operator_id,
            bot_id=self.config.app_id,
            app_id=self.config.app_id,
            is_stream=True,
            event_type=None,
            metadata=metadata,
            enable_memory=self.config.enable_memory,
            enable_streaming=self.config.enable_streaming,
        )

    async def _notify_approval_operator(self, receive_id: str, text: str) -> None:
        """回执失败时给操作者发一条文本提示（不抛异常）。"""
        target = str(receive_id or "").strip()
        if not target or not self._api_client:
            return
        try:
            await self._create_and_send_message(
                FeishuMessageSendRequest(
                    receive_id=target,
                    id_type="open_id",
                    msg_type="text",
                    content=json.dumps({"text": text}, ensure_ascii=False),
                    log_label="approval_notice",
                    max_retries=1,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 提示失败不能影响主流程
            logger.warning(
                "[FeishuChannel] 审批提示发送失败: receive_id=%s error=%s",
                target,
                exc,
            )

    def _parse_message_content(self, message: Any) -> str:
        """
        解析消息内容。

        Args:
            message: 飞书消息对象

        Returns:
            str: 解析后的消息内容
        """
        msg_type = message.message_type

        if msg_type == "text":
            try:
                text = json.loads(message.content).get("text", "")
                # 替换 @mentions 占位符为真实用户名
                text = self._replace_mentions_with_names(message, text)
                return text
            except json.JSONDecodeError:
                return message.content or ""
        if msg_type == "post":
            return _extract_feishu_post_text(message.content or "")
        return MSG_TYPE_MAP.get(msg_type, f"[{msg_type}]")

    async def _parse_message_content_with_file(
        self,
        message: Any,
    ) -> tuple[str, dict | None]:
        """
        解析消息内容，支持文件类型（异步版本）。

        Args:
            message: 飞书消息对象

        Returns:
            tuple: (文本内容, 文件信息字典或None)
        """
        if not self._file_service:
            return self._parse_message_content(message), None

        msg_type = message.message_type

        # 文本消息
        if msg_type == "text":
            try:
                text = json.loads(message.content).get("text", "")
                # 替换 @mentions 占位符为真实用户名
                text = self._replace_mentions_with_names(message, text)
                return text, None
            except json.JSONDecodeError:
                return message.content or "", None

        # 图片消息
        if msg_type == "image":
            return await self._handle_image_message(message)

        # 文件消息
        if msg_type == "file":
            return await self._handle_file_message(message)

        # 音频消息
        if msg_type == "audio":
            return await self._handle_audio_message(message)

        # 视频/媒体消息
        if msg_type == "media":
            return await self._handle_media_message(message)

        # 富文本 (post) 消息：解析正文，避免落到 [post] 占位符；
        # 同时下载正文内嵌图片（img 节点携带 image_key），与独立图片消息同链路落盘。
        if msg_type == "post":
            text = _extract_feishu_post_text(message.content or "")
            file_infos = await self._download_post_inline_images(message)
            if file_infos is None:
                text = text + "\n[图片下载失败]"
            return text, file_infos or None

        # 贴纸消息
        if msg_type == "sticker":
            return "[贴纸]", None

        # 其他类型
        return MSG_TYPE_MAP.get(msg_type, f"[{msg_type}]"), None

    async def _download_post_inline_images(self, message: Any) -> list[dict] | None:
        """下载 post 富文本正文内嵌的图片，返回 file_info 列表。

        返回语义：
        - ``[]``：post 中没有内嵌图片（或渠道未装配 file_service），无需下载；
        - ``[file_info, ...]``：全部或部分图片下载成功；
        - ``None``：存在图片但全部下载失败（调用方据此追加失败提示）。

        AttachmentPersistError（附件落盘失败）按既有约定向上抛出，
        由入站主流程整条消息按可重试错误处理。
        """
        image_keys = _extract_feishu_post_image_keys(message.content or "")
        if not image_keys or self._file_service is None:
            return []
        infos: list[dict] = []
        any_failed = False
        for image_key in image_keys:
            try:
                file_info = await self._file_service.download_image(
                    file_key=image_key,
                    message_id=message.message_id,
                )
            except AttachmentPersistError:
                raise
            except Exception as e:
                logger.error("下载 post 内嵌图片失败 image_key=%s: %s", image_key, e)
                any_failed = True
                continue
            if file_info:
                infos.append(file_info)
            else:
                any_failed = True
        if not infos and any_failed:
            return None
        return infos

    async def _handle_image_message(self, message: Any) -> tuple[str, dict | None]:
        """处理图片消息。"""
        try:
            content = json.loads(message.content)
            image_key = content.get("image_key")

            if not image_key:
                return "[图片]", None

            # 下载图片
            file_info = await self._file_service.download_image(
                file_key=image_key,
                message_id=message.message_id,
            )

            if file_info:
                return "[图片]", file_info

            return "[图片下载失败]", None

        except AttachmentPersistError:
            raise
        except Exception as e:
            logger.error(f"处理图片消息失败: {e}")
            return "[图片]", None

    async def _handle_file_message(self, message: Any) -> tuple[str, dict | None]:
        """处理文件消息。"""
        try:
            content = json.loads(message.content)
            file_key = content.get("file_key")
            file_name = content.get("file_name", "unknown")
            file_size = content.get("file_size", 0)

            logger.info(f"飞书文件消息: file_name={file_name}, file_size={file_size}, file_key={file_key}")

            if not file_key:
                return f"[文件: {file_name}]", None

            # 检查文件大小限制
            max_size = self.config.max_download_size
            if file_size > max_size:
                logger.warning(f"文件过大，跳过下载: {file_name} ({file_size} > {max_size})")
                return f"[文件过大: {file_name}]", None

            # 下载文件
            logger.info(f"开始下载飞书文件: {file_name}")
            file_info = await self._file_service.download_file_resource(
                file_key=file_key,
                message_id=message.message_id,
                extra_info={"file_name": file_name, "file_size": file_size},
            )

            if file_info:
                file_info["name"] = file_name
                file_info["size"] = file_size
                logger.info(f"飞书文件下载成功: {file_name}, path={file_info.get('path')}")
                return f"[文件: {file_name}]", file_info

            logger.warning(f"飞书文件下载失败: {file_name}")
            return f"[文件下载失败: {file_name}]", None

        except AttachmentPersistError:
            raise
        except Exception as e:
            logger.error(f"处理文件消息失败: {e}")
            return "[文件]", None

    async def _handle_audio_message(self, message: Any) -> tuple[str, dict | None]:
        """处理音频消息。"""
        try:
            content = json.loads(message.content)
            file_key = content.get("file_key")
            duration = content.get("duration", 0)

            if not file_key:
                return "[音频]", None

            # 下载音频
            file_info = await self._file_service.download_audio(
                file_key=file_key,
                message_id=message.message_id,
            )

            if file_info:
                duration_sec = duration / 1000
                return f"[音频: {duration_sec:.1f}秒]", file_info

            return "[音频下载失败]", None

        except AttachmentPersistError:
            raise
        except Exception as e:
            logger.error(f"处理音频消息失败: {e}")
            return "[音频]", None

    async def _handle_media_message(self, message: Any) -> tuple[str, dict | None]:
        """处理视频/媒体消息。"""
        try:
            content = json.loads(message.content)
            file_key = content.get("file_key")
            duration = content.get("duration", 0)

            if not file_key:
                return "[视频]", None

            # 下载视频
            file_info = await self._file_service.download_media(
                file_key=file_key,
                message_id=message.message_id,
            )

            if file_info:
                duration_sec = duration / 1000
                return f"[视频: {duration_sec:.1f}秒]", file_info

            return "[视频下载失败]", None

        except AttachmentPersistError:
            raise
        except Exception as e:
            logger.error(f"处理视频消息失败: {e}")
            return "[视频]", None

    # ==================== 文件消息发送 ====================

    # 兜底去重记录的保留期，与卡片上下文的 24h 有效期（``_CARD_CONTEXT_TTL_SECONDS``）
    # 对齐：一个请求可以先发文件、再抬审批卡片等人点，卡片最长可以等 24h 才继续走到
    # chat.final 兜底。保留期短于这个窗口，早前发出的文件会在终态兜底时被当成
    # 「没发过」而重发一次。条目本身只有 req_id 和若干路径，24h 与 1h 的内存量级相同。
    _SENT_FILE_PATHS_TTL_SECONDS = _CARD_CONTEXT_TTL_SECONDS
    # 写入路径清扫的节流间隔：一条消息可能连着发多个文件，逐条登记都做一次全表扫描
    # 没有必要，按时间节流后回收的实时性也不受影响。
    _SENT_FILE_PATHS_PRUNE_INTERVAL_SECONDS = 30.0

    def _remember_sent_file_path(self, req_id: str, file_path: str) -> None:
        """记录本请求已发出的文件路径，并在写入时按 TTL 清扫旧请求。"""
        now = time.time()
        if now - self._sent_file_paths_pruned_at >= self._SENT_FILE_PATHS_PRUNE_INTERVAL_SECONDS:
            self._prune_sent_file_paths(now)
            self._sent_file_paths_pruned_at = now
        # 每次登记都刷新时间戳（滑窗 TTL）。一个请求可能分多次发文件，若时间戳冻结在
        # 首次写入时刻，间隔较长的请求会在 chat.final 兜底时被判过期，导致文件重发。
        entry = self._sent_file_paths_by_req.get(req_id)
        paths = entry[1] if entry is not None else set()
        self._sent_file_paths_by_req[req_id] = (now, paths)
        paths.add(os.path.abspath(file_path))

    def _already_sent_file_paths(self, req_id: str) -> set[str]:
        """读取本请求已发出的文件路径；命中过期条目时顺手回收并返回空集。"""
        entry = self._sent_file_paths_by_req.get(req_id)
        if entry is None:
            return set()
        if time.time() - entry[0] > self._SENT_FILE_PATHS_TTL_SECONDS:
            self._sent_file_paths_by_req.pop(req_id, None)
            return set()
        return set(entry[1])

    def _prune_sent_file_paths(self, now: float | None = None) -> None:
        """回收超出 TTL 的去重记录，避免按 request_id 只写不删常驻内存。"""
        current = time.time() if now is None else now
        stale = [
            request_id
            for request_id, (seen_at, _paths) in self._sent_file_paths_by_req.items()
            if current - seen_at > self._SENT_FILE_PATHS_TTL_SECONDS
        ]
        for request_id in stale:
            self._sent_file_paths_by_req.pop(request_id, None)

    async def _send_file_message(
        self,
        msg: Message,
        *,
        delivery: DeliveryTarget | None = None,
    ) -> None:
        """
        发送文件消息（支持图片/音频/视频/普通文件）。

        Args:
            msg: 包含文件信息的消息对象
            delivery: V2 分发时的投递地址（优先于 msg.metadata）。
        """
        payload = msg.payload if isinstance(msg.payload, dict) else {}
        files = payload.get("files", [])

        if not files:
            logger.warning("飞书发送文件消息：无文件信息")
            return

        # team 模式优先用 delivery（与 _send_team_message / chat.final 路径一致）
        if delivery is not None and getattr(delivery, "chat_id", ""):
            receive_id = delivery.chat_id
            id_type = getattr(delivery, "id_type", "") or "chat_id"
        else:
            receive_id, id_type = self._extract_receive_info(msg)
        logger.info(f"飞书发送文件消息: receive_id={receive_id}, id_type={id_type}")

        for file_info in files:
            # 支持两种格式：路径字符串 或 包含 path 字段的字典
            if isinstance(file_info, dict):
                file_path = file_info.get("path", "")
                file_name = file_info.get("name", os.path.basename(file_path))
            else:
                file_path = str(file_info)
                file_name = os.path.basename(file_path)

            if not file_path or not os.path.exists(file_path):
                logger.warning(f"飞书发送文件：文件不存在 {file_path}")
                continue

            req_id = str(getattr(msg, "id", "") or "")
            if req_id:
                self._remember_sent_file_path(req_id, file_path)

            if is_image_file(file_path):
                await self._send_image_message(receive_id, id_type, file_path)
            elif is_audio_file(file_path):
                await self._send_audio_message(receive_id, id_type, file_path, file_name)
            elif is_video_file(file_path):
                await self._send_video_message(receive_id, id_type, file_path, file_name)
            else:
                await self._send_file_card(receive_id, id_type, file_path, file_name)

    async def _create_and_send_message(
        self,
        request: FeishuMessageSendRequest,
    ) -> None:
        """构建并发送飞书消息（在线程池中执行同步 SDK 调用，支持重试）。"""
        loop = asyncio.get_running_loop()
        last_error: Exception | None = None

        for attempt in range(request.max_retries):
            try:
                def _do_send():
                    req = (
                        CreateMessageRequest.builder()
                        .receive_id_type(request.id_type)
                        .request_body(
                            CreateMessageRequestBody.builder()
                            .receive_id(request.receive_id)
                            .msg_type(request.msg_type)
                            .content(request.content)
                            .build()
                        )
                        .build()
                    )
                    return self._api_client.im.v1.message.create(req)

                response = await loop.run_in_executor(None, _do_send)

                if not response.success():
                    logger.warning(
                        "飞书发送消息失败 (尝试 %d/%d, msg_type=%s%s): code=%s msg=%s",
                        attempt + 1, request.max_retries,
                        request.msg_type,
                        f" {request.log_label}" if request.log_label else "",
                        response.code,
                        response.msg,
                    )
                    last_error = RuntimeError(
                        f"飞书发送消息失败: code={response.code} msg={response.msg}"
                    )
                    if attempt < request.max_retries - 1:
                        await asyncio.sleep(1 * (attempt + 1))
                        continue
                else:
                    logger.info("飞书消息发送成功: msg_type=%s%s", request.msg_type,
                                f" {request.log_label}" if request.log_label else "")
                    return

            except Exception as e:
                logger.warning(
                    "飞书发送消息异常 (尝试 %d/%d, msg_type=%s%s): %s",
                    attempt + 1, request.max_retries,
                    request.msg_type,
                    f" {request.log_label}" if request.log_label else "",
                    e,
                )
                last_error = e
                if attempt < request.max_retries - 1:
                    await asyncio.sleep(1 * (attempt + 1))
                    continue

        if last_error is not None:
            raise last_error

    async def _send_image_message(
        self,
        receive_id: str,
        id_type: str,
        file_path: str,
    ) -> None:
        """
        发送图片消息。

        优先使用 image.create API（返回 image_key，发送 image 消息），
        失败时回退到 file.create API（发送 file 消息）。
        """
        try:
            upload_result = await self._file_service.upload_image(file_path)
            if not upload_result:
                logger.error(f"飞书上传图片失败: {file_path}")
                return

            file_type = upload_result.get("file_type", "image")
            image_key = upload_result.get("image_key")
            file_key = upload_result.get("file_key")

            if file_type == "image" and image_key:
                content = json.dumps({"image_key": image_key}, ensure_ascii=False)
                msg_type = "image"
            elif file_key:
                content = json.dumps({"file_key": file_key}, ensure_ascii=False)
                msg_type = "file"
            else:
                logger.error(f"飞书上传图片返回无效: {upload_result}")
                return

            await self._create_and_send_message(
                FeishuMessageSendRequest(
                    receive_id=receive_id,
                    id_type=id_type,
                    msg_type=msg_type,
                    content=content,
                    log_label=os.path.basename(file_path),
                )
            )

        except Exception as e:
            logger.error(f"发送飞书图片消息异常: {e}")

    async def _send_audio_message(
        self,
        receive_id: str,
        id_type: str,
        file_path: str,
        file_name: str,
    ) -> None:
        """
        发送音频消息。

        若文件为 .opus 格式（飞书原生），使用 msg_type=audio 发送（可在线播放）；
        其他格式降级为普通文件消息。
        """
        try:
            upload_result = await self._file_service.upload_file_resource(file_path)
            if not upload_result:
                logger.error(f"飞书上传音频失败: {file_path}")
                return

            file_key = upload_result.get("file_key")
            if not file_key:
                logger.error(f"飞书上传音频返回无效: {file_path}")
                return

            feishu_file_type = upload_result.get("file_type", "stream")

            if feishu_file_type == "opus":
                # opus 格式支持在线播放
                content = json.dumps({"file_key": file_key}, ensure_ascii=False)
                msg_type = "audio"
            else:
                # 其他音频格式作为普通文件发送
                content = json.dumps({"file_key": file_key}, ensure_ascii=False)
                msg_type = "file"

            await self._create_and_send_message(
                FeishuMessageSendRequest(
                    receive_id=receive_id,
                    id_type=id_type,
                    msg_type=msg_type,
                    content=content,
                    log_label=file_name,
                )
            )

        except Exception as e:
            logger.error(f"发送飞书音频消息异常: {e}")

    async def _send_video_message(
        self,
        receive_id: str,
        id_type: str,
        file_path: str,
        file_name: str,
    ) -> None:
        """
        发送视频消息（msg_type=media，支持在线播放）。

        飞书 media 消息内容：{"file_key": "..."}（thumbnail 可选，此处省略）
        """
        try:
            upload_result = await self._file_service.upload_file_resource(file_path)
            if not upload_result:
                logger.error(f"飞书上传视频失败: {file_path}")
                return

            file_key = upload_result.get("file_key")
            if not file_key:
                logger.error(f"飞书上传视频返回无效: {file_path}")
                return

            content = json.dumps({"file_key": file_key}, ensure_ascii=False)

            await self._create_and_send_message(
                FeishuMessageSendRequest(
                    receive_id=receive_id,
                    id_type=id_type,
                    msg_type="media",
                    content=content,
                    log_label=file_name,
                )
            )

        except Exception as e:
            logger.error(f"发送飞书视频消息异常: {e}")

    async def _send_file_card(
        self,
        receive_id: str,
        id_type: str,
        file_path: str,
        file_name: str,
    ) -> None:
        """发送普通文件消息（msg_type=file）。"""
        try:
            upload_result = await self._file_service.upload_file_resource(file_path)
            if not upload_result:
                logger.error(f"飞书上传文件失败: {file_path}")
                return

            file_key = upload_result.get("file_key")
            if not file_key:
                logger.error(f"飞书上传文件返回无效: {file_path}")
                return

            content = json.dumps({"file_key": file_key}, ensure_ascii=False)

            await self._create_and_send_message(
                FeishuMessageSendRequest(
                    receive_id=receive_id,
                    id_type=id_type,
                    msg_type="file",
                    content=content,
                    log_label=file_name,
                )
            )

        except Exception as e:
            logger.error(f"发送飞书文件消息异常: {e}")

    async def _send_team_message(
        self,
        msg: Message,
        *,
        delivery: DeliveryTarget | None = None,
        mention_member_ids: list[str] | None = None,
        mention_all: bool = False,
    ) -> None:
        """
        发送Agent Team消息卡片。

        Args:
            msg: 包含 team.message payload 的消息对象
            delivery: V2 分发时的投递地址（优先于 msg.metadata）
            mention_member_ids: V2 分发时的 @ 物理用户 ID 列表（飞书 open_id）
            mention_all: True 时 @所有人，忽略 mention_member_ids
        """
        try:
            payload = msg.payload if isinstance(msg.payload, dict) else {}
            event = payload.get("event", {})
            message_type = event.get("type", "")
            from_member = event.get("from_member", "")
            to_member = event.get("to_member", "")
            content = event.get("content", "")

            if not from_member or not content:
                logger.warning("发送Team消息卡片：缺少必要字段 from_member 或 content")
                return

            # 构建 card 元素
            elements = []

            # 接收者信息
            if message_type == "team.message.broadcast":
                receiver_text = "📢 **广播消息**"
            elif message_type == "team.message.p2p":
                receiver_text = f"👤 **发给: {to_member}**"
            else:
                receiver_text = f"📋 **类型: {message_type}**"

            elements.append({
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": receiver_text
                }
            })

            # 添加分隔线
            elements.append({"tag": "hr"})

            # 消息内容 — V2: 注入 @ 标签
            # @ 前缀作为独立元素（lark_md 原生支持 <at> 标签），
            # 正文走标准 markdown→飞书元素转换，避免 lark_md 不支持的语法以字面文本显示
            if mention_all:
                # @所有人：使用飞书 <at id=all></at> 标签
                elements.append({
                    "tag": "div",
                    "text": {"tag": "lark_md", "content": "<at id=all></at>"}
                })
            elif mention_member_ids:
                at_prefix = " ".join(
                    f"<at id={uid}></at>"
                    for uid in mention_member_ids
                    if uid and not uid.startswith("bot")
                )
                if at_prefix:
                    elements.append({
                        "tag": "div",
                        "text": {"tag": "lark_md", "content": at_prefix}
                    })

            elements.extend(self._build_feishu_card_elements(content))

            # 构建卡片
            card = {
                "config": {"wide_screen_mode": True},
                "header": {
                    "title": {
                        "tag": "plain_text",
                        "content": f"🤖 {from_member}"
                    },
                    "template": "teal"
                },
                "elements": elements,
            }

            # 发送卡片 — V2 delivery 优先
            if delivery is not None and delivery.chat_id:
                receive_id = delivery.chat_id
                id_type = delivery.id_type or "chat_id"
            else:
                receive_id, id_type = self._extract_receive_info(msg)
            card_json = json.dumps(card, ensure_ascii=False)

            await self._create_and_send_message(
                FeishuMessageSendRequest(
                    receive_id=receive_id,
                    id_type=id_type,
                    msg_type="interactive",
                    content=card_json,
                    log_label=f"team_message:{message_type}",
                )
            )

            logger.info(
                "[FeishuChannel] 发送Team消息卡片: type=%s, from=%s, to=%s receive_id=%s",
                message_type,
                from_member,
                to_member if message_type == "team.message.p2p" else "broadcast",
                receive_id,
            )

        except Exception as e:
            logger.error(f"发送Team消息卡片时发生异常: {e}", exc_info=True)

    async def _send_media_message(
        self,
        msg: Message,
        *,
        delivery: DeliveryTarget | None = None,
    ) -> None:
        """
        发送媒体消息（video/audio）入口，与文件消息统一处理。
        """
        await self._send_file_message(msg, delivery=delivery)

    def _filter_user_info_for_group(self, content: str, metadata: dict[str, Any]) -> str:
        """
        过滤群聊消息中的用户实际信息。

        在群聊中回复时，移除可能包含用户隐私信息的内容。
        私聊时不过滤。

        Args:
            content: 原始消息内容
            metadata: 消息元数据

        Returns:
            str: 过滤后的消息内容
        """
        chat_type = str(metadata.get("chat_type") or "").strip()
        im_chat_type = str(metadata.get("im_chat_type") or "").strip()
        is_group = chat_type == "group" or im_chat_type == "group"

        if not is_group:
            return content

        filtered_content = content

        user_sensitive_patterns = [
            r'\b[\w\.-]+@[\w\.-]+\.\w+\b',
            r'\b(?:电话|手机|联系方式|手机号|电话号码)[:：]?\s*[\d\s-]{7,15}\b',
            r'\b1[3-9]\d{9}\b',
            r'\b(?:身份证|身份证号|ID)[:：]?\s*\d{15,18}\b',
            r'\b\d{15,18}\b',
            r'ou_[a-zA-Z0-9]{20,}',
            r'on_[a-zA-Z0-9]{20,}',
            r'\b(?:密码|password|pwd)[:：]?\s*\S+\b',
            r'\b(?:地址|住址|家庭住址)[:：]?\s*[^\n]{10,50}\b',
        ]

        for pattern in user_sensitive_patterns:
            filtered_content = re.sub(pattern, '[已过滤]', filtered_content, flags=re.IGNORECASE)

        return filtered_content
