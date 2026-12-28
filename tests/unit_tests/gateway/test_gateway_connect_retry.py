# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for gateway -> AgentServer connect retry logic.

Regression: the TCP pre-probe in `_connect_with_retry` used to hard-code
127.0.0.1, so a remote AgentServer (deployed on another machine) could never
pass the probe and the gateway always raised ConnectionRefusedError.
"""

from __future__ import annotations

import asyncio
import socket
import threading
from contextlib import contextmanager, nullcontext

import pytest

from agent_gateway.app_gateway import _connect_with_retry


class _FakeClient:
    def __init__(self) -> None:
        self.connected: list[str] = []

    async def connect(self, uri: str) -> None:
        self.connected.append(uri)


async def test_tcp_probe_uses_remote_host(monkeypatch) -> None:
    """Probe must connect to the URI host, not 127.0.0.1 (remote deploy)."""
    captured: list[tuple] = []

    def fake_create_connection(addr, timeout=None):  # noqa: ANN001
        captured.append(addr)
        raise OSError("connection refused")

    monkeypatch.setattr(socket, "create_connection", fake_create_connection)
    client = _FakeClient()
    with pytest.raises(ConnectionRefusedError):
        await _connect_with_retry(
            client, "ws://remote-host:18092/ws", max_retries=1, interval=0.01
        )
    assert captured, "probe should have been attempted"
    assert captured[0][0] == "remote-host"
    assert captured[0][1] == 18092


async def test_localhost_probe_unchanged(monkeypatch) -> None:
    """Local deployments still probe 127.0.0.1 (hostname == localhost)."""
    captured: list[tuple] = []

    def fake_create_connection(addr, timeout=None):  # noqa: ANN001
        captured.append(addr)
        raise OSError("connection refused")

    monkeypatch.setattr(socket, "create_connection", fake_create_connection)
    client = _FakeClient()
    with pytest.raises(ConnectionRefusedError):
        await _connect_with_retry(
            client, "ws://127.0.0.1:18092/ws", max_retries=1, interval=0
        )
    assert captured == [("127.0.0.1", 18092)] * 240


async def test_cancelling_during_tcp_probe_releases_socket_without_handshake(monkeypatch) -> None:
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    started = asyncio.Event()
    closed = asyncio.Event()
    release = threading.Event()

    @contextmanager
    def probe(addr, timeout):
        loop.call_soon_threadsafe(started.set)
        # Don't deadlock the loop if the blocking call moves back onto it.
        if threading.get_ident() != loop_thread:
            assert release.wait(timeout=5)
        try:
            yield
        finally:
            loop.call_soon_threadsafe(closed.set)

    monkeypatch.setattr(socket, "create_connection", probe)
    client = _FakeClient()
    attempt = asyncio.create_task(_connect_with_retry(client, "ws://remote-host:18092/ws"))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        assert not attempt.done()
        attempt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await attempt
    finally:
        release.set()
        await asyncio.gather(attempt, return_exceptions=True)
    await asyncio.wait_for(closed.wait(), timeout=3)
    assert not client.connected


async def test_probe_success_then_connect(monkeypatch) -> None:
    """When the probe passes, the websocket client connects to the URI."""
    monkeypatch.setattr(
        socket, "create_connection", lambda addr, timeout=None: nullcontext()
    )
    client = _FakeClient()
    await _connect_with_retry(
        client, "ws://remote-host:18092/ws", max_retries=1, interval=0.01
    )
    assert client.connected == ["ws://remote-host:18092/ws"]
