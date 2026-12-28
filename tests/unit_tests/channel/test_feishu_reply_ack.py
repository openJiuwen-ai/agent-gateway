# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Feishu digital avatar replies must not outlive their channel."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import FeishuChannel, FeishuConfig


@pytest.fixture
def channel(monkeypatch):
    ch = FeishuChannel(FeishuConfig(enabled=True, app_id="app"), MagicMock(spec=RobotMessageRouter))
    ch._api_client = MagicMock()
    monkeypatch.setattr(ch, "_generate_group_ack_sync", lambda target, content: "ack")
    return ch


def _reply(*, interaction: bool) -> Message:
    return Message(
        id="reply", type="event", channel_id="feishu", session_id="session", params={}, timestamp=0.0,
        ok=True, enable_streaming=False, group_digital_avatar=True,
        payload={"event_type": "chat.final", "content": "answer"},
        metadata={
            "feishu_chat_id": "oc_group", "reply_scope": "dm", "reply_candidate_feishu_open_id": "ou_person",
            "reply_reason": "mentioned_target_user", "reply_personal_action": True,
            "interaction_question": "question" if interaction else "",
        },
    )


@pytest.mark.parametrize("kind", ["interaction_ack", "group_ack"])
async def test_stop_drains_inflight_reply_ack(channel, monkeypatch, kind):
    entered = asyncio.Event()
    sends = []
    pending = []

    async def send(target, id_type, content, label):
        sends.append((target, label))
        if label != "reply":
            pending.append(asyncio.current_task())
            entered.set()
            await asyncio.Future()

    monkeypatch.setattr(channel, "_send_feishu_message", send)
    try:
        await channel.send(_reply(interaction=kind == "interaction_ack"))
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert sends == [("ou_person", "reply"), ("oc_group", kind)]
        await channel.stop()
        assert pending[0].cancelled()
        await channel.stop()
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


async def test_completed_ack_is_released_and_interaction_takes_priority(channel, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(channel, "_send_feishu_message", send)
    await channel.send(_reply(interaction=True))
    assert len(channel._ack_tasks) == 1
    await asyncio.gather(*channel._ack_tasks)
    assert not channel._ack_tasks
    assert [call.args[3] for call in send.await_args_list] == ["reply", "interaction_ack"]


@pytest.mark.parametrize("cron", [False, True])
async def test_no_ack_for_same_group_delivery_or_cron(channel, monkeypatch, cron):
    reply = _reply(interaction=cron)
    if cron:
        reply.metadata["is_cron_job"] = True
    else:
        reply.metadata.pop("reply_candidate_feishu_open_id")
    send = AsyncMock()
    monkeypatch.setattr(channel, "_send_feishu_message", send)
    await channel.send(reply)
    assert not channel._ack_tasks
    send.assert_awaited_once()
    assert send.await_args.args[0] == ("ou_person" if cron else "oc_group")


@pytest.mark.parametrize("restart", [False, True])
async def test_reply_finishing_after_stop_cannot_schedule_an_ack(channel, monkeypatch, restart):
    ack = AsyncMock()
    monkeypatch.setattr(channel, "_send_interaction_ack", ack)
    started = asyncio.Event()
    monkeypatch.setattr(channel, "_validate_start_conditions", lambda: True)
    monkeypatch.setattr(channel, "_initialize_api_client", MagicMock())
    monkeypatch.setattr(channel, "_start_websocket_in_thread", started.set)
    worker = None

    async def finish_after_stop(*args):
        nonlocal worker
        await channel.stop()
        if restart:
            worker = asyncio.create_task(channel.start())
            await asyncio.wait_for(started.wait(), timeout=2)

    monkeypatch.setattr(channel, "_send_feishu_message", finish_after_stop)
    try:
        await channel.send(_reply(interaction=True))
        ack.assert_not_called()
        if restart:
            monkeypatch.setattr(channel, "_send_feishu_message", AsyncMock())
            await channel.send(_reply(interaction=True))
            ack.assert_called_once()
    finally:
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        await channel.stop()
