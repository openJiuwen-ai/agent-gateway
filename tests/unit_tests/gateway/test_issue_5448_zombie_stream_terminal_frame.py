# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Issue 5448 regression tests: the team round-authoritative false frame.

Mechanism under test:

1. A team pause (chat.cancel intent=pause) parks the AgentServer-side round
   but never cancels the Gateway stream consumer (message_handler interrupt
   branch forwards pause to the agent only). The agent-side event stream is
   cancelled without an is_complete terminal frame, so the Gateway consumer
   hangs on its queue forever — a zombie registration left in
   ``_stream_sessions`` with ``emit=True``.
2. When the team finally goes idle, the surviving PERSISTENT stream delivers
   the authoritative ``chat.processing_status {is_processing: false}``. The
   withholding branch used to drop it while sibling (zombie or PERSISTENT)
   registrations existed — the frontend spinner never stopped (issue 5448;
   the multi-round variant was verified E2E on develop as "gap A").

Fixed behaviour asserted here:

- A team PERSISTENT stream's false frame is round-authoritative (team.idle /
  team.completed / pause broadcast) and passes regardless of sibling
  registrations.
- A non-team stream's false frame is still withheld while a sibling chat
  stream is running: G1 lifts the withhold for team owners only.
"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.message import Message, ReqMethod

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web import outbound
from agent_gateway.channel_manager.web.app_web_handlers import WebHandlersBindParams, _register_web_handlers
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.channel_manager.web.web_http_dispatch import dispatch_http_request
from agent_gateway.message_handler.message_handler import MessageHandler
from tests._support.null_session_login_bindings import NullSessionLoginBindings

SESSION_ID = "sess-issue-5448"
TEAM_MODE = "team.work.normal"
NON_TEAM_MODE = "agent.work.normal"


def team_chat_send(rid: str, *, mode: str = TEAM_MODE) -> Message:
    return Message(
        id=rid, type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_SEND, is_stream=True, timestamp=0, ok=True,
        params={"query": rid, "mode": mode},
        metadata={"ws_id": "ws-5448", "user_id": "u-5448"},
    )


def _false_frame(rid: str, *, terminal: bool = True) -> AgentResponseChunk:
    payload = {
        "event_type": "chat.processing_status",
        "session_id": SESSION_ID,
        "is_processing": False,
    }
    if terminal:
        payload["is_complete"] = True
    return AgentResponseChunk(request_id=rid, channel_id="web", payload=payload)


class HangingClient:
    """AgentServer stand-in reproducing the pause/completion asymmetry.

    Streams with a scripted frame list emit those frames and then hang —
    PERSISTENT team streams stay alive across rounds by design. Streams
    without a script hang immediately: the agent-side event stream was
    cancelled without a terminal frame (the pause asymmetry), so the
    Gateway consumer waits forever — a zombie registration.
    """

    def __init__(self):
        self.scripts: dict[str, list[AgentResponseChunk]] = {}
        self.updates: dict[str, asyncio.Queue[AgentResponseChunk]] = {}
        self.started = asyncio.Queue()
        self.release = asyncio.Event()

    async def send_request_stream(self, env):
        rid = env.request_id
        await self.started.put(rid)
        for chunk in self.scripts.get(rid, []):
            yield chunk
        if rid in self.updates:
            while True:
                yield await self.updates[rid].get()
        await self.release.wait()


@pytest.fixture
async def gateway(monkeypatch):
    monkeypatch.setattr(MessageHandler, "_instance", None)
    client = HangingClient()
    handler = MessageHandler(client, session_login_bindings=NullSessionLoginBindings())
    handler._broadcast_task_global_running = AsyncMock()
    handler._trigger_before_chat_request_hook = AsyncMock()
    await handler.start_forwarding()
    yield handler, client
    client.release.set()
    for task in list(handler._stream_tasks.values()):
        task.cancel()
    await asyncio.gather(*handler._stream_tasks.values(), return_exceptions=True)
    await handler.stop_forwarding()
    if handler._fire_and_forget_tasks:
        await asyncio.gather(*handler._fire_and_forget_tasks, return_exceptions=True)


async def _start_stream(
    handler: MessageHandler, rid: str, *, mode: str = TEAM_MODE,
) -> None:
    msg = team_chat_send(rid, mode=mode)
    env = handler.message_to_e2a(msg)
    await handler._start_stream_task(msg, env, rid)


async def _drain_frontend(handler: MessageHandler, window: float) -> list[dict]:
    """Collect every frontend frame published within ``window`` seconds."""
    frames: list[dict] = []
    try:
        while True:
            msg = await asyncio.wait_for(
                handler.consume_robot_messages(timeout=None), timeout=window,
            )
            payload = msg.payload if isinstance(msg.payload, dict) else {}
            frames.append({
                "rid": msg.id,
                "event_type": payload.get("event_type", ""),
                "is_processing": payload.get("is_processing"),
                "success": payload.get("success"),
                "message": payload.get("message"),
                "has_active_task": payload.get("has_active_task"),
                "work_stopped": payload.get("work_stopped"),
                "resumable": payload.get("resumable"),
                "outcome": payload.get("outcome"),
                "target_request_id": payload.get("target_request_id"),
                "stop_confirmed": payload.get("stop_confirmed"),
            })
    except (asyncio.TimeoutError, TimeoutError):
        return frames


def _processing_false_frames(frames: list[dict]) -> list[dict]:
    return [
        f for f in frames
        if f["event_type"] == "chat.processing_status" and f["is_processing"] is False
    ]


def _pause_response(*, success: bool = True, **result) -> AgentResponse:
    return AgentResponse(
        request_id="pause", channel_id="web", ok=True,
        payload={
            "event_type": "chat.interrupt_result", "intent": "pause", "success": success,
            **result,
        },
    )


def _team_pause_message(*, target_request_id: str | None = None) -> Message:
    params = {"intent": "pause", "mode": TEAM_MODE}
    if target_request_id:
        params["target_request_id"] = target_request_id
    return Message(
        id="pause", type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_CANCEL, is_stream=False, timestamp=0, ok=True,
        params=params,
        metadata={"ws_id": "ws-5448", "user_id": "u-5448"},
    )


async def _send_delta(client: HangingClient, rid: str) -> None:
    await client.updates[rid].put(AgentResponseChunk(
        request_id=rid, channel_id="web",
        payload={"event_type": "chat.delta", "delta": "still running"},
    ))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "message"),
    [
        (_pause_response(success=False, work_stopped=False, message="轮次不匹配"), "轮次不匹配"),
        (_pause_response(work_stopped=False, message="团队已暂停"), "未确认暂停"),
        (_pause_response(work_stopped=None), "未确认暂停"),
        (_pause_response(intent="resume"), "未确认暂停"),
        (_pause_response(event_type="chat.final"), "未确认暂停"),
        (AgentResponse(request_id="pause", channel_id="web", ok=True, payload={
            "event_type": "chat.interrupt_result", "success": True,
            "stop_confirmed": True, "target_request_id": "round",
        }), "未确认暂停"),
        (AgentResponse(request_id="pause", channel_id="web", ok=True, payload={
            "event_type": "chat.interrupt_result", "success": True, "queued": True,
        }), "未确认暂停"),
        (AgentResponse(request_id="pause", channel_id="web", ok=True, payload={}), "未确认暂停"),
        (AgentResponse(request_id="pause", channel_id="web", ok=False), "未确认暂停"),
        (None, "未确认暂停"),
    ],
)
async def test_unconfirmed_pause_keeps_stream_and_reports_failure(gateway, response, message):
    handler, client = gateway
    handler._send_interrupt_to_agent = AsyncMock(return_value=response)
    client.updates["round"] = asyncio.Queue()
    await _start_stream(handler, "round")
    assert await asyncio.wait_for(client.started.get(), 2) == "round"

    pause = _team_pause_message()
    await handler._start_pause_task(handler.message_to_e2a(pause), pause, TEAM_MODE)
    await _send_delta(client, "round")

    frames = await _drain_frontend(handler, 0.1)
    assert any(frame["rid"] == "round" and frame["event_type"] == "chat.delta" for frame in frames)
    assert not _processing_false_frames(frames)
    results = [frame for frame in frames if frame["event_type"] == "chat.interrupt_result"]
    assert len(results) == 1
    assert results[0]["success"] is False
    assert results[0]["message"] == message
    assert results[0]["work_stopped"] is False
    assert results[0]["resumable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("ok", [True, False])
async def test_round_fence_refusal_keeps_reason_without_settling_web(gateway, ok):
    handler, _ = gateway
    response = _pause_response(
        success=False, message="轮次不匹配", outcome="round_fence_refused", work_stopped=False, resumable=False,
    )
    response.ok = ok
    handler._send_interrupt_to_agent = AsyncMock(return_value=response)
    pause = _team_pause_message()
    await handler._start_pause_task(handler.message_to_e2a(pause), pause, TEAM_MODE)

    frames = await _drain_frontend(handler, 0.1)
    result, = [frame for frame in frames if frame["event_type"] == "chat.interrupt_result"]
    assert result["outcome"] == "round_fence_refused"
    assert result["message"] == "轮次不匹配"
    assert result["success"] is result["work_stopped"] is result["resumable"] is False
    assert not _processing_false_frames(frames)


@pytest.mark.asyncio
@pytest.mark.parametrize("result_tags", [
    {},
    {"event_type": "chat.interrupt_result"},
    {"intent": "pause"},
    {"event_type": None, "intent": None},
])
async def test_legacy_team_pause_success_releases_old_stream(gateway, result_tags):
    handler, client = gateway
    handler._send_interrupt_to_agent = AsyncMock(return_value=AgentResponse(
        request_id="pause", channel_id="web", ok=True, payload={"success": True, **result_tags},
    ))
    await _start_stream(handler, "old-round")
    assert await asyncio.wait_for(client.started.get(), 2) == "old-round"
    old_task = handler._stream_tasks["old-round"]

    await handler.publish_user_messages(_team_pause_message())

    frames = await _drain_frontend(handler, 0.1)
    assert old_task.done()
    assert "old-round" not in handler._stream_tasks
    assert _processing_false_frames(frames)
    results = [frame for frame in frames if frame["event_type"] == "chat.interrupt_result"]
    assert len(results) == 1 and results[0]["success"] is True
    assert results[0]["has_active_task"] is True
    assert results[0]["resumable"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("with_observer", [False, True])
async def test_legacy_pause_after_natural_completion_reports_finished(gateway, with_observer):
    handler, client = gateway
    if with_observer:
        client.updates["observer"] = asyncio.Queue()
        observer = team_chat_send("observer")
        observer.params.update(query="", attach_only=True)
        await handler.publish_user_messages(observer)
        assert await asyncio.wait_for(client.started.get(), 2) == "observer"
    await _start_stream(handler, "old-round")
    assert await asyncio.wait_for(client.started.get(), 2) == "old-round"
    old_task = handler._stream_tasks["old-round"]

    async def finish_before_reply(_env, **_kwargs):
        client.release.set()
        await asyncio.wait_for(old_task, 2)
        return _pause_response()

    handler._send_interrupt_to_agent = finish_before_reply
    pause = _team_pause_message()
    await handler._start_pause_task(handler.message_to_e2a(pause), pause, TEAM_MODE)

    frames = await _drain_frontend(handler, 0.1)
    result, = [frame for frame in frames if frame["event_type"] == "chat.interrupt_result"]
    assert result["has_active_task"] is False
    assert result["resumable"] is False
    assert result["message"] == "任务已完成"
    assert "observer" not in handler._stream_tasks


@pytest.mark.asyncio
async def test_pause_covers_both_web_windows_of_the_same_session(gateway):
    handler, client = gateway
    handler._send_interrupt_to_agent = AsyncMock(return_value=_pause_response())
    for window in ("ws-5448", "ws-other"):
        chat = team_chat_send(window)
        chat.metadata["ws_id"] = window
        await handler.publish_user_messages(chat)
        assert await asyncio.wait_for(client.started.get(), 2) == window
    tasks = list(handler._stream_tasks.values())
    assert len(tasks) == 2
    pause = _team_pause_message()
    await handler._start_pause_task(handler.message_to_e2a(pause), pause, TEAM_MODE)
    assert all(task.done() for task in tasks)
    assert not handler._stream_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("later_action", ["cancel", "resume", "finished_chat"])
async def test_late_pause_cannot_overwrite_newer_session_action(gateway, later_action):
    handler, client = gateway
    sent = asyncio.Event()
    release = asyncio.Event()

    async def reply(env):
        intent = env.params.get("intent")
        if intent == "pause":
            sent.set()
            await release.wait()
            return _pause_response(work_stopped=True, resumable=True, outcome="parked", has_active_task=True)
        return AgentResponse(
            request_id=env.request_id, channel_id="web", ok=True,
            payload={"event_type": "chat.interrupt_result", "intent": intent, "success": True},
        )

    handler._send_non_stream_agent_request = reply
    await handler.publish_user_messages(team_chat_send("old-round"))
    assert await asyncio.wait_for(client.started.get(), 2) == "old-round"
    await handler.publish_user_messages(_team_pause_message())
    await asyncio.wait_for(sent.wait(), 2)
    pause_task, = handler._fire_and_forget_tasks
    try:
        if later_action == "finished_chat":
            await handler.publish_user_messages(team_chat_send("new-round"))
            assert await asyncio.wait_for(client.started.get(), 2) == "new-round"
            client.release.set()
            await asyncio.wait_for(asyncio.gather(*handler._stream_tasks.values()), 2)
        else:
            await handler.publish_user_messages(replace(
                _team_pause_message(), id="newer", params={"intent": later_action, "mode": TEAM_MODE},
            ))
            async with asyncio.timeout(2):
                while True:
                    frame = await handler.consume_robot_messages(timeout=None)
                    if frame.payload.get("intent") == later_action:
                        assert frame.payload["success"] is True
                        break
    finally:
        release.set()
    await asyncio.wait_for(pause_task, 2)
    frames = await _drain_frontend(handler, 0.1)
    assert not [frame for frame in frames if frame["rid"] == "pause"]
    if later_action == "resume":
        assert not _processing_false_frames(frames)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [None, "other-round", "old-round"])
async def test_targeted_stop_result_does_not_confirm_team_pause(gateway, target):
    handler, client = gateway
    payload = {"success": True}
    if target:
        payload.update(stop_confirmed=True, target_request_id=target, event_type="chat.interrupt_result")
    handler._send_interrupt_to_agent = AsyncMock(return_value=AgentResponse(
        request_id="pause", channel_id="web", ok=True, payload=payload,
    ))
    await _start_stream(handler, "old-round")
    assert await asyncio.wait_for(client.started.get(), 2) == "old-round"
    old_task = handler._stream_tasks["old-round"]

    pause = _team_pause_message(target_request_id="old-round")
    await handler._start_pause_task(handler.message_to_e2a(pause), pause, TEAM_MODE)

    frames = await _drain_frontend(handler, 0.1)
    assert not old_task.done()
    assert handler._stream_tasks["old-round"] is old_task
    assert not _processing_false_frames(frames)
    results = [frame for frame in frames if frame["event_type"] == "chat.interrupt_result"]
    assert len(results) == 1
    assert results[0]["work_stopped"] is False
    assert results[0]["resumable"] is False
    assert results[0]["success"] is (target == "old-round")
    if target == "old-round":
        assert results[0]["stop_confirmed"] is True
        assert results[0]["target_request_id"] == target
        assert results[0]["message"] == "指定请求已停止"


@pytest.mark.asyncio
@pytest.mark.parametrize("reuse_request_id", [False, True])
async def test_pause_ack_only_closes_streams_registered_before_request(gateway, reuse_request_id):
    handler, client = gateway
    sent = asyncio.Event()
    reply = asyncio.get_running_loop().create_future()

    async def send_interrupt(_env, **_kwargs):
        sent.set()
        return await reply

    handler._send_interrupt_to_agent = send_interrupt
    await _start_stream(handler, "old-round")
    assert await asyncio.wait_for(client.started.get(), 2) == "old-round"
    old_task = handler._stream_tasks["old-round"]
    await handler.publish_user_messages(_team_pause_message())
    await asyncio.wait_for(sent.wait(), 2)
    early_frames = await _drain_frontend(handler, 0.05)

    new_rid = "old-round" if reuse_request_id else "new-round"
    if reuse_request_id:
        old_task.cancel()
        await asyncio.wait_for(old_task, 2)
        await _drain_frontend(handler, 0.05)
    client.updates[new_rid] = asyncio.Queue()
    await _start_stream(handler, new_rid)
    assert await asyncio.wait_for(client.started.get(), 2) == new_rid
    new_task = handler._stream_tasks[new_rid]
    pause_task, = handler._fire_and_forget_tasks
    reply.set_result(_pause_response(work_stopped=True))
    await asyncio.wait_for(pause_task, 2)
    await _send_delta(client, new_rid)

    frames = early_frames + await _drain_frontend(handler, 0.1)
    assert old_task.done()
    assert handler._stream_tasks.get(new_rid) is new_task
    assert not new_task.done()
    assert any(frame["rid"] == new_rid and frame["event_type"] == "chat.delta" for frame in frames)
    assert not any(frame["event_type"] == "chat.interrupt_result" for frame in frames)
    assert not _processing_false_frames(frames)


@pytest.mark.asyncio
async def test_confirmed_pause_ends_only_the_original_sse_without_clearing_busy(gateway, monkeypatch):
    monkeypatch.setattr(outbound, "is_enterprise", lambda: True)
    handler, client = gateway
    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    _register_web_handlers(WebHandlersBindParams(channel=channel, message_handler=handler))
    channel.on_message(handler.publish_user_messages)
    handler.set_channel_manager(SimpleNamespace(get_channel=lambda channel_id: channel))
    peers = {}

    async def begin_round(rid):
        client.updates[rid] = asyncio.Queue()
        peers[rid], _, _ = await dispatch_http_request(
            channel, method="chat.send", request_id=rid, is_stream=True, use_sse=True,
            params={"session_id": SESSION_ID, "mode": TEAM_MODE, "query": rid},
        )
        assert await asyncio.wait_for(client.started.get(), 2) == rid

    async def send_interrupt(_env, **_kwargs):
        await begin_round("new-round")
        await client.updates["new-round"].put(AgentResponseChunk(
            request_id="new-round", channel_id="web", payload={
                "event_type": "chat.processing_status", "is_processing": True,
                "session_id": SESSION_ID, "runtime_state_revision": 2,
            },
        ))
        return _pause_response(work_stopped=True, resumable=True, outcome="parked")

    handler._send_interrupt_to_agent = send_interrupt
    try:
        await begin_round("old-round")
        peers["pause"], _, _ = await dispatch_http_request(
            channel, method="chat.interrupt", request_id="pause", is_stream=True,
            params={"session_id": SESSION_ID, "mode": TEAM_MODE, "intent": "pause"},
        )
        async with asyncio.timeout(2):
            settled = False
            while not settled or not channel.is_session_busy(SESSION_ID):
                frame = await handler.consume_robot_messages(timeout=None)
                await channel.send(frame)
                assert frame.payload.get("is_processing") is not False
                if frame.id == "pause" and frame.type == "res":
                    settled = True
            answer = await peers["pause"].wait_response("pause", timeout=1, result_event="chat.interrupt_result")
            assert answer["payload"]["success"] is True
            assert "event_type" not in answer["payload"]
            await _send_delta(client, "new-round")
            await channel.send(await handler.consume_robot_messages(timeout=None))
            async for frame in peers["new-round"].iter_sse_frames("new-round"):
                if frame.get("event") == "chat.delta":
                    break
            else:
                pytest.fail("new SSE closed before its delta")
            assert channel.is_session_busy(SESSION_ID)
            original = [frame async for frame in peers["old-round"].iter_sse_frames("old-round")]
            assert original[0]["id"] == "old-round"
            assert not any(frame.get("event") == "chat.error" for frame in original)
    finally:
        for peer in peers.values():
            await channel.unregister_request_outbound(peer)


@pytest.mark.asyncio
@pytest.mark.parametrize("start_new_round", ["before_ack", "during_publish", None])
async def test_http_pause_settles_original_request_without_freezing_new_round(gateway, start_new_round):
    handler, client = gateway
    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    _register_web_handlers(WebHandlersBindParams(channel=channel, message_handler=handler))
    channel.on_message(handler.publish_user_messages)

    async def begin_round():
        await _start_stream(handler, "new-round")
        assert await asyncio.wait_for(client.started.get(), 2) == "new-round"

    async def send_interrupt(_env, **_kwargs):
        if start_new_round == "before_ack":
            await begin_round()
        return _pause_response(work_stopped=True, resumable=True, outcome="parked", has_active_task=True)

    async def apply_outbound(message):
        if start_new_round == "during_publish" and message.payload.get("event_type") == "chat.interrupt_result":
            await begin_round()

    handler._send_interrupt_to_agent = send_interrupt
    handler.set_outbound_pipeline(SimpleNamespace(apply=apply_outbound))
    peer, request_id, _ = await dispatch_http_request(
        channel, method="chat.interrupt", request_id="pause", is_stream=True,
        params={"session_id": SESSION_ID, "mode": TEAM_MODE, "intent": "pause"},
    )
    try:
        async with asyncio.timeout(2):
            while True:
                frame = await handler.consume_robot_messages(timeout=None)
                assert frame.payload.get("is_processing") is not False
                await channel.send(frame)
                if frame.type == "res" or frame.payload.get("event_type") == "chat.interrupt_result":
                    break
            answer = await peer.wait_response(request_id, timeout=1, result_event="chat.interrupt_result")
        assert answer["ok"] is True, answer
        assert answer["id"] == request_id
        result = answer["payload"]
        assert result["session_id"] == SESSION_ID
        assert result["success"] is True
        assert result["outcome"] == "parked"
        if start_new_round:
            assert not handler._stream_tasks["new-round"].done()
            assert "event_type" not in result
        else:
            assert result["event_type"] == "chat.interrupt_result"
            assert result["work_stopped"] is True
            assert result["resumable"] is True
            assert result["has_active_task"] is True
    finally:
        await channel.unregister_request_outbound(peer)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_old_stream", [False, True])
async def test_pause_rechecks_idle_before_queueing_final_status(gateway, has_old_stream):
    handler, client = gateway
    handler._send_interrupt_to_agent = AsyncMock(return_value=_pause_response(work_stopped=True))
    client.updates["new-round"] = asyncio.Queue()
    finalizing = asyncio.Event()
    resume_publish = asyncio.Event()

    async def apply_outbound(message):
        if message.payload.get("is_processing") is False:
            finalizing.set()
            await resume_publish.wait()

    handler.set_outbound_pipeline(SimpleNamespace(apply=apply_outbound))
    if has_old_stream:
        await _start_stream(handler, "old-round")
        assert await asyncio.wait_for(client.started.get(), 2) == "old-round"
    pause = _team_pause_message()
    pause_task = handler._start_pause_task(handler.message_to_e2a(pause), pause, TEAM_MODE)
    try:
        await asyncio.wait_for(finalizing.wait(), 2)
        await _start_stream(handler, "new-round")
        assert await asyncio.wait_for(client.started.get(), 2) == "new-round"
    finally:
        resume_publish.set()
    await asyncio.wait_for(pause_task, 2)
    await _send_delta(client, "new-round")

    frames = await _drain_frontend(handler, 0.1)
    assert any(frame["rid"] == "new-round" and frame["event_type"] == "chat.delta" for frame in frames)
    assert not _processing_false_frames(frames)
    # The pause result is published before the local idle frame so the
    # frontend sees the confirmed pause even when a new round supersedes the
    # pending processing_status(false) publication.
    pause_results = [
        frame for frame in frames if frame["event_type"] == "chat.interrupt_result"
    ]
    assert len(pause_results) == 1
    assert pause_results[0]["rid"] == "pause"
    assert pause_results[0]["success"] is True
    assert pause_results[0]["work_stopped"] is True


@pytest.mark.asyncio
async def test_team_authoritative_false_passes_despite_zombie_streams(gateway):
    handler, client = gateway

    # Rounds parked by pause: two chat.send consumers whose agent-side stream
    # was cancelled without a terminal frame.
    await _start_stream(handler, "zombie-924")
    await _start_stream(handler, "zombie-960")
    assert await asyncio.wait_for(client.started.get(), 5) == "zombie-924"
    assert await asyncio.wait_for(client.started.get(), 5) == "zombie-960"

    # The pause asymmetry: nothing cancelled the Gateway consumers, so both
    # tasks are still hanging on their receive queue — zombie registrations
    # that the old withholding branch treated as "the session is still busy".
    assert not handler._stream_tasks["zombie-924"].done()
    assert not handler._stream_tasks["zombie-960"].done()

    # The surviving PERSISTENT stream delivers the authoritative false frame
    # once the team goes idle. The sibling predicate still reports the
    # zombies (G1 changes the caller, not this fact) — and yet the team
    # owner's false frame must reach the frontend regardless.
    client.scripts["persistent-995"] = [_false_frame("persistent-995")]
    await _start_stream(handler, "persistent-995")
    assert await asyncio.wait_for(client.started.get(), 5) == "persistent-995"
    assert handler._session_has_streams_blocking_processing_false(
        SESSION_ID, exclude_rid="persistent-995",
    )

    frames = await _drain_frontend(handler, 0.5)
    delivered = _processing_false_frames(frames)
    assert delivered and delivered[-1]["rid"] == "persistent-995"


@pytest.mark.asyncio
async def test_non_team_false_still_withheld_while_sibling_running(gateway):
    handler, client = gateway

    # A long-running non-team conversation stream, and a second stream whose
    # single request ends while the first one is still running.
    await _start_stream(handler, "sibling-agent-777", mode=NON_TEAM_MODE)
    assert await asyncio.wait_for(client.started.get(), 5) == "sibling-agent-777"
    client.scripts["owner-agent-778"] = [_false_frame("owner-agent-778")]
    await _start_stream(handler, "owner-agent-778", mode=NON_TEAM_MODE)
    assert await asyncio.wait_for(client.started.get(), 5) == "owner-agent-778"

    # G1 lifts the withhold for team owners only: a non-team stream's false
    # frame is the end of a single request and must still be withheld while
    # a sibling chat stream is running (auto-finalize stays with the last
    # stream to exit).
    frames = await _drain_frontend(handler, 0.5)
    assert _processing_false_frames(frames) == []


@pytest.mark.asyncio
async def test_team_single_work_false_without_terminal_still_withheld(gateway):
    handler, client = gateway

    # Round-authoritative terminals carry is_complete=True; a bare false is
    # one of several parallel owner works finishing (org root team) and must
    # keep waiting for its siblings even on a team stream. This guards the
    # narrowing of G1: team mode alone must not lift the withhold.
    await _start_stream(handler, "owner-work-1")
    assert await asyncio.wait_for(client.started.get(), 5) == "owner-work-1"
    client.scripts["owner-work-2"] = [_false_frame("owner-work-2", terminal=False)]
    await _start_stream(handler, "owner-work-2")
    assert await asyncio.wait_for(client.started.get(), 5) == "owner-work-2"

    frames = await _drain_frontend(handler, 0.5)
    assert _processing_false_frames(frames) == []


@pytest.mark.asyncio
async def test_team_second_round_false_passes_with_first_round_alive(gateway):
    handler, client = gateway

    # Round 1 completes: its authoritative false frame is delivered (no
    # sibling registration exists at that point) and its PERSISTENT stream
    # survives into round 2 by design.
    client.scripts["persistent-round1"] = [_false_frame("persistent-round1")]
    await _start_stream(handler, "persistent-round1")
    assert await asyncio.wait_for(client.started.get(), 5) == "persistent-round1"
    frames = await _drain_frontend(handler, 0.5)
    assert [f["rid"] for f in _processing_false_frames(frames)] == ["persistent-round1"]

    # Round 2 starts while round 1's stream is still registered. The old
    # withholding branch dropped round 2's false frame (gap A, verified E2E
    # on develop: agent _deliver fired, gateway never dispatched, frontend
    # never received it); it must now pass.
    client.scripts["persistent-round2"] = [_false_frame("persistent-round2")]
    await _start_stream(handler, "persistent-round2")
    assert await asyncio.wait_for(client.started.get(), 5) == "persistent-round2"
    frames = await _drain_frontend(handler, 0.5)
    assert [f["rid"] for f in _processing_false_frames(frames)] == ["persistent-round2"]

    # The round-1 PERSISTENT stream keeps living — survivorship is by design
    # and must not be disturbed by round 2's terminal signal.
    assert not handler._stream_tasks["persistent-round1"].done()


@pytest.mark.asyncio
async def test_pause_cancels_gateway_stream_consumers(gateway):
    handler, client = gateway
    handler._send_interrupt_to_agent = AsyncMock(
        return_value=_pause_response()
    )

    # A running round plus a PERSISTENT survivor from an earlier round.
    await _start_stream(handler, "persistent-round1")
    await _start_stream(handler, "foreground-round2")
    assert await asyncio.wait_for(client.started.get(), 5) == "persistent-round1"
    assert await asyncio.wait_for(client.started.get(), 5) == "foreground-round2"

    # chat.cancel intent=pause walks the forward loop's pause branch. Hold
    # the task references first: once cancelled, the consumers pop themselves
    # out of _stream_tasks in their finally blocks.
    victim_tasks = {
        rid: handler._stream_tasks[rid]
        for rid in ("persistent-round1", "foreground-round2")
    }
    pause_msg = Message(
        id="pause-req-1", type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_CANCEL, is_stream=False, timestamp=0, ok=True,
        params={"intent": "pause", "mode": TEAM_MODE},
        metadata={"ws_id": "ws-5448", "user_id": "u-5448"},
    )
    await handler.publish_user_messages(pause_msg)

    # The gateway consumers are cancelled — no zombie registration survives
    # pause (issue 5448's production trigger: the agent-side round is parked
    # and its event streams die without a wire terminal frame, so consumers
    # left alive would hang on their receive queues forever).
    async with asyncio.timeout(2):
        while not all(t.done() for t in victim_tasks.values()):
            await asyncio.sleep(0.01)
    assert SESSION_ID not in handler._stream_sessions.values()

    # The frontend sees the session-level false: the last cancelled consumer
    # finalizes itself (process_stream finally), so the spinner stops.
    frames = await _drain_frontend(handler, 0.5)
    assert _processing_false_frames(frames)
    assert any(frame["event_type"] == "chat.interrupt_result" and frame["success"] is True for frame in frames)


@pytest.mark.asyncio
async def test_pause_on_idle_session_broadcasts_false(gateway):
    """Double-pause on an idle session (issue 5762 / gap B).

    No stream is left to cancel and no cancelled consumer can finalize
    itself, so the explicit fallback must broadcast the session-level false
    — otherwise a resume-synthesized true strands the frontend spinner
    until the next terminal event.
    """
    handler, client = gateway
    handler._send_interrupt_to_agent = AsyncMock(
        return_value=_pause_response(work_stopped=True, outcome="already_idle", has_active_task=False)
    )

    pause_msg = Message(
        id="pause-req-2", type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_CANCEL, is_stream=False, timestamp=0, ok=True,
        params={"intent": "pause", "mode": TEAM_MODE},
        metadata={"ws_id": "ws-5448", "user_id": "u-5448"},
    )
    await handler.publish_user_messages(pause_msg)

    frames = await _drain_frontend(handler, 0.5)
    assert _processing_false_frames(frames)
    results = [frame for frame in frames if frame["event_type"] == "chat.interrupt_result"]
    assert len(results) == 1
    assert results[0]["success"] is True
    assert results[0]["has_active_task"] is False
    assert results[0]["work_stopped"] is True
    assert results[0]["resumable"] is False
    assert results[0]["outcome"] == "already_idle"


@pytest.mark.asyncio
async def test_pause_on_single_agent_session_keeps_streams(gateway):
    """Single-agent pause is a recoverable park, not a kill (review P2).

    The Deep adapter parks the round via StreamEventRail and the SAME stream
    keeps producing after resume, so the gateway consumer must survive the
    pause — cancelling it would drop the resumed round's output mid-flight.
    """
    handler, client = gateway
    sent = asyncio.Event()
    release_interrupt = asyncio.Event()

    async def send_interrupt(_env, **_kwargs):
        sent.set()
        await release_interrupt.wait()

    handler._send_interrupt_to_agent = send_interrupt

    await _start_stream(handler, "agent-round-1", mode=NON_TEAM_MODE)
    assert await asyncio.wait_for(client.started.get(), 5) == "agent-round-1"

    pause_msg = Message(
        id="pause-req-3", type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_CANCEL, is_stream=False, timestamp=0, ok=True,
        params={"intent": "pause", "mode": NON_TEAM_MODE},
        metadata={"ws_id": "ws-5448", "user_id": "u-5448"},
    )
    await handler.publish_user_messages(pause_msg)

    try:
        await asyncio.wait_for(sent.wait(), 2)
        pending = tuple(handler._fire_and_forget_tasks)
        frames = await _drain_frontend(handler, 0.1)
    finally:
        release_interrupt.set()
    assert len(pending) == 1
    await asyncio.wait_for(pending[0], 2)
    assert not handler._fire_and_forget_tasks
    task = handler._stream_tasks.get("agent-round-1")
    assert task is not None and not task.done()

    frames += await _drain_frontend(handler, 0.1)
    results = [frame for frame in frames if frame["event_type"] == "chat.interrupt_result"]
    assert len(results) == 1 and results[0]["success"] is True
    assert not _processing_false_frames(frames)


@pytest.mark.asyncio
async def test_pause_governance_skipped_when_interrupt_rejected(gateway):
    """Governance must not cancel consumers before the pause is confirmed.

    If the AgentServer rejects or fails the interrupt the round is still
    producing on those streams; cancelling the gateway consumers would
    silently drop its output (the mirror image of issue 5448).
    """
    handler, client = gateway
    handler._send_interrupt_to_agent = AsyncMock(
        return_value=AgentResponse(request_id="pause-req-4", channel_id="web", ok=False)
    )

    await _start_stream(handler, "team-round-1")
    assert await asyncio.wait_for(client.started.get(), 5) == "team-round-1"

    pause_msg = Message(
        id="pause-req-4", type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_CANCEL, is_stream=False, timestamp=0, ok=True,
        params={"intent": "pause", "mode": TEAM_MODE},
        metadata={"ws_id": "ws-5448", "user_id": "u-5448"},
    )
    await handler.publish_user_messages(pause_msg)

    await asyncio.sleep(0.2)
    task = handler._stream_tasks.get("team-round-1")
    assert task is not None and not task.done()

    frames = await _drain_frontend(handler, 0.3)
    assert not _processing_false_frames(frames)


async def _drain_frontend_messages(handler: MessageHandler, window: float) -> list[Message]:
    frames: list[Message] = []
    try:
        while True:
            frames.append(
                await asyncio.wait_for(
                    handler.consume_robot_messages(timeout=None), timeout=window,
                )
            )
    except (asyncio.TimeoutError, TimeoutError):
        return frames


@pytest.mark.asyncio
async def test_pause_waits_for_backend_and_relays_authoritative_result(gateway):
    """Issue 8378: no local result before AgentServer confirms the pause."""
    handler, _client = gateway
    backend_release = asyncio.Event()
    seen_kwargs: dict = {}

    async def _slow_interrupt(env, **kwargs):
        seen_kwargs.update(kwargs)
        await backend_release.wait()
        return SimpleNamespace(
            ok=True,
            request_id="pause-req-8378",
            channel_id="web",
            payload={
                "event_type": "chat.interrupt_result",
                "intent": "pause",
                "success": True,
                "message": "团队已暂停",
                "work_stopped": True,
                "resumable": True,
                "outcome": "parked",
                "has_active_task": True,
            },
            metadata={},
        )

    handler._send_interrupt_to_agent = _slow_interrupt

    pause_msg = Message(
        id="pause-req-8378", type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_CANCEL, is_stream=False, timestamp=0, ok=True,
        params={"intent": "pause", "mode": TEAM_MODE},
        metadata={"ws_id": "ws-8378", "user_id": "u-8378"},
    )
    await handler.publish_user_messages(pause_msg)

    assert await handler.consume_robot_messages(timeout=0.1) is None

    backend_release.set()
    messages = await _drain_frontend_messages(handler, 0.5)
    results = [
        msg for msg in messages
        if isinstance(msg.payload, dict)
        and msg.payload.get("event_type") == "chat.interrupt_result"
    ]
    assert len(results) == 1
    payload = results[0].payload
    assert payload["intent"] == "pause"
    assert payload["success"] is True
    assert payload["message"] == "任务已暂停"
    assert payload["work_stopped"] is True
    assert payload["resumable"] is True
    assert payload["outcome"] == "parked"
    assert payload["has_active_task"] is True
    assert seen_kwargs.get("session_id") == SESSION_ID
    assert seen_kwargs.get("channel_id") == "web"


@pytest.mark.asyncio
async def test_pause_rejection_is_relayed_without_cancelling_stream(gateway):
    """Issue 8378: a failed/refused pause must not cancel live stream consumers."""
    handler, client = gateway
    handler._send_interrupt_to_agent = AsyncMock(
        return_value=SimpleNamespace(
            ok=True,
            request_id="pause-req-rejected",
            channel_id="web",
            payload={
                "event_type": "chat.interrupt_result",
                "intent": "pause",
                "success": False,
                "message": "暂停被拒绝",
                "work_stopped": False,
                "resumable": True,
                "outcome": "round_fence_refused",
            },
            metadata={},
        )
    )

    await _start_stream(handler, "team-round-rejected")
    assert await asyncio.wait_for(client.started.get(), 5) == "team-round-rejected"

    pause_msg = Message(
        id="pause-req-rejected", type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_CANCEL, is_stream=False, timestamp=0, ok=True,
        params={"intent": "pause", "mode": TEAM_MODE},
        metadata={"ws_id": "ws-8378", "user_id": "u-8378"},
    )
    await handler.publish_user_messages(pause_msg)
    messages = await _drain_frontend_messages(handler, 0.5)

    assert not handler._stream_tasks["team-round-rejected"].done()
    results = [
        msg for msg in messages
        if isinstance(msg.payload, dict)
        and msg.payload.get("event_type") == "chat.interrupt_result"
    ]
    assert len(results) == 1
    assert results[0].payload["success"] is False
    assert results[0].payload["work_stopped"] is False
    assert results[0].payload["message"] == "暂停被拒绝"
    assert not _processing_false_frames([
        {
            "event_type": msg.payload.get("event_type", ""),
            "is_processing": msg.payload.get("is_processing"),
            "rid": msg.id,
        }
        for msg in messages
        if isinstance(msg.payload, dict)
    ])


def _pause_completion_wire(session_id: str = SESSION_ID) -> dict:
    from e2a.wire_codec import encode_agent_chunk_for_wire

    chunk = AgentResponseChunk(
        request_id="team-session-live",
        channel_id="web",
        payload={
            "event_type": "chat.processing_status",
            "session_id": session_id,
            "is_processing": False,
            "is_complete": True,
        },
    )
    wire = encode_agent_chunk_for_wire(
        chunk, response_id="team-session-live", sequence=0,
    )
    wire["session_id"] = session_id
    return wire


def _pause_message(request_id: str) -> Message:
    return Message(
        id=request_id, type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_CANCEL, is_stream=False, timestamp=0, ok=True,
        params={"intent": "pause", "mode": TEAM_MODE},
        metadata={
            "ws_id": "ws-8378", "user_id": "u-8378", "method": "chat.interrupt",
        },
    )


@pytest.mark.asyncio
async def test_pause_completion_push_waits_for_interrupt_result(gateway):
    """Issue 8378: ps{false} pushed before the HTTP response must reach the
    frontend after the authoritative chat.interrupt_result."""
    handler, _client = gateway
    handler._cancel_streams_for_paused_session = AsyncMock()
    completion_wire = _pause_completion_wire()

    async def _slow_interrupt(env, **kwargs):
        await handler._handle_agent_server_push(completion_wire)
        assert await handler.consume_robot_messages(timeout=0.05) is None
        return SimpleNamespace(
            ok=True,
            request_id="pause-req-ordering",
            channel_id="web",
            payload={
                "event_type": "chat.interrupt_result",
                "intent": "pause",
                "success": True,
                "message": "团队已暂停",
                "work_stopped": True,
                "resumable": True,
                "outcome": "parked",
                "has_active_task": True,
            },
            metadata={},
        )

    handler._send_interrupt_to_agent = _slow_interrupt
    pause_msg = _pause_message("pause-req-ordering")
    handler._pending_team_pauses[SESSION_ID] = asyncio.current_task()
    await handler._send_pause_and_govern_streams(
        handler.message_to_e2a(pause_msg), pause_msg, TEAM_MODE, {},
    )

    messages = await _drain_frontend_messages(handler, 0.3)
    event_types = [
        msg.payload.get("event_type")
        for msg in messages
        if isinstance(msg.payload, dict)
    ]
    assert "chat.interrupt_result" in event_types
    assert "chat.processing_status" in event_types
    assert event_types.index("chat.interrupt_result") < event_types.index(
        "chat.processing_status"
    )
    result = next(
        msg for msg in messages
        if isinstance(msg.payload, dict)
        and msg.payload.get("event_type") == "chat.interrupt_result"
    )
    assert result.payload["message"] == "任务已暂停"
    assert result.payload["has_active_task"] is True
    assert not handler._pause_result_pending
    assert not handler._deferred_pause_pushes


@pytest.mark.asyncio
async def test_local_pause_completion_waits_for_interrupt_result_without_web_method(gateway):
    """A pause message without metadata.method must still publish the result first."""
    handler, _client = gateway
    handler._cancel_streams_for_paused_session = AsyncMock()
    handler._send_interrupt_to_agent = AsyncMock(return_value=_pause_response(
        work_stopped=True, resumable=True, outcome="parked", has_active_task=True,
    ))
    pause_msg = _team_pause_message()
    assert "method" not in (pause_msg.metadata or {})
    handler._pending_team_pauses[SESSION_ID] = asyncio.current_task()
    await handler._send_pause_and_govern_streams(
        handler.message_to_e2a(pause_msg), pause_msg, TEAM_MODE, {},
    )

    messages = await _drain_frontend_messages(handler, 0.3)
    event_types = [
        msg.payload.get("event_type")
        for msg in messages
        if isinstance(msg.payload, dict)
    ]
    assert "chat.interrupt_result" in event_types
    assert "chat.processing_status" in event_types
    assert event_types.index("chat.interrupt_result") < event_types.index(
        "chat.processing_status"
    )
    assert not handler._pause_result_pending


@pytest.mark.asyncio
async def test_deferred_pause_completion_flushes_when_interrupt_fails(gateway):
    """A failed pause still releases the deferred terminal frame."""
    handler, _client = gateway
    handler._cancel_streams_for_paused_session = AsyncMock()
    completion_wire = _pause_completion_wire()

    async def _failed_interrupt(env, **kwargs):
        await handler._handle_agent_server_push(completion_wire)
        return None

    handler._send_interrupt_to_agent = _failed_interrupt
    pause_msg = _pause_message("pause-req-failed")
    handler._pending_team_pauses[SESSION_ID] = asyncio.current_task()
    await handler._send_pause_and_govern_streams(
        handler.message_to_e2a(pause_msg), pause_msg, TEAM_MODE, {},
    )

    messages = await _drain_frontend_messages(handler, 0.3)
    event_types = [
        msg.payload.get("event_type")
        for msg in messages
        if isinstance(msg.payload, dict)
    ]
    assert "chat.interrupt_result" in event_types
    assert "chat.processing_status" in event_types
    assert event_types.index("chat.interrupt_result") < event_types.index(
        "chat.processing_status"
    )
    assert not handler._pause_result_pending
    assert not handler._deferred_pause_pushes


@pytest.mark.asyncio
async def test_deferred_pause_completion_flushes_when_window_closes(gateway):
    handler, _client = gateway
    handler._begin_pause_result_window(SESSION_ID, "pause-req-window")
    await handler._handle_agent_server_push(_pause_completion_wire())
    assert len(handler._deferred_pause_pushes[SESSION_ID]) == 1

    await handler._end_pause_result_window(SESSION_ID, "pause-req-window")

    frame = await handler.consume_robot_messages(timeout=0.2)
    assert frame is not None
    assert frame.payload["event_type"] == "chat.processing_status"
    assert frame.payload["is_processing"] is False
    assert not handler._pause_result_pending
    assert not handler._deferred_pause_pushes


@pytest.mark.asyncio
async def test_stale_deferred_pause_completion_is_dropped_when_new_pause_takes_over(gateway):
    handler, _client = gateway
    handler._begin_pause_result_window(SESSION_ID, "pause-req-old")
    await handler._handle_agent_server_push(_pause_completion_wire())
    assert len(handler._deferred_pause_pushes[SESSION_ID]) == 1
    handler._pending_team_pauses[SESSION_ID] = object()

    await handler._end_pause_result_window(SESSION_ID, "pause-req-old")

    assert await handler.consume_robot_messages(timeout=0.1) is None
    assert not handler._pause_result_pending
    assert not handler._deferred_pause_pushes


@pytest.mark.asyncio
async def test_deferred_pause_completion_flushes_with_preexisting_unary_chat(gateway):
    """A pause-neighbor unary chat existing before the window is not a new round."""
    handler, _client = gateway
    old_unary = Message(
        id="unary-old", type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_SEND, is_stream=False, timestamp=0, ok=True,
        params={"query": "old", "mode": TEAM_MODE},
        metadata={"ws_id": "ws-5448"},
    )
    handler._non_stream_chat_messages["unary-old"] = old_unary
    assert handler._session_has_streams_blocking_processing_false(SESSION_ID) is True

    handler._begin_pause_result_window(SESSION_ID, "pause-req-unary")
    await handler._handle_agent_server_push(_pause_completion_wire())
    assert len(handler._deferred_pause_pushes[SESSION_ID]) == 1

    await handler._end_pause_result_window(SESSION_ID, "pause-req-unary")

    frame = await handler.consume_robot_messages(timeout=0.2)
    assert frame is not None
    assert frame.payload["event_type"] == "chat.processing_status"
    assert frame.payload["is_processing"] is False
    assert not handler._deferred_pause_pushes


@pytest.mark.asyncio
async def test_stale_deferred_pause_completion_is_dropped_when_new_round_registers(gateway):
    handler, _client = gateway
    handler._begin_pause_result_window(SESSION_ID, "pause-req-active")
    await handler._handle_agent_server_push(_pause_completion_wire())
    assert len(handler._deferred_pause_pushes[SESSION_ID]) == 1

    env = handler.message_to_e2a(team_chat_send("new-round"))
    registered_rid = env.request_id or "new-round"
    dummy_task = asyncio.create_task(asyncio.sleep(10))
    try:
        handler._register_stream_consumer(
            env, SESSION_ID, dummy_task,
            metadata={"ws_id": "ws-5448"}, app_id="", emit_processing_status=True,
        )
        assert handler._session_has_streams_blocking_processing_false(SESSION_ID) is True
    finally:
        handler._pop_stream_tracking(registered_rid)
        dummy_task.cancel()
        await asyncio.gather(dummy_task, return_exceptions=True)

    await handler._end_pause_result_window(SESSION_ID, "pause-req-active")

    assert await handler.consume_robot_messages(timeout=0.1) is None
    assert not handler._pause_result_pending
    assert not handler._deferred_pause_pushes


@pytest.mark.asyncio
async def test_stale_deferred_pause_completion_is_dropped_when_directed_pause_sees_new_round(gateway):
    handler, _client = gateway
    handler._begin_pause_result_window(SESSION_ID, "pause-req-directed")
    await handler._handle_agent_server_push(_pause_completion_wire())
    assert len(handler._deferred_pause_pushes[SESSION_ID]) == 1

    handler._note_session_work_registered(SESSION_ID)
    await handler._end_pause_result_window(
        SESSION_ID, "pause-req-directed", check_busy=False,
    )

    assert await handler.consume_robot_messages(timeout=0.1) is None
    assert not handler._pause_result_pending
    assert not handler._deferred_pause_pushes
    assert SESSION_ID not in handler._session_work_seq


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["cancel", "resume"])
async def test_cancel_or_resume_supersedes_deferred_pause_completion(gateway, intent):
    handler, _client = gateway
    handler._send_non_stream_agent_request = AsyncMock(return_value=AgentResponse(
        request_id="newer", channel_id="web", ok=True,
        payload={"event_type": "chat.interrupt_result", "intent": intent, "success": True},
    ))
    handler._send_interrupt_to_agent = AsyncMock(return_value=AgentResponse(
        request_id="newer", channel_id="web", ok=True,
        payload={"event_type": "chat.interrupt_result", "intent": intent, "success": True},
    ))
    handler._begin_pause_result_window(SESSION_ID, "pause-req-inflight")
    await handler._handle_agent_server_push(_pause_completion_wire())
    assert len(handler._deferred_pause_pushes[SESSION_ID]) == 1

    await handler.publish_user_messages(replace(
        _team_pause_message(),
        id="newer",
        params={"intent": intent, "mode": TEAM_MODE},
    ))
    async with asyncio.timeout(2):
        while handler._session_work_seq.get(SESSION_ID, 0) == 0:
            await asyncio.sleep(0.01)
        # Let the forward loop finish the later action before closing the window.
        await asyncio.sleep(0.05)

    await handler._end_pause_result_window(SESSION_ID, "pause-req-inflight")
    messages = await _drain_frontend_messages(handler, 0.2)
    assert not [
        msg for msg in messages
        if isinstance(msg.payload, dict)
        and msg.payload.get("event_type") == "chat.processing_status"
        and msg.payload.get("is_processing") is False
    ]
    assert not handler._pause_result_pending
    assert not handler._deferred_pause_pushes


@pytest.mark.asyncio
async def test_forget_session_context_keeps_active_pause_window_state(gateway):
    handler, _client = gateway
    old_unary = Message(
        id="unary-old", type="req", channel_id="web", session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_SEND, is_stream=False, timestamp=0, ok=True,
        params={"query": "old", "mode": TEAM_MODE},
        metadata={"ws_id": "ws-5448"},
    )
    handler._non_stream_chat_messages["unary-old"] = old_unary
    handler._session_last_user_query[SESSION_ID] = "remembered"
    handler._session_last_originator[SESSION_ID] = ("web", "alice")
    handler._begin_pause_result_window(SESSION_ID, "pause-req-forget")
    await handler._handle_agent_server_push(_pause_completion_wire())
    assert len(handler._deferred_pause_pushes[SESSION_ID]) == 1

    handler.forget_session_context(SESSION_ID)

    assert SESSION_ID not in handler._session_last_user_query
    assert SESSION_ID not in handler._session_last_originator
    assert SESSION_ID in handler._pause_result_pending
    assert SESSION_ID in handler._pause_result_work_baseline

    await handler._end_pause_result_window(SESSION_ID, "pause-req-forget")
    messages = await _drain_frontend_messages(handler, 0.2)
    assert any(
        isinstance(msg.payload, dict)
        and msg.payload.get("event_type") == "chat.processing_status"
        and msg.payload.get("is_processing") is False
        for msg in messages
    )
    assert not handler._pause_result_pending
    assert not handler._deferred_pause_pushes
    assert SESSION_ID not in handler._pause_result_work_baseline
    assert SESSION_ID not in handler._session_work_seq


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [
    {},
    {"work_stopped": True},
    {"resumable": True},
    {"work_stopped": True, "resumable": False},
])
async def test_successful_legacy_team_pause_message_is_normalized(gateway, fields):
    handler, _client = gateway
    handler._cancel_streams_for_paused_session = AsyncMock(return_value=False)
    handler._send_interrupt_to_agent = AsyncMock(return_value=AgentResponse(
        request_id="pause", channel_id="web", ok=True,
        payload={
            "event_type": "chat.interrupt_result", "intent": "pause",
            "success": True, "message": "团队已暂停", **fields,
        },
    ))
    pause_msg = _pause_message("pause-req-normalize")
    handler._pending_team_pauses[SESSION_ID] = asyncio.current_task()
    await handler._send_pause_and_govern_streams(
        handler.message_to_e2a(pause_msg), pause_msg, TEAM_MODE, {},
    )

    messages = await _drain_frontend_messages(handler, 0.2)
    results = [
        msg for msg in messages
        if isinstance(msg.payload, dict)
        and msg.payload.get("event_type") == "chat.interrupt_result"
    ]
    assert len(results) == 1
    assert results[0].payload["success"] is True
    assert results[0].payload["message"] == "任务已暂停"


@pytest.mark.asyncio
async def test_pause_task_snapshots_baseline_before_new_round_registers(gateway):
    handler, _client = gateway
    handler._cancel_streams_for_paused_session = AsyncMock()
    completion_wire = _pause_completion_wire()

    async def _slow_interrupt(env, **kwargs):
        await handler._handle_agent_server_push(completion_wire)
        return _pause_response(
            work_stopped=True, resumable=True, outcome="parked", has_active_task=True,
        )

    handler._send_interrupt_to_agent = _slow_interrupt
    pause_msg = _pause_message("pause-req-baseline")
    pause_task = handler._start_pause_task(
        handler.message_to_e2a(pause_msg), pause_msg, TEAM_MODE,
    )
    # No await yet: the pause task has not had its first event-loop step. A
    # round registering here must still be newer than the pause window baseline.
    handler._pending_team_pauses.pop(SESSION_ID, None)
    handler._note_session_work_registered(SESSION_ID)
    await asyncio.wait_for(pause_task, 2)

    messages = await _drain_frontend_messages(handler, 0.2)
    assert not [
        msg for msg in messages
        if isinstance(msg.payload, dict)
        and msg.payload.get("event_type") == "chat.processing_status"
        and msg.payload.get("is_processing") is False
    ]
    assert not handler._pause_result_pending
    assert not handler._deferred_pause_pushes
    assert SESSION_ID not in handler._session_work_seq


@pytest.mark.asyncio
async def test_cancelled_pause_task_before_start_closes_window(gateway):
    handler, _client = gateway
    pause_msg = _pause_message("pause-req-cancel-before-start")
    pause_task = handler._start_pause_task(
        handler.message_to_e2a(pause_msg), pause_msg, TEAM_MODE,
    )
    pause_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pause_task
    async with asyncio.timeout(2):
        while SESSION_ID in handler._pause_result_pending:
            await asyncio.sleep(0.01)
    assert SESSION_ID not in handler._pause_result_work_baseline
    assert SESSION_ID not in handler._session_work_seq
