import asyncio
import time

import pytest
from e2a.message import EventType, Message, ReqMethod

from agent_gateway.channel_manager.protocol.a2a.a2a_connect import (
    A2A_THOUGHT_METADATA_KEY,
    A2AChannel,
    A2AChannelConfig,
    _A2AAgentExecutor,
)
from tests._support.contract_snapshot import assert_contract_baseline
from tests.unit_tests.channel._dummy_bus import DummyBus


class DummyPart:
    def __init__(
        self,
        *,
        text: str = "",
        filename: str = "",
        media_type: str = "",
        url: str = "",
        data: str = "",
        raw: str = "",
    ):
        self.text = text
        self.filename = filename
        self.media_type = media_type
        self.url = url
        self.data = data
        self.raw = raw


class DummyA2AMessage:
    def __init__(self, parts):
        self.parts = parts


def build_channel() -> A2AChannel:
    return A2AChannel(A2AChannelConfig(enabled=False), DummyBus())


def test_map_a2a_parts_to_params_text_and_files():
    msg = DummyA2AMessage(
        [
            DummyPart(text="hello"),
            DummyPart(
                filename="sample-url.txt",
                media_type="text/plain",
                url="https://example.com/test.txt",
            ),
            DummyPart(
                filename="inline.txt",
                media_type="text/plain",
                data="aGVsbG8gd29ybGQ=",
            ),
            DummyPart(raw="opaque-bytes"),
        ]
    )

    query, files = A2AChannel.map_a2a_parts_to_params(msg)

    assert query == "hello"
    assert len(files) == 3
    assert files[0]["filename"] == "sample-url.txt"
    assert files[0]["url"] == "https://example.com/test.txt"
    assert files[0]["uri"] == "https://example.com/test.txt"
    assert files[1]["filename"] == "inline.txt"
    assert files[1]["data"] == "aGVsbG8gd29ybGQ="
    assert files[1]["encoding"] == "base64"
    # raw-only part should still produce a normalized synthetic filename.
    assert files[2]["filename"] == "a2a_part_3"
    assert files[2]["raw"] == "opaque-bytes"
    assert_contract_baseline("a2a_parts", {"query": query, "files": files})


def test_message_to_a2a_parts_filters_completion_sentinel_text():
    pytest.importorskip("a2a.types")

    msg = Message(
        id="r1",
        type="event",
        channel_id="a2a",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"content": "{'is_complete': True}"},
        event_type=EventType.CHAT_FINAL,
    )

    parts = A2AChannel.message_to_a2a_parts(msg, fallback_to_text=False)
    assert parts == []


def test_message_to_a2a_parts_maps_tool_events():
    pytest.importorskip("a2a.types")

    tool_call_msg = Message(
        id="r2",
        type="event",
        channel_id="a2a",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"tool_call": {"name": "view_file"}},
        event_type=EventType.CHAT_TOOL_CALL,
    )
    tool_result_msg = Message(
        id="r3",
        type="event",
        channel_id="a2a",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"tool_name": "view_file", "result": "ok"},
        event_type=EventType.CHAT_TOOL_RESULT,
    )

    call_parts = A2AChannel.message_to_a2a_parts(tool_call_msg, fallback_to_text=False)
    result_parts = A2AChannel.message_to_a2a_parts(tool_result_msg, fallback_to_text=False)

    assert len(call_parts) == 1
    assert getattr(call_parts[0], "text", "") == "[tool_call] view_file"
    assert len(result_parts) == 2
    assert getattr(result_parts[0], "text", "") == "ok"
    assert getattr(result_parts[1], "text", "") == "[tool_result:view_file] ok"


def test_is_terminal_message_rules():
    terminal_error = Message(
        id="e1",
        type="event",
        channel_id="a2a",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=False,
        payload={"error": "boom"},
        event_type=EventType.CHAT_ERROR,
    )
    terminal_complete = Message(
        id="e2",
        type="event",
        channel_id="a2a",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"is_complete": True},
        event_type=EventType.CHAT_FINAL,
    )
    non_terminal = Message(
        id="e3",
        type="event",
        channel_id="a2a",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"content": "delta"},
        event_type=EventType.CHAT_DELTA,
    )

    assert A2AChannel.is_terminal_message(terminal_error) is True
    assert A2AChannel.is_terminal_message(terminal_complete) is True
    assert A2AChannel.is_terminal_message(non_terminal) is False


def test_message_to_a2a_parts_maps_file_parts():
    pytest.importorskip("a2a.types")

    file_msg = Message(
        id="file-1",
        type="event",
        channel_id="a2a",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={
            "files": [
                {
                    "name": "doc.txt",
                    "type": "text/plain",
                    "uri": "https://example.com/doc.txt",
                }
            ]
        },
        event_type=EventType.CHAT_FINAL,
    )
    file_parts = A2AChannel.message_to_a2a_parts(file_msg, fallback_to_text=False)
    assert len(file_parts) == 1
    assert file_parts[0].url == "https://example.com/doc.txt"
    assert file_parts[0].filename == "doc.txt"
    assert file_parts[0].media_type == "text/plain"


@pytest.mark.asyncio
async def test_dispatch_a2a_request_requires_on_message_callback():
    channel = build_channel()

    with pytest.raises(RuntimeError, match="on_message callback"):
        await channel.dispatch_a2a_request(
            request_id="req-1",
            session_id="sess-1",
            query="hello",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_dispatch_a2a_request_cleans_pending_when_handler_fails(cancelled):
    import asyncio

    channel = build_channel()

    async def on_message(msg):
        if cancelled:
            raise asyncio.CancelledError()
        raise RuntimeError("dispatch failed")

    channel.on_message(on_message)
    expected = asyncio.CancelledError if cancelled else RuntimeError
    with pytest.raises(expected):
        await channel.dispatch_a2a_request(
            request_id="failed-dispatch", session_id="s1", query="hello",
        )
    assert "failed-dispatch" not in channel._pending


@pytest.mark.asyncio
async def test_dispatch_a2a_request_and_send_queue_roundtrip():
    channel = build_channel()
    seen = []

    async def on_message(msg: Message):
        seen.append(msg)

    channel.on_message(on_message)
    pending = await channel.dispatch_a2a_request(
        request_id="req-2",
        session_id="sess-2",
        query="hello",
        files=[{"filename": "x.txt", "data": "aGVsbG8="}],
        metadata={"trace_id": "t-1"},
    )

    assert len(seen) == 1
    outbound = seen[0]
    assert outbound.id == "req-2"
    assert outbound.session_id == "sess-2"
    assert outbound.params["query"] == "hello"
    assert outbound.params["files"][0]["filename"] == "x.txt"
    assert outbound.metadata == {"trace_id": "t-1"}

    inbound = Message(
        id="req-2",
        type="event",
        channel_id="a2a",
        session_id="sess-2",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"content": "ok", "is_complete": True},
        event_type=EventType.CHAT_FINAL,
    )
    await channel.send(inbound)
    queued = await pending.queue.get()
    assert queued.payload["content"] == "ok"
    assert_contract_baseline(
        "a2a_dispatch_roundtrip",
        {
            "outbound": {
                "id": outbound.id,
                "type": outbound.type,
                "channel_id": outbound.channel_id,
                "session_id": outbound.session_id,
                "params": outbound.params,
                "metadata": outbound.metadata,
            },
            "inbound": queued.payload,
        },
    )


@pytest.mark.asyncio
async def test_dispatch_a2a_request_defaults_metadata_to_empty_dict():
    """A2A ingress must not leave Message.metadata as None (breaks MessageHandler)."""
    channel = build_channel()
    seen = []

    async def on_message(msg: Message):
        seen.append(msg)

    channel.on_message(on_message)
    await channel.dispatch_a2a_request(
        request_id="req-empty-md",
        session_id="sess-empty-md",
        query="hello",
    )

    assert len(seen) == 1
    assert seen[0].metadata == {}


@pytest.mark.asyncio
async def test_executor_empty_query_emits_failed_task_lifecycle():
    pytest.importorskip("a2a.types")
    from a2a.types import Message, Part, Role, Task, TaskState, TaskStatusUpdateEvent

    from agent_gateway.channel_manager.protocol.a2a.a2a_connect import _A2AAgentExecutor

    class MockEventQueue:
        def __init__(self) -> None:
            self.events: list = []
            self.closed = False

        async def enqueue_event(self, event) -> None:
            self.events.append(event)

        async def close(self, immediate: bool = False) -> None:
            self.closed = True

    class MockContext:
        def __init__(self) -> None:
            self.current_task = None
            self.task_id = "task-empty"
            self.context_id = "ctx-empty"
            self.metadata = {}
            self.message = Message(
                role=Role.ROLE_USER,
                parts=[Part(text="")],
                message_id="m-empty",
                task_id=self.task_id,
                context_id=self.context_id,
            )

        def get_user_input(self) -> str:
            return ""

    channel = build_channel()

    event_queue = MockEventQueue()
    await _A2AAgentExecutor(channel).execute(MockContext(), event_queue)
    assert event_queue.closed is True
    assert len(event_queue.events) == 2
    assert isinstance(event_queue.events[0], Task)
    assert event_queue.events[0].id == "task-empty"
    status_event = event_queue.events[1]
    assert isinstance(status_event, TaskStatusUpdateEvent)
    assert status_event.task_id == "task-empty"
    assert status_event.context_id == "ctx-empty"
    assert status_event.status.state == TaskState.TASK_STATE_FAILED


def _make_message(
    *,
    payload: dict,
    event_type: EventType,
    msg_id: str = "req-r",
) -> Message:
    return Message(
        id=msg_id,
        type="event",
        channel_id="a2a",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload=payload,
        event_type=event_type,
    )


def test_is_reasoning_message_detection():
    reasoning_event = _make_message(
        payload={"content": "let me think"},
        event_type=EventType.CHAT_REASONING,
    )
    reasoning_delta = _make_message(
        payload={"content": "thinking", "source_chunk_type": "llm_reasoning"},
        event_type=EventType.CHAT_DELTA,
    )
    plain_delta = _make_message(
        payload={"content": "answer"},
        event_type=EventType.CHAT_DELTA,
    )

    assert A2AChannel.is_reasoning_message(reasoning_event) is True
    assert A2AChannel.is_reasoning_message(reasoning_delta) is True
    assert A2AChannel.is_reasoning_message(plain_delta) is False


def test_message_to_a2a_parts_marks_thought_metadata():
    pytest.importorskip("a2a.types")

    reasoning_msg = _make_message(
        payload={"content": "let me think"},
        event_type=EventType.CHAT_REASONING,
    )
    plain_msg = _make_message(
        payload={"content": "final answer"},
        event_type=EventType.CHAT_DELTA,
    )

    thought_parts = A2AChannel.message_to_a2a_parts(reasoning_msg, fallback_to_text=False)
    plain_parts = A2AChannel.message_to_a2a_parts(plain_msg, fallback_to_text=False)

    assert len(thought_parts) == 1
    assert dict(thought_parts[0].metadata)[A2A_THOUGHT_METADATA_KEY] is True
    assert len(plain_parts) == 1
    assert A2A_THOUGHT_METADATA_KEY not in dict(plain_parts[0].metadata)


class _FakeEventQueue:
    def __init__(self):
        self.events = []
        self.closed = False

    async def enqueue_event(self, event):
        self.events.append(event)

    async def close(self, immediate: bool = False):
        self.closed = True


class _FakeContext:
    def __init__(self, query: str = "hello"):
        from a2a.types import Message as A2AMessage
        from a2a.types import Part, Role

        self.task_id = "task-1"
        self.context_id = "ctx-1"
        self.current_task = None
        self.message = A2AMessage(
            role=Role.ROLE_USER,
            parts=[Part(text=query)],
            message_id="m-fake",
            task_id=self.task_id,
            context_id=self.context_id,
        )
        self.metadata = {}

    def get_user_input(self):
        return "hello"


async def _run_executor_with_stream(channel: A2AChannel, stream: list[Message]):
    """Drive _A2AAgentExecutor.execute with a scripted message stream."""
    pytest.importorskip("a2a.types")
    executor = _A2AAgentExecutor(channel)
    event_queue = _FakeEventQueue()

    async def on_message(msg: Message):
        pending = channel._pending[str(msg.id)]
        for item in stream:
            replayed = Message(**{**item.__dict__, "id": msg.id})
            await pending.queue.put(replayed)

    channel.on_message(on_message)
    await executor.execute(_FakeContext(), event_queue)
    return event_queue


def _stream_reasoning_then_final() -> list[Message]:
    return [
        _make_message(
            payload={"content": "let me think", "source_chunk_type": "llm_reasoning"},
            event_type=EventType.CHAT_DELTA,
        ),
        _make_message(
            payload={"content": "final answer", "is_complete": True},
            event_type=EventType.CHAT_FINAL,
        ),
    ]


def _thought_status_updates(events) -> list:
    """Status updates whose message parts carry the thought metadata marker."""
    from a2a.types import TaskStatusUpdateEvent

    result = []
    for event in events:
        if not isinstance(event, TaskStatusUpdateEvent):
            continue
        if not event.status.HasField("message"):
            continue
        for part in event.status.message.parts:
            if dict(part.metadata).get(A2A_THOUGHT_METADATA_KEY):
                result.append(event)
                break
    return result


@pytest.mark.asyncio
async def test_executor_streams_reasoning_as_thought_status_updates_by_default():
    pytest.importorskip("a2a.types")
    from a2a.types import TaskArtifactUpdateEvent
    from google.protobuf.json_format import MessageToDict

    channel = build_channel()
    event_queue = await _run_executor_with_stream(channel, _stream_reasoning_then_final())

    artifact_events = [e for e in event_queue.events if isinstance(e, TaskArtifactUpdateEvent)]
    assert len(artifact_events) == 1
    assert [p.text for p in artifact_events[0].artifact.parts] == ["final answer"]

    thought_updates = _thought_status_updates(event_queue.events)
    assert len(thought_updates) == 1
    thought_parts = list(thought_updates[0].status.message.parts)
    assert thought_parts[0].text == "let me think"
    assert dict(thought_parts[0].metadata)[A2A_THOUGHT_METADATA_KEY] is True
    assert_contract_baseline(
        "a2a_task_stream",
        [MessageToDict(event) for event in event_queue.events],
    )


@pytest.mark.asyncio
async def test_executor_projects_thought_status_events(monkeypatch):
    from agent_gateway.channel_manager.protocol.a2a import a2a_connect

    pytest.importorskip("a2a.types")
    seen = []
    original = a2a_connect.invoke_business

    async def spy(name, source, native):
        seen.append(source.event)
        return await original(name, source, native)

    monkeypatch.setattr(a2a_connect, "invoke_business", spy)
    channel = build_channel()
    event_queue = await _run_executor_with_stream(channel, _stream_reasoning_then_final())
    assert _thought_status_updates(event_queue.events)
    assert seen.count("TaskStatusUpdateEvent") >= 3


@pytest.mark.asyncio
async def test_cancel_falls_back_to_native_terminal_when_projection_rejected(monkeypatch):
    pytest.importorskip("a2a.types")
    from a2a.types import TaskState, TaskStatusUpdateEvent
    from agent_gateway.channel_manager.protocol.a2a import a2a_connect
    from agent_gateway.extensions_v2.business_models import Rejected

    async def reject(name, source, native):
        return Rejected("FORBIDDEN", "blocked")

    monkeypatch.setattr(a2a_connect, "invoke_business", reject)
    executor = _A2AAgentExecutor(build_channel())
    queue = _FakeEventQueue()
    await executor.cancel(_FakeContext(), queue)
    assert queue.closed
    assert len(queue.events) == 1
    assert isinstance(queue.events[0], TaskStatusUpdateEvent)
    assert queue.events[0].status.state == TaskState.TASK_STATE_CANCELED


@pytest.mark.asyncio
async def test_terminal_projection_rewrite_does_not_append_native_terminal(monkeypatch):
    pytest.importorskip("a2a.types")
    from a2a.types import TaskState, TaskStatus, TaskStatusUpdateEvent
    from agent_gateway.channel_manager.protocol.a2a import a2a_connect
    from agent_gateway.extensions_v2.business_models import ProjectedFrames, ProtocolFrame
    channel = build_channel()
    executor = _A2AAgentExecutor(channel)
    queue = _FakeEventQueue()
    native_event = TaskStatusUpdateEvent(
        task_id="task-1",
        context_id="ctx-1",
        status=TaskStatus(state=TaskState.TASK_STATE_FAILED),
    )

    async def rewrite(name, source, native):
        projected = await native(source)
        payload = dict(projected.frames[0].payload)
        payload["status"] = {**payload["status"], "state": "TASK_STATE_CANCELED"}
        return ProjectedFrames((ProtocolFrame("TaskStatusUpdateEvent", payload),))

    monkeypatch.setattr(a2a_connect, "invoke_business", rewrite)
    await executor._emit(queue, native_event, terminal=True)
    assert len(queue.events) == 1
    assert queue.events[0].status.state == TaskState.TASK_STATE_CANCELED


@pytest.mark.asyncio
async def test_executor_drops_reasoning_when_disabled():
    pytest.importorskip("a2a.types")
    from a2a.types import TaskArtifactUpdateEvent

    channel = A2AChannel(A2AChannelConfig(enabled=False, expose_reasoning=False), DummyBus())
    event_queue = await _run_executor_with_stream(channel, _stream_reasoning_then_final())

    artifact_events = [e for e in event_queue.events if isinstance(e, TaskArtifactUpdateEvent)]
    assert len(artifact_events) == 1
    artifact_texts = [p.text for p in artifact_events[0].artifact.parts]
    assert artifact_texts == ["final answer"]
    assert _thought_status_updates(event_queue.events) == []


@pytest.mark.asyncio
async def test_executor_terminal_reasoning_chunk_does_not_leak_into_artifact():
    pytest.importorskip("a2a.types")
    from a2a.types import TaskArtifactUpdateEvent, TaskState

    channel = build_channel()
    stream = [
        _make_message(
            payload={"content": "answer part"},
            event_type=EventType.CHAT_DELTA,
        ),
        _make_message(
            payload={
                "content": "trailing thought",
                "source_chunk_type": "llm_reasoning",
                "is_complete": True,
            },
            event_type=EventType.CHAT_DELTA,
        ),
    ]
    event_queue = await _run_executor_with_stream(channel, stream)

    artifact_events = [e for e in event_queue.events if isinstance(e, TaskArtifactUpdateEvent)]
    all_texts = [p.text for e in artifact_events for p in e.artifact.parts]
    assert "trailing thought" not in all_texts
    assert "answer part" in all_texts
    final_states = [
        e.status.state for e in event_queue.events
        if not isinstance(e, TaskArtifactUpdateEvent)
    ]
    assert TaskState.TASK_STATE_COMPLETED in final_states


@pytest.mark.asyncio
async def test_executor_times_out_when_terminal_message_never_arrives():
    pytest.importorskip("a2a.types")
    from a2a.types import TaskState, TaskStatusUpdateEvent

    channel = A2AChannel(
        A2AChannelConfig(enabled=False, request_timeout_sec=0.05),
        DummyBus(),
    )
    sent: list[Message] = []

    async def on_message(msg: Message):
        sent.append(msg)

    channel.on_message(on_message)
    event_queue = _FakeEventQueue()
    await _A2AAgentExecutor(channel).execute(_FakeContext(), event_queue)

    assert event_queue.closed is True
    statuses = [e for e in event_queue.events if isinstance(e, TaskStatusUpdateEvent)]
    assert statuses[-1].status.state == TaskState.TASK_STATE_FAILED
    assert "timed out" in statuses[-1].status.message.parts[0].text
    assert [msg.req_method for msg in sent] == [ReqMethod.CHAT_SEND, ReqMethod.CHAT_CANCEL]
    assert channel._pending == {}


@pytest.mark.asyncio
async def test_executor_idle_timeout_restarts_on_non_terminal_stream():
    pytest.importorskip("a2a.types")
    from a2a.types import TaskState, TaskStatusUpdateEvent

    channel = A2AChannel(
        A2AChannelConfig(enabled=False, request_timeout_sec=0.1),
        DummyBus(),
    )
    template = _make_message(
        payload={"content": "partial"},
        event_type=EventType.CHAT_DELTA,
    )
    stop_pump = asyncio.Event()
    pump_task: asyncio.Task | None = None

    async def on_message(msg: Message):
        nonlocal pump_task
        if msg.req_method != ReqMethod.CHAT_SEND:
            return

        async def pump():
            while not stop_pump.is_set():
                await asyncio.sleep(0.02)
                await channel.send(Message(**{**template.__dict__, "id": msg.id}))

        pump_task = asyncio.create_task(pump())

    channel.on_message(on_message)
    event_queue = _FakeEventQueue()
    executor_task = asyncio.create_task(
        _A2AAgentExecutor(channel).execute(_FakeContext(), event_queue)
    )
    try:
        await asyncio.sleep(0.3)
        assert executor_task.done() is False
        stop_pump.set()
        if pump_task is not None:
            await pump_task
        await asyncio.wait_for(executor_task, timeout=0.5)
    finally:
        stop_pump.set()
        if pump_task is not None and not pump_task.done():
            pump_task.cancel()
            await asyncio.gather(pump_task, return_exceptions=True)
        if not executor_task.done():
            executor_task.cancel()
            await asyncio.gather(executor_task, return_exceptions=True)

    assert event_queue.closed is True
    statuses = [e for e in event_queue.events if isinstance(e, TaskStatusUpdateEvent)]
    assert statuses[-1].status.state == TaskState.TASK_STATE_FAILED
    assert channel._pending == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("event_kind", ["task", "artifact", "status"])
async def test_project_real_sdk_events_roundtrip(monkeypatch, event_kind):
    pytest.importorskip("a2a.types")
    from a2a.types import Artifact, Part, Task, TaskArtifactUpdateEvent, TaskState, TaskStatus, TaskStatusUpdateEvent
    from google.protobuf.json_format import MessageToDict

    from agent_gateway.channel_manager.protocol.a2a import a2a_connect

    status = TaskStatus(state=TaskState.TASK_STATE_WORKING)
    events = {
        "task": Task(id="task-1", context_id="ctx-1", status=status),
        "artifact": TaskArtifactUpdateEvent(
            task_id="task-1", context_id="ctx-1",
            artifact=Artifact(artifact_id="response", parts=[Part(text="answer", metadata={"source": "model"})]),
        ),
        "status": TaskStatusUpdateEvent(task_id="task-1", context_id="ctx-1", status=status),
    }
    event = events[event_kind]
    seen = []

    async def invoke(name, source, native):
        seen.append((name, source))
        return await native(source)

    monkeypatch.setattr(a2a_connect, "invoke_business", invoke)
    queue = _FakeEventQueue()
    assert await _A2AAgentExecutor(build_channel())._emit(queue, event)
    assert queue.events == [event]
    assert queue.events[0] is not event
    name, source = seen[0]
    assert name == "gateway.event_project"
    assert source.event == type(event).__name__
    assert source.payload == MessageToDict(event, preserving_proto_field_name=True)
    assert source.context.protocol == "a2a"
    assert source.context.session_id == "ctx-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action", [
        "replace", "drop", "reject", "invalid_result",
        "wrong_task", "wrong_context", "unknown_event", "invalid_payload",
    ],
)
async def test_project_real_sdk_frames_and_terminal_lifecycle(monkeypatch, action):
    pytest.importorskip("a2a.types")
    from a2a.types import TaskState, TaskStatus, TaskStatusUpdateEvent

    from agent_gateway.channel_manager.protocol.a2a import a2a_connect
    from agent_gateway.extensions_v2.business_models import Dropped, ProjectedFrames, ProtocolFrame, Rejected

    event = TaskStatusUpdateEvent(
        task_id="task-1", context_id="ctx-1", status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED),
    )

    async def invoke(name, source, native):
        if action == "drop":
            return Dropped("filtered")
        if action == "reject":
            return Rejected("FORBIDDEN", "blocked")
        if action == "invalid_result":
            return object()
        payload = dict(source.payload)
        if action == "wrong_task":
            payload["task_id"] = "other"
        elif action == "wrong_context":
            payload["context_id"] = "other"
        elif action == "invalid_payload":
            payload["unknown_field"] = True
        elif action == "replace":
            payload["metadata"] = {"projected": True}
        name = "Unknown" if action == "unknown_event" else source.event
        return ProjectedFrames((ProtocolFrame(name, payload),))

    monkeypatch.setattr(a2a_connect, "invoke_business", invoke)
    queue = _FakeEventQueue()
    executor = _A2AAgentExecutor(build_channel())
    if action in {"wrong_task", "wrong_context", "unknown_event", "invalid_payload"}:
        from google.protobuf.json_format import ParseError

        error_type = ParseError if action == "invalid_payload" else ValueError
        with pytest.raises(error_type):
            await executor._emit(queue, event, terminal=True)
        assert not queue.events
    else:
        await executor._emit(queue, event, terminal=True)
        assert len(queue.events) == 1
        assert queue.events[0].status.state == TaskState.TASK_STATE_COMPLETED
        if action == "replace":
            assert dict(queue.events[0].metadata) == {"projected": True}
        else:
            assert queue.events[0] is event


@pytest.mark.asyncio
async def test_non_terminal_projection_reject_and_invalid_result_raise(monkeypatch):
    pytest.importorskip("a2a.types")
    from a2a.types import TaskState, TaskStatus, TaskStatusUpdateEvent

    from agent_gateway.channel_manager.protocol.a2a import a2a_connect
    from agent_gateway.extensions_v2.business_models import Rejected

    event = TaskStatusUpdateEvent(
        task_id="task-1", context_id="ctx-1", status=TaskStatus(state=TaskState.TASK_STATE_WORKING),
    )
    for result in (Rejected("FORBIDDEN", "blocked"), object()):
        async def invoke(name, source, native, result=result):
            return result

        monkeypatch.setattr(a2a_connect, "invoke_business", invoke)
        queue = _FakeEventQueue()
        with pytest.raises(RuntimeError):
            await _A2AAgentExecutor(build_channel())._emit(queue, event)
        assert not queue.events


@pytest.mark.asyncio
@pytest.mark.parametrize("reject", [False, True])
async def test_cancel_projection_always_closes_and_retains_pending(monkeypatch, reject):
    pytest.importorskip("a2a.types")
    from a2a.types import TaskState, TaskStatusUpdateEvent

    from agent_gateway.channel_manager.protocol.a2a import a2a_connect
    from agent_gateway.extensions_v2.business_models import Dropped, Rejected

    async def invoke(name, source, native):
        return Rejected("FORBIDDEN", "blocked") if reject else Dropped("filtered")

    monkeypatch.setattr(a2a_connect, "invoke_business", invoke)
    channel = build_channel()
    channel._pending["task-1"] = object()
    queue = _FakeEventQueue()
    await _A2AAgentExecutor(channel).cancel(_FakeContext(), queue)
    assert queue.closed
    # The pending entry stays until execute() consumes the canceled terminal
    # event and clears it in its own finally block.
    assert "task-1" in channel._pending
    assert len(queue.events) == 1
    assert isinstance(queue.events[0], TaskStatusUpdateEvent)
    assert queue.events[0].status.state == TaskState.TASK_STATE_CANCELED
