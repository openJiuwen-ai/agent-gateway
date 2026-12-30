# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebChannel 对非字符串 params.mode / params.agent_id 的前置拒绝（Issue #4876）。

回归背景：mode 传数组/对象时会流入 AgentRef → RoutingKey，在 register_ws 的
dict key hash 处抛 ``TypeError: unhashable type``，异常被逐消息任务静默吞掉，
客户端收不到任何 res/event。修复后在分发前校验并直接回 BAD_REQUEST。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from e2a.agent_models import AgentRef
from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.web_connect import (
    WebChannel,
    WebChannelConfig,
)
from agent_gateway.routing.keys import RoutingKey
from tests.unit_tests.channel._web_channel_stub import RecordingWebSocket, build_web_request


async def _make_registered_channel(
    ws: RecordingWebSocket,
) -> tuple[WebChannel, list[Any]]:
    """构建已走握手注册的 channel（出站队列可用），返回 (channel, seen_messages)."""
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    seen: list[Any] = []
    channel.on_message(lambda msg: seen.append(msg))
    await channel.register_ws(
        ws,
        RoutingKey(
            user_id="local-peer",
            channel_id="web",
            app_id="default",
            agent_ref=AgentRef(mode="agent", id="default"),
            session_id="sess-initial",
        ),
    )
    return channel, seen


async def _wait_for_frames(ws: RecordingWebSocket, count: int = 1) -> None:
    for _ in range(40):
        if len(ws.sent_frames) >= count:
            return
        await asyncio.sleep(0.005)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_mode", [["team"], {"team": True}, 123, True, None])
async def test_non_string_mode_rejected_with_bad_request(bad_mode):
    ws = RecordingWebSocket()
    channel, seen = await _make_registered_channel(ws)
    try:
        await channel._handle_raw_message(
            ws,
            build_web_request(
                req_id="req-4876",
                method="chat.interrupt",
                params={
                    "session_id": "web_1a@c6e71385_1064cd28ee05",
                    "intent": "pause",
                    "project_id": "default",
                    "mode": bad_mode,
                    "team": True,
                },
            ),
            {},
        )
        await _wait_for_frames(ws)

        assert len(ws.sent_frames) == 1
        frame = ws.sent_frames[0]
        assert frame["type"] == "res"
        assert frame["id"] == "req-4876"
        assert frame["ok"] is False
        assert frame["code"] == "BAD_REQUEST"
        assert "params.mode must be a string" in frame["error"]
        # 请求在校验处被拒绝：未进入分发，也不更新 ws 路由注册
        assert seen == []
        assert id(ws) not in channel._ws_sessions
    finally:
        await channel.unregister_ws(ws)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_agent_id", [["default"], {"id": "x"}, 42])
async def test_non_string_agent_id_rejected_with_bad_request(bad_agent_id):
    ws = RecordingWebSocket()
    channel, seen = await _make_registered_channel(ws)
    try:
        await channel._handle_raw_message(
            ws,
            build_web_request(
                req_id="req-agent-id",
                method="chat.send",
                params={"session_id": "sess-a", "content": "hi", "agent_id": bad_agent_id},
            ),
            {},
        )
        await _wait_for_frames(ws)

        assert len(ws.sent_frames) == 1
        frame = ws.sent_frames[0]
        assert frame["type"] == "res"
        assert frame["ok"] is False
        assert frame["code"] == "BAD_REQUEST"
        assert "params.agent_id must be a string" in frame["error"]
        assert seen == []
        assert id(ws) not in channel._ws_sessions
    finally:
        await channel.unregister_ws(ws)


@pytest.mark.asyncio
@pytest.mark.usefixtures("native_web_transport")
async def test_string_mode_still_dispatches_normally():
    ws = RecordingWebSocket()
    channel, seen = await _make_registered_channel(ws)
    try:
        await channel._handle_raw_message(
            ws,
            build_web_request(
                req_id="req-ok",
                method="chat.send",
                params={"session_id": "sess-ok", "content": "hi", "mode": "team"},
            ),
            {},
        )
        await asyncio.sleep(0.02)

        # 消息正常分发；不存在 BAD_REQUEST 拒绝帧（后续可能有无 handler 的
        # "unknown method" res，与本回归无关）
        assert len(seen) == 1
        assert channel._ws_sessions.get(id(ws)) == {"sess-ok"}
        assert all(f.get("code") != "BAD_REQUEST" for f in ws.sent_frames)
    finally:
        await channel.unregister_ws(ws)
