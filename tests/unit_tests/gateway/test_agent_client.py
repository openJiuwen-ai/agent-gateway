import asyncio
import json
import logging

import pytest
from websockets.exceptions import ConnectionClosedError

from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from e2a.gateway_normalize import e2a_from_agent_fields
from e2a.wire_codec import (
    encode_agent_chunk_for_wire,
    encode_agent_response_for_wire,
    parse_agent_server_wire_chunk,
)
from e2a.agent_models import AgentResponse, AgentResponseChunk
from agent_gateway.common.ws_limits import AGENT_WS_MAX_MESSAGE_BYTES
from agent_gateway.routing import agent_client
from agent_gateway.southbound.data.websocket import (
    AgentServerUnaryTimeout,
    DuplicateRequestIdError,
    RequestNotSentError,
    WebSocketConnection,
)

# 复用 request_id 两个测试的外层安全超时。请求自身的超时（0.05s/0.2s）由
# send_request 内部控制；外层只兜底防挂死。CI 以 xdist 并行跑全量 UT 时事件
# 循环会被严重拖慢（曾观测到内层 0.2s 定时器延迟 >1s 才触发），1s 的旧值
# 会把挂起保护误触发成 TimeoutError，故放宽到 5s（内部超时的 25 倍）。
_OUTER_WAIT_TIMEOUT = 5.0


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent_payloads: list[dict] = []

    async def send(self, data: str) -> None:
        self.sent_payloads.append(data)


class ClosingSendWebSocket:
    async def send(self, data: str) -> None:
        raise ConnectionClosedError(None, None)


class ClosingRecvWebSocket:
    def __init__(self) -> None:
        self.recv_calls = 0

    async def recv(self) -> str:
        self.recv_calls += 1
        raise ConnectionClosedError(None, None)


class AckThenHangWebSocket:
    """首次 recv 返回 connection.ack 事件帧，之后挂起（模拟 ack 迟到但连接保持）。"""

    def __init__(self) -> None:
        self.recv_calls = 0

    async def recv(self) -> str:
        self.recv_calls += 1
        if self.recv_calls == 1:
            return json.dumps({"type": "event", "event": "connection.ack", "params": {}})
        await asyncio.Event().wait()  # 挂起，模拟连接保持


class PushFramesWebSocket:
    def __init__(self) -> None:
        self.frames: asyncio.Queue[str] = asyncio.Queue()
        self.read_both = asyncio.Event()
        self.read_count = 0

    async def recv(self) -> str:
        frame = await self.frames.get()
        self.read_count += 1
        if self.read_count == 2:
            self.read_both.set()
        return frame

    async def close(self) -> None:
        pass

    def enqueue_push(self, index: int) -> None:
        self.frames.put_nowait(json.dumps({
            "index": index, "request_id": f"request-{index}",
            "body": {"turn_request_id": "shared-turn"},
            "metadata": {E2A_WIRE_SERVER_PUSH_KEY: True},
        }))


class AgentClientHarness(WebSocketConnection):
    def set_ws_for_test(self, ws) -> None:
        self._ws = ws

    def set_uri_for_test(self, uri: str) -> None:
        self._uri = uri

    def set_running_for_test(self, running: bool) -> None:
        self._running = running

    def set_server_ready_for_test(self, ready: bool) -> None:
        self._server_ready = ready

    def get_server_ready_for_test(self) -> bool:
        return self._server_ready

    def is_running_for_test(self) -> bool:
        return self._running

    def get_ws_for_test(self):
        return self._ws

    def has_message_queue_for_test(self, request_id: str) -> bool:
        return request_id in self._message_queues

    def get_message_queue_for_test(self, request_id: str):
        return self._message_queues[request_id]

    def set_message_queue_for_test(self, request_id: str, queue) -> None:
        self._message_queues[request_id] = queue

    async def run_message_receiver_loop_for_test(self) -> None:
        await self._message_receiver_loop(self._connection_generation)

    async def stop_receiver_after_fatal_error_for_test(self, exc: BaseException) -> None:
        await self._stop_receiver_after_fatal_error(exc, self._connection_generation)

    def get_disconnect_tasks_for_test(self) -> set[asyncio.Task]:
        return self._disconnect_tasks


class ReconnectingAgentClientHarness(AgentClientHarness):
    def __init__(self) -> None:
        super().__init__()
        self.connect_calls: list[str] = []
        self.reconnected_ws = FakeWebSocket()

    async def connect(self, uri: str, extra_headers=None) -> None:
        self.connect_calls.append(uri)
        self._uri = uri
        self._ws = self.reconnected_ws
        self._server_ready = True


def test_agent_client_uses_shared_websocket_limit():
    assert not hasattr(agent_client, "_WS_MAX_SIZE")
    assert agent_client.AGENT_WS_MAX_MESSAGE_BYTES == AGENT_WS_MAX_MESSAGE_BYTES


@pytest.mark.asyncio
async def test_disconnect_waits_for_owned_disconnect_callback() -> None:
    client = AgentClientHarness()
    client.set_ws_for_test(PushFramesWebSocket())
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def on_disconnect(_exc: BaseException) -> None:
        started.set()
        await release.wait()
        finished.set()

    client.set_disconnect_handler(on_disconnect)
    await client.stop_receiver_after_fatal_error_for_test(
        ConnectionClosedError(None, None),
    )
    await started.wait()
    callback = next(iter(client.get_disconnect_tasks_for_test()))

    disconnect = asyncio.create_task(client.disconnect())
    await asyncio.sleep(0)
    assert not disconnect.done()

    release.set()
    await disconnect
    assert callback.done()
    assert finished.is_set()


@pytest.mark.asyncio
async def test_disconnect_skips_finished_callback_before_its_done_callback_runs(monkeypatch):
    from unittest.mock import Mock
    from agent_gateway.southbound.data import websocket

    client = AgentClientHarness()
    client.set_ws_for_test(PushFramesWebSocket())
    finished = asyncio.Event()

    async def notify(_exc):
        finished.set()

    client.set_disconnect_handler(notify)
    await client.stop_receiver_after_fatal_error_for_test(ConnectionClosedError(None, None))
    await finished.wait()
    callback = next(iter(client.get_disconnect_tasks_for_test()))
    assert callback.done()

    # An eager gather over finished tasks can spin without yielding to discard().
    def gather(*tasks, **kwargs):
        assert callback not in tasks
        return asyncio.gather(*tasks, **kwargs)

    monkeypatch.setattr(websocket, "asyncio", Mock(wraps=asyncio, gather=gather))
    await client.disconnect()
    await asyncio.sleep(0)
    assert not client.get_disconnect_tasks_for_test()


@pytest.mark.asyncio
async def test_disconnect_handler_can_disconnect_without_waiting_for_itself() -> None:
    client = AgentClientHarness()
    client.set_ws_for_test(PushFramesWebSocket())
    started = asyncio.Event()
    finished = asyncio.Event()

    async def on_disconnect(_exc: BaseException) -> None:
        started.set()
        await client.disconnect()
        finished.set()

    client.set_disconnect_handler(on_disconnect)
    await client.stop_receiver_after_fatal_error_for_test(
        ConnectionClosedError(None, None),
    )
    await started.wait()
    await asyncio.wait_for(finished.wait(), timeout=1)


@pytest.mark.asyncio
async def test_cancelling_disconnect_does_not_cancel_disconnect_callback() -> None:
    client = AgentClientHarness()
    client.set_ws_for_test(PushFramesWebSocket())
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def on_disconnect(_exc: BaseException) -> None:
        started.set()
        await release.wait()
        finished.set()

    client.set_disconnect_handler(on_disconnect)
    await client.stop_receiver_after_fatal_error_for_test(
        ConnectionClosedError(None, None),
    )
    await started.wait()
    callback = next(iter(client.get_disconnect_tasks_for_test()))

    disconnect = asyncio.create_task(client.disconnect())
    await asyncio.sleep(0)
    disconnect.cancel()
    with pytest.raises(asyncio.CancelledError):
        await disconnect
    assert not callback.cancelled()

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("second_request_id", "final_is_complete", "second_event_type"),
    [
        ("cross-session-turn", False, "chat.final"),
        ("interaction-1", False, "chat.final"),
        ("cross-session-turn", True, "chat.final"),
        ("interaction-1", True, "chat.final"),
        ("interaction-1", True, "chat.error"),
    ],
)
async def test_server_push_frames_keep_wire_order_when_first_handler_waits(
    second_request_id, final_is_complete, second_event_type
):
    client = AgentClientHarness()
    ws = PushFramesWebSocket()
    client.set_ws_for_test(ws)
    client.set_running_for_test(True)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    both_handled = asyncio.Event()
    unrelated_push_handled = asyncio.Event()
    handled: list[int] = []
    request_queue: asyncio.Queue[dict] = asyncio.Queue()
    client.set_message_queue_for_test("foreground-turn", request_queue)
    visible_text = ""

    async def on_push(frame: dict) -> None:
        nonlocal visible_text
        index = frame["index"]
        if index == 2:
            unrelated_push_handled.set()
            return
        if index == 0:
            first_started.set()
            await release_first.wait()
        payload = parse_agent_server_wire_chunk(frame).payload
        assert payload["turn_request_id"] == "cross-session-turn"
        assert payload["cross_session"]["message_id"] == "sm-1"
        if payload["event_type"] == "chat.delta":
            visible_text += payload["content"]
        else:
            visible_text = payload["content"]
        handled.append(index)
        if len(handled) == 2:
            both_handled.set()

    client.set_server_push_handler(on_push)
    for index in (0, 1):
        request_id = "cross-session-turn" if index == 0 else second_request_id
        wire = encode_agent_chunk_for_wire(
            AgentResponseChunk(
                request_id=request_id,
                channel_id="web",
                payload={
                    "event_type": "chat.delta" if index == 0 else second_event_type,
                    "turn_request_id": "cross-session-turn",
                    "message_origin": "cross_session_agent",
                    "session_message_id": "sm-1",
                    "cross_session": {"message_id": "sm-1", "source_session_id": "source-1"},
                    "content": "杭州今日天气",
                },
                is_complete=index == 1 and final_is_complete,
            ),
            response_id=request_id,
            sequence=index,
        )
        wire["index"] = index
        wire["metadata"][E2A_WIRE_SERVER_PUSH_KEY] = True
        ws.frames.put_nowait(json.dumps(wire))
    ws.frames.put_nowait(json.dumps({
        "index": 2,
        "request_id": "unrelated-push",
        "metadata": {E2A_WIRE_SERVER_PUSH_KEY: True},
    }))
    ws.frames.put_nowait(json.dumps({"request_id": "foreground-turn"}))

    receiver = asyncio.create_task(client.run_message_receiver_loop_for_test())
    try:
        await asyncio.wait_for(first_started.wait(), 1)
        await asyncio.wait_for(ws.read_both.wait(), 1)
        await asyncio.wait_for(unrelated_push_handled.wait(), 1)
        assert (await asyncio.wait_for(request_queue.get(), 1))["request_id"] == "foreground-turn"
        await asyncio.sleep(0)
        assert handled == []
        release_first.set()
        await asyncio.wait_for(both_handled.wait(), 1)
        assert handled == [0, 1]
        assert visible_text == "杭州今日天气"
    finally:
        release_first.set()
        receiver.cancel()
        await receiver
        await client.disconnect()


@pytest.fixture
async def push_receiver():
    client = AgentClientHarness()
    ws = PushFramesWebSocket()
    client.set_ws_for_test(ws)
    client.set_running_for_test(True)
    receiver = asyncio.create_task(client.run_message_receiver_loop_for_test())
    try:
        yield client, ws
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        await client.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["stop_push", "disconnect"])
async def test_stopping_push_drains_previous_frame_before_tail_starts(push_receiver, stop):
    client, ws = push_receiver
    first = asyncio.get_running_loop().create_future()
    release = asyncio.Event()
    handled = []

    async def slow_handler(frame):
        handled.append(frame["index"])
        if frame["index"] == 1:
            first.set_result(asyncio.current_task())
            await release.wait()

    client.set_server_push_handler(slow_handler)
    ws.enqueue_push(1)
    ws.enqueue_push(2)
    try:
        async with asyncio.timeout(_OUTER_WAIT_TIMEOUT):
            # recv() wakes us before the second delivery task starts waiting on the first.
            await ws.read_both.wait()
            running = await first
            await getattr(client, stop)()
            assert running.cancelled()
            assert handled == [1]
            if stop == "stop_push":
                resumed = asyncio.Queue()
                client.set_server_push_handler(resumed.put)
                ws.enqueue_push(3)
                assert (await resumed.get())["index"] == 3
    finally:
        release.set()


@pytest.mark.asyncio
async def test_new_push_does_not_wait_on_already_cancelled_handler(push_receiver):
    client, ws = push_receiver
    handled = asyncio.Queue()

    async def on_push(frame):
        if frame["index"] == 1:
            # The receiver wakes before the cancelled task's done callbacks.
            ws.enqueue_push(2)
            raise asyncio.CancelledError
        handled.put_nowait(frame["index"])

    client.set_server_push_handler(on_push)
    ws.enqueue_push(1)
    assert await asyncio.wait_for(handled.get(), _OUTER_WAIT_TIMEOUT) == 2


@pytest.mark.asyncio
async def test_queued_pushes_survive_cancelled_predecessor_in_wire_order(push_receiver):
    client, ws = push_receiver
    handled = []
    finished = asyncio.Event()

    async def on_push(frame):
        if frame["index"] == 1:
            await ws.read_both.wait()
            await asyncio.sleep(0)  # Let the queued deliveries start waiting.
            raise asyncio.CancelledError
        if frame["index"] == 2:
            await asyncio.sleep(0)
        handled.append(frame["index"])
        if frame["index"] == 3:
            finished.set()

    client.set_server_push_handler(on_push)
    for index in (1, 2, 3):
        ws.enqueue_push(index)
    await asyncio.wait_for(finished.wait(), _OUTER_WAIT_TIMEOUT)
    assert handled == [2, 3]


@pytest.mark.asyncio
async def test_push_handler_can_unsubscribe_with_a_successor_waiting(push_receiver):
    client, ws = push_receiver
    stopped = asyncio.Event()
    handled = []

    async def unsubscribe(frame):
        handled.append(frame["index"])
        await asyncio.sleep(0)  # Let the next frame wait on this handler.
        await client.stop_push()
        stopped.set()

    client.set_server_push_handler(unsubscribe)
    ws.enqueue_push(1)
    ws.enqueue_push(2)
    await asyncio.wait_for(stopped.wait(), _OUTER_WAIT_TIMEOUT)
    assert handled == [1]


@pytest.mark.asyncio
async def test_send_request_stream_keeps_tail_window_for_processing_status(monkeypatch):
    client = AgentClientHarness()
    client.set_ws_for_test(FakeWebSocket())

    monkeypatch.setattr(
        "agent_gateway.southbound.data.websocket._STREAM_TRAILING_MESSAGE_GRACE_SECONDS",
        0.05,
    )

    env = e2a_from_agent_fields(
        request_id="rid-tail",
        channel_id="acp",
        session_id="sess-tail",
        params={"content": "hello"},
        is_stream=True,
    )

    async def inject_frames():
        while not client.has_message_queue_for_test("rid-tail"):
            await asyncio.sleep(0.001)
        queue = client.get_message_queue_for_test("rid-tail")
        await queue.put(
            encode_agent_chunk_for_wire(
                AgentResponseChunk(
                    request_id="rid-tail",
                    channel_id="acp",
                    payload={"content": "partial", "event_type": "chat.delta"},
                    is_complete=False,
                ),
                response_id="rid-tail",
                sequence=0,
            )
        )
        await queue.put(
            encode_agent_chunk_for_wire(
                AgentResponseChunk(
                    request_id="rid-tail",
                    channel_id="acp",
                    payload={"is_complete": True},
                    is_complete=True,
                ),
                response_id="rid-tail",
                sequence=1,
            )
        )
        await asyncio.sleep(0.01)
        await queue.put(
            encode_agent_chunk_for_wire(
                AgentResponseChunk(
                    request_id="rid-tail",
                    channel_id="acp",
                    payload={"event_type": "chat.processing_status", "is_processing": False},
                    is_complete=False,
                ),
                response_id="rid-tail",
                sequence=2,
            )
        )

    injector = asyncio.create_task(inject_frames())
    chunks = []
    async for chunk in client.send_request_stream(env):
        chunks.append(chunk)
    await injector

    assert [chunk.payload for chunk in chunks] == [
        {"content": "partial", "event_type": "chat.delta"},
        {"is_complete": True},
        {"event_type": "chat.processing_status", "is_processing": False},
    ]
    assert client.has_message_queue_for_test("rid-tail") is False


@pytest.mark.asyncio
async def test_send_request_stream_absorbs_duplicate_complete_frames(monkeypatch):
    client = AgentClientHarness()
    client.set_ws_for_test(FakeWebSocket())

    monkeypatch.setattr(
        "agent_gateway.southbound.data.websocket._STREAM_TRAILING_MESSAGE_GRACE_SECONDS",
        0.05,
    )

    env = e2a_from_agent_fields(
        request_id="rid-complete",
        channel_id="acp",
        session_id="sess-complete",
        params={"content": "hello"},
        is_stream=True,
    )

    async def inject_frames():
        while not client.has_message_queue_for_test("rid-complete"):
            await asyncio.sleep(0.001)
        queue = client.get_message_queue_for_test("rid-complete")
        for seq in (0, 1):
            await queue.put(
                encode_agent_chunk_for_wire(
                    AgentResponseChunk(
                        request_id="rid-complete",
                        channel_id="acp",
                        payload={"is_complete": True},
                        is_complete=True,
                    ),
                    response_id="rid-complete",
                    sequence=seq,
                )
            )

    injector = asyncio.create_task(inject_frames())
    chunks = []
    async for chunk in client.send_request_stream(env):
        chunks.append(chunk)
    await injector

    assert len(chunks) == 2
    assert all(chunk.is_complete for chunk in chunks)
    assert client.has_message_queue_for_test("rid-complete") is False


@pytest.mark.asyncio
async def test_message_receiver_loop_sets_ready_on_late_connection_ack():
    """迟到的 connection.ack（connect 5s 首帧等待超时后才到达）补置 server_ready。

    回归：e2a_proxy 等依赖 server_ready 的入口（Web session.list）在
    ack 迟到时不得永久返回 SERVICE_UNAVAILABLE。
    """
    client = AgentClientHarness()
    ws = AckThenHangWebSocket()
    client.set_ws_for_test(ws)
    client.set_running_for_test(True)
    client.set_server_ready_for_test(False)  # connect 首帧等待超时后的状态

    task = asyncio.create_task(client.run_message_receiver_loop_for_test())
    for _ in range(100):
        if client.get_server_ready_for_test():
            break
        await asyncio.sleep(0.001)

    assert client.get_server_ready_for_test() is True
    assert client.agent_ready is False
    assert ws.recv_calls >= 1  # ack 帧已被消费，连接保持（第二轮 recv 挂起中）

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def test_connection_ack_warming_is_not_agent_ready():
    client = AgentClientHarness()
    client._apply_connection_ack(
        {
            "type": "event",
            "event": "connection.ack",
            "payload": {"status": "ready", "readiness": "RUNTIME_WARMING"},
        }
    )
    assert client.server_ready is True
    assert client.agent_ready is False


def test_connection_ack_failed_keeps_server_ready_not_agent_ready():
    client = AgentClientHarness()
    client._apply_connection_ack(
        {
            "type": "event",
            "event": "connection.ack",
            "payload": {"status": "failed", "readiness": "FAILED"},
        }
    )
    assert client.server_ready is True
    assert client.agent_ready is False


def test_connection_ack_agent_ready_sets_execution_flag():
    client = AgentClientHarness()
    client._apply_connection_ack(
        {
            "type": "event",
            "event": "connection.ack",
            "payload": {"status": "ready", "readiness": "AGENT_READY"},
        }
    )
    assert client.server_ready is True
    assert client.agent_ready is True


@pytest.mark.asyncio
async def test_message_receiver_loop_stops_on_closed_websocket():
    client = AgentClientHarness()
    ws = ClosingRecvWebSocket()
    client.set_ws_for_test(ws)
    client.set_running_for_test(True)

    await asyncio.wait_for(client.run_message_receiver_loop_for_test(), timeout=0.1)

    assert client.is_running_for_test() is False
    assert ws.recv_calls == 1


@pytest.mark.asyncio
async def test_message_receiver_loop_logs_close_diagnostics(caplog):
    target_logger = logging.getLogger("agent_gateway.southbound.data.websocket")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger=target_logger.name)

    client = AgentClientHarness()
    ws = ClosingRecvWebSocket()
    client.set_ws_for_test(ws)
    client.set_running_for_test(True)
    client.set_server_ready_for_test(True)
    client.set_message_queue_for_test("rid-pending", asyncio.Queue())

    try:
        await asyncio.wait_for(client.run_message_receiver_loop_for_test(), timeout=0.1)
    finally:
        target_logger.removeHandler(caplog.handler)

    assert "AgentServer WebSocket 已关闭" in caplog.text
    assert "exc_type='ConnectionClosedError'" in caplog.text
    assert "message='no close frame received or sent'" in caplog.text
    assert "close_code=1006" in caplog.text
    assert "pending_requests=1" in caplog.text
    assert "server_ready=True" in caplog.text


@pytest.mark.asyncio
async def test_send_request_fails_pending_request_when_receiver_stops():
    client = AgentClientHarness()
    ws = FakeWebSocket()
    client.set_ws_for_test(ws)

    env = e2a_from_agent_fields(
        request_id="rid-fatal-close",
        channel_id="acp",
        session_id="sess-fatal-close",
        params={"content": "hello"},
        is_stream=False,
    )

    task = asyncio.create_task(client.send_request(env))
    for _ in range(100):
        if ws.sent_payloads:
            break
        await asyncio.sleep(0.001)
    assert ws.sent_payloads

    await client.stop_receiver_after_fatal_error_for_test(ConnectionClosedError(None, None))

    with pytest.raises(RuntimeError, match="AgentServer WebSocket connection closed"):
        await asyncio.wait_for(task, timeout=0.1)
    assert client.has_message_queue_for_test("rid-fatal-close") is False


@pytest.mark.asyncio
async def test_unary_cancellation_releases_request_queue_without_resending():
    """Characterize local cancellation before extracting the data plane."""
    client = AgentClientHarness()
    ws = FakeWebSocket()
    client.set_ws_for_test(ws)
    envelope = e2a_from_agent_fields(
        request_id="rid-cancel", channel_id="acp", session_id="sess-cancel",
        params={"content": "hello"}, is_stream=False,
    )
    task = asyncio.create_task(client.send_request(envelope))
    try:
        async with asyncio.timeout(_OUTER_WAIT_TIMEOUT):
            while not ws.sent_payloads:
                await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not client.has_message_queue_for_test("rid-cancel")
        assert len(ws.sent_payloads) == 1
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_disconnect_unblocks_pending_unary():
    client = AgentClientHarness()
    ws = FakeWebSocket()
    client.set_ws_for_test(ws)
    envelope = e2a_from_agent_fields(
        request_id="disconnect-rid", channel_id="acp", session_id="s",
        params={"content": "hello"}, is_stream=False,
    )
    task = asyncio.create_task(client.send_request(envelope))
    try:
        async with asyncio.timeout(_OUTER_WAIT_TIMEOUT):
            while not ws.sent_payloads:
                await asyncio.sleep(0)
        await client.disconnect()
        with pytest.raises(RuntimeError, match="connection closed"):
            await asyncio.wait_for(task, timeout=_OUTER_WAIT_TIMEOUT)
        assert not client.has_message_queue_for_test("disconnect-rid")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_disconnect_before_write_rejects_unsent_request(stream):
    client = AgentClientHarness()
    ws = FakeWebSocket()
    client.set_ws_for_test(ws)
    envelope = e2a_from_agent_fields(request_id="prepare-rid", channel_id="acp", session_id="s",
                                     params={"content": "hello"}, is_stream=stream)

    async def send():
        if stream:
            return [chunk async for chunk in client.send_request_stream(envelope)]
        return await client.send_request(envelope)

    # Hold the writer until the request has a response queue, then retire its connection.
    async with client._lock:
        task = asyncio.create_task(send())
        async with asyncio.timeout(_OUTER_WAIT_TIMEOUT):
            while not client.has_message_queue_for_test("prepare-rid"):
                await asyncio.sleep(0)
            await client.disconnect()

    with pytest.raises(RequestNotSentError):
        await asyncio.wait_for(task, timeout=_OUTER_WAIT_TIMEOUT)
    assert not ws.sent_payloads
    assert not client.has_message_queue_for_test("prepare-rid")


@pytest.mark.asyncio
async def test_send_request_reconnects_before_new_request_after_disconnect():
    client = ReconnectingAgentClientHarness()
    client.set_uri_for_test("ws://agent-server")
    client.set_ws_for_test(None)

    env = e2a_from_agent_fields(
        request_id="rid-reconnect",
        channel_id="acp",
        session_id="sess-reconnect",
        params={"content": "hello"},
        is_stream=False,
    )

    task = asyncio.create_task(client.send_request(env))
    for _ in range(100):
        if client.reconnected_ws.sent_payloads:
            break
        await asyncio.sleep(0.001)
    assert client.connect_calls == ["ws://agent-server"]
    assert client.reconnected_ws.sent_payloads

    queue = client.get_message_queue_for_test("rid-reconnect")
    await queue.put(
        encode_agent_response_for_wire(
            AgentResponse(
                request_id="rid-reconnect",
                channel_id="acp",
                ok=True,
                payload={"status": "reconnected"},
            ),
            response_id="rid-reconnect",
        )
    )

    response = await asyncio.wait_for(task, timeout=0.1)

    assert response.ok is True
    assert response.payload == {"status": "reconnected"}
    assert client.has_message_queue_for_test("rid-reconnect") is False


@pytest.mark.asyncio
async def test_send_request_clears_connection_when_send_fails():
    client = ReconnectingAgentClientHarness()
    client.set_uri_for_test("ws://agent-server")
    client.set_ws_for_test(ClosingSendWebSocket())
    client.set_running_for_test(True)
    client.set_server_ready_for_test(True)

    failed_env = e2a_from_agent_fields(
        request_id="rid-send-close",
        channel_id="acp",
        session_id="sess-send-close",
        params={"content": "hello"},
        is_stream=False,
    )

    with pytest.raises(RuntimeError, match="AgentServer WebSocket connection closed"):
        await client.send_request(failed_env)

    assert client.get_ws_for_test() is None
    assert client.is_running_for_test() is False
    assert client.has_message_queue_for_test("rid-send-close") is False

    reconnect_env = e2a_from_agent_fields(
        request_id="rid-after-send-close",
        channel_id="acp",
        session_id="sess-send-close",
        params={"content": "again"},
        is_stream=False,
    )

    task = asyncio.create_task(client.send_request(reconnect_env))
    for _ in range(100):
        if client.reconnected_ws.sent_payloads:
            break
        await asyncio.sleep(0.001)
    assert client.connect_calls == ["ws://agent-server"]
    assert client.reconnected_ws.sent_payloads

    queue = client.get_message_queue_for_test("rid-after-send-close")
    await queue.put(
        encode_agent_response_for_wire(
            AgentResponse(
                request_id="rid-after-send-close",
                channel_id="acp",
                ok=True,
                payload={"status": "reconnected"},
            ),
            response_id="rid-after-send-close",
        )
    )

    response = await asyncio.wait_for(task, timeout=0.1)
    assert response.ok is True
    assert client.has_message_queue_for_test("rid-after-send-close") is False


class ManualResponseWebSocket:
    """记录发送的请求，由测试决定何时回包（模拟 AgentServer 的可控时序）。"""

    def __init__(self) -> None:
        self.frames: asyncio.Queue[str] = asyncio.Queue()
        self.sent_payloads: list[dict] = []

    async def send(self, data: str) -> None:
        self.sent_payloads.append(json.loads(data))

    async def recv(self) -> str:
        return await self.frames.get()

    def respond_unary(self, request_id: str, payload: dict) -> None:
        wire = encode_agent_response_for_wire(
            AgentResponse(
                request_id=request_id,
                channel_id="acp",
                ok=True,
                payload=payload,
            ),
            response_id=request_id,
        )
        self.frames.put_nowait(json.dumps(wire))

    async def close(self) -> None:
        pass


async def _wait_for_send(ws: ManualResponseWebSocket, count: int) -> None:
    for _ in range(1000):
        if len(ws.sent_payloads) >= count:
            return
        await asyncio.sleep(0.001)
    raise AssertionError(f"AgentServer 未收到 {count} 个请求: sent={ws.sent_payloads}")


@pytest.mark.asyncio
async def test_send_request_delivers_response_when_request_id_reused_after_completion():
    """回归（#4940）：unary 请求完成后立即复用同 request_id，第二次响应必须送达。

    完成清理曾无条件给 rid 立 2s "已取消"标记，接收循环会把复用请求的响应
    当残余丢弃，导致新请求挂到超时，其注册项又让后续同 rid 请求被
    DuplicateRequestIdError 拒绝。
    """
    client = AgentClientHarness()
    ws = ManualResponseWebSocket()
    client.set_ws_for_test(ws)
    client.set_running_for_test(True)
    receiver = asyncio.create_task(client.run_message_receiver_loop_for_test())

    def make_env(message: str):
        return e2a_from_agent_fields(
            request_id="rid-reuse-after-done",
            channel_id="acp",
            session_id="sess-reuse-after-done",
            params={"message": message},
            is_stream=False,
        )

    try:
        task = asyncio.create_task(client.send_request(make_env("first"), timeout=2.0))
        await _wait_for_send(ws, 1)
        ws.respond_unary("rid-reuse-after-done", {"echo": "first"})
        first = await asyncio.wait_for(task, timeout=_OUTER_WAIT_TIMEOUT)
        assert first.ok is True
        assert first.payload == {"echo": "first"}

        # 完成后立即（原 2s 已取消标记窗口内）复用同 rid
        task = asyncio.create_task(client.send_request(make_env("second"), timeout=2.0))
        await _wait_for_send(ws, 2)
        ws.respond_unary("rid-reuse-after-done", {"echo": "second"})
        second = await asyncio.wait_for(task, timeout=_OUTER_WAIT_TIMEOUT)
        assert second.ok is True
        assert second.payload == {"echo": "second"}
        assert client.has_message_queue_for_test("rid-reuse-after-done") is False
    finally:
        receiver.cancel()
        await receiver


@pytest.mark.asyncio
async def test_send_request_timeout_keeps_cancel_guard_for_reused_request_id(caplog):
    """弃单（超时）后保留已取消标记：复用请求的响应被丢弃并记 warning.

    防串线的既定取舍：超时后旧请求的响应可能迟到，放行会串进复用同 rid 的
    新等待者。与正常完成路径（不立标记）相区分。
    """
    target_logger = logging.getLogger("agent_gateway.southbound.data.websocket")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.WARNING, logger=target_logger.name)

    client = AgentClientHarness()
    ws = ManualResponseWebSocket()
    client.set_ws_for_test(ws)
    client.set_running_for_test(True)
    receiver = asyncio.create_task(client.run_message_receiver_loop_for_test())

    def make_env(message: str):
        return e2a_from_agent_fields(
            request_id="rid-reuse-after-timeout",
            channel_id="acp",
            session_id="sess-reuse-after-timeout",
            params={"message": message},
            is_stream=False,
        )

    try:
        # 第一次：不回包，等它超时（弃单）
        task = asyncio.create_task(client.send_request(make_env("first"), timeout=0.05))
        await _wait_for_send(ws, 1)
        with pytest.raises(AgentServerUnaryTimeout):
            await asyncio.wait_for(task, timeout=_OUTER_WAIT_TIMEOUT)

        # 超时后立即复用同 rid；此时回包（旧请求的迟到响应与新请求的响应
        # 在接收侧不可区分）——都应被已取消标记丢弃
        task = asyncio.create_task(client.send_request(make_env("second"), timeout=0.2))
        await _wait_for_send(ws, 2)
        ws.respond_unary("rid-reuse-after-timeout", {"echo": "second"})
        with pytest.raises(AgentServerUnaryTimeout):
            await asyncio.wait_for(task, timeout=_OUTER_WAIT_TIMEOUT)
        assert "新请求的响应被丢弃" in caplog.text
        assert client.has_message_queue_for_test("rid-reuse-after-timeout") is False
    finally:
        target_logger.removeHandler(caplog.handler)
        receiver.cancel()
        await receiver


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [False, True])
async def test_repeated_timeout_cannot_expire_a_later_window_for_the_same_id(monkeypatch, disconnect):
    client = AgentClientHarness()
    ws = ManualResponseWebSocket()
    client.set_ws_for_test(ws)
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)

    async def advance(seconds):
        nonlocal now
        await asyncio.sleep(0)
        now += seconds
        reached = asyncio.Event()
        loop.call_at(now, reached.set)
        await reached.wait()

    def request(timeout):
        envelope = e2a_from_agent_fields(
            request_id="shared", channel_id="acp", session_id="s", params={"message": "hello"},
        )
        return client.send_request(envelope, timeout=timeout)

    with pytest.raises(AgentServerUnaryTimeout):
        await request(0)
    await advance(1)
    with pytest.raises(AgentServerUnaryTimeout):
        await request(0)
    if disconnect:
        await client.disconnect()
        assert client._diagnostic_state()["cancelled_requests"] == 0
        ws = ManualResponseWebSocket()
        client.set_ws_for_test(ws)
        # Reuse before the disconnected socket's original deadline at t=2.
        await advance(0.25)
    else:
        # The repeated timeout must not extend the first window beyond t=2.
        await advance(1.25)
        assert client._diagnostic_state()["cancelled_requests"] == 0
    with pytest.raises(AgentServerUnaryTimeout):
        await request(0)
    # Cross the old deadline while the new window still has one second left.
    await advance(1)
    client.set_running_for_test(True)
    receiver = asyncio.create_task(client.run_message_receiver_loop_for_test())
    pending = asyncio.create_task(request(5))
    try:
        await asyncio.sleep(0)
        assert client.has_message_queue_for_test("shared")
        ws.respond_unary("shared", {"echo": "late"})
        await advance(1.25)
        ws.respond_unary("shared", {"echo": "fresh"})
        # Let the receiver dispatch before advancing past the request deadline.
        await advance(0)
        await advance(5)
        assert (await pending).payload == {"echo": "fresh"}
    finally:
        receiver.cancel()
        pending.cancel()
        await asyncio.gather(receiver, pending, return_exceptions=True)
        await client.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_duplicate_request_id_rejected_before_wire_send(stream):
    client = AgentClientHarness()
    ws = FakeWebSocket()
    client.set_ws_for_test(ws)
    client.set_server_ready_for_test(True)
    existing_queue: asyncio.Queue = asyncio.Queue()
    client.set_message_queue_for_test("rid-dup", existing_queue)

    envelope = e2a_from_agent_fields(
        request_id="rid-dup",
        channel_id="acp",
        session_id="sess-dup",
        params={"message": "hello"},
        is_stream=not stream,
    )

    with pytest.raises(DuplicateRequestIdError) as exc_info:
        if stream:
            async for _ in client.send_request_stream(envelope):
                pass
        else:
            await client.send_request(envelope, timeout=0.1)

    assert exc_info.value.request_id == "rid-dup"
    assert envelope.is_stream is stream
    assert ws.sent_payloads == []
    assert client.get_message_queue_for_test("rid-dup") is existing_queue


@pytest.mark.asyncio
async def test_invalid_unary_timeout_is_rejected_after_connection_check_without_registering_queue():
    def envelope(request_id: str):
        return e2a_from_agent_fields(
            request_id=request_id, channel_id="acp", session_id="sess-timeout", params={"message": "hello"}
        )

    offline = AgentClientHarness()
    with pytest.raises(RuntimeError, match="未连接 AgentServer"):
        await offline.send_request(envelope("rid-timeout-offline"), timeout="soon")  # type: ignore[arg-type]
    assert not offline.has_message_queue_for_test("rid-timeout-offline")

    ws = FakeWebSocket()
    online = AgentClientHarness()
    online.set_ws_for_test(ws)
    online.set_server_ready_for_test(True)
    with pytest.raises(ValueError):
        await online.send_request(envelope("rid-timeout-online"), timeout="soon")  # type: ignore[arg-type]
    assert ws.sent_payloads == []
    assert not online.has_message_queue_for_test("rid-timeout-online")
