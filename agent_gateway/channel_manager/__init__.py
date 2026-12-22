# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Channel 模块 - 客户端连接抽象."""

from typing import TYPE_CHECKING, Any

from agent_gateway.channel_manager.base import BaseChannel, ChannelMetadata
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.channel_manager.web.web_connect import WebChannel

if TYPE_CHECKING:
    from agent_gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_connect import (
        XiaoyiChannel, XiaoyiChannelConfig,
    )
    from agent_gateway.channel_manager.im_platforms.telegram.telegram_connect import (
        TelegramChannel, TelegramChannelConfig,
    )
    from agent_gateway.channel_manager.im_platforms.discord.discord_connect import (
        DiscordChannel, DiscordChannelConfig,
    )
    from agent_gateway.channel_manager.im_platforms.slack.slack_connect import (
        SlackChannel, SlackChannelConfig,
    )
    from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import (
        DingTalkChannel, DingTalkConfig,
    )
    from agent_gateway.channel_manager.im_platforms.whatsapp.whatsapp_connect import (
        WhatsAppChannel, WhatsAppChannelConfig,
    )
    from agent_gateway.channel_manager.im_platforms.wecom.wecom_connect import WecomChannel, WecomConfig
    from agent_gateway.channel_manager.im_platforms.wechat.wechat_connect import WechatChannel, WechatConfig
    from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpChannel, AcpChannelConfig

_CHANNEL_EXPORTS = {
    ".im_platforms.xiaoyi.xiaoyi_connect": ("XiaoyiChannel", "XiaoyiChannelConfig"),
    ".im_platforms.telegram.telegram_connect": ("TelegramChannel", "TelegramChannelConfig"),
    ".im_platforms.discord.discord_connect": ("DiscordChannel", "DiscordChannelConfig"),
    ".im_platforms.slack.slack_connect": ("SlackChannel", "SlackChannelConfig"),
    ".im_platforms.dingtalk.dingtalk_connect": ("DingTalkChannel", "DingTalkConfig"),
    ".im_platforms.whatsapp.whatsapp_connect": ("WhatsAppChannel", "WhatsAppChannelConfig"),
    ".im_platforms.wecom.wecom_connect": ("WecomChannel", "WecomConfig"),
    ".im_platforms.wechat.wechat_connect": ("WechatChannel", "WechatConfig"),
    ".protocol.acp.acp_connect": ("AcpChannel", "AcpChannelConfig"),
}
_LAZY_EXPORTS = {
    name: (module_path, names)
    for module_path, names in _CHANNEL_EXPORTS.items()
    for name in names
}

__all__ = [
    "BaseChannel",
    "ChannelManager",
    "ChannelMetadata",
    "WebChannel",
    *_LAZY_EXPORTS,
]


def __getattr__(name: str) -> Any:
    """Resolve optional channel exports on first access.

    Optional channel modules import their platform SDKs (telegram, discord,
    slack_bolt, dingtalk_stream, wecom_aibot_sdk, ...). Importing them while
    initializing this package would load every SDK at process start even when
    none of these channels is enabled, so each export is resolved lazily.
    """
    entry = _LAZY_EXPORTS.get(name)
    if entry is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    module_path, names = entry
    module = import_module(module_path, __name__)
    # Preserve `from ... import Channel, Config`: publish both or fail the import.
    exports = {}
    for key in names:
        try:
            exports[key] = getattr(module, key)
        except AttributeError as exc:
            path = getattr(module, "__file__", None)
            raise ImportError(
                f"cannot import name {key!r} from {module.__name__!r} ({path or 'unknown location'})",
                name=module.__name__,
                path=path,
            ) from exc
    globals().update(exports)
    return exports[name]


def __dir__() -> list[str]:
    """Keep exports that are not resolved yet visible to dir()."""
    return sorted(set(globals()) | set(__all__))
