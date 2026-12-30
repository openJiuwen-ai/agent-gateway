# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The revocation gate wiring of the web proxy: registration, refusal, delivery.

Every proxied request authenticates on its own, so the proxy learns the IAM
UUID of the account behind it. These tests check that a deleted account's
requests are refused before anything is forwarded, that a request or tunnel
stays registered with the gate for exactly as long as it runs, and that
nothing more reaches the client once the account is deleted mid-flight.

The IAM client, the upstream and the gate are all stand-ins; nothing listens
on a port.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import pytest
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.protocol.web_proxy import web_proxy_listen
from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_connect import (
    _authenticate_web_proxy,
)
from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import (
    _handle_http_proxy,
    _prepare_http,
    _proxy_ws,
)
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.extensions.auth.credential_authenticator import AuthResult

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
COOKIE = "access_token=good; user_id=alice"


class RecordingGate:
    def __init__(self, revoked: set[str] | None = None) -> None:
        self.revoked = set(revoked or ())
        self.registered: list[tuple[str, Any]] = []
        self.unregistered: list[tuple[str, Any]] = []
        self.is_available = True

    def register(self, user_id: str, connection: Any) -> bool:
        self.registered.append((user_id, connection))
        return user_id not in self.revoked

    def unregister(self, user_id: str, connection: Any) -> None:
        self.unregistered.append((user_id, connection))

    def is_revoked(self, user_id: str) -> bool:
        return user_id in self.revoked


class _Iam:
    """Answers every well-formed token with Alice's identity."""

    auth_enabled = True

    async def authenticate_http(self, **_kwargs: Any) -> AuthResult:
        return AuthResult(success=True, user_id=ALICE, extensions={"username": "alice"})


class _UpstreamResponse:
    def __init__(
        self,
        *,
        body: bytes = b"{}",
        chunks: list[str] | None = None,
        before_read: Any = None,
    ) -> None:
        self.status = 200
        streaming = chunks is not None
        self.headers = {"Content-Type": "text/event-stream" if streaming else "application/json"}
        self.raw_headers = [(b"content-type", self.headers["Content-Type"].encode())]
        self._body = body
        self._chunks = list(chunks or [])
        self._before_read = before_read

    async def read(self) -> bytes:
        if self._before_read is not None:
            self._before_read()
        return self._body

    @property
    def content(self) -> _UpstreamResponse:
        return self

    async def iter_any(self):
        for index, chunk in enumerate(self._chunks):
            # ``before_read`` here is "what happens after two chunks reached the
            # client": in the revocation test it is the account's deletion.
            if index == 2 and self._before_read is not None:
                self._before_read()
            yield chunk.encode()


class _Context:
    def __init__(self, entered: Any) -> None:
        self.entered = entered
        self.exited = False
        self.closed = 0

    async def __aenter__(self) -> Any:
        return self.entered

    async def __aexit__(self, *_exc: object) -> None:
        self.exited = True
        self.closed += 1


class _HttpSession:
    def __init__(self, response: _UpstreamResponse, on_request: Any = None) -> None:
        self.response = response
        self.on_request = on_request
        self.context: _Context | None = None
        self.requests: list[tuple[str, str]] = []

    def request(self, method: str, url: str, **_kwargs: Any) -> _Context:
        self.requests.append((method, url))
        if self.on_request is not None:
            # "What happens while the upstream answers": in the revocation test
            # it is the account's deletion.
            self.on_request()
        self.context = _Context(self.response)
        return self.context


class _IamWithoutUuid:
    """Authenticates the token, but names the account by username only."""

    auth_enabled = True

    async def authenticate_http(self, **_kwargs: Any) -> AuthResult:
        return AuthResult(success=True, user_id="", extensions={"username": "alice"})


class _UpstreamMessage:
    def __init__(self, data: str) -> None:
        self.type = aiohttp.WSMsgType.TEXT
        self.data = data


class _UpstreamWebSocket:
    def __init__(self, messages: list[str], on_second: Any = None) -> None:
        self._messages = list(messages)
        self._on_second = on_second

    def __aiter__(self) -> _UpstreamWebSocket:
        return self

    async def __anext__(self) -> _UpstreamMessage:
        if not self._messages:
            raise StopAsyncIteration
        # One message still queued: two have been delivered, the third is next.
        if len(self._messages) == 1 and self._on_second is not None:
            self._on_second()
        return _UpstreamMessage(self._messages.pop(0))


class _WsSession:
    def __init__(self, upstream: _UpstreamWebSocket) -> None:
        self.upstream = upstream

    def ws_connect(self, _url: str, **_kwargs: Any) -> _Context:
        return _Context(self.upstream)


class _WebSocket:
    """The browser side of a proxied WebSocket tunnel."""

    def __init__(self) -> None:
        self.headers = Headers({"cookie": COOKIE})
        self.query_params: dict[str, str] = {}
        self.url = SimpleNamespace(path="/", query="")
        self.client = ("127.0.0.1", 1)
        self.client_state = SimpleNamespace(name="CONNECTED")
        self.accepted = False
        self.closed: tuple[int, str] | None = None
        self.denied: Any = None
        self.sent: list[str] = []
        self._inbound: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def send_denial_response(self, response: Any) -> None:
        self.denied = response

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = (code, reason)

    async def receive(self) -> dict[str, Any]:
        return await self._inbound.get()

    async def send_text(self, data: str) -> None:
        self.sent.append(data)


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "query_string": b"",
            "headers": [(b"cookie", COOKIE.encode())],
            "client": ("127.0.0.1", 1),
        }
    )


def _channel(
    gate: Any,
    *,
    http: _HttpSession | None = None,
    ws: _WsSession | None = None,
) -> tuple[WebChannel, list[str]]:
    forwarded: list[str] = []

    async def resolver(user_id: str, _agent_type: str, protocol: str) -> str:
        forwarded.append(protocol)
        return f"{protocol}://upstream/{user_id}"

    channel = WebChannel(
        WebChannelConfig(enabled=True), RobotMessageRouter(), revocation_gate=gate,
    )
    channel.web_proxy_enabled = True
    channel.web_proxy_auth_enabled = True
    channel.agent_client = _Iam()  # type: ignore[assignment]
    channel.web_resolver = resolver

    async def _http_session() -> _HttpSession:
        assert http is not None
        return http

    async def _ws_session() -> _WsSession:
        assert ws is not None
        return ws

    channel.ensure_web_proxy_http_session = _http_session  # type: ignore[method-assign]
    channel.ensure_web_proxy_session = _ws_session  # type: ignore[method-assign]
    return channel, forwarded


def _app(channel: WebChannel) -> Any:
    return SimpleNamespace(state=SimpleNamespace(channel=channel, agent_type="openclaw", binding=None))


async def _stream_body(response: Any) -> list[bytes]:
    # Run the response lifecycle, including cleanup after the last ASGI write.
    chunks = []

    async def send(message):
        if message["type"] == "http.response.body" and message["body"]:
            chunks.append(message["body"])

    await response(_request().scope, asyncio.Queue().get, send)
    return chunks


# ── Identity ──────────────────────────────────────────────────────────────────


async def test_authentication_returns_the_iam_uuid_of_the_token() -> None:
    channel, _ = _channel(None)

    user_id, _token, iam_user_id = await _authenticate_web_proxy(
        channel, path="/", headers={"cookie": COOKIE}, remote="", query_user_id="alice", referer="",
    )

    assert user_id == "alice"  # The workspace still follows the username.
    assert iam_user_id == ALICE


async def test_without_iam_there_is_no_uuid_to_check() -> None:
    channel, _ = _channel(None)
    channel.web_proxy_auth_enabled = False

    _user_id, _token, iam_user_id = await _authenticate_web_proxy(
        channel, path="/", headers={}, remote="", query_user_id="alice", referer="",
    )

    assert iam_user_id == ""


# ── HTTP requests ─────────────────────────────────────────────────────────────


async def test_a_request_from_a_revoked_account_is_refused_before_forwarding() -> None:
    gate = RecordingGate(revoked={ALICE})
    channel, forwarded = _channel(gate, http=_HttpSession(_UpstreamResponse()))
    request = _request()

    response = await _prepare_http(channel, request, agent_type="openclaw", tail="")

    assert isinstance(response, JSONResponse)
    assert response.status_code == 403
    assert json.loads(response.body) == {"error": "account revoked", "code": "FORBIDDEN"}
    assert forwarded == []  # The sandbox was not even resolved.
    assert gate.registered == [(ALICE, request)]
    assert gate.unregistered == []  # register() itself released the reference.


async def test_a_live_account_request_is_registered_for_exactly_its_duration() -> None:
    gate = RecordingGate()
    session = _HttpSession(_UpstreamResponse(body=b"hello"))
    channel, forwarded = _channel(gate, http=session)
    request = _request()

    response = await _handle_http_proxy(_app(channel), request, tail="")

    assert response.status_code == 200
    assert response.body == b"hello"
    assert forwarded == ["http"]
    assert session.requests == [("GET", "http://upstream/alice")]
    assert gate.registered == [(ALICE, request)]
    assert gate.unregistered == [(ALICE, request)]


async def test_the_response_is_dropped_when_the_account_is_deleted_while_waiting() -> None:
    gate = RecordingGate()
    session = _HttpSession(_UpstreamResponse(body=b"secret", before_read=lambda: gate.revoked.add(ALICE)))
    channel, _ = _channel(gate, http=session)

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert response.status_code == 403
    assert gate.unregistered == [(ALICE, gate.registered[0][1])]


async def test_a_stream_stops_when_the_account_is_deleted_mid_stream() -> None:
    gate = RecordingGate()
    upstream = _UpstreamResponse(
        chunks=["one", "two", "three", "four"], before_read=lambda: gate.revoked.add(ALICE),
    )
    channel, _ = _channel(gate, http=_HttpSession(upstream))

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert [chunk.decode() for chunk in await _stream_body(response)] == ["one", "two"]
    assert gate.unregistered == [(ALICE, gate.registered[0][1])]  # Released when the stream ends.


async def test_a_stream_is_refused_when_the_account_is_deleted_before_the_stream_starts() -> None:
    gate = RecordingGate()
    session = _HttpSession(
        _UpstreamResponse(chunks=["one", "two"]), on_request=lambda: gate.revoked.add(ALICE),
    )
    channel, _ = _channel(gate, http=session)

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert isinstance(response, JSONResponse)  # Not a 200 whose body then stops.
    assert response.status_code == 403
    assert json.loads(response.body) == {"error": "account revoked", "code": "FORBIDDEN"}
    assert session.context is not None and session.context.exited  # The upstream is closed.
    assert gate.unregistered == [(ALICE, gate.registered[0][1])]


async def test_a_stream_of_a_live_account_runs_to_its_end() -> None:
    gate = RecordingGate()
    channel, _ = _channel(gate, http=_HttpSession(_UpstreamResponse(chunks=["one", "two"])))

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert [chunk.decode() for chunk in await _stream_body(response)] == ["one", "two"]


async def test_an_authenticated_request_without_a_uuid_is_refused_once_revocation_is_assembled() -> None:
    # Revocation is checked against the IAM UUID. A token that carries none
    # cannot be told apart from a deleted account, so the request is refused
    # rather than let one through.
    channel, forwarded = _channel(RecordingGate(), http=_HttpSession(_UpstreamResponse()))
    channel.agent_client = _IamWithoutUuid()  # type: ignore[assignment]

    response = await _prepare_http(channel, _request(), agent_type="openclaw", tail="")

    assert response.status_code == 401
    assert json.loads(response.body) == {"error": "authenticated user identity is missing", "code": "UNAUTHORIZED"}
    assert forwarded == []


async def test_without_revocation_an_authenticated_request_without_a_uuid_still_flows() -> None:
    channel, _ = _channel(None, http=_HttpSession(_UpstreamResponse(body=b"hello")))
    channel.agent_client = _IamWithoutUuid()  # type: ignore[assignment]

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert response.status_code == 200
    assert response.body == b"hello"


async def test_without_a_gate_nothing_is_registered_and_everything_flows() -> None:
    channel, _ = _channel(None, http=_HttpSession(_UpstreamResponse(body=b"hello")))

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert response.status_code == 200


@pytest.mark.parametrize("mode", ["legacy", "tuple", "dedicated", "unconfigured", "not_found"])
async def test_http_release_binding_survives_remount_during_resolution(mode: str) -> None:
    gate = RecordingGate()
    channel, _ = _channel(gate, http=_HttpSession(_UpstreamResponse()))
    original, replacement, dedicated = AsyncMock(), AsyncMock(), AsyncMock()
    endpoint = "http://upstream/alice"

    async def resolve(user_id, agent_type, protocol):
        channel.web_resolver = AsyncMock(return_value=endpoint)
        channel.web_runtime_release = replacement
        if mode == "not_found":
            return None
        if mode == "dedicated":
            return endpoint, dedicated
        return (endpoint, None) if mode == "tuple" else endpoint

    channel.web_resolver = resolve
    channel.web_runtime_release = None if mode == "unconfigured" else original
    response = await _handle_http_proxy(_app(channel), _request(), tail="")
    assert response.status_code == (404 if mode == "not_found" else 200)
    replacement.assert_not_awaited()
    if mode in ("legacy", "tuple"):
        original.assert_awaited_once_with("alice", "openclaw")
    else:
        original.assert_not_awaited()
    if mode == "dedicated":
        dedicated.assert_awaited_once_with()
    else:
        dedicated.assert_not_awaited()

    response = await _handle_http_proxy(_app(channel), _request(), tail="")
    assert response.status_code == 200
    replacement.assert_awaited_once_with("alice", "openclaw")
    assert len(gate.registered) == 2 and gate.unregistered == gate.registered


@pytest.mark.parametrize("cancel", [False, True])
async def test_stream_keeps_release_binding_until_asgi_exit(cancel: bool) -> None:
    gate = RecordingGate()
    session = _HttpSession(_UpstreamResponse(chunks=["one", "two"]))
    channel, _ = _channel(gate, http=session)
    release = AsyncMock()
    channel.web_runtime_release = release
    request = _request()
    response = await _handle_http_proxy(_app(channel), request, tail="")
    channel.web_runtime_release = None
    release.assert_not_awaited()
    assert gate.unregistered == []
    if cancel:
        scope = dict(request.scope, asgi={"spec_version": "2.4"})
        with pytest.raises(asyncio.CancelledError):
            await response(scope, asyncio.Queue().get, AsyncMock(side_effect=asyncio.CancelledError))
    else:
        assert await _stream_body(response) == [b"one", b"two"]
    assert session.context.closed == 1
    release.assert_awaited_once_with("alice", "openclaw")
    assert gate.unregistered == [(ALICE, request)]


async def test_tunnel_keeps_release_binding_across_remount() -> None:
    gate = RecordingGate()
    original, replacement = AsyncMock(), AsyncMock()
    channel, _ = _channel(gate, ws=_WsSession(_UpstreamWebSocket(["reply"])))

    async def resolve(user_id, agent_type, protocol):
        channel.web_runtime_release = replacement
        return "ws://upstream/alice", None

    channel.web_resolver = resolve
    channel.web_runtime_release = original
    browser = _WebSocket()
    await web_proxy_listen._handle_ws_proxy(_app(channel), browser, tail="")
    assert browser.sent == ["reply"]
    original.assert_awaited_once_with("alice", "openclaw")
    replacement.assert_not_awaited()
    assert gate.unregistered == [(ALICE, browser)]


# ── WebSocket tunnels ─────────────────────────────────────────────────────────


async def test_a_tunnel_from_a_revoked_account_is_refused_with_1008() -> None:
    gate = RecordingGate(revoked={ALICE})
    channel, forwarded = _channel(gate, ws=_WsSession(_UpstreamWebSocket(["x"])))
    websocket = _WebSocket()

    await _proxy_ws(channel, websocket, agent_type="openclaw", tail="")

    assert websocket.closed == (1008, "account revoked")
    assert not websocket.accepted
    assert forwarded == []
    assert gate.registered == [(ALICE, websocket)]
    assert gate.unregistered == []


async def test_a_live_account_tunnel_is_registered_for_exactly_its_duration() -> None:
    gate = RecordingGate()
    channel, _ = _channel(gate, ws=_WsSession(_UpstreamWebSocket(["one", "two"])))
    websocket = _WebSocket()

    await _proxy_ws(channel, websocket, agent_type="openclaw", tail="")

    assert websocket.accepted
    assert websocket.sent == ["one", "two"]
    assert gate.registered == [(ALICE, websocket)]
    assert gate.unregistered == [(ALICE, websocket)]


@pytest.mark.parametrize("ending", ["cancel", "disconnect", "send_error"])
async def test_tunnel_joins_both_directions_before_releasing_resources(
    ending: str, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG", logger=web_proxy_listen.__name__)
    gate = RecordingGate()
    reading, writing, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pumps = []
    cleanup = []

    class Browser(_WebSocket):
        async def receive(self):
            pumps.append(asyncio.current_task())
            reading.set()
            await finish.wait()
            return {"type": "websocket.disconnect"}

        async def send_text(self, data):
            pumps.append(asyncio.current_task())
            writing.set()
            if ending == "send_error":
                await reading.wait()
                raise OSError("private message content")
            await asyncio.Event().wait()

        async def close(self, *args, **kwargs):
            cleanup.append("browser")
            await super().close(*args, **kwargs)

    class Context(_Context):
        async def __aexit__(self, *args):
            cleanup.append(("upstream", sum(task.done() for task in pumps)))
            await super().__aexit__(*args)

    async def release(user_id, agent_type):
        cleanup.append(("release", user_id, agent_type, len(gate.unregistered)))

    context = Context(_UpstreamWebSocket(["one"]))
    session = SimpleNamespace(ws_connect=lambda *args, **kwargs: context)
    channel, _ = _channel(gate, ws=session)
    channel.web_runtime_release = release
    browser = Browser()
    tunnel = asyncio.create_task(web_proxy_listen._handle_ws_proxy(_app(channel), browser, tail=""))
    try:
        await asyncio.wait_for(reading.wait(), timeout=2)
        await asyncio.wait_for(writing.wait(), timeout=2)
        if ending == "cancel":
            tunnel.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(tunnel, timeout=2)
        else:
            if ending == "disconnect":
                finish.set()
            await asyncio.wait_for(tunnel, timeout=2)
        assert cleanup == [("upstream", 2), "browser", ("release", "alice", "openclaw", 0)]
        assert gate.unregistered == [(ALICE, browser)]
        if ending == "send_error":
            assert "OSError" in caplog.text
            assert "private message content" not in caplog.text
    finally:
        for task in [tunnel, *pumps]:
            if not task.done():
                task.cancel()
        await asyncio.gather(tunnel, *pumps, return_exceptions=True)


async def test_a_tunnel_stops_forwarding_when_the_account_is_deleted() -> None:
    gate = RecordingGate()
    channel, _ = _channel(
        gate,
        ws=_WsSession(_UpstreamWebSocket(["one", "two", "three"], lambda: gate.revoked.add(ALICE))),
    )
    websocket = _WebSocket()

    await _proxy_ws(channel, websocket, agent_type="openclaw", tail="")

    assert websocket.sent == ["one", "two"]
    assert gate.unregistered == [(ALICE, websocket)]


async def test_the_pump_itself_stops_once_told_the_account_is_blocked() -> None:
    # The tunnel's pump takes the decision as a callable, so the tunnel code
    # and the revocation check stay separate.
    sent: list[str] = []
    websocket = _WebSocket()

    async def _send_text(data: str) -> None:
        sent.append(data)

    websocket.send_text = _send_text  # type: ignore[method-assign]
    calls = iter([False, True, False])

    await web_proxy_listen._pump_upstream_to_starlette(
        _UpstreamWebSocket(["one", "two", "three"]), websocket, blocked=lambda: next(calls),
    )

    assert sent == ["one"]


# ── While the subscription has been paused for too long ──────────────────────


def _unavailable(gate: RecordingGate) -> None:
    # "The pause outlasted its tolerance": the assembler clears the gate.
    gate.is_available = False


async def test_a_request_is_refused_with_503_while_the_gate_is_unavailable() -> None:
    # This is not about the account: nothing is forwarded, whoever asks,
    # until the gate is available again.
    gate = RecordingGate()
    _unavailable(gate)
    channel, forwarded = _channel(gate, http=_HttpSession(_UpstreamResponse(body=b"hello")))

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert response.status_code == 503
    assert json.loads(response.body) == {"error": "account status unavailable", "code": "SERVICE_UNAVAILABLE"}
    assert forwarded == []  # The sandbox was not even resolved.
    assert gate.registered == []  # Nothing is registered meanwhile.


async def test_the_response_is_dropped_when_the_pause_outlasts_the_tolerance_while_waiting() -> None:
    gate = RecordingGate()
    session = _HttpSession(_UpstreamResponse(body=b"late", before_read=lambda: _unavailable(gate)))
    channel, _ = _channel(gate, http=session)

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert response.status_code == 503
    assert gate.unregistered == [(ALICE, gate.registered[0][1])]


async def test_a_stream_stops_when_the_pause_outlasts_the_tolerance_mid_stream() -> None:
    gate = RecordingGate()
    upstream = _UpstreamResponse(
        chunks=["one", "two", "three", "four"], before_read=lambda: _unavailable(gate),
    )
    channel, _ = _channel(gate, http=_HttpSession(upstream))

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert [chunk.decode() for chunk in await _stream_body(response)] == ["one", "two"]
    assert gate.unregistered == [(ALICE, gate.registered[0][1])]  # Released when the stream ends.


async def test_a_stream_is_refused_when_the_pause_outlasts_the_tolerance_before_the_stream_starts() -> None:
    gate = RecordingGate()
    session = _HttpSession(
        _UpstreamResponse(chunks=["one", "two"]), on_request=lambda: _unavailable(gate),
    )
    channel, _ = _channel(gate, http=session)

    response = await _handle_http_proxy(_app(channel), _request(), tail="")

    assert isinstance(response, JSONResponse)  # Not a 200 whose body then stops.
    assert response.status_code == 503
    assert session.context is not None and session.context.exited  # The upstream is closed.
    assert gate.unregistered == [(ALICE, gate.registered[0][1])]


async def test_a_tunnel_is_refused_with_1013_while_the_gate_is_unavailable() -> None:
    # The handshake is not accepted yet, and a close before accept reaches the
    # client as an HTTP 403 (uvicorn turns the websocket.close into one), which
    # a client reads as final. The refusal is an HTTP 503 instead, like the
    # web entry: "try again later", the client keeps its credentials.
    gate = RecordingGate()
    _unavailable(gate)
    channel, forwarded = _channel(gate, ws=_WsSession(_UpstreamWebSocket(["x"])))
    websocket = _WebSocket()

    await _proxy_ws(channel, websocket, agent_type="openclaw", tail="")

    assert websocket.denied is not None
    assert websocket.denied.status_code == 503
    assert websocket.closed is None  # Not accepted, so there is no close frame.
    assert not websocket.accepted
    assert forwarded == []
    assert gate.registered == []


async def test_a_tunnel_stops_forwarding_when_the_pause_outlasts_the_tolerance() -> None:
    gate = RecordingGate()
    channel, _ = _channel(
        gate,
        ws=_WsSession(_UpstreamWebSocket(["one", "two", "three"], lambda: _unavailable(gate))),
    )
    websocket = _WebSocket()

    await _proxy_ws(channel, websocket, agent_type="openclaw", tail="")

    assert websocket.sent == ["one", "two"]
    assert gate.unregistered == [(ALICE, websocket)]
