"""Single-agent cancel must not block other sessions on the forward loop."""

import asyncio

import pytest
from e2a.message import Message, ReqMethod

from agent_gateway.message_handler.message_handler import MessageHandler
from tests.unit_tests.gateway.test_message_handler_evolution import (
    _FakeAgentClient,
    _TestMessageHandler,
)


def _cancel_message(session_id: str, request_id: str) -> Message:
    return Message(
        id=request_id,
        type="req",
        channel_id="web",
        session_id=session_id,
        params={"intent": "cancel", "session_id": session_id, "mode": "agent.work.normal"},
        timestamp=0.0,
        ok=True,
        req_method=ReqMethod.CHAT_CANCEL,
        is_stream=False,
        metadata={"ws_id": f"ws-{session_id}"},
    )


def _pause_message(session_id: str, request_id: str) -> Message:
    return Message(
        id=request_id,
        type="req",
        channel_id="web",
        session_id=session_id,
        params={
            "intent": "pause",
            "session_id": session_id,
            "mode": "team.work.normal",
            "team": True,
        },
        timestamp=0.0,
        ok=True,
        req_method=ReqMethod.CHAT_CANCEL,
        is_stream=False,
        metadata={"ws_id": f"ws-{session_id}"},
    )


def _request_session(env: object) -> str:
    return str(getattr(env, "session_id", "") or "")


@pytest.mark.asyncio
async def test_slow_single_agent_cancel_does_not_block_other_session_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reproduce #7724: a slow cancel must not hold the next session's stop."""
    handler = _TestMessageHandler.create()
    cancel_started = asyncio.Event()
    release_cancel = asyncio.Event()
    real_cancel = MessageHandler._cancel_agent_work_for_session

    async def _delayed_cancel(msg, old_sid, **kwargs):
        if getattr(msg, "session_id", None) == "sess-agent":
            cancel_started.set()
            await release_cancel.wait()
        return await real_cancel(handler, msg, old_sid, **kwargs)

    monkeypatch.setattr(handler, "_cancel_agent_work_for_session", _delayed_cancel)

    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(_cancel_message("sess-agent", "cancel-agent"))
        await asyncio.wait_for(cancel_started.wait(), timeout=2.0)

        await handler.publish_user_messages(_pause_message("sess-team", "pause-team"))
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline:
            if any(_request_session(env) == "sess-team" for env in _FakeAgentClient.sent_requests):
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("team pause stayed behind the unfinished single-agent cancel")
        assert not release_cancel.is_set()

        release_cancel.set()
        pending = handler.pending_session_cancel("sess-agent")
        if pending is not None:
            await asyncio.wait_for(pending, timeout=2.0)

        cancel_payload = None
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline and cancel_payload is None:
            item = await handler.consume_robot_messages(timeout=0.05)
            payload = getattr(item, "payload", None)
            if (
                isinstance(payload, dict)
                and payload.get("event_type") == "chat.interrupt_result"
                and getattr(item, "session_id", None) == "sess-agent"
            ):
                cancel_payload = payload
        assert cancel_payload is not None
        assert cancel_payload["success"] is False
        assert cancel_payload["message"] == "当前没有可取消的团队任务"
    finally:
        release_cancel.set()
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_same_session_message_waits_for_cancel_to_finish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _TestMessageHandler.create()
    started = 0
    release_cancel = asyncio.Event()
    first_started = asyncio.Event()
    second_started = asyncio.Event()

    async def _slow_cancel(msg, old_sid, **kwargs):
        nonlocal started
        started += 1
        if started == 1:
            first_started.set()
            await release_cancel.wait()
        else:
            second_started.set()
        return True

    monkeypatch.setattr(handler, "_cancel_agent_work_for_session", _slow_cancel)
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(_cancel_message("sess-agent", "cancel-1"))
        await asyncio.wait_for(first_started.wait(), timeout=2.0)
        await handler.publish_user_messages(_cancel_message("sess-agent", "cancel-2"))
        await asyncio.sleep(0.05)
        assert started == 1
        assert not second_started.is_set()
        release_cancel.set()
        await asyncio.wait_for(second_started.wait(), timeout=2.0)
    finally:
        release_cancel.set()
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_message_arriving_during_cancel_flush_keeps_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later same-session message must not pass messages still waiting to flush."""
    handler = _TestMessageHandler.create()
    order: list[str] = []
    first_started = asyncio.Event()
    release_cancel = asyncio.Event()
    flush_ready = asyncio.Event()
    allow_flush = asyncio.Event()
    real_flush = handler._flush_session_cancel_deferred

    async def _slow_cancel(msg, old_sid, **kwargs):
        order.append(str(msg.id))
        if msg.id == "cancel-1":
            first_started.set()
            await release_cancel.wait()
        return True

    async def _paused_flush(session_id, pending):
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        flush_ready.set()
        await allow_flush.wait()
        await real_flush(session_id, pending)

    monkeypatch.setattr(handler, "_cancel_agent_work_for_session", _slow_cancel)
    monkeypatch.setattr(handler, "_flush_session_cancel_deferred", _paused_flush)
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(_cancel_message("sess-agent", "cancel-1"))
        await asyncio.wait_for(first_started.wait(), timeout=2.0)
        await handler.publish_user_messages(_cancel_message("sess-agent", "cancel-2"))
        await asyncio.sleep(0.05)
        assert order == ["cancel-1"]

        release_cancel.set()
        await asyncio.wait_for(flush_ready.wait(), timeout=2.0)
        await handler.publish_user_messages(_cancel_message("sess-agent", "cancel-3"))
        await asyncio.sleep(0.05)
        assert order == ["cancel-1"]

        allow_flush.set()
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline and order != [
            "cancel-1",
            "cancel-2",
            "cancel-3",
        ]:
            await asyncio.sleep(0.01)
        assert order == ["cancel-1", "cancel-2", "cancel-3"]
    finally:
        release_cancel.set()
        allow_flush.set()
        await handler.stop_forwarding()


def _xiaoyi_chat(request_id: str, conversation_id: str) -> Message:
    return Message(
        id=request_id,
        type="req",
        channel_id="xiaoyi",
        session_id=conversation_id,
        user_id="xiaoyi-user",
        bot_id="xiaoyi-bot",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        timestamp=0.0,
        ok=True,
        params={"query": request_id, "mode": "agent.work.normal"},
        metadata={
            "xiaoyi_conversation_id": conversation_id,
            "xiaoyi_session_id": "physical-session",
        },
    )


@pytest.mark.asyncio
async def test_deferred_xiaoyi_message_keeps_original_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A message deferred during cancel must reuse the conversation's session."""
    handler = _TestMessageHandler.create()
    allocated: list[str] = []
    dispatched: list[str] = []
    cancel_started = asyncio.Event()
    release_cancel = asyncio.Event()

    async def _allocate(env: object) -> object:
        sid = f"xiaoyi_alloc_{len(allocated)}"
        allocated.append(sid)
        return type("Resp", (), {"ok": True, "payload": {"session_id": sid}})()

    async def _slow_cancel(msg, old_sid, **kwargs):
        cancel_started.set()
        await release_cancel.wait()
        return True

    async def _record_stream(msg, *args, **kwargs):
        dispatched.append(str(getattr(msg, "session_id", "") or ""))

    monkeypatch.setattr(handler, "_send_non_stream_agent_request", _allocate)
    monkeypatch.setattr(handler, "_cancel_agent_work_for_session", _slow_cancel)
    monkeypatch.setattr(handler, "_consume_normalized_messages", _record_stream)

    conversation_id = "conv-cancel-reuse"
    await handler.start_forwarding()
    try:
        await handler.publish_user_messages(_xiaoyi_chat("xiaoyi-1", conversation_id))
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline and not allocated:
            await asyncio.sleep(0.01)
        assert allocated, "first xiaoyi message must allocate a session"
        resolved = allocated[0]

        # Xiaoyi inbound cancel still carries the conversation id; the loop
        # resolves it to the same allocated session before deferral starts.
        cancel = _cancel_message(conversation_id, "cancel-xiaoyi")
        cancel.channel_id = "xiaoyi"
        await handler.publish_user_messages(cancel)
        await asyncio.wait_for(cancel_started.wait(), timeout=2.0)

        await handler.publish_user_messages(_xiaoyi_chat("xiaoyi-2", conversation_id))
        await asyncio.sleep(0.05)
        assert dispatched == [resolved]
        assert allocated == [resolved]

        release_cancel.set()
        pending = handler.pending_session_cancel(resolved)
        if pending is not None:
            await asyncio.wait_for(pending, timeout=2.0)

        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline and resolved not in dispatched[1:]:
            await asyncio.sleep(0.01)
        assert allocated == [resolved], "deferred republish must not allocate a new session"
        assert dispatched[-1] == resolved
    finally:
        release_cancel.set()
        await handler.stop_forwarding()


@pytest.mark.asyncio
async def test_organization_stop_still_waits_on_forward_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Organization owner stop is unchanged and still awaits its AgentServer result."""
    handler = _TestMessageHandler.create()
    started = asyncio.Event()
    release = asyncio.Event()
    other_seen = asyncio.Event()

    async def _slow_process(msg, env):
        started.set()
        await release.wait()
        return None

    async def _mark_other(msg, old_sid, **kwargs):
        other_seen.set()
        return True

    monkeypatch.setattr(handler, "_process_non_stream_request", _slow_process)
    monkeypatch.setattr(handler, "_cancel_agent_work_for_session", _mark_other)
    await handler.start_forwarding()
    try:
        stop = Message(
            id="org-stop",
            type="req",
            channel_id="web",
            session_id="sess-org",
            params={
                "intent": "cancel",
                "session_id": "sess-org",
                "organization_owner_stop": True,
            },
            timestamp=0.0,
            ok=True,
            req_method=ReqMethod.CHAT_CANCEL,
            is_stream=False,
        )
        await handler.publish_user_messages(stop)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await handler.publish_user_messages(_cancel_message("sess-other", "cancel-other"))
        await asyncio.sleep(0.05)
        assert not other_seen.is_set()
        release.set()
        await asyncio.wait_for(other_seen.wait(), timeout=2.0)
    finally:
        release.set()
        await handler.stop_forwarding()
