# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""请求级出站目标失效后回退会话桶的边界（B_20261221_2120 缺陷 A）。

仅 deferred 后台轮次（swarmflow 审批挂起）的会话允许回退：其帧生命周期长
于发起连接，原请求的 ``metadata.ws_id`` 已死且无重连谱系时，帧落到会话桶
由当前订阅者接收。其余轮次（心跳不可达、普通孤儿事件、非 deferred 轮次）
保持显式丢弃（request-target-gone）——私有输出不广播给同会话其它连接。

回退候选按帧身份过滤（检视意见 1/2）：WS 路由桶与 delivery 登记的存活
HTTP 出站同一套 ``connection_user_id`` 过滤；企业版帧缺 user_id 时身份
契约不完整，返回空集宁丢不串。登记簿生命周期为 TTL 制（终态帧不清理，
TTL 兜底异常中断），mark 入口先清过期再 FIFO 容量淘汰。
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.web.web_connect import (
    _DEFERRED_SESSIONS_KEPT,
    _DEFERRED_SESSION_TTL_SEC,
)
from agent_gateway.routing.keys import RoutingKey
from agent_gateway.routing.outbound_resolution import OutboundOutcome, OutboundResolution, TargetLevel
from e2a.agent_models import AgentRef
from tests.unit_tests.channel._web_channel_factory import make_web_channel


class _FakePeer:
    """可哈希的假 ws：真实连接对象可入 set，SimpleNamespace 不可。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.closed = False
        # connection_user_id 读取的注册期缓存属性（真实连接在握手时写入）
        self._web_connection_user_id = None


class _FakeHttpOutbound:
    """delivery 登记的假 HTTP 出站：user 绑定属性与真实出站同名同源。"""

    is_http_outbound = True

    def __init__(self, outbound_id: str, session_id: str, user_id: str | None = None) -> None:
        self.outbound_id = outbound_id
        self._jiuwen_ws_id = outbound_id
        self.session_id = session_id
        self.closed = False
        self._web_connection_user_id = user_id


def _register_session_peer(channel, ws, session_id: str, user_id: str = "u1") -> None:
    routing_key = RoutingKey(
        user_id=user_id,
        channel_id="web",
        app_id="default",
        agent_ref=AgentRef(mode="agent", id="a1"),
        session_id=session_id,
    )
    if not hasattr(channel._clients_by_key, "add"):
        # release 线：_clients_by_key 还是普通 dict
        bucket = channel._clients_by_key.setdefault(routing_key, [])
        if ws not in bucket:
            bucket.append(ws)
    else:
        # develop 线：_RoutingBuckets
        channel._clients_by_key.add(ws, routing_key)


def _res_message(session_id: str, ws_id: str = "gone") -> SimpleNamespace:
    return SimpleNamespace(
        id="req-1",
        channel_id="web",
        type="res",
        ok=True,
        payload={"event_type": "chat.processing_status"},
        session_id=session_id,
        metadata={"ws_id": ws_id},
        event_type=None,
        agent_ref=None,
        app_id="default",
    )


def _event_message(session_id: str, ws_id: str = "gone") -> SimpleNamespace:
    return SimpleNamespace(
        id="req-round-1",
        channel_id="web",
        type="event",
        payload={"event_type": "chat.delta"},
        session_id=session_id,
        metadata={"ws_id": ws_id},
        event_type=None,
        agent_ref=None,
        app_id="default",
    )


def _patch_projection(monkeypatch: pytest.MonkeyPatch, channel) -> None:
    monkeypatch.setattr(
        channel,
        "_project_web_frames",
        AsyncMock(side_effect=lambda msg, frames: list(frames)),
    )


def _capture_broadcast(monkeypatch: pytest.MonkeyPatch, channel) -> list:
    broadcast: list[tuple[dict, object]] = []
    monkeypatch.setattr(
        channel,
        "_broadcast_to",
        AsyncMock(side_effect=lambda frame, peers: broadcast.extend(
            (frame, peer) for peer in peers
        )),
    )
    return broadcast


def _mark_deferred_session(channel, session_id: str, *, marked_at: float | None = None) -> None:
    """模拟 deferred 帧经过：会话进入后台轮次登记簿（TTL 窗口内）。"""
    channel._deferred_round_sessions[session_id] = (
        time.monotonic() if marked_at is None else marked_at
    )


@pytest.mark.asyncio
async def test_session_event_snapshots_only_open_websockets(monkeypatch):
    channel = make_web_channel()
    live = _FakePeer("live")
    closed = _FakePeer("closed")
    closed.closed = True
    _register_session_peer(channel, live, "session")
    _register_session_peer(channel, live, "session", "second-key")
    _register_session_peer(channel, closed, "session")
    _register_session_peer(channel, _FakePeer("other"), "elsewhere")
    channel.delivery.register(_FakeHttpOutbound("http-1", "session"))
    sent = []

    async def send_event(ws, event, payload):
        sent.append((ws, event, payload))
        _register_session_peer(channel, _FakePeer("late"), "session", "late-key")

    monkeypatch.setattr(channel, "send_event", send_event)
    await channel.send_session_event("session", "trace.updated", {"revision": 1})
    assert sent == [(live, "trace.updated", {"revision": 1})]


@pytest.mark.asyncio
async def test_res_frame_falls_back_to_session_bucket_when_request_target_gone(
    monkeypatch: pytest.MonkeyPatch,
):
    """res 帧：deferred 轮次 + 原 ws 已断、无重连谱系 → 落到会话桶由订阅者接收。"""
    channel = make_web_channel()
    live_peer = _FakePeer("p")
    _register_session_peer(channel, live_peer, "sess-1")
    _mark_deferred_session(channel, "sess-1")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    await channel.send(_res_message("sess-1"))

    assert len(broadcast) == 1
    frame, peer = broadcast[0]
    assert peer is live_peer
    assert frame["id"] == "req-1"


@pytest.mark.asyncio
async def test_res_frame_still_dropped_without_session_subscribers(
    monkeypatch: pytest.MonkeyPatch,
):
    """会话桶无订阅者时保持显式丢弃，不投给无关连接。"""
    channel = make_web_channel()
    stranger = _FakePeer("p")
    _register_session_peer(channel, stranger, "sess-other")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    await channel.send(_res_message("sess-1"))

    assert broadcast == []


@pytest.mark.asyncio
async def test_event_frame_falls_back_to_session_bucket_when_request_target_gone(
    monkeypatch: pytest.MonkeyPatch,
):
    """event 帧：deferred 轮次 + 继承与心跳兜底都失败 → 会话桶兜底投递。"""
    channel = make_web_channel()
    live_peer = _FakePeer("p")
    _register_session_peer(channel, live_peer, "sess-1")
    _mark_deferred_session(channel, "sess-1")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    await channel.send(_event_message("sess-1"))

    assert broadcast
    assert all(peer is live_peer for _, peer in broadcast)


@pytest.mark.asyncio
async def test_event_frame_still_dropped_without_session_subscribers(
    monkeypatch: pytest.MonkeyPatch,
):
    """event 帧无订阅者时保持丢弃（no-request-target 终态）。"""
    channel = make_web_channel()
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    await channel.send(_event_message("sess-1"))

    assert broadcast == []


@pytest.mark.asyncio
async def test_request_level_target_still_wins_when_alive(monkeypatch: pytest.MonkeyPatch):
    """请求级目标存活时优先直投原连接，不受会话桶回退影响。"""
    channel = make_web_channel()
    origin_peer = _FakePeer("p")
    other_peer = _FakePeer("p")
    channel._ws_by_id["ws-origin"] = origin_peer
    _register_session_peer(channel, other_peer, "sess-1")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    await channel.send(_res_message("sess-1", ws_id="ws-origin"))

    assert len(broadcast) == 1
    assert broadcast[0][1] is origin_peer


@pytest.mark.asyncio
async def test_non_deferred_session_res_still_dropped_when_target_gone(
    monkeypatch: pytest.MonkeyPatch,
):
    """非 deferred 轮次的请求级失效：恢复显式丢弃（检视意见 2）。"""
    channel = make_web_channel()
    live_peer = _FakePeer("p")
    _register_session_peer(channel, live_peer, "sess-1")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    await channel.send(_res_message("sess-1"))

    assert broadcast == []


@pytest.mark.asyncio
async def test_deferred_session_heartbeat_unreachable_still_dropped(
    monkeypatch: pytest.MonkeyPatch,
):
    """deferred 会话的心跳事件不可达时仍显式丢弃（检视意见 1）。"""
    channel = make_web_channel()
    live_peer = _FakePeer("p")
    _register_session_peer(channel, live_peer, "sess-1")
    _mark_deferred_session(channel, "sess-1")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)
    msg = _event_message("sess-1")
    msg.metadata = {
        "ws_id": "gone",
        "automation": {"kind": "heartbeat"},
        "user_id": "u1",
    }

    await channel.send(msg)

    assert broadcast == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("make_message", "windows", "level"), [
    (_res_message, 2, TargetLevel.SESSION),
    (_event_message, 1, TargetLevel.CONNECTION),
    (_event_message, 2, None),
])
async def test_deferred_heartbeat_only_restricts_events_to_one_socket(
    monkeypatch, make_message, windows, level,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = make_web_channel()
    _mark_deferred_session(channel, "sess-1")
    sockets = [_FakePeer(str(index)) for index in range(windows)]
    for ws in sockets:
        ws._web_connection_user_id = "u1"
        _register_session_peer(channel, ws, "sess-1")
    http = _FakeHttpOutbound("http", "sess-1", user_id="u1")
    channel.delivery.register(http)
    channel.delivery.register(_FakeHttpOutbound("other", "sess-1", user_id="u2"))
    msg = make_message("sess-1")
    msg.metadata.update(user_id="u1", automation={"kind": "heartbeat"})
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)
    resolutions = []
    monkeypatch.setattr(channel, "_log_outbound_resolution", lambda _, result: resolutions.append(result))

    await channel.send(msg)

    if level is None:
        assert broadcast == []
        assert resolutions == [OutboundResolution(
            OutboundOutcome.DISCONNECTED, TargetLevel.REQUEST, "web", "request-target-gone",
        )]
    else:
        expected = {*sockets, http} if level is TargetLevel.SESSION else set(sockets)
        assert {peer for _, peer in broadcast} == expected
        assert resolutions == [OutboundResolution(OutboundOutcome.DELIVERED, level, "web", "resolved")]


@pytest.mark.asyncio
async def test_fallback_filters_peers_by_frame_user_id(monkeypatch: pytest.MonkeyPatch):
    """回退 peers 按帧 user_id 过滤：其它用户的同会话连接不接收。"""
    channel = make_web_channel()
    owner_peer = _FakePeer("owner")
    stranger_peer = _FakePeer("stranger")
    _mark_deferred_session(channel, "sess-1")
    for peer, user in ((owner_peer, "u1"), (stranger_peer, "u2")):
        peer._web_connection_user_id = user
        _register_session_peer(channel, peer, "sess-1", user_id=user)
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)
    msg = _event_message("sess-1")
    msg.metadata = {"ws_id": "gone", "user_id": "u1"}

    await channel.send(msg)

    assert broadcast
    assert all(peer is owner_peer for _, peer in broadcast)


@pytest.mark.asyncio
async def test_enterprise_frame_without_user_id_dropped_not_fallback(
    monkeypatch: pytest.MonkeyPatch,
):
    """企业版帧缺 user_id：身份契约不完整，宁丢不串，保持显式丢弃。"""
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    channel = make_web_channel()
    live_peer = _FakePeer("p")
    live_peer._web_connection_user_id = "u1"
    _register_session_peer(channel, live_peer, "sess-1")
    _mark_deferred_session(channel, "sess-1")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    await channel.send(_res_message("sess-1"))

    assert broadcast == []


@pytest.mark.asyncio
async def test_enterprise_frame_with_user_id_still_falls_back(
    monkeypatch: pytest.MonkeyPatch,
):
    """企业版帧带 user_id：守卫放行，身份匹配的订阅者照常回退接收。"""
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    channel = make_web_channel()
    owner_peer = _FakePeer("owner")
    owner_peer._web_connection_user_id = "u1"
    stranger_peer = _FakePeer("stranger")
    stranger_peer._web_connection_user_id = "u2"
    _mark_deferred_session(channel, "sess-1")
    _register_session_peer(channel, owner_peer, "sess-1", user_id="u1")
    _register_session_peer(channel, stranger_peer, "sess-1", user_id="u2")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)
    msg = _event_message("sess-1")
    msg.metadata = {"ws_id": "gone", "user_id": "u1"}

    await channel.send(msg)

    assert broadcast
    assert all(peer is owner_peer for _, peer in broadcast)


@pytest.mark.asyncio
async def test_fallback_reaches_http_outbound_registered_for_session(
    monkeypatch: pytest.MonkeyPatch,
):
    """WS 桶无人时，delivery 登记的存活 HTTP 出站也是回退候选。"""
    channel = make_web_channel()
    http_out = _FakeHttpOutbound("http-1", "sess-1")
    channel.delivery.register(http_out)
    _mark_deferred_session(channel, "sess-1")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    await channel.send(_res_message("sess-1"))

    assert len(broadcast) == 1
    assert broadcast[0][1] is http_out


@pytest.mark.asyncio
async def test_fallback_filters_http_outbound_by_frame_user_id(
    monkeypatch: pytest.MonkeyPatch,
):
    """HTTP 出站与 WS 连接同一套身份过滤：其它用户的出站不接收。"""
    channel = make_web_channel()
    owner_out = _FakeHttpOutbound("http-1", "sess-1", user_id="u1")
    stranger_out = _FakeHttpOutbound("http-2", "sess-1", user_id="u2")
    for out in (owner_out, stranger_out):
        channel.delivery.register(out)
    _mark_deferred_session(channel, "sess-1")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)
    msg = _event_message("sess-1")
    msg.metadata = {"ws_id": "gone", "user_id": "u1"}

    await channel.send(msg)

    assert len(broadcast) == 1
    assert broadcast[0][1] is owner_out


@pytest.mark.asyncio
async def test_fallback_skips_closed_http_outbound(monkeypatch: pytest.MonkeyPatch):
    """已关闭的 HTTP 出站不进入回退候选；无可投目标时保持显式丢弃。"""
    channel = make_web_channel()
    dead_out = _FakeHttpOutbound("http-dead", "sess-1")
    dead_out.closed = True
    channel.delivery.register(dead_out)
    _mark_deferred_session(channel, "sess-1")
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    await channel.send(_res_message("sess-1"))

    assert broadcast == []


@pytest.mark.asyncio
@pytest.mark.parametrize("make_message", [_res_message, _event_message])
async def test_expired_deferred_session_falls_back_to_explicit_drop(
    monkeypatch: pytest.MonkeyPatch, make_message,
):
    """登记超过 TTL 的会话不再回退，判定期顺带摘除过期登记。"""
    channel = make_web_channel()
    live_peer = _FakePeer("p")
    _register_session_peer(channel, live_peer, "sess-1")
    _mark_deferred_session(
        channel, "sess-1", marked_at=time.monotonic() - _DEFERRED_SESSION_TTL_SEC - 1,
    )
    broadcast = _capture_broadcast(monkeypatch, channel)
    _patch_projection(monkeypatch, channel)

    msg = make_message("sess-1")
    if msg.type == "event":
        # A heartbeat without a matching socket still prunes the expired registration.
        msg.metadata.update(user_id="u1", automation={"kind": "heartbeat"})
    await channel.send(msg)

    assert broadcast == []
    assert "sess-1" not in channel._deferred_round_sessions


def test_mark_deferred_round_session_sweeps_expired_then_fifo():
    """mark 入口先清过期，再按登记顺序 FIFO 容量淘汰。"""
    channel = make_web_channel()
    now = time.monotonic()
    expired_sid = "sess-expired"
    channel._deferred_round_sessions[expired_sid] = now - _DEFERRED_SESSION_TTL_SEC - 1
    oldest = "sess-oldest"
    channel._deferred_round_sessions[oldest] = now
    for index in range(_DEFERRED_SESSIONS_KEPT - 1):
        channel._deferred_round_sessions[f"sess-fill-{index}"] = now
    # 当前：1 过期 + _DEFERRED_SESSIONS_KEPT 条新鲜 = 容量 + 1

    channel._mark_deferred_round_session("sess-new")

    registry = channel._deferred_round_sessions
    assert expired_sid not in registry
    assert "sess-new" in registry
    assert len(registry) == _DEFERRED_SESSIONS_KEPT
    # FIFO 淘汰的是登记最早的存活项（先过期清出的容量让位给新登记）。
    assert registry[next(iter(registry))] == now
    assert list(registry)[-1] == "sess-new"


def test_deferred_round_active_checks_ttl_window():
    """TTL 窗口内的会话判定为活跃；过期的判定为失活并顺带摘除。"""
    channel = make_web_channel()
    _mark_deferred_session(channel, "sess-live")
    assert channel._deferred_round_active("sess-live") is True

    _mark_deferred_session(
        channel, "sess-old", marked_at=time.monotonic() - _DEFERRED_SESSION_TTL_SEC - 1,
    )
    assert channel._deferred_round_active("sess-old") is False
    assert "sess-old" not in channel._deferred_round_sessions
    assert channel._deferred_round_active("") is False
    assert channel._deferred_round_active(None) is False
