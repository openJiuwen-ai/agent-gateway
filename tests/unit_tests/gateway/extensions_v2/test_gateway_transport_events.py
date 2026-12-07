# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Transport-boundary events and the connection Ops surface."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from agent_gateway.extensions_v2.config import GatewayExtensionConfig
from agent_gateway.extensions_v2.loader import LoadedPackage
from agent_gateway.extensions_v2.models import (
    EVENT_GATEWAY_CONNECT,
    EVENT_GATEWAY_DISCONNECT,
    EVENT_GATEWAY_FRAME,
    EVENT_GATEWAY_HANDSHAKE,
    EVENT_GATEWAY_HEARTBEAT,
    EVENT_GATEWAY_RECONNECT,
    EVENT_GATEWAY_RESPONSE,
    EVENT_GATEWAY_STREAM,
    GatewayConnectOutput,
    GatewayFrameOutput,
    GatewayHandshakeOutput,
    GatewayHeartbeatInput,
    GatewayReconnectOutput,
    GatewayResponseOutput,
    GatewayStreamOutput,
)
from agent_gateway.extensions_v2.registry import HandlerDeclaration
from agent_gateway.extensions_v2.runtime import GatewayRuntime


class FakeChannel:
    """Minimal WebChannel surface used by the lifecycle trigger points."""

    channel_id = "web"

    def __init__(self) -> None:
        self.responses: list[dict] = []
        self.events: list[dict] = []
        self.closed: list[dict] = []
        self._ids: dict[int, str] = {}
        self._clients: set[SimpleNamespace] = set()

    async def ensure_ws_id(self, ws) -> str:
        key = id(ws)
        if key not in self._ids:
            self._ids[key] = f"ws-{len(self._ids) + 1}"
            setattr(ws, "_jiuwen_ws_id", self._ids[key])
        return self._ids[key]

    def connection_user_id(self, ws):
        return getattr(ws, "_user", None)

    @property
    def clients(self) -> set[SimpleNamespace]:
        return self._clients

    def ws_by_id(self, connection_id: str):
        for ws in self._clients:
            if getattr(ws, "_jiuwen_ws_id", "") == connection_id:
                return ws
        return None

    async def send_event(self, ws, event, payload, **_kwargs):
        self.events.append({"ws": ws, "event": event, "payload": payload})

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append(
            {"id": req_id, "ok": ok, "payload": payload or {}, "error": error, "code": code}
        )


class FakeWs:
    """Minimal connection object with the transport surface the runtime reads."""

    def __init__(self, user: str | None = None, connection_id: str | None = None) -> None:
        self.closed = False
        self.close_calls: list[dict] = []
        if user is not None:
            self._user = user
        if connection_id is not None:
            self._jiuwen_ws_id = connection_id

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.close_calls.append({"code": code, "reason": reason})
        self.closed = True


def _ws(user: str | None = None, connection_id: str | None = None) -> FakeWs:
    return FakeWs(user, connection_id)


class _AnnounceProbe:
    """Weak-referenceable stand-in for a websocket."""



def _package(handler, event_type: str, package_id: str = "demo") -> LoadedPackage:
    return LoadedPackage(
        package_id=package_id,
        version="1.0.0",
        root=Path("/tmp/demo"),
        handlers=(HandlerDeclaration(event_type, handler, {}, "local-1"),),
    )


async def _runtime(tmp_path: Path, channel: FakeChannel | None = None) -> GatewayRuntime:
    runtime = GatewayRuntime(
        channel=channel or FakeChannel(),
        config=GatewayExtensionConfig(install_dir=tmp_path, data_dir=tmp_path / "data"),
    )
    await runtime.start()
    return runtime


async def test_no_user_handler_keeps_every_boundary_on_the_native_path(tmp_path):
    channel = FakeChannel()
    runtime = await _runtime(tmp_path, channel)
    ws = _ws("alice")

    assert await runtime.handshake(path="/ws") is None
    assert await runtime.connect(ws) is None
    assert await runtime.response(ws, kind="response") is None
    assert await runtime.frame(ws, size_bytes=1) is None
    assert await runtime.stream("ws-1", event="chat.delta") is None
    assert await runtime.reconnect(ws) is None
    await runtime.heartbeat(GatewayHeartbeatInput())
    assert channel.events == []
    assert channel.responses == []


async def test_each_boundary_event_runs_only_where_a_handler_exists(tmp_path):
    """A package handling one event must not pay for the other hot-path events."""

    runtime = await _runtime(tmp_path)

    async def allow(event, ops, next_handler):
        del ops, next_handler
        return GatewayHandshakeOutput()

    runtime.publish(_package(allow, EVENT_GATEWAY_HANDSHAKE))
    try:
        ws = _ws("alice", "ws-1")
        assert await runtime.frame(ws, size_bytes=3) is None
        assert await runtime.response(ws, kind="response") is None
        assert await runtime.stream("ws-1", event="chat.delta") is None
        assert await runtime.connect(ws) is None
        assert await runtime.reconnect(ws) is None
        assert await runtime.handshake(path="/ws", headers={"authorization": "Bearer t"}) is not None
    finally:
        await runtime.shutdown()


async def test_handshake_deny_and_identity_are_top_level_decisions(tmp_path):
    runtime = await _runtime(tmp_path)

    async def deny(event, ops, next_handler):
        del ops, next_handler
        assert event.event_input.headers["authorization"] == "Bearer token"
        return GatewayHandshakeOutput(
            handled=True,
            allow=False,
            error={"code": "INVALID_TOKEN"},
        )

    runtime.publish(_package(deny, EVENT_GATEWAY_HANDSHAKE))
    try:
        result = await runtime.handshake(
            path="/ws", headers={"authorization": "Bearer token"}
        )
        assert result is not None
        assert result.handled is True
        assert result.allow is False
        assert result.error == {"code": "INVALID_TOKEN"}
    finally:
        await runtime.shutdown()


async def test_connect_deny_and_welcome(tmp_path):
    runtime = await _runtime(tmp_path)

    async def allow(event, ops, next_handler):
        del ops, next_handler
        return GatewayConnectOutput(
            decision="allow",
            context={"tenant": "t1"},
            welcome={"event": "gateway.welcome", "payload": {"tenant": "t1"}},
        )

    runtime.publish(_package(allow, EVENT_GATEWAY_CONNECT))
    try:
        ws = _ws("alice")
        result = await runtime.connect(ws, session_id="s1", app_id="app", agent_mode="agent")
        assert result is not None
        assert result.welcome["event"] == "gateway.welcome"
        assert result.context == {"tenant": "t1"}
        assert getattr(ws, "_jiuwen_connection_context", None) == {"tenant": "t1"}
    finally:
        await runtime.shutdown()


async def test_response_can_drop_or_rewrite_frames(tmp_path):
    runtime = await _runtime(tmp_path)
    seen = []

    async def rewrite(event, ops, next_handler):
        del ops, next_handler
        seen.append(event.event_input)
        return GatewayResponseOutput(
            decision="replace",
            payload={"redacted": True},
            error="masked",
            code="MASKED",
        )

    runtime.publish(_package(rewrite, EVENT_GATEWAY_RESPONSE))
    try:
        ws = _ws("alice", "ws-1")
        result = await runtime.response(
            ws,
            kind="response",
            request_id="r1",
            ok=True,
            payload={"secret": "value"},
            code="OK",
        )
        assert result is not None
        assert result.decision == "replace"
        assert result.payload == {"redacted": True}
        assert result.error == "masked"
        assert seen[0].payload == {"secret": "value"}
        assert seen[0].user_id == "alice"
    finally:
        await runtime.shutdown()


async def test_frame_and_reconnect_default_to_allow(tmp_path):
    runtime = await _runtime(tmp_path)

    async def delegate(event, ops, next_handler):
        return await next_handler(event)

    runtime.publish(_package(delegate, EVENT_GATEWAY_FRAME, "demo.frame"))
    runtime.publish(_package(delegate, EVENT_GATEWAY_RECONNECT, "demo.reconnect"))
    try:
        ws = _ws("alice", "ws-1")
        frame = await runtime.frame(ws, size_bytes=42, preview='{"type":"req"}')
        reconnect = await runtime.reconnect(ws, session_id="s1", previous_connection_id="ws-old")
        assert isinstance(frame, GatewayFrameOutput)
        assert frame.decision == "allow"
        assert isinstance(reconnect, GatewayReconnectOutput)
        assert reconnect.decision == "allow"
    finally:
        await runtime.shutdown()


async def test_stream_can_replace_or_stop_a_delta(tmp_path):
    runtime = await _runtime(tmp_path)

    async def replace(event, ops, next_handler):
        del ops, next_handler
        assert event.event_input.delta == {"content": "hi"}
        return GatewayStreamOutput(decision="replace", delta={"content": "redacted"})

    runtime.publish(_package(replace, EVENT_GATEWAY_STREAM))
    try:
        result = await runtime.stream("ws-1", event="chat.delta", payload={"content": "hi"}, done=False)
        assert result is not None
        assert result.delta == {"content": "redacted"}
    finally:
        await runtime.shutdown()


async def test_disconnect_carries_identity_and_lifetime(tmp_path):
    runtime = await _runtime(tmp_path)
    seen = []

    async def capture(event, ops, next_handler):
        seen.append(event.event_input)
        return await next_handler(event)

    runtime.publish(_package(capture, EVENT_GATEWAY_DISCONNECT))
    try:
        ws = _ws("alice", "ws-1")
        setattr(ws, "_web_routing", {"app_id": "app"})
        setattr(ws, "_jiuwen_connected_at", 0.0)
        setattr(ws, "_close_code", 1000)
        setattr(ws, "_close_reason", "done")
        await runtime.on_disconnect(ws, {"s2", "s1"})
        assert seen[0].connection_id == "ws-1"
        assert seen[0].session_ids == ("s1", "s2")
        assert seen[0].user_id == "alice"
        assert seen[0].routing_key == {"app_id": "app"}
        assert seen[0].close_code == 1000
        assert seen[0].reason == "done"
        assert seen[0].lifetime_ms is not None
    finally:
        await runtime.shutdown()


async def test_heartbeat_is_observed_without_a_result(tmp_path):
    runtime = await _runtime(tmp_path)
    seen = []

    async def capture(event, ops, next_handler):
        del ops, next_handler
        seen.append(event.event_input)
        return None

    runtime.publish(_package(capture, EVENT_GATEWAY_HEARTBEAT))
    try:
        await runtime.heartbeat(GatewayHeartbeatInput(connection_id="ws-1", interval_ms=15000))
        assert seen[0].interval_ms == 15000
    finally:
        await runtime.shutdown()


async def test_connection_ops_are_scoped_to_the_caller(tmp_path):
    channel = FakeChannel()
    runtime = await _runtime(tmp_path, channel)
    try:
        mine = _ws("alice", "ws-1")
        other = _ws("bob", "ws-2")
        setattr(mine, "verified_claims", {"tenant": "t1"})
        channel.clients.add(mine)
        channel.clients.add(other)

        assert [view["connection_id"] for view in runtime.connection_views("alice")] == ["ws-1"]
        identity = runtime.connection_identity("ws-1")
        assert identity == {
            "connection_id": "ws-1",
            "user_id": "alice",
            "claims": {"tenant": "t1"},
            "found": True,
            "identity_source": "upstream-declared",
        }
        missing = runtime.connection_identity("missing")
        assert missing["found"] is False
        assert missing["user_id"] is None

        sent = await runtime.send_connection_event("ws-1", "gateway.notice", {"text": "hi"})
        assert sent == {"ok": True, "code": None}
        assert channel.events[0]["event"] == "gateway.notice"

        assert await runtime.send_connection_event("missing", "gateway.notice") == {
            "ok": False,
            "code": "CONNECTION_NOT_FOUND",
        }
        assert await runtime.close_connection("ws-1", 4000, "bad") == {
            "ok": False,
            "code": "INVALID_CLOSE_CODE",
        }

        closed = await runtime.close_connection("ws-1", 1008, "policy")
        assert closed == {"ok": True, "code": None}
        assert mine.close_calls == [{"code": 1008, "reason": "policy"}]
    finally:
        await runtime.shutdown()


async def test_gateway_ops_authorize_from_the_calling_connection(tmp_path, monkeypatch):
    """A self-declared caller may only reach its own connection; metadata is not authority."""

    channel = FakeChannel()
    runtime = await _runtime(tmp_path, channel)
    monkeypatch.setattr("agent_gateway.extensions_v2.assembly.get_gateway_runtime", lambda: runtime)
    mine = _ws("alice", "ws-1")
    same_user = _ws("alice", "ws-3")
    other = _ws("bob", "ws-2")
    channel.clients.add(mine)
    channel.clients.add(same_user)
    channel.clients.add(other)
    seen: dict[str, object] = {}

    async def call_ops(event, ops, next_handler):
        del event, next_handler
        seen["connections"] = await ops.gateway.connections()
        seen["identity"] = await ops.gateway.identity("ws-1")
        seen["send_self"] = await ops.gateway.send("ws-1", "gateway.notice", {"text": "hi"})
        seen["send_same_user"] = await ops.gateway.send("ws-3", "gateway.notice", {"text": "no"})
        seen["send_other"] = await ops.gateway.send("ws-2", "gateway.notice", {"text": "no"})
        seen["send_missing"] = await ops.gateway.send("missing", "gateway.notice", {})
        seen["close_other"] = await ops.gateway.close("ws-2", 1008, "no")
        return None

    runtime.publish(_package(call_ops, EVENT_GATEWAY_HEARTBEAT))
    try:
        await runtime.heartbeat(GatewayHeartbeatInput(connection_id="ws-1"))
        assert [view["connection_id"] for view in seen["connections"]] == ["ws-1"]
        assert seen["identity"]["user_id"] == "alice"
        assert seen["identity"]["found"] is True
        assert seen["send_self"] == {"ok": True, "code": None}
        assert seen["send_same_user"] == {"ok": False, "code": "FORBIDDEN"}
        assert seen["send_other"] == {"ok": False, "code": "FORBIDDEN"}
        assert seen["send_missing"] == {"ok": False, "code": "CONNECTION_NOT_FOUND"}
        assert seen["close_other"] == {"ok": False, "code": "FORBIDDEN"}
        assert same_user.close_calls == []
        assert other.close_calls == []
        assert [(entry["ws"], entry["event"]) for entry in channel.events] == [(mine, "gateway.notice")]
    finally:
        await runtime.shutdown()


async def test_gateway_ops_stop_working_after_the_package_is_released(tmp_path, monkeypatch):
    """A leaked Ops object must lose its connection capabilities once the activation is gone."""

    channel = FakeChannel()
    runtime = await _runtime(tmp_path, channel)
    monkeypatch.setattr("agent_gateway.extensions_v2.assembly.get_gateway_runtime", lambda: runtime)
    mine = _ws("alice", "ws-1")
    channel.clients.add(mine)
    held: dict[str, object] = {}

    async def keep_ops(event, ops, next_handler):
        del event, next_handler
        held["ops"] = ops
        return None

    runtime.publish(_package(keep_ops, EVENT_GATEWAY_HEARTBEAT))
    try:
        await runtime.heartbeat(GatewayHeartbeatInput(connection_id="ws-1"))
        leaked = held["ops"]
        assert await leaked.gateway.send("ws-1", "gateway.notice", {}) == {"ok": True, "code": None}

        runtime.unpublish("demo")
        assert await leaked.gateway.send("ws-1", "gateway.notice", {}) == {
            "ok": False,
            "code": "INACTIVE_PACKAGE",
        }
        assert await leaked.gateway.close("ws-1", 1008, "late") == {
            "ok": False,
            "code": "INACTIVE_PACKAGE",
        }
        assert await leaked.gateway.connections() == []
        assert mine.close_calls == []
    finally:
        await runtime.shutdown()


async def test_gateway_stream_replace_keeps_the_frame_structure(monkeypatch):
    """``replace`` overrides the delta fields only; routing fields such as event_type survive."""

    from agent_gateway.channel_manager.web.web_connect import WebChannel

    async def fake_stream(connection_id, **kwargs):
        del connection_id, kwargs
        return GatewayStreamOutput(decision="replace", delta={"content": "rewritten"})

    monkeypatch.setattr("agent_gateway.extensions_v2.intercept_gateway_stream", fake_stream)

    class Frame:
        def __init__(self):
            self.payload = {"event_type": "chat.delta", "content": "old", "seq": 3}
            self.metadata = {"ws_id": "ws-1"}
            self.session_id = "s-1"
            self.stream_seq = 1

    class Channel:
        @staticmethod
        def _resolve_event_name(msg):
            return msg.payload.get("event_type")

    frame = Frame()
    result = await WebChannel._apply_gateway_stream(Channel(), frame)
    assert result is frame
    assert result.payload == {"event_type": "chat.delta", "content": "rewritten", "seq": 3}


async def test_announce_extensions_once_waits_for_the_runtime_and_dedups(monkeypatch):
    """A connection announced before the runtime is active must still be announced later, once."""

    from weakref import WeakSet

    from agent_gateway.channel_manager.web.web_connect import WebChannel

    calls = []

    async def fake_notify(ws):
        calls.append(ws)
        return True

    monkeypatch.setattr("agent_gateway.extensions_v2.notify_gateway_connect", fake_notify)
    channel = SimpleNamespace(_extensions_active=False, _extensions_announced=WeakSet())
    ws = _AnnounceProbe()

    await WebChannel._announce_extensions_once(channel, ws)
    assert calls == []

    channel._extensions_active = True
    await WebChannel._announce_extensions_once(channel, ws)
    await WebChannel._announce_extensions_once(channel, ws)
    assert calls == [ws]

