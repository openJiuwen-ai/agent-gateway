# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from e2a.message import ReqMethod

from agent_gateway.channel_manager.im_platforms.inbound_pipeline import (
    InboundAdmission,
    build_inbound_message,
)


def test_duplicate_is_recorded_and_empty_key_is_never_recorded():
    admission = InboundAdmission()

    assert admission.reject_duplicate("m-1") is False
    assert admission.reject_duplicate("m-1") is True
    # Platforms without a stable id keep working without being recorded.
    assert admission.reject_duplicate("") is False
    assert admission.reject_duplicate("") is False


def test_build_inbound_message_applies_shared_field_contract():
    msg = build_inbound_message(
        channel_id="feishu",
        message_id="feishu:om_1",
        session_id="oc_chat",
        content="hello",
        provider="feishu",
        chat_id="oc_chat",
    )

    assert msg.type == "req"
    assert msg.channel_id == "feishu"
    assert msg.session_id == "oc_chat"
    assert msg.params == {"content": "hello", "query": "hello"}
    assert msg.ok is True
    assert msg.req_method == ReqMethod.CHAT_SEND
    assert msg.is_stream is False
    assert msg.metadata is None
    assert msg.provider == "feishu"


def test_build_inbound_message_forwards_platform_overrides():
    msg = build_inbound_message(
        channel_id="wecom",
        message_id="wecom_1",
        session_id="chat-1",
        content="hello",
        params={"content": "file", "files": []},
        metadata={"message_id": "m-1"},
        is_stream=True,
        chat_id="chat-1",
        enable_memory=False,
    )

    assert msg.params == {"content": "file", "files": []}
    assert msg.metadata == {"message_id": "m-1"}
    assert msg.is_stream is True
    assert msg.chat_id == "chat-1"
    assert msg.enable_memory is False
