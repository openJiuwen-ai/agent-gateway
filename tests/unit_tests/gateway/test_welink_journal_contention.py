# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Independent journal users must not claim the same send or history evidence."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from agent_gateway.channel_manager.im_platforms.welink.welink_delivery import DeliveryJournal
from agent_gateway.channel_manager.im_platforms.welink.welink_messages import WelinkHistoryMessage


def race(journals, operation):
    ready = Barrier(len(journals))

    def run(index, journal):
        ready.wait(timeout=10)
        return operation(index, journal)

    with ThreadPoolExecutor(max_workers=len(journals)) as executor:
        futures = [executor.submit(run, i, journal) for i, journal in enumerate(journals)]
        return [future.result(timeout=20) for future in futures]


@pytest.fixture
def journals(tmp_path):
    path = tmp_path / "receipts.sqlite3"
    return [DeliveryJournal(path), DeliveryJournal(path)]


@pytest.mark.parametrize("keys,groups,serialize,expected", [
    (("send", "send"), ("a", "a"), False, 1),
    (("first", "second"), ("a", "a"), True, 1),
    (("first", "second"), ("a", "b"), True, 2),
    (("first", "second"), ("a", "a"), False, 2),
])
def test_concurrent_prepare(journals, keys, groups, serialize, expected):
    def claim(i, journal):
        return journal.prepare(keys[i], groups[i], "reply", "10", {"sender"},
                               serialize_identical=serialize)

    accepted = race(journals, claim)
    assert sum(accepted) == expected
    # Check which intents survived through the other connection.
    persisted = {key for key in keys if journals[0].get(key) is not None}
    assert persisted == {key for key, ok in zip(keys, accepted) if ok}


def test_concurrent_reconciliation_cannot_double_count_history(journals):
    keys = ("first", "second")
    for key, journal in zip(keys, journals):
        assert journal.prepare(key, "group", "reply", "10", {"sender"}, serialize_identical=False)
        journal.mark_wire(key, f"wire-{key}", f"session-{key}", f"trace-{key}")

    def evidence(message_id):
        return WelinkHistoryMessage(message_id=message_id, text="reply", sender_id="sender",
                                    sender_name="sender", group_id="group")

    def reconcile(i, journal):
        return journal.reconcile(keys[i], [evidence("11")])["outcome"]

    outcomes = race(journals, reconcile)
    assert sorted(outcomes) == ["delivered", "unknown"]
    winner = keys[outcomes.index("delivered")]
    pending = keys[outcomes.index("unknown")]
    assert journals[0].outcome(winner)["external_message_id"] == "11"
    assert journals[1].reconcile(pending, [evidence("11")])["outcome"] == "unknown"
    assert journals[1].reconcile(pending, [evidence("12")])["external_message_id"] == "12"
    assert journals[0].outcome(winner)["external_message_id"] == "11"
