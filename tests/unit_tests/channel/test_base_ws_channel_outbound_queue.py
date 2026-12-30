# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""BaseWsChannel outbound queue: capped, drops instead of piling up memory."""

from __future__ import annotations

import asyncio
import gc
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from weakref import ref

import pytest
from opentelemetry import context, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from agent_gateway import telemetry
from agent_gateway.channel_manager.web.web_connect import WebChannel
from agent_gateway.routing import base_ws_channel, ws_outbound_buffer
from tests.unit_tests.channel._web_channel_factory import make_web_channel


def _channel() -> WebChannel:
    return make_web_channel()


@pytest.mark.parametrize("large_first", [True, False])
def test_large_stream_frame_is_written_separately(large_first):
    channel = _channel()
    budget = ws_outbound_buffer.OutboundBudget(normal_bytes=128, message_bytes=256)
    buffer = ws_outbound_buffer.WsOutboundBuffer(budget)
    frames = [{"type": "event", "event": "chat.delta", "payload": {"content": text}}
              for text in ("x" * 185, "y" * 30)]
    if not large_first:
        frames.reverse()
    for frame in frames:
        assert buffer.admit(frame) is ws_outbound_buffer.AdmitResult.ADMITTED
    for frame in frames:
        assert channel._coalesce(buffer.get_nowait(), buffer) == [frame]
        buffer.finish_round()


@pytest.mark.asyncio
async def test_register_ws_bounds_the_outbound_queue():
    from agent_gateway.routing import ws_outbound_buffer
    from agent_gateway.routing.keys import AgentRef, RoutingKey

    channel = _channel()
    ws = SimpleNamespace(closed=False)

    await channel.register_ws(
        ws,
        RoutingKey(
            user_id="u",
            channel_id="web",
            app_id="default",
            agent_ref=AgentRef(mode="agent", id="default"),
            session_id="s1",
        ),
    )

    buffer = channel._send_queues[ws._jiuwen_ws_id]
    assert isinstance(buffer, ws_outbound_buffer.WsOutboundBuffer)
    assert buffer.budget == ws_outbound_buffer.OutboundBudget()
    await channel.unregister_ws(ws)


@pytest.mark.asyncio
async def test_register_ws_keeps_the_legacy_queue_when_flow_control_is_off():
    from agent_gateway.routing.keys import AgentRef, RoutingKey

    channel = make_web_channel(flow_control=False)
    ws = SimpleNamespace(closed=False)

    await channel.register_ws(
        ws,
        RoutingKey(
            user_id="u",
            channel_id="web",
            app_id="default",
            agent_ref=AgentRef(mode="agent", id="default"),
            session_id="s1",
        ),
    )

    queue = channel._send_queues[ws._jiuwen_ws_id]
    assert isinstance(queue, asyncio.Queue)
    assert queue.maxsize == base_ws_channel._SEND_QUEUE_MAX_FRAMES
    await channel.unregister_ws(ws)


def test_enqueue_send_drops_frames_once_the_queue_is_full(monkeypatch):
    channel = _channel()
    ws = SimpleNamespace(closed=False, _jiuwen_ws_id="ws-1")
    channel._send_queues["ws-1"] = asyncio.Queue(maxsize=2)
    queue = channel._send_queues["ws-1"]
    dequeue = Mock(wraps=queue.get_nowait)
    monkeypatch.setattr(queue, "get_nowait", dequeue)

    for i in range(5):
        channel._enqueue_send(ws, f"f{i}")

    dequeue.assert_not_called()
    assert queue.qsize() == 2
    assert [queue.get_nowait(), queue.get_nowait()] == ["f0", "f1"]


@pytest.mark.parametrize("frame", ["frame", {"type": "event", "event": "chat.moa_status", "payload": {}}])
def test_enqueue_send_ignores_closed_ws(frame):
    channel = _channel()
    ws = SimpleNamespace(closed=True, _jiuwen_ws_id="ws-1")
    channel._send_queues["ws-1"] = asyncio.Queue()

    channel._enqueue_send(ws, frame)

    assert channel._send_queues["ws-1"].qsize() == 0
    assert not channel._queued_moa_notices


@pytest.mark.parametrize("event", ["chat.delta", "chat.final", "execution.error", "chat.processing_status"])
def test_congestion_drops_moa_notices_before_normal_frames(event, monkeypatch):
    channel = _channel()
    ws = SimpleNamespace(closed=False, _jiuwen_ws_id="ws-1")
    queue = asyncio.Queue(maxsize=3)
    channel._send_queues["ws-1"] = queue
    first = {"type": "event", "event": "chat.delta", "payload": {"content": "first"}}
    hint = {"type": "event", "event": "chat.moa_status", "payload": {"status": "started"}}
    second = {"type": "event", "event": "chat.delta", "payload": {"content": "second"}}
    incoming = {"type": "event", "event": event, "payload": {"content": "last"}}
    for frame in (first, hint, second):
        channel._enqueue_send(ws, frame)
    assert channel._queued_moa_notices[queue] == 1
    channel._enqueue_send(ws, incoming)
    assert queue not in channel._queued_moa_notices
    dequeue = Mock(wraps=queue.get_nowait)
    monkeypatch.setattr(queue, "get_nowait", dequeue)
    channel._enqueue_send(ws, "dropped after hints were cleared")
    dequeue.assert_not_called()
    assert [queue.get_nowait() for _ in range(queue.qsize())] == [first, second, incoming]


def test_moa_notice_cannot_displace_a_full_queue():
    channel = _channel()
    ws = SimpleNamespace(closed=False, _jiuwen_ws_id="ws-1")
    queue = asyncio.Queue(maxsize=1)
    channel._send_queues["ws-1"] = queue
    queue.put_nowait("ordinary output")
    channel._enqueue_send(ws, {"type": "event", "event": "chat.moa_status", "payload": {}})
    assert not channel._queued_moa_notices
    assert queue.qsize() == 1
    assert queue.get_nowait() == "ordinary output"


@pytest.mark.asyncio
@pytest.mark.parametrize("after_deltas", [False, True])
async def test_consumed_moa_notices_do_not_trigger_future_scans(monkeypatch, after_deltas):
    channel = _channel()
    ws = SimpleNamespace(closed=False, _jiuwen_ws_id="ws-1", send=AsyncMock())
    queue = asyncio.Queue(maxsize=5)
    channel._send_queues["ws-1"] = queue
    hints = [
        {"type": "event", "event": "chat.moa_status", "payload": {"status": status}}
        for status in ("started", "completed")
    ]
    if after_deltas:
        for text in ("first", "second"):
            channel._enqueue_send(ws, {"type": "event", "event": "chat.delta", "payload": {"content": text}})
    for hint in hints:
        channel._enqueue_send(ws, hint)
    assert channel._queued_moa_notices[queue] == 2
    queue.put_nowait(None)

    await asyncio.wait_for(channel._writer_loop(ws, "ws-1"), timeout=1)

    sent = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    assert sent[-2:] == hints
    assert len(sent) == (3 if after_deltas else 2)
    if after_deltas:
        assert sent[0]["payload"]["content"] == "firstsecond"
    assert queue not in channel._queued_moa_notices
    for index in range(5):
        channel._enqueue_send(ws, str(index))
    dequeue = Mock(wraps=queue.get_nowait)
    monkeypatch.setattr(queue, "get_nowait", dequeue)
    channel._enqueue_send(ws, "dropped")
    dequeue.assert_not_called()
    assert [queue.get_nowait() for _ in range(5)] == [str(index) for index in range(5)]


@pytest.mark.asyncio
async def test_disconnected_queue_counts_do_not_survive_reconnect():
    from agent_gateway.routing.keys import AgentRef, RoutingKey

    channel = make_web_channel(flow_control=False)
    route = RoutingKey(
        user_id="u", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="s1",
    )
    ws = SimpleNamespace(closed=False, send=AsyncMock())
    await channel.register_ws(ws, route)
    old_queue = channel._send_queues[ws._jiuwen_ws_id]
    for status in ("started", "completed"):
        channel._enqueue_send(ws, {"type": "event", "event": "chat.moa_status", "payload": {"status": status}})
    assert channel._queued_moa_notices[old_queue] == 2
    ws.closed = True
    await channel.unregister_ws(ws)
    assert ws._jiuwen_ws_id not in channel._send_queues

    replacement = SimpleNamespace(closed=False, send=AsyncMock())
    await channel.register_ws(replacement, route)
    try:
        new_queue = channel._send_queues[replacement._jiuwen_ws_id]
        assert new_queue is not old_queue
        assert new_queue not in channel._queued_moa_notices
        old_queue_ref = ref(old_queue)
        del old_queue
        gc.collect()
        assert old_queue_ref() is None
        assert not channel._queued_moa_notices
    finally:
        await channel.unregister_ws(replacement)


# ── Web 连接按预算接纳的出站缓冲 ──────────────────────────────


class _Peer:
    """Fake WebSocket: ``send`` waits for ``release`` and then for ``delay``; ``close`` records the request."""

    def __init__(self, *, block: bool = False, delay: float = 0.0) -> None:
        self.closed = False
        self.sent: list[dict] = []
        self.close_requests: list[tuple[int, str]] = []
        self.started = asyncio.Event()
        self.first_sent = asyncio.Event()
        self.release = asyncio.Event()
        self.delay = delay
        if not block:
            self.release.set()

    async def send(self, data: str) -> None:
        self.started.set()
        await self.release.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        else:
            await asyncio.sleep(0)
        self.sent.append(json.loads(data))
        self.first_sent.set()

    async def close(self, code: int, reason: str) -> None:
        self.closed = True
        self.close_requests.append((code, reason))
        self.release.set()

    @property
    def events(self) -> list[str]:
        return [frame.get("event") for frame in self.sent]


def _reasoning(index: int) -> dict:
    """A stream frame carrying per-frame cursor fields, as AgentServer sends them."""
    return {"type": "event", "event": "chat.reasoning", "payload": {
        "session_id": "s1", "content": f"part {index}", "request_id": "r1",
        "output_order": {"request_id": "r1", "sequence": index},
        "runtime_event": {"worker_instance": "w1", "sequence": index},
    }}


def _event(event: str, **payload: object) -> dict:
    return {"type": "event", "event": event, "payload": {"session_id": "s1", "request_id": "r1", **payload}}


async def _register(channel: WebChannel, peer: _Peer, **limits: int) -> ws_outbound_buffer.WsOutboundBuffer:
    await channel.register_ws(peer, None)
    buffer = channel._send_queues[peer._jiuwen_ws_id]
    defaults = {"normal_events": 4, "normal_bytes": 1_000_000, "reserve_events": 2, "reserve_bytes": 1_000_000}
    buffer.budget = ws_outbound_buffer.OutboundBudget(**{**defaults, **limits})
    return buffer


async def _finish_writer(channel: WebChannel, peer: _Peer) -> None:
    await asyncio.wait_for(channel._writers[peer._jiuwen_ws_id], timeout=2)


@pytest.mark.asyncio
async def test_slow_connection_overloads_alone_and_is_closed_with_1013():
    channel = _channel()
    slow, fast = _Peer(block=True), _Peer()
    await _register(channel, slow, normal_events=3, reserve_events=1)
    await _register(channel, fast)
    try:
        for index in range(4):
            await asyncio.wait_for(channel._broadcast_to(_reasoning(index), {slow}), timeout=1)
        await asyncio.wait_for(slow.started.wait(), timeout=1)

        # Three frames are accepted (one being written, two queued); the fourth does not fit.
        slow_buffer = channel._send_queues[slow._jiuwen_ws_id]
        assert slow_buffer.stop_reason == "normal_budget_exhausted"
        assert slow_buffer.pending_events == 3

        # Nothing is delivered on this connection after the overload, so no frame is skipped.
        channel._enqueue_send(slow, _event("chat.final", content="done"))
        assert slow_buffer.pending_events == 3

        # The other connection is served at once and stays open.
        await asyncio.wait_for(channel._broadcast_to(_event("chat.final", content="done"), {fast}), timeout=1)
        await asyncio.wait_for(fast.first_sent.wait(), timeout=1)
        assert fast.events == ["chat.final"]
        assert fast.close_requests == []
        assert slow.sent == []

        slow.release.set()
        await _finish_writer(channel, slow)
        assert slow.events == ["chat.reasoning"] * 3
        assert slow.close_requests == [(1013, "Outbound queue normal_budget_exhausted")]
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_final_keeps_its_order_after_the_normal_budget_is_full():
    channel = _channel()
    peer = _Peer(block=True)
    buffer = await _register(channel, peer, normal_events=3, reserve_events=1)
    try:
        for index in range(3):
            channel._enqueue_send(peer, _reasoning(index))
        await asyncio.wait_for(peer.started.wait(), timeout=1)

        channel._enqueue_send(peer, _event("chat.final", content="done"))
        assert buffer.stop_reason == ""
        channel._enqueue_send(peer, _event("chat.processing_status", is_processing=False))
        assert buffer.stop_reason == "critical_budget_exhausted"

        peer.release.set()
        await _finish_writer(channel, peer)

        # The final is admitted from the reserve and stays behind the queued stream frames.
        assert peer.events == ["chat.reasoning"] * 3 + ["chat.final"]
        assert peer.close_requests == [(1013, "Outbound queue critical_budget_exhausted")]
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_optional_notice_is_dropped_when_the_normal_budget_is_full():
    channel = _channel()
    peer = _Peer(block=True)
    buffer = await _register(channel, peer, normal_events=2)
    try:
        for index in range(2):
            channel._enqueue_send(peer, _reasoning(index))
        await asyncio.wait_for(peer.started.wait(), timeout=1)

        channel._enqueue_send(peer, _event("chat.moa_status", status="started"))

        assert buffer.stop_reason == ""
        assert buffer.dropped_notices == 1
        # Both stream frames still count against the budget: one is being written, one is taken for the same round.
        assert buffer.pending_events == 2
        assert not channel._queued_moa_notices
    finally:
        await channel._shutdown_all_writers()


class _Operation(telemetry.TraceOperation):
    """A real trace operation for the request ``r1`` on ``peer``'s connection."""

    def __init__(self, peer: _Peer) -> None:
        provider = TracerProvider(sampler=ALWAYS_ON, shutdown_on_exit=False)
        span = provider.get_tracer("test").start_span("request")
        super().__init__(
            "r1", "chat.send", "web", str(id(peer)), span,
            trace.set_span_in_context(span, context.Context()), 0,
        )

    @property
    def result(self) -> tuple[str, str] | None:
        return (self.outcome, self.reason) if self.finished else None


@pytest.mark.asyncio
async def test_evicted_traced_notice_releases_its_delivery_count(monkeypatch):
    channel = _channel()
    peer = _Peer()
    await _register(channel, peer, normal_events=2, reserve_events=0, reserve_bytes=0)
    operation = _Operation(peer)
    channel._track_request_trace(peer, operation)
    monkeypatch.setattr(telemetry, "current_request_trace", lambda: operation)
    try:
        for status in ("started", "completed"):
            channel._enqueue_send(peer, _event("chat.moa_status", status=status))
        assert operation.pending_deliveries == 2
        # The producer is done; only the two queued notices still hold the operation open.
        operation.complete()

        # A critical frame of another request displaces both notices.
        channel._enqueue_send(peer, {"type": "event", "event": "chat.final", "payload": {"request_id": "other"}})

        assert operation.pending_deliveries == 0
        assert operation.dropped_frames == 2
        assert operation.result == ("incomplete", "notice_evicted")
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_drain_time_limit_applies_to_every_frame(monkeypatch):
    from agent_gateway.channel_manager.web import web_connect

    # Each write takes 0.6s, so the second frame of a round would end 1.2s after the overload.
    monkeypatch.setattr(web_connect, "_OUTBOUND_DRAIN_SECONDS", 1.0)
    channel = _channel()
    peer = _Peer(delay=0.6)
    buffer = await _register(channel, peer, normal_events=3, reserve_events=0, reserve_bytes=0)
    delta = {"type": "event", "event": "chat.delta", "payload": {"content": "a"}}
    final = _event("chat.final", content="done")
    try:
        channel._enqueue_send(peer, delta)
        channel._enqueue_send(peer, final)
        channel._enqueue_send(peer, delta)
        channel._enqueue_send(peer, delta)
        assert buffer.stop_reason == "normal_budget_exhausted"

        await _finish_writer(channel, peer)

        # The first write fits in the drain time. The second one only gets the remaining
        # 0.4s and is cut off, so the connection closes at the limit instead of after 1.2s.
        assert peer.sent == [delta]
        assert peer.close_requests == [(1013, "Outbound queue normal_budget_exhausted")]
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_frame_arriving_after_the_exit_request_is_refused(monkeypatch, caplog):
    channel = _channel()
    peer = _Peer()
    buffer = await _register(channel, peer)
    operation = _Operation(peer)
    channel._track_request_trace(peer, operation)
    monkeypatch.setattr(telemetry, "current_request_trace", lambda: operation)
    try:
        # unregister_ws starts by asking the writer to exit.
        buffer.put_nowait(None)

        with caplog.at_level(logging.WARNING):
            channel._enqueue_send(peer, _event("chat.final", content="done"))
            operation.complete()

        assert buffer.stop_reason == ""
        assert buffer.qsize() == 0
        assert operation.pending_deliveries == 0
        assert operation.result == ("incomplete", "connection_closed")
        # A normal shutdown is not an overload, so nothing is logged as one.
        assert "outbound buffer stopped" not in caplog.text
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_unsent_trailing_frame_is_settled_when_the_drain_time_runs_out(monkeypatch, caplog):
    from agent_gateway.channel_manager.web import web_connect

    monkeypatch.setattr(web_connect, "_OUTBOUND_DRAIN_SECONDS", 0.1)
    channel = _channel()
    peer = _Peer(block=True)
    buffer = await _register(channel, peer, normal_events=3, reserve_events=0, reserve_bytes=0)
    operation = _Operation(peer)
    channel._track_request_trace(peer, operation)
    monkeypatch.setattr(telemetry, "current_request_trace", lambda: operation)
    first = {"type": "event", "event": "chat.delta", "payload": {"content": "a"}}
    trailing = _event("chat.final", content="done")
    later = {"type": "event", "event": "chat.reasoning", "payload": {"content": "b", "request_id": "other"}}
    try:
        channel._enqueue_send(peer, first)
        channel._enqueue_send(peer, trailing)
        # The producer is done; only the queued trailing frame still holds the operation open.
        operation.complete()
        # The writer is inside the first frame's send when the connection overloads.
        await asyncio.wait_for(peer.started.wait(), timeout=1)
        channel._enqueue_send(peer, later)
        channel._enqueue_send(peer, later)
        assert buffer.stop_reason == "normal_budget_exhausted"
        await asyncio.sleep(0.2)

        with caplog.at_level(logging.WARNING):
            peer.release.set()
            await _finish_writer(channel, peer)

        # The first frame ends after the drain limit, so the trailing frame of the same round is never sent.
        assert peer.sent == [first]
        assert operation.result == ("incomplete", "drain_timeout")
        assert operation.pending_deliveries == 0
        assert buffer.taken_events == 1
        assert buffer.unsent_events == 1
        # One frame of the round and one still queued were accepted but never sent.
        assert "unsent_events=2" in caplog.text
        assert peer.close_requests == [(1013, "Outbound queue normal_budget_exhausted")]
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_unsent_trailing_frame_counts_as_unsent_when_a_frame_times_out(monkeypatch, caplog):
    from agent_gateway.channel_manager.web import web_connect

    # Every write takes longer than the whole drain time, so the first frame is cut off.
    monkeypatch.setattr(web_connect, "_OUTBOUND_DRAIN_SECONDS", 0.4)
    channel = _channel()
    peer = _Peer(delay=0.6)
    buffer = await _register(channel, peer, normal_events=3, reserve_events=0, reserve_bytes=0)
    delta = {"type": "event", "event": "chat.delta", "payload": {"content": "a"}}
    final = _event("chat.final", content="done")
    try:
        channel._enqueue_send(peer, delta)
        channel._enqueue_send(peer, final)
        channel._enqueue_send(peer, delta)
        channel._enqueue_send(peer, delta)
        assert buffer.stop_reason == "normal_budget_exhausted"

        with caplog.at_level(logging.WARNING):
            await _finish_writer(channel, peer)

        # The first frame times out, so the trailing final of the same round is never attempted.
        # The timed-out frame was still taken for writing; the final is reported as unsent.
        assert peer.sent == []
        assert buffer.taken_events == 1
        assert buffer.unsent_events == 1
        assert "unsent_events=2" in caplog.text
        assert peer.close_requests == [(1013, "Outbound queue normal_budget_exhausted")]
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_rejections_after_overload_are_logged_once_per_interval(caplog):
    channel = _channel()
    peer = _Peer(block=True)
    await _register(channel, peer, normal_events=2)
    try:
        with caplog.at_level(logging.WARNING):
            for index in range(30):
                channel._enqueue_send(peer, _reasoning(index))

        assert caplog.text.count("outbound buffer stopped") == 1
        assert "reason=normal_budget_exhausted" in caplog.text
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_send_timeout_stops_the_connection(monkeypatch):
    channel = _channel()
    peer = _Peer(block=True)
    await _register(channel, peer)
    original = asyncio.wait_for

    async def short_wait_for(awaitable, timeout):
        return await original(awaitable, 0.05 if timeout == 10.0 else timeout)

    monkeypatch.setattr(base_ws_channel.asyncio, "wait_for", short_wait_for)
    try:
        channel._enqueue_send(peer, _reasoning(0))

        await _finish_writer(channel, peer)

        assert peer.close_requests == [(1013, "Outbound queue send_timeout")]
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_unserializable_frame_stops_the_connection():
    channel = _channel()
    peer = _Peer()
    buffer = await _register(channel, peer)
    try:
        channel._enqueue_send(peer, {"type": "event", "event": "chat.custom", "payload": {"value": object()}})

        assert buffer.stop_reason == "encode_failed"
        channel._enqueue_send(peer, _event("chat.final", content="done"))
        assert buffer.qsize() == 0

        await _finish_writer(channel, peer)

        assert peer.close_requests == [(1013, "Outbound queue encode_failed")]
        assert peer.sent == []
    finally:
        await channel._shutdown_all_writers()


@pytest.mark.asyncio
async def test_unregister_drains_a_stopped_buffer_without_the_flush_wait():
    channel = _channel()
    peer = _Peer(block=True)
    await _register(channel, peer, normal_events=1)
    channel._enqueue_send(peer, _reasoning(0))
    channel._enqueue_send(peer, _reasoning(1))

    peer.release.set()
    await asyncio.wait_for(channel.unregister_ws(peer), timeout=1)

    assert peer.events == ["chat.reasoning"]
    assert peer.close_requests == [(1013, "Outbound queue normal_budget_exhausted")]
    assert not channel._writers
    assert not channel._send_queues


@pytest.mark.asyncio
async def test_env_switch_restores_the_drop_on_full_queue(monkeypatch):
    monkeypatch.setenv("GATEWAY_WEB_OUTBOUND_FLOW_CONTROL", "0")
    channel = _channel()
    peer = _Peer()

    await channel.register_ws(peer, None)

    assert isinstance(channel._send_queues[peer._jiuwen_ws_id], asyncio.Queue)
    await channel.unregister_ws(peer)
