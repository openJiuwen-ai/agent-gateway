# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Issue 5762 / issue 5448 regression: no synthetic processing_status on resume.

``chat.interrupt_result`` frames are followed by a synthesized
processing_status so frame-driven frontends stay in sync. pause was already
exempt (the server broadcasts the authoritative false after parking the
round); resume must be exempt too — AgentServer treats resume as a no-op
("send the next message to continue"), so an unconditional synthetic true
flips the frontend back to a spinner with no running round left to end it
(the double-pause scenario verified E2E as issue 5762 / residual gap B of
issue 5448).
"""

from __future__ import annotations

import time

import pytest
from e2a.message import EventType, Message

from agent_gateway.channel_manager.web.web_connect import WebChannel
from agent_gateway.routing.keys import AgentRef, RoutingKey

SESSION_ID = "sess-synth"


class _FakeWs:
    def __init__(self, ws_id: str) -> None:
        self._jiuwen_ws_id = ws_id
        self.closed = False


def _make_channel() -> WebChannel:
    from agent_gateway.channel_manager.web.web_delivery_registry import WebDeliveryRegistry

    channel = object.__new__(WebChannel)
    channel._session_busy = {}
    channel._expert_processing_requests = {}
    channel._clients_by_key = {}
    channel._ws_by_id = {}
    channel._send_queues = {}
    channel._a4p_rebound_ws = {}
    # object.__new__ skips __init__; send() now touches delivery registry.
    channel.delivery = WebDeliveryRegistry()
    # Register one live client on the session bucket so send() reaches the
    # broadcast path instead of dropping the frame as an orphan.
    rk = RoutingKey(
        user_id="u1", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id=SESSION_ID,
    )
    channel._clients_by_key[rk] = [_FakeWs("ws-synth")]
    return channel


def _interrupt_result_msg(intent: str) -> Message:
    return Message(
        id=f"req-{intent}",
        type="event",
        channel_id="web",
        session_id=SESSION_ID,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={
            "event_type": "chat.interrupt_result",
            "intent": intent,
            "success": True,
            "message": "任务已暂停",
        },
        event_type=EventType.CHAT_INTERRUPT_RESULT,
        metadata={},
    )


async def _capture_broadcast(channel: WebChannel) -> list[dict]:
    calls: list[dict] = []

    async def _fake_broadcast(frame, clients):
        calls.append(frame)

    channel._broadcast_to = _fake_broadcast  # type: ignore[method-assign]
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["pause", "resume"])
async def test_pause_and_resume_do_not_synthesize_processing_status(intent) -> None:
    channel = _make_channel()
    calls = await _capture_broadcast(channel)

    await channel.send(_interrupt_result_msg(intent))

    synth = [c for c in calls if c.get("event") == "chat.processing_status"]
    assert synth == [], (
        "pause/resume must not synthesize processing_status: the server "
        "(pause) or the next message's fresh stream (resume) owns the "
        "authoritative state"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
@pytest.mark.parametrize("busy", [True, False])
async def test_team_pause_result_does_not_change_web_busy_state(success, busy) -> None:
    channel = _make_channel()
    channel._session_busy[SESSION_ID] = busy
    calls = await _capture_broadcast(channel)
    message = _interrupt_result_msg("pause")
    message.metadata = {"mode": "team.work.normal"}
    message.payload["success"] = success

    await channel.send(message)

    assert channel._session_busy[SESSION_ID] is busy
    assert [frame["event"] for frame in calls] == ["chat.interrupt_result"]


@pytest.mark.asyncio
async def test_cancel_still_synthesizes_false() -> None:
    channel = _make_channel()
    calls = await _capture_broadcast(channel)

    await channel.send(_interrupt_result_msg("cancel"))

    synth = [c for c in calls if c.get("event") == "chat.processing_status"]
    assert len(synth) == 1
    assert synth[0]["payload"]["is_processing"] is False


@pytest.mark.asyncio
async def test_structured_pause_result_clears_busy_and_failure_preserves_it() -> None:
    channel = _make_channel()
    channel._session_busy[SESSION_ID] = True

    paused = _interrupt_result_msg("pause")
    paused.payload.update({
        "work_stopped": True,
        "resumable": True,
        "success": True,
        "message": "任务已暂停",
    })
    channel._track_session_busy(paused)
    assert channel.is_session_busy(SESSION_ID) is False

    channel._session_busy[SESSION_ID] = True
    failed = _interrupt_result_msg("pause")
    failed.payload.update({
        "work_stopped": False,
        "success": False,
        "message": "暂停被拒绝",
    })
    channel._track_session_busy(failed)
    assert channel.is_session_busy(SESSION_ID) is True


@pytest.mark.asyncio
async def test_supplement_still_synthesizes_true() -> None:
    """The exemption covers pause/resume only: a supplement replaces the
    running task with a new one immediately, so the frontend must flip back
    to processing (review P3 on !9184/!9185)."""
    channel = _make_channel()
    calls = await _capture_broadcast(channel)

    await channel.send(_interrupt_result_msg("supplement"))

    synth = [c for c in calls if c.get("event") == "chat.processing_status"]
    assert len(synth) == 1
    assert synth[0]["payload"]["is_processing"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("work_stopped", "success", "expected_busy"),
    [
        (True, True, False),
        # Work confirmed stopped clears busy even when the pause request failed.
        (True, False, False),
        (False, False, True),
        (False, True, True),
    ],
)
async def test_team_structured_pause_result_updates_web_busy_state(
    work_stopped, success, expected_busy,
) -> None:
    """Only ``work_stopped=True`` clears busy; ``work_stopped=False``
    (directed stop or failed pause) keeps the existing value."""
    channel = _make_channel()
    channel._session_busy[SESSION_ID] = True
    calls = await _capture_broadcast(channel)
    message = _interrupt_result_msg("pause")
    message.metadata = {"mode": "team.work.normal"}
    message.payload.update({
        "work_stopped": work_stopped,
        "success": success,
        "message": "团队已暂停",
    })

    await channel.send(message)

    assert channel._session_busy[SESSION_ID] is expected_busy
    assert [frame["event"] for frame in calls] == ["chat.interrupt_result"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("work_stopped", "success", "target_request_id"),
    [
        # Confirmed directed stop does not mean the whole session is running.
        (False, True, "round-1"),
        (False, True, None),
        (False, False, None),
    ],
)
async def test_structured_pause_does_not_mark_idle_session_busy(
    work_stopped, success, target_request_id,
) -> None:
    channel = _make_channel()
    channel._session_busy[SESSION_ID] = False
    message = _interrupt_result_msg("pause")
    message.metadata = {"mode": "team.work.normal"}
    message.payload.update({
        "work_stopped": work_stopped,
        "success": success,
    })
    if target_request_id:
        message.payload["target_request_id"] = target_request_id
        message.payload["stop_confirmed"] = success

    channel._track_session_busy(message)

    assert channel._session_busy[SESSION_ID] is False
    assert channel.is_session_busy(SESSION_ID) is False
