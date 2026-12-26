# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Sessionless team catalog reads must reuse a user-level WebSocket route."""

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from tests.unit_tests.channel._web_channel_stub import RecordingWebSocket, build_web_request


@pytest.fixture(autouse=True)
def enterprise_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_gateway.channel_manager.web.invoke.is_enterprise", lambda: True)


def _channel(user_id: str) -> tuple[WebChannel, RecordingWebSocket, list]:
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    socket = RecordingWebSocket()
    setattr(socket, "_web_connection_user_id", user_id)
    forwarded = []
    channel.on_message(forwarded.append)
    return channel, socket, forwarded


async def _request(
    channel: WebChannel,
    socket: RecordingWebSocket,
    request_id: str,
    method: str,
    params: dict | None = None,
) -> None:
    await channel._handle_raw_message(
        socket,
        build_web_request(req_id=request_id, method=method, params=params),
        {},
    )


@pytest.mark.asyncio
async def test_team_quota_reads_share_user_route_without_session_param() -> None:
    alice_channel, alice, forwarded = _channel("alice")
    bob_channel, bob, bob_forwarded = _channel("bob")

    await _request(alice_channel, alice, "quota-1", "team.quota.get")
    await _request(alice_channel, alice, "quota-2", "team.quota.get")
    await _request(bob_channel, bob, "quota-3", "team.quota.get")

    assert [message.session_id for message in forwarded] == [
        "shared_user_alice",
        "shared_user_alice",
    ]
    assert [message.session_id for message in bob_forwarded] == ["shared_user_bob"]
    assert all("session_id" not in message.params for message in forwarded + bob_forwarded)
    assert id(alice) not in alice_channel._ws_sessions
    assert id(bob) not in bob_channel._ws_sessions


@pytest.mark.asyncio
async def test_team_quota_read_preserves_explicit_session() -> None:
    channel, socket, forwarded = _channel("alice")

    await _request(
        channel,
        socket,
        "quota-explicit",
        "team.quota.get",
        {"session_id": "sess_existing"},
    )

    assert forwarded[0].session_id == "sess_existing"
    assert forwarded[0].params["session_id"] == "sess_existing"


@pytest.mark.asyncio
async def test_chat_send_keeps_request_scoped_session_behavior() -> None:
    channel, socket, forwarded = _channel("alice")

    await _request(channel, socket, "chat-1", "chat.send", {"query": "hello"})
    await _request(channel, socket, "chat-2", "chat.send", {"query": "hello"})

    assert len(forwarded) == 2
    assert all(message.session_id.startswith("sess_") for message in forwarded)
    assert forwarded[0].session_id != forwarded[1].session_id
