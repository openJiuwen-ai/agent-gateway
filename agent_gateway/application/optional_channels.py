# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Own optional channels without changing their single-process protocol behavior."""

from __future__ import annotations

import asyncio
from importlib import import_module
from collections.abc import Callable
import logging
import math
import os
import ssl
import time
from typing import Any

from agent_gateway.startup.deployment_profile import DeploymentProfile

from agent_gateway.application.channel_runtime import (
    ChannelRuntime,
    ChannelSpec,
    LifecycleState,
    adapter_for_inbound,
)
from agent_gateway.channel_manager.base import ChannelType
from agent_gateway.channel_manager.catalog import (
    DEFAULT_CHANNEL_MOUNT,
    StopMode,
    describe,
    iter_descriptors,
    resolve_family,
)
from agent_gateway.routing.keys import ChannelKey

logger = logging.getLogger("gateway")
_FEISHU_DEFAULT_API_BASE = "https://open.feishu.cn"
_DINGTALK_DEFAULT_API_BASE = "https://api.dingtalk.com"
_DINGTALK_DEFAULT_OAPI_BASE = "https://oapi.dingtalk.com"
_XIAOYI_DEFAULT_PUSH_URL = "https://hag.cloud.huawei.com/open-ability-agent/v1/agent-webhook"
# start() 正常返回但从未进入运行态（前置校验失败/可选依赖缺失），与正常停止区分。
_START_NOT_RUNNING = "channel start returned without running (check configuration or optional dependency)"
# 单实例通道的默认实例标识。
_DEFAULT_INSTANCE = "default"
# 停止通道时的等待上限；挂载声明可按族覆盖（None 表示等待优雅退出不设上限）。
_DEFAULT_TASK_CANCEL_TIMEOUT_SECONDS = 5.0
_DEFAULT_CHANNEL_STOP_TIMEOUT_SECONDS = 10.0
# 这些族保留原有停止语义：取消旧任务后在后台等待，不阻塞配置回调。
_BACKGROUND_STOP_FAMILIES = frozenset(
    d.family for d in iter_descriptors() if d.mount.stop_mode is StopMode.BACKGROUND
)


def _a2a_request_timeout(default: float = 600.0) -> float:
    raw = str(os.getenv("A2A_SERVER_REQUEST_TIMEOUT_SEC", "") or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = None
    if value is None or not math.isfinite(value) or value <= 0:
        logger.warning(
            "[App] A2A_SERVER_REQUEST_TIMEOUT_SEC=%r 无效，回退默认 %.0fs", raw, default
        )
        return default
    return value


async def _prepare_channel_module(name: str):
    """Import declarations off-loop and join non-preemptible imports on shutdown."""
    task = asyncio.create_task(asyncio.to_thread(import_module, name), name="optional-channel-import")
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def _is_channel_enabled(conf: dict | None, required_fields: list[str]) -> tuple[bool, str]:
    if conf is None:
        return False, "missing or invalid config"
    enabled_raw = conf.get("enabled", None)
    if enabled_raw is None:
        all_fields_present = all(conf.get(f) for f in required_fields)
        return all_fields_present, f"missing {','.join(required_fields)}" if not all_fields_present else ""
    return bool(enabled_raw), "enabled = false" if not enabled_raw else ""


def _duplicate_spec(specs: dict[ChannelKey, ChannelSpec], key: ChannelKey, family: str) -> bool:
    # 重复运行键跳过并告警（与跳过单个非法 app 一致），避免整族失败、保存期 INTERNAL_ERROR
    # 与启动加载时对永久性配置错误的无限退避重试；保留首个合法实例。
    if key in specs:
        logger.warning(
            "[App] channels.%s duplicate instance identity %r, skipping", family, key.app_id
        )
        return True
    return False


def _single_instance_spec(family: str, section: Any, enabled: bool, create) -> dict[ChannelKey, ChannelSpec]:
    if not enabled:
        return {}
    key = ChannelKey(family, _DEFAULT_INSTANCE)
    return {key: ChannelSpec(key=key, config=section, factory=lambda: create(section))}


def _single_instance_specs(
    family: str, display: str, section: Any, required_fields: list[str], create,
) -> dict[ChannelKey, ChannelSpec]:
    """统一单实例族的配置校验、日志与 ChannelSpec 构造。"""
    if not isinstance(section, dict):
        logger.info("[App] channels.%s missing or invalid, %s disabled", family, display)
        return {}
    enabled, reason = _is_channel_enabled(section, required_fields)
    if not enabled:
        logger.info("[App] channels.%s.%s, %s disabled", family, reason, display)
    return _single_instance_spec(family, section, enabled, create)


def _normalize_channel_conf_in_place(conf: Any) -> None:
    """原地归一化 feishu/xiaoyi 段。

    必须写回同一个 dict：_reconcile 读取的是 manager 的最新快照，而不是回调入参；
    归一化也必须先于变更检测，否则平铺旧格式每次回调都会被判为变更。
    """
    from agent_gateway.channel_manager.web.app_web_handlers import (
        _normalize_feishu_conf, _normalize_xiaoyi_conf,
    )

    if not isinstance(conf, dict):
        return
    feishu_raw = conf.get("feishu")
    if isinstance(feishu_raw, dict):
        conf["feishu"] = _normalize_feishu_conf(feishu_raw)
    xiaoyi_raw = conf.get("xiaoyi")
    if isinstance(xiaoyi_raw, dict):
        conf["xiaoyi"] = _normalize_xiaoyi_conf(xiaoyi_raw)


def _build_feishu_config(
    config_cls: Any, app: dict, *, channel_id: str, bot_key: str = "",
    my_open_id_fallback: bool = False, use_config_merge_window: bool = False,
):
    """按个人/企业飞书共用字段构造配置；差异仅在 channel_id、bot_key 与 my_user_id 兜底。"""
    persistent_agent_id = str(app.get("persistent_agent_id") or "").strip()
    my_user_id = app.get("my_user_id")
    if my_open_id_fallback and not my_user_id:
        my_user_id = app.get("my_open_id")
    merge_window = (
        {"message_merge_window_ms": int(app.get("message_merge_window_ms", 15000))}
        if use_config_merge_window else {}
    )
    return config_cls(
        enabled=True,
        app_id=str(app.get("app_id") or "").strip(),
        app_secret=str(app.get("app_secret") or "").strip(),
        agent_id=persistent_agent_id,
        bot_open_id=str(app.get("bot_open_id") or "").strip() if persistent_agent_id else "",
        encrypt_key=str(app.get("encrypt_key") or "").strip(),
        verification_token=str(app.get("verification_token") or "").strip(),
        allow_from=app.get("allow_from") or [],
        enable_streaming=bool(app.get("enable_streaming", True)),
        chat_id=str(app.get("chat_id") or "").strip(),
        channel_id=channel_id,
        bot_key=bot_key,
        last_chat_id=str(app.get("last_chat_id") or "").strip(),
        last_open_id=str(app.get("last_open_id") or "").strip(),
        group_digital_avatar=bool(app.get("group_digital_avatar", False)),
        my_user_id=str(my_user_id or "").strip(),
        bot_name=str(app.get("bot_name") or "").strip(),
        enable_memory=bool(app.get("enable_memory", False)),
        api_base=str(app.get("api_base") or "").strip() or _FEISHU_DEFAULT_API_BASE,
        **merge_window,
    )


def _feishu_entries(section):
    """按配置顺序产出有效且键唯一的 feishu 实例 (key, app)。"""
    apps = section.get("apps") or [] if isinstance(section, dict) else []
    seen = set()
    for app in apps:
        if not app.get("enabled", True):
            continue
        enabled, reason = _is_channel_enabled(app, ["app_id", "app_secret"])
        if not enabled:
            logger.info("[App] channels.feishu.apps[].%s, skipping", reason)
            continue
        app_id = str(app.get("app_id") or "").strip()
        key = ChannelKey(ChannelType.FEISHU.value, app_id or _DEFAULT_INSTANCE)
        if key in seen:
            logger.warning("[App] channels.feishu duplicate instance identity %r, skipping", key.app_id)
            continue
        seen.add(key)
        yield key, app


def _xiaoyi_entries(section):
    """按配置顺序产出有效且键唯一的 xiaoyi 实例 (key, app)。"""
    apps = section.get("apps") or [] if isinstance(section, dict) else []
    seen = set()
    for app in apps:
        if not app.get("enabled", True):
            continue
        enabled, reason = _is_channel_enabled(app, ["ak", "sk", "agent_id"])
        if not enabled:
            logger.info("[App] channels.xiaoyi.apps[].%s, skipping", reason)
            continue
        api_id = str(app.get("api_id") or "").strip()
        is_default = app.get("is_default", False) or len(apps) == 1
        if not api_id and not is_default:
            logger.warning("[App] channels.xiaoyi.apps[].api_id required for non-default, skipping")
            continue
        agent_id = str(app.get("agent_id") or "").strip()
        key = ChannelKey(ChannelType.XIAOYI.value, agent_id or _DEFAULT_INSTANCE)
        if key in seen:
            logger.warning("[App] channels.xiaoyi duplicate instance identity %r, skipping", key.app_id)
            continue
        seen.add(key)
        yield key, app


async def _create_telegram(section):
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    from agent_gateway.channel_manager.im_platforms.telegram.telegram_connect import (
        TelegramChannel,
        TelegramChannelConfig,
    )
    config = TelegramChannelConfig(
        enabled=True,
        bot_token=str(section.get("bot_token") or "").strip(),
        allow_from=section.get("allow_from") or [],
        parse_mode=str(section.get("parse_mode") or "Markdown").strip(),
        group_chat_mode=str(section.get("group_chat_mode") or "mention").strip(),
    )
    logger.info("[App] TelegramChannel registered from config.yaml.channels.telegram")
    return TelegramChannel(config, _DummyBus())


async def _create_discord(section):
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    from agent_gateway.channel_manager.im_platforms.discord.discord_connect import (
        DiscordChannel,
        DiscordChannelConfig,
    )
    config = DiscordChannelConfig(
        enabled=True,
        bot_token=str(section.get("bot_token") or "").strip(),
        application_id=str(section.get("application_id") or "").strip(),
        guild_id=str(section.get("guild_id") or "").strip(),
        channel_id=str(section.get("channel_id") or "").strip(),
        allow_from=section.get("allow_from") or [],
        block_dm=(str(section.get("block_dm")).lower() in ["true", "1"]) or False,
    )
    logger.info("[App] DiscordChannel registered from config.yaml.channels.discord")
    return DiscordChannel(config, _DummyBus())


async def _create_slack(section):
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    from agent_gateway.channel_manager.im_platforms.slack.slack_connect import (
        SlackChannel,
        SlackChannelConfig,
    )
    reply_in_thread_raw = section.get("reply_in_thread", True)
    reply_in_thread = (
        str(reply_in_thread_raw).strip().lower() in ("true", "1", "yes", "on")
        if isinstance(reply_in_thread_raw, str)
        else bool(reply_in_thread_raw)
    )
    config = SlackChannelConfig(
        enabled=True,
        bot_token=str(section.get("bot_token") or "").strip(),
        app_token=str(section.get("app_token") or "").strip(),
        allow_from=section.get("allow_from") or [],
        allowed_channel_ids=section.get("allowed_channel_ids") or [],
        default_channel_id=str(section.get("default_channel_id") or "").strip(),
        reply_in_thread=reply_in_thread,
    )
    logger.info("[App] SlackChannel registered from config.yaml.channels.slack")
    return SlackChannel(config, _DummyBus())


async def _create_whatsapp(section):
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    from agent_gateway.channel_manager.im_platforms.whatsapp.whatsapp_connect import (
        WhatsAppChannel,
        WhatsAppChannelConfig,
    )
    bridge_env_raw = section.get("bridge_env") or {}
    bridge_env = bridge_env_raw if isinstance(bridge_env_raw, dict) else {}
    config = WhatsAppChannelConfig(
        enabled=True,
        enable_streaming=bool(section.get("enable_streaming", True)),
        bridge_ws_url=str(section.get("bridge_ws_url") or "ws://127.0.0.1:19600/ws").strip(),
        allow_from=section.get("allow_from") or [],
        default_jid=str(section.get("default_jid") or "").strip(),
        auto_start_bridge=bool(section.get("auto_start_bridge", False)),
        bridge_command=str(section.get("bridge_command") or "node scripts/whatsapp-bridge.js").strip(),
        bridge_workdir=str(section.get("bridge_workdir") or "").strip(),
        bridge_env={str(k): str(v) for k, v in bridge_env.items()},
    )
    logger.info("[App] WhatsAppChannel registered from config.yaml.channels.whatsapp")
    return WhatsAppChannel(config, _DummyBus())


async def _create_wechat(section):
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    from agent_gateway.channel_manager.im_platforms.wechat.wechat_connect import (
        WechatChannel,
        WechatConfig,
    )
    config = WechatConfig(
        enabled=True,
        base_url=str(section.get("base_url") or "https://ilinkai.weixin.qq.com").strip(),
        bot_token=str(section.get("bot_token") or "").strip(),
        ilink_bot_id=str(section.get("ilink_bot_id") or "").strip(),
        ilink_user_id=str(section.get("ilink_user_id") or "").strip(),
        allow_from=section.get("allow_from") or [],
        auto_login=bool(section.get("auto_login", True)),
        qrcode_poll_interval_sec=float(section.get("qrcode_poll_interval_sec", 2.0)),
        long_poll_timeout_sec=int(section.get("long_poll_timeout_sec", 45)),
        backoff_base_sec=float(section.get("backoff_base_sec", 1.0)),
        backoff_max_sec=float(section.get("backoff_max_sec", 30.0)),
        credential_file=str(section.get("credential_file") or "~/.wx-ai-bridge/credentials.json").strip(),
        enable_streaming=bool(section.get("enable_streaming", True)),
    )
    logger.info("[App] WechatChannel registered from config.yaml.channels.wechat")
    return WechatChannel(config, _DummyBus())


async def _create_feishu(app):
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    module = await _prepare_channel_module(
        "agent_gateway.channel_manager.im_platforms.feishu.feishu_connect"
    )
    FeishuChannel, FeishuConfig = module.FeishuChannel, module.FeishuConfig
    config = _build_feishu_config(
        FeishuConfig, app, channel_id=ChannelType.FEISHU.value,
        my_open_id_fallback=True, use_config_merge_window=True,
    )
    adapter = None
    if config.group_digital_avatar:
        from agent_gateway.channel_manager.im_platforms.feishu.feishu_im_adapter import (
            FeishuIMPlatformAdapter,
        )
        adapter = FeishuIMPlatformAdapter(my_open_id=config.my_user_id, bot_name=config.bot_name)
    logger.info("[App] FeishuChannel(app=%s) registered from channels.feishu.apps", config.app_id)
    return FeishuChannel(config, _DummyBus(), im_platform_adapter=adapter)


async def _create_xiaoyi(app):
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    module = await _prepare_channel_module(
        "agent_gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_connect"
    )
    XiaoyiChannel, XiaoyiChannelConfig = module.XiaoyiChannel, module.XiaoyiChannelConfig
    api_id = str(app.get("api_id") or "").strip()
    raw_allow = app.get("allow_from")
    if raw_allow is None:
        allow_from = []
    elif isinstance(raw_allow, list):
        allow_from = [str(item).strip() for item in raw_allow if str(item).strip()]
    else:
        raise ValueError("channels.xiaoyi.apps[].allow_from must be a list")
    config = XiaoyiChannelConfig(
        enabled=True,
        channel_id=ChannelType.XIAOYI.value,
        mode=str(app.get("mode") or "xiaoyi_channel").strip(),
        ak=str(app.get("ak") or "").strip(),
        sk=str(app.get("sk") or "").strip(),
        agent_id=str(app.get("agent_id") or "").strip(),
        api_id=api_id,
        enable_streaming=bool(app.get("enable_streaming", True)),
        ws_url1=str(app.get("ws_url1") or "").strip(),
        ws_url2=str(app.get("ws_url2") or "").strip(),
        uid=str(app.get("uid") or "").strip(),
        api_key=str(app.get("api_key") or "").strip(),
        push_id=str(app.get("push_id") or "").strip(),
        push_url=str(app.get("push_url") or "").strip() or _XIAOYI_DEFAULT_PUSH_URL,
        file_upload_url=str(app.get("file_upload_url") or "").strip(),
        allow_from=allow_from,
    )
    logger.info("[App] XiaoyiChannel(api_id=%s) from channels.xiaoyi.apps", api_id or _DEFAULT_INSTANCE)
    return XiaoyiChannel(config, _DummyBus())


async def _create_ssh(section):
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    from agent_gateway.channel_manager.protocol.ssh.ssh_connect import SshChannel, SshChannelConfig
    from agent_gateway.extensions.auth.ssh_key_registry import KeyRegistry
    config = SshChannelConfig.from_dict({**section, "enabled": True})
    logger.info(
        "[App] SshChannel registered from config.yaml.channels.ssh "
        "(listen %s:%s -> MessageHandler; southbound via agent client; auth=%s)",
        config.listen_host, config.listen_port, config.auth.enabled,
    )
    return SshChannel(config, _DummyBus(), key_registry=KeyRegistry())


async def _create_dingtalk_channel(settings: dict):
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import (
        DingTalkChannel,
        DingTalkConfig,
    )

    config = DingTalkConfig.model_validate(settings)
    logger.info("[App] DingTalkChannel registered from channels.dingtalk: client_id=%s", config.client_id)
    return DingTalkChannel(config, _DummyBus())


class OptionalChannels:
    """Keep optional channel instances, config work, and shutdown ownership together.

    The single host calls the three stop stages around its existing Web/TUI
    shutdown. Web proxy resources remain owned and closed by WebChannel.
    """

    def __init__(
        self,
        *,
        channel_manager: Any,
        message_handler: Any,
        im_inbound: Any,
        im_outbound: Any,
        agent_server_ext: Any,
        web_channel: Any,
        initial_channels_conf: dict[str, Any],
        homepage_request_dispatched: asyncio.Event,
        schedule_agent_prewarm_sync: Callable[..., None],
        log_stage: Callable[[str], None],
        deployment_profile: DeploymentProfile,
    ) -> None:
        self._deployment_profile = deployment_profile
        self._channel_manager = channel_manager
        self._message_handler = message_handler
        self._im_inbound = im_inbound
        self._im_outbound = im_outbound
        self._agent_server_ext = agent_server_ext
        self._web_channel = web_channel
        self._initial_channels_conf = initial_channels_conf
        self._homepage_request_dispatched = homepage_request_dispatched
        self._schedule_agent_prewarm_sync = schedule_agent_prewarm_sync
        self._log_stage = log_stage
        self._channel_config_task: asyncio.Task[None] | None = None
        self._channel_retry_tasks: set[asyncio.Task[None]] = set()
        self._background_stop_tasks: set[asyncio.Task[None]] = set()
        self._channels_stopped = False
        self._a2a_start_task: asyncio.Task[None] | None = None
        # 所有配置驱动族都按 ChannelKey 记录运行实例；专属引擎只保留真实共享资源。
        self._runtimes: dict[ChannelKey, ChannelRuntime] = {}
        # WeLink 共享 reader 的族级 owner；Channel 实例真源仍是 _runtimes。
        self._welink_runtime_instance = None
        # 预建各族锁，避免在配置回调（可能被测试替换 asyncio）里再构造锁。
        self._family_locks: dict[str, asyncio.Lock] = {
            name: asyncio.Lock()
            for name in (
                ChannelType.FEISHU.value,
                ChannelType.FEISHU_ENTERPRISE.value,
                ChannelType.XIAOYI.value,
                ChannelType.DINGTALK.value,
                ChannelType.WELINK.value,
                ChannelType.TELEGRAM.value,
                ChannelType.WHATSAPP.value,
                ChannelType.DISCORD.value,
                ChannelType.SLACK.value,
                ChannelType.WECOM.value,
                ChannelType.WECHAT.value,
                ChannelType.SSH.value,
            )
        }
        # 族级钩子用显式登记表分派，避免 getattr + 字符串拼接：调用关系可被 IDE、AST 扫描
        # 与静态分析直接追踪，新增族时漏登记也会在评审中显式可见。
        self._spec_builders: dict[str, Callable[[Any], dict[ChannelKey, ChannelSpec]]] = {
            ChannelType.TELEGRAM.value: self._specs_telegram,
            ChannelType.DISCORD.value: self._specs_discord,
            ChannelType.SLACK.value: self._specs_slack,
            ChannelType.WHATSAPP.value: self._specs_whatsapp,
            ChannelType.WECOM.value: self._specs_wecom,
            ChannelType.WECHAT.value: self._specs_wechat,
            ChannelType.FEISHU.value: self._specs_feishu,
            ChannelType.FEISHU_ENTERPRISE.value: self._specs_feishu_enterprise,
            ChannelType.XIAOYI.value: self._specs_xiaoyi,
            ChannelType.DINGTALK.value: self._specs_dingtalk,
            ChannelType.WELINK.value: self._specs_welink,
            ChannelType.SSH.value: self._specs_ssh,
        }
        self._post_reconcile_hooks: dict[str, Callable[[Any], None]] = {
            ChannelType.FEISHU.value: self._post_reconcile_feishu,
            ChannelType.XIAOYI.value: self._post_reconcile_xiaoyi,
            ChannelType.WELINK.value: self._post_reconcile_welink,
            ChannelType.SSH.value: self._post_reconcile_ssh,
        }
        self._start_failed_hooks: dict[str, Callable[[BaseException], None]] = {
            ChannelType.SSH.value: self._on_start_failed_ssh,
            ChannelType.A2A.value: self._on_start_failed_a2a,
        }
        self._runtime_cleanup_hooks: dict[str, Callable[[ChannelRuntime], None]] = {
            ChannelType.FEISHU_ENTERPRISE.value: self._cleanup_runtime_feishu_enterprise,
            ChannelType.WECOM.value: self._cleanup_runtime_wecom,
            ChannelType.SSH.value: self._cleanup_runtime_ssh,
        }
        self._last_channels_conf: dict = {}

    def install(self) -> None:
        """Install at the original single-host configuration callback boundary."""
        self._channel_manager.set_config_callback(self._apply_channel_config)

    def start_a2a(self) -> None:
        """Start the optional A2A listener at its original startup stage."""
        key = ChannelKey(ChannelType.A2A.value, _DEFAULT_INSTANCE)
        if key in self._runtimes:
            return
        a2a_server_enabled = str(os.getenv("A2A_SERVER_ENABLED", "")).strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        if not a2a_server_enabled:
            return
        # A2A is disabled in the normal Desktop path.  Avoid importing its
        # protocol server and dependencies unless this optional listener is on.
        from agent_gateway.channel_manager.protocol.a2a.a2a_connect import (
            A2AChannel,
            A2AChannelConfig,
        )
        from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus

        config = A2AChannelConfig(
            enabled=True,
            host=str(os.getenv("A2A_SERVER_HOST", "127.0.0.1")).strip() or "127.0.0.1",
            port=int(os.getenv("A2A_SERVER_PORT", "19100")),
            rpc_path=str(os.getenv("A2A_SERVER_PATH", "/a2a")).strip() or "/a2a",
            protocol_version=str(os.getenv("A2A_SERVER_PROTOCOL_VERSION", "1.0.0")).strip() or "1.0.0",
            card_path=str(
                os.getenv("A2A_SERVER_CARD_PATH", "/.well-known/agent-card.json")
            ).strip() or "/.well-known/agent-card.json",
            extended_card_path=str(
                os.getenv("A2A_SERVER_EXTENDED_CARD_PATH", "/agent/authenticatedExtendedCard")
            ).strip() or "/agent/authenticatedExtendedCard",
            app_name=str(
                os.getenv("A2A_SERVER_APP_NAME", "JiuwenSwarm Gateway A2A Server")
            ).strip() or "JiuwenSwarm Gateway A2A Server",
            app_description=str(
                os.getenv("A2A_SERVER_APP_DESCRIPTION", "A2A ingress for JiuwenSwarm Gateway")
            ).strip() or "A2A ingress for JiuwenSwarm Gateway",
            app_version=str(os.getenv("A2A_SERVER_APP_VERSION", "0.1.0")).strip() or "0.1.0",
            expose_reasoning=str(os.getenv("A2A_SERVER_EXPOSE_REASONING", "true")).strip().lower()
            not in {"0", "false", "no", "off"},
            request_timeout_sec=_a2a_request_timeout(),
        )

        channel = A2AChannel(config, _DummyBus())

        async def _create_a2a():
            return channel

        spec = ChannelSpec(key=key, config={}, factory=_create_a2a)
        self._runtimes[key] = ChannelRuntime(
            key=key, descriptor=describe(key.channel_id), desired={},
            channel=channel, state=LifecycleState.STARTING,
        )

        async def _start_a2a() -> None:
            try:
                await self._start_runtime(key, spec)
            except Exception as exc:  # noqa: BLE001 - optional channel isolation
                self._runtimes.pop(key, None)
                self._on_start_failed_a2a(exc)

        # Keep gateway startup non-blocking; failures are surfaced by the reserved start task.
        self._a2a_start_task = asyncio.create_task(_start_a2a(), name="a2a-channel-start")

    @staticmethod
    def _on_start_failed_a2a(exc: BaseException) -> None:
        logger.error(
            "[App] A2A server failed to start: %s. "
            "If A2A is enabled, install optional dependency with "
            "`uv sync --extra a2a` or `pip install \"agent-gateway[a2a]\"`.",
            exc,
        )

    def _set_agentos_ssh_key_issuer(self, 
        issuer,
        *,
        ephemeral_key_ttl_sec: float = 300.0,
    ) -> None:
        """Inject/clear SshChannel as ephemeral key issuer on AgentOSRouter extension."""
        setter = getattr(self._agent_server_ext, "set_key_issuer", None)
        if not callable(setter):
            return
        try:
            setter(issuer, ephemeral_key_ttl_sec=ephemeral_key_ttl_sec)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[App] failed to set AgentOS SSH key issuer: %s", exc)

    def _should_restart_channel(self, channel_name: str, old_conf: dict, new_conf: dict) -> bool:
        old_channel_conf = old_conf.get(channel_name) if isinstance(old_conf, dict) else None
        new_channel_conf = new_conf.get(channel_name) if isinstance(new_conf, dict) else None
        if (old_channel_conf is None) != (new_channel_conf is None):
            return True
        if old_channel_conf is None:
            return False
        return old_channel_conf != new_channel_conf

    async def _stop_channel(
        self, channel, task, channel_name: str, background_wait: bool = False, *,
        unregister: bool = True,
        stop_timeout: float | None = _DEFAULT_CHANNEL_STOP_TIMEOUT_SECONDS,
    ) -> None:
        if task is not None:
            task.cancel()
            if background_wait:

                async def wait_cancel():
                    try:
                        await task
                    except (TypeError, asyncio.CancelledError):
                        logger.info("[App] cancelled previous %sChannel task", channel_name.capitalize())
                    except Exception as e:  # noqa: BLE001
                        logger.warning(
                            "[App] ignored exception while waiting for previous %sChannel task: %s",
                            channel_name.capitalize(),
                            e,
                        )

                waiter = asyncio.create_task(wait_cancel(), name=f"wait_{channel_name}_cancel")
                self._background_stop_tasks.add(waiter)
                waiter.add_done_callback(self._background_stop_tasks.discard)
            else:
                try:
                    await asyncio.wait_for(task, timeout=_DEFAULT_TASK_CANCEL_TIMEOUT_SECONDS)
                except asyncio.TimeoutError:
                    logger.warning(
                        "[App] timeout while waiting for %sChannel task cancellation",
                        channel_name.capitalize(),
                    )
                except asyncio.CancelledError:
                    pass
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        "[App] ignored exception while waiting for previous %sChannel task: %s",
                        channel_name.capitalize(),
                        e,
                    )

        if channel is not None:
            try:
                await asyncio.wait_for(channel.stop(), timeout=stop_timeout)
            except asyncio.TimeoutError:
                logger.warning("[App] timeout while stopping %sChannel", channel_name.capitalize())
            except Exception as e:  # noqa: BLE001
                logger.warning("[App] failed to stop previous %sChannel: %s", channel_name.capitalize(), e)
            if unregister:
                self._channel_manager.unregister_channel(channel.channel_id)

    # ---- 统一生命周期：按 ChannelKey 建运行记录 + diff/reconcile ----

    def _family_runtime_keys(self, family: str) -> list[ChannelKey]:
        return [k for k in self._runtimes if resolve_family(k.channel_id) == family]

    async def _reconcile(self, family: str, *, force: bool = False) -> None:
        async with self._family_locks[family]:
            # 配置回调可能并发：锁内以 manager 的最新提交为准，旧回调不能回写已删除实例或旧凭据。
            # 用 get_conf_section 保留“该族未配置”与“空段”的区别，避免空段被当成启用。
            await self._reconcile_locked(
                family, self._channel_manager.get_conf_section(family), force=force
            )

    async def _reconcile_locked(self, family: str, section: Any, *, force: bool = False) -> None:
        try:
            desired = self._build_specs(family, section)
            current = {k: self._runtimes[k] for k in self._family_runtime_keys(family)}
            # force 对应 mark_channel_restart_pending：配置快照未变也须重启
            # （如微信解绑仅删凭据文件、YAML 不变，但运行实例仍持旧凭据）。
            starts = [
                (key, spec)
                for key, spec in desired.items()
                if force or key not in current or current[key].effective != spec.config
            ]
            # 先停掉所有待删除与待重建实例，再统一启动；避免同一凭据在新旧实例键
            # 之间短暂并存（DingTalk 默认选举翻转会切换运行键）。
            for key in current.keys() - desired.keys():
                await self._stop_runtime(key)
            for key, _spec in starts:
                if key in current:
                    await self._stop_runtime(key)
            start_error = None
            for key, spec in starts:
                try:
                    await self._start_runtime(key, spec)
                except Exception as exc:  # noqa: BLE001
                    # 单个实例启动失败不阻止同族其余实例启动；首个异常仍向调用方上抛。
                    logger.warning(
                        "[App] failed to start %s instance %r: %s", family, key.app_id, exc,
                    )
                    start_error = start_error or exc
            if start_error is not None:
                raise start_error
        finally:
            # 部分启动失败时也要让族级共享资源与 _runtimes 的真实状态一致，
            # 避免 reader、adapter、工具入口继续引用已停止的实例。
            post = self._post_reconcile_hooks.get(family)
            if post is not None:
                post(section)

    def _build_specs(self, family: str, section: Any) -> dict[ChannelKey, ChannelSpec]:
        builder = self._spec_builders.get(family)
        return builder(section) if builder is not None else {}

    def _cleanup_runtime(self, rt: ChannelRuntime) -> None:
        """释放实例独占的族级资源；启动失败、键冲突跳过与正常停止共用同一出口。"""
        cleanup = self._runtime_cleanup_hooks.get(resolve_family(rt.key.channel_id))
        if cleanup is not None:
            cleanup(rt)

    async def _start_runtime(self, key: ChannelKey, spec: ChannelSpec) -> None:
        # 挂载声明先解析：非法声明在写入运行记录和构造通道前直接失败，无资源残留。
        adapter = adapter_for_inbound(spec.mount.inbound_mode)
        rt = self._runtimes.get(key)
        if rt is None:
            rt = ChannelRuntime(key=key, descriptor=describe(key.channel_id), desired=spec.config)
            self._runtimes[key] = rt
        else:
            rt.desired = spec.config
        rt.state = LifecycleState.STARTING
        try:
            channel = await spec.factory()
        except Exception as exc:
            # factory 内可能已注册数字分身 adapter 等族级资源，构造失败也要清理。
            rt.state = LifecycleState.FAILED
            rt.last_error = str(exc)
            self._cleanup_runtime(rt)
            raise
        rt.channel = channel
        if adapter is not None:
            try:
                adapter.register(self._channel_manager, key, channel)
            except Exception as exc:  # noqa: BLE001
                # 注册失败统一回滚：仅注销本实例实际写入的键，避免误删占用同键的其它实例。
                find = getattr(self._channel_manager, "get_by_key", None)
                if callable(find) and find(key) is channel:
                    self._channel_manager.unregister_channel(key)
                await self._stop_channel(channel, None, key.channel_id, unregister=False)
                if self._runtimes.get(key) is rt:
                    self._runtimes.pop(key, None)
                self._cleanup_runtime(rt)
                if isinstance(exc, ValueError):
                    # 该 ChannelKey 已被其它装配路径占用：跳过本实例并释放刚构造的资源，
                    # 不能让整族 reconcile 失败或进入无终止的重试循环。
                    logger.warning("[App] channel instance %r skipped: %s", key.app_id, exc)
                    return
                raise
        rt.effective = spec.config
        task = asyncio.create_task(self._run_channel(rt), name=f"{key.channel_id}-{key.app_id}")
        rt.start_task = task
        channel.start_task = task
        task.add_done_callback(lambda t: self._on_start_done(rt, t))

    async def _run_channel(self, rt: ChannelRuntime) -> None:
        # 启动任务开始执行即标记 RUNNING；部分通道 start() 建立后台任务后立即返回。
        rt.state = LifecycleState.RUNNING
        await rt.channel.start()

    def _on_start_done(self, rt: ChannelRuntime, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            rt.state = LifecycleState.FAILED
            rt.last_error = str(exc)
            hook = self._start_failed_hooks.get(resolve_family(rt.key.channel_id))
            if hook is not None:
                hook(exc)
        elif getattr(rt.channel, "_running", False):
            # start() 正常返回不等于服务退出：小艺等通道建立保活任务后即返回。
            rt.state = LifecycleState.RUNNING
        else:
            # 未进入运行态即返回，多为前置校验失败或可选依赖缺失，不能与正常停止同构。
            rt.state = LifecycleState.FAILED
            rt.last_error = _START_NOT_RUNNING

    async def _stop_runtime(self, key: ChannelKey, *, background_wait: bool | None = None) -> None:
        rt = self._runtimes.pop(key, None)
        if rt is None:
            return
        rt.state = LifecycleState.STOPPING
        if background_wait is None:
            background_wait = resolve_family(key.channel_id) in _BACKGROUND_STOP_FAMILIES
        mount = rt.descriptor.mount if rt.descriptor is not None else DEFAULT_CHANNEL_MOUNT
        await self._stop_channel(
            rt.channel, rt.start_task, key.channel_id,
            background_wait=background_wait,
            unregister=False,
            stop_timeout=mount.stop_timeout_sec,
        )
        if rt.channel is not None:
            # 仅注销仍由该实例占用的精确键：启动任务被取消或冲突跳过时，不得误删同键其它实例。
            find = getattr(self._channel_manager, "get_by_key", None)
            if not callable(find) or find(key) is rt.channel:
                self._channel_manager.unregister_channel(key)
        self._cleanup_runtime(rt)
        rt.state = LifecycleState.STOPPED

    async def _stop_family_runtimes(self, family: str) -> None:
        """停止并移除一族运行记录。"""
        for key in self._family_runtime_keys(family):
            await self._stop_runtime(key)

    # ---- 单实例 IM 族的期望描述与惰性构造 ----

    @staticmethod
    def _specs_telegram(section):
        return _single_instance_specs(
            ChannelType.TELEGRAM.value, "TelegramChannel", section, ["bot_token"], _create_telegram,
        )

    @staticmethod
    def _specs_discord(section):
        return _single_instance_specs(
            ChannelType.DISCORD.value, "DiscordChannel", section, ["bot_token"], _create_discord,
        )

    @staticmethod
    def _specs_slack(section):
        return _single_instance_specs(
            ChannelType.SLACK.value, "SlackChannel", section, ["bot_token", "app_token"], _create_slack,
        )

    @staticmethod
    def _specs_whatsapp(section):
        if not isinstance(section, dict):
            logger.info("[App] channels.whatsapp missing or invalid, WhatsAppChannel disabled")
            return {}
        bridge_ws_url = str(section.get("bridge_ws_url") or "ws://127.0.0.1:19600/ws").strip()
        enabled_raw = section.get("enabled", None)
        enabled = bool(bridge_ws_url) if enabled_raw is None else bool(enabled_raw)
        if not enabled:
            logger.info("[App] channels.whatsapp.enabled = false, WhatsAppChannel disabled")
        elif not bridge_ws_url:
            logger.info("[App] channels.whatsapp missing bridge_ws_url, WhatsAppChannel disabled")
            enabled = False
        return _single_instance_spec(ChannelType.WHATSAPP.value, section, enabled, _create_whatsapp)

    def _specs_wecom(self, section):
        return _single_instance_specs(
            ChannelType.WECOM.value, "WecomChannel", section, ["bot_id", "secret"], self._create_wecom,
        )

    async def _create_wecom(self, section):
        from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
        from agent_gateway.channel_manager.im_platforms.wecom.wecom_connect import (
            WecomChannel,
            WecomConfig,
        )
        config = WecomConfig(
            enabled=True,
            bot_id=str(section.get("bot_id") or "").strip(),
            secret=str(section.get("secret") or "").strip(),
            ws_url=str(section.get("ws_url") or "wss://openws.work.weixin.qq.com").strip(),
            allow_from=section.get("allow_from") or [],
            enable_streaming=bool(section.get("enable_streaming", True)),
            send_thinking_message=bool(section.get("send_thinking_message", True)),
            group_digital_avatar=bool(section.get("group_digital_avatar", False)),
            my_user_id=str(section.get("my_user_id") or "").strip(),
            bot_name=str(section.get("bot_name") or "").strip(),
            enable_memory=bool(section.get("enable_memory", False)),
        )
        # 数字分身：创建 adapter 并注册到 pipeline
        adapter = None
        if config.group_digital_avatar:
            from agent_gateway.channel_manager.im_platforms.wecom.wecom_im_adapter import (
                WecomIMPlatformAdapter,
            )
            adapter = WecomIMPlatformAdapter(my_user_id=config.my_user_id, bot_name=config.bot_name)
            self._im_inbound.register_adapter(ChannelType.WECOM.value, adapter)
            self._im_outbound.register_adapter(ChannelType.WECOM.value, adapter)
        logger.info("[App] WecomChannel registered from config.yaml.channels.wecom")
        return WecomChannel(config, _DummyBus(), im_platform_adapter=adapter)

    @staticmethod
    def _specs_wechat(section):
        return _single_instance_specs(ChannelType.WECHAT.value, "WechatChannel", section, [], _create_wechat)

    # ---- 多实例 feishu / feishu_enterprise / xiaoyi 与 ssh ----

    @staticmethod
    def _specs_feishu(section):
        apps = section.get("apps") or [] if isinstance(section, dict) else []
        if not apps:
            logger.info("[App] channels.feishu.apps empty, FeishuChannel disabled")
        return {
            key: ChannelSpec(key=key, config=app, factory=lambda a=app: _create_feishu(a))
            for key, app in _feishu_entries(section)
        }

    def _post_reconcile_feishu(self, section):
        # 共享 "feishu" 数字分身 adapter 取配置顺序中最后一个启用数字分身的有效实例。
        # 必须注册通道持有的同一 adapter（只有它会收到 set_api_client），且不随本次重启先后改变。
        target = None
        for key, app in _feishu_entries(section):
            if not bool(app.get("group_digital_avatar", False)):
                continue
            rt = self._runtimes.get(key)
            adapter = getattr(rt.channel, "_im_platform_adapter", None) if rt is not None else None
            if adapter is not None:
                target = adapter
        self._im_inbound.unregister_adapter(ChannelType.FEISHU.value)
        self._im_outbound.unregister_adapter(ChannelType.FEISHU.value)
        if target is not None:
            self._im_inbound.register_adapter(ChannelType.FEISHU.value, target)
            self._im_outbound.register_adapter(ChannelType.FEISHU.value, target)

    def _specs_feishu_enterprise(self, section):
        if not isinstance(section, dict):
            logger.info(
                "[App] channels.feishu_enterprise missing or invalid; FeishuEnterpriseChannel disabled"
            )
            return {}
        specs = {}
        for bot_key, bot_conf_raw in section.items():
            if not isinstance(bot_key, str) or not bot_key.strip():
                continue
            bot_conf = bot_conf_raw if isinstance(bot_conf_raw, dict) else None
            if bot_conf is None:
                logger.info("[App] channels.feishu_enterprise.%s invalid config, skipping", bot_key)
                continue
            enabled, reason = _is_channel_enabled(bot_conf, ["app_id", "app_secret"])
            if not enabled:
                logger.info(
                    "[App] channels.feishu_enterprise.%s.%s, FeishuEnterpriseChannel disabled",
                    bot_key, reason,
                )
                continue
            bot_key = bot_key.strip()
            app_id = str(bot_conf.get("app_id") or "").strip()
            key = ChannelKey(f"feishu_enterprise:{app_id}", app_id or _DEFAULT_INSTANCE)
            if _duplicate_spec(specs, key, ChannelType.FEISHU_ENTERPRISE.value):
                continue
            # bot_key 纳入比较配置：仅重命名外层 bot_key 也须重启，避免旧实例按旧键写回已删除子节。
            specs[key] = ChannelSpec(
                key=key, config={**bot_conf, "bot_key": bot_key},
                factory=lambda b=bot_conf, k=bot_key: self._create_feishu_enterprise(b, k),
            )
        return specs

    async def _create_feishu_enterprise(self, bot_conf, bot_key):
        from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
        module = await _prepare_channel_module(
            "agent_gateway.channel_manager.im_platforms.feishu.feishu_connect"
        )
        FeishuChannel, FeishuConfig = module.FeishuChannel, module.FeishuConfig
        app_id = str(bot_conf.get("app_id") or "").strip()
        channel_id = f"feishu_enterprise:{app_id}"
        config = _build_feishu_config(
            FeishuConfig, bot_conf, channel_id=channel_id, bot_key=bot_key,
        )
        adapter = None
        if config.group_digital_avatar:
            from agent_gateway.channel_manager.im_platforms.feishu.feishu_im_adapter import (
                FeishuIMPlatformAdapter,
            )
            adapter = FeishuIMPlatformAdapter(my_open_id=config.my_user_id, bot_name=config.bot_name)
            self._im_inbound.register_adapter(channel_id, adapter)
            self._im_outbound.register_adapter(channel_id, adapter)
        logger.info(
            "[App] registered FeishuChannel(%s) from config.yaml.channels.feishu_enterprise.%s",
            bot_key, channel_id,
        )
        return FeishuChannel(config, _DummyBus(), im_platform_adapter=adapter)

    def _cleanup_runtime_feishu_enterprise(self, rt):
        # adapter 按 ChannelKey.channel_id 注册；用显式键而不是通道私有属性，
        # 这样 factory 构造失败（rt.channel 为 None）时也能注销已注册的 adapter。
        channel_id = rt.key.channel_id
        self._im_inbound.unregister_adapter(channel_id)
        self._im_outbound.unregister_adapter(channel_id)

    def _cleanup_runtime_wecom(self, rt):
        # 数字分身 adapter 随 wecom 实例创建并注册；停用或关闭开关后必须注销，
        # 否则收发管道仍会继续使用上一个实例的 adapter。
        # 测试或裁剪装配下 im 管道可能不具备 adapter 注册能力，此时无需清理。
        for pipeline in (self._im_inbound, self._im_outbound):
            unregister = getattr(pipeline, "unregister_adapter", None)
            if callable(unregister):
                unregister(ChannelType.WECOM.value)

    @staticmethod
    def _specs_xiaoyi(section):
        apps = section.get("apps") or [] if isinstance(section, dict) else []
        if not apps:
            logger.info("[App] channels.xiaoyi.apps empty, XiaoyiChannel disabled")
        return {
            key: ChannelSpec(key=key, config=app, factory=lambda a=app: _create_xiaoyi(a))
            for key, app in _xiaoyi_entries(section)
        }

    def _post_reconcile_xiaoyi(self, section):
        # 手机端工具入口按有效配置顺序恢复既有选择（最后一个有效实例），与本次重启先后无关。
        from agent_gateway.channel_manager.im_platforms.xiaoyi import xiaoyi_connect

        target = None
        for key, _app in _xiaoyi_entries(section):
            rt = self._runtimes.get(key)
            if rt is not None and rt.channel is not None:
                target = rt.channel
        xiaoyi_connect.select_xiaoyi_channel(target)

    def _specs_ssh(self, section):
        if not isinstance(section, dict):
            logger.info("[App] channels.ssh missing or invalid, SshChannel disabled")
            return {}
        enabled, reason = _is_channel_enabled(section, ["listen_port"])
        if not enabled:
            logger.info("[App] channels.ssh.%s, SshChannel disabled", reason)
            return {}
        client_type = self._deployment_profile.agent_client_type
        if not self._deployment_profile.is_router_client:
            logger.warning(
                "[App] channels.ssh.enabled=true but gateway.agent_client.type=%s "
                "(require agentos_router or adx_router); SshChannel will not start",
                client_type,
            )
            return {}
        key = ChannelKey(ChannelType.SSH.value, _DEFAULT_INSTANCE)
        return {key: ChannelSpec(key=key, config=section, factory=lambda: _create_ssh(section))}

    def _post_reconcile_ssh(self, section):
        rt = self._runtimes.get(ChannelKey(ChannelType.SSH.value, _DEFAULT_INSTANCE))
        channel = rt.channel if rt is not None else None
        if channel is not None and getattr(getattr(channel, "config", None), "auth", None) is not None \
                and channel.config.auth.enabled:
            self._set_agentos_ssh_key_issuer(
                channel.key_issuer, ephemeral_key_ttl_sec=channel.config.auth.ephemeral_key_ttl_sec,
            )
        else:
            self._set_agentos_ssh_key_issuer(None)

    def _cleanup_runtime_ssh(self, rt):
        self._set_agentos_ssh_key_issuer(None)

    @staticmethod
    def _on_start_failed_ssh(exc):
        logger.error(
            "[App] SSH channel failed to start: %s. "
            "If SSH is enabled, install optional dependency with "
            "`uv sync --extra ssh` or `pip install \"agent-gateway[ssh]\"`.",
            exc,
        )

    @staticmethod
    def _specs_dingtalk(section):
        from agent_gateway.channel_manager.im_platforms.dingtalk.configuration import dingtalk_channel_settings

        settings_list = dingtalk_channel_settings(
            section, api_base=_DINGTALK_DEFAULT_API_BASE, oapi_base=_DINGTALK_DEFAULT_OAPI_BASE,
        )
        specs = {}
        for settings in settings_list:
            # 默认应用沿用既有 default 路由键，持久应用按 client_id；键在 builder 内显式投影。
            key = ChannelKey(
                ChannelType.DINGTALK.value,
                _DEFAULT_INSTANCE if settings["is_default"] else settings["client_id"],
            )
            if _duplicate_spec(specs, key, ChannelType.DINGTALK.value):
                continue
            specs[key] = ChannelSpec(
                key=key, config=settings,
                factory=lambda s=settings: _create_dingtalk_channel(s),
            )
        return specs

    def _welink_runtime(self):
        from agent_gateway.channel_manager.im_platforms.welink.welink_runtime import WelinkRuntime

        if self._welink_runtime_instance is None:
            self._welink_runtime_instance = WelinkRuntime()
        return self._welink_runtime_instance

    @staticmethod
    def _welink_reader_plan(section):
        """返回 reader 设置与是否存在有效 binding；不构造 Channel。"""
        from agent_gateway.channel_manager.im_platforms.welink.welink_binding import normalize_welink_section
        from agent_gateway.channel_manager.im_platforms.welink.welink_runtime import WelinkReaderSettings

        conf = normalize_welink_section(section if isinstance(section, dict) else None)
        bindings = [binding for binding in conf.get("bindings", []) if binding.get("enabled")]
        if not conf.get("enabled") or not conf.get("cli_authorized") or not bindings:
            return None, False
        return WelinkReaderSettings(
            account=str(conf.get("account") or ""),
            credential_dir=str(conf.get("reader_credential_dir") or ""),
            cli_path=str(conf.get("cli_path") or "welink-cli"),
            env=str(conf.get("env") or "pro"),
            poll_interval_seconds=float(conf.get("poll_interval_seconds") or 4),
        ), True

    def _specs_welink(self, section):
        from agent_gateway.channel_manager.im_platforms.welink.welink_binding import normalize_welink_section

        conf = normalize_welink_section(section if isinstance(section, dict) else None)
        if not conf.get("enabled") or not conf.get("cli_authorized"):
            return {}
        specs = {}
        for binding in conf.get("bindings", []):
            if not binding.get("enabled"):
                continue
            config = {
                "enabled": True,
                "account": str(conf.get("account") or ""),
                "agent_id": binding["persistent_agent_id"],
                "credential_dir": str(binding.get("credential_dir") or ""),
                "reader_credential_dir": str(conf.get("reader_credential_dir") or ""),
                "cli_path": str(conf.get("cli_path") or "welink-cli"),
                "env_name": str(conf.get("env") or "pro"),
                "poll_interval_seconds": float(conf.get("poll_interval_seconds") or 4),
                "assistant_credential_id": binding["assistant_credential_id"],
                "assistant_secret": binding.get("assistant_secret", ""),
                "assistant_account": str(binding.get("assistant_account") or ""),
                "shared_reader": True,
                "legacy_identity_fallback": bool(binding.get("legacy_identity_fallback")),
            }
            key = ChannelKey(ChannelType.WELINK.value, config["assistant_credential_id"])
            if _duplicate_spec(specs, key, ChannelType.WELINK.value):
                continue
            specs[key] = ChannelSpec(
                key=key, config=config, factory=lambda c=config: self._create_welink(c),
            )
        return specs

    async def _create_welink(self, config):
        from agent_gateway.channel_manager.im_platforms.welink.welink_binding import learn_assistant_account
        from agent_gateway.channel_manager.im_platforms.welink.welink_connect import WelinkChannel, WelinkConfig
        from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus

        cfg = WelinkConfig(**config)
        channel = WelinkChannel(cfg, _DummyBus())
        channel.remember_account = (
            lambda account, agent_id=cfg.agent_id, credential_id=cfg.assistant_credential_id:
            learn_assistant_account(agent_id, credential_id, account)
        )
        channel.set_inbound_handler(self._message_handler.handle_persistent_welink_event)
        logger.info("[App] WelinkChannel registered from channels.welink: agent_id=%s", cfg.agent_id)
        return channel

    def _post_reconcile_welink(self, section):
        mapping = {
            key.app_id: rt.channel
            for key, rt in self._runtimes.items()
            if resolve_family(key.channel_id) == ChannelType.WELINK.value and rt.channel is not None
        }
        self._welink_runtime().replace_channels(mapping)

    async def _apply_channel_config(self, conf: dict) -> None:
        _normalize_channel_conf_in_place(conf)

        restart_pending = self._channel_manager.pop_channel_restart_pending()
        changed_channels = self._collect_changed_channels(conf, restart_pending)
        self._last_channels_conf = dict(conf or {})

        if ChannelType.FEISHU.value in changed_channels:
            await self._reconcile(
                ChannelType.FEISHU.value, force=ChannelType.FEISHU.value in restart_pending,
            )

        if ChannelType.FEISHU_ENTERPRISE.value in changed_channels:
            await self._reconcile(
                ChannelType.FEISHU_ENTERPRISE.value,
                force=ChannelType.FEISHU_ENTERPRISE.value in restart_pending,
            )

        if ChannelType.XIAOYI.value in changed_channels:
            await self._reconcile(
                ChannelType.XIAOYI.value, force=ChannelType.XIAOYI.value in restart_pending,
            )

        if ChannelType.WELINK.value in changed_channels:
            await self._apply_welink_channel_config(
                force=ChannelType.WELINK.value in restart_pending,
            )

        if ChannelType.DINGTALK.value in changed_channels:
            await self._reconcile(
                ChannelType.DINGTALK.value, force=ChannelType.DINGTALK.value in restart_pending,
            )

        for family in (
            ChannelType.TELEGRAM.value, ChannelType.DISCORD.value, ChannelType.SLACK.value,
            ChannelType.WHATSAPP.value, ChannelType.WECOM.value, ChannelType.WECHAT.value,
        ):
            if family in changed_channels:
                await self._reconcile(family, force=family in restart_pending)

        if ChannelType.SSH.value in changed_channels:
            await self._reconcile(
                ChannelType.SSH.value, force=ChannelType.SSH.value in restart_pending,
            )

        if ChannelType.WEB_PROXY.value in changed_channels:
            await self._apply_web_proxy_channel_config(conf)

        self._schedule_agent_prewarm_sync(
            "agent-prewarm-sync-after-channel-change",
            delay_seconds=1.0,
        )

    def _collect_changed_channels(self, conf: Any, restart_pending: set[str]) -> list[str]:
        """返回本次需要重建的族；检测顺序与 reconcile 执行顺序不同，两者都是契约。"""
        changed_channels: list[str] = []
        for channel_name in [
            ChannelType.FEISHU.value,
            ChannelType.FEISHU_ENTERPRISE.value,
            ChannelType.XIAOYI.value,
            ChannelType.DINGTALK.value,
            ChannelType.WELINK.value,
            ChannelType.TELEGRAM.value,
            ChannelType.WHATSAPP.value,
            ChannelType.DISCORD.value,
            ChannelType.SLACK.value,
            ChannelType.WECOM.value,
            ChannelType.WECHAT.value,
            ChannelType.SSH.value,
            ChannelType.WEB_PROXY.value,
        ]:
            should_restart = self._should_restart_channel(
                channel_name, self._last_channels_conf, conf
            )
            if not should_restart and channel_name not in restart_pending:
                continue
            if channel_name in restart_pending and not should_restart:
                logger.info(
                    "[App] channels.%s force restart requested; cached runtime state must be dropped",
                    channel_name,
                )
            changed_channels.append(channel_name)
        return changed_channels

    async def _apply_welink_channel_config(self, *, force: bool) -> None:
        """WeLink 特例：族锁内先停旧 reader，再重建 Channel，最后按最新视图恢复 reader。"""
        runtime = self._welink_runtime()
        async with self._family_locks[ChannelType.WELINK.value]:
            section = self._channel_manager.get_conf_section(ChannelType.WELINK.value)
            # reader 计划解析失败时保持现有 reader 不变。
            settings = runtime.reader_settings
            try:
                settings, has_desired = self._welink_reader_plan(section)
                # 设置变化或新期望集为空时，先停旧 reader，再停止/重建 Channel。
                if settings != runtime.reader_settings or not has_desired:
                    await runtime.stop_reader()
                await self._reconcile_locked(ChannelType.WELINK.value, section, force=force)
            except Exception:
                self._channel_manager.mark_channel_restart_pending(ChannelType.WELINK.value)
                raise
            finally:
                # 部分实例启动失败时仍按最新视图恢复 reader，避免入站停摆。
                await runtime.reconcile_reader(settings)

    async def _apply_web_proxy_channel_config(self, conf: Any) -> None:
        """按本次回调的 conf 重建 Web Proxy：先释放旧运行时，再按条件启动新运行时。"""
        from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_connect import WebProxyChannelConfig
        from agent_gateway.common.config import get_config

        web_proxy_conf = conf.get("web_proxy") if isinstance(conf, dict) else None
        await self._release_web_proxy_runtime()
        if not isinstance(web_proxy_conf, dict):
            logger.info("[App] channels.web_proxy missing or invalid, web proxy disabled")
            return
        enabled, reason = _is_channel_enabled(web_proxy_conf, [])
        full_cfg = get_config()
        client_type = self._deployment_profile.agent_client_type
        wp_config = WebProxyChannelConfig.from_dict(web_proxy_conf)
        if not enabled:
            logger.info("[App] channels.web_proxy.%s, web proxy disabled", reason or "enabled=false")
            return
        if client_type != "agentos_router":
            logger.warning(
                "[App] channels.web_proxy.enabled=true but gateway.agent_client.type=%s "
                "(require agentos_router); web proxy will not start",
                client_type,
            )
            return
        web_resolver = getattr(self._agent_server_ext, "resolve_web_endpoint", None)
        if not callable(web_resolver):
            logger.warning(
                "[App] channels.web_proxy.enabled=true but agent_server_ext has no "
                "resolve_web_endpoint; web proxy will not start"
            )
            return
        await self._start_web_proxy_runtime(wp_config, full_cfg, web_resolver)

    async def _release_web_proxy_runtime(self) -> None:
        """先复位 Web Proxy 状态，再拆旧 watcher/manager，避免拆除窗口内继续接流量。"""
        self._web_channel.web_proxy_enabled = False
        self._web_channel.web_proxy_auth_enabled = True
        self._web_channel.web_resolver = None
        self._web_channel.web_runtime_release = None
        self._web_channel.web_proxy_ssl_context = None
        previous_watcher = getattr(self._web_channel, "web_registry_watcher", None)
        if previous_watcher is not None:
            await previous_watcher.stop()
            self._web_channel.web_registry_watcher = None
        # 旧 manager 不置空：最终 close_all 仍由 WebChannel.stop() 负责。
        previous_manager = getattr(self._web_channel, "web_port_manager", None)
        if previous_manager is not None:
            await previous_manager.close_all()

    async def _start_web_proxy_runtime(self, wp_config: Any, full_cfg: Any, web_resolver: Any) -> None:
        """绑定 resolver/release/ssl 后先启 manager，再由 registry watcher 驱动监听。"""
        from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import WebPortManager

        web_release = getattr(self._agent_server_ext, "release_web_endpoint", None)
        token_resolver = getattr(self._agent_server_ext, "acquire_web_endpoint", None)

        self._web_channel.web_proxy_enabled = wp_config.enabled
        self._web_channel.web_proxy_auth_enabled = wp_config.auth_enabled
        self._web_channel.web_proxy_config = wp_config
        self._web_channel.web_resolver = (
            token_resolver if callable(token_resolver)
            else self._build_held_web_resolver(web_resolver)
        )
        self._web_channel.web_runtime_release = web_release if callable(web_release) else None
        upstream_ssl = getattr(self._agent_server_ext, "web_ssl_context", None)
        self._web_channel.web_proxy_ssl_context = (
            upstream_ssl if isinstance(upstream_ssl, ssl.SSLContext) else None
        )
        manager = WebPortManager(self._web_channel, wp_config)
        self._web_channel.web_port_manager = manager
        manager.start()
        # 保持原有失败顺序：watcher/cron 依赖缺失时 manager 已启动，不得前移这两处导入。
        from agent_gateway.runtime.cron.factory import (
            load_cron_store_settings,
        )
        from agent_gateway.extensions.agentos.registry_watcher.service import (
            RegistryWatcherService,
        )

        endpoints = list(load_cron_store_settings(full_cfg).endpoints)
        watcher = RegistryWatcherService(
            etcd_endpoints=endpoints,
            on_desired=manager.reconcile,
        )
        self._web_channel.web_registry_watcher = watcher
        await watcher.start()
        logger.info(
            "[App] 3rd-agent web proxy: listeners driven by registry_watcher "
            "(listen %s, auth=%s, etcd=%s)",
            wp_config.listen_host,
            "on" if wp_config.auth_enabled else "off",
            "on" if watcher.enabled else "off",
        )

    def _build_held_web_resolver(self, resolve: Any) -> Callable[..., Any]:
        """无 acquire_web_endpoint 时回退到 resolve_web_endpoint，并持有 sandbox 租约。"""
        async def _held_web_resolver(
            user_id: str,
            agent_type: str,
            protocol: str,
            *,
            trace_id: str | None = None,
            _resolve=resolve,
        ) -> str | None:
            from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import (
                _resolver_trace_kwargs,
            )
            return await _resolve(
                user_id, agent_type, protocol,
                acquire=True,
                **_resolver_trace_kwargs(_resolve, trace_id or ""),
            )

        return _held_web_resolver

    def _schedule_channel_config_retry(self, 
        channel_name: str,
        failed_conf: dict[str, Any],
        *,
        expected_revision: int,
    ) -> None:
        """Retry one failed optional channel without delaying Web/Cron startup.

        A retry is abandoned when another configuration write occurs.  This is
        important for a user disabling or editing the channel from Settings:
        an old startup snapshot must never resurrect that configuration.
        """
        retry_conf = dict(failed_conf or {})

        async def _retry() -> None:
            nonlocal expected_revision
            delay_seconds = 2.0
            attempt = 0
            while True:
                await asyncio.sleep(delay_seconds)
                if self._channel_manager.get_conf_revision(channel_name) != expected_revision:
                    logger.info(
                        "[App] cancelled automatic channel retry after configuration changed: %s",
                        channel_name,
                    )
                    return
                attempt += 1
                try:
                    await self._channel_manager.set_conf(channel_name, retry_conf)
                except Exception as exc:  # noqa: BLE001 - optional channel isolation
                    logger.warning(
                        "[App] automatic channel retry failed; will retry again: "
                        "channel=%s attempt=%d delay=%.1fs error=%s",
                        channel_name,
                        attempt,
                        delay_seconds,
                        exc,
                    )
                    # ``set_conf`` rolls its visible snapshot back after the
                    # callback error.  Apply an empty config so the callback's
                    # change detector also rolls back before the next retry.
                    try:
                        await self._channel_manager.set_conf(channel_name, {})
                    except Exception:  # noqa: BLE001 - next retry can still recover
                        logger.warning(
                            "[App] failed to reset channel after automatic retry error: %s",
                            channel_name,
                            exc_info=True,
                        )
                    expected_revision = self._channel_manager.get_conf_revision(channel_name)
                    delay_seconds = min(delay_seconds * 2, 60.0)
                    continue
                logger.info(
                    "[App] automatic channel retry succeeded: channel=%s attempt=%d",
                    channel_name,
                    attempt,
                )
                return

        task = asyncio.create_task(
            _retry(), name=f"initial-channel-retry-{channel_name}"
        )
        self._channel_retry_tasks.add(task)
        task.add_done_callback(self._channel_retry_tasks.discard)

    async def _apply_initial_channel_config(self, ) -> None:
        # Optional IM/SSH setup contains synchronous construction work.  Do
        # not merely wait for the WebSocket handshake: wait until the first
        # homepage request has entered MessageHandler, then leave a short
        # window for its batch of project/session RPCs.  Cron is already
        # running; the timeout covers headless/TUI-only deployments.
        try:
            await asyncio.wait_for(self._homepage_request_dispatched.wait(), timeout=5.0)
            self._log_stage("homepage_request_dispatched")
            await asyncio.sleep(0.75)
        except asyncio.TimeoutError:
            logger.info(
                "[App] no Web homepage request within 5s; applying optional channel configuration"
            )
        channel_config_t0 = time.monotonic()
        failed_channels: list[str] = []
        for channel_name, channel_conf in self._initial_channels_conf.items():
            if not isinstance(channel_name, str):
                logger.warning(
                    "[App] skipped invalid initial channel config key: %r",
                    channel_name,
                )
                continue
            try:
                await self._channel_manager.set_conf(channel_name, channel_conf)
            except Exception as exc:  # noqa: BLE001 - optional channel isolation
                failed_channels.append(channel_name)
                logger.exception(
                    "[App] optional channel configuration failed; "
                    "Gateway/Web/Cron will remain available: channel=%s error=%s",
                    channel_name,
                    exc,
                )
                # ``set_conf`` restores ChannelManager's config snapshot on
                # callback failure, while the callback's own change detector
                # has already seen the bad value.  Apply an empty config once
                # to align that detector with the rolled-back state, ensuring
                # a later settings save can retry this channel.
                try:
                    await self._channel_manager.set_conf(channel_name, {})
                except Exception:  # noqa: BLE001 - disabled cleanup is best-effort
                    logger.warning(
                        "[App] failed to reset optional channel after startup error: %s",
                        channel_name,
                        exc_info=True,
                    )
                self._schedule_channel_config_retry(
                    channel_name,
                    channel_conf if isinstance(channel_conf, dict) else {},
                    expected_revision=self._channel_manager.get_conf_revision(channel_name),
                )
        logger.info(
            "[App] initial channel configuration applied in background "
            "(elapsed %.2fs, failed=%s)",
            time.monotonic() - channel_config_t0,
            failed_channels or "none",
        )
        self._log_stage("channel_configuration_applied")
        self._schedule_agent_prewarm_sync(
            "agent-prewarm-sync-after-startup",
            delay_seconds=3.0,
        )

    def schedule_initial_configuration(self) -> asyncio.Task[None]:
        """Schedule once, after both public protocol listeners are ready."""
        if self._channel_config_task is None:
            self._channel_config_task = asyncio.create_task(
                self._apply_initial_channel_config(), name="initial-channel-configuration",
            )
            self._log_stage("channel_configuration_scheduled")
        return self._channel_config_task

    async def stop_configuration(self) -> None:
        """Stop deferred initialization and retries before protocol shutdown."""
        if self._channel_config_task is not None and not self._channel_config_task.done():
            self._channel_config_task.cancel()
            try:
                await self._channel_config_task
            except asyncio.CancelledError:
                pass
        tasks = tuple(self._channel_retry_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._channel_retry_tasks.clear()

    async def stop_a2a(self) -> None:
        """Stop A2A before the original TUI/Web shutdown stages."""
        start_task = self._a2a_start_task
        self._a2a_start_task = None
        if start_task is not None and not start_task.done():
            start_task.cancel()
            try:
                await start_task
            except asyncio.CancelledError:
                pass
        await self._stop_runtime(ChannelKey(ChannelType.A2A.value, _DEFAULT_INSTANCE))

    @staticmethod
    async def _await_channel_task_stopped(task, channel_name: str) -> None:
        """Cancel a channel task and wait for it; a failed start must not break shutdown.

        The task may have ended with an exception long before shutdown (bad
        credentials, unreachable platform). That failure was logged when it
        happened; re-raising it here would skip the remaining channels,
        ``services.stop()`` and a requested restart, and turn a clean stop into
        a crash exit.
        """
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001 - optional channel isolation
            logger.warning(
                "[App] ignored exception while waiting for %s channel task: %s",
                channel_name,
                e,
            )

    async def stop_channels(self) -> None:
        """Stop optional channels after Web, retaining the original order."""
        if self._channels_stopped:
            return
        for family in (
            ChannelType.FEISHU.value, ChannelType.FEISHU_ENTERPRISE.value, ChannelType.XIAOYI.value,
        ):
            await self._stop_family_runtimes(family)
        # 先停 WeLink 共享 reader，再由公共流程停止 Channel 实例。
        if self._welink_runtime_instance is not None:
            await self._welink_runtime_instance.stop()
        for _cid in (ChannelType.FEISHU.value, ChannelType.XIAOYI.value):
            for ch in self._channel_manager.pop_channels_by_id(_cid):
                task = getattr(ch, "start_task", None)
                if task is not None:
                    await self._await_channel_task_stopped(task, _cid)
                await ch.stop()
        # dingtalk/welink 均已由统一生命周期持有，需完整停止。
        # DingTalk 关闭沿用原顺序：先等待启动任务结束，再调用 stop()，避免与 start 收尾竞争。
        for key in self._family_runtime_keys(ChannelType.DINGTALK.value):
            await self._stop_runtime(key, background_wait=False)
        await self._stop_family_runtimes(ChannelType.WELINK.value)
        for family in (
            ChannelType.TELEGRAM.value, ChannelType.DISCORD.value, ChannelType.SLACK.value,
            ChannelType.WHATSAPP.value, ChannelType.WECOM.value, ChannelType.WECHAT.value,
        ):
            await self._stop_family_runtimes(family)
        await self._stop_family_runtimes(ChannelType.SSH.value)

        waiters = tuple(self._background_stop_tasks)
        if waiters:
            await asyncio.gather(*waiters, return_exceptions=True)
        self._background_stop_tasks.clear()
        self._channels_stopped = True
