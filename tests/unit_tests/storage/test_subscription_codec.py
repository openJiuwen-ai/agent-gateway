# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compatibility checks for independently written subscription records."""

import json

import pytest

from agent_gateway.routing.keys import SlackDeliveryTarget, TelegramDeliveryTarget
from agent_gateway.storage.state import subscription_from_bytes, subscription_to_bytes


def stored_record(target_type, fields):
    return {
        "sub_id": "sub-2",
        "member_name": "观察员",
        "joined_at": 42.25,
        "routing_key": {
            "user_id": "reader",
            "channel_id": fields["channel_id"],
            "app_id": "workspace",
            "agent_ref": {"mode": "team", "id": "support"},
            "session_id": "会话",
        },
        "delivery": {"_type": target_type, "fields": fields},
    }


@pytest.mark.parametrize(
    ("target_type", "fields", "expected"),
    [
        (
            "SlackDeliveryTarget",
            {"channel_id": "slack", "target_channel_id": "room", "thread_ts": "12.3400"},
            SlackDeliveryTarget(target_channel_id="room", thread_ts="12.3400"),
        ),
        (
            "TelegramDeliveryTarget",
            {"channel_id": "telegram", "chat_id": -321},
            TelegramDeliveryTarget(chat_id=-321),
        ),
    ],
)
def test_stored_subscription_preserves_channel_address_and_identity(target_type, fields, expected):
    record = stored_record(target_type, fields)
    raw = json.dumps(record, ensure_ascii=False).encode()
    subscription = subscription_from_bytes(raw)

    assert subscription.delivery == expected
    assert subscription.matches_identity(fields["channel_id"], "workspace", "reader")
    assert subscription.member_name == "观察员"
    assert subscription.joined_at == 42.25

    emitted = json.loads(subscription_to_bytes(subscription))
    assert emitted["routing_key"] == record["routing_key"]
    assert emitted["sub_id"] == record["sub_id"]
    assert emitted["delivery"]["_type"] == target_type
    for name, value in fields.items():
        assert emitted["delivery"]["fields"][name] == value


def test_new_optional_field_does_not_prevent_reading_known_delivery_type():
    record = stored_record("SlackDeliveryTarget", {"channel_id": "slack", "thread_ts": "12.34"})
    record["delivery"]["fields"]["future_setting"] = {"mode": "new"}
    del record["joined_at"]

    subscription = subscription_from_bytes(json.dumps(record).encode())

    assert subscription.delivery == SlackDeliveryTarget(thread_ts="12.34")
    assert subscription.joined_at == 0


def test_unknown_delivery_type_is_rejected_instead_of_using_another_channel():
    record = stored_record("FutureDeliveryTarget", {"channel_id": "slack"})

    with pytest.raises(ValueError, match="unknown delivery target type"):
        subscription_from_bytes(json.dumps(record).encode())
