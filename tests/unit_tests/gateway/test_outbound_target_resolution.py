# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""交互式出站目标解析：唯一候选、歧义与显式广播策略."""

from __future__ import annotations

import json
import time

import pytest
from e2a.message import EventType, Message

from agent_gateway.app_gateway import GatewayServer, GatewayServerConfig, RouteConfig
from agent_gateway.routing import outbound_policy
from agent_gateway.routing.outbound_resolution import OutboundOutcome, TargetLevel
from agent_gateway.routing.protocol_runtime import _TuiRequestOrigin


class _Bus:
    @staticmethod
    async def publish_user_messages(msg):
        return None


class _Socket:
    def __init__(self, ws_id: str = "") -> None:
        self._jiuwen_ws_id = ws_id
        self.closed = False
        self.frames: list[dict] = []

    async def send(self, data):
        self.frames.append(json.loads(data))


def _server() -> GatewayServer:
    return GatewayServer(
        GatewayServerConfig(
            enabled=True,
            host="127.0.0.1",
            port=19001,
            routes={
                "/tui": RouteConfig(path="/tui", channel_id="tui"),
                "/acp": RouteConfig(path="/acp", channel_id="acp"),
            },
        ),
        _Bus(),
    )


def _event(session_id: str | None, request_id: str = "req-1") -> Message:
    return Message(
        id=request_id,
        type="event",
        channel_id="tui",
        session_id=session_id,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"content": "hello"},
        event_type=EventType.CHAT_DELTA,
    )


def _cron_event(request_id: str = "cron-push-1") -> Message:
    return Message(
        id=request_id,
        type="event",
        channel_id="tui",
        session_id=None,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"content": "reminder", "cron": {"job_id": "job-1"}},
        event_type=EventType.CHAT_FINAL,
    )


# ── 唯一候选解析 ──────────────────────────────────────


def test_unique_resolution_rejects_multiple_upgrade_candidates():
    server = _server()
    table = {
        ("tui", "scope", "agent:a"): _Socket(),
        ("tui", "scope", "agent:b"): _Socket(),
    }

    ws, resolution = server._lookup_client_resolution(table, "tui", "scope")

    assert ws is None
    assert resolution.outcome is OutboundOutcome.AMBIGUOUS


def test_unique_resolution_dedupes_same_socket_across_agent_refs():
    """同一 socket 切 mode 后可能挂在多个 agent_ref 键下，不应被误判为歧义."""
    server = _server()
    socket = _Socket()
    table = {
        ("tui", "scope", "agent:a"): socket,
        ("tui", "scope", "agent:b"): socket,
    }

    ws, resolution = server._lookup_client_resolution(table, "tui", "scope")

    assert ws is socket
    assert resolution.outcome is OutboundOutcome.DELIVERED


def test_unique_resolution_reports_miss_and_closed_candidate():
    server = _server()
    closed = _Socket()
    closed.closed = True
    table = {("tui", "scope"): closed}

    ws, resolution = server._lookup_client_resolution(table, "tui", "missing")
    assert ws is None and resolution.outcome is OutboundOutcome.NO_TARGET

    ws, resolution = server._lookup_client_resolution(table, "tui", "scope")
    assert ws is closed and resolution.outcome is OutboundOutcome.DISCONNECTED
    assert resolution.level is TargetLevel.REQUEST


# ── send 三级级联与歧义 ────────────────────────────────


@pytest.mark.asyncio
async def test_request_target_wins_over_session_bucket():
    server = _server()
    request_ws, session_ws = _Socket(), _Socket()
    server._request_to_client[("tui", "req-1")] = request_ws
    server._session_to_client[("tui", "sess-1")] = session_ws

    await server.send(_event("sess-1"))

    assert len(request_ws.frames) == 1
    assert session_ws.frames == []


@pytest.mark.asyncio
async def test_ambiguous_request_target_is_dropped_without_session_fallback():
    server = _server()
    first, second, session_ws = _Socket(), _Socket(), _Socket()
    server._request_to_client[("tui", "req-1", "agent:a")] = first
    server._request_to_client[("tui", "req-1", "agent:b")] = second
    server._session_to_client[("tui", "sess-1")] = session_ws

    await server.send(_event("sess-1"))

    assert first.frames == []
    assert second.frames == []
    assert session_ws.frames == []


@pytest.mark.asyncio
async def test_closed_request_target_is_dropped_without_session_fallback():
    """请求级目标已关闭：不降级到会话级，避免回复投给并非发起者的窗口."""
    server = _server()
    closed_ws, session_ws = _Socket(), _Socket()
    closed_ws.closed = True
    server._request_to_client[("tui", "req-1")] = closed_ws
    server._session_to_client[("tui", "sess-1")] = session_ws

    await server.send(_event("sess-1"))

    assert closed_ws.frames == []
    assert session_ws.frames == []


def test_unique_resolution_reports_closed_only_upgrade_candidates():
    """2→3 候选全部已关闭：按「命中但已断开」返回，调用方不得降级到会话级."""
    server = _server()
    closed = _Socket()
    closed.closed = True
    table = {("tui", "scope", "agent:a"): closed}

    ws, resolution = server._lookup_client_resolution(table, "tui", "scope")

    assert ws is closed
    assert resolution.outcome is OutboundOutcome.DISCONNECTED


@pytest.mark.asyncio
async def test_session_target_fallback_when_request_mapping_is_gone():
    server = _server()
    session_ws = _Socket()
    server._session_to_client[("tui", "sess-1")] = session_ws

    await server.send(_event("sess-1"))

    assert len(session_ws.frames) == 1
    assert session_ws.frames[0]["event"] == "chat.delta"


@pytest.mark.asyncio
async def test_tui_request_origin_uses_its_own_request_key_without_upgrade_fallback():
    server = _server()
    socket = _Socket()
    upstream_id = "tui-forward-abc"
    server._tui_request_origins[upstream_id] = _TuiRequestOrigin(
        ws=socket,
        client_id="client-1",
        user_id=None,
        request_key=("tui", upstream_id, "agent:default"),
    )
    # 旧查找会从 3 元组降级命中这个 2 元组键；请求级关联不接受这种兜底。
    server._request_to_client[("tui", upstream_id)] = socket

    await server.send(Message(
        id=upstream_id,
        type="res",
        channel_id="tui",
        session_id="sess-1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={},
    ))

    assert socket.frames == []


# ── 无 session_id：仅显式策略允许广播 ──────────────────


@pytest.mark.asyncio
async def test_session_less_non_cron_event_is_not_broadcast():
    server = _server()
    session_ws = _Socket()
    server._session_to_client[("tui", "sess-a")] = session_ws

    await server.send(_event(None, request_id="evt-1"))

    assert session_ws.frames == []


@pytest.mark.asyncio
async def test_session_less_cron_push_still_broadcasts():
    server = _server()
    first, second = _Socket(), _Socket()
    server._session_to_client[("tui", "sess-a")] = first
    server._session_to_client[("tui", "sess-b")] = second

    await server.send(_cron_event())

    assert len(first.frames) == 1
    assert len(second.frames) == 1
    assert first.frames[0]["payload"]["content"] == "reminder"


def test_explicit_policy_predicates_keep_scope():
    cron_stream = Message(
        id="cron-push-2", type="event", channel_id="web", session_id=None, params={},
        timestamp=time.time(), ok=True,
        payload={"cron": {"job_id": "j"}, "cron_session_stream": True},
        event_type=EventType.CHAT_FINAL,
    )
    assert not outbound_policy.is_cron_push(cron_stream)

    enterprise_feishu = Message(
        id="cron-push-3", type="event", channel_id="feishu_enterprise", session_id=None,
        params={}, timestamp=time.time(), ok=True, payload={"cron": {"job_id": "j"}},
        event_type=EventType.CHAT_FINAL,
    )
    assert not outbound_policy.is_feishu_family_fanout(enterprise_feishu)
