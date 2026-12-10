# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_gateway import telemetry
from agent_gateway.southbound.data.managed_websocket import ManagedWebSocketPool


async def test_connection_pool_coalesces_waiters_and_releases_retired_instance():
    pool = ManagedWebSocketPool()
    started, finish = asyncio.Event(), asyncio.Event()
    socket = Mock(disconnect=AsyncMock())
    validate = AsyncMock()

    async def connect(check):
        started.set()
        await finish.wait()
        await check()
        return socket

    async def get():
        return await pool.get('instance', validate=validate, connect=connect,
                              retired_error=lambda: RuntimeError('retired'), on_failure=Mock())

    leader = asyncio.create_task(get())
    await started.wait()
    follower = asyncio.create_task(get())
    await asyncio.sleep(0)
    follower.cancel()
    with pytest.raises(asyncio.CancelledError):
        await follower
    finish.set()
    assert await leader is socket
    assert await get() is socket
    await pool.close('instance')
    socket.disconnect.assert_awaited_once()
    assert not pool.clients and not pool.connecting


async def test_retired_instance_cannot_publish_connection():
    pool = ManagedWebSocketPool()
    started, finish = asyncio.Event(), asyncio.Event()
    socket = Mock(disconnect=AsyncMock())
    on_failure = Mock()

    async def connect(check):
        started.set()
        await finish.wait()
        return socket

    leader = asyncio.create_task(pool.get(
        'instance', validate=AsyncMock(), connect=connect,
        retired_error=lambda: RuntimeError('retired'), on_failure=on_failure,
    ))
    await started.wait()
    await pool.close('instance')
    finish.set()
    with pytest.raises(RuntimeError, match='retired'):
        await leader
    socket.disconnect.assert_awaited_once()
    on_failure.assert_called_once()
    assert not pool.clients and not pool.connecting


@pytest.mark.parametrize(
    ("exc", "expected_outcome"),
    [
        (TimeoutError("close timed out"), "timeout"),
        (RuntimeError("boom"), "failed"),
        (None, "success"),
    ],
    ids=["timeout", "failed", "success"],
)
async def test_close_and_close_all_record_trace_and_cleanup_outcomes(monkeypatch, exc, expected_outcome):
    monkeypatch.setattr(telemetry, "_runtime", None)
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    monkeypatch.delenv("OTEL_TRACES_SAMPLER", raising=False)
    runtime = telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    exporter = InMemorySpanExporter()
    runtime.provider.add_span_processor(SimpleSpanProcessor(exporter))

    pool = ManagedWebSocketPool()
    pool.clients["inst-1"] = Mock(disconnect=AsyncMock(side_effect=exc))
    pool.clients["inst-2"] = Mock(disconnect=AsyncMock(side_effect=exc))
    inflight = asyncio.get_running_loop().create_future()
    pool.connecting["inst-2"] = inflight

    try:
        with (telemetry.trace_operation("gw.agent.delete") as cleanup_op, telemetry.bind_cleanup_trace(cleanup_op)):
            await pool.close("inst-1")
            assert telemetry.get_cleanup_result("ws.close") == expected_outcome

        await pool.close_all()
        assert inflight.cancelled()
        assert not pool.clients and not pool.connecting

        close_spans = [span for span in exporter.get_finished_spans() if span.name == "gw.agent.ws.close"]
        assert len(close_spans) == 2
        by_instance = {span.attributes["instance_id"]: span for span in close_spans}
        assert by_instance["inst-1"].attributes["gateway.outcome"] == expected_outcome
        assert by_instance["inst-2"].attributes["gateway.outcome"] == expected_outcome
        assert by_instance["inst-2"].attributes["source"] == "shutdown"
        assert by_instance["inst-2"].parent is None
    finally:
        await telemetry.shutdown_gateway_telemetry()
