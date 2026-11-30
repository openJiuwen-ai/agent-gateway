# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A rejected Web adoption must not leak the transferred socket or hide its own error."""

import asyncio
import socket
import sys
from types import SimpleNamespace

import pytest

from agent_gateway.transport import web_protocol_runtime as runtime_module
from agent_gateway.transport.web_protocol_runtime import WebProtocolRuntime


pytestmark = pytest.mark.skipif(sys.platform not in {'linux', 'darwin'}, reason='Unix descriptor transfer')


class _Protocol:
    """Stands in for a uvicorn protocol class: records how it was built."""

    def __init__(self, *, config, server_state, app_state) -> None:
        self.config, self.server_state, self.app_state = config, server_state, app_state

    def connection_made(self, transport) -> None:
        self.transport = transport

    def connection_lost(self, error) -> None:
        pass


async def _app(scope, receive, send) -> None:
    raise AssertionError("the ASGI application must not run during adoption")


def _ready_runtime(*, http_protocol_class=_Protocol, ws_protocol_class=_Protocol) -> WebProtocolRuntime:
    """A runtime whose adoption preconditions hold, without starting an ASGI server."""
    runtime = WebProtocolRuntime(_app, ws_per_message_deflate=False)
    runtime._server = SimpleNamespace(
        started=True,
        config=SimpleNamespace(http_protocol_class=http_protocol_class, ws_protocol_class=ws_protocol_class),
        server_state=SimpleNamespace(connections=set(), tasks=set()),
    )
    runtime._lifespan = SimpleNamespace(state=object())
    return runtime


@pytest.fixture
def transferred():
    """A socket standing in for the descriptor the parent transferred to this Worker."""
    client, peer = socket.socketpair()
    try:
        yield client
    finally:
        client.close()
        peer.close()


def _failing_callee(failure: BaseException, *, close_first: bool = False):
    async def adopt_connection(sock, prefix, protocol_factory) -> None:
        if close_first:
            sock.close()
        raise failure

    return adopt_connection


async def test_failed_adoption_closes_the_transferred_socket(monkeypatch, transferred) -> None:
    failure = RuntimeError("adoption failed")
    # The callee is allowed to leave the descriptor open: the runtime owns it from this point on.
    monkeypatch.setattr(runtime_module, "adopt_connection", _failing_callee(failure))
    runtime = _ready_runtime()

    with pytest.raises(RuntimeError) as caught:
        await runtime.adopt(transferred, b"", protocol="http")

    assert caught.value is failure
    assert transferred.fileno() == -1
    assert not runtime._states
    assert not runtime._adoptions


async def test_cancelled_adoption_closes_the_transferred_socket(monkeypatch, transferred) -> None:
    async def hanging_callee(sock, prefix, protocol_factory) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime_module, "adopt_connection", hanging_callee)
    runtime = _ready_runtime()
    task = asyncio.create_task(runtime.adopt(transferred, b"", protocol="http"))
    await asyncio.sleep(0)
    assert len(runtime._adoptions) == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert transferred.fileno() == -1
    assert not runtime._adoptions


async def test_failed_adoption_tolerates_a_socket_the_callee_already_closed(monkeypatch, transferred) -> None:
    failure = RuntimeError("adoption failed")
    monkeypatch.setattr(runtime_module, "adopt_connection", _failing_callee(failure, close_first=True))
    runtime = _ready_runtime()

    with pytest.raises(RuntimeError) as caught:
        await runtime.adopt(transferred, b"", protocol="http")

    assert caught.value is failure
    assert transferred.fileno() == -1


async def test_unclosable_socket_does_not_hide_the_adoption_error(monkeypatch) -> None:
    class UnclosableSocket:
        closed = 0

        def close(self) -> None:
            self.closed += 1
            raise OSError("close failed")

    failure = RuntimeError("adoption failed")
    monkeypatch.setattr(runtime_module, "adopt_connection", _failing_callee(failure))
    sock = UnclosableSocket()
    runtime = _ready_runtime()

    with pytest.raises(RuntimeError) as caught:
        await runtime.adopt(sock, b"", protocol="http")

    assert caught.value is failure
    assert sock.closed == 1


async def test_cleanup_failure_is_attached_to_the_adoption_error(monkeypatch, transferred) -> None:
    failure = RuntimeError("adoption failed")

    async def failing_abort(self, timeout: float) -> None:
        raise ValueError("cleanup failed")

    monkeypatch.setattr(runtime_module, "adopt_connection", _failing_callee(failure))
    monkeypatch.setattr(runtime_module._ConnectionState, "abort", failing_abort)
    runtime = _ready_runtime()

    with pytest.raises(RuntimeError) as caught:
        await runtime.adopt(transferred, b"", protocol="http")

    assert caught.value is failure
    assert any("cleanup failed" in note for note in getattr(failure, "__notes__", []))
    assert transferred.fileno() == -1


async def test_successful_adoption_keeps_the_socket_and_tracks_the_connection(monkeypatch, transferred) -> None:
    seen = {}

    class HttpProtocol(_Protocol):
        pass

    class WsProtocol(_Protocol):
        pass

    async def adopting_callee(sock, prefix, protocol_factory) -> None:
        seen["sock"], seen["prefix"] = sock, prefix
        seen["protocol"] = protocol_factory()

    monkeypatch.setattr(runtime_module, "adopt_connection", adopting_callee)
    runtime = _ready_runtime(http_protocol_class=HttpProtocol, ws_protocol_class=WsProtocol)
    prefix = b"GET /ws HTTP/1.1\r\n"

    await runtime.adopt(transferred, prefix, protocol="websocket")

    assert seen["sock"] is transferred
    assert seen["prefix"] == prefix
    assert type(seen["protocol"]) is WsProtocol
    assert transferred.fileno() != -1
    assert len(runtime._states) == 1
    assert not runtime._adoptions


async def test_runtime_that_is_not_ready_closes_the_socket_before_raising(transferred) -> None:
    runtime = WebProtocolRuntime(_app, ws_per_message_deflate=False)  # never started

    with pytest.raises(RuntimeError):
        await runtime.adopt(transferred, b"", protocol="http")

    assert transferred.fileno() == -1


async def test_replay_failure_through_the_real_callee_closes_the_socket(transferred) -> None:
    class RejectingPrefix(_Protocol):
        def data_received(self, data) -> None:
            raise ValueError("bad prefix")

    runtime = _ready_runtime(http_protocol_class=RejectingPrefix)
    loop_errors = []
    asyncio.get_running_loop().set_exception_handler(lambda loop, context: loop_errors.append(context))
    try:
        with pytest.raises(ValueError, match="bad prefix"):
            await runtime.adopt(transferred, b"not an HTTP request head", protocol="http")

        assert transferred.fileno() == -1
        # Let asyncio finish tearing down the aborted transport; a descriptor that the runtime closed
        # first must not make that teardown fail.
        await asyncio.sleep(0)
        assert loop_errors == []
    finally:
        asyncio.get_running_loop().set_exception_handler(None)
