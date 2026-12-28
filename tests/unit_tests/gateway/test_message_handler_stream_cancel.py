# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for gateway stream task cancellation before chat.send."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import TimeoutError as DatabaseTimeoutError
from e2a.agent_models import AgentResponseChunk
from e2a.gateway_normalize import e2a_from_agent_fields
from e2a.message import ReqMethod
from e2a import Message

from agent_gateway.message_handler.message_handler import ChannelMode, MessageHandler
from agent_gateway.message_handler import web_status_recovery as recovery
from agent_gateway.routing.session_sharing import SubRole
from tests._support.null_session_login_bindings import NullSessionLoginBindings


class _NoopStreamAgentClient:
    @staticmethod
    async def send_request_stream(env: object):
        if False:
            yield env


class _FakeAgentClient(_NoopStreamAgentClient):
    sent_requests: list[object] = []

    @staticmethod
    async def send_request(env: object) -> SimpleNamespace:
        _FakeAgentClient.sent_requests.append(env)
        return SimpleNamespace(
            request_id="interrupt-1",
            channel_id="tui",
            ok=True,
            payload={"event_type": "chat.interrupt_result", "success": True},
            metadata=None,
        )

class _DisconnectingStreamAgentClient:
    @staticmethod
    async def send_request(env: object) -> SimpleNamespace:
        raise AssertionError("stream disconnect test should not call send_request")

    @staticmethod
    async def send_request_stream(env: object):
        if False:  # pragma: no cover - keeps this an async generator
            yield env
        raise RuntimeError("AgentServer WebSocket connection closed")


class _HangingAgentClient(_NoopStreamAgentClient):
    @staticmethod
    async def send_request(env: object) -> SimpleNamespace:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

class _FailedCancelAgentClient(_NoopStreamAgentClient):
    @staticmethod
    async def send_request(env: object) -> SimpleNamespace:
        return SimpleNamespace(
            request_id="interrupt-failed",
            channel_id="tui",
            ok=True,
            payload={
                "event_type": "chat.interrupt_result",
                "success": False,
                "error": "session runtime cleanup failed",
            },
            metadata=None,
        )

    @staticmethod
    async def send_request_stream(env: object):
        if False:
            yield env


class _TestMessageHandler(MessageHandler):
    @classmethod
    def create(cls) -> "_TestMessageHandler":
        setattr(MessageHandler, "_instance", None)
        setattr(cls, "_instance", None)
        _FakeAgentClient.sent_requests = []
        return cls(
            _FakeAgentClient(),
            session_login_bindings=NullSessionLoginBindings(),
        )

    @classmethod
    def create_with_client(cls, client: object) -> "_TestMessageHandler":
        setattr(MessageHandler, "_instance", None)
        setattr(cls, "_instance", None)
        return cls(client, session_login_bindings=NullSessionLoginBindings())

    async def cancel_stream_tasks_for_channel(self, msg: Message) -> int:
        return await getattr(self, "_cancel_stream_tasks_for_channel")(msg)

    async def cancel_agent_work_for_session(self, msg: Message, session_id: str) -> None:
        await getattr(self, "_cancel_agent_work_for_session")(msg, session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(("session_id", "outcome"), [
    ("__cron___old", "completed"), ("web_new", "completed"),
    ("web_new", "paused"), ("web_new", "failed"),
])
async def test_permission_resume_releases_hold_independently_of_session_prefix(monkeypatch, session_id, outcome):
    from agent_gateway.cron.scheduler import CronSchedulerService

    class ResumeClient(_FakeAgentClient):
        @staticmethod
        async def send_request_stream(env):
            if outcome == "failed":
                raise RuntimeError("resume failed")
            yield AgentResponseChunk(
                request_id=env.request_id, channel_id="web",
                payload={"event_type": "chat.ask_user_question"} if outcome == "paused" else {
                    "event_type": "chat.processing_status", "is_processing": False,
                },
            )

    handler = _TestMessageHandler.create_with_client(ResumeClient())
    scheduler = object.__new__(CronSchedulerService)
    state = SimpleNamespace(exec_session_id=session_id, job_id="job", status="awaiting_approval")
    scheduler._runs = {"run": state}
    scheduler._jobs = {}
    scheduler._permission_hold = {"job": (float("inf"), session_id)}
    scheduler._schedule_hold_redis_clear = Mock()
    scheduler._now_fn = lambda: 123.0
    monkeypatch.setattr("agent_gateway.cron.delivery.live_bus.cron_live_bus.clear_session", Mock())
    mark = Mock(wraps=scheduler.mark_permission_resume_succeeded)
    handler.set_cron_controller(SimpleNamespace(mark_permission_resume_succeeded=mark))
    monkeypatch.setattr(handler, "_apply_session_login_owner", AsyncMock())
    monkeypatch.setattr(handler, "publish_stream_chunk", AsyncMock(return_value=True))
    monkeypatch.setattr(handler, "_publish_stream_error", AsyncMock())
    monkeypatch.setattr(handler, "_send_processing_status", AsyncMock())
    monkeypatch.setattr(handler, "_broadcast_task_global_running", AsyncMock())
    monkeypatch.setattr(handler, "_notify_chat_completed", Mock())
    envelope = e2a_from_agent_fields(
        request_id="approval-reply", channel_id="web", session_id=session_id,
        req_method=ReqMethod.CHAT_SEND, is_stream=True,
        params={"source": "permission_interrupt", "request_id": "approval", "answers": ["allow"]},
    )
    await handler.process_stream(envelope, session_id, None)
    if outcome == "completed":
        mark.assert_called_once_with(session_id)
        assert scheduler._permission_hold == {}
        assert state.status == "succeeded"
    else:
        mark.assert_not_called()
        assert "job" in scheduler._permission_hold
        assert state.status == "awaiting_approval"


@pytest.mark.asyncio
async def test_background_cron_cleanup_preserves_newer_stream_processing(monkeypatch):
    handler = _TestMessageHandler.create()
    monkeypatch.setattr(handler, "_send_processing_status", AsyncMock())
    monkeypatch.setattr(handler, "_broadcast_task_global_running", AsyncMock())
    envelope = e2a_from_agent_fields(
        request_id="cron-first", channel_id="web", session_id="session", req_method=ReqMethod.CHAT_SEND,
        params={"mode": "agent"}, metadata={"app_id": "default"}, is_stream=True,
    )
    await handler.register_background_stream(envelope, "session")
    newer = _seed_stream_task(handler, rid="next", channel_id="web", session_id="session")
    handler._stream_emits_processing_status["next"] = True
    try:
        await handler.finish_background_stream(envelope, "session")
        assert "cron-first" not in handler._stream_tasks
        assert handler._stream_tasks["next"] is newer
        assert not newer.done()
        assert handler._send_processing_status.await_count == 1
        assert handler._send_processing_status.call_args.kwargs["is_processing"] is True
    finally:
        newer.cancel()
        await asyncio.gather(newer, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(("enterprise", "mode", "legacy"), [
    (True, "team", False), (False, "team", True), (True, "agent", True),
])
async def test_background_team_status_ownership(monkeypatch, enterprise, mode, legacy):
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: enterprise)
    handler = _TestMessageHandler.create()
    monkeypatch.setattr(handler, "_send_processing_status", AsyncMock())
    monkeypatch.setattr(handler, "_broadcast_task_global_running", AsyncMock())
    envelope = e2a_from_agent_fields(
        request_id="cron-team", channel_id="web", session_id="session", req_method=ReqMethod.CHAT_SEND,
        params={"mode": mode}, metadata={"cron_session_stream": True}, is_stream=True,
    )
    await handler.register_background_stream(envelope, "session")
    assert handler._stream_sessions["cron-team"] == "session"
    await handler.finish_background_stream(envelope, "session")
    assert "cron-team" not in handler._stream_sessions
    sent = [call.kwargs["is_processing"] for call in handler._send_processing_status.await_args_list]
    assert sent == ([True, False] if legacy else [])
    if not legacy:
        assert handler._broadcast_task_global_running.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_received", [False, True])
async def test_background_cron_sends_only_one_processing_terminal(monkeypatch, terminal_received):
    handler = _TestMessageHandler.create()
    monkeypatch.setattr(handler, "_send_processing_status", AsyncMock())
    monkeypatch.setattr(handler, "_broadcast_task_global_running", AsyncMock())
    monkeypatch.setattr(handler, "_handle_evolution_chunk", AsyncMock(return_value=True))
    monkeypatch.setattr(handler, "publish_robot_messages", AsyncMock())
    envelope = e2a_from_agent_fields(
        request_id="cron-first", channel_id="web", session_id="session", req_method=ReqMethod.CHAT_SEND,
        params={"mode": "agent"}, metadata={"app_id": "default", "source": "cron", "cron": {"job_id": "job"}},
        is_stream=True,
    )
    await handler.register_background_stream(envelope, "session")
    if terminal_received:
        assert await handler.publish_stream_chunk(AgentResponseChunk(
            request_id="cron-first", channel_id="web", is_complete=False,
            payload={"event_type": "chat.processing_status", "is_processing": False, "is_complete": True},
        ), session_id="session", request_metadata={"cron_session_stream": True})
        published = handler.publish_robot_messages.await_args.args[0]
        assert published.metadata["source"] == "cron"
        assert published.metadata["cron"] == {"job_id": "job"}
    await handler.finish_background_stream(envelope, "session")
    assert handler._send_processing_status.await_count == (1 if terminal_received else 2)
    assert "cron-first" not in handler._stream_processing_finished
    assert "cron-first" not in handler._stream_sessions


@pytest.mark.asyncio
async def test_new_chat_is_registered_before_processing_true_is_published(monkeypatch):
    handler = _TestMessageHandler.create()
    monkeypatch.setattr(handler, "_broadcast_task_global_running", AsyncMock())
    monkeypatch.setattr(handler, "process_stream", AsyncMock())
    first = e2a_from_agent_fields(
        request_id="cron-first", channel_id="web", session_id="session", req_method=ReqMethod.CHAT_SEND,
        params={"mode": "agent"}, is_stream=True,
    )
    monkeypatch.setattr(handler, "_send_processing_status", AsyncMock())
    await handler.register_background_stream(first, "session")
    statuses = []

    async def publish_status(rid, session_id, channel_id, *, is_processing, **kwargs):
        statuses.append((rid, is_processing))
        if rid == "next" and is_processing:
            await handler.finish_background_stream(first, "session")

    monkeypatch.setattr(handler, "_send_processing_status", publish_status)
    msg = _chat_send_message(channel_id="web", session_id="session")
    msg.id = "next"
    envelope = e2a_from_agent_fields(
        request_id="next", channel_id="web", session_id="session", req_method=ReqMethod.CHAT_SEND,
        params={"mode": "agent"}, is_stream=True,
    )
    await handler._start_stream_task(msg, envelope, "next")
    await handler._stream_tasks["next"]
    assert statuses == [("next", True)]
    handler._pop_stream_tracking("next")


def _chat_send_message(
    *,
    channel_id: str = "tui",
    session_id: str = "sess_new",
    mode: str = "agent.plan",
) -> Message:
    return Message(
        id="req-new",
        type="req",
        channel_id=channel_id,
        session_id=session_id,
        params={"mode": mode, "query": "hello"},
        timestamp=0.0,
        ok=True,
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
    )


def _team_transport_message(
    *, request_id: str, method: ReqMethod, ws_id: str, mode: str = "team"
) -> Message:
    return Message(
        id=request_id,
        type="req",
        channel_id="web",
        session_id="sess-godview",
        params={"mode": mode},
        timestamp=0.0,
        ok=True,
        req_method=method,
        is_stream=method == ReqMethod.CHAT_SEND,
        metadata={"ws_id": ws_id, "user_id": "web-user"},
    )


def _seed_stream_task(
    handler: _TestMessageHandler,
    *,
    rid: str,
    channel_id: str,
    session_id: str,
) -> asyncio.Task:
    async def _long_run() -> None:
        await asyncio.sleep(3600)

    task = asyncio.create_task(_long_run())
    getattr(handler, "_stream_tasks")[rid] = task
    getattr(handler, "_stream_channels")[rid] = channel_id
    getattr(handler, "_stream_sessions")[rid] = session_id
    getattr(handler, "_stream_modes")[rid] = "agent.plan"
    getattr(handler, "_stream_emits_processing_status")[rid] = False
    return task


async def _drain_robot_messages(handler: _TestMessageHandler) -> list[Message]:
    messages: list[Message] = []
    while True:
        msg = await handler.consume_robot_messages(timeout=0.01)
        if msg is None:
            return messages
        messages.append(msg)


async def _wait_for_sent_request_count(count: int, timeout: float = 0.2) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while len(_FakeAgentClient.sent_requests) < count:
        if asyncio.get_running_loop().time() >= deadline:
            return
        await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_tui_non_stream_request_times_out_before_frontend_request(monkeypatch) -> None:
    handler = _TestMessageHandler.create_with_client(_HangingAgentClient())
    monkeypatch.setattr(
        "agent_gateway.routing.agent_request_timeout._TUI_DEFAULT_UNARY_TIMEOUT_SECONDS",
        0.01,
        raising=False,
    )
    msg = Message(
        id="tui-timeout-request",
        type="req",
        channel_id="tui",
        session_id="sess-tui-timeout",
        params={"value": "check"},
        timestamp=0.0,
        ok=True,
        req_method=ReqMethod.COMMAND_STATUS,
        is_stream=False,
    )
    env = e2a_from_agent_fields(
        request_id=msg.id,
        channel_id=msg.channel_id,
        session_id=msg.session_id,
        req_method=ReqMethod.COMMAND_STATUS,
        params=msg.params,
        is_stream=False,
        timestamp=0.0,
    )

    await asyncio.wait_for(
        handler._process_non_stream_request(msg, env),  # pylint: disable=protected-access
        timeout=0.2,
    )

    outputs = await _drain_robot_messages(handler)
    assert len(outputs) == 1
    assert outputs[0].ok is False
    assert outputs[0].payload == {
        "error": "AgentServer request timed out",
        "code": "AGENT_SERVER_TIMEOUT",
    }


@pytest.mark.asyncio
async def test_cancel_stream_tasks_only_affects_same_channel() -> None:
    handler = _TestMessageHandler.create()
    tui_task = _seed_stream_task(
        handler, rid="rid-tui", channel_id="tui", session_id="sess_old",
    )
    web_task = _seed_stream_task(
        handler, rid="rid-web", channel_id="web", session_id="sess_web",
    )

    # TUI is no longer single-user: different session on same channel does NOT cancel.
    cancelled = await handler.cancel_stream_tasks_for_channel(
        _chat_send_message(channel_id="tui", session_id="sess_new"),
    )

    assert cancelled == 0
    assert not tui_task.cancelled()
    assert not web_task.cancelled()
    assert "rid-tui" in getattr(handler, "_stream_tasks")
    assert "rid-web" in getattr(handler, "_stream_tasks")
    await asyncio.sleep(0)
    assert len(_FakeAgentClient.sent_requests) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
@pytest.mark.parametrize("close_error", [True, False])
async def test_stream_consumer_closes_suspended_dispatch_before_releasing_tracking(monkeypatch, cancel, close_error):
    from agent_gateway.southbound.orchestration.static.client import build_static_client

    msg = _chat_send_message(channel_id="web", session_id="session")
    env = e2a_from_agent_fields(
        request_id=msg.id, channel_id="web", session_id=msg.session_id,
        req_method=ReqMethod.CHAT_SEND, params=msg.params, is_stream=True,
    )
    client = build_static_client("ws://unused")
    handler = _TestMessageHandler.create_with_client(client)
    publishing = asyncio.Event()
    released = []

    async def source(current):
        try:
            yield AgentResponseChunk(request_id=current.request_id, channel_id="web", payload={"content": "first"})
        finally:
            await asyncio.sleep(0)
            released.append(handler._stream_tasks.get(current.request_id))
            if close_error:
                raise RuntimeError("close failed")

    async def publish(chunk, **kwargs):
        assert chunk.payload == {"content": "first"}
        publishing.set()
        if cancel:
            await asyncio.Event().wait()
        raise RuntimeError("publish failed")

    monkeypatch.setattr(client, "_send_request_stream_native", source)
    # Hold the dispatch iterator so garbage collection cannot do the consumer's job.
    stream = client.send_request_stream(env)
    monkeypatch.setattr(client, "send_request_stream", lambda _: stream)
    monkeypatch.setattr(handler, "publish_stream_chunk", publish)
    await handler._start_stream_task(msg, env, msg.id)
    task = handler._stream_tasks[msg.id]
    try:
        await asyncio.wait_for(publishing.wait(), timeout=2)
        if cancel:
            task.cancel()
        await asyncio.wait_for(task, timeout=2)
        assert released == [task]
        assert msg.id not in handler._stream_tasks
        assert msg.id not in handler._stream_sessions
        assert env._gateway_trace_outcome == ("cancelled" if cancel else "failed")
        outputs = await _drain_robot_messages(handler)
        errors = [m.payload["error"] for m in outputs if m.payload.get("event_type") == "chat.error"]
        if cancel:
            assert errors == []
        else:
            assert len(errors) == 1 and "publish failed" in errors[0]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await stream.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["cancel", "publish_error", "cancel_again"])
async def test_interrupted_stream_close_cannot_block_consumer(monkeypatch, caplog, ending):
    from agent_gateway.message_handler import message_handler as module

    cancel = ending != "publish_error"
    if ending != "cancel_again":
        monkeypatch.setattr(module, "_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS", 0.05)
    msg = _chat_send_message(channel_id="web", session_id="session")
    env = e2a_from_agent_fields(
        request_id=msg.id, channel_id="web", session_id=msg.session_id,
        req_method=ReqMethod.CHAT_SEND, params=msg.params, is_stream=True,
    )
    publishing = asyncio.Event()
    release = asyncio.Event()
    closing = asyncio.Future()
    close_cancelled = asyncio.Event()

    async def stream(current):
        try:
            yield AgentResponseChunk(request_id=current.request_id, channel_id="web", payload={"content": "first"})
        finally:
            closing.set_result(asyncio.current_task())
            try:
                await release.wait()
            except asyncio.CancelledError:
                close_cancelled.set()
                await release.wait()
                raise RuntimeError("late close failure") from None

    async def publish(chunk, **kwargs):
        publishing.set()
        if cancel:
            await asyncio.Event().wait()
        raise RuntimeError("publish failed")

    handler = _TestMessageHandler.create_with_client(SimpleNamespace(send_request_stream=stream))
    monkeypatch.setattr(handler, "publish_stream_chunk", publish)
    await handler._start_stream_task(msg, env, msg.id)
    consumer = handler._stream_tasks[msg.id]
    try:
        await asyncio.wait_for(publishing.wait(), 2)
        if cancel:
            consumer.cancel()
        closer = await asyncio.wait_for(closing, 2)
        if ending == "cancel_again":
            consumer.cancel()
        outputs = await _drain_robot_messages(handler)
        errors = [m.payload["error"] for m in outputs if m.payload.get("event_type") == "chat.error"]
        assert errors == ([] if cancel else ["publish failed"])
        done, _ = await asyncio.wait([consumer], timeout=1)
        assert consumer in done
        await consumer
        await asyncio.wait_for(close_cancelled.wait(), 1)
        assert closer in handler._fire_and_forget_tasks
        assert msg.id not in handler._stream_tasks
        assert msg.id not in handler._stream_sessions
        assert env._gateway_trace_outcome == ("cancelled" if cancel else "failed")
        assert ("Timed out closing stream" in caplog.text) == (ending != "cancel_again")
    finally:
        release.set()
        consumer.cancel()
        await asyncio.gather(consumer, *handler._fire_and_forget_tasks, return_exceptions=True)
    assert closer not in handler._fire_and_forget_tasks
    assert "late close failure" in caplog.text


@pytest.mark.asyncio
async def test_interrupted_iterator_without_aclose_keeps_original_error():
    class ReadOnlyStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise RuntimeError("stream read failed")

    handler = _TestMessageHandler.create_with_client(SimpleNamespace(send_request_stream=lambda _: ReadOnlyStream()))
    env = SimpleNamespace(request_id="no-close", channel="web", params={})
    await handler.process_stream(env, "session", None)
    outputs = await _drain_robot_messages(handler)
    assert [m.payload["error"] for m in outputs if m.payload.get("event_type") == "chat.error"] == ["stream read failed"]


@pytest.mark.asyncio
async def test_process_stream_publishes_error_and_stops_processing_on_connection_close() -> None:
    handler = _TestMessageHandler.create_with_client(_DisconnectingStreamAgentClient())
    env = SimpleNamespace(
        request_id="rid-stream-close",
        channel="web",
        params={"content": "hello"},
    )

    await handler.process_stream(
        env,
        session_id="sess-stream-close",
        request_metadata={"source": "test"},
    )

    outputs = await _drain_robot_messages(handler)
    payloads = [msg.payload for msg in outputs]

    assert any(
        payload.get("event_type") == "chat.error"
        and "AgentServer WebSocket connection closed" in payload.get("error", "")
        for payload in payloads
        if isinstance(payload, dict)
    )
    assert any(
        payload.get("event_type") == "chat.processing_status"
        and payload.get("is_processing") is False
        for payload in payloads
        if isinstance(payload, dict)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["success", "missing_terminal", "error", "cancel", "other_team"])
async def test_expert_stream_lifecycle_preserves_request_and_team_route(ending):
    started = asyncio.Event()

    class Client:
        async def send_request_stream(self, env):
            started.set()
            if ending == "error":
                raise RuntimeError("expert disconnected")
            if ending == "cancel":
                await asyncio.Event().wait()
            if ending in ("success", "other_team"):
                yield AgentResponseChunk(
                    request_id=env.request_id, channel_id="web",
                    payload={
                        "event_type": "chat.processing_status", "is_processing": False,
                        **({"team_id": "other", "source": "org_expert_direct"} if ending == "other_team" else {}),
                    },
                )

    handler = _TestMessageHandler.create_with_client(Client())
    owner = _seed_stream_task(handler, rid="owner", channel_id="web", session_id="session")
    handler._stream_emits_processing_status["owner"] = True
    other = _seed_stream_task(handler, rid="other", channel_id="web", session_id="session")
    handler._stream_emits_processing_status["other"] = True
    handler._stream_team_ids["other"] = "other"
    msg = _chat_send_message(channel_id="web", session_id="session", mode="team")
    msg.params["target_team_id"] = "expert"
    env = e2a_from_agent_fields(
        request_id=msg.id, channel_id="web", session_id="session",
        req_method=ReqMethod.CHAT_SEND, params=msg.params, is_stream=True, timestamp=0.0,
    )
    try:
        await handler._start_stream_task(msg, env, msg.id)
        task = handler._stream_tasks[msg.id]
        await started.wait()
        if ending == "cancel":
            task.cancel()
        await asyncio.wait_for(task, timeout=1)
        outputs = await _drain_robot_messages(handler)
        statuses = [message.payload for message in outputs if (
            message.payload.get("event_type") == "chat.processing_status"
            and message.payload.get("team_id") == "expert"
        )]
        assert [payload["is_processing"] for payload in statuses] == [True, False]
        assert all(payload["request_id"] == msg.id for payload in statuses)
        assert all(payload["source"] == "org_expert_direct" for payload in statuses)
        assert not owner.done() and not other.done()
        assert msg.id not in handler._stream_team_ids
        if ending == "error":
            error = next(message.payload for message in outputs if message.payload.get("event_type") == "chat.error")
            assert error["team_id"] == "expert"
            assert error["source"] == "org_expert_direct"
            assert error["request_id"] == msg.id
    finally:
        owner.cancel()
        other.cancel()
        await asyncio.gather(owner, other, return_exceptions=True)


@pytest.mark.asyncio
async def test_expert_terminal_cannot_swallow_owner_cleanup_or_block_it():
    class Client:
        async def send_request_stream(self, env):
            yield AgentResponseChunk(
                request_id=env.request_id, channel_id="web",
                payload={"event_type": "chat.processing_status", "is_processing": False,
                         "team_id": "expert", "source": "org_expert_direct"},
            )

    handler = _TestMessageHandler.create_with_client(Client())
    expert = _seed_stream_task(handler, rid="expert", channel_id="web", session_id="session")
    handler._stream_emits_processing_status["expert"] = True
    handler._stream_team_ids["expert"] = "expert"
    try:
        await handler.process_stream(
            SimpleNamespace(request_id="owner", channel="web", params={"mode": "team"}),
            "session", None,
        )
        statuses = [message.payload for message in await _drain_robot_messages(handler)
                    if message.payload.get("event_type") == "chat.processing_status"]
        assert len(statuses) == 2
        assert statuses[0]["team_id"] == "expert"
        assert statuses[1]["is_processing"] is False
        assert "team_id" not in statuses[1]
        assert not expert.done()
    finally:
        expert.cancel()
        await asyncio.gather(expert, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["", "org_root_background", "org_root_delivery"])
async def test_owner_status_with_team_identity_still_waits_for_other_owner_work(source):
    class Client:
        async def send_request_stream(self, env):
            yield AgentResponseChunk(
                request_id=env.request_id, channel_id="web",
                payload={"event_type": "chat.processing_status", "is_processing": False,
                         "team_name": "owner", "source": source},
            )

    handler = _TestMessageHandler.create_with_client(Client())
    owner = _seed_stream_task(handler, rid="owner-long", channel_id="web", session_id="session")
    handler._stream_emits_processing_status["owner-long"] = True
    try:
        await handler.process_stream(
            SimpleNamespace(request_id="owner-short", channel="web", params={"mode": "team"}),
            "session", None,
        )
        outputs = await _drain_robot_messages(handler)
        assert not any(message.payload.get("event_type") == "chat.processing_status" for message in outputs)
        assert not owner.done()
    finally:
        owner.cancel()
        await asyncio.gather(owner, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["cancel", "pause", "resume", "supplement"])
@pytest.mark.parametrize("owner_flag", [None, "organization_owner_stop", "organization_stop"])
async def test_targeted_interrupt_bypasses_session_wide_cancel(monkeypatch, intent, owner_flag):
    handler = _TestMessageHandler.create()

    async def _metadata(*args, **kwargs):
        return {"team_name": "owner"}

    monkeypatch.setattr(
        "agent_gateway.common.external_providers.provider",
        lambda _: SimpleNamespace(get_session_metadata_async=_metadata),
    )
    msg = _chat_send_message(channel_id="web", session_id="session", mode="team")
    msg.req_method = ReqMethod.CHAT_CANCEL
    msg.is_stream = False
    target = "owner" if owner_flag else "expert"
    msg.params.update({"target_team_id": target, "intent": intent})
    if owner_flag:
        msg.params[owner_flag] = True
    session_cancel = AsyncMock()
    monkeypatch.setattr(handler, "_cancel_agent_work_for_session", session_cancel)
    owner = _seed_stream_task(handler, rid="owner", channel_id="web", session_id="session")
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(msg)
        async with asyncio.timeout(2):
            while not _FakeAgentClient.sent_requests:
                await asyncio.sleep(0)
        env = _FakeAgentClient.sent_requests[0]
        assert env.params["target_team_id"] == target
        if owner_flag:
            assert env.params[owner_flag] is True
        assert env.params["intent"] == intent
        assert not owner.done()
        session_cancel.assert_not_awaited()
    finally:
        await handler.stop_forwarding()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["org_root_background", "org_root_delivery"])
async def test_org_root_terminal_is_the_stream_terminal(source):
    class Client:
        async def send_request_stream(self, env):
            yield AgentResponseChunk(
                request_id=env.request_id, channel_id="web",
                payload={"event_type": "chat.processing_status", "is_processing": False,
                         "team_id": "owner", "source": source},
            )

    handler = _TestMessageHandler.create_with_client(Client())
    await handler.process_stream(
        SimpleNamespace(request_id="owner", channel="web", params={"mode": "team"}),
        "session", None,
    )
    statuses = [message for message in await _drain_robot_messages(handler)
                if message.payload.get("event_type") == "chat.processing_status"]
    assert len(statuses) == 1
    assert statuses[0].payload["source"] == source


@pytest.mark.parametrize("mode,target,owner,expected", [
    # owner 未知（metadata 里没有 team_name）时保守判为「定向」：替代路径是会话级中断，
    # 会把 owner 团队正在跑的 turn 一起取消。交 AgentServer 裁决，由它明确报错。
    ("agent", "expert", "owner", False), ("team", "owner", "owner", False),
    ("team", "expert", "", True), ("team", "", "owner", False),
    ("team", "expert", "owner", True),
])
@pytest.mark.asyncio
async def test_targeted_cancel_requires_team_mode_and_a_target_that_is_not_a_known_owner(
    monkeypatch, mode, target, owner, expected
):
    handler = _TestMessageHandler.create()

    async def _metadata(*args, **kwargs):
        return {"team_name": owner}

    monkeypatch.setattr(
        "agent_gateway.common.external_providers.provider",
        lambda _: SimpleNamespace(get_session_metadata_async=_metadata),
    )
    msg = _chat_send_message(channel_id="web", session_id="session", mode=mode)
    msg.params["target_team_id"] = target
    assert await handler._is_targeted_expert_cancel(msg) is expected


@pytest.mark.asyncio
async def test_targeted_cancel_stays_targeted_when_metadata_unavailable(monkeypatch):
    """元数据传输失败（非"读为空"）时，定向取消不被放大成会话级取消。"""
    from agent_gateway.routing.session_metadata_remote import SessionMetadataRemoteUnavailable

    handler = _TestMessageHandler.create()

    async def _unavailable(*args, **kwargs):
        raise SessionMetadataRemoteUnavailable("session metadata read failed")

    monkeypatch.setattr(
        "agent_gateway.common.external_providers.provider",
        lambda _: SimpleNamespace(get_session_metadata_async=_unavailable),
    )
    msg = _chat_send_message(channel_id="web", session_id="session", mode="team")
    msg.req_method = ReqMethod.CHAT_CANCEL
    msg.is_stream = False
    msg.params.update({"target_team_id": "expert", "intent": "cancel"})

    # owner 未知 → 照常按定向取消转发（成员校验由 AgentServer 权威执行）
    assert await handler._is_targeted_expert_cancel(msg) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    TimeoutError(),
    DatabaseTimeoutError("QueuePool limit of size 8 overflow 0 reached, connection timed out, timeout 10.00"),
    RuntimeError("database driver failed"),
    ValueError("invalid stream response"),
])
@pytest.mark.parametrize("other_session", ["sess-failed", "sess-other"])
async def test_stream_failure_is_visible_and_later_requests_are_isolated(failure, other_session):
    class Client:
        fail = True

        async def send_request_stream(self, env):
            if self.fail:
                raise failure
            yield AgentResponseChunk(
                request_id=env.request_id,
                channel_id="web",
                payload={"event_type": "chat.final", "content": "done", "is_complete": True},
                is_complete=True,
            )

    client = Client()
    handler = _TestMessageHandler.create_with_client(client)
    other = _seed_stream_task(
        handler, rid="unrelated", channel_id="web", session_id=other_session,
    )
    handler._stream_emits_processing_status["unrelated"] = True

    async def send(request_id, session_id):
        msg = _chat_send_message(channel_id="web", session_id=session_id)
        msg.id = request_id
        msg.app_id = "app-4720"
        msg.metadata = {"ws_id": "ws-4720"}
        env = e2a_from_agent_fields(
            request_id=request_id, channel_id="web", session_id=session_id,
            req_method=ReqMethod.CHAT_SEND, params=msg.params, is_stream=True,
            timestamp=0.0,
        )
        await handler._start_stream_task(msg, env, request_id)
        task = handler._stream_tasks[request_id]
        await asyncio.wait_for(task, timeout=1.0)
        assert task.exception() is None
        assert request_id not in handler._stream_tasks
        assert request_id not in handler._stream_modes
        return await _drain_robot_messages(handler)

    try:
        outputs = await send("failed", "sess-failed")
        errors = [msg for msg in outputs if (msg.payload or {}).get("event_type") == "chat.error"]
        assert len(errors) == 1
        assert errors[0].ok is False
        assert errors[0].payload["is_complete"] is True
        assert errors[0].payload["error"]
        assert errors[0].metadata == {"ws_id": "ws-4720"}
        assert errors[0].app_id == "app-4720"
        assert not any((msg.payload or {}).get("event_type") == "chat.final" for msg in outputs)
        stopped = [
            msg for msg in outputs
            if (msg.payload or {}).get("event_type") == "chat.processing_status"
            and msg.payload.get("is_processing") is False
        ]
        if other_session == "sess-failed":
            assert stopped == []  # The same session still owns live work.
        else:
            assert len(stopped) == 1
            assert stopped[0].session_id == "sess-failed"
        assert not other.done()
        assert handler._stream_tasks["unrelated"] is other

        client.fail = False
        for request_id, session_id in (("retry", "sess-failed"), ("new", "sess-new")):
            outputs = await send(request_id, session_id)
            assert any((msg.payload or {}).get("content") == "done" for msg in outputs)
            assert not any((msg.payload or {}).get("event_type") == "chat.error" for msg in outputs)
            assert not other.done()

        client.fail = True
        outputs = await send("still-failing", "sess-new")
        assert any((msg.payload or {}).get("event_type") == "chat.error" for msg in outputs)
        assert not other.done()
    finally:
        other.cancel()
        await asyncio.gather(other, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["agent.plan", "team"])
async def test_chat_send_queue_continues_after_stream_failure(mode, monkeypatch):
    class Client:
        async def send_request_stream(self, env):
            if env.request_id.startswith("fail"):
                raise DatabaseTimeoutError("QueuePool limit of size 8: connection timed out")
            yield AgentResponseChunk(
                request_id=env.request_id, channel_id="web",
                payload={"event_type": "chat.final", "content": "done", "is_complete": True},
                is_complete=True,
            )

    handler = _TestMessageHandler.create_with_client(Client())
    handler._gateway_hook_handler = None
    monkeypatch.setattr(handler, "_trigger_before_chat_request_hook", AsyncMock())
    await handler.start_forwarding()
    try:
        for rid, sid in (("fail-1", "session-1"), ("retry", "session-1"),
                         ("new", "session-2"), ("fail-2", "session-2")):
            msg = _chat_send_message(channel_id="web", session_id=sid, mode=mode)
            msg.id = rid
            await handler.publish_user_messages(msg)
            outputs = []
            async with asyncio.timeout(2.0):
                while True:
                    output = await handler.consume_robot_messages(timeout=None)
                    outputs.append(output)
                    payload = output.payload or {}
                    if payload.get("event_type") == "chat.processing_status":
                        if payload.get("is_processing") is False:
                            break
            expected = "chat.error" if rid.startswith("fail") else "chat.final"
            assert any((output.payload or {}).get("event_type") == expected for output in outputs)
            assert handler._forward_task is not None
            assert not handler._forward_task.done()
            assert not handler._stream_tasks
    finally:
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_tui_no_longer_cancels_orphan_session() -> None:
    """TUI is no longer single-user: different session does not cancel orphan stream."""
    handler = _TestMessageHandler.create()
    orphan_task = _seed_stream_task(
        handler, rid="rid-orphan", channel_id="tui", session_id="sess_orphan",
    )

    cancelled = await handler.cancel_stream_tasks_for_channel(
        _chat_send_message(channel_id="tui", session_id="sess_new"),
    )

    assert cancelled == 0
    assert not orphan_task.cancelled()
    await asyncio.sleep(0)
    assert len(_FakeAgentClient.sent_requests) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["web", "acp"])
async def test_chat_send_only_cancels_matching_session(channel_id: str) -> None:
    handler = _TestMessageHandler.create()
    same_session_task = _seed_stream_task(
        handler, rid="rid-a", channel_id=channel_id, session_id="sess_a",
    )
    other_session_task = _seed_stream_task(
        handler, rid="rid-b", channel_id=channel_id, session_id="sess_b",
    )

    if channel_id == "acp":
        handler._acp_session_aliases["sess_a"] = "internal-a"

    cancelled = await handler.cancel_stream_tasks_for_channel(
        _chat_send_message(channel_id=channel_id, session_id="sess_a"),
    )

    assert cancelled == 1
    assert same_session_task.cancelled()
    assert not other_session_task.cancelled()
    await asyncio.sleep(0)
    assert [env.session_id for env in _FakeAgentClient.sent_requests] == [
        "internal-a" if channel_id == "acp" else "sess_a",
    ]


@pytest.mark.asyncio
async def test_ordinary_replacement_keeps_develop_cleanup_failure_behavior() -> None:
    handler = _TestMessageHandler.create_with_client(_FailedCancelAgentClient())
    old_task = _seed_stream_task(
        handler,
        rid="rid-old",
        channel_id="web",
        session_id="sess-replace",
    )

    cancelled = await handler.cancel_stream_tasks_for_channel(
        _chat_send_message(channel_id="web", session_id="sess-replace")
    )

    assert cancelled == 1
    assert old_task.cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["tui", "acp"])
async def test_chat_send_keeps_other_and_unbound_streams(channel_id: str) -> None:
    handler = _TestMessageHandler.create()
    _seed_stream_task(
        handler, rid="rid-peer", channel_id=channel_id, session_id="sess_resolved",
    )

    async def _long_run() -> None:
        await asyncio.sleep(3600)

    orphan_task = asyncio.create_task(_long_run())
    getattr(handler, "_stream_tasks")["rid-no-sid"] = orphan_task
    getattr(handler, "_stream_channels")["rid-no-sid"] = channel_id
    getattr(handler, "_stream_sessions")["rid-no-sid"] = None
    getattr(handler, "_stream_modes")["rid-no-sid"] = "agent.plan"
    getattr(handler, "_stream_emits_processing_status")["rid-no-sid"] = False

    cancelled = await handler.cancel_stream_tasks_for_channel(
        _chat_send_message(channel_id=channel_id, session_id="sess_new"),
    )

    assert cancelled == 0
    assert not orphan_task.cancelled()
    await asyncio.sleep(0)
    assert len(_FakeAgentClient.sent_requests) == 0


def test_team_chat_send_keeps_existing_team_stream() -> None:
    _should_cancel_existing_stream_before_chat_send = getattr(
        MessageHandler,
        "_should_cancel_existing_stream_before_chat_send",
    )

    assert not _should_cancel_existing_stream_before_chat_send(
        _chat_send_message(channel_id="web", session_id="sess_team", mode="team"),
    )
    assert not _should_cancel_existing_stream_before_chat_send(
        _chat_send_message(channel_id="web", session_id="sess_team", mode="code.team"),
    )
    assert not _should_cancel_existing_stream_before_chat_send(
        _chat_send_message(channel_id="web", session_id="sess_team", mode="team.plan"),
    )
    assert _should_cancel_existing_stream_before_chat_send(
        _chat_send_message(channel_id="web", session_id="sess_agent", mode="agent.plan"),
    )


def test_ask_user_answer_chat_send_keeps_existing_stream() -> None:
    _should_cancel_existing_stream_before_chat_send = getattr(
        MessageHandler,
        "_should_cancel_existing_stream_before_chat_send",
    )
    msg = _chat_send_message(
        channel_id="tui",
        session_id="sess_team",
        mode="team.plan",
    )
    msg.params.update(
        {
            "query": "",
            "source": "ask_user_interrupt",
            "request_id": "call_ask_1",
            "answers": [
                {
                    "question": "你希望用什么技术实现？",
                    "selected_options": ["浏览器（HTML/CSS/JS）"],
                }
            ],
        }
    )

    assert not _should_cancel_existing_stream_before_chat_send(msg)


def test_confirm_interrupt_answer_chat_send_keeps_existing_stream() -> None:
    _should_cancel_existing_stream_before_chat_send = getattr(
        MessageHandler,
        "_should_cancel_existing_stream_before_chat_send",
    )
    msg = _chat_send_message(
        channel_id="tui",
        session_id="sess_team",
        mode="team.plan",
    )
    msg.params.update(
        {
            "query": "",
            "source": "confirm_interrupt",
            "request_id": "call_confirm_1",
            "answers": [{"selected_options": ["批准"], "custom_input": ""}],
            "plan_approval_kind": "plan_approval",
            "plan_content": "# 团队计划",
            "plan_language": "cn",
        }
    )

    assert not _should_cancel_existing_stream_before_chat_send(msg)


def test_raw_goal_text_is_not_interaction_managed_without_explicit_mode() -> None:
    _is_interaction_managed_chat_send = getattr(
        MessageHandler,
        "_is_interaction_managed_chat_send",
    )

    assert _is_interaction_managed_chat_send(
        _chat_send_message(session_id="sess-goal", mode="agent.plan")
    ) is False

    goal_msg = _chat_send_message(session_id="sess-goal", mode="agent.plan")
    goal_msg.params["query"] = "/goal set 完成项目重构"
    assert _is_interaction_managed_chat_send(goal_msg) is False

    objective_msg = _chat_send_message(session_id="sess-goal", mode="agent.plan")
    objective_msg.params["query"] = "/goal 完成项目重构"
    assert _is_interaction_managed_chat_send(objective_msg) is False

    resume_msg = _chat_send_message(session_id="sess-goal", mode="agent.plan")
    resume_msg.params["query"] = "/goal resume"
    assert _is_interaction_managed_chat_send(resume_msg) is False

    pause_msg = _chat_send_message(session_id="sess-goal", mode="agent.plan")
    pause_msg.params["query"] = "/goal pause"
    assert _is_interaction_managed_chat_send(pause_msg) is False

    clear_msg = _chat_send_message(session_id="sess-goal", mode="agent.plan")
    clear_msg.params["query"] = "/goal clear"
    assert _is_interaction_managed_chat_send(clear_msg) is False

    attach_msg = _chat_send_message(session_id="sess-goal", mode="agent")
    attach_msg.params["query"] = ""
    attach_msg.params["attach_goal"] = True
    assert _is_interaction_managed_chat_send(attach_msg) is True

    steer_msg = _chat_send_message(session_id="sess-goal", mode="agent")
    steer_msg.params["input_mode"] = "steer"
    assert _is_interaction_managed_chat_send(steer_msg) is True

    follow_up_msg = _chat_send_message(session_id="sess-goal", mode="agent")
    follow_up_msg.params["input_mode"] = "follow_up"
    assert _is_interaction_managed_chat_send(follow_up_msg) is True

    runtime_mode_msg = _chat_send_message(session_id="sess-goal", mode="agent")
    runtime_mode_msg.params["runtime_mode"] = "steer"
    assert _is_interaction_managed_chat_send(runtime_mode_msg) is True


def test_goal_attach_chat_send_does_not_cancel_existing_user_stream() -> None:
    _should_cancel_existing_stream_before_chat_send = getattr(
        MessageHandler,
        "_should_cancel_existing_stream_before_chat_send",
    )
    # Plain ``/goal set`` text without input_mode still replaces (pre-Goal lifecycle).
    plain_goal_msg = _chat_send_message(channel_id="tui", session_id="sess-goal")
    plain_goal_msg.params["query"] = "/goal set 查询石家庄天气"
    assert _should_cancel_existing_stream_before_chat_send(plain_goal_msg) is True

    # Second-step attach must keep the existing host stream.
    attach_msg = _chat_send_message(channel_id="tui", session_id="sess-goal")
    attach_msg.params["query"] = ""
    attach_msg.params["attach_goal"] = True
    assert _should_cancel_existing_stream_before_chat_send(attach_msg) is False


@pytest.mark.asyncio
async def test_interaction_managed_goal_input_does_not_cancel_existing_stream() -> None:
    handler = _TestMessageHandler.create()
    goal_task = _seed_stream_task(
        handler, rid="rid-goal", channel_id="web", session_id="sess_goal",
    )
    msg = _chat_send_message(channel_id="web", session_id="sess_goal")
    msg.params["input_mode"] = "steer"

    assert not handler._should_cancel_existing_stream_before_chat_send(msg)
    assert not goal_task.cancelled()
    await asyncio.sleep(0)
    assert len(_FakeAgentClient.sent_requests) == 0


@pytest.mark.asyncio
async def test_plain_chat_send_still_replaces_existing_stream() -> None:
    handler = _TestMessageHandler.create()
    goal_task = _seed_stream_task(
        handler, rid="rid-goal", channel_id="tui", session_id="sess_goal",
    )
    msg = _chat_send_message(channel_id="tui", session_id="sess_goal")
    msg.params["query"] = "also check Tianjin weather"

    try:
        cancelled = await handler.cancel_stream_tasks_for_channel(msg)
        assert cancelled == 1
        assert goal_task.cancelled()
    finally:
        if not goal_task.done():
            goal_task.cancel()
        await asyncio.gather(goal_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_follow_up_input_keeps_existing_stream() -> None:
    handler = _TestMessageHandler.create()
    goal_task = _seed_stream_task(
        handler, rid="rid-goal", channel_id="tui", session_id="sess_goal",
    )
    msg = _chat_send_message(channel_id="tui", session_id="sess_goal")
    msg.params["runtime_mode"] = "follow_up"

    try:
        assert not handler._should_cancel_existing_stream_before_chat_send(msg)
        assert not goal_task.cancelled()
    finally:
        goal_task.cancel()
        await asyncio.gather(goal_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_steer_input_keeps_existing_stream() -> None:
    handler = _TestMessageHandler.create()
    goal_task = _seed_stream_task(
        handler, rid="rid-goal", channel_id="web", session_id="sess_goal",
    )
    msg = _chat_send_message(channel_id="web", session_id="sess_goal")
    msg.params["input_mode"] = "steer"

    try:
        assert not handler._should_cancel_existing_stream_before_chat_send(msg)
        assert not goal_task.cancelled()
    finally:
        goal_task.cancel()
        await asyncio.gather(goal_task, return_exceptions=True)


def test_permission_interrupt_answer_chat_send_keeps_existing_stream() -> None:
    _should_cancel_existing_stream_before_chat_send = getattr(
        MessageHandler,
        "_should_cancel_existing_stream_before_chat_send",
    )
    msg = _chat_send_message(
        channel_id="tui",
        session_id="sess_perm",
        mode="code.plan",
    )
    msg.params.update(
        {
            "query": "",
            "source": "permission_interrupt",
            "request_id": "call_perm_1",
            "answers": [{"selected_options": ["allow_once"], "custom_input": ""}],
        }
    )

    assert not _should_cancel_existing_stream_before_chat_send(msg)


@pytest.mark.parametrize(
    "params",
    [
        {
            "query": "",
            "source": "evolution_interrupt",
            "request_id": "call_evolve_1",
            "answers": [{"selected_options": ["allow_always"], "custom_input": ""}],
            "approval_kind": "evolve",
        },
        {
            "query": "",
            "source": "skill_evolution_approval",
            "request_id": "call_evolve_1",
            "answers": [{"selected_options": ["allow_always"], "custom_input": ""}],
            "approval_schema": "openjiuwen.skill_evolution_approval.v1",
            "evolution_meta": {
                "event_kind": "approval",
                "rail_kind": "regular",
                "approval_kind": "evolve",
                "approval_transport": "interrupt",
            },
        },
    ],
)
def test_evolution_interrupt_answer_chat_send_keeps_existing_stream(params) -> None:
    _should_cancel_existing_stream_before_chat_send = getattr(
        MessageHandler,
        "_should_cancel_existing_stream_before_chat_send",
    )
    msg = _chat_send_message(
        channel_id="web",
        session_id="sess_evolve",
        mode="agent.plan",
    )
    msg.params.update(params)

    assert not _should_cancel_existing_stream_before_chat_send(msg)


def test_passive_evolution_approval_chat_send_still_cancels_existing_stream() -> None:
    _should_cancel_existing_stream_before_chat_send = getattr(
        MessageHandler,
        "_should_cancel_existing_stream_before_chat_send",
    )
    msg = _chat_send_message(
        channel_id="web",
        session_id="sess_evolve",
        mode="agent.plan",
    )
    msg.params.update(
        {
            "query": "",
            "source": "skill_evolution_approval",
            "request_id": "regular_evolve_1",
            "answers": [{"selected_options": ["allow_always"], "custom_input": ""}],
            "approval_schema": "openjiuwen.skill_evolution_approval.v1",
            "evolution_meta": {
                "event_kind": "approval",
                "rail_kind": "regular",
                "approval_kind": "evolve",
            },
        }
    )

    assert _should_cancel_existing_stream_before_chat_send(msg)


# ── cancel_agent_sessions_on_disconnect ─────────────────────────
#
# Regression: when the user's WebSocket closes but `_session_to_client`
# was overwritten by a later reconnect with the same session_id, the
# gateway-supplied ``stale_session_keys`` ends up empty. In that case
# the disconnect handler must still recover session_id via the in-flight
# stream bookkeeping (``_stream_sessions[request_id]``).


@pytest.mark.asyncio
async def test_disconnect_recovers_session_from_stale_request_keys() -> None:
    handler = _TestMessageHandler.create()
    # In-flight stream tied to this WS via a stale request key, but
    # _session_to_client lookup yields nothing (later reconnect overwrote).
    _seed_stream_task(
        handler, rid="rid-stale", channel_id="tui", session_id="sess_live",
    )

    await handler.cancel_agent_sessions_on_disconnect(
        [],  # empty stale_session_keys (the bug we are guarding against)
        stale_request_keys=[("tui", "rid-stale")],
    )

    await asyncio.sleep(0)
    # Exactly one chat.interrupt must have been emitted for the recovered session.
    assert len(_FakeAgentClient.sent_requests) == 1


def test_disconnect_accepts_agent_ref_scoped_route_keys() -> None:
    handler = _TestMessageHandler.create()
    handler._stream_sessions["rid-scoped"] = "sess_request"

    merged, recovered = handler._merge_disconnect_session_keys(
        [("tui", "sess_direct", "team:default")],
        stale_request_keys=[("tui", "rid-scoped", "team:default")],
    )

    assert merged == [("tui", "sess_direct"), ("tui", "sess_request")]
    assert recovered == [("tui", "sess_request")]


@pytest.mark.asyncio
async def test_disconnect_cancel_marks_request_as_client_disconnect() -> None:
    handler = _TestMessageHandler.create()
    _seed_stream_task(
        handler, rid="rid-disconnect", channel_id="tui", session_id="sess_exit",
    )

    await handler.cancel_agent_sessions_on_disconnect(
        [],
        stale_request_keys=[("tui", "rid-disconnect")],
    )

    assert len(_FakeAgentClient.sent_requests) == 1
    assert _FakeAgentClient.sent_requests[0].channel_context["_jiuwenswarm_cancel_source"] == "client_disconnect"
    assert "cancel_source" not in _FakeAgentClient.sent_requests[0].params


@pytest.mark.asyncio
async def test_disconnect_cancel_preserves_develop_acknowledgement_semantics() -> None:
    handler = _TestMessageHandler.create_with_client(_FailedCancelAgentClient())

    cleaned = await handler.cancel_agent_sessions_on_disconnect(
        [("tui", "sess_cleanup_failed")],
    )

    assert cleaned is True


@pytest.mark.asyncio
async def test_manual_cancel_does_not_forward_client_disconnect_source() -> None:
    handler = _TestMessageHandler.create()
    msg = Message(
        id="manual-cancel",
        type="req",
        channel_id="tui",
        session_id="sess_manual",
        params={
            "intent": "cancel",
            "session_id": "sess_manual",
            "cancel_source": "client_disconnect",
        },
        timestamp=0.0,
        ok=True,
        req_method=ReqMethod.CHAT_CANCEL,
        is_stream=False,
        metadata={"_jiuwenswarm_cancel_source": "client_disconnect"},
    )

    await handler.cancel_agent_work_for_session(msg, "sess_manual")

    assert len(_FakeAgentClient.sent_requests) == 1
    assert "cancel_source" not in _FakeAgentClient.sent_requests[0].params
    assert "_jiuwenswarm_cancel_source" not in _FakeAgentClient.sent_requests[0].channel_context


@pytest.mark.asyncio
async def test_cancel_preserves_runtime_work_mode_and_project_identity() -> None:
    handler = _TestMessageHandler.create()
    msg = Message(
        id="project-cancel",
        type="req",
        channel_id="tui",
        session_id="sess_project",
        params={
            "intent": "cancel",
            "mode": "agent",
            "work_mode": "code",
            "project_dir": "D:/workspace/project-a",
        },
        timestamp=0.0,
        ok=True,
        req_method=ReqMethod.CHAT_CANCEL,
        is_stream=False,
    )

    await handler.cancel_agent_work_for_session(msg, "sess_project")

    assert len(_FakeAgentClient.sent_requests) == 1
    assert _FakeAgentClient.sent_requests[0].params == {
        "intent": "cancel",
        "session_id": "sess_project",
        "mode": "agent",
        "work_mode": "code",
        "project_dir": "D:/workspace/project-a",
    }


@pytest.mark.asyncio
async def test_disconnect_cancel_can_be_delayed_until_grace_expires() -> None:
    handler = _TestMessageHandler.create()
    _seed_stream_task(
        handler, rid="rid-delayed", channel_id="tui", session_id="sess_delayed",
    )

    await handler.schedule_cancel_agent_sessions_on_disconnect(
        [],
        stale_request_keys=[("tui", "rid-delayed")],
        delay_seconds=0.01,
    )

    await asyncio.sleep(0)
    assert _FakeAgentClient.sent_requests == []

    await _wait_for_sent_request_count(1)
    assert len(_FakeAgentClient.sent_requests) == 1


@pytest.mark.asyncio
async def test_reconnect_cancels_scheduled_disconnect_cancel() -> None:
    handler = _TestMessageHandler.create()
    _seed_stream_task(
        handler, rid="rid-reconnect", channel_id="tui", session_id="sess_reconnect",
    )

    await handler.schedule_cancel_agent_sessions_on_disconnect(
        [],
        stale_request_keys=[("tui", "rid-reconnect")],
        delay_seconds=0.03,
    )

    assert handler.cancel_scheduled_disconnect_cancel("tui", "sess_reconnect") is True
    await asyncio.sleep(0.05)

    assert _FakeAgentClient.sent_requests == []


@pytest.mark.asyncio
async def test_disconnect_with_empty_inputs_is_a_noop() -> None:
    handler = _TestMessageHandler.create()
    await handler.cancel_agent_sessions_on_disconnect([], stale_request_keys=[])
    await asyncio.sleep(0)
    assert _FakeAgentClient.sent_requests == []


@pytest.mark.asyncio
async def test_disconnect_dedupes_session_across_both_sources() -> None:
    """A session present in both session_keys and request_keys must only fire once."""
    handler = _TestMessageHandler.create()
    _seed_stream_task(
        handler, rid="rid-dup", channel_id="tui", session_id="sess_dup",
    )

    await handler.cancel_agent_sessions_on_disconnect(
        [("tui", "sess_dup")],
        stale_request_keys=[("tui", "rid-dup")],
    )

    await asyncio.sleep(0)
    assert len(_FakeAgentClient.sent_requests) == 1


@pytest.mark.asyncio
async def test_disconnect_backward_compatible_without_request_keys_kwarg() -> None:
    """Existing callers that only pass session_keys must continue to work."""
    handler = _TestMessageHandler.create()
    _seed_stream_task(
        handler, rid="rid-legacy", channel_id="tui", session_id="sess_legacy",
    )

    await handler.cancel_agent_sessions_on_disconnect([("tui", "sess_legacy")])

    await asyncio.sleep(0)
    assert len(_FakeAgentClient.sent_requests) == 1


# ---------- ChannelMode.is_team_mode ----------


@pytest.mark.asyncio
async def test_team_mq_publish_does_not_register_publisher_as_godview() -> None:
    handler = _TestMessageHandler.create()

    await handler._maybe_register_godview(
        _team_transport_message(
            request_id="publisher-request",
            method=ReqMethod.TEAM_MQ_PUBLISH,
            ws_id="publisher-ws",
        )
    )

    registry = handler.get_session_sharing_registry()
    assert registry.lookup_member("sess-godview", SubRole.GODVIEW) == []


@pytest.mark.asyncio
async def test_godview_registration_is_unique_per_websocket() -> None:
    handler = _TestMessageHandler.create()

    first = _team_transport_message(
        request_id="web-request-1",
        method=ReqMethod.CHAT_SEND,
        ws_id="web-ws-1",
    )
    second = _team_transport_message(
        request_id="web-request-2",
        method=ReqMethod.CHAT_SEND,
        ws_id="web-ws-2",
    )
    await handler._maybe_register_godview(first)
    await handler._maybe_register_godview(first)
    await handler._maybe_register_godview(second)

    registry = handler.get_session_sharing_registry()
    subscriptions = registry.lookup_member("sess-godview", SubRole.GODVIEW)
    assert {sub.delivery.ws_id for sub in subscriptions} == {"web-ws-1", "web-ws-2"}
    assert len(subscriptions) == 2


@pytest.mark.asyncio
async def test_godview_registers_for_two_segment_team_work_mode() -> None:
    """issue #4168: mode="team.work" must register GodView too."""
    handler = _TestMessageHandler.create()

    await handler._maybe_register_godview(
        _team_transport_message(
            request_id="web-team-work",
            method=ReqMethod.CHAT_SEND,
            ws_id="web-ws-team-work",
            mode="team.work",
        )
    )

    registry = handler.get_session_sharing_registry()
    subscriptions = registry.lookup_member("sess-godview", SubRole.GODVIEW)
    assert len(subscriptions) == 1
    assert subscriptions[0].delivery.ws_id == "web-ws-team-work"


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("team", True),
        ("code.team", True),
        ("team.plan", True),
        # issue #4168: shorthand names must count as team modes.
        ("team.work", True),
        ("team.normal", True),
        ("team.code", True),
        ("agent.plan", False),
        ("agent.fast", False),
        ("code.plan", False),
        ("code.normal", False),
        ("", False),
        ("  team  ", True),   # strip
        ("Team", True),       # case-insensitive
    ],
)
def test_is_team_mode(mode: str, expected: bool) -> None:
    assert ChannelMode.is_team_mode(mode) is expected


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("team", True),
        ("code.team", True),
        ("team.plan", True),
        ("team.work", True),
        ("team.code", True),
        ("agent.plan", False),
    ],
)
def test_is_team_chat_send_recognizes_all_team_modes(mode: str, expected: bool) -> None:
    _is_team_chat_send = getattr(MessageHandler, "_is_team_chat_send")
    msg = _chat_send_message(channel_id="web", session_id="sess", mode=mode)
    assert _is_team_chat_send(msg) is expected


@pytest.mark.asyncio
async def test_stop_forwarding_interrupts_in_flight_sessions_before_local_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multi-replica gateway delete must interrupt AgentServer by session.

    Local stream task cancel alone leaves AgentServer running until
    output_detached; stop_forwarding must CHAT_CANCEL first (hard stop, not
    client_disconnect pause).
    """
    monkeypatch.setattr(
        "agent_gateway.enterprise.is_enterprise",
        lambda: True,
    )
    handler = _TestMessageHandler.create()
    task_a = _seed_stream_task(
        handler, rid="rid-a", channel_id="web", session_id="sess_a",
    )
    task_b = _seed_stream_task(
        handler, rid="rid-b", channel_id="web", session_id="sess_b",
    )
    # Same session twice → one interrupt only.
    _seed_stream_task(
        handler, rid="rid-a2", channel_id="web", session_id="sess_a",
    )

    await handler.stop_forwarding()

    assert len(_FakeAgentClient.sent_requests) == 2
    session_ids = {
        str(getattr(env, "session_id", "") or "").strip()
        for env in _FakeAgentClient.sent_requests
    }
    assert session_ids == {"sess_a", "sess_b"}
    for env in _FakeAgentClient.sent_requests:
        assert getattr(env, "method", None) == "chat.interrupt"
        params = getattr(env, "params", None) or {}
        assert params.get("intent") == "cancel"
        ctx = getattr(env, "channel_context", None) or {}
        assert ctx.get("_jiuwenswarm_cancel_source") != "client_disconnect"
    assert task_a.done()
    assert task_b.done()
    assert not handler._stream_tasks


@pytest.mark.asyncio
async def test_stop_forwarding_with_no_in_flight_skips_interrupt() -> None:
    handler = _TestMessageHandler.create()
    await handler.stop_forwarding()
    assert _FakeAgentClient.sent_requests == []


def test_client_tool_results_keep_the_existing_stream_and_an_empty_list_is_no_answer() -> None:
    should_cancel = getattr(MessageHandler, "_should_cancel_existing_stream_before_chat_send")
    msg = _chat_send_message(channel_id="web", session_id="sess_doc", mode="agent.plan")
    msg.params.update({"query": "", "source": "client_tool_interrupt", "answers": [
        {"interrupt_id": "interrupt-1", "request_id": "call-1", "result": {"status": "ok"}}]})
    assert not should_cancel(msg)

    msg.params["answers"] = []
    assert should_cancel(msg)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["", "agent.plan", "team"])
async def test_group_chat_send_preserves_running_expert_stream(mode: str) -> None:
    handler = _TestMessageHandler.create()
    travel_task = _seed_stream_task(
        handler, rid="rid-travel", channel_id="web", session_id="group-trip",
    )
    msg = _chat_send_message(channel_id="web", session_id="group-trip", mode=mode)
    msg.params.update({"group_id": "group-trip", "mentions": ["essay-expert"]})

    should_cancel = getattr(handler, "_should_cancel_existing_stream_before_chat_send")
    if should_cancel(msg):
        await handler.cancel_stream_tasks_for_channel(msg)

    assert not travel_task.cancelled()
    await asyncio.sleep(0)
    assert not _FakeAgentClient.sent_requests


@pytest.mark.asyncio
async def test_acp_session_interrupt_notifies_original_prompt_request():
    from e2a.message import EventType

    handler = _TestMessageHandler.create()
    handler._acp_session_aliases["session-a"] = "internal-a"
    cancelled = _seed_stream_task(handler, rid="prompt-a", channel_id="acp", session_id="session-a")
    survivor = _seed_stream_task(handler, rid="prompt-b", channel_id="acp", session_id="session-b")
    msg = _chat_send_message(channel_id="acp", session_id="session-a")
    msg.id = "cancel-command"
    msg.req_method = ReqMethod.CHAT_CANCEL

    try:
        await handler.cancel_agent_work_for_session(msg, "session-a")
        frames = await _drain_robot_messages(handler)
        assert cancelled.cancelled()
        assert not survivor.done()
        assert [
            (event.id, event.session_id)
            for event in frames
            if event.event_type == EventType.CHAT_INTERRUPT_RESULT and event.id.startswith("prompt-")
        ] == [("prompt-a", "session-a")]
    finally:
        survivor.cancel()
        await asyncio.gather(survivor, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["complete", "eof", "cancel"])
async def test_web_chat_relays_agent_state_without_inferred_status(monkeypatch, ending):
    started = asyncio.Event()

    class WebClient(_FakeAgentClient):
        @staticmethod
        async def send_request_stream(env):
            started.set()
            if ending == "cancel":
                await asyncio.Event().wait()
            if ending == "complete":
                for revision, processing in ((1, True), (4, False)):
                    yield AgentResponseChunk(
                        request_id=env.request_id, channel_id="web",
                        payload={
                            "event_type": "chat.processing_status",
                            "is_processing": processing, "runtime_state_revision": revision,
                        },
                    )

    handler = _TestMessageHandler.create_with_client(WebClient())
    monkeypatch.setattr(handler, "_apply_session_login_owner", AsyncMock())
    monkeypatch.setattr(handler, "_send_processing_status", AsyncMock())
    monkeypatch.setattr(handler, "_broadcast_task_global_running", AsyncMock())
    monkeypatch.setattr(handler, "publish_stream_chunk", AsyncMock(return_value=True))
    msg = _chat_send_message(channel_id="web", session_id="web_test")
    msg.metadata = {"method": "chat.send"}
    if ending == "complete":
        monkeypatch.setattr(handler, "_session_has_streams_blocking_processing_false", Mock(return_value=True))
    env = e2a_from_agent_fields(
        request_id=msg.id, channel_id="web", session_id=msg.session_id,
        req_method=ReqMethod.CHAT_SEND, params=msg.params, metadata=msg.metadata, is_stream=True,
    )
    await handler._start_stream_task(msg, env, msg.id)
    task = handler._stream_tasks[msg.id]
    await asyncio.wait_for(started.wait(), timeout=1)
    if ending == "cancel":
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    handler._send_processing_status.assert_not_awaited()
    states = [call.args[0].payload for call in handler.publish_stream_chunk.await_args_list]
    assert [s["runtime_state_revision"] for s in states] == ([1, 4] if ending == "complete" else [])
    assert msg.id not in handler._stream_tasks
    assert not handler._web_status.active and not handler._web_status.pending


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["chat.send", "chat.user_answer", "chat.resume"])
@pytest.mark.parametrize("in_metadata", [False, True])
async def test_only_web_chat_send_relays_committed_idle_while_sibling_runs(monkeypatch, method, in_metadata):
    class StatusClient(_FakeAgentClient):
        @staticmethod
        async def send_request_stream(env):
            revision = {"runtime_state_revision": 4}
            yield AgentResponseChunk(
                request_id=env.request_id,
                channel_id="web",
                payload={
                    "event_type": "chat.processing_status",
                    "is_processing": False,
                    **({} if in_metadata else revision),
                },
                metadata=revision if in_metadata else {},
            )

    handler = _TestMessageHandler.create_with_client(StatusClient())
    monkeypatch.setattr(handler, "_apply_session_login_owner", AsyncMock())
    monkeypatch.setattr(handler, "publish_stream_chunk", AsyncMock(return_value=True))
    sibling = _seed_stream_task(handler, rid="main", channel_id="web", session_id="web_test")
    handler._stream_emits_processing_status["main"] = True
    env = e2a_from_agent_fields(
        request_id="other", channel_id="web", session_id="web_test",
        req_method=ReqMethod(method), params={}, metadata={"method": method}, is_stream=True,
    )
    try:
        await handler.process_stream(
            env, "web_test", {"method": method}, emit_processing_status=method == "chat.send",
        )
        assert handler.publish_stream_chunk.await_count == int(method == "chat.send")
        assert not sibling.done()
    finally:
        sibling.cancel()
        await asyncio.gather(sibling, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(("client_type", "code"), [
    (_DisconnectingStreamAgentClient, "AGENT_SERVER_CONNECTION_CLOSED"),
    (_NoopStreamAgentClient, "AGENT_SERVER_ERROR"),
])
async def test_web_stream_failure_ends_only_the_request(monkeypatch, client_type, code):
    from agent_gateway.channel_manager.web.outbound import HttpSseOutbound

    handler = _TestMessageHandler.create_with_client(client_type())
    monkeypatch.setattr(handler, "_apply_session_login_owner", AsyncMock())
    monkeypatch.setattr(handler, "_broadcast_task_global_running", AsyncMock())
    msg = _chat_send_message(channel_id="web", session_id="web_test")
    msg.metadata = {"method": "chat.send", "ws_id": "ws-error", "transport": "web-http"}
    env = e2a_from_agent_fields(
        request_id=msg.id, channel_id="web", session_id=msg.session_id,
        req_method=ReqMethod.CHAT_SEND, params=msg.params, metadata=msg.metadata, is_stream=True,
    )
    await handler._start_stream_task(msg, env, msg.id)
    await asyncio.wait_for(handler._stream_tasks[msg.id], timeout=2)

    [error] = await _drain_robot_messages(handler)
    assert error.id == msg.id
    assert error.session_id == msg.session_id
    assert error.metadata["ws_id"] == "ws-error"
    assert error.payload["event_type"] == "chat.error"
    assert error.payload["code"] == code
    assert error.payload["is_complete"] is True
    assert msg.id not in handler._stream_tasks
    assert handler._broadcast_task_global_running.await_count == 2

    outbound = HttpSseOutbound(session_id=msg.session_id)
    assert outbound.accept_frame({"type": "event", "event": error.payload["event_type"], "payload": error.payload})
    frames = outbound.iter_sse_frames(msg.id)
    assert (await anext(frames))["event"] == "chat.error"
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(frames), timeout=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["eof", "cancel", "disconnect"])
async def test_web_busy_recovers_only_newer_agent_idle(monkeypatch, ending):
    from e2a.wire_codec import encode_agent_chunk_for_wire

    started = asyncio.Event()
    msg = _chat_send_message(channel_id="web", session_id="web_lost")
    msg.app_id = "app-1"
    msg.metadata = {
        "method": "chat.send", "ws_id": "ws-1", "routing": {"bot_id": "bot-1", "group_id": "org-1"},
        "query": "message must not enter the recovery request",
    }
    if ending == "disconnect":
        msg.metadata["transport"] = "web-http"

    async def stream(env):
        chunk = AgentResponseChunk(
            request_id=env.request_id, channel_id="web",
            payload={"event_type": "chat.processing_status", "is_processing": True},
            metadata={"runtime_state_revision": 7},
        )
        if ending == "cancel":
            wire = encode_agent_chunk_for_wire(chunk, response_id=msg.id, sequence=0)
            wire["session_id"] = msg.session_id
            await handler._handle_agent_server_push(wire)
            started.set()
            await asyncio.Event().wait()
        else:
            yield chunk
            started.set()
            if ending == "disconnect":
                raise RuntimeError("AgentServer WebSocket connection closed")

    query = AsyncMock(side_effect=[
        ConnectionError("reconnecting"),
        SimpleNamespace(ok=True, payload={"runtime": {"revision": 7, "is_processing": False}}),
        SimpleNamespace(ok=True, payload={"runtime": {"revision": 11, "is_processing": False}}),
    ])
    handler = _TestMessageHandler.create_with_client(SimpleNamespace(send_request_stream=stream, send_request=query))
    monkeypatch.setattr(recovery, "_RETRY_DELAYS", (0, 0, 0))
    monkeypatch.setattr(handler, "_apply_session_login_owner", AsyncMock())
    monkeypatch.setattr(handler, "_broadcast_task_global_running", AsyncMock())
    env = e2a_from_agent_fields(
        request_id=msg.id, channel_id="web", user_id="alice", session_id=msg.session_id,
        req_method=ReqMethod.CHAT_SEND, params=msg.params, metadata=msg.metadata, is_stream=True,
    )
    await handler._start_stream_task(msg, env, msg.id)
    task = handler._stream_tasks[msg.id]
    await asyncio.wait_for(started.wait(), 1)
    if ending == "cancel":
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.gather(*handler._web_status.pending)
    assert not handler._web_status.active and not handler._web_status.pending
    assert msg.id not in handler._stream_processing_finished
    assert query.await_count == 3
    queries = [call.args[0] for call in query.await_args_list]
    assert len({msg.id, *(q.request_id for q in queries)}) == 4
    for q in queries:
        assert q.method == "session.get_metadata" and q.session_id == msg.session_id
        assert q.user_id == "alice" and q.channel_context["routing"]["bot_id"] == "bot-1"
        assert "query" not in q.channel_context and q.params == {"session_id": msg.session_id}
    messages = await _drain_robot_messages(handler)
    idle = [m for m in messages if m.payload.get("is_processing") is False]
    assert [m.metadata.get("delivery_scope") for m in idle] == (
        [None, "session_live"] if ending == "disconnect" else [None]
    )
    for m in idle:
        assert m.app_id == "app-1" and m.metadata["ws_id"] == "ws-1"
        assert m.payload["runtime_state_revision"] == 11 and m.payload["is_complete"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["stale", "invalid", "other", "late_push", "timeout"])
async def test_web_recovery_never_guesses_idle(monkeypatch, case):
    watcher = recovery.WebStatusRecovery()
    watcher.active["req"] = recovery.WebChatStatus("sid", "", 7, True)
    env = SimpleNamespace(request_id="req", user_id="alice", channel_context={})

    async def query(_env):
        runtime = {"revision": 10, "is_processing": False}
        if case == "late_push":
            watcher.observe("req", "sid", {"runtime_state_revision": 11, "is_processing": False}, None)
        elif case == "timeout":
            await asyncio.Event().wait()
        elif case == "stale" and handler.agent_client.send_request.await_count == 1:
            runtime = {"revision": 11, "is_processing": True}
        elif case == "invalid":
            runtime["recovery_pending"] = True
        elif case == "other":
            runtime["session_id"] = "other"
        return SimpleNamespace(ok=True, payload={"runtime": runtime})

    handler = SimpleNamespace(agent_client=SimpleNamespace(send_request=AsyncMock(side_effect=query)),
                              publish_robot_messages=AsyncMock())
    monkeypatch.setattr(recovery, "_RETRY_DELAYS", (0, 0, 0))
    monkeypatch.setattr(recovery, "_QUERY_TIMEOUT", 0.05)
    watcher.finish(handler, env, {})
    await asyncio.wait_for(asyncio.gather(*watcher.pending), 1)
    assert handler.agent_client.send_request.await_count == (1 if case == "late_push" else 3)
    handler.publish_robot_messages.assert_not_awaited()
    assert not watcher.active and not watcher.pending


@pytest.mark.asyncio
async def test_recovery_has_no_backlog_and_stops_before_first_query(monkeypatch):
    watcher = recovery.WebStatusRecovery()
    monkeypatch.setattr(recovery, "_MAX_RECOVERIES", 2)
    for index in range(3):
        rid = str(index)
        watcher.active[rid] = recovery.WebChatStatus("sid", "", 7, True)
        watcher.finish(Mock(), SimpleNamespace(request_id=rid, user_id="alice", channel_context={}), {})
    assert set(watcher.active) == {"0", "1"} and len(watcher.pending) == 2
    await watcher.stop()
    assert not watcher.active and not watcher.pending
