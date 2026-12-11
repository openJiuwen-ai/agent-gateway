# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for DingTalk inbound request IDs.

Every inbound DingTalk message must carry its own request ID. Reusing the
chat id made two messages in the same direct chat share one request_id, and
the AgentServer client rejected the second as a duplicate in-flight request.
The chat id stays the session id so replies still route to the same chat.
"""

from types import SimpleNamespace

from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import (
    DingTalkChannel,
)


def build(channel, content: str, *, message_id: str = ""):
    return DingTalkChannel._build_user_message(
        channel,
        "dm-chat",
        "dm-chat",
        content,
        "dm-chat",
        "1",
        message_id=message_id,
    )


def test_direct_messages_in_one_chat_get_distinct_request_ids():
    channel = SimpleNamespace(name="dingtalk")
    first = build(channel, "first")
    second = build(channel, "follow-up")
    assert first.session_id == second.session_id == "dm-chat"
    assert first.id != second.id


def test_platform_message_id_is_used_as_request_id():
    channel = SimpleNamespace(name="dingtalk")
    msg = build(channel, "text", message_id="msg-123")
    assert msg.id == "msg-123"


def test_missing_platform_id_falls_back_to_unique_ids():
    channel = SimpleNamespace(name="dingtalk")
    ids = {build(channel, str(index)).id for index in range(20)}
    assert len(ids) == 20
