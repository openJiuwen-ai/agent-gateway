import pytest
from e2a.message import EventType, Message

from agent_gateway.channel_manager.im_platforms.message_dedup import MessageDeduplicator
from agent_gateway.channel_manager.im_platforms.outgoing_text import (
    extract_im_outgoing_text,
)


def test_deduplicator_reports_first_seen_and_duplicate_ids() -> None:
    deduplicator = MessageDeduplicator()

    assert deduplicator.is_duplicate("message-1") is False
    assert deduplicator.is_duplicate("message-1") is True


def test_duplicate_lookup_does_not_refresh_fifo_position() -> None:
    deduplicator = MessageDeduplicator(capacity=2)

    assert deduplicator.is_duplicate("first") is False
    assert deduplicator.is_duplicate("second") is False
    assert deduplicator.is_duplicate("first") is True
    assert deduplicator.is_duplicate("third") is False

    assert deduplicator.is_duplicate("second") is True
    assert deduplicator.is_duplicate("first") is False


def test_deduplicator_rejects_non_positive_capacity() -> None:
    with pytest.raises(ValueError, match="capacity"):
        MessageDeduplicator(capacity=0)


def test_extract_im_outgoing_text_covers_health_content_error_and_strip_flag() -> None:
    relay = Message(
        id="m1",
        type="event",
        channel_id="slack",
        session_id="s1",
        params={},
        timestamp=0.0,
        ok=True,
        payload={"health_check": " ok "},
        event_type=EventType.HEALTH_CHECK_RELAY,
    )
    assert extract_im_outgoing_text(relay) == "ok"
    assert extract_im_outgoing_text(relay, strip=False) == " ok "

    nested = Message(
        id="m2",
        type="event",
        channel_id="discord",
        session_id="s1",
        params={},
        timestamp=0.0,
        ok=True,
        payload={"content": {"output": "  hello  "}},
    )
    assert extract_im_outgoing_text(nested) == "hello"
    assert extract_im_outgoing_text(nested, strip=False) == "  hello  "

    err_msg = Message(
        id="m3",
        type="event",
        channel_id="slack",
        session_id="s1",
        params={},
        timestamp=0.0,
        ok=False,
        payload={"error": " rate limited "},
    )
    assert extract_im_outgoing_text(err_msg) == ""
    assert extract_im_outgoing_text(err_msg, include_payload_error=True) == (
        "rate limited"
    )
