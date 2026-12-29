# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""定时任务执行会话的实时流：晚到的页面还能补上已经产生的结果。"""

from __future__ import annotations

import asyncio
import json
import logging
import traceback
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from starlette.responses import JSONResponse

from agent_gateway.cron.delivery.live_bus import CronLiveBus
from agent_gateway.cron.delivery.live_bus import _redis_timeout_kind
from agent_gateway.extensions.redis.redis_client import _block_pubsub_until_message


def _local_replay(monkeypatch):
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr("agent_gateway.cron.delivery.live_bus.time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: None)
    return CronLiveBus(replay_ttl_seconds=10), clock


def test_publish_stops_after_first_unexpired_deadline(monkeypatch) -> None:
    class CountingDeadlines(OrderedDict):
        visited = 0

        def items(self):
            for pair in super().items():
                self.visited += 1
                yield pair

    bus, clock = _local_replay(monkeypatch)
    for i in range(50):
        bus.publish(str(i), {"event": "chat.delta"})
    deadlines = CountingDeadlines(bus._replay_deadline)
    bus._replay_deadline = deadlines
    clock.now = 1
    for _ in range(10):
        bus.publish("0", {"event": "chat.delta"})
    assert deadlines.visited == 10
    assert len(deadlines) == 50


def test_replay_renewal_keeps_older_deadlines_reachable(monkeypatch) -> None:
    bus, clock = _local_replay(monkeypatch)
    first = {"event": "chat.delta", "payload": {"live_seq": 1}}
    last = {"event": "chat.final", "payload": {"live_seq": 2}}
    bus.publish("renewed", first)
    clock.now = 1
    bus.publish("idle-a", first)
    bus.publish("idle-b", first)
    clock.now = 5
    bus.publish("renewed", last)

    clock.now = 11
    assert bus.subscribe("idle-a").empty()
    assert "idle-b" not in bus._replay
    queue = bus.subscribe("renewed")
    assert queue.get_nowait() == {**first, "replay": True}
    assert queue.get_nowait() == {**last, "replay": True}
    assert queue.empty()


def test_replay_ttl_starts_at_last_unsubscribe_and_expires_seen_frames(monkeypatch) -> None:
    bus, clock = _local_replay(monkeypatch)
    frame = {"event": "chat.final", "payload": {"content": "done"}}
    bus.publish("run", frame)
    first = bus.subscribe("run")
    second = bus.subscribe("run", replay=False)
    bus.unsubscribe("run", first)

    clock.now = 20
    late = bus.subscribe("run")
    assert late.get_nowait() == {**frame, "replay": True}
    bus.unsubscribe("run", late)
    bus.unsubscribe("run", second)
    clock.now = 29
    bus.publish("other", frame)
    assert "run" in bus._replay

    clock.now = 30
    viewer = bus.subscribe("run")
    assert viewer.empty()
    bus.publish("run", frame)
    assert viewer.get_nowait() == frame


def test_clear_and_reuse_session_does_not_inherit_old_deadline(monkeypatch) -> None:
    bus, clock = _local_replay(monkeypatch)
    bus.publish("run", {"event": "chat.delta"})
    bus.clear_session("run")
    assert "run" not in bus._replay_deadline
    clock.now = 5
    bus.publish("run", {"event": "chat.final"})
    clock.now = 10
    queue = bus.subscribe("run")
    assert queue.get_nowait() == {"event": "chat.final", "replay": True}
    assert queue.empty()


def test_remote_only_live_window_expires_after_last_viewer_leaves(monkeypatch) -> None:
    from agent_gateway.cron.delivery.live_bus import _encode_wire

    bus, clock = _local_replay(monkeypatch)
    frame = {"event": "chat.final", "payload": {"live_seq": 1}}
    wire = _encode_wire(origin="other-pod", frame=frame)
    first = bus.subscribe("remote", replay=False)
    second = bus.subscribe("remote", replay=False)
    bus._consume_redis_bridge_message("remote", wire)
    assert first.get_nowait() == second.get_nowait() == frame
    bus.unsubscribe("remote", first)
    clock.now = 20
    bus.subscribe("other", replay=False)
    bus._consume_redis_bridge_message("remote", wire)
    assert second.empty()
    bus.unsubscribe("remote", second)

    clock.now = 29
    early = bus.subscribe("remote", replay=False)
    bus._consume_redis_bridge_message("remote", wire)
    assert early.empty()
    bus.unsubscribe("remote", early)
    clock.now = 39
    late = bus.subscribe("remote", replay=False)
    bus._consume_redis_bridge_message("remote", wire)
    assert late.get_nowait() == frame


def test_live_window_evicts_oldest_distinct_frame_for_all_viewers() -> None:
    bus = CronLiveBus(replay_size=1)
    sid = "cron_fifo"
    viewers = [bus.subscribe(sid, replay=False) for _ in range(2)]
    frames = [
        {"event": "chat.delta", "payload": {"live_seq": seq, "content": "same token"}}
        for seq in range(bus._seen_size + 1)
    ]

    for frame in frames[:-1]:
        bus.publish(sid, frame)
    bus.publish(sid, frames[0])  # Still in the window; a duplicate must not refresh its position.
    bus.publish(sid, frames[-1])
    bus.publish(sid, frames[1])  # Still remembered.
    bus.publish(sid, frames[0])  # Evicted; deliver again.

    for queue in viewers:
        assert [queue.get_nowait() for _ in range(queue.qsize())] == [*frames, frames[0]]
        bus.unsubscribe(sid, queue)


def test_late_subscriber_replays_cron_final() -> None:
    async def _run() -> None:
        bus = CronLiveBus()
        sid = "__cron___1a1640a452f_40c17fbf6426"
        bus.publish(sid, {"event": "chat.final", "payload": {"content": "你好", "session_id": sid}})
        queue = bus.subscribe(sid, replay=True)
        frame = await asyncio.wait_for(queue.get(), timeout=1)
        bus.unsubscribe(sid, queue)
        assert frame["event"] == "chat.final"
        assert frame["payload"]["content"] == "你好"
        assert frame["replay"] is True

    asyncio.run(_run())


def test_resubscribe_replays_terminal_frame_seen_by_previous_viewer() -> None:
    """上个订阅者已收过终态帧，重订阅仍要拿到回放。

    会话级去重只该挡住「同一批订阅者的重复投递」。若回放也被它挡住，
    effect 重建 / 导航竞态下终态帧就会丢，前端「任务执行 Xs」再也停不下来。
    """

    async def _run() -> None:
        bus = CronLiveBus()
        sid = "__cron___1a1640a452f_resubscribe"
        first = bus.subscribe(sid, replay=False)
        try:
            bus.publish(
                sid,
                {
                    "event": "chat.processing_status",
                    "payload": {"is_processing": False, "live_seq": 7, "session_id": sid},
                },
            )
            delivered = await asyncio.wait_for(first.get(), timeout=1)
            assert delivered["event"] == "chat.processing_status"
        finally:
            bus.unsubscribe(sid, first)

        second = bus.subscribe(sid, replay=True)
        try:
            replayed = await asyncio.wait_for(second.get(), timeout=1)
        finally:
            bus.unsubscribe(sid, second)
        assert replayed["event"] == "chat.processing_status"
        assert replayed["payload"]["is_processing"] is False
        assert replayed["replay"] is True

    asyncio.run(_run())


def test_http_stream_marks_replay_but_not_new_frames(monkeypatch) -> None:
    from agent_gateway.channel_manager.web.web_http_routes import register_web_http_api_routes

    async def _run() -> None:
        bus = CronLiveBus()
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: None)
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus.cron_live_bus", bus)
        lookup = AsyncMock(return_value=JSONResponse({"ok": True, "data": {"cron_id": "job"}}))
        monkeypatch.setitem(register_web_http_api_routes.__globals__, "_unary", lookup)
        app = FastAPI()
        channel = object()
        register_web_http_api_routes(app, channel, enterprise=True)
        endpoint = next(route.endpoint for route in app.routes if route.path == "/api/v1/sessions/{session_id}/live")
        sid = "cron_http_replay_marker"
        bus.publish(sid, {"event": "chat.delta", "payload": {"content": "old", "live_seq": 1}})
        request = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
        response = await endpoint(sid, request)
        assert response.status_code == 200
        lookup.assert_awaited_once_with(request, channel, "session.get_metadata", {"session_id": sid})
        try:
            replay = await anext(response.body_iterator)
            assert '"live_replay": true' in replay
            bus.publish(sid, {"event": "chat.final", "payload": {"content": "new", "live_seq": 2}})
            live = await anext(response.body_iterator)
            assert '"live_replay": false' in live
        finally:
            await response.body_iterator.aclose()
            bus.clear_session(sid)

    asyncio.run(_run())


def test_replay_marker_does_not_leak_into_live_fanout_or_stored_frames() -> None:
    async def _run() -> None:
        bus = CronLiveBus()
        sid = "cron_replay_marker"
        first = {"event": "chat.delta", "payload": {"content": "first", "live_seq": 1}}
        bus.publish(sid, first)
        queue = bus.subscribe(sid)
        assert (await queue.get())["replay"] is True
        assert "replay" not in first
        second = {"event": "chat.final", "payload": {"content": "done", "live_seq": 2}}
        bus.publish(sid, second)
        assert await queue.get() == second
        assert "replay" not in second
        bus.unsubscribe(sid, queue)
        bus.clear_session(sid)

    asyncio.run(_run())


def test_redis_backlog_also_marks_replayed_frames(monkeypatch) -> None:
    from agent_gateway.cron.delivery.live_bus import _encode_wire

    async def _run() -> None:
        frame = {"event": "chat.final", "payload": {"content": "remote answer", "live_seq": 7}}
        client = AsyncMock()
        client.lrange.return_value = [_encode_wire(origin="other-pod", frame=frame)]
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)
        bus = CronLiveBus()
        monkeypatch.setattr(bus, "_ensure_redis_bridge", AsyncMock())
        sid = "cron_remote_replay"
        queue = bus.subscribe(sid)
        assert await asyncio.wait_for(queue.get(), timeout=1) == {**frame, "replay": True}
        bus.unsubscribe(sid, queue)
        assert sid in bus._replay_deadline

    asyncio.run(_run())


def test_unsubscribe_cancels_only_its_own_inflight_redis_replay(monkeypatch) -> None:
    from agent_gateway.cron.delivery.live_bus import _encode_wire

    async def _run() -> None:
        reading = asyncio.Queue()
        release = asyncio.Event()
        frame = {"event": "chat.final", "payload": {"live_seq": 1}}

        async def backlog(*args):
            reading.put_nowait(asyncio.current_task())
            await release.wait()
            return [_encode_wire(origin="other-pod", frame=frame)]

        client = SimpleNamespace(lrange=backlog)
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)
        bus = CronLiveBus()
        monkeypatch.setattr(bus, "_ensure_redis_bridge", AsyncMock())
        first = bus.subscribe("shared")
        first_read = await asyncio.wait_for(reading.get(), timeout=1)
        second = bus.subscribe("shared")
        second_read = await asyncio.wait_for(reading.get(), timeout=1)
        try:
            bus.unsubscribe("shared", first)
            bus.unsubscribe("shared", first)
            assert first_read.cancelling() == 1
            assert not second_read.cancelling()
            release.set()
            await asyncio.gather(first_read, second_read, return_exceptions=True)
            assert first_read.cancelled() and first.empty()
            assert second.get_nowait() == {**frame, "replay": True}
            assert second.empty()
            assert not bus._pending_replays
        finally:
            release.set()
            bus.unsubscribe("shared", second)
            await asyncio.gather(first_read, second_read, return_exceptions=True)

    asyncio.run(_run())


def test_immediate_unsubscribe_skips_unstarted_redis_read(monkeypatch) -> None:
    async def _run() -> None:
        client = AsyncMock()
        client.lrange.return_value = []
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)
        bus = CronLiveBus()
        monkeypatch.setattr(bus, "_ensure_redis_bridge", AsyncMock())
        queue = bus.subscribe("run")
        bus.unsubscribe("run", queue)
        turn = asyncio.Event()
        asyncio.get_running_loop().call_soon(turn.set)
        await turn.wait()
        client.lrange.assert_not_awaited()
        assert not bus._pending_replays

    asyncio.run(_run())


def test_late_redis_replay_cannot_mark_a_replacement_viewers_frame_seen(monkeypatch) -> None:
    from agent_gateway.cron.delivery.live_bus import _encode_wire

    async def _run() -> None:
        frame = {"event": "chat.final", "payload": {"live_seq": 1}}
        wire = _encode_wire(origin="other-pod", frame=frame)
        reading = asyncio.get_running_loop().create_future()
        release = asyncio.Event()

        async def backlog(*args):
            reading.set_result(asyncio.current_task())
            try:
                await release.wait()
            except asyncio.CancelledError:
                # Even a client that returns a result despite cancellation must be fenced.
                await release.wait()
            return [wire]

        client = SimpleNamespace(lrange=backlog)
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)
        bus = CronLiveBus()
        monkeypatch.setattr(bus, "_ensure_redis_bridge", AsyncMock())
        sid = "remote"
        old = bus.subscribe(sid)
        replay = await asyncio.wait_for(reading, timeout=1)
        bus.unsubscribe(sid, old)
        current = bus.subscribe(sid, replay=False)
        release.set()
        await asyncio.wait_for(replay, timeout=1)
        bus._consume_redis_bridge_message(sid, wire)
        assert old.empty()
        assert current.get_nowait() == frame
        bus.unsubscribe(sid, current)

    asyncio.run(_run())


def test_redis_fallback_does_not_requeue_live_frames(monkeypatch) -> None:
    """Redis 回放失败时不能把订阅后已实时投递的帧再补一遍。"""

    from agent_gateway.cron.delivery.live_bus import _frame_fingerprint

    async def _run() -> None:
        client = AsyncMock()
        client.lrange.side_effect = RuntimeError("redis down")
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)
        bus = CronLiveBus()
        sid = "cron_redis_fallback"
        replayed = {"event": "chat.final", "payload": {"content": "old", "live_seq": 1}}
        live = {"event": "chat.delta", "payload": {"content": "new", "live_seq": 2}}
        queue = asyncio.Queue()
        # 订阅时同步回放与订阅后的实时投递已经入队。
        await queue.put({**replayed, "replay": True})
        await queue.put(live)

        await bus._redis_replay_into(sid, queue, {_frame_fingerprint(replayed)})

        assert queue.qsize() == 2
        assert await queue.get() == {**replayed, "replay": True}
        assert await queue.get() == live
        assert queue.empty()

    asyncio.run(_run())


def test_redis_replay_skips_frames_already_live_delivered(monkeypatch) -> None:
    """订阅建立后、Redis 列表读完前实时投递的帧不能再带 replay 标记补一遍。"""

    from agent_gateway.cron.delivery.live_bus import _encode_wire

    async def _run() -> None:
        frame = {"event": "chat.delta", "payload": {"content": "live", "live_seq": 3}}
        remote = {"event": "chat.final", "payload": {"content": "done", "live_seq": 4}}
        release = asyncio.Event()

        async def backlog(*args):
            await release.wait()
            return [_encode_wire(origin="other-pod", frame=item) for item in (frame, remote)]

        client = AsyncMock()
        client.lrange.side_effect = backlog
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)
        bus = CronLiveBus()
        monkeypatch.setattr(bus, "_ensure_redis_bridge", AsyncMock())
        sid = "cron_replay_double_delivery"
        queue = bus.subscribe(sid)
        try:
            bus.publish(sid, frame)
            assert queue.get_nowait() == frame
            release.set()
            assert await asyncio.wait_for(queue.get(), timeout=1) == {**remote, "replay": True}
            assert queue.empty()
            await asyncio.sleep(0)  # Let the replay task's completion callback run.
            assert queue not in bus._pending_replays
        finally:
            bus.unsubscribe(sid, queue)

    asyncio.run(_run())


def test_redis_replay_still_delivers_frames_seen_by_previous_queue(monkeypatch) -> None:
    """上个订阅者已收过的帧仍要回放：per-queue 去重不能退化成会话级去重。"""

    from agent_gateway.cron.delivery.live_bus import _encode_wire

    async def _run() -> None:
        frame = {"event": "chat.final", "payload": {"content": "done", "live_seq": 9}}
        client = AsyncMock()
        client.lrange.return_value = [_encode_wire(origin="other-pod", frame=frame)]
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)
        bus = CronLiveBus()
        sid = "cron_replay_previous_queue"
        first: asyncio.Queue = asyncio.Queue()
        bus._subscribers[sid] = {first}
        bus.publish(sid, frame)
        assert await first.get() == frame
        bus.unsubscribe(sid, first)

        second: asyncio.Queue = asyncio.Queue()
        bus._subscribers[sid] = {second}
        await bus._redis_replay_into(sid, second, set())

        assert await asyncio.wait_for(second.get(), timeout=1) == {**frame, "replay": True}
        bus.unsubscribe(sid, second)

    asyncio.run(_run())


async def _wait_for_publisher(bus: CronLiveBus) -> None:
    worker = bus._redis_pub_worker
    assert worker is not None
    await asyncio.wait_for(worker, timeout=2)


def test_redis_publisher_restarts_on_a_new_event_loop(monkeypatch) -> None:
    bus = CronLiveBus()
    client = AsyncMock()
    monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)

    async def _run(index: int) -> None:
        bus.publish("run", {"event": "chat.delta", "payload": {"i": index}})
        bus.clear_session("run")
        await _wait_for_publisher(bus)
        assert bus._redis_pub_worker is None

    asyncio.run(_run(1))
    asyncio.run(_run(2))
    assert [call[0] for call in client.method_calls] == ["push_trim_expire_publish", "delete"] * 2
    writes = client.push_trim_expire_publish.await_args_list
    assert [json.loads(call.kwargs["message"])["f"]["payload"]["i"] for call in writes] == [1, 2]


def test_redis_publisher_keeps_latest_pending_operations(monkeypatch) -> None:
    async def _run() -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        client = AsyncMock()

        async def _push(**kwargs):
            started.set()
            await release.wait()

        client.push_trim_expire_publish.side_effect = _push
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)
        bus = CronLiveBus(redis_pub_queue_size=2)
        # Finish a previous batch just before the next one starts. Its delayed
        # completion callback must not release the new, still blocked worker.
        bus.clear_session("previous")
        await asyncio.sleep(0)
        bus.publish("run", {"event": "first"})
        worker = bus._redis_pub_worker
        await asyncio.wait_for(started.wait(), timeout=1)
        bus.publish("run", {"event": "discarded"})
        bus.publish("run", {"event": "latest"})
        bus.clear_session("run")
        assert bus._redis_pub_worker is worker
        release.set()
        await _wait_for_publisher(bus)

        writes = client.push_trim_expire_publish.await_args_list
        assert [json.loads(call.kwargs["message"])["f"]["event"] for call in writes] == ["first", "latest"]
        assert [call[0] for call in client.method_calls] == [
            "delete", "push_trim_expire_publish", "push_trim_expire_publish", "delete",
        ]

    asyncio.run(_run())


def test_redis_publisher_resumes_pending_clear_after_cancellation(monkeypatch) -> None:
    bus = CronLiveBus()
    client = AsyncMock()
    monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)

    async def _interrupt() -> None:
        started = asyncio.Event()

        async def _push(**kwargs):
            started.set()
            await asyncio.Event().wait()

        client.push_trim_expire_publish.side_effect = _push
        bus.publish("run", {"event": "interrupted"})
        bus.clear_session("run")
        await asyncio.wait_for(started.wait(), timeout=1)
        # asyncio.run cancels the in-flight write as the first loop closes.

    async def _resume() -> None:
        client.push_trim_expire_publish.side_effect = None
        bus.publish("run", {"event": "next"})
        await _wait_for_publisher(bus)

    asyncio.run(_interrupt())
    asyncio.run(_resume())
    assert [call[0] for call in client.method_calls] == [
        "push_trim_expire_publish", "delete", "push_trim_expire_publish",
    ]


def test_redis_publisher_continues_after_unencodable_frame(monkeypatch) -> None:
    async def _run() -> None:
        client = AsyncMock()
        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: client)
        bus = CronLiveBus()
        bus.publish("run", {"event": "invalid", "payload": {"value": object()}})
        bus.publish("run", {"event": "valid"})
        bus.clear_session("run")
        await _wait_for_publisher(bus)
        client.push_trim_expire_publish.assert_awaited_once()
        client.delete.assert_awaited_once()

    asyncio.run(_run())


def test_redis_publish_is_serialized_under_burst(monkeypatch) -> None:
    """密集 publish 不得并发借多个 Redis 连接（否则 pool=10 会 MaxConnectionsError）。"""

    async def _run() -> None:
        bus = CronLiveBus()
        in_flight = 0
        max_in_flight = 0
        calls = 0

        class _FakeRedis:
            async def push_trim_expire_publish(self, **_kwargs):
                nonlocal in_flight, max_in_flight, calls
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                calls += 1
                await asyncio.sleep(0)
                in_flight -= 1

        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: _FakeRedis())
        sid = "__cron___burst_serialize"
        for i in range(20):
            bus.publish(sid, {"event": "chat.delta", "payload": {"i": i, "session_id": sid}})

        await _wait_for_publisher(bus)
        assert calls == 20
        assert max_in_flight == 1
        assert in_flight == 0

    asyncio.run(_run())


def test_redis_clear_waits_behind_queued_publishes(monkeypatch) -> None:
    """clear_session 必须排在已入队写帧之后，避免删键后被积压帧写回。"""

    async def _run() -> None:
        bus = CronLiveBus()
        order: list[str] = []

        class _FakeRedis:
            async def push_trim_expire_publish(self, **_kwargs):
                order.append("publish")
                await asyncio.sleep(0)

            async def delete(self, _key):
                order.append("delete")

        monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: _FakeRedis())
        sid = "__cron___clear_after_publish"
        for i in range(3):
            bus.publish(sid, {"event": "chat.delta", "payload": {"i": i, "session_id": sid}})
        bus.clear_session(sid)

        await _wait_for_publisher(bus)
        assert order == ["publish", "publish", "publish", "delete"]

    asyncio.run(_run())


def test_pubsub_read_uses_bounded_idle_timeout() -> None:
    class _Conn:
        socket_timeout = 10.0

    class _Pubsub:
        connection = _Conn()

    pubsub = _Pubsub()
    restore = _block_pubsub_until_message(pubsub, idle_timeout=45)
    assert pubsub.connection.socket_timeout == 45.0
    assert restore is not None
    restore()
    assert pubsub.connection.socket_timeout == 10.0
    assert _block_pubsub_until_message(object()) is None
    # idle 下限 30s，避免又套回普通命令的短超时
    restore_floor = _block_pubsub_until_message(pubsub, idle_timeout=5)
    assert pubsub.connection.socket_timeout == 30.0
    assert restore_floor is not None
    restore_floor()
    assert pubsub.connection.socket_timeout == 10.0


def test_redis_timeout_kind_distinguishes_idle_and_connect() -> None:
    from redis.exceptions import TimeoutError as RedisTimeoutError

    assert _redis_timeout_kind(RedisTimeoutError("Timeout reading from redis")) == "idle"
    assert _redis_timeout_kind(RedisTimeoutError("Timeout connecting to server")) == "connect"
    assert _redis_timeout_kind(RuntimeError("boom")) is None
    try:
        raise TimeoutError("built-in")
    except TimeoutError as builtin_exc:
        assert _redis_timeout_kind(builtin_exc) is None


def test_redis_bridge_idle_timeout_is_not_a_failure(caplog) -> None:
    """频道安静触发的读超时不是 Redis 故障，不能打警告、也不能越等越久。"""
    from redis.exceptions import TimeoutError as RedisTimeoutError

    async def _run() -> None:
        bus = CronLiveBus()
        sid = "__cron___idle_timeout"
        calls = {"n": 0}

        class _Client:
            def subscribe(self, _channel: str):
                async def _gen():
                    calls["n"] += 1
                    if calls["n"] == 1:
                        raise RedisTimeoutError("Timeout reading from redis")
                    yield json.dumps(
                        {
                            "o": "other-pod",
                            "f": {
                                "event": "chat.delta",
                                "payload": {"content": "还在", "live_seq": 1},
                            },
                        },
                        ensure_ascii=False,
                    )
                    await asyncio.Event().wait()

                return _gen()

        import agent_gateway.cron.delivery.live_bus as live_bus_mod

        original = live_bus_mod._redis_client
        live_bus_mod._redis_client = lambda: _Client()
        queue = bus.subscribe(sid, replay=False)
        try:
            frame = await asyncio.wait_for(queue.get(), timeout=1)
            assert frame["payload"]["content"] == "还在"
            assert calls["n"] >= 2
        finally:
            bus.unsubscribe(sid, queue)
            live_bus_mod._redis_client = original
            await asyncio.sleep(0)

    with caplog.at_level("WARNING", logger="agent_gateway.cron.delivery.live_bus"):
        asyncio.run(_run())
    assert not any("redis bridge error" in r.message for r in caplog.records)


def test_redis_bridge_connect_timeout_backs_off_and_warns(caplog) -> None:
    """连接超时不能当 idle：要退避，连续失败后仍打 warning。"""
    from redis.exceptions import TimeoutError as RedisTimeoutError

    async def _run() -> None:
        bus = CronLiveBus()
        sid = "__cron___connect_timeout"
        calls = {"n": 0}
        slept: list[float] = []

        class _Client:
            def subscribe(self, _channel: str):
                async def _gen():
                    calls["n"] += 1
                    if False:  # 保持 async generator，供 async for 使用
                        yield ""
                    raise RedisTimeoutError("Timeout connecting to server")

                return _gen()

        import agent_gateway.cron.delivery.live_bus as live_bus_mod

        original = live_bus_mod._redis_client
        original_sleep = asyncio.sleep

        async def _track_sleep(delay: float, result=None):
            slept.append(float(delay))
            if delay > 0:
                await original_sleep(0)
            return result

        live_bus_mod._redis_client = lambda: _Client()
        asyncio.sleep = _track_sleep  # type: ignore[assignment]
        queue = bus.subscribe(sid, replay=False)
        try:
            for _ in range(80):
                if calls["n"] >= 3 and any(x >= 0.5 for x in slept):
                    break
                await original_sleep(0.02)
            assert calls["n"] >= 3
            assert any(x >= 0.5 for x in slept)
        finally:
            bus.unsubscribe(sid, queue)
            live_bus_mod._redis_client = original
            asyncio.sleep = original_sleep
            await original_sleep(0)

    with caplog.at_level("DEBUG", logger="agent_gateway.cron.delivery.live_bus"):
        asyncio.run(_run())
    assert any("redis bridge error" in r.message for r in caplog.records)


def test_redis_bridge_error_log_carries_the_handled_exception(monkeypatch, caplog) -> None:
    """告警在独立协程里发出，堆栈必须显式传入，不能依赖调用方 except 的异常状态。"""
    from redis.exceptions import TimeoutError as RedisTimeoutError

    async def _run() -> list[BaseException]:
        async def _no_sleep(_delay: float, result=None):
            return result

        monkeypatch.setattr(asyncio, "sleep", _no_sleep)
        failures = [RuntimeError("redis down"), RedisTimeoutError("Timeout connecting to server")]
        await CronLiveBus._handle_redis_bridge_error("sid-1", failures[0], backoff=0.5, connect_fail_streak=0)
        await CronLiveBus._handle_redis_bridge_error("sid-2", failures[1], backoff=0.5, connect_fail_streak=2)
        return failures

    with caplog.at_level("WARNING", logger="agent_gateway.cron.delivery.live_bus"):
        failures = asyncio.run(_run())
    records = [r for r in caplog.records if "redis bridge error" in r.message]
    # 日志脱敏工厂会把堆栈渲染进 exc_text 并清空 exc_info，因此断言最终输出而不是 exc_info。
    rendered = [logging.Formatter("%(message)s").format(record) for record in records]
    expected = ["".join(traceback.format_exception_only(failure)).strip() for failure in failures]
    assert [text.splitlines()[-1] for text in rendered] == expected
