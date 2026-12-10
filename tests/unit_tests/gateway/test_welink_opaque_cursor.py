# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Polling overlapping windows of opaque WeLink message IDs."""

from agent_gateway.channel_manager.im_platforms.welink.welink_messages import (
    WelinkHistoryMessage,
    select_new_messages,
)


def message(identifier, sender="reader"):
    return WelinkHistoryMessage(message_id=identifier, text="reply", sender_id=sender,
                               sender_name=sender, group_id="room")


def poll(page, cursor):
    messages, checkpoint = select_new_messages(page, cursor, account="reader", ignore_senders={"bot"})
    return [item.message_id for item in messages], checkpoint


def test_overlapping_history_is_delivered_once_in_page_order():
    assert poll([message("a"), message("b")], None) == (["a", "b"], "b")
    page = [message("a"), message("b"), message("c"), message("d", "bot")]
    assert poll(page, "b") == (["c"], "d")
    assert poll(page, "d") == ([], "d")


def test_absent_anchor_preserves_available_window_and_skips_echo():
    page = [message("a"), message("b", "bot")]
    assert poll(page, "expired") == (["a"], "b")
    assert poll([], "b") == ([], "b")


def test_unanchored_latest_page_sets_baseline_without_replaying_history():
    page = [message("old"), message("recent")]
    assert select_new_messages(page, "unavailable", account="reader", latest_page=True) == ([], "recent")
    page.append(message("next"))
    assert poll(page, "recent") == (["next"], "next")
