# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise AG-UI execution claims across connections to a real SQLite file."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from agent_gateway.channel_manager.protocol.ag_ui.store import AGUIError, ThreadStore


def test_only_one_worker_claims_a_thread_and_loser_can_retry(tmp_path):
    path = tmp_path / "ag-ui.sqlite3"
    stores = [ThreadStore(path), ThreadStore(path)]
    ready = Barrier(2, timeout=5)

    def claim(index):
        run_id = f"run-{index}"
        ready.wait()
        try:
            return run_id, stores[index].claim("alice", "thread", run_id)
        except AGUIError as exc:
            return run_id, (exc.code, exc.status)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, range(2)))

    winners = [(run_id, data) for run_id, data in results if isinstance(data, dict)]
    rejected = [(run_id, data) for run_id, data in results if not isinstance(data, dict)]
    assert len(winners) == len(rejected) == 1
    winner_id, winner = winners[0]
    loser_id, error = rejected[0]
    assert error == ("THREAD_BUSY", 409)
    stores[0].save("alice", "thread", winner, release=True)

    reopened = ThreadStore(path)
    with pytest.raises(AGUIError) as duplicate:
        reopened.claim("alice", "thread", winner_id)
    assert (duplicate.value.code, duplicate.value.status) == ("DUPLICATE_RUN", 409)
    retried = reopened.claim("alice", "thread", loser_id)
    assert retried["request_id"] != winner["request_id"]
    assert retried["create_token"] == winner["create_token"]


@pytest.mark.parametrize("release", [False, True])
def test_stale_worker_cannot_write_or_release_successor_claim(tmp_path, release):
    path = tmp_path / "ag-ui.sqlite3"
    old_worker = ThreadStore(path)
    old = old_worker.claim("alice", "thread", "old")
    old["session_id"] = "original-session"
    old_worker.save("alice", "thread", old, release=True)

    new_worker = ThreadStore(path)
    current = new_worker.claim("alice", "thread", "current")
    current["messages"] = [{"id": "message", "role": "user"}]
    new_worker.save("alice", "thread", current)

    old["session_id"] = "stale-session"
    with pytest.raises(RuntimeError, match="execution claim was lost"):
        old_worker.save("alice", "thread", old, release=release)
    with pytest.raises(AGUIError) as busy:
        ThreadStore(path).claim("alice", "thread", "third")
    assert busy.value.code == "THREAD_BUSY"

    new_worker.save("alice", "thread", current, release=True)
    third = ThreadStore(path).claim("alice", "thread", "third")
    assert third["session_id"] == "original-session"
    assert third["messages"] == [{"id": "message", "role": "user"}]


def test_claim_rolls_back_run_reservation_when_thread_write_fails(tmp_path):
    path = tmp_path / "ag-ui.sqlite3"
    store = ThreadStore(path)
    initial = store.claim("alice", "thread", "initial")
    initial["session_id"] = "existing-session"
    store.save("alice", "thread", initial, release=True)

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TRIGGER reject_thread_write BEFORE INSERT ON ag_ui_threads
            BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END
        """)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="fixture write failure"):
            store.claim("alice", "thread", "retryable")
    finally:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DROP TRIGGER reject_thread_write")

    recovered = ThreadStore(path).claim("alice", "thread", "retryable")
    assert recovered["session_id"] == "existing-session"
    assert recovered["create_token"] == initial["create_token"]


@pytest.mark.parametrize("blocked", [False, True])
def test_uncertain_execution_cannot_restart_after_reopening_database(tmp_path, blocked):
    path = tmp_path / "ag-ui.sqlite3"
    worker = ThreadStore(path)
    active = worker.claim("alice", "thread", "interrupted")
    if blocked:
        active["blocked"] = True
        worker.save("alice", "thread", active, release=True)

    restarted = ThreadStore(path)
    with pytest.raises(AGUIError) as error:
        restarted.claim("alice", "thread", "replacement")
    assert (error.value.code, error.value.status) == (
        "HISTORY_INCOMPLETE" if blocked else "THREAD_BUSY",
        409,
    )
    other = restarted.claim("alice", "other-thread", "replacement")
    assert other["session_id"] is None
