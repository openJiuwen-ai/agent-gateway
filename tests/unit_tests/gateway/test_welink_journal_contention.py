# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Independent journal users must not claim the same send or history evidence."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from agent_gateway.channel_manager.im_platforms.welink.welink_delivery import DeliveryJournal
from agent_gateway.channel_manager.im_platforms.welink.welink_messages import WelinkHistoryMessage


def race(path, operation):
    ready = Barrier(2)

    def run(index):
        journal = DeliveryJournal(path)
        ready.wait(timeout=10)
        return operation(index, journal)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(run, i) for i in range(2)]
        return [future.result(timeout=20) for future in futures]


@pytest.fixture
def journal_path(tmp_path):
    return tmp_path / "receipts.sqlite3"


@pytest.mark.parametrize("keys,groups,serialize,expected", [
    (("send", "send"), ("a", "a"), False, 1),
    (("first", "second"), ("a", "a"), True, 1),
    (("first", "second"), ("a", "b"), True, 2),
    (("first", "second"), ("a", "a"), False, 2),
])
def test_concurrent_prepare(journal_path, keys, groups, serialize, expected):
    def claim(i, journal):
        return journal.prepare(keys[i], groups[i], "reply", "10", {"sender"},
                               serialize_identical=serialize)

    accepted = race(journal_path, claim)
    assert sum(accepted) == expected
    # Check which intents survived through the other connection.
    reader = DeliveryJournal(journal_path)
    persisted = {key for key in keys if reader.get(key) is not None}
    assert persisted == {key for key, ok in zip(keys, accepted) if ok}


def test_concurrent_reconciliation_cannot_double_count_history(journal_path):
    keys = ("first", "second")
    journal = DeliveryJournal(journal_path)
    for key in keys:
        assert journal.prepare(key, "group", "reply", "10", {"sender"}, serialize_identical=False)
        journal.mark_wire(key, f"wire-{key}", f"session-{key}", f"trace-{key}")

    def evidence(message_id):
        return WelinkHistoryMessage(message_id=message_id, text="reply", sender_id="sender",
                                    sender_name="sender", group_id="group")

    def reconcile(i, journal):
        return journal.reconcile(keys[i], [evidence("11")])["outcome"]

    outcomes = race(journal_path, reconcile)
    assert sorted(outcomes) == ["delivered", "unknown"]
    winner = keys[outcomes.index("delivered")]
    pending = keys[outcomes.index("unknown")]
    assert journal.outcome(winner)["external_message_id"] == "11"
    assert journal.reconcile(pending, [evidence("11")])["outcome"] == "unknown"
    assert journal.reconcile(pending, [evidence("12")])["external_message_id"] == "12"
    assert journal.outcome(winner)["external_message_id"] == "11"
