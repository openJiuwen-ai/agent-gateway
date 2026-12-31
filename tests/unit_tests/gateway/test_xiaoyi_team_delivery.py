# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for Team messages delivered to a Xiaoyi human seat."""

from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock, Mock

import pytest

from e2a.message import EventType, Message
from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.xiaoyi import xiaoyi_connect
from agent_gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_connect import (
    XiaoYiPushService,
    XiaoyiChannel,
    XiaoyiChannelConfig,
)
from agent_gateway.message_handler.join_exit_handlers import _with_xiaoyi_team_task_hold
from agent_gateway.routing.keys import XiaoyiDeliveryTarget
from agent_gateway.routing.session_sharing import RoutingTarget

_AGENT_ID = "agent-user-1"
_PHYSICAL_SESSION_ID = "physical-session-1"
_LOGICAL_SESSION_ID = "logical-session-1"
_TASK_ID = "task-1"
_PUSH_ID = "push-1"


def _channel(*, capture_wire: bool = False) -> XiaoyiChannel:
    channel = XiaoyiChannel(
        XiaoyiChannelConfig(
            channel_id="xiaoyi",
            agent_id=_AGENT_ID,
            api_id="api-1",
            push_id=_PUSH_ID,
            enable_streaming=True,
        ),
        RobotMessageRouter(),
    )
    if capture_wire:
        channel._ws_connections = {"primary": AsyncMock()}
        return channel
    channel._ws_connections = {"primary": object()}
    channel._send_text_response = AsyncMock()
    channel._send_ws_to_user = AsyncMock(return_value=False)
    channel._send_push_to_user = AsyncMock()
    channel._send_status_update_with_state = AsyncMock()
    return channel


def _active_route(channel: XiaoyiChannel, *, seen_at: float | None = None) -> None:
    channel._active_push_sessions[_AGENT_ID] = (
        _PHYSICAL_SESSION_ID,
        _TASK_ID,
        _PUSH_ID,
        time.time() if seen_at is None else seen_at,
    )


def _join_notice(*, hold: bool = True) -> Message:
    metadata = {
        "xiaoyi_session_id": _PHYSICAL_SESSION_ID,
        "xiaoyi_task_id": _TASK_ID,
        "xiaoyi_conversation_id": _LOGICAL_SESSION_ID,
        "xiaoyi_push_id": _PUSH_ID,
        "im_sender_user_id": _AGENT_ID,
    }
    if hold:
        metadata["xiaoyi_team_task_hold"] = True
    return Message(
        id="join-request",
        type="event",
        channel_id="xiaoyi",
        session_id=_LOGICAL_SESSION_ID,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"content": "已加入 session", "is_complete": True},
        event_type=EventType.CHAT_FINAL,
        metadata=metadata,
    )


def _team_message() -> Message:
    return Message(
        id="team-message-1",
        type="event",
        channel_id="xiaoyi",
        session_id=_LOGICAL_SESSION_ID,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={
            "event_type": "team.message",
            "event": {
                "type": "team.message.p2p",
                "from_member": "team_leader",
                "to_member": "player-1",
                "content": "#count-3 complete",
            },
        },
        event_type=EventType.TEAM_MESSAGE,
    )


def _routing_target(push_id: str = _PUSH_ID) -> RoutingTarget:
    return RoutingTarget(
        intent="mention",
        member_names=("player-1",),
        delivery=XiaoyiDeliveryTarget(
            agent_id=_AGENT_ID,
            push_id=push_id,
            xiaoyi_session_id=_PHYSICAL_SESSION_ID,
            conversation_id=_LOGICAL_SESSION_ID,
        ),
    )


def test_join_notice_hold_marker_is_xiaoyi_only() -> None:
    user_infos = {"id": "request-1", "meta_data": {"existing": "value"}}

    xiaoyi = _with_xiaoyi_team_task_hold(user_infos, "xiaoyi")
    feishu = _with_xiaoyi_team_task_hold(user_infos, "feishu")

    assert xiaoyi["meta_data"] == {"existing": "value", "xiaoyi_team_task_hold": True}
    assert user_infos["meta_data"] == {"existing": "value"}
    assert feishu is user_infos


@pytest.mark.asyncio
async def test_join_notice_keeps_active_route_open() -> None:
    channel = _channel()
    _active_route(channel)

    await channel.send(_join_notice())

    channel._send_text_response.assert_awaited_once()
    send_kwargs = channel._send_text_response.await_args.kwargs
    assert send_kwargs["last_chunk"] is True
    assert send_kwargs["is_final"] is False
    assert _AGENT_ID in channel._active_push_sessions
    assert (_PHYSICAL_SESSION_ID, _TASK_ID) in channel._team_task_holds


@pytest.mark.asyncio
async def test_held_join_routes_team_p2p_to_websocket() -> None:
    channel = _channel()
    _active_route(channel)
    await channel.send(_join_notice())

    await channel.send(_team_message(), routing_target=_routing_target())

    channel._send_ws_to_user.assert_awaited_once()
    channel._send_push_to_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_member_deferred_status_keeps_route_for_followup_team_output() -> None:
    channel = _channel()
    _active_route(channel)
    deferred = Message(
        id="deferred-1",
        type="event",
        channel_id="xiaoyi",
        session_id=_LOGICAL_SESSION_ID,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"event_type": "chat.processing_status_deferred", "is_complete": True},
        event_type=None,
        metadata={
            "xiaoyi_session_id": _PHYSICAL_SESSION_ID,
            "xiaoyi_task_id": _TASK_ID,
            "xiaoyi_conversation_id": _LOGICAL_SESSION_ID,
            "im_sender_user_id": _AGENT_ID,
            "member_name": "human-counter",
        },
    )

    await channel.send(deferred)

    send_kwargs = channel._send_text_response.await_args.kwargs
    assert send_kwargs["is_final"] is False
    assert _AGENT_ID in channel._active_push_sessions
    assert (_PHYSICAL_SESSION_ID, _TASK_ID) in channel._team_task_holds

    await channel.send(_team_message(), routing_target=_routing_target())

    channel._send_ws_to_user.assert_awaited_once()
    channel._send_push_to_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_held_team_final_stays_open_until_round_terminal() -> None:
    channel = _channel()
    _active_route(channel)
    await channel.send(_join_notice())
    final_msg = Message(
        id="team-final-1",
        type="event",
        channel_id="xiaoyi",
        session_id=_LOGICAL_SESSION_ID,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"content": "member result", "is_complete": True},
        event_type=EventType.CHAT_FINAL,
    )

    await XiaoyiChannel._send_ws_to_user(
        channel,
        _PHYSICAL_SESSION_ID,
        _TASK_ID,
        final_msg,
        "member result",
    )

    send_kwargs = channel._send_text_response.await_args.kwargs
    assert send_kwargs["last_chunk"] is True
    assert send_kwargs["is_final"] is False
    assert _AGENT_ID in channel._active_push_sessions
    assert (_PHYSICAL_SESSION_ID, _TASK_ID) in channel._team_task_holds


@pytest.mark.asyncio
async def test_held_team_error_text_stays_open_until_round_terminal() -> None:
    channel = _channel()
    _active_route(channel)
    await channel.send(_join_notice())
    channel._send_text_response.reset_mock()
    error = Message(
        id="team-error-content-1",
        type="event",
        channel_id="xiaoyi",
        session_id=_LOGICAL_SESSION_ID,
        params={},
        timestamp=time.time(),
        ok=False,
        payload={"error": "team failed", "is_complete": True},
        event_type=EventType.CHAT_ERROR,
    )

    await XiaoyiChannel._send_ws_to_user(
        channel,
        _PHYSICAL_SESSION_ID,
        _TASK_ID,
        error,
        "team failed",
    )

    send_kwargs = channel._send_text_response.await_args.kwargs
    assert send_kwargs["last_chunk"] is True
    assert send_kwargs["is_final"] is False
    assert _AGENT_ID in channel._active_push_sessions
    assert (_PHYSICAL_SESSION_ID, _TASK_ID) in channel._team_task_holds


@pytest.mark.asyncio
async def test_team_round_terminal_closes_held_join_task() -> None:
    channel = _channel()
    _active_route(channel)
    await channel.send(_join_notice())
    terminal = Message(
        id="team-terminal-1",
        type="event",
        channel_id="xiaoyi",
        session_id=_LOGICAL_SESSION_ID,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"is_processing": False, "is_complete": True},
        event_type=EventType.CHAT_PROCESSING_STATUS,
    )

    await channel.send(terminal, routing_target=_routing_target())

    channel._send_status_update_with_state.assert_awaited_once()
    assert channel._send_status_update_with_state.await_args.kwargs["is_final"] is True
    assert _AGENT_ID not in channel._active_push_sessions
    assert (_PHYSICAL_SESSION_ID, _TASK_ID) not in channel._team_task_holds


@pytest.mark.asyncio
async def test_terminal_status_without_hold_does_not_send_empty_final() -> None:
    channel = _channel()
    _active_route(channel)
    terminal = Message(
        id="team-terminal-no-hold",
        type="event",
        channel_id="xiaoyi",
        session_id=_LOGICAL_SESSION_ID,
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"is_processing": False, "is_complete": True},
        event_type=EventType.CHAT_PROCESSING_STATUS,
    )

    await channel.send(terminal, routing_target=_routing_target())

    channel._send_text_response.assert_not_awaited()
    channel._send_ws_to_user.assert_not_awaited()
    channel._send_status_update_with_state.assert_not_awaited()
    channel._send_push_to_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_normal_final_retains_existing_cleanup() -> None:
    channel = _channel()
    _active_route(channel)

    await channel.send(_join_notice(hold=False))

    send_kwargs = channel._send_text_response.await_args.kwargs
    assert send_kwargs["is_final"] is True
    assert _AGENT_ID not in channel._active_push_sessions
    assert channel._team_task_holds == set()


@pytest.mark.asyncio
async def test_exit_after_join_releases_held_task() -> None:
    channel = _channel()
    _active_route(channel)
    await channel.send(_join_notice())
    channel._send_text_response.reset_mock()

    await channel.send(_join_notice(hold=False))

    send_kwargs = channel._send_text_response.await_args.kwargs
    assert send_kwargs["is_final"] is True
    assert _AGENT_ID not in channel._active_push_sessions
    assert channel._team_task_holds == set()


@pytest.mark.asyncio
async def test_team_error_releases_held_task() -> None:
    channel = _channel()
    _active_route(channel)
    await channel.send(_join_notice())
    error = Message(
        id="team-error-1",
        type="event",
        channel_id="xiaoyi",
        session_id=_LOGICAL_SESSION_ID,
        params={},
        timestamp=time.time(),
        ok=False,
        payload={"error": "team failed", "is_complete": True},
        event_type=EventType.CHAT_ERROR,
    )

    await channel.send(error, routing_target=_routing_target())

    assert channel._send_status_update_with_state.await_args.kwargs["is_final"] is True
    assert _AGENT_ID not in channel._active_push_sessions
    assert channel._team_task_holds == set()


@pytest.mark.asyncio
async def test_offline_team_message_still_falls_back_to_push() -> None:
    channel = _channel()
    _active_route(channel, seen_at=time.time() - 120)

    await channel.send(_team_message(), routing_target=_routing_target())

    channel._send_ws_to_user.assert_not_awaited()
    channel._send_push_to_user.assert_awaited_once()


def _wire_event(kind: EventType, **payload: object) -> Message:
    msg = _join_notice(hold=False)
    msg.event_type = kind
    msg.payload = {"event_type": kind.value, **payload}
    return msg


def _frames(channel: XiaoyiChannel, url_key: str = "primary") -> list[dict]:
    frames = []
    for call in channel._ws_connections[url_key].send.await_args_list:
        wrapper = json.loads(call.args[0])
        assert wrapper["msgType"] == "agent_response"
        assert wrapper["sessionId"] == _PHYSICAL_SESSION_ID
        assert wrapper["taskId"] == _TASK_ID
        result = json.loads(wrapper["msgDetail"])["result"]
        assert result["taskId"] == _TASK_ID
        frames.append(result)
    return frames


@pytest.mark.asyncio
async def test_processing_wire_sequence() -> None:
    channel = _channel(capture_wire=True)
    _active_route(channel)
    channel._mark_session_active(_PHYSICAL_SESSION_ID, _TASK_ID)
    status = EventType.CHAT_PROCESSING_STATUS
    for complete in (False, True, True, True):
        await channel.send(_wire_event(status, is_processing=True, is_complete=complete))
    active_before_body = _AGENT_ID in channel._active_push_sessions
    for _ in range(27):
        await channel.send(_wire_event(EventType.CHAT_REASONING, content="thinking"))
    for chunk in ("连接", "正常"):
        await channel.send(_wire_event(EventType.CHAT_DELTA, content=chunk))
    await channel.send(_wire_event(EventType.CHAT_FINAL, content="连接正常"))
    await channel.send(_wire_event(status, is_processing=False, is_complete=True))
    frames = _frames(channel)
    assert [i for i, f in enumerate(frames) if f["final"]] == [34]
    assert active_before_body
    assert all(f["kind"] == "status-update" and f["status"]["state"] == "working" for f in frames[:4])
    assert [f["artifact"]["parts"][0]["reasoningText"] for f in frames[31:33]] == ["连接", "正常"]
    assert frames[33]["lastChunk"] is True
    assert frames[33]["artifact"]["parts"] == [{"kind": "text", "text": "连接正常"}]
    assert frames[34]["kind"] == "status-update"
    assert frames[34]["status"]["state"] == "completed"
    assert _AGENT_ID not in channel._active_push_sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("segments", [(), ("first", "second")])
async def test_idle_closes_only_after_resume(segments: tuple[str, ...]) -> None:
    channel = _channel(capture_wire=True)
    channel._mark_session_active(_PHYSICAL_SESSION_ID, _TASK_ID)
    status = EventType.CHAT_PROCESSING_STATUS
    await channel.send(_wire_event(status, is_processing=False, is_complete=True, awaiting_user_input=True))
    await channel.send(_wire_event(status, is_processing=True, is_complete=True))
    for segment in segments:
        await channel.send(_wire_event(EventType.CHAT_FINAL, content=segment, is_complete=False))
    await channel.send(_wire_event(status, is_processing=False, is_complete=True))
    frames = _frames(channel)
    assert [frame["final"] for frame in frames] == [False] * (len(segments) + 1) + [True]
    assert [frame["artifact"]["parts"][0]["text"] for frame in frames[1:-1]] == list(segments)
    assert frames[-1]["status"]["state"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_late_idle_after_cancel_or_error(cancel: bool) -> None:
    channel = _channel(capture_wire=True)
    channel._mark_session_active(_PHYSICAL_SESSION_ID, _TASK_ID)
    channel._remember_session_task(_TASK_ID, _PHYSICAL_SESSION_ID)
    if cancel:
        await channel._handle_tasks_cancel({"sessionId": _PHYSICAL_SESSION_ID, "taskId": _TASK_ID})
    else:
        await channel.send(_wire_event(EventType.CHAT_ERROR, error="test error"))
        frames = _frames(channel)
        assert frames[1]["kind"] == "artifact-update"
        assert frames[1]["final"] is True
    assert not channel._is_session_active(_PHYSICAL_SESSION_ID)
    count = channel._ws_connections["primary"].send.await_count
    await channel.send(_wire_event(EventType.CHAT_PROCESSING_STATUS, is_processing=False, is_complete=True))
    assert channel._ws_connections["primary"].send.await_count == count
    if cancel:
        send = channel._ws_connections["primary"].send
        send.assert_awaited_once()
        wrapper = json.loads(send.await_args.args[0])
        assert json.loads(wrapper["msgDetail"])["result"]["status"]["state"] == "canceled"
    else:
        frames = _frames(channel)
        assert frames[0]["status"]["state"] == "failed"
        assert [frame["final"] for frame in frames] == [False, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("forget_mapping", [False, True])
async def test_late_idle_cannot_close_reused_session(forget_mapping: bool) -> None:
    channel = _channel(capture_wire=True)
    sid = _PHYSICAL_SESSION_ID
    channel._mark_session_active(sid, "previous")
    channel._remember_session_task("previous", sid)
    channel._mark_session_completed(sid)
    if forget_mapping:
        channel._forget_session_tasks(sid)
    channel._mark_session_active(sid, _TASK_ID)
    channel._remember_session_task(_TASK_ID, sid)
    _active_route(channel)
    channel._accumulated_texts[sid] = "current"
    status = EventType.CHAT_PROCESSING_STATUS
    late = _wire_event(status, is_processing=False, is_complete=True)
    late.metadata["xiaoyi_task_id"] = "previous"
    await channel.send(late)
    channel._ws_connections["primary"].send.assert_not_awaited()
    assert channel._is_session_active(sid)
    assert channel._accumulated_texts[sid] == "current"
    assert _AGENT_ID in channel._active_push_sessions
    await channel.send(_wire_event(status, is_processing=False, is_complete=True))
    assert [frame["final"] for frame in _frames(channel)] == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [EventType.CHAT_FINAL, EventType.CHAT_ERROR, None])
async def test_superseded_terminal_preserves_current_task(kind: EventType | None) -> None:
    channel = _channel(capture_wire=True)
    sid = _PHYSICAL_SESSION_ID
    channel._mark_session_active(sid, _TASK_ID)
    channel._accumulated_texts[sid] = "current"
    _active_route(channel)
    send = channel._ws_connections["primary"].send
    if kind is None:
        await channel._handle_tasks_cancel({"sessionId": sid, "taskId": "previous"})
        send.assert_awaited_once()
        assert json.loads(send.await_args.args[0])["taskId"] == "previous"
    else:
        stale = _wire_event(kind, content="stale", is_complete=True)
        stale.metadata["xiaoyi_task_id"] = "previous"
        await channel.send(stale)
        send.assert_not_awaited()
    assert channel._session_active[sid] == _TASK_ID
    assert channel._accumulated_texts[sid] == "current"
    assert channel._active_push_sessions[_AGENT_ID][1] == _TASK_ID


@pytest.mark.asyncio
async def test_session_reused_while_sending_terminal_status() -> None:
    channel = _channel(capture_wire=True)
    sid = _PHYSICAL_SESSION_ID
    channel._mark_session_active(sid, _TASK_ID)

    async def start_next_task(*args, **kwargs) -> None:
        channel._mark_session_active(sid, "next")
        channel._accumulated_texts[sid] = "new body"

    channel._ws_connections["primary"].send.side_effect = start_next_task
    await channel.send(_wire_event(EventType.CHAT_PROCESSING_STATUS, is_processing=False, is_complete=True))
    assert [frame["final"] for frame in _frames(channel)] == [True]
    assert channel._session_active[sid] == "next"
    assert channel._accumulated_texts[sid] == "new body"


@pytest.mark.asyncio
async def test_tool_wire_events_do_not_end_task() -> None:
    channel = _channel(capture_wire=True)
    channel._mark_session_active(_PHYSICAL_SESSION_ID, _TASK_ID)
    channel._remember_session_task(_TASK_ID, _PHYSICAL_SESSION_ID)
    for kind in (EventType.CHAT_TOOL_CALL, EventType.CHAT_TOOL_RESULT):
        await channel.send(_wire_event(kind, is_complete=True))
    await channel.send(_wire_event(EventType.CHAT_FINAL, content="done", is_complete=True))
    await channel.send(_wire_event(EventType.CHAT_PROCESSING_STATUS, is_processing=False, is_complete=True))
    assert [(f["kind"], f["final"]) for f in _frames(channel)] == [
        ("status-update", False), ("status-update", False), ("artifact-update", True),
    ]


@pytest.mark.asyncio
async def test_session_only_cancel_uses_current_task() -> None:
    channel = _channel(capture_wire=True)
    sid = _PHYSICAL_SESSION_ID
    channel._mark_session_active(sid, _TASK_ID)
    channel._accumulated_texts[sid] = "partial"
    await channel._handle_tasks_cancel({"sessionId": sid, "id": "cancel-request"})
    assert not channel._is_session_active(sid)
    assert sid not in channel._accumulated_texts
    send = channel._ws_connections["primary"].send
    send.assert_awaited_once()
    assert json.loads(send.await_args.args[0])["taskId"] == _TASK_ID


@pytest.mark.asyncio
async def test_missing_task_id_uses_session_for_inbound_and_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    channel = _channel()
    monkeypatch.setattr("agent_gateway.config.channel.access.update_xiaoyi_runtime_in_config", AsyncMock())
    dispatch = AsyncMock()
    monkeypatch.setattr(f"{XiaoyiChannel.__module__}.dispatch_inbound_message", dispatch)
    sid = _PHYSICAL_SESSION_ID
    await channel._handle_message_stream({
        "sessionId": sid,
        "agentId": _AGENT_ID,
        "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}},
    })
    try:
        terminal = _wire_event(EventType.CHAT_PROCESSING_STATUS, is_processing=False, is_complete=True)
        terminal.metadata = dispatch.await_args.args[0].metadata
        await channel.send(terminal)
        channel._send_status_update_with_state.assert_awaited_once()
        assert channel._send_status_update_with_state.await_args.args[:2] == (sid, sid)
        assert not channel._is_session_active(sid)
    finally:
        channel._clear_session_timeout(sid)
        channel._clear_task_timeout(sid)


@pytest.mark.asyncio
async def test_team_stale_status_cannot_close_current_join() -> None:
    channel = _channel(capture_wire=True)
    _active_route(channel)
    await channel.send(_join_notice())
    target = _routing_target()
    for working in (True, False):
        stale = _wire_event(EventType.CHAT_PROCESSING_STATUS, is_processing=working, is_complete=True)
        stale.metadata["xiaoyi_task_id"] = "previous"
        await channel.send(stale, routing_target=target)
    assert [frame["final"] for frame in _frames(channel)] == [False]
    assert (_PHYSICAL_SESSION_ID, _TASK_ID) in channel._team_task_holds
    assert _AGENT_ID in channel._active_push_sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [EventType.CHAT_FINAL, EventType.CHAT_ERROR, EventType.CHAT_PROCESSING_STATUS])
async def test_unheld_team_terminal_releases_route_without_extra_frame(kind: EventType) -> None:
    channel = _channel(capture_wire=True)
    sid = _PHYSICAL_SESSION_ID
    _active_route(channel)
    channel._mark_session_active(sid, _TASK_ID)
    channel._accumulated_texts[sid] = "partial"
    channel._mark_session_waiting_for_push(sid, _TASK_ID)
    channel._stop_session_heartbeat = AsyncMock()
    target = _routing_target()
    await channel.send(_wire_event(kind, is_complete=True, is_processing=False, content="done"), routing_target=target)
    channel._stop_session_heartbeat.assert_awaited_once_with(sid)
    assert not channel._is_session_active(sid)
    assert sid not in channel._accumulated_texts
    assert not channel._is_session_waiting_for_push(sid, _TASK_ID)
    assert _AGENT_ID not in channel._active_push_sessions
    await channel.send(_wire_event(EventType.CHAT_PROCESSING_STATUS, is_processing=True), routing_target=target)
    expected = [] if kind == EventType.CHAT_PROCESSING_STATUS else [True]
    assert [frame["final"] for frame in _frames(channel)] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [
    EventType.CHAT_FINAL, EventType.CHAT_ERROR, EventType.CHAT_TOOL_CALL, EventType.CHAT_TOOL_RESULT,
    EventType.CHAT_FILE, EventType.TEAM_MESSAGE,
])
async def test_team_stale_event_cannot_target_new_route(kind: EventType) -> None:
    channel = _channel()
    channel._send_file_response = AsyncMock()
    _active_route(channel)
    stale = _wire_event(kind, content="old", files=[{"name": "old"}], is_complete=True)
    stale.metadata["xiaoyi_task_id"] = "previous"
    await channel.send(stale, routing_target=_routing_target())
    channel._send_ws_to_user.assert_not_awaited()
    channel._send_file_response.assert_not_awaited()
    channel._send_status_update_with_state.assert_not_awaited()
    channel._send_push_to_user.assert_not_awaited()
    assert _AGENT_ID in channel._active_push_sessions


@pytest.mark.asyncio
async def test_team_broadcast_from_other_sender_keeps_recipient_route() -> None:
    channel = _channel(capture_wire=True)
    _active_route(channel)
    msg = _wire_event(EventType.TEAM_MESSAGE, content="broadcast", is_complete=True)
    msg.metadata.update(im_sender_user_id="other", xiaoyi_task_id="other-task")
    await channel.send(msg, routing_target=_routing_target())
    assert [frame["final"] for frame in _frames(channel)] == [False]
    assert _AGENT_ID in channel._active_push_sessions


@pytest.mark.asyncio
async def test_team_wire_only_round_terminal_closes_join() -> None:
    channel = _channel(capture_wire=True)
    _active_route(channel)
    await channel.send(_join_notice())
    target = _routing_target()
    status = EventType.CHAT_PROCESSING_STATUS
    await channel.send(_wire_event(status, is_processing=True, is_complete=True), routing_target=target)
    await channel.send(_wire_event(status, is_processing=False, is_complete=False), routing_target=target)
    for member in ("one", "two"):
        await channel.send(_wire_event(EventType.CHAT_FINAL, content=member, is_complete=True), routing_target=target)
    terminal = _wire_event(status, is_processing=False, is_complete=True)
    await channel.send(terminal, routing_target=target)
    await channel.send(terminal, routing_target=target)
    frames = _frames(channel)
    assert [i for i, f in enumerate(frames) if f["final"]] == [4]
    assert frames[1]["kind"] == "status-update"
    assert [f["artifact"]["parts"][0]["text"].strip() for f in frames[2:4]] == ["one", "two"]
    assert frames[4]["status"]["state"] == "completed"
    assert not channel._team_task_holds


@pytest.mark.asyncio
async def test_keepalive_cannot_restore_completed_team_route() -> None:
    channel = _channel()
    channel._ws_connections["secondary"] = object()
    _active_route(channel)
    channel._running = True
    channel._team_ws_keepalive_interval = 0

    async def complete_during_send(*args, **kwargs) -> bool:
        channel._running = False
        await channel._release_team_task(_AGENT_ID, _PHYSICAL_SESSION_ID, _TASK_ID)
        return True

    channel._send_status_update_with_state.side_effect = complete_during_send
    await channel._ws_keepalive_loop()
    channel._send_status_update_with_state.assert_awaited_once()
    assert _AGENT_ID not in channel._active_push_sessions


@pytest.mark.parametrize("primary_ok", [False, True])
@pytest.mark.parametrize("secondary_ok", [False, True])
async def test_keepalive_write_result_controls_team_delivery(monkeypatch, primary_ok: bool, secondary_ok: bool) -> None:
    channel = _channel(capture_wire=True)
    channel.config.message_merge_window_ms = 1
    channel._ws_connections["secondary"] = AsyncMock()
    _active_route(channel, seen_at=100.0)
    clock = Mock(wraps=time)
    clock.time.return_value = 150.0
    monkeypatch.setattr(xiaoyi_connect, "time", clock)
    push = AsyncMock(return_value=True)
    monkeypatch.setattr(XiaoYiPushService, "send_push", push)
    channel._running = True
    channel._team_ws_keepalive_interval = 0

    def write(ok: bool) -> None:
        channel._running = False
        if not ok:
            raise OSError("socket unavailable")

    primary = channel._ws_connections["primary"].send
    secondary = channel._ws_connections["secondary"].send
    primary.side_effect = lambda data: write(primary_ok)
    secondary.side_effect = lambda data: write(secondary_ok)
    async with asyncio.timeout(2):
        await channel._ws_keepalive_loop()
        primary.assert_awaited_once()
        secondary.assert_awaited_once()
        (frame,) = _frames(channel)
        assert frame["kind"] == "status-update" and frame["status"]["state"] == "working"
        assert frame["final"] is False

        clock.time.return_value = 161.0
        await channel.send(_team_message(), routing_target=_routing_target())
        if worker := channel._push_flush_tasks.get(_AGENT_ID):
            await worker
    if primary_ok or secondary_ok:
        push.assert_not_awaited()
        assert channel._active_push_sessions[_AGENT_ID][-1] == 150.0
        assert primary.await_count == secondary.await_count == 2
        live_key = "primary" if primary_ok else "secondary"
        assert "#count-3 complete" in _frames(channel, live_key)[1]["artifact"]["parts"][0]["text"]
    else:
        push.assert_awaited_once()
        assert "#count-3 complete" in push.await_args.args[-1]
        assert channel._active_push_sessions[_AGENT_ID][-1] == 100.0
        assert primary.await_count == secondary.await_count == 1


async def test_successful_keepalive_does_not_refresh_replacement_route() -> None:
    channel = _channel(capture_wire=True)
    channel._ws_connections["secondary"] = AsyncMock()
    _active_route(channel)
    channel._running = True
    channel._team_ws_keepalive_interval = 0
    replacement = ("new-session", "new-task", "new-push", 123.0)

    async def replace(data: str) -> None:
        channel._running = False
        channel._active_push_sessions[_AGENT_ID] = replacement

    channel._ws_connections["primary"].send.side_effect = replace
    async with asyncio.timeout(2):
        await channel._ws_keepalive_loop()
    assert channel._active_push_sessions[_AGENT_ID] is replacement
    channel._ws_connections["secondary"].send.assert_not_awaited()


@pytest.mark.parametrize("first_fails", [False, True])
async def test_push_during_webhook_is_sent_in_next_window(monkeypatch, first_fails):
    config = XiaoyiChannelConfig(agent_id=_AGENT_ID, api_id="api-1")
    config.message_merge_window_ms = 1
    channel = XiaoyiChannel(config, RobotMessageRouter())
    started = asyncio.Event()
    release = asyncio.Event()
    sent = []

    async def send_push(service, summary, content):
        sent.append((service.config.push_id, content))
        if len(sent) == 1:
            started.set()
            await release.wait()
            if first_fails:
                raise RuntimeError("first webhook failed")
        return True

    monkeypatch.setattr(XiaoYiPushService, "send_push", send_push)
    async with asyncio.timeout(3):
        await channel.send(_team_message(), routing_target=_routing_target())
        await started.wait()
        worker = channel._push_flush_tasks[_AGENT_ID]
        for text in ("second", "third"):
            msg = _join_notice(hold=False)
            msg.payload["content"] = text
            await channel.send(msg, routing_target=_routing_target(push_id=text))
        release.set()
        await worker

    assert sent[0][0] == _PUSH_ID
    assert "#count-3 complete" in sent[0][1]
    assert sent[1:] == [("third", "second\n\nthird")]
    assert not channel._push_merge_buffers
    assert not channel._push_flush_tasks


async def test_stopped_push_worker_cannot_unregister_replacement(monkeypatch):
    config = XiaoyiChannelConfig(agent_id=_AGENT_ID, api_id="api-1")
    config.message_merge_window_ms = 1
    channel = XiaoyiChannel(config, RobotMessageRouter())
    started = asyncio.Event()

    async def blocked_webhook(*args):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(XiaoYiPushService, "send_push", blocked_webhook)
    async with asyncio.timeout(3):
        await channel.send(_team_message(), routing_target=_routing_target())
        await started.wait()
        previous = channel._push_flush_tasks[_AGENT_ID]
        await channel.stop()
        await channel.send(_team_message(), routing_target=_routing_target())
        replacement = channel._push_flush_tasks[_AGENT_ID]
        try:
            await previous
            assert channel._push_flush_tasks.get(_AGENT_ID) is replacement
        finally:
            replacement.cancel()
            await asyncio.gather(replacement, return_exceptions=True)
            await channel.stop()
