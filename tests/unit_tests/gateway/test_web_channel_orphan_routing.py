# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""断开重连后，原连接的在途输出只沿同一主体的重连谱系续投。

发起连接仍在时只投给该物理连接；A4P 改绑优先于重连谱系。
原连接已断开且没有改绑或谱系时，普通事件丢弃，心跳可定向回退到唯一合格连接。
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from e2a.message import EventType, Message
from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web import web_connect
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.routing.keys import AgentRef, RoutingKey


class _FakeWs:
    def __init__(self, ws_id: str, closed: bool = False) -> None:
        self._jiuwen_ws_id = ws_id
        self.closed = closed


def _make_channel() -> WebChannel:
    channel = object.__new__(WebChannel)
    from agent_gateway.channel_manager.web.web_delivery_registry import WebDeliveryRegistry

    channel.delivery = WebDeliveryRegistry()
    channel._expert_processing_requests = {}
    channel._session_busy = {}
    channel._clients_by_key = {}
    channel._ws_by_id = {}
    channel._send_queues = {}
    channel._a4p_rebound_ws = {}
    channel._detached_origins = {}
    channel._deferred_round_sessions = {}
    return channel


def _bind_lineage(
    channel: WebChannel,
    old_ws_id: str,
    successor: "_FakeWs",
    session_id: str,
    user_id: str | None = None,
) -> None:
    """Record the old socket's drop and let the new socket inherit its output."""
    old_ws = _FakeWs(old_ws_id)
    old_ws._web_connection_user_id = user_id
    old_ws._web_registration_order = 1
    successor._web_connection_user_id = user_id
    successor._web_registration_order = 2
    channel._ws_by_id[successor._jiuwen_ws_id] = successor
    channel._remember_detached_origin(old_ws, {session_id})
    channel._claim_detached_origin(successor, session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("event_name", ["cron.run.updated", "chat.delta"])
async def test_web_cron_events_preserve_owner_and_app_isolation(event_name):
    channel = _make_channel()
    owner = _FakeWs("owner")
    other_user = _FakeWs("other-user")
    other_app = _FakeWs("other-app")
    other_group = _FakeWs("other-group")
    other_bot = _FakeWs("other-bot")
    channel.connection_user_id = lambda ws: "other" if ws is other_user else "owner"
    for client, user_id, app_id in (
        (owner, "owner", "default"), (other_user, "other", "default"), (other_app, "owner", "another-app"),
        (other_group, "owner", "default"), (other_bot, "owner", "default"),
    ):
        client._web_routing = {
            "group_id": "other" if client is other_group else "group",
            "bot_id": "other" if client is other_bot else "bot",
        }
        channel._clients_by_key.setdefault(RoutingKey(
            user_id=user_id, channel_id="web", app_id=app_id,
            agent_ref=AgentRef(mode="agent", id="default"), session_id="same-known-session",
        ), []).append(client)
    sent = []
    channel._enqueue_send = lambda ws, frame: sent.append((ws, frame))
    broadcasts = await _capture_broadcast(channel)
    payload = {
        "event_type": event_name, "user_id": "owner", "job_id": "job",
        "run_id": "run", "revision": 1, "notify": False,
    }
    if event_name == "chat.delta":
        payload.update({"content": "private output", "cron_session_stream": True})
    await channel.send(Message(
        id="event", type="event", channel_id="web", app_id="default",
        session_id=None if event_name == "cron.run.updated" else "same-known-session",
        params={}, timestamp=1.0, ok=True, payload=payload, event_type=None,
        metadata={"user_id": "owner", "cron_session_stream": True, "routing": {"group_id": "group", "bot_id": "bot"}},
    ))
    if event_name == "cron.run.updated":
        assert [ws for ws, _ in sent] == [owner]
        assert sent[0][1]["event"] == event_name
        assert sent[0][1]["payload"]["run_id"] == "run"
    else:
        assert broadcasts[0][1] == {owner}
        assert broadcasts[0][0]["payload"]["content"] == "private output"
        # The public cron stream keeps its marker on the reduced payload so the
        # frontend does not mistake it for a legacy cron result broadcast.
        assert broadcasts[0][0]["payload"]["cron_session_stream"] is True


def _chat_final_msg(ws_id: str | None, session_id: str = "sess-1") -> Message:
    metadata = {"ws_id": ws_id} if ws_id else {}
    return Message(
        id="req-old",
        type="event",
        channel_id="web",
        session_id=session_id,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"event_type": "chat.final", "content": "旧请求的回复"},
        event_type=EventType.CHAT_FINAL,
        metadata=metadata,
    )


async def _capture_broadcast(channel: WebChannel):
    calls: list[tuple[dict, set]] = []

    async def _fake_broadcast(frame, clients):
        calls.append((frame, set(clients)))

    channel._broadcast_to = _fake_broadcast  # type: ignore[method-assign]
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("registration", ["before_disconnect", "after_disconnect", "ambiguous"])
async def test_same_tick_reconnect_delivers_only_to_unique_new_socket(monkeypatch, registration) -> None:
    """同一时钟刻度内重连，旧窗口重复绑定不能抢走回复，多后继时不猜测。"""
    monkeypatch.setattr(web_connect, "time", SimpleNamespace(monotonic=lambda: 100.0))
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    calls = await _capture_broadcast(channel)
    key = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    older, origin, successor, extra = (_FakeWs(name) for name in ("older", "origin", "successor", "extra"))
    for peer in (older, origin, successor, extra):
        peer._web_connection_user_id = "u1"
    try:
        await channel.register_ws(older, None)
        await channel.register_ws(origin, key)
        if registration == "after_disconnect":
            await channel.unregister_ws(origin)
        await channel.register_ws(older, key)
        await channel.register_ws(successor, key)
        if registration == "ambiguous":
            await channel.register_ws(extra, key)
        if registration != "after_disconnect":
            await channel.unregister_ws(origin)

        await channel.send(_chat_final_msg(origin._jiuwen_ws_id))

        expected = [] if registration == "ambiguous" else [{successor}]
        assert [clients for _, clients in calls] == expected
    finally:
        await channel._shutdown_all_writers()


def _register_test_peer(
    channel: WebChannel,
    peer: _FakeWs,
    *,
    app_id: str = "app",
    session_id: str = "sess-1",
    agent_id: str = "default",
    user_id: str | None = None,
    routing: dict[str, str] | None = None,
) -> None:
    peer._web_connection_user_id = user_id
    peer._web_routing = routing or {}
    key = RoutingKey(
        user_id=user_id or "anonymous", channel_id="web", app_id=app_id,
        agent_ref=AgentRef(mode="agent", id=agent_id), session_id=session_id,
    )
    channel._clients_by_key.setdefault(key, []).append(peer)
    channel._ws_by_id[peer._jiuwen_ws_id] = peer


def _heartbeat_msg(
    event_type: EventType = EventType.CHAT_PROCESSING_STATUS,
    *,
    app_id: str | None = "app",
    user_id: str | None = None,
    routing: dict[str, str] | None = None,
    payload: dict | None = None,
    heartbeat: bool = True,
) -> Message:
    metadata = {"ws_id": "original", "user_id": user_id, "routing": routing or {}}
    if heartbeat:
        metadata["automation"] = {"kind": "heartbeat", "job_id": "job", "run_id": "heartbeat-run"}
    if payload is None:
        payload = {"is_processing": False}
    return Message(
        id="heartbeat-run", type="event", channel_id="web", session_id="sess-1",
        app_id=app_id, params={}, timestamp=time.time(), ok=True,
        event_type=event_type,
        payload={"event_type": event_type.value, **payload},
        metadata=metadata,
    )


@pytest.mark.parametrize(
    ("edition", "user_id", "routing"),
    [
        pytest.param("personal", None, {}, id="anonymous"),
        pytest.param("enterprise", "owner", {"group_id": "group", "bot_id": "bot"}, id="tenant"),
    ],
)
async def test_orphan_heartbeat_routes_to_one_matching_websocket(monkeypatch, edition, user_id, routing) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    channel = _make_channel()
    recipient = _FakeWs("replacement")
    _register_test_peer(channel, recipient, user_id=user_id, routing=routing)
    _register_test_peer(channel, _FakeWs("other-user"), user_id="another-owner", routing=routing)

    for name, scope in [
        ("other-app", {"app_id": "other-app"}),
        ("other-session", {"session_id": "sess-2"}),
    ]:
        _register_test_peer(channel, _FakeWs(name), user_id=user_id, routing=routing, **scope)
    _register_test_peer(channel, _FakeWs("other-group"), user_id=user_id,
                        routing={**routing, "group_id": "other-group"})
    _register_test_peer(channel, _FakeWs("other-bot"), user_id=user_id,
                        routing={**routing, "bot_id": "other-bot"})
    _register_test_peer(channel, _FakeWs("closed", closed=True), user_id=user_id, routing=routing)
    http_outbound = _FakeWs("http")
    http_outbound.is_http_outbound = True
    _register_test_peer(channel, http_outbound, user_id=user_id, routing=routing)

    calls = await _capture_broadcast(channel)
    await channel.send(_heartbeat_msg(user_id=user_id, routing=routing))

    [(frame, peers)] = calls
    assert peers == {recipient}
    assert frame["payload"]["metadata"]["automation"]["kind"] == "heartbeat"


async def test_heartbeat_deduplicates_route_keys_and_accepts_app_metadata(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    recipient = _FakeWs("replacement")
    _register_test_peer(channel, recipient)
    _register_test_peer(channel, recipient, agent_id="another-agent")
    msg = _heartbeat_msg(app_id=None)
    msg.metadata["app_id"] = "app"
    calls = await _capture_broadcast(channel)

    await channel.send(msg)

    [(_, peers)] = calls
    assert peers == {recipient}


@pytest.mark.parametrize(
    ("app_id", "candidate_count"),
    [
        pytest.param(None, 1, id="missing-app"),
        pytest.param("app", 0, id="no-candidate"),
        pytest.param("app", 2, id="ambiguous"),
    ],
)
async def test_orphan_heartbeat_drops_when_target_cannot_be_resolved(monkeypatch, app_id, candidate_count) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    for index in range(candidate_count):
        _register_test_peer(channel, _FakeWs(f"window-{index}"))
    calls = await _capture_broadcast(channel)

    await channel.send(_heartbeat_msg(app_id=app_id))

    assert calls == []


async def test_orphan_heartbeat_requires_complete_enterprise_identity(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    channel = _make_channel()
    routing = {"group_id": "group"}
    _register_test_peer(channel, _FakeWs("replacement"), user_id="owner", routing=routing)
    calls = await _capture_broadcast(channel)

    await channel.send(_heartbeat_msg(user_id="owner", routing=routing))

    assert calls == []


async def test_live_heartbeat_keeps_its_original_target(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    original = _FakeWs("original")
    _register_test_peer(channel, original)
    _register_test_peer(channel, _FakeWs("another-window"))
    calls = await _capture_broadcast(channel)

    await channel.send(_heartbeat_msg())

    [(_, peers)] = calls
    assert peers == {original}


async def test_orphan_ordinary_chat_cannot_use_heartbeat_fallback(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    _register_test_peer(channel, _FakeWs("replacement"))
    msg = _chat_final_msg("original")
    msg.app_id = "app"
    calls = await _capture_broadcast(channel)

    await channel.send(msg)

    assert calls == []


async def test_orphan_processing_status_requires_heartbeat_marker(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    _register_test_peer(channel, _FakeWs("replacement"))
    calls = await _capture_broadcast(channel)

    await channel.send(_heartbeat_msg(heartbeat=False))

    assert calls == []


async def test_default_user_id_does_not_match_anonymous_websocket(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    _register_test_peer(channel, _FakeWs("anonymous"))
    recipient = _FakeWs("default-user")
    _register_test_peer(channel, recipient, user_id="default")
    calls = await _capture_broadcast(channel)

    await channel.send(_heartbeat_msg(user_id="default"))

    [(_, peers)] = calls
    assert peers == {recipient}


async def test_heartbeat_payload_user_id_does_not_authorize_fallback(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    _register_test_peer(channel, _FakeWs("claimed-user"), user_id="owner")
    calls = await _capture_broadcast(channel)

    await channel.send(_heartbeat_msg(payload={"is_processing": False, "user_id": "owner"}))

    assert calls == []


async def test_orphan_heartbeat_prefers_a4p_rebound_over_unique_candidate(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    _register_test_peer(channel, _FakeWs("replacement"))
    rebound = _FakeWs("authorizing-window")
    channel._ws_by_id[rebound._jiuwen_ws_id] = rebound
    channel.record_a4p_rebound("sess-1", rebound._jiuwen_ws_id)
    calls = await _capture_broadcast(channel)

    await channel.send(_heartbeat_msg())

    [(_, peers)] = calls
    assert peers == {rebound}


async def test_orphan_heartbeat_prefers_reconnect_lineage_over_unique_candidate(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    _register_test_peer(channel, _FakeWs("replacement"))
    successor = _FakeWs("reconnected-window")
    # The existing lineage can route to this socket, but heartbeat fallback cannot.
    _register_test_peer(channel, successor, app_id="other-app")
    _bind_lineage(channel, "original", successor, "sess-1")
    calls = await _capture_broadcast(channel)

    await channel.send(_heartbeat_msg())

    [(_, peers)] = calls
    assert peers == {successor}


@pytest.mark.parametrize("event_type", [EventType.CHAT_DELTA, EventType.CHAT_FINAL])
async def test_orphan_heartbeat_routes_content_to_unique_candidate(monkeypatch, event_type) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    channel = _make_channel()
    recipient = _FakeWs("replacement")
    _register_test_peer(channel, recipient)
    calls = await _capture_broadcast(channel)

    await channel.send(_heartbeat_msg(event_type, payload={"content": "heartbeat output"}))

    [(frame, peers)] = calls
    assert peers == {recipient}
    assert frame["event"] == event_type.value
    assert frame["payload"]["content"] == "heartbeat output"
    assert frame["payload"]["metadata"]["automation"]["run_id"] == "heartbeat-run"


async def test_orphan_stream_event_delivered_to_new_ws() -> None:
    """旧连接已断开：迟到 chat.final 投给同一主体的重连后继连接。"""
    channel = _make_channel()
    new_ws = _FakeWs("ws-new")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [new_ws]
    _bind_lineage(channel, "ws-old", new_ws, "sess-1", user_id="u1")
    # 旧 ws（ws-old）已 unregister：不在 _ws_by_id（也不在桶里）。
    calls = await _capture_broadcast(channel)

    await channel.send(_chat_final_msg(ws_id="ws-old"))

    assert len(calls) == 1
    frame, clients = calls[0]
    assert clients == {new_ws}
    assert frame["event"] == "chat.final"
    assert frame["payload"]["content"] == "旧请求的回复"


async def test_orphan_event_without_lineage_is_dropped() -> None:
    """发起连接已断开且没有同主体重连谱系：不得投给同会话的其他窗口。"""
    channel = _make_channel()
    other_window = _FakeWs("ws-other")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [other_window]
    calls = await _capture_broadcast(channel)

    await channel.send(_chat_final_msg(ws_id="ws-old"))

    assert calls == []


async def test_orphan_res_delivered_to_new_ws() -> None:
    """发起连接断开后，res 只沿同一主体的重连谱系续投。"""
    channel = _make_channel()
    new_ws = _FakeWs("ws-new")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [new_ws]
    _bind_lineage(channel, "ws-old", new_ws, "sess-1", user_id="u1")
    calls = await _capture_broadcast(channel)

    msg = Message(
        id="req-old",
        type="res",
        channel_id="web",
        session_id="sess-1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"data": 1},
        metadata={"ws_id": "ws-old"},
    )
    await channel.send(msg)

    assert len(calls) == 1
    frame, clients = calls[0]
    assert clients == {new_ws}
    assert frame["type"] == "res"
    assert frame["payload"] == {"data": 1}


@pytest.mark.parametrize("event_type", [EventType.CHAT_FINAL, EventType.CHAT_ERROR])
async def test_orphan_terminal_delivered_to_lineage_successor_only(event_type: EventType) -> None:
    """原连接已断开的终态只投给同主体、同会话的重连后继，不投给其他窗口或其他会话。"""
    channel = _make_channel()
    expected = _FakeWs("ws-new")
    other_user = _FakeWs("ws-other-user")
    closed = _FakeWs("ws-closed", closed=True)
    other_app = _FakeWs("ws-other-app")
    other_session = _FakeWs("ws-other-session")
    for app, session, sockets in [
        ("default", "sess-1", [expected, other_user, closed]),
        ("other", "sess-1", [other_app]),
        ("default", "sess-2", [other_session]),
    ]:
        route = RoutingKey(
            user_id="u1", channel_id="web", app_id=app,
            agent_ref=AgentRef(mode="agent", id="default"), session_id=session,
        )
        channel._clients_by_key[route] = sockets
    other_user._web_connection_user_id = "u2"
    other_app._web_connection_user_id = "u1"
    _bind_lineage(channel, "ws-old", expected, "sess-1", user_id="u1")
    calls = await _capture_broadcast(channel)
    msg = _chat_final_msg("ws-old")
    msg.event_type = event_type

    await channel.send(msg)

    assert len(calls) == 1
    frame, clients = calls[0]
    assert frame["event"] == event_type.value
    assert clients == {expected}


async def test_orphan_delta_delivered_to_new_ws() -> None:
    """思考/正文增量在原连接断开后继续投给新连接，而不是按 token 触发历史重拉。"""
    channel = _make_channel()
    socket = _FakeWs("ws-new")
    route = RoutingKey(
        user_id="local", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[route] = [socket]
    _bind_lineage(channel, "ws-old", socket, "sess-1", user_id="local")
    calls = await _capture_broadcast(channel)
    msg = _chat_final_msg("ws-old")
    msg.event_type = EventType.CHAT_DELTA
    msg.metadata["user_id"] = None
    msg.app_id = "default"

    await channel.send(msg)

    assert len(calls) == 1
    frame, clients = calls[0]
    assert clients == {socket}
    assert frame["event"] == "chat.delta"
    assert "runtime.history_required" not in str(frame)


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", [EventType.CHAT_DELTA, EventType.CHAT_FINAL])
async def test_claimed_lineage_keeps_delivering_after_grace_window(event_type) -> None:
    """已认领谱系不随认领宽限期过期：后继在线时继续收到原请求的在途输出。"""
    channel = _make_channel()
    successor = _FakeWs("ws-new")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [successor]
    _bind_lineage(channel, "ws-old", successor, "sess-1", user_id="u1")
    channel._detached_origins["ws-old"].expires_at = 0.0
    calls = await _capture_broadcast(channel)
    msg = _chat_final_msg(ws_id="ws-old")
    msg.event_type = event_type

    await channel.send(msg)

    assert len(calls) == 1
    frame, clients = calls[0]
    assert clients == {successor}
    assert frame["event"] == event_type.value


@pytest.mark.asyncio
async def test_claimed_lineage_res_delivers_after_grace_window() -> None:
    channel = _make_channel()
    successor = _FakeWs("ws-new")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [successor]
    _bind_lineage(channel, "ws-old", successor, "sess-1", user_id="u1")
    channel._detached_origins["ws-old"].expires_at = 0.0
    calls = await _capture_broadcast(channel)

    await channel.send(Message(
        id="req-old",
        type="res",
        channel_id="web",
        session_id="sess-1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"data": 1},
        metadata={"ws_id": "ws-old"},
    ))

    assert len(calls) == 1
    _, clients = calls[0]
    assert clients == {successor}


@pytest.mark.asyncio
async def test_pruning_expired_origins_keeps_claimed_lineage() -> None:
    channel = _make_channel()
    successor = _FakeWs("ws-new")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [successor]
    _bind_lineage(channel, "ws-old", successor, "sess-1", user_id="u1")
    channel._detached_origins["ws-old"].expires_at = 0.0

    other = _FakeWs("ws-other")
    other._web_connection_user_id = "u2"
    other._web_registration_order = 3
    channel._remember_detached_origin(other, {"sess-2"})

    assert "ws-old" in channel._detached_origins
    calls = await _capture_broadcast(channel)
    await channel.send(_chat_final_msg(ws_id="ws-old"))
    assert len(calls) == 1
    _, clients = calls[0]
    assert clients == {successor}


@pytest.mark.asyncio
async def test_claimed_lineage_chain_delivers_to_final_successor_after_expiry() -> None:
    channel = _make_channel()
    first = _FakeWs("ws-1")
    second = _FakeWs("ws-2")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [second]
    _bind_lineage(channel, "ws-old", first, "sess-1", user_id="u1")
    channel._detached_origins["ws-old"].expires_at = 0.0
    channel._ws_by_id.pop("ws-1", None)
    channel._ws_by_id["ws-2"] = second
    second._web_connection_user_id = "u1"
    second._web_registration_order = 3

    channel._remember_detached_origin(first, {"sess-1"})
    channel._claim_detached_origin(second, "sess-1")
    assert channel._detached_origins["ws-1"].successor_ws_id == "ws-2"
    channel._detached_origins["ws-1"].expires_at = 0.0

    calls = await _capture_broadcast(channel)
    await channel.send(_chat_final_msg(ws_id="ws-old"))
    assert len(calls) == 1
    _, clients = calls[0]
    assert clients == {second}


@pytest.mark.asyncio
async def test_detached_origin_capacity_drops_unresolvable_before_live_lineage(monkeypatch) -> None:
    from agent_gateway.channel_manager.web import web_connect as web_connect_mod

    monkeypatch.setattr(web_connect_mod, "_WEB_DETACHED_ORIGINS_KEPT", 2)
    channel = _make_channel()
    successor = _FakeWs("ws-new")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [successor]
    _bind_lineage(channel, "ws-old", successor, "sess-1", user_id="u1")
    channel._detached_origins["ws-old"].expires_at = 0.0

    dead = _FakeWs("ws-dead")
    dead._web_connection_user_id = "u2"
    dead._web_registration_order = 1
    channel._remember_detached_origin(dead, {"sess-2"})
    channel._detached_origins["ws-dead"].successor_ws_id = "gone"

    newcomer = _FakeWs("ws-3")
    newcomer._web_connection_user_id = "u1"
    newcomer._web_registration_order = 3
    channel._remember_detached_origin(newcomer, {"sess-1"})

    assert "ws-old" in channel._detached_origins
    assert "ws-3" in channel._detached_origins
    assert "ws-dead" not in channel._detached_origins
    calls = await _capture_broadcast(channel)
    await channel.send(_chat_final_msg(ws_id="ws-old"))
    assert len(calls) == 1
    _, clients = calls[0]
    assert clients == {successor}


@pytest.mark.asyncio
async def test_detached_origin_capacity_keeps_newer_record(monkeypatch) -> None:
    from agent_gateway.channel_manager.web import web_connect as web_connect_mod

    monkeypatch.setattr(web_connect_mod, "_WEB_DETACHED_ORIGINS_KEPT", 2)
    channel = _make_channel()
    for index, ws_id in enumerate(("ws-a", "ws-b", "ws-c"), start=1):
        ws = _FakeWs(ws_id)
        ws._web_connection_user_id = "u1"
        ws._web_registration_order = index
        channel._remember_detached_origin(ws, {"sess-1"})

    assert set(channel._detached_origins) == {"ws-b", "ws-c"}
    dropped = _FakeWs("ws-d")
    dropped._web_connection_user_id = "u1"
    dropped._web_registration_order = 4
    channel._remember_detached_origin(dropped, {"sess-1"})

    # 新记录不会被下一次断连立即挤出；淘汰按插入顺序选择更早的记录。
    assert set(channel._detached_origins) == {"ws-c", "ws-d"}


async def test_live_request_ws_still_receives() -> None:
    """发起连接仍在：事件仍精确投递到该物理连接（行为不变）。"""
    channel = _make_channel()
    live_ws = _FakeWs("ws-live")
    other_ws = _FakeWs("ws-other")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [other_ws]
    channel._ws_by_id["ws-live"] = live_ws
    calls = await _capture_broadcast(channel)

    await channel.send(_chat_final_msg(ws_id="ws-live"))

    assert len(calls) == 1
    frame, clients = calls[0]
    assert clients == {live_ws}
    assert frame["event"] == "chat.final"
    assert frame["payload"]["content"] == "旧请求的回复"


async def test_res_with_metadata_user_id_drift_still_routes_to_request_holder() -> None:
    """响应 metadata.user_id 与连接身份不一致时仍投给发起请求的连接，不静默丢弃。"""
    channel = _make_channel()
    live_ws = _FakeWs("ws-live")
    live_ws._web_connection_user_id = "u1"
    channel._ws_by_id["ws-live"] = live_ws
    calls = await _capture_broadcast(channel)

    await channel.send(Message(
        id="req-1",
        type="res",
        channel_id="web",
        session_id="sess-1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"data": 1},
        metadata={"ws_id": "ws-live", "user_id": "another-user"},
    ))

    assert len(calls) == 1
    _, clients = calls[0]
    assert clients == {live_ws}


async def test_event_without_ws_id_keeps_session_fallback() -> None:
    """无 ws_id 的事件（会话级状态等）仍走 session 桶兜底（行为不变）。"""
    channel = _make_channel()
    new_ws = _FakeWs("ws-new")
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk] = [new_ws]
    calls = await _capture_broadcast(channel)

    await channel.send(_chat_final_msg(ws_id=None))

    assert len(calls) == 1
    _, clients = calls[0]
    assert clients == {new_ws}


@pytest.mark.parametrize(("kind", "origin", "delivery", "expected"), [
    ("res", "request", "http", "request"),
    ("event", "request", "http", "http"),
    ("res", "gone", "http", "http"),
    ("res", "gone", "closed", "member"),
    ("event", "request", "closed", "member"),
])
async def test_team_target_precedence(kind, origin, delivery, expected):
    from agent_gateway.routing.keys import WebDeliveryTarget
    from agent_gateway.routing.session_sharing import RoutingTarget

    channel = _make_channel()
    channel._ws_by_id["request"] = _FakeWs("request")
    closed = _FakeWs("closed", closed=True)
    channel._ws_by_id["closed"] = closed
    channel.register_request_outbound(_FakeWs("http"))
    key = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="team", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[key] = [closed, _FakeWs("member")]
    target = RoutingTarget(intent="godview", routing_keys=[key, key], delivery=WebDeliveryTarget(ws_id=delivery))
    sent = []
    channel._enqueue_send = lambda peer, frame: sent.append((peer._jiuwen_ws_id, frame["type"]))
    msg = Message(
        id="req", type=kind, channel_id="web", session_id="sess-1", params={}, timestamp=1.0,
        ok=True, payload={"content": "hello"}, metadata={"ws_id": origin},
    )

    await channel.send(msg, routing_target=target)

    assert sent == [(expected, kind)]


async def test_team_routing_target_fallthrough_keeps_session_fallback() -> None:
    """team fan_out（routing_target）V2 未命中后的回退保留原语义，不受孤儿丢弃影响。"""
    from agent_gateway.routing.keys import WebDeliveryTarget
    from agent_gateway.routing.session_sharing import RoutingTarget

    channel = _make_channel()
    new_ws = _FakeWs("ws-new")
    # 新连接挂在 agent 模式的桶里（重连握手注册），而 team 订阅者的 rk（team
    # 模式）已随死连接摘除——V2 两级查找均未命中，落入 legacy session 兜底。
    rk_legacy = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk_legacy] = [new_ws]
    calls = await _capture_broadcast(channel)

    rk_team = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="team", id="default"), session_id="sess-1",
    )
    routing_target = RoutingTarget(
        intent="godview",
        routing_keys=[rk_team],
        delivery=WebDeliveryTarget(ws_id="ws-old"),
    )
    await channel.send(_chat_final_msg(ws_id="ws-old"), routing_target=routing_target)

    assert len(calls) == 1, "team 回退语义不变：仍投 session 桶"
    _, clients = calls[0]
    assert clients == {new_ws}


async def test_team_res_fallthrough_keeps_session_fallback() -> None:
    """team fan_out 的 res 在 V2 未命中时同样回退会话桶，成员回执不被丢弃。"""
    from agent_gateway.routing.keys import WebDeliveryTarget
    from agent_gateway.routing.session_sharing import RoutingTarget

    channel = _make_channel()
    new_ws = _FakeWs("ws-new")
    rk_legacy = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[rk_legacy] = [new_ws]
    calls = await _capture_broadcast(channel)

    rk_team = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="team", id="default"), session_id="sess-1",
    )
    routing_target = RoutingTarget(
        intent="godview",
        routing_keys=[rk_team],
        delivery=WebDeliveryTarget(ws_id="ws-old"),
    )
    msg = Message(
        id="req-old",
        type="res",
        channel_id="web",
        session_id="sess-1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"data": 1},
        metadata={"ws_id": "ws-old"},
    )
    await channel.send(msg, routing_target=routing_target)

    assert len(calls) == 1
    _, clients = calls[0]
    assert clients == {new_ws}


async def test_orphan_event_rebound_to_authorizing_ws() -> None:
    """刷新后经新连接完成授权：恢复 turn 的迟到终态改投到新连接（而非丢弃）。"""
    channel = _make_channel()
    rebound_ws = _FakeWs("ws-new")
    channel._ws_by_id["ws-new"] = rebound_ws
    channel.record_a4p_rebound("sess-1", "ws-new")
    calls = await _capture_broadcast(channel)

    await channel.send(_chat_final_msg(ws_id="ws-old"))

    assert len(calls) == 1
    frame, clients = calls[0]
    assert clients == {rebound_ws}
    assert frame["event"] == "chat.final"


async def test_orphan_rebound_cleared_after_terminal() -> None:
    """恢复 turn 终态送达后解除绑定。该连接不在 session 桶里时，后续事件不再改投。"""
    channel = _make_channel()
    rebound_ws = _FakeWs("ws-new")
    channel._ws_by_id["ws-new"] = rebound_ws
    channel.record_a4p_rebound("sess-1", "ws-new")
    calls = await _capture_broadcast(channel)

    await channel.send(_chat_final_msg(ws_id="ws-old"))
    assert len(calls) == 1

    delta = _chat_final_msg(ws_id="ws-old")
    delta.event_type = EventType.CHAT_DELTA
    await channel.send(delta)

    assert len(calls) == 1, "绑定应已解除，且该连接不在 session 桶里，后续事件不再改投"


def _payload_only_terminal_msg(event_name: str) -> Message:
    """终态消息只带 payload["event_type"]，event_type 字段为 None（_chunk_to_message 的合法形态）。"""
    return Message(
        id="req-old",
        type="event",
        channel_id="web",
        session_id="sess-1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"event_type": event_name, "content": "旧请求的回复"},
        event_type=None,
        metadata={"ws_id": "ws-old"},
    )


async def test_orphan_terminal_payload_event_type_only_delivered_to_new_ws() -> None:
    """终态只带 payload event_type 时，原连接断开后仍投给同 session 的新连接。"""
    channel = _make_channel()
    expected = _FakeWs("ws-new")
    expected._web_connection_user_id = None
    route = RoutingKey(
        user_id="local", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="sess-1",
    )
    channel._clients_by_key[route] = [expected]
    _bind_lineage(channel, "ws-old", expected, "sess-1", user_id="local")
    calls = await _capture_broadcast(channel)

    msg = _payload_only_terminal_msg("chat.final")
    msg.metadata["user_id"] = None
    msg.app_id = "default"

    await channel.send(msg)

    assert len(calls) == 1
    frame, clients = calls[0]
    assert clients == {expected}
    assert frame["event"] == "chat.final"


async def test_orphan_rebound_cleared_on_payload_event_type_only_terminal() -> None:
    """终态只带 payload event_type 时也解除改绑，避免绑定残留改投后续迟到事件。"""
    channel = _make_channel()
    rebound_ws = _FakeWs("ws-new")
    channel._ws_by_id["ws-new"] = rebound_ws
    channel.record_a4p_rebound("sess-1", "ws-new")
    calls = await _capture_broadcast(channel)

    await channel.send(_payload_only_terminal_msg("chat.final"))
    assert len(calls) == 1

    delta = _chat_final_msg(ws_id="ws-old")
    delta.event_type = EventType.CHAT_DELTA
    await channel.send(delta)

    assert len(calls) == 1, "绑定应已解除，且该连接不在 session 桶里，后续事件不再改投"
