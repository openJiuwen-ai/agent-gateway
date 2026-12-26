"""MessageHandler unit tests."""

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest
from e2a.agent_models import AgentResponseChunk
from e2a.gateway_normalize import e2a_from_agent_fields
from e2a.message import (
    TEAM_ATTACH_ONLY_PARAM,
    EventType,
    Message,
    ReqMethod,
)
from e2a.wire_codec import encode_agent_chunk_for_wire, parse_agent_server_wire_chunk

from agent_gateway.message_handler.message_handler import ChannelMode, MessageHandler
from tests._support.null_session_login_bindings import NullSessionLoginBindings


_APPROVAL_SCHEMA = "openjiuwen.skill_evolution_approval.v1"
_APPROVAL_SOURCE = "skill_evolution_approval"
_INTERRUPT_APPROVAL_META = {
    "event_kind": "approval",
    "rail_kind": "regular",
    "approval_kind": "evolve",
    "approval_transport": "interrupt",
}


class _FakeAgentClient:
    sent_requests: list[object] = []
    sent_stream_requests: list[object] = []
    stream_payloads: list[dict[str, object]] = []
    response_payload: dict[str, object] = {
        "event_type": "chat.interrupt_result",
        "message": "当前没有可取消的团队任务",
        "success": False,
    }

    @staticmethod
    async def send_request(env: object) -> SimpleNamespace:
        _FakeAgentClient.sent_requests.append(env)
        return SimpleNamespace(
            request_id="interrupt-1",
            channel_id="feishu_enterprise",
            ok=True,
            payload=dict(_FakeAgentClient.response_payload),
            metadata=None,
        )

    @staticmethod
    async def send_request_stream(env: object) -> AsyncIterator[object]:
        _FakeAgentClient.sent_stream_requests.append(env)
        for index, payload in enumerate(_FakeAgentClient.stream_payloads):
            yield SimpleNamespace(
                request_id=getattr(env, "request_id", "") or f"stream-{index}",
                channel_id=getattr(env, "channel", "") or "web",
                payload=payload,
                is_complete=False,
            )


class _TestMessageHandler(MessageHandler):
    @classmethod
    def create(cls) -> "_TestMessageHandler":
        setattr(MessageHandler, "_instance", None)
        setattr(cls, "_instance", None)
        _FakeAgentClient.sent_requests = []
        _FakeAgentClient.sent_stream_requests = []
        _FakeAgentClient.stream_payloads = []
        return cls(_FakeAgentClient(), session_login_bindings=NullSessionLoginBindings())

    def seed_pending_evolution_approval(
        self,
        session_id: str,
        request_id: str,
    ) -> None:
        coordinator = getattr(self, "_evolution_approval")
        coordinator.mark_pending(session_id, request_id)

    def seed_session_evolution_in_progress(self, session_id: str) -> None:
        coordinator = getattr(self, "_evolution_approval")
        coordinator.mark_session_in_progress(session_id)

    def seed_queued_supplement_input(
        self,
        session_id: str,
        payload: dict[str, object],
    ) -> None:
        coordinator = getattr(self, "_evolution_approval")
        coordinator.queue_supplement(
            session_id,
            str(payload.get("new_input") or ""),
            payload.get("attachments") if isinstance(payload.get("attachments"), list) else None,
        )

    async def handle_evolution_chunk(
        self,
        chunk: SimpleNamespace,
        session_id: str,
        request_metadata: dict[str, object] | None = None,
    ) -> None:
        handler = getattr(self, "_handle_evolution_chunk")
        await handler(chunk, session_id, request_metadata)

    async def handle_agent_server_push(self, wire: dict[str, object]) -> None:
        await self._handle_agent_server_push(wire)

    async def complete_evolution_approval_if_current(
        self,
        msg: Message,
        answered_request_id: str,
    ) -> None:
        completer = getattr(self, "_complete_evolution_approval_if_current")
        await completer(msg, answered_request_id)

    def pending_evolution_approval(self, session_id: str) -> str | None:
        coordinator = getattr(self, "_evolution_approval")
        return coordinator.pending_request_id(session_id)

    def deferred_evolution_approvals(self, session_id: str) -> list[str]:
        coordinator = getattr(self, "_evolution_approval")
        return coordinator.deferred_request_ids(session_id)

    def has_session_evolution_in_progress(self, session_id: str) -> bool:
        coordinator = getattr(self, "_evolution_approval")
        return coordinator.is_session_in_progress(session_id)

    def queued_supplement_input(self, session_id: str) -> dict[str, object] | None:
        coordinator = getattr(self, "_evolution_approval")
        return coordinator.queued_supplement(session_id)

    def user_message_queue_empty(self) -> bool:
        user_messages = getattr(self, "_user_messages")
        return user_messages.empty()

    def pending_session_cancel(self, session_id: str) -> asyncio.Task | None:
        pending = getattr(self, "_pending_session_cancels")
        return pending.get(session_id)

    def should_emit_processing_status_for_stream(self, msg: Message) -> bool:
        return self._should_emit_processing_status_for_stream(msg)

    async def cancel_agent_work_for_session(
        self,
        msg: Message,
        old_sid: str | None,
        *,
        publish_interrupt_result: bool = True,
        agent_notify: str = "await",
    ) -> None:
        await self._cancel_agent_work_for_session(
            msg,
            old_sid,
            publish_interrupt_result=publish_interrupt_result,
            agent_notify=agent_notify,  # type: ignore[arg-type]
        )

    def build_queued_chat_send_message(
        self,
        msg: Message,
        new_input: str,
        original_request: str = "",
    ) -> Message:
        return self._build_queued_chat_send_message(
            msg,
            new_input,
            original_request=original_request,
        )

    def remember_user_query_context(self, msg: Message) -> None:
        self._remember_user_query_context(msg)

    def get_session_last_user_query(self, session_id: str) -> str:
        return self._get_session_last_user_query(session_id)

    async def _trigger_before_chat_request_hook(self, msg: Message) -> None:
        return None


def _message(req_method: ReqMethod) -> Message:
    return Message(
        id="req-1",
        type="req",
        channel_id="web",
        session_id="sess-1",
        params={},
        timestamp=0,
        ok=True,
        req_method=req_method,
        is_stream=True,
    )


def _answer_message(params: dict[str, object]) -> Message:
    return Message(
        id="answer-1",
        type="req",
        channel_id="web",
        session_id="sess-1",
        params=params,
        timestamp=0,
        ok=True,
        req_method=ReqMethod.CHAT_ANSWER,
        is_stream=False,
    )


def _chat_send_message(params: dict[str, object]) -> Message:
    return Message(
        id="chat-send-1",
        type="req",
        channel_id="web",
        session_id="sess-1",
        params=params,
        timestamp=0,
        ok=True,
        req_method=ReqMethod.CHAT_SEND,
        is_stream=False,
    )


def _stream_chat_send_message(params: dict[str, object]) -> Message:
    msg = _chat_send_message(params)
    msg.is_stream = True
    return msg


def _evolution_question_chunk(
    request_id: str,
    *,
    include_approval_context: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        channel_id="web",
        request_id="stream-1",
        payload=_evolution_question_payload(
            request_id,
            include_approval_context=include_approval_context,
        ),
    )


def _evolution_question_payload(
    request_id: str,
    *,
    include_approval_context: bool = False,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "event_type": "chat.ask_user_question",
        "request_id": request_id,
        "questions": [{"header": "x"}],
    }
    if include_approval_context:
        payload.update(
            {
                "source": _APPROVAL_SOURCE,
                "approval_schema": _APPROVAL_SCHEMA,
            }
        )
    return payload


async def _deliver_evolution_question(
    handler: _TestMessageHandler,
    path: str,
    request_id: str,
    metadata: dict[str, object] | None = None,
) -> None:
    payload = _evolution_question_payload(request_id)
    if path == "stream":
        _FakeAgentClient.stream_payloads = [payload]
        await handler.process_stream(
            SimpleNamespace(request_id="stream-1", channel="web", params={}),
            "sess-1",
            metadata,
            emit_processing_status=False,
        )
        return

    await handler.handle_agent_server_push(
        {
            "request_id": "stream-1",
            "channel_id": "web",
            "session_id": "sess-1",
            "is_complete": False,
            "payload": payload,
            "metadata": metadata or {},
        }
    )


def _interrupt_approval_meta() -> dict[str, str]:
    return dict(_INTERRUPT_APPROVAL_META)


def _approval_answer_params(
    request_id: str,
    selected_options: list[str],
    *,
    query: str | None = None,
    evolution_meta: dict[str, str] | None = None,
) -> dict[str, object]:
    params: dict[str, object] = {
        "request_id": request_id,
        "answers": [{"selected_options": selected_options}],
        "source": _APPROVAL_SOURCE,
        "approval_schema": _APPROVAL_SCHEMA,
    }
    if query is not None:
        params["query"] = query
    if evolution_meta is not None:
        params["evolution_meta"] = evolution_meta
    return params


def _is_finished_processing_status(msg: object) -> bool:
    payload = getattr(msg, "payload", None)
    return (
        isinstance(payload, dict)
        and payload.get("event_type") == "chat.processing_status"
        and payload.get("is_processing") is False
    )


def _has_finished_processing_status(outputs: list[object]) -> bool:
    return any(_is_finished_processing_status(msg) for msg in outputs)


async def _wait_for_pending_clear(
    handler: _TestMessageHandler,
    *,
    require_stream_request: bool = False,
    require_queued_supplement: bool = False,
) -> None:
    for _ in range(20):
        has_queued_supplement = any(
            isinstance(getattr(request, "params", None), dict)
            and "supplement_input" in request.params
            for request in _FakeAgentClient.sent_stream_requests
        )
        if (
            handler.pending_evolution_approval("sess-1") is None
            and (not require_stream_request or _FakeAgentClient.sent_stream_requests)
            and (not require_queued_supplement or has_queued_supplement)
        ):
            return
        await asyncio.sleep(0.05)


def _assert_evolution_state_cleared(handler: _TestMessageHandler) -> None:
    assert handler.pending_evolution_approval("sess-1") is None
    assert handler.has_session_evolution_in_progress("sess-1") is False
    assert handler.queued_supplement_input("sess-1") is None


def _control_message() -> Message:
    return Message(
        id="control-1",
        type="req",
        channel_id="feishu_enterprise",
        session_id="sess-1",
        params={"mode": "team"},
        timestamp=0,
        ok=True,
        req_method=ReqMethod.CHAT_SEND,
        is_stream=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    None,
    {},
    {"is_complete": True},
    {"is_complete": True, "execution_id": "execution-1"},
])
async def test_terminal_stream_sentinel_is_not_published(payload: dict[str, object] | None) -> None:
    handler = _TestMessageHandler.create()

    published = await handler.publish_stream_chunk(
        SimpleNamespace(
            channel_id="team",
            request_id="terminal-sentinel",
            payload=payload,
            is_complete=True,
            metadata={"route": "stream"},
        ),
        session_id="sess-1",
    )

    assert published is False
    assert await handler.consume_robot_messages(timeout=0) is None


@pytest.mark.asyncio
async def test_execution_completion_marker_is_filtered_after_e2a_roundtrip() -> None:
    handler = _TestMessageHandler.create()
    payloads = [
        {"event_type": "chat.final", "content": "command result", "execution_id": "execution-1"},
        {"is_complete": True, "execution_id": "execution-1"},
    ]
    published = []
    for sequence, payload in enumerate(payloads):
        chunk = AgentResponseChunk(
            request_id="command-request", channel_id="web", payload=payload,
            is_complete=sequence == 1,
        )
        wire = encode_agent_chunk_for_wire(chunk, response_id="command-request", sequence=sequence)
        decoded = parse_agent_server_wire_chunk(wire)
        published.append(await handler.publish_stream_chunk(decoded, session_id="sess-1"))

    assert published == [True, False]
    result = await handler.consume_robot_messages(timeout=0)
    assert result is not None
    assert result.event_type is EventType.CHAT_FINAL
    assert result.payload["content"] == "command result"
    assert result.payload["execution_id"] == "execution-1"
    assert await handler.consume_robot_messages(timeout=0) is None


@pytest.mark.asyncio
async def test_cancel_for_empty_session_cleans_unscoped_stream_task() -> None:
    handler = _TestMessageHandler.create()
    started = asyncio.Event()

    async def pending() -> None:
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(pending())
    handler._stream_tasks["rid-none"] = task
    handler._stream_sessions["rid-none"] = None
    handler._stream_channels["rid-none"] = "web"
    await started.wait()
    assert await handler._cancel_agent_work_for_session(_message(ReqMethod.CHAT_CANCEL), None) is True
    assert task.cancelled()
    assert "rid-none" not in handler._stream_tasks
    assert "rid-none" not in handler._stream_sessions


@pytest.mark.asyncio
async def test_cancel_for_empty_session_keeps_unary_started_after_snapshot() -> None:
    handler = _TestMessageHandler.create()
    cancelled, release, started = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stubborn_stream() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Cancellation proves the snapshot is already taken.
            cancelled.set()
            await release.wait()
            raise

    async def pending() -> None:
        started.set()
        await asyncio.Event().wait()

    stream_task = asyncio.create_task(stubborn_stream())
    handler._stream_tasks["rid-stream"] = stream_task
    handler._stream_sessions["rid-stream"] = None
    handler._stream_channels["rid-stream"] = "web"
    old_unary = asyncio.create_task(pending())
    handler._non_stream_chat_tasks["rid-old"] = old_unary
    handler._non_stream_chat_messages["rid-old"] = Message(
        id="rid-old", type="req", channel_id="web", session_id=None, params={}, timestamp=0, ok=True,
    )
    await started.wait()
    newer = None
    operation = asyncio.create_task(
        handler._cancel_agent_work_for_session(_message(ReqMethod.CHAT_CANCEL), None),
    )
    try:
        await asyncio.wait_for(cancelled.wait(), timeout=5)
        newer = asyncio.create_task(pending())
        handler._non_stream_chat_tasks["rid-new"] = newer
        handler._non_stream_chat_messages["rid-new"] = Message(
            id="rid-new", type="req", channel_id="web", session_id=None, params={}, timestamp=0, ok=True,
        )
        release.set()
        assert await operation is True
        assert stream_task.cancelled()
        assert old_unary.cancelled()
        assert not newer.done()
        assert handler._non_stream_chat_tasks.get("rid-new") is newer
        assert "rid-stream" not in handler._stream_tasks
    finally:
        release.set()
        pending_tasks = [stream_task, old_unary] + ([newer] if newer is not None else [])
        for pending_task in pending_tasks:
            pending_task.cancel()
        await asyncio.gather(*pending_tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancel_for_empty_session_stops_unary_before_stream_exit() -> None:
    """Cancelling governance while a stream unwinds must not leave unary work running."""
    from unittest.mock import Mock

    handler = _TestMessageHandler.create()
    handler._clear_session_evolution_states = clear = Mock()
    stream_cancelled, release = asyncio.Event(), asyncio.Event()

    async def stubborn_stream() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stream_cancelled.set()
            await release.wait()
            raise

    unary_started = asyncio.Event()

    async def pending() -> None:
        unary_started.set()
        await asyncio.Event().wait()

    stream_task = asyncio.create_task(stubborn_stream())
    handler._stream_tasks["rid-stream"] = stream_task
    handler._stream_sessions["rid-stream"] = None
    handler._stream_channels["rid-stream"] = "web"
    unary_task = asyncio.create_task(pending())
    handler._non_stream_chat_tasks["rid-unary"] = unary_task
    handler._non_stream_chat_messages["rid-unary"] = Message(
        id="rid-unary", type="req", channel_id="web", session_id=None, params={}, timestamp=0, ok=True,
    )
    await unary_started.wait()
    operation = asyncio.create_task(
        handler._cancel_agent_work_for_session(_message(ReqMethod.CHAT_CANCEL), None),
    )
    try:
        await asyncio.wait_for(stream_cancelled.wait(), timeout=5)
        for _ in range(10):
            if unary_task.done():
                break
            await asyncio.sleep(0)
        # Unary targets are cancelled before governance waits for stream exit.
        assert unary_task.cancelled()
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
        # Even a cancelled governance pops tracking and clears session state.
        assert "rid-stream" not in handler._stream_tasks
        clear.assert_called_once_with(None)
    finally:
        release.set()
        await asyncio.gather(stream_task, unary_task, return_exceptions=True)
    assert stream_task.cancelled()
    assert unary_task.cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize(("payload", "complete"), [
    ({"event_type": "chat.final", "content": "", "execution_id": "execution-1"}, True),
    ({"is_complete": True, "content": "answer", "execution_id": "execution-1"}, True),
    ({"is_complete": True, "control_data": {"state": "ready"}, "execution_id": "execution-1"}, True),
    ({"is_complete": False, "execution_id": "execution-1"}, True),
    ({"is_complete": True, "execution_id": "execution-1"}, False),
])
async def test_execution_identity_does_not_hide_business_payloads(
    payload: dict[str, object], complete: bool,
) -> None:
    handler = _TestMessageHandler.create()
    published = await handler.publish_stream_chunk(
        AgentResponseChunk(
            request_id="business-request", channel_id="web", payload=payload, is_complete=complete,
        ),
        session_id="sess-1",
    )

    assert published is True
    result = await handler.consume_robot_messages(timeout=0)
    assert result is not None
    assert result.payload == payload
    assert result.payload["execution_id"] == "execution-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(("payload", "cancels_stream"), [
    (None, True),
    ({}, True),
    ({"is_complete": True}, True),
    ({"is_complete": True, "execution_id": "execution-1"}, False),
])
async def test_server_push_completion_keeps_legacy_cancellation_scope(
    monkeypatch, payload: dict[str, object] | None, cancels_stream: bool,
) -> None:
    handler = _TestMessageHandler.create()
    started = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()

    async def stream(env):
        try:
            started.set()
            await release.wait()
            yield AgentResponseChunk(
                request_id=env.request_id, channel_id="web", is_complete=True,
                payload={"event_type": "chat.final", "content": "remaining result",
                         "execution_id": "execution-1"},
            )
        finally:
            closed.set()

    monkeypatch.setattr(_FakeAgentClient, "send_request_stream", staticmethod(stream))
    env = e2a_from_agent_fields(
        request_id="push-completion", channel_id="web", session_id="sess-1",
        req_method=ReqMethod.CHAT_SEND, is_stream=True,
        params={"query": "hello", "mode": "agent.work.normal"},
    )
    task = asyncio.create_task(handler.process_stream(env, "sess-1", None))
    handler._register_stream_consumer(
        env, "sess-1", task, metadata=None, app_id="default", emit_processing_status=True,
    )
    try:
        await asyncio.wait_for(started.wait(), 2)
        wire = encode_agent_chunk_for_wire(
            AgentResponseChunk(
                request_id=env.request_id, channel_id="web", payload=payload, is_complete=True,
            ),
            response_id=env.request_id, sequence=0,
        )
        wire["session_id"] = "sess-1"
        await handler.handle_agent_server_push(wire)

        if cancels_stream:
            assert task.cancelling() == 1
            await asyncio.gather(task, return_exceptions=True)
        else:
            assert task.cancelling() == 0
            assert not task.done()
            assert handler._stream_tasks[env.request_id] is task
            assert await handler.consume_robot_messages(timeout=0) is None
            release.set()
            await asyncio.wait_for(task, 2)
            assert not task.cancelled()

        assert closed.is_set()
        assert env.request_id not in handler._stream_tasks
        assert env.request_id not in handler._stream_modes
        outputs = []
        while True:
            message = await handler.consume_robot_messages(timeout=0)
            if message is None:
                break
            outputs.append(message)
        finals = [msg for msg in outputs if msg.event_type is EventType.CHAT_FINAL]
        assert len(finals) == (0 if cancels_stream else 1)
        if finals:
            assert finals[0].payload["content"] == "remaining result"
        assert sum(_is_finished_processing_status(msg) for msg in outputs) == 1
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_interrupt_evolution_approval_marks_pending() -> None:
    handler = _TestMessageHandler.create()
    chunk = _evolution_question_chunk("call_123", include_approval_context=True)
    chunk.payload["evolution_meta"] = _interrupt_approval_meta()

    should_publish = await handler.publish_stream_chunk(
        chunk,
        session_id="sess-1",
        request_metadata={"k": "v"},
    )

    assert should_publish is True
    assert handler.pending_evolution_approval("sess-1") == "call_123"
    assert handler.user_message_queue_empty() is True
    out = await handler.consume_robot_messages(timeout=0)
    assert out is not None
    assert out.payload["request_id"] == "call_123"
    assert out.metadata == {"k": "v"}


def test_processing_status_is_only_emitted_for_chat_streams() -> None:
    handler = _TestMessageHandler.create()

    assert handler.should_emit_processing_status_for_stream(
        _message(ReqMethod.CHAT_SEND)
    ) is True
    assert handler.should_emit_processing_status_for_stream(
        _message(ReqMethod.HISTORY_GET)
    ) is False


def test_attach_only_stream_does_not_emit_processing_status() -> None:
    """An attach subscription must not raise or own the processing state."""
    handler = _TestMessageHandler.create()
    attach_message = _message(ReqMethod.CHAT_SEND)
    attach_message.params = {TEAM_ATTACH_ONLY_PARAM: True}

    assert handler.should_emit_processing_status_for_stream(attach_message) is False


def test_steer_stream_does_not_emit_processing_status() -> None:
    """STEER is a receipt-only inject; session busy stays owned by the parent turn."""
    handler = _TestMessageHandler.create()
    steer_message = _message(ReqMethod.CHAT_SEND)
    steer_message.params = {
        "query": "111",
        "input_mode": "steer",
        "expected_execution_id": "exec-1",
    }
    follow_up = _message(ReqMethod.CHAT_SEND)
    follow_up.params = {"query": "next", "input_mode": "follow_up"}
    ordinary = _message(ReqMethod.CHAT_SEND)
    ordinary.params = {"query": "hello"}

    assert handler.should_emit_processing_status_for_stream(steer_message) is False
    # follow_up may become an owning turn; keep emitting unless product says otherwise.
    assert handler.should_emit_processing_status_for_stream(follow_up) is True
    assert handler.should_emit_processing_status_for_stream(ordinary) is True


def test_steer_stream_does_not_block_processing_false() -> None:
    """A live STEER receipt stream must not strand parent is_processing=false."""
    handler = _TestMessageHandler.create()
    handler._stream_sessions["steer-1"] = "sess-1"
    handler._stream_emits_processing_status["steer-1"] = False
    handler._stream_methods["steer-1"] = ReqMethod.CHAT_SEND.value
    handler._stream_sessions["parent-1"] = "sess-1"
    handler._stream_emits_processing_status["parent-1"] = True
    handler._stream_methods["parent-1"] = ReqMethod.CHAT_SEND.value

    assert handler._session_has_streams_blocking_processing_false(
        "sess-1", exclude_rid="parent-1"
    ) is False


@pytest.mark.asyncio
async def test_attach_only_stream_does_not_block_processing_false() -> None:
    """A terminal is_processing=false must pass while an attach stream is live."""
    handler = _TestMessageHandler.create()
    _FakeAgentClient.stream_payloads = [
        {"event_type": "chat.delta", "request_id": "turn-1", "content": "hi"},
        {
            "event_type": "chat.processing_status",
            "request_id": "turn-1",
            "session_id": "sess-attach",
            "is_processing": False,
            "is_complete": True,
        },
    ]
    # Seed an in-flight attach stream on the same session (emit=False).
    getattr(handler, "_stream_emits_processing_status")["attach-1"] = False
    getattr(handler, "_stream_methods")["attach-1"] = ReqMethod.CHAT_SEND.value
    getattr(handler, "_stream_sessions")["attach-1"] = "sess-attach"
    getattr(handler, "_stream_modes")["attach-1"] = "team.work.normal"
    getattr(handler, "_stream_channels")["attach-1"] = "web"

    await handler.process_stream(
        SimpleNamespace(
            request_id="turn-1",
            channel="web",
            method=ReqMethod.CHAT_SEND.value,
            params={"query": "hi", "mode": "team.work.normal"},
        ),
        "sess-attach",
        None,
        emit_processing_status=True,
    )

    payloads = await _drain_robot_payloads_for_permission_resume(handler)
    assert any(
        p.get("event_type") == "chat.processing_status"
        and p.get("is_processing") is False
        for p in payloads
    ), "attach stream must not block the terminal processing_status=false"



@pytest.mark.asyncio
async def test_permission_resume_stream_keeps_processing_while_goal_stream_active() -> None:
    """command.goal (emit=False) still blocks processing_status=false on permission ack."""
    handler = _TestMessageHandler.create()
    _FakeAgentClient.stream_payloads = [
        {"event_type": "runtime.accepted", "request_id": "perm-1"},
    ]
    # Seed an in-flight Goal stream on the same session (emit=False).
    getattr(handler, "_stream_emits_processing_status")["goal-1"] = False
    getattr(handler, "_stream_methods")["goal-1"] = ReqMethod.COMMAND_GOAL.value
    getattr(handler, "_stream_sessions")["goal-1"] = "sess-goal"
    getattr(handler, "_stream_modes")["goal-1"] = "agent"
    getattr(handler, "_stream_channels")["goal-1"] = "web"

    await handler.process_stream(
        SimpleNamespace(
            request_id="perm-1",
            channel="web",
            method=ReqMethod.CHAT_SEND.value,
            params={
                "source": "permission_interrupt",
                "request_id": "call_perm_1",
                "answers": [{"selected_options": ["allow_once"]}],
            },
        ),
        "sess-goal",
        None,
        emit_processing_status=True,
    )

    payloads = await _drain_robot_payloads_for_permission_resume(handler)
    assert not any(
        p.get("event_type") == "chat.processing_status"
        and p.get("is_processing") is False
        for p in payloads
    )
    # Goal tracking must still be present after the short resume stream exits.
    assert "goal-1" in getattr(handler, "_stream_sessions")


@pytest.mark.asyncio
async def test_chat_send_clears_processing_while_history_get_stream_active() -> None:
    """history.get must not block processing_status=false (unlike command.goal)."""
    handler = _TestMessageHandler.create()
    _FakeAgentClient.stream_payloads = [
        {"event_type": "chat.final", "content": "done"},
    ]
    getattr(handler, "_stream_emits_processing_status")["hist-1"] = False
    getattr(handler, "_stream_methods")["hist-1"] = ReqMethod.HISTORY_GET.value
    getattr(handler, "_stream_sessions")["hist-1"] = "sess-chat"
    getattr(handler, "_stream_modes")["hist-1"] = "agent"
    getattr(handler, "_stream_channels")["hist-1"] = "web"

    await handler.process_stream(
        SimpleNamespace(
            request_id="chat-1",
            channel="web",
            method=ReqMethod.CHAT_SEND.value,
            params={"query": "hello"},
        ),
        "sess-chat",
        None,
        emit_processing_status=True,
    )

    payloads = await _drain_robot_payloads_for_permission_resume(handler)
    assert any(
        p.get("event_type") == "chat.processing_status"
        and p.get("is_processing") is False
        for p in payloads
    )
    assert "hist-1" in getattr(handler, "_stream_sessions")


async def _drain_robot_payloads_for_permission_resume(handler: _TestMessageHandler) -> list[dict]:
    payloads: list[dict] = []
    while True:
        out = await handler.consume_robot_messages(timeout=0)
        if out is None:
            break
        if isinstance(out.payload, dict):
            payloads.append(out.payload)
    return payloads


def test_queued_supplement_message_instructs_todo_continuation():
    handler = _TestMessageHandler.create()
    msg = _message(ReqMethod.CHAT_CANCEL)

    queued = handler.build_queued_chat_send_message(
        msg,
        "删除 todo 列表里的提出改善意见",
        original_request=r"Analyze C:\repo\src\ui\screen-layout.ts",
    )

    assert queued.params["supplement_input"] == "删除 todo 列表里的提出改善意见"
    assert queued.params["original_request"] == r"Analyze C:\repo\src\ui\screen-layout.ts"
    assert r"C:\repo\src\ui\screen-layout.ts" in queued.params["query"]
    assert "继续执行当前会话 todo 列表中仍未完成" in queued.params["query"]
    assert "不要因为补充请求本身处理完成就询问用户下一步" in queued.params["query"]
    assert "上一轮正在输出的任务结果可能只展示了一部分" in queued.params["query"]
    assert "不要仅因为 todo 状态已经变为 completed 就跳过" in queued.params["query"]


def test_chat_send_query_context_is_remembered_for_supplement():
    handler = _TestMessageHandler.create()
    msg = _message(ReqMethod.CHAT_SEND)
    msg.params = {
        "query": r"Read C:\repo\src\ui\screen-layout.ts and summarize it",
    }

    handler.remember_user_query_context(msg)

    assert (
        handler.get_session_last_user_query("sess-1")
        == r"Read C:\repo\src\ui\screen-layout.ts and summarize it"
    )


@pytest.mark.asyncio
async def test_resolved_approval_replays_deferred_approval_before_supplement() -> None:
    handler = _TestMessageHandler.create()
    handler.seed_pending_evolution_approval("sess-1", "team_skill_evolve_old")
    handler.seed_session_evolution_in_progress("sess-1")
    handler.seed_queued_supplement_input("sess-1", {"new_input": "继续补充"})

    await handler.handle_evolution_chunk(
        _evolution_question_chunk("team_skill_evolve_new"),
        "sess-1",
        {"k": "v"},
    )
    await handler.complete_evolution_approval_if_current(
        _answer_message(_approval_answer_params("team_skill_evolve_old", ["接收"])),
        "team_skill_evolve_old",
    )

    out = await handler.consume_robot_messages(timeout=0)

    assert out is not None
    assert out.payload["event_type"] == "chat.ask_user_question"
    assert out.payload["request_id"] == "team_skill_evolve_new"
    assert out.metadata == {"k": "v"}
    assert handler.pending_evolution_approval("sess-1") == "team_skill_evolve_new"
    assert handler.queued_supplement_input("sess-1") == {"new_input": "继续补充"}
    assert _FakeAgentClient.sent_stream_requests == []


@pytest.mark.parametrize("path", ["stream", "server_push"])
@pytest.mark.asyncio
async def test_evolution_approval_paths_suppress_deferred_chunk(
    path: str,
) -> None:
    handler = _TestMessageHandler.create()
    handler.seed_pending_evolution_approval("sess-1", "team_skill_evolve_old")

    await _deliver_evolution_question(handler, path, "team_skill_evolve_new", {"k": "v"})

    assert handler.pending_evolution_approval("sess-1") == "team_skill_evolve_old"
    assert handler.deferred_evolution_approvals("sess-1") == ["team_skill_evolve_new"]
    assert await handler.consume_robot_messages(timeout=0) is None
    assert handler.user_message_queue_empty() is True


@pytest.mark.asyncio
async def test_handle_evolution_chunk_tracks_regular_approval_without_request_prefix() -> None:
    handler = _TestMessageHandler.create()

    await handler.handle_evolution_chunk(
        _evolution_question_chunk("approval_123", include_approval_context=True),
        "sess-1",
        {"k": "v"},
    )

    assert handler.pending_evolution_approval("sess-1") == "approval_123"


@pytest.mark.asyncio
async def test_interrupt_evolution_approval_chat_send_cleans_pending_and_releases_queued_supplement() -> None:
    handler = _TestMessageHandler.create()
    old_response_payload = dict(_FakeAgentClient.response_payload)
    _FakeAgentClient.response_payload = {"accepted": True}
    handler.seed_pending_evolution_approval("sess-1", "call_123")
    handler.seed_session_evolution_in_progress("sess-1")
    handler.seed_queued_supplement_input("sess-1", {"new_input": "继续补充"})
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(
            _chat_send_message(
                _approval_answer_params(
                    "call_123",
                    ["allow_once"],
                    query="",
                    evolution_meta=_interrupt_approval_meta(),
                )
            )
        )

        await _wait_for_pending_clear(
            handler,
            require_stream_request=True,
            require_queued_supplement=True,
        )

        _assert_evolution_state_cleared(handler)
        assert _FakeAgentClient.sent_requests == []
        sent_params = _FakeAgentClient.sent_stream_requests[0].params
        assert sent_params["request_id"] == "call_123"
        assert sent_params["source"] == _APPROVAL_SOURCE
        queued_params = _FakeAgentClient.sent_stream_requests[-1].params
        assert queued_params["supplement_input"] == "继续补充"
        assert queued_params["is_supplement"] is True
    finally:
        _FakeAgentClient.response_payload = old_response_payload
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_interrupt_evolution_approval_chat_send_without_supplement_finishes_processing() -> None:
    handler = _TestMessageHandler.create()
    old_response_payload = dict(_FakeAgentClient.response_payload)
    _FakeAgentClient.response_payload = {"accepted": True}
    handler.seed_pending_evolution_approval("sess-1", "call_123")
    handler.seed_session_evolution_in_progress("sess-1")
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(
            _chat_send_message(
                _approval_answer_params(
                    "call_123",
                    ["allow_once"],
                    evolution_meta=_interrupt_approval_meta(),
                )
            )
        )

        await _wait_for_pending_clear(handler)
        outputs = [
            await handler.consume_robot_messages(timeout=2),
            await handler.consume_robot_messages(timeout=2),
        ]

        _assert_evolution_state_cleared(handler)
        assert _FakeAgentClient.sent_requests == []
        assert _FakeAgentClient.sent_stream_requests[0].params["request_id"] == "call_123"
        assert _has_finished_processing_status(outputs)
    finally:
        _FakeAgentClient.response_payload = old_response_payload
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_interrupt_evolution_approval_chat_send_streams_resume_output() -> None:
    handler = _TestMessageHandler.create()
    _FakeAgentClient.stream_payloads = [
        {"event_type": "chat.delta", "content": "审批后继续展示"},
    ]
    handler.seed_pending_evolution_approval("sess-1", "call_123")
    handler.seed_session_evolution_in_progress("sess-1")
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(
            _chat_send_message(
                _approval_answer_params(
                    "call_123",
                    ["allow_once"],
                    evolution_meta=_interrupt_approval_meta(),
                )
            )
        )

        await _wait_for_pending_clear(handler, require_stream_request=True)
        outputs = [
            await handler.consume_robot_messages(timeout=2),
            await handler.consume_robot_messages(timeout=2),
            await handler.consume_robot_messages(timeout=2),
        ]

        _assert_evolution_state_cleared(handler)
        assert _FakeAgentClient.sent_requests == []
        assert _FakeAgentClient.sent_stream_requests[0].params["request_id"] == "call_123"
        assert any(
            getattr(msg, "payload", {}).get("content") == "审批后继续展示"
            for msg in outputs
            if msg is not None
        )
        assert _has_finished_processing_status(outputs)
    finally:
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_stale_interrupt_evolution_approval_chat_send_keeps_current_processing() -> None:
    handler = _TestMessageHandler.create()
    handler.seed_pending_evolution_approval("sess-1", "call_new")
    handler.seed_session_evolution_in_progress("sess-1")
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(
            _chat_send_message(
                _approval_answer_params(
                    "call_old",
                    ["allow_once"],
                    evolution_meta=_interrupt_approval_meta(),
                )
            )
        )

        await asyncio.sleep(0.05)

        assert handler.pending_evolution_approval("sess-1") == "call_new"
        assert handler.has_session_evolution_in_progress("sess-1") is True
        assert _FakeAgentClient.sent_requests == []
        assert _FakeAgentClient.sent_stream_requests == []
        assert await handler.consume_robot_messages(timeout=0) is None
    finally:
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_interrupt_evolution_approval_user_answer_is_dispatched_as_chat_send() -> None:
    handler = _TestMessageHandler.create()
    old_response_payload = dict(_FakeAgentClient.response_payload)
    _FakeAgentClient.response_payload = {"accepted": True}
    handler.seed_pending_evolution_approval("sess-1", "call_123")
    handler.seed_session_evolution_in_progress("sess-1")
    handler.seed_queued_supplement_input("sess-1", {"new_input": "继续补充"})
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(
            _answer_message(
                _approval_answer_params(
                    "call_123",
                    ["allow_once"],
                    evolution_meta=_interrupt_approval_meta(),
                )
            )
        )

        await _wait_for_pending_clear(
            handler,
            require_stream_request=True,
            require_queued_supplement=True,
        )

        assert handler.pending_evolution_approval("sess-1") is None
        assert _FakeAgentClient.sent_requests == []
        sent = _FakeAgentClient.sent_stream_requests[0]
        assert sent.method == ReqMethod.CHAT_SEND.value
        assert sent.is_stream is True
        assert sent.params["request_id"] == "call_123"
        assert sent.params["answers"] == [{"selected_options": ["allow_once"]}]
        queued_params = _FakeAgentClient.sent_stream_requests[-1].params
        assert queued_params["supplement_input"] == "继续补充"
    finally:
        _FakeAgentClient.response_payload = old_response_payload
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_stream_interrupt_evolution_approval_chat_send_cleans_pending() -> None:
    handler = _TestMessageHandler.create()
    handler.seed_pending_evolution_approval("sess-1", "call_123")
    handler.seed_session_evolution_in_progress("sess-1")
    handler.seed_queued_supplement_input("sess-1", {"new_input": "继续补充"})
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(
            _stream_chat_send_message(
                _approval_answer_params(
                    "call_123",
                    ["allow_once"],
                    query="",
                    evolution_meta=_interrupt_approval_meta(),
                )
            )
        )

        await _wait_for_pending_clear(
            handler,
            require_stream_request=True,
            require_queued_supplement=True,
        )

        _assert_evolution_state_cleared(handler)
        assert _FakeAgentClient.sent_stream_requests[0].params["request_id"] == "call_123"
        assert _FakeAgentClient.sent_stream_requests[-1].params["supplement_input"] == "继续补充"
    finally:
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_control_command_cancel_suppresses_interrupt_result() -> None:
    handler = _TestMessageHandler.create()

    await handler.cancel_agent_work_for_session(
        _control_message(),
        "sess-1",
        publish_interrupt_result=False,
    )

    assert len(_FakeAgentClient.sent_requests) == 1
    assert await handler.consume_robot_messages(timeout=0) is None


@pytest.mark.asyncio
async def test_default_cancel_publishes_interrupt_result() -> None:
    handler = _TestMessageHandler.create()

    await handler.cancel_agent_work_for_session(_control_message(), "sess-1")

    out = await handler.consume_robot_messages(timeout=0)
    assert out is not None
    assert out.payload == _FakeAgentClient.response_payload


@pytest.mark.asyncio
async def test_fire_and_forget_cancel_publishes_interrupt_result() -> None:
    handler = _TestMessageHandler.create()

    await handler.cancel_agent_work_for_session(
        _control_message(),
        "sess-1",
        agent_notify="fire_and_forget",
    )

    out = await handler.consume_robot_messages(timeout=0)
    assert out is not None
    assert out.payload == {
        "event_type": "chat.interrupt_result",
        "intent": "cancel",
        "success": True,
        "message": "任务已取消",
    }
    await asyncio.sleep(0)
    assert len(_FakeAgentClient.sent_requests) == 1


@pytest.mark.asyncio
async def test_fire_and_forget_cancel_forwards_cancelled_tools() -> None:
    """Background interrupt must still push chat.tool_result for cancelled tools."""
    handler = _TestMessageHandler.create()
    old_payload = dict(_FakeAgentClient.response_payload)
    _FakeAgentClient.response_payload = {
        "event_type": "chat.interrupt_result",
        "intent": "cancel",
        "success": True,
        "message": "任务已取消",
        "cancelled_tools": [
            {
                "tool_name": "task_tool",
                "tool_call_id": "call_spin",
                "result": "[Interrupted] Tool execution cancelled by user.",
                "status": "error",
            }
        ],
    }
    try:
        await handler.cancel_agent_work_for_session(
            _control_message(),
            "sess-1",
            agent_notify="fire_and_forget",
        )

        interrupt_out = await handler.consume_robot_messages(timeout=0)
        assert interrupt_out is not None
        assert interrupt_out.payload["event_type"] == "chat.interrupt_result"

        # Wait for fire-and-forget task to publish tool_result
        tool_out = None
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline:
            tool_out = await handler.consume_robot_messages(timeout=0.05)
            if tool_out is not None:
                break
            await asyncio.sleep(0.01)

        assert tool_out is not None
        assert tool_out.event_type.value == "chat.tool_result"
        assert tool_out.payload["tool_result"]["tool_call_id"] == "call_spin"
        assert "[Interrupted]" in tool_out.payload["tool_result"]["result"]
    finally:
        _FakeAgentClient.response_payload = old_payload


@pytest.mark.asyncio
async def test_forward_loop_cancel_intent_awaits_agent_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单 Agent cancel 仍等真实 AS 结果，但等待发生在转发循环之外。"""
    handler = _TestMessageHandler.create()
    notify_modes: list[str] = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def _spy_cancel(msg, old_sid, **kwargs):
        notify_modes.append(str(kwargs.get("agent_notify", "await")))
        started.set()
        await release.wait()
        return True

    monkeypatch.setattr(handler, "_cancel_agent_work_for_session", _spy_cancel)
    await handler.start_forwarding()
    try:
        cancel_msg = Message(
            id="cancel-await-interrupt",
            type="req",
            channel_id="web",
            session_id="sess-1",
            params={"intent": "cancel", "session_id": "sess-1"},
            timestamp=0.0,
            ok=True,
            req_method=ReqMethod.CHAT_CANCEL,
            is_stream=False,
            metadata={"ws_id": "ws-stop-1"},
        )
        await handler.publish_user_messages(cancel_msg)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert notify_modes == ["await"]
        assert handler.user_message_queue_empty()
        release.set()
        pending = handler.pending_session_cancel("sess-1")
        if pending is not None:
            await asyncio.wait_for(pending, timeout=2.0)
    finally:
        release.set()
        await handler.stop_forwarding()


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt_success", [True, False])
async def test_forward_loop_supplement_forwards_new_input_to_interrupt(monkeypatch, interrupt_success) -> None:
    """AgentServer needs the text marker to discard a superseded ask_user round."""
    handler = _TestMessageHandler.create()
    monkeypatch.setattr(_FakeAgentClient, "response_payload", {
        "event_type": "chat.interrupt_result", "success": interrupt_success,
    })
    await handler.start_forwarding()
    try:
        supplement_msg = Message(
            id="supplement-ask-user",
            type="req",
            channel_id="tui",
            session_id="sess-ask-user",
            params={
                "intent": "supplement",
                "new_input": "再执行一次",
                "mode": "agent.plan",
            },
            timestamp=0.0,
            ok=True,
            req_method=ReqMethod.CHAT_CANCEL,
            is_stream=False,
        )
        await handler.publish_user_messages(supplement_msg)

        deadline = asyncio.get_running_loop().time() + 2.0
        while (
            not _FakeAgentClient.sent_requests
            and asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.01)

        assert _FakeAgentClient.sent_requests
        interrupt_request = _FakeAgentClient.sent_requests[0]
        assert interrupt_request.params["intent"] == "supplement"
        assert interrupt_request.params["new_input"] == "再执行一次"

        deadline = asyncio.get_running_loop().time() + 2.0
        while (
            not _FakeAgentClient.sent_stream_requests
            and asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.01)
        assert len(_FakeAgentClient.sent_stream_requests) == 1
        follow_up_request = _FakeAgentClient.sent_stream_requests[0]
        assert follow_up_request.params["supplement_input"] == "再执行一次"
    finally:
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_forward_loop_supplement_scopes_cancel_and_preserves_context() -> None:
    handler = _TestMessageHandler.create()

    async def _long_run() -> None:
        await asyncio.sleep(3600)

    same_session_task = asyncio.create_task(_long_run())
    other_session_task = asyncio.create_task(_long_run())
    handler._stream_tasks.update(
        {"same-session": same_session_task, "other-session": other_session_task}
    )
    handler._stream_sessions.update(
        {"same-session": "sess-supplement", "other-session": "sess-other"}
    )

    attachments = [{"path": "notes.txt"}]
    supplement_msg = Message(
        id="supplement-context",
        type="req",
        channel_id="tui",
        session_id="sess-supplement",
        params={
            "intent": "supplement",
            "new_input": "继续执行",
            "trusted_dirs": [r"D:\repo"],
            "model_name": "model-x",
            "attachments": attachments,
        },
        timestamp=0.0,
        ok=True,
        req_method=ReqMethod.CHAT_CANCEL,
        is_stream=False,
        metadata={"cwd": r" D:\repo "},
    )
    state = handler.get_or_create_channel_state(supplement_msg)
    state.session_id = supplement_msg.session_id
    state.mode = ChannelMode.AGENT_WORK_PLAN
    continuation = handler._build_supplement_continuation_message(
        supplement_msg,
        "继续执行",
        {
            "cwd": r"D:\repo",
            "trusted_dirs": [r"D:\repo"],
            "mode": ChannelMode.AGENT_WORK_PLAN.value,
        },
        attachments,
    )
    assert continuation.metadata == supplement_msg.metadata
    assert continuation.metadata is not supplement_msg.metadata

    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(supplement_msg)

        deadline = asyncio.get_running_loop().time() + 2.0
        while (
            (
                not _FakeAgentClient.sent_requests
                or not _FakeAgentClient.sent_stream_requests
            )
            and asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.01)

        assert same_session_task.done()
        assert not other_session_task.done()

        interrupt_request = _FakeAgentClient.sent_requests[0]
        assert interrupt_request.params["cwd"] == r"D:\repo"
        assert interrupt_request.params["trusted_dirs"] == [r"D:\repo"]
        assert interrupt_request.params["mode"] == ChannelMode.AGENT_WORK_PLAN.value

        follow_up_request = _FakeAgentClient.sent_stream_requests[0]
        assert follow_up_request.params["cwd"] == r"D:\repo"
        assert follow_up_request.params["trusted_dirs"] == [r"D:\repo"]
        assert follow_up_request.params["mode"] == ChannelMode.AGENT_WORK_PLAN.value
        assert follow_up_request.params["model_name"] == "model-x"
        assert follow_up_request.params["attachments"] == attachments
        assert follow_up_request.channel_context["cwd"] == r" D:\repo "
    finally:
        await handler.stop_forwarding()
        for task in (same_session_task, other_session_task):
            task.cancel()
        await asyncio.gather(
            same_session_task,
            other_session_task,
            return_exceptions=True,
        )


@pytest.mark.asyncio
async def test_forward_loop_supplement_queues_during_evolution(monkeypatch) -> None:
    handler = _TestMessageHandler.create()
    attachments = [{"path": "notes.txt"}]
    supplement_msg = Message(
        id="supplement-queued",
        type="req",
        channel_id="tui",
        session_id="sess-evolution",
        params={
            "intent": "supplement",
            "new_input": "等待演进后继续",
            "attachments": attachments,
        },
        timestamp=0.0,
        ok=True,
        req_method=ReqMethod.CHAT_CANCEL,
        is_stream=False,
    )
    state = handler.get_or_create_channel_state(supplement_msg)
    state.session_id = supplement_msg.session_id
    handler.seed_session_evolution_in_progress(supplement_msg.session_id)

    async def _long_run() -> None:
        await asyncio.sleep(3600)

    active_task = asyncio.create_task(_long_run())
    handler._stream_tasks["active-session"] = active_task
    handler._stream_sessions["active-session"] = supplement_msg.session_id

    handled = asyncio.Event()
    original_handle_chat_cancel = handler._handle_chat_cancel

    async def _track_handle_chat_cancel(msg: Message) -> None:
        await original_handle_chat_cancel(msg)
        handled.set()

    monkeypatch.setattr(handler, "_handle_chat_cancel", _track_handle_chat_cancel)

    side_effects: list[str] = []
    original_cancel_non_stream = handler._cancel_non_stream_chat_tasks
    original_send_non_stream = handler._send_non_stream_agent_request
    original_enqueue_continuation = handler._enqueue_supplement_continuation

    async def _track_cancel_non_stream(*args, **kwargs) -> None:
        side_effects.append("cancel_non_stream")
        await original_cancel_non_stream(*args, **kwargs)

    async def _track_send_non_stream(*args, **kwargs):
        side_effects.append("agent_request")
        return await original_send_non_stream(*args, **kwargs)

    def _track_enqueue_continuation(*args, **kwargs) -> None:
        side_effects.append("continuation")
        original_enqueue_continuation(*args, **kwargs)

    monkeypatch.setattr(handler, "_cancel_non_stream_chat_tasks", _track_cancel_non_stream)
    monkeypatch.setattr(handler, "_send_non_stream_agent_request", _track_send_non_stream)
    monkeypatch.setattr(handler, "_enqueue_supplement_continuation", _track_enqueue_continuation)

    notifications: list[tuple[tuple[object, ...], dict[str, object]]] = []
    original_notify = handler._send_interrupt_result_notification

    async def _track_notify(*args, **kwargs) -> None:
        notifications.append((args, kwargs))
        await original_notify(*args, **kwargs)

    monkeypatch.setattr(handler, "_send_interrupt_result_notification", _track_notify)

    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(supplement_msg)

        await asyncio.wait_for(handled.wait(), timeout=2.0)

        assert handler.queued_supplement_input(supplement_msg.session_id) == {
            "new_input": "等待演进后继续",
            "attachments": attachments,
        }
        assert side_effects == []
        assert _FakeAgentClient.sent_requests == []
        assert _FakeAgentClient.sent_stream_requests == []
        assert not active_task.done()
        assert notifications == [
            (
                (
                    supplement_msg.id,
                    supplement_msg.channel_id,
                    supplement_msg.session_id,
                    "supplement",
                ),
                {"message": "已加入队列，等待演进完成"},
            )
        ]

        output = await handler.consume_robot_messages(timeout=0)
        assert output is not None
        assert isinstance(output.payload, dict)
        assert output.payload["event_type"] == "chat.interrupt_result"
        assert output.payload["intent"] == "supplement"
        assert output.payload["message"] == "已加入队列，等待演进完成"
    finally:
        await handler.stop_forwarding()
        active_task.cancel()
        await asyncio.gather(active_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_malformed_evolution_answer_does_not_stop_forward_loop() -> None:
    handler = _TestMessageHandler.create()
    await handler.start_forwarding()
    try:
        malformed = _answer_message({"source": [], "answers": []})
        follow_up = _answer_message({"source": "ordinary", "answers": []})
        follow_up.id = "answer-2"

        await handler.publish_user_messages(malformed)
        await handler.publish_user_messages(follow_up)

        deadline = asyncio.get_running_loop().time() + 2.0
        while (
            len(_FakeAgentClient.sent_requests) < 2
            and asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.01)

        assert len(_FakeAgentClient.sent_requests) == 2
        assert handler._forward_task is not None
        assert not handler._forward_task.done()
    finally:
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_stale_wake_handler_cannot_enqueue_after_stop() -> None:
    handler = _TestMessageHandler.create()
    await handler.start_forwarding()
    wake_handler = handler._runtime_wake_handler
    assert wake_handler is not None

    await handler.stop_forwarding()

    with pytest.raises(RuntimeError, match="not forwarding"):
        await wake_handler(_chat_send_message({"query": "late wake"}))
    assert handler.user_messages_size == 0


@pytest.mark.parametrize("source_event", ["runtime.error", "chat.error"])
def test_error_protocols_are_mapped_to_terminal_chat_error_for_stream_and_unary(
    source_event: str,
) -> None:
    source_payload = {"event_type": source_event, "error": "boom"}
    stream_message = MessageHandler._chunk_to_message(
        SimpleNamespace(
            request_id="stream-error",
            channel_id="web",
            payload=source_payload,
            is_complete=False,
            metadata=None,
            agent_ref=None,
        ),
        "sess-1",
    )
    unary_message = MessageHandler._response_to_message(
        SimpleNamespace(
            request_id="unary-error",
            channel_id="web",
            payload=source_payload,
            ok=False,
            metadata=None,
            agent_ref=None,
        ),
        "sess-1",
    )

    for message in (stream_message, unary_message):
        assert message.type == "event"
        assert message.event_type == EventType.CHAT_ERROR
        assert message.ok is False
        assert message.payload == {
            "event_type": "chat.error",
            "error": "boom",
            "is_complete": True,
        }

    from agent_gateway.channel_manager.protocol.a2a.a2a_connect import (
        A2AChannel,
    )
    from agent_gateway.channel_manager.tui.tui_channel import TuiChannel
    from agent_gateway.channel_manager.web.web_connect import WebChannel

    web_channel = WebChannel.__new__(WebChannel)
    web_frame = web_channel._serialize_frame(stream_message)
    tui_frame = json.loads(TuiChannel._serialize_frame(object(), stream_message))
    assert web_frame["event"] == "chat.error"
    assert tui_frame["event"] == "chat.error"
    assert A2AChannel.is_terminal_message(stream_message) is True
    assert A2AChannel.message_to_text(stream_message) == "boom"


def test_source_less_terminal_stream_error_uses_legacy_chat_error_protocol() -> None:
    message = MessageHandler._chunk_to_message(
        SimpleNamespace(
            request_id="stream-error",
            channel_id="web",
            payload={"error": "boom"},
            is_complete=True,
            metadata=None,
            agent_ref=None,
        ),
        "sess-1",
    )

    assert message.type == "event"
    assert message.event_type == EventType.CHAT_ERROR
    assert message.ok is False
    assert message.payload == {
        "event_type": "chat.error",
        "error": "boom",
        "is_complete": True,
    }


def test_source_less_failed_unary_without_chat_context_remains_response() -> None:
    message = MessageHandler._response_to_message(
        SimpleNamespace(
            request_id="rpc-error",
            channel_id="tui",
            payload={"error": "boom", "code": "BAD_REQUEST"},
            ok=False,
            metadata=None,
            agent_ref=None,
        ),
        "sess-1",
    )

    assert message.type == "res"
    assert message.ok is False
    assert message.payload == {"error": "boom", "code": "BAD_REQUEST"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_method", "request_params", "expected_type"),
    [
        (ReqMethod.PERMISSIONS_RULES_CREATE, {}, "res"),
        (ReqMethod.CHAT_SEND, {}, "event"),
        (ReqMethod.CHAT_RESUME, {}, "event"),
        (ReqMethod.CHAT_CANCEL, {"intent": "resume"}, "event"),
        (ReqMethod.CHAT_CANCEL, {"intent": "cancel"}, "res"),
        (ReqMethod.CHAT_ANSWER, {}, "event"),
        (ReqMethod.CHAT_SWARMFLOW_REPLY, {}, "event"),
    ],
)
async def test_non_stream_request_scopes_legacy_error_to_chat_methods(
    monkeypatch: pytest.MonkeyPatch,
    request_method: ReqMethod,
    request_params: dict[str, object],
    expected_type: str,
) -> None:
    handler = _TestMessageHandler.create()

    async def _failed_response(_env: object) -> SimpleNamespace:
        return SimpleNamespace(
            request_id="unary-error",
            channel_id="tui",
            payload={"error": "boom", "code": "BAD_REQUEST"},
            ok=False,
            metadata=None,
            agent_ref=None,
        )

    monkeypatch.setattr(handler, "_send_non_stream_agent_request", _failed_response)
    msg = Message(
        id="unary-error",
        type="req",
        channel_id="tui",
        session_id="sess-1",
        params=request_params,
        timestamp=0,
        ok=True,
        req_method=request_method,
        is_stream=False,
    )

    await handler._process_non_stream_request(
        msg,
        SimpleNamespace(
            method=request_method.value,
            request_id=msg.id,
        ),
    )
    out = await handler.consume_robot_messages(timeout=0)

    assert out is not None
    assert out.type == expected_type
    assert out.ok is False
    if expected_type == "event":
        assert out.event_type == EventType.CHAT_ERROR
        assert out.payload == {
            "event_type": "chat.error",
            "error": "boom",
            "code": "BAD_REQUEST",
            "is_complete": True,
        }
    else:
        assert out.payload == {"error": "boom", "code": "BAD_REQUEST"}
        from agent_gateway.channel_manager.tui.tui_channel import TuiChannel

        assert json.loads(TuiChannel._serialize_frame(object(), out)) == {
            "type": "res",
            "id": "unary-error",
            "ok": False,
            "payload": {"error": "boom", "code": "BAD_REQUEST"},
            "error": "boom",
            "code": "BAD_REQUEST",
        }


def test_message_handler_builds_explicit_gateway_cron_scheduler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _TestMessageHandler.create()
    captured: dict[str, object] = {}

    class _Scheduler:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(
        "agent_gateway.cron.scheduler.CronSchedulerService",
        _Scheduler,
    )
    store = object()
    client = object()

    scheduler = handler.create_cron_scheduler(store, client)

    assert isinstance(scheduler, _Scheduler)
    assert captured == {
        "store": store,
        "agent_client": client,
        "message_handler": handler,
    }


async def _governance_bus(monkeypatch):
    """Enable the real business event bus behind the managed cancel boundary."""
    from openjiuwen.core.events import Event, ExtensionEventBus, OPS_BUILD_EVENT_TYPE
    from agent_gateway.extensions_v2 import assembly, business_runtime
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return bus


def _governance_router():
    """Cancel boundary that runs the real business event with a stubbed native call."""
    from unittest.mock import AsyncMock
    from e2a.agent_models import AgentResponse
    from agent_gateway.extensions_v2.business_models import BusinessContext, CancelInput, Cancelled
    from agent_gateway.extensions_v2.business_runtime import invoke_business

    router = SimpleNamespace()
    router._send_cancel_native = AsyncMock(return_value=(
        Cancelled(({"session_id": "session", "run_id": None},)),
        AgentResponse(request_id="interrupt", channel_id="web", ok=True,
                      payload={"event_type": "chat.interrupt_result", "success": True}),
    ))

    async def send_cancel_business(env):
        response = None

        async def native(value):
            nonlocal response
            result, response = await router._send_cancel_native(value, env)
            return result

        await invoke_business(
            "gateway.southbound_cancel",
            CancelInput(
                BusinessContext(protocol="e2a", phase="southbound_cancel", session_id=env.session_id),
                source="managed_router",
            ),
            native,
        )
        if response is not None:
            return response
        return AgentResponse(
            request_id=str(env.request_id or ""),
            channel_id=str(env.channel or ""),
            ok=True,
            payload={
                "event_type": "chat.interrupt_result",
                "success": True,
                "session_id": str(env.session_id or ""),
            },
        )

    router._send_cancel_business = send_cancel_business
    return router


def _governance_handler(router):
    from unittest.mock import AsyncMock, Mock

    handler = _TestMessageHandler.create()

    async def send_in_child(env):
        return await asyncio.create_task(router._send_cancel_business(env))

    handler._send_non_stream_agent_request = send_in_child
    handler._send_cancelled_tool_results = AsyncMock()
    handler._finish_cancelled_cron_session_runs = AsyncMock()
    handler._clear_session_evolution_states = Mock()
    return handler


def _seed_governance_work(handler, rid, *, unary=False, scheduler=False, session="session"):
    task = asyncio.create_task(asyncio.Event().wait())
    if unary:
        handler._non_stream_chat_tasks[rid] = task
        handler._non_stream_chat_messages[rid] = Message(
            id=rid, type="req", channel_id="web", session_id=session, params={}, timestamp=0, ok=True,
        )
    else:
        handler._stream_tasks[rid] = task
        handler._stream_sessions[rid] = session
        handler._stream_channels[rid] = "web"
        if scheduler:
            handler._scheduler_stream_ids.add(rid)
    return task


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("outcome", [
    "native", "rejected", "takeover", "missing", "exception", "terminal", "terminal_run",
    "terminal_request", "terminal_team", "empty", "unscoped", "narrow", "narrow_tracked",
    "malformed",
])
async def test_interrupt_governance_uses_real_bus_final_result(monkeypatch, background, outcome):
    """Every managed cancel outcome stops local consumers; scope keys only narrow them."""
    from agent_gateway.extensions_v2.business_models import (
        AlreadyTerminal, Cancelled, CancelNotFound, Rejected,
    )

    bus = await _governance_bus(monkeypatch)
    router = _governance_router()
    if outcome == "exception":
        router._send_cancel_native.side_effect = RuntimeError("cancel transport failed")
    handler = _governance_handler(router)
    clear = handler._clear_session_evolution_states
    entered, release = asyncio.Event(), asyncio.Event()
    events = []

    async def middleware(event, ops, next_handler):
        events.append(event.event_type)
        native = None
        if outcome != "takeover":
            native = await next_handler(event)
        entered.set()
        await release.wait()
        if outcome == "native":
            return native
        if outcome == "rejected":
            return Rejected("FORBIDDEN", "final refusal")
        if outcome == "missing":
            return CancelNotFound()
        if outcome == "terminal_run":
            return AlreadyTerminal("selected-run")
        if outcome in ("terminal", "terminal_request", "terminal_team"):
            return AlreadyTerminal()
        if outcome == "empty":
            return Cancelled()
        if outcome == "unscoped":
            return Cancelled(({},))
        if outcome == "malformed":
            return Cancelled(("not-a-mapping",))
        if outcome.startswith("narrow"):
            return Cancelled(({"session_id": "session", "run_id": "other"},))
        return Cancelled(({"session_id": "session"},))

    bus.register_event_handler("gateway.southbound_cancel", middleware, {})
    tasks = [
        _seed_governance_work(handler, "stream"),
        _seed_governance_work(handler, "unary", unary=True),
        _seed_governance_work(handler, "cron", scheduler=True),
        _seed_governance_work(handler, "other-session", session="other"),
    ]
    old_stream, old_unary, cron, other_session = tasks
    scoped_params = {}
    if outcome == "terminal_run":
        scoped_params = {"run_id": "selected-run"}
        handler._stream_run_ids["stream"] = "selected-run"
    elif outcome == "terminal_request":
        scoped_params = {"target_request_id": "stream"}
    elif outcome == "terminal_team":
        scoped_params = {"target_team_id": "selected-team"}
        handler._stream_team_ids["stream"] = "selected-team"
    elif outcome == "narrow_tracked":
        handler._stream_run_ids["stream"] = "selected-run"
    message = Message(id="cancel", type="req", channel_id="web", session_id="session",
                      params=scoped_params, timestamp=0, ok=True)
    operation = asyncio.create_task(handler._cancel_agent_work_for_session(
        message, "session", channel_id="web", publish_interrupt_result=False,
        agent_notify="fire_and_forget" if background else "await",
    ))
    try:
        if outcome != "exception":
            await asyncio.wait_for(entered.wait(), timeout=5)
            assert not old_stream.done() and not old_unary.done()
            release.set()
        await operation
        if handler._fire_and_forget_tasks:
            await asyncio.gather(*list(handler._fire_and_forget_tasks))
        stream_governed = outcome != "narrow_tracked"
        assert old_stream.cancelled() is stream_governed
        assert old_unary.cancelled() is (outcome != "terminal_request")
        assert ("stream" not in handler._stream_tasks) is stream_governed
        assert not cron.done() and not other_session.done()
        assert events == ["gateway.southbound_cancel"]
        assert router._send_cancel_native.await_count == (0 if outcome == "takeover" else 1)
        if outcome in ("narrow", "narrow_tracked", "terminal_run", "terminal_request", "terminal_team"):
            clear.assert_not_called()
        else:
            clear.assert_called_once_with("session")
        if outcome == "exception":
            handler._finish_cancelled_cron_session_runs.assert_not_awaited()
        else:
            handler._finish_cancelled_cron_session_runs.assert_awaited_once()
    finally:
        release.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("takeover", [True, False])
async def test_interrupt_governance_rejected_final_result_does_not_settle_cron(monkeypatch, takeover):
    """A handler rejection — before or after native success — is not a cancel ACK."""
    from unittest.mock import AsyncMock

    from agent_gateway.extensions_v2.business_models import Rejected

    bus = await _governance_bus(monkeypatch)
    router = _governance_router()
    handler = _governance_handler(router)
    del handler._finish_cancelled_cron_session_runs
    finish = AsyncMock()
    handler._cron_controller = SimpleNamespace(finish_cancelled_session_runs=finish)

    async def middleware(event, ops, next_handler):
        if not takeover:
            await next_handler(event)
        return Rejected("FORBIDDEN", "cancel denied")

    bus.register_event_handler("gateway.southbound_cancel", middleware, {})
    tasks = [_seed_governance_work(handler, "stream")]
    message = Message(id="cancel", type="req", channel_id="web", session_id="session",
                      params={}, timestamp=0, ok=True)
    try:
        accepted = await handler._cancel_agent_work_for_session(
            message, "session", channel_id="web", publish_interrupt_result=False,
        )
        assert accepted is False
        assert tasks[0].cancelled()
        assert ("stream" not in handler._stream_tasks)
        finish.assert_not_awaited()
        assert router._send_cancel_native.await_count == (0 if takeover else 1)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_interrupt_governance_keeps_newer_work(monkeypatch):
    """A stream started while the cancel is in flight stays alive and blocks cleanup."""
    from agent_gateway.extensions_v2.business_models import Cancelled

    bus = await _governance_bus(monkeypatch)
    router = _governance_router()
    handler = _governance_handler(router)
    entered, release = asyncio.Event(), asyncio.Event()

    async def middleware(event, ops, next_handler):
        await next_handler(event)
        entered.set()
        await release.wait()
        return Cancelled(({"session_id": "session"},))

    bus.register_event_handler("gateway.southbound_cancel", middleware, {})
    tasks = [
        _seed_governance_work(handler, "stream"),
        _seed_governance_work(handler, "unary", unary=True),
    ]
    old_stream, old_unary = tasks
    message = Message(id="cancel", type="req", channel_id="web", session_id="session",
                      params={}, timestamp=0, ok=True)
    operation = asyncio.create_task(handler._cancel_agent_work_for_session(
        message, "session", channel_id="web", publish_interrupt_result=False,
    ))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        newer = _seed_governance_work(handler, "newer")
        tasks.append(newer)
        release.set()
        await operation
        assert old_stream.cancelled() and old_unary.cancelled()
        assert not newer.done()
        assert handler._stream_tasks["newer"] is newer
        handler._clear_session_evolution_states.assert_not_called()
        # Cron waiters settle on the successful cancel ACK itself; newer work only
        # blocks the session-level evolution state cleanup.
        handler._finish_cancelled_cron_session_runs.assert_awaited_once()
    finally:
        release.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_interrupt_governance_keeps_evolution_state_for_unselected_old_task(monkeypatch):
    """A targeted result that skips a running old task keeps session-level state."""
    from agent_gateway.extensions_v2.business_models import Cancelled

    bus = await _governance_bus(monkeypatch)
    router = _governance_router()
    handler = _governance_handler(router)
    clear = handler._clear_session_evolution_states

    async def middleware(event, ops, next_handler):
        await next_handler(event)
        return Cancelled(({"session_id": "session", "run_id": "selected-run"},))

    bus.register_event_handler("gateway.southbound_cancel", middleware, {})
    tasks = [_seed_governance_work(handler, "old-stream")]
    old_stream = tasks[0]
    handler._stream_run_ids["old-stream"] = "another-run"
    message = Message(id="cancel", type="req", channel_id="web", session_id="session",
                      params={}, timestamp=0, ok=True)
    try:
        assert await handler._cancel_agent_work_for_session(
            message, "session", channel_id="web", publish_interrupt_result=False,
        ) is True
        assert not old_stream.done()
        assert handler._stream_tasks["old-stream"] is old_stream
        clear.assert_not_called()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_interrupt_governance_stops_consumers_when_cancelled():
    """A shutdown timeout cancels the cancel itself: consumers must still stop."""
    from unittest.mock import AsyncMock, Mock

    handler = _TestMessageHandler.create()
    entered = asyncio.Event()

    async def hang(_env):
        entered.set()
        await asyncio.Event().wait()

    handler._send_non_stream_agent_request = hang
    handler._finish_cancelled_cron_session_runs = AsyncMock()
    handler._clear_session_evolution_states = clear = Mock()
    tasks = [
        _seed_governance_work(handler, "stream"),
        _seed_governance_work(handler, "unary", unary=True),
    ]
    stream_task, unary_task = tasks
    message = Message(id="cancel", type="req", channel_id="web", session_id="session",
                      params={}, timestamp=0, ok=True)
    operation = asyncio.create_task(handler._cancel_agent_work_for_session(
        message, "session", channel_id="web", publish_interrupt_result=False,
    ))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert not stream_task.done()
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
        assert stream_task.cancelled() and unary_task.cancelled()
        assert "stream" not in handler._stream_tasks
        clear.assert_called_once_with("session")
        handler._finish_cancelled_cron_session_runs.assert_not_awaited()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_interrupt_governance_times_out_waiting_for_agent_response(monkeypatch):
    """A stalled AgentServer RPC must not delay local consumer cancellation."""
    from unittest.mock import AsyncMock, Mock
    from agent_gateway.message_handler import message_handler as message_handler_module

    monkeypatch.setattr(message_handler_module, "_CANCEL_GOVERNANCE_TIMEOUT_S", 0.05)
    handler = _TestMessageHandler.create()

    async def hang(_env):
        await asyncio.Event().wait()

    handler._send_non_stream_agent_request = hang
    handler._finish_cancelled_cron_session_runs = AsyncMock()
    handler._clear_session_evolution_states = clear = Mock()
    tasks = [
        _seed_governance_work(handler, "stream"),
        _seed_governance_work(handler, "unary", unary=True),
    ]
    stream_task, unary_task = tasks
    message = Message(id="cancel", type="req", channel_id="web", session_id="session",
                      params={}, timestamp=0, ok=True)
    try:
        assert await asyncio.wait_for(
            handler._cancel_agent_work_for_session(
                message, "session", channel_id="web", publish_interrupt_result=False,
            ),
            timeout=2,
        ) is False
        assert stream_task.cancelled() and unary_task.cancelled()
        assert "stream" not in handler._stream_tasks
        clear.assert_called_once_with("session")
        handler._finish_cancelled_cron_session_runs.assert_not_awaited()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_interrupt_governance_receipt_failure_still_stops_consumers(monkeypatch):
    """A failed ACP receipt is best effort: cancel, gather and cleanup still run."""
    from unittest.mock import AsyncMock

    bus = await _governance_bus(monkeypatch)
    router = _governance_router()
    handler = _governance_handler(router)
    handler._resolve_acp_internal_session_id = AsyncMock(return_value=("session", False))
    notified = []

    async def failing_notification(rid, *args, **kwargs):
        notified.append(rid)
        if rid == "stream":
            raise RuntimeError("acp receipt publish failed")

    handler._send_interrupt_result_notification = failing_notification
    tasks = [
        _seed_governance_work(handler, "stream"),
        _seed_governance_work(handler, "unary", unary=True),
    ]
    stream_task, unary_task = tasks
    handler._stream_channels["stream"] = "acp"
    message = Message(id="cancel", type="req", channel_id="acp", session_id="session",
                      params={}, timestamp=0, ok=True)
    try:
        assert await handler._cancel_agent_work_for_session(message, "session") is True
        assert "stream" in notified
        assert stream_task.cancelled() and unary_task.cancelled()
        assert "stream" not in handler._stream_tasks
        handler._clear_session_evolution_states.assert_called_once_with("session")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_interrupt_governance_hanging_acp_receipt_still_stops_consumers(monkeypatch):
    """A full outbound queue must not block local cancellation past the receipt timeout."""
    from unittest.mock import AsyncMock
    from agent_gateway.message_handler import message_handler as message_handler_module

    monkeypatch.setattr(message_handler_module, "_ACP_CANCEL_RECEIPT_TIMEOUT_S", 0.05)
    bus = await _governance_bus(monkeypatch)
    router = _governance_router()
    handler = _governance_handler(router)
    handler._resolve_acp_internal_session_id = AsyncMock(return_value=("session", False))
    handler._robot_messages = asyncio.Queue(maxsize=1)
    handler._robot_messages.put_nowait(Message(
        id="blocker", type="event", channel_id="acp", session_id="session",
        params={}, timestamp=0, ok=True,
    ))
    tasks = [
        _seed_governance_work(handler, "stream"),
        _seed_governance_work(handler, "unary", unary=True),
    ]
    stream_task, unary_task = tasks
    handler._stream_channels["stream"] = "acp"
    message = Message(id="cancel", type="req", channel_id="acp", session_id="session",
                      params={}, timestamp=0, ok=True)
    operation = asyncio.create_task(handler._cancel_agent_work_for_session(message, "session"))
    try:
        for _ in range(50):
            if stream_task.cancelled() and "stream" not in handler._stream_tasks:
                break
            await asyncio.sleep(0.02)
        # Local cancellation and tracking cleanup happen despite the stalled receipt.
        assert stream_task.cancelled() and unary_task.cancelled()
        assert "stream" not in handler._stream_tasks
        handler._clear_session_evolution_states.assert_called_once_with("session")
    finally:
        # Unblock the outbound queue so the trailing interrupt-result publish finishes.
        while not handler._robot_messages.empty():
            handler._robot_messages.get_nowait()
        assert await asyncio.wait_for(operation, timeout=2) is True
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("params,expected", [
    ({}, True),
    ({"run_id": "run-1"}, False),
    ({"target_request_id": "req-1"}, False),
])
async def test_cancelled_cron_finish_only_for_session_level_cancel(params, expected):
    """A run-scoped cancel must not settle every cron waiter of the session."""
    from unittest.mock import AsyncMock
    from e2a.agent_models import AgentResponse

    handler = _TestMessageHandler.create()
    finish = AsyncMock()
    handler._cron_controller = SimpleNamespace(finish_cancelled_session_runs=finish)
    env = SimpleNamespace(session_id="session", user_id="user", params={"intent": "cancel", **params})
    response = AgentResponse(request_id="request", channel_id="web", ok=True,
                             payload={"success": True})
    await handler._finish_cancelled_cron_session_runs(env, response)
    assert finish.await_count == (1 if expected else 0)
