# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session-live serialization keeps the chat request id on processing status."""

from e2a.message import EventType, Message

from agent_gateway.channel_manager.web.web_connect import WebChannel


def _status_message(request_id: str, payload: dict) -> Message:
    return Message(
        id=request_id,
        type="event",
        channel_id="web",
        session_id="session-1",
        params={},
        timestamp=1.0,
        ok=True,
        payload=payload,
        event_type=EventType.CHAT_PROCESSING_STATUS,
    )


def test_serialize_frame_backfills_processing_status_request_id():
    msg = _status_message(
        "req-chat",
        {
            "event_type": "chat.processing_status",
            "session_id": "session-1",
            "is_processing": True,
            "runtime_state_revision": 1,
        },
    )

    frame = WebChannel._serialize_frame(object.__new__(WebChannel), msg)

    assert frame["event"] == "chat.processing_status"
    assert frame["payload"]["request_id"] == "req-chat"
    assert frame["payload"]["runtime_state_revision"] == 1


def test_serialize_frame_keeps_processing_status_request_id():
    msg = _status_message(
        "req-live",
        {
            "event_type": "chat.processing_status",
            "session_id": "session-1",
            "request_id": "req-chat",
            "is_processing": False,
        },
    )

    frame = WebChannel._serialize_frame(object.__new__(WebChannel), msg)

    assert frame["payload"]["request_id"] == "req-chat"


def test_serialize_frame_does_not_backfill_chat_final_request_id():
    msg = Message(
        id="req-cron",
        type="event",
        channel_id="web",
        session_id="session-1",
        params={},
        timestamp=1.0,
        ok=True,
        payload={"event_type": "chat.final", "content": "done"},
        event_type=EventType.CHAT_FINAL,
    )

    frame = WebChannel._serialize_frame(object.__new__(WebChannel), msg)

    assert "request_id" not in frame["payload"]
