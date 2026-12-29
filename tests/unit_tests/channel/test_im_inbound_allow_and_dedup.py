# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Inbound whitelist and replay dedup for IM platforms."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.whatsapp.whatsapp_connect import (
    WhatsAppChannel,
    WhatsAppChannelConfig,
)
from agent_gateway.channel_manager.im_platforms.wechat.wechat_connect import (
    WechatChannel,
    WechatConfig,
)
from agent_gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_connect import (
    XiaoyiChannel,
    XiaoyiChannelConfig,
)


@pytest.mark.asyncio
async def test_xiaoyi_allow_from_rejects_unlisted_agent() -> None:
    router = MagicMock(spec=RobotMessageRouter)
    channel = XiaoyiChannel(
        XiaoyiChannelConfig(enabled=True, agent_id="bot", allow_from=["allowed-agent"]),
        router,
    )
    channel._ws_connections["primary"] = object()
    channel._safe_ws_send = AsyncMock()

    await channel._handle_raw_message(
        json.dumps({
            "jsonrpc": "2.0",
            "id": "rpc-1",
            "agentId": "blocked-agent",
            "sessionId": "session-1",
            "method": "message/stream",
            "params": {
                "sessionId": "session-1",
                "id": "task-1",
                "message": {"parts": [{"kind": "text", "text": "hi"}]},
            },
        }),
        url_key="primary",
    )

    router.route_user_message.assert_not_called()
    channel._safe_ws_send.assert_awaited_once()
    payload = json.loads(channel._safe_ws_send.await_args.args[1]["msgDetail"])
    assert payload["error"]["code"] == -32001


@pytest.mark.asyncio
async def test_xiaoyi_missing_agent_id_is_rejected_when_allow_from_configured() -> None:
    router = MagicMock(spec=RobotMessageRouter)
    channel = XiaoyiChannel(
        XiaoyiChannelConfig(enabled=True, agent_id="bot", allow_from=["bot"]),
        router,
    )
    channel._ws_connections["primary"] = object()
    channel._safe_ws_send = AsyncMock()

    await channel._handle_raw_message(
        json.dumps({
            "jsonrpc": "2.0",
            "id": "rpc-1",
            "sessionId": "session-1",
            "method": "message/stream",
            "params": {
                "sessionId": "session-1",
                "id": "task-1",
                "message": {"parts": [{"kind": "text", "text": "hi"}]},
            },
        }),
        url_key="primary",
    )

    router.route_user_message.assert_not_called()
    channel._safe_ws_send.assert_awaited_once()
    payload = json.loads(channel._safe_ws_send.await_args.args[1]["msgDetail"])
    assert payload["error"]["code"] == -32001


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["clearContext", "tasks/cancel", "unknownMethod"])
async def test_xiaoyi_allow_from_rejects_session_control_methods(method: str) -> None:
    router = MagicMock(spec=RobotMessageRouter)
    channel = XiaoyiChannel(
        XiaoyiChannelConfig(enabled=True, agent_id="bot", allow_from=["allowed-agent"]),
        router,
    )
    channel._ws_connections["primary"] = object()
    channel._safe_ws_send = AsyncMock()

    await channel._handle_raw_message(
        json.dumps({
            "jsonrpc": "2.0",
            "id": "rpc-1",
            "agentId": "blocked-agent",
            "sessionId": "session-1",
            "method": method,
            "params": {"sessionId": "session-1", "id": "task-1"},
        }),
        url_key="primary",
    )

    channel._safe_ws_send.assert_awaited_once()
    payload = json.loads(channel._safe_ws_send.await_args.args[1]["msgDetail"])
    assert payload["error"]["code"] == -32001


@pytest.mark.asyncio
async def test_whatsapp_unauthorized_frame_still_records_dedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_gateway.common.config.update_channel_in_config",
        lambda *args, **kwargs: None,
    )
    channel = WhatsAppChannel(
        WhatsAppChannelConfig(enabled=True, allow_from=["allowed"]),
        RobotMessageRouter(),
    )
    received = []
    channel.on_message(received.append)
    frame = {
        "type": "inbound",
        "text": "hello",
        "jid": "blocked@example",
        "sender": "blocked@example",
        "message_id": "wa-blocked-1",
    }

    await channel._handle_inbound_message(dict(frame))
    channel.config.allow_from = ["blocked"]
    await channel._handle_inbound_message(dict(frame))

    assert received == []


def test_feishu_allow_from_warns_even_for_open_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.channel_manager.im_platforms.feishu import feishu_connect

    channel = object.__new__(feishu_connect.FeishuChannel)
    channel.config = SimpleNamespace(allow_from=["ou_user"], app_id="cli_x")
    error = MagicMock()
    monkeypatch.setattr(feishu_connect.logger, "error", error)

    channel._warn_unenforced_allow_from()

    error.assert_called_once()


@pytest.mark.asyncio
async def test_whatsapp_replayed_message_id_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agent_gateway.common.config.update_channel_in_config",
        lambda *args, **kwargs: None,
    )
    channel = WhatsAppChannel(
        WhatsAppChannelConfig(enabled=True),
        RobotMessageRouter(),
    )
    received = []
    channel.on_message(received.append)
    frame = {
        "type": "inbound",
        "text": "hello",
        "jid": "user@example",
        "sender": "user@example",
        "message_id": "wa-1",
    }

    await channel._handle_inbound_message(dict(frame))
    await channel._handle_inbound_message(dict(frame))

    assert [message.id for message in received] == ["wa-1"]


@pytest.mark.asyncio
async def test_wechat_replayed_message_id_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agent_gateway.common.config.update_channel_in_config",
        lambda *args, **kwargs: None,
    )
    channel = WechatChannel(WechatConfig(enabled=True), RobotMessageRouter())
    received = []
    channel.on_message(received.append)
    wx_msg = {
        "message_type": 1,
        "from_user_id": "wx-user",
        "message_id": "wx-1",
        "item_list": [{"type": 1, "text_item": {"text": "hello"}}],
    }

    await channel._handle_wechat_message(dict(wx_msg))
    await channel._handle_wechat_message(dict(wx_msg))

    assert [message.id for message in received] == ["wx-1"]


@pytest.mark.asyncio
async def test_xiaoyi_rpc_error_is_not_broadcast_for_unknown_source() -> None:
    router = MagicMock(spec=RobotMessageRouter)
    channel = XiaoyiChannel(
        XiaoyiChannelConfig(enabled=True, agent_id="bot", allow_from=["allowed-agent"]),
        router,
    )
    channel._ws_connections.update(primary=object(), secondary=object())
    channel._safe_ws_send = AsyncMock()

    await channel._handle_raw_message(
        json.dumps({
            "jsonrpc": "2.0",
            "id": "rpc-1",
            "agentId": "blocked-agent",
            "sessionId": "session-1",
            "method": "message/stream",
            "params": {"sessionId": "session-1", "id": "task-1"},
        }),
        url_key="unknown",
    )

    channel._safe_ws_send.assert_not_awaited()


@pytest.mark.asyncio
async def test_wecom_missing_chatid_is_dropped_when_allowlist_configured() -> None:
    from agent_gateway.channel_manager.im_platforms.wecom.wecom_connect import (
        WecomChannel,
        WecomConfig,
    )

    channel = WecomChannel(
        WecomConfig(enabled=True, bot_id="bot", secret="secret", allow_from=["allowed"]),
        RobotMessageRouter(),
    )
    received = []
    channel.on_message(received.append)

    await channel._handle_incoming_message({"body": {"text": {"content": "hi"}, "msgid": "m-1"}})

    assert received == []


@pytest.mark.asyncio
async def test_discord_replayed_message_id_is_ignored() -> None:
    from agent_gateway.channel_manager.im_platforms.discord.discord_connect import (
        DiscordChannel,
        DiscordChannelConfig,
    )

    channel = DiscordChannel(DiscordChannelConfig(enabled=True), RobotMessageRouter())
    channel._running = True
    channel._add_reaction_emoji = AsyncMock(return_value=None)
    received = []
    channel.on_message(received.append)
    message = SimpleNamespace(
        id="discord-1",
        author=SimpleNamespace(id="u1", name="tester", global_name="tester", bot=False),
        guild=None,
        channel=SimpleNamespace(id="c1", name="general"),
        content="hello",
    )

    await channel._handle_discord_message(message)
    await channel._handle_discord_message(message)

    assert [item.id for item in received] == ["discord-1"]


@pytest.mark.asyncio
async def test_dingtalk_replayed_message_id_is_ignored() -> None:
    from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import (
        DingTalkChannel,
        DingTalkConfig,
        DingTalkHandler,
    )

    channel = DingTalkChannel(DingTalkConfig(), RobotMessageRouter())
    handler = DingTalkHandler(channel)
    channel.handle_incoming_message = AsyncMock()
    payload = {
        "msgId": "ding-1",
        "msgtype": "text",
        "text": {"content": "hello"},
        "senderStaffId": "staff-1",
        "senderNick": "tester",
        "conversationId": "cid",
        "conversationType": "1",
        "senderId": "sender-1",
    }

    await handler.process(SimpleNamespace(data=dict(payload)))
    await handler.process(SimpleNamespace(data=dict(payload)))
    await asyncio.gather(*tuple(channel._background_tasks))

    channel.handle_incoming_message.assert_awaited_once()
    assert channel.handle_incoming_message.await_args.args[0].message_id == "ding-1"
    assert not channel._background_tasks
