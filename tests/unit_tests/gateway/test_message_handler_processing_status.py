# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""_send_processing_status must carry inbound metadata (ws_id) for request-scoped routing."""

from __future__ import annotations

import asyncio

import pytest
from e2a.message import EventType, Message

from agent_gateway.channel_manager.im_platforms.message_dedup import MessageDeduplicator
from agent_gateway.common.revision_watermark import RevisionWatermark
from agent_gateway.message_handler.message_handler import MessageHandler


def _bare_handler() -> MessageHandler:
    handler = object.__new__(MessageHandler)
    handler._stream_modes = {}
    handler._stream_emits_processing_status = {}
    handler._active_chat_tasks = {}
    handler.published = []

    async def _publish(msg) -> None:
        handler.published.append(msg)

    async def _broadcast() -> None:
        return None

    handler.publish_robot_messages = _publish  # type: ignore[method-assign]
    handler._broadcast_task_global_running = _broadcast  # type: ignore[method-assign]
    return handler


def _publishing_handler() -> MessageHandler:
    """Handler wired to a real robot_messages queue plus the real dedup state."""
    handler = object.__new__(MessageHandler)
    handler._outbound_pipeline = None
    handler._robot_messages = asyncio.Queue()
    handler._status_frame_watermark = RevisionWatermark()
    handler._status_terminal_requests = MessageDeduplicator()
    handler._stream_tasks = {}
    handler._push_terminal_streams = set()
    return handler


def _status_frame(
    *,
    event_type: str = "chat.processing_status",
    request_id: str = "req-1",
    session_id: str = "sess-1",
    channel_id: str = "feishu",
    app_id: str | None = "app-1",
    revision: object | None = None,
    metadata: dict | None = None,
    **payload_extra: object,
) -> Message:
    payload = {
        "event_type": event_type,
        "request_id": request_id,
        "session_id": session_id,
        **payload_extra,
    }
    if revision is not None:
        payload["runtime_state_revision"] = revision
    return Message(
        id=request_id,
        type="event",
        channel_id=channel_id,
        session_id=session_id,
        app_id=app_id,
        params={},
        timestamp=0.0,
        ok=True,
        payload=payload,
        metadata=metadata,
    )


async def _publish_all(handler: MessageHandler, frames: list[Message]) -> int:
    for frame in frames:
        await handler.publish_robot_messages(frame)
    return handler._robot_messages.qsize()


@pytest.mark.asyncio
async def test_send_processing_status_forwards_ws_id_and_merges_mode() -> None:
    handler = _bare_handler()
    handler._stream_modes["rid-1"] = "agent.work.normal"

    await handler._send_processing_status(
        "rid-1",
        "sess-1",
        "web",
        is_processing=False,
        app_id="default",
        metadata={"ws_id": "http-outbound-old", "user_id": "u1"},
    )

    assert len(handler.published) == 1
    msg = handler.published[0]
    assert msg.event_type == EventType.CHAT_PROCESSING_STATUS
    assert msg.payload["is_processing"] is False
    assert msg.payload["request_id"] == "rid-1"
    assert msg.metadata["ws_id"] == "http-outbound-old"
    assert msg.metadata["user_id"] == "u1"
    assert msg.metadata["mode"] == "agent.work.normal"


@pytest.mark.asyncio
async def test_send_processing_status_without_metadata_keeps_mode_only() -> None:
    handler = _bare_handler()
    handler._stream_modes["rid-2"] = "agent.plan"

    await handler._send_processing_status(
        "rid-2",
        "sess-2",
        "web",
        is_processing=True,
    )

    msg = handler.published[0]
    assert msg.metadata == {"mode": "agent.plan"}
    assert msg.payload["request_id"] == "rid-2"
    assert msg.payload["is_processing"] is True


@pytest.mark.asyncio
async def test_non_status_frames_pass_without_touching_the_watermark() -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(event_type=event, revision=3)
        for event in ("chat.delta", "chat.final", "tool_result", "cron.status")
    ]

    assert await _publish_all(handler, frames) == len(frames)
    assert len(handler._status_frame_watermark) == 0


@pytest.mark.asyncio
async def test_same_revision_is_published_once() -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(revision=7, is_processing=False, is_complete=True),
        _status_frame(revision=7, is_processing=False, is_complete=True),
    ]

    assert await _publish_all(handler, frames) == 1


@pytest.mark.asyncio
async def test_only_newer_revisions_are_published() -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(revision=5, is_processing=True),
        _status_frame(revision=4, is_processing=True),
        _status_frame(revision=6, is_processing=True),
    ]

    assert await _publish_all(handler, frames) == 2
    assert handler._status_frame_watermark.peek(
        ("status", "chat.processing_status", "sess-1", "app-1")
    ) == 6


@pytest.mark.asyncio
async def test_frames_without_revision_are_never_dropped_by_the_watermark() -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(is_processing=True, team_id="team-a"),
        _status_frame(is_processing=True, team_id="team-a"),
        _status_frame(is_processing=True, team_id="team-a"),
    ]

    assert await _publish_all(handler, frames) == 3
    assert len(handler._status_frame_watermark) == 0


@pytest.mark.asyncio
async def test_bare_false_is_not_deduplicated_but_authoritative_terminal_is() -> None:
    handler = _publishing_handler()
    frames = [
        # 单个执行结束：team 并行成员各自都会发一条，必须全部放行。
        _status_frame(is_processing=False, is_complete=False),
        _status_frame(is_processing=False, is_complete=False),
        # 权威终态：同一 (session, request) 只放行一次。
        _status_frame(is_processing=False, is_complete=True),
        _status_frame(is_processing=False, is_complete=True),
    ]

    assert await _publish_all(handler, frames) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["web", "feishu", "wecom", "wechat", "xiaoyi"])
async def test_persistent_request_resumes_across_follow_up(channel_id: str) -> None:
    handler = _publishing_handler()
    sequence = [
        ("A", 8, False), ("B", 9, True), ("A", 12, True),
        ("B", 13, True), ("A", 15, False), ("A", 16, False),
    ]
    for rid, revision, busy in sequence:
        frame = _status_frame(
            channel_id=channel_id, metadata={"fan_out_targets": [{"intent": "godview"}]}, request_id=rid, revision=revision,
            is_processing=busy, is_complete=True,
        )
        if rid == "B":
            handler.publish_robot_messages_nowait(frame)
        else:
            await handler.publish_robot_messages(frame)
    queue = handler._robot_messages
    assert [queue.get_nowait().payload["runtime_state_revision"] for _ in range(queue.qsize())] == [8, 9, 12, 13, 15]


@pytest.mark.asyncio
@pytest.mark.parametrize(("channel_id", "app_id"), [("web", None), ("feishu", "app-1")])
async def test_same_request_publishes_one_terminal_per_busy_round(channel_id: str, app_id: str | None) -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(
            channel_id=channel_id, app_id=app_id, revision=revision,
            metadata={"fan_out_targets": [{"intent": "godview"}]},
            is_processing=busy, is_complete=not busy,
        )
        for revision, busy in enumerate((True, False, False, True, False, False), start=1)
    ]

    count = await _publish_all(handler, frames)
    assert [handler._robot_messages.get_nowait().payload["runtime_state_revision"] for _ in range(count)] == [
        1, 2, 4, 5,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("channel_id", "app_id"), [("web", None), ("feishu", "app-1")])
@pytest.mark.parametrize(
    ("revision", "extra", "published"),
    [
        pytest.param(1, {}, False, id="stale"),
        pytest.param(2, {}, False, id="equal-revision-replay"),
        pytest.param(3, {"runtime_event": {"replayed": True}}, True, id="runtime-replay"),
        pytest.param(3, {"live_replay": True}, True, id="live-replay"),
        pytest.param(None, {}, True, id="unversioned"),
        pytest.param(3, {"request_id": "req-2"}, True, id="other-request"),
        pytest.param(3, {"event_type": "runtime.snapshot"}, True, id="snapshot"),
        pytest.param(3, {"request_id": None}, True, id="missing-explicit-request"),
    ],
)
async def test_unrelated_busy_does_not_reopen_terminal(
    channel_id: str, app_id: str | None, revision: int | None, extra: dict, published: bool,
) -> None:
    handler = _publishing_handler()
    target = {"channel_id": channel_id, "app_id": app_id, "metadata": {"fan_out_targets": [{"intent": "godview"}]}}
    first = _status_frame(**target, revision=2, is_processing=False, is_complete=True)
    busy = _status_frame(**target, revision=revision, is_processing=True)
    # Keep msg.id unchanged so it cannot stand in for an explicit payload request_id.
    busy.payload.update(extra)
    if busy.payload["request_id"] is None:
        del busy.payload["request_id"]
    duplicate = _status_frame(**target, revision=4, is_processing=False, is_complete=True)

    count = await _publish_all(handler, [first, busy, duplicate])
    expected = [first, busy] if published else [first]
    assert [handler._robot_messages.get_nowait() for _ in range(count)] == expected


@pytest.mark.asyncio
async def test_busy_reopens_only_its_own_feishu_app_terminal() -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(app_id="app-1", revision=1, is_processing=False, is_complete=True),
        _status_frame(app_id="app-2", revision=1, is_processing=False, is_complete=True),
        _status_frame(app_id="app-1", revision=2, is_processing=True),
        _status_frame(app_id="app-2", revision=3, is_processing=False, is_complete=True),
        _status_frame(app_id="app-1", revision=3, is_processing=False, is_complete=True),
    ]

    count = await _publish_all(handler, frames)
    assert [handler._robot_messages.get_nowait() for _ in range(count)] == [*frames[:3], frames[4]]


@pytest.mark.asyncio
async def test_terminal_dedup_is_scoped_by_session_and_request() -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(request_id="req-1", session_id="sess-1", is_processing=False, is_complete=True),
        _status_frame(request_id="req-1", session_id="sess-2", is_processing=False, is_complete=True),
        _status_frame(request_id="req-2", session_id="sess-1", is_processing=False, is_complete=True),
    ]

    assert await _publish_all(handler, frames) == 3


@pytest.mark.asyncio
async def test_terminal_dedup_is_scoped_by_delivery_target() -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(app_id="app-1", is_processing=False, is_complete=True),
        _status_frame(app_id="app-2", is_processing=False, is_complete=True),
        _status_frame(app_id="app-1", is_processing=False, is_complete=True),
    ]

    # 同一终态要投给两个 app；第三次是同一 app 的重复。
    assert await _publish_all(handler, frames) == 2


@pytest.mark.asyncio
async def test_terminal_dedup_is_scoped_by_session_live_delivery_scope() -> None:
    """同一终态同时投给会话主链路与 session_live 旁路，两者都要放行。"""
    handler = _publishing_handler()
    frames = [
        _status_frame(revision=7, is_processing=False, is_complete=True),
        _status_frame(
            revision=7, is_processing=False, is_complete=True,
            metadata={"delivery_scope": "session_live"},
        ),
        _status_frame(
            revision=7, is_processing=False, is_complete=True,
            metadata={"delivery_scope": "session_live"},
        ),
    ]

    assert await _publish_all(handler, frames) == 2


@pytest.mark.asyncio
async def test_frames_without_request_id_skip_terminal_dedup() -> None:
    """cron 的 team idle 补帧没有 request_id；不能拿 msg.id 兜底去重。"""
    handler = _publishing_handler()
    idle = Message(
        id="cron-status-run-1",
        type="event",
        channel_id="web",
        session_id="sess-1",
        params={},
        timestamp=0.0,
        ok=True,
        payload={
            "event_type": "chat.processing_status",
            "session_id": "sess-1",
            "is_processing": False,
            "is_complete": True,
            "cron": {"job_id": "job-1", "run_id": "run-1"},
        },
        metadata={"source": "cron"},
    )

    for _ in range(2):
        await handler.publish_robot_messages(idle)

    assert handler._robot_messages.qsize() == 2


@pytest.mark.asyncio
async def test_runtime_snapshot_shares_the_revision_space_but_not_the_key() -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(event_type="runtime.snapshot", revision=4, is_processing=True),
        _status_frame(event_type="runtime.snapshot", revision=4, is_processing=True),
        _status_frame(revision=9, is_processing=True),
    ]

    # 快照重复被挡；不同事件类型的 revision 空间互不遮挡。
    assert await _publish_all(handler, frames) == 2


@pytest.mark.asyncio
async def test_nowait_publish_uses_the_same_admission_rule() -> None:
    handler = _publishing_handler()
    handler.publish_robot_messages_nowait(
        _status_frame(revision=2, is_processing=False, is_complete=True)
    )
    handler.publish_robot_messages_nowait(
        _status_frame(revision=2, is_processing=False, is_complete=True)
    )

    assert handler._robot_messages.qsize() == 1


def test_note_push_terminal_ignores_frames_outside_tracked_streams() -> None:
    handler = _publishing_handler()
    # Supervisor 恢复帧的 request_id 是 execution_id，不是流 rid。
    handler._note_push_processing_terminal(
        "execution-1", {"event_type": "chat.processing_status", "is_processing": False},
    )

    assert handler._push_terminal_streams == set()


def test_note_push_terminal_requires_authoritative_terminal() -> None:
    handler = _publishing_handler()
    # 只关心 membership，占位对象即可，不必真的起 Task。
    handler._stream_tasks["req-1"] = object()
    handler._note_push_processing_terminal(
        "req-1", {"event_type": "chat.processing_status", "is_processing": True},
    )
    handler._note_push_processing_terminal(
        "req-1", {"event_type": "chat.delta"},
    )
    assert handler._push_terminal_streams == set()

    # 裸 false（is_complete 不为 True）不是权威终态，不能登记为本流终态。
    handler._note_push_processing_terminal(
        "req-1",
        {"event_type": "chat.processing_status", "is_processing": False, "is_complete": False},
    )
    handler._note_push_processing_terminal(
        "req-1", {"event_type": "chat.processing_status", "is_processing": False},
    )
    # 暂停帧（awaiting_user_input）同样不算本轮完成。
    handler._note_push_processing_terminal(
        "req-1",
        {
            "event_type": "chat.processing_status",
            "is_processing": False,
            "is_complete": True,
            "awaiting_user_input": True,
        },
    )
    assert handler._push_terminal_streams == set()

    handler._note_push_processing_terminal(
        "req-1",
        {"event_type": "chat.processing_status", "is_processing": False, "is_complete": True},
    )
    assert handler._push_terminal_streams == {"req-1"}


@pytest.mark.asyncio
async def test_request_becoming_busy_again_revives_terminal_admission() -> None:
    """同一 request 跨轮复用：重新变忙撤销终态登记，新一轮终态照常放行。"""
    handler = _publishing_handler()
    frames = [
        _status_frame(is_processing=False, is_complete=True),
        _status_frame(is_processing=True),
        _status_frame(is_processing=False, is_complete=True),
    ]

    assert await _publish_all(handler, frames) == 3


@pytest.mark.asyncio
async def test_busy_forget_is_scoped_by_delivery_target() -> None:
    handler = _publishing_handler()
    frames = [
        _status_frame(app_id="app-1", is_processing=False, is_complete=True),
        _status_frame(app_id="app-2", is_processing=True),
        # app-2 的 true 帧不能撤销 app-1 的终态登记。
        _status_frame(app_id="app-1", is_processing=False, is_complete=True),
    ]

    assert await _publish_all(handler, frames) == 2


@pytest.mark.asyncio
async def test_web_only_frames_bypass_status_dedup() -> None:
    """Web 端自带 revision 单调门，Front 恢复回放只对 web 触发，网关不吞重放帧。"""
    handler = _publishing_handler()
    frames = [
        _status_frame(channel_id="web", app_id="", revision=7, is_processing=False, is_complete=True),
        _status_frame(channel_id="web", app_id="", revision=7, is_processing=False, is_complete=True),
        # 带 fan_out_targets 的团队广播同时投给 IM 渠道，仍走网关去重。
        _status_frame(
            channel_id="web", app_id="", revision=7, is_processing=False, is_complete=True,
            metadata={"fan_out_targets": [{"intent": "godview"}]},
        ),
        _status_frame(
            channel_id="web", app_id="", revision=7, is_processing=False, is_complete=True,
            metadata={"fan_out_targets": [{"intent": "godview"}]},
        ),
    ]

    assert await _publish_all(handler, frames) == 3
    assert len(handler._status_frame_watermark) == 1
