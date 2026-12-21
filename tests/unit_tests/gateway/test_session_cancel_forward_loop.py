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
