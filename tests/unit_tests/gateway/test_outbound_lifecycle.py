# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""出站连接生命周期：注册、重连接管与断连清理."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.protocol.acp.acp_connect import (
    AcpGatewayBridge,
    AcpGatewayRequestContext,
)
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.routing.keys import AgentRef, RoutingKey


def _routing_key(session_id: str = "sess-1", user_id: str = "u1") -> RoutingKey:
    return RoutingKey(
        user_id=user_id,
        channel_id="web",
        app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"),
        session_id=session_id,
    )


@pytest.mark.asyncio
async def test_web_disconnect_keeps_lineage_for_same_subject():
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    old = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(old, _routing_key())

    await channel.unregister_ws(old)

    detached = channel._detached_origins[old._jiuwen_ws_id]
    assert detached.user_id == "u1"
    assert detached.session_ids == frozenset({"sess-1"})

    replacement = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(replacement, _routing_key())

    assert channel._detached_origins[old._jiuwen_ws_id].successor_ws_id == replacement._jiuwen_ws_id
    await channel.unregister_ws(replacement)
    await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_lineage_claimed_when_successor_registers_before_old_disconnect():
    """新连接先于旧连接完成断连清理注册时，谱系仍要建立起来."""
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    old = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(old, _routing_key())

    successor = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(successor, _routing_key())

    await channel.unregister_ws(old)

    assert channel._detached_origins[old._jiuwen_ws_id].successor_ws_id == successor._jiuwen_ws_id
    await channel.unregister_ws(successor)
    await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_older_window_is_not_claimed_as_successor():
    """早已在的同会话其他窗口不算重连后继，不继承在途输出."""
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    older = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(older, _routing_key())

    dropped = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(dropped, _routing_key())
    await channel.unregister_ws(dropped)

    assert channel._detached_origins[dropped._jiuwen_ws_id].successor_ws_id == ""
    await channel.unregister_ws(older)
    await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_claimed_lineage_is_not_reclaimed_and_expires():
    """已被认领的记录不被第二个连接重复认领；宽限期过期后不再可认领."""
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    old = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(old, _routing_key())
    await channel.unregister_ws(old)

    first = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(first, _routing_key())
    second = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(second, _routing_key())

    assert channel._detached_origins[old._jiuwen_ws_id].successor_ws_id == first._jiuwen_ws_id

    channel._detached_origins[old._jiuwen_ws_id].expires_at = 0.0
    third = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(third, _routing_key())
    assert channel._detached_origins[old._jiuwen_ws_id].successor_ws_id == first._jiuwen_ws_id

    for ws in (first, second, third):
        await channel.unregister_ws(ws)
    await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_expired_unclaimed_lineage_is_not_claimed():
    """未认领的记录超过宽限期后不再可认领；过期只影响认领，不影响已认领谱系。"""
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    old = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(old, _routing_key())
    await channel.unregister_ws(old)
    channel._detached_origins[old._jiuwen_ws_id].expires_at = 0.0

    replacement = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(replacement, _routing_key())

    assert channel._detached_origins[old._jiuwen_ws_id].successor_ws_id == ""
    await channel.unregister_ws(replacement)
    await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_web_reattach_requires_same_subject():
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    old = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u1")
    await channel.register_ws(old, _routing_key())
    await channel.unregister_ws(old)

    other_user = SimpleNamespace(closed=False, send=AsyncMock(), _web_connection_user_id="u2")
    await channel.register_ws(other_user, _routing_key())

    assert channel._detached_origins[old._jiuwen_ws_id].successor_ws_id == ""
    await channel.unregister_ws(other_user)
    await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_http_outbound_unregister_does_not_create_reattach_lineage():
    """HTTP outbound 是请求级的：关闭后不进入 WS 重连谱系，避免无效认领."""
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    outbound = SimpleNamespace(
        closed=False, send=AsyncMock(), session_id="sess-1", _jiuwen_ws_id="http-1",
    )

    channel.register_request_outbound(outbound)
    await channel.unregister_request_outbound(outbound)

    assert channel._detached_origins == {}


@pytest.mark.asyncio
async def test_unregister_flushes_queued_frames_before_releasing_writer():
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    ws = SimpleNamespace(closed=False, send=AsyncMock())
    await channel.register_ws(ws, _routing_key())
    channel._enqueue_send(ws, {"type": "event", "event": "chat.final", "payload": {"content": "1"}})
    channel._enqueue_send(ws, {"type": "event", "event": "chat.delta", "payload": {"content": "2"}})

    await channel.unregister_ws(ws)

    sent = [call.args[0] for call in ws.send.await_args_list]
    assert len(sent) == 2
    assert channel._send_queues == {}
    assert channel._writers == {}
    assert channel._ws_by_id == {}


@pytest.mark.asyncio
async def test_acp_cleanup_releases_request_contexts_and_idle_timers():
    bridge = AcpGatewayBridge(lambda msg: None)
    ws = SimpleNamespace(closed=False)
    task = asyncio.create_task(asyncio.sleep(60))
    context = AcpGatewayRequestContext(
        jsonrpc_id="rpc-1", session_id="sess-1", client_ws=ws,
    )
    context.idle_finalize_task = task
    bridge._request_ctx_by_request_id["req-1"] = context
    bridge._active_prompt_request_by_session["sess-1"] = "req-1"
    bridge._known_sessions_by_ws[id(ws)] = (ws, {"sess-1"})
    bridge._pending_client_rpc_session_by_id["rpc-x"] = ("sess-1", ws, time.time())

    try:
        bridge.cleanup(ws)
        await asyncio.sleep(0)

        assert not bridge._request_ctx_by_request_id
        assert not bridge._active_prompt_request_by_session
        assert not bridge._known_sessions_by_ws
        assert not bridge._pending_client_rpc_session_by_id
        assert task.cancelled() or task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
