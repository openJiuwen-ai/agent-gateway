# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deleting the cron jobs of a deleted account.

A stand-in controller records how each job is deleted; the tests check which
jobs are picked and that one job's failure leaves the account's other jobs
untouched. They also check what happens to what a pass leaves behind (an
identity whose jobs cannot be read, a job that cannot be deleted): the
account is tried again for as long as the process runs. And they check that
the account is looked at once more after it has been cleaned, because a
request that was already on its way may still write a job.

The deletion runs in the background: the subscription's callback returns
before a slow delete has finished, and the jobs are deleted once more if the
record arrives again meanwhile.

The real ``CronController`` is used where its own behaviour is the point: the
delete it offers to the system stops runs and deletes sessions in the
enterprise edition too, and its listing does not turn a store that cannot be
read into "the account has no jobs".
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agent_gateway.cron.controller import CronController
from agent_gateway.extensions.agentos.auth_revocation import cron_cleanup
from agent_gateway.extensions.agentos.auth_revocation.cron_cleanup import (
    CronCleaner,
    CronCleanupIncomplete,
    delete_account_jobs,
)
from agent_gateway.extensions.agentos.auth_revocation.event import (
    DeletionMark,
    DeletionScope,
    user_deletion_key,
)

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"


def _mark(**overrides: Any) -> DeletionMark:
    fields = {
        "user_id": ALICE,
        "username": "alice",
        "scope": DeletionScope.USER,
        "agent_type": "",
        "key": user_deletion_key(ALICE),
    }
    fields.update(overrides)
    return DeletionMark(**fields)


def _job(job_id: str, user_id: str) -> SimpleNamespace:
    return SimpleNamespace(id=job_id, user_id=user_id, deleted=False)


class Controller:
    """Answers ``jobs_of_user`` and ``purge_job`` the way the controller does."""

    def __init__(self, *jobs: SimpleNamespace) -> None:
        self._jobs = list(jobs)
        self.calls: list[str] = []
        self.reads = 0  # How often the jobs of an identity were listed.
        self.hangs: set[str] = set()
        self.fails: set[str] = set()
        self.fails_first: set[str] = set()  # Fails once, succeeds afterwards.
        self.unreadable: set[str] = set()  # Identities whose jobs cannot be read.
        self.unreadable_once: set[str] = set()  # Cannot be read once.
        self.waits: dict[str, asyncio.Event] = {}

    def add(self, job: SimpleNamespace) -> None:
        self._jobs.append(job)

    async def jobs_of_user(self, user_id: str) -> list[SimpleNamespace]:
        self.reads += 1
        if user_id in self.unreadable_once:
            self.unreadable_once.discard(user_id)
            raise RuntimeError("etcd is unreachable")
        if user_id in self.unreadable:
            raise RuntimeError("etcd is unreachable")
        return [job for job in self._jobs if job.user_id == user_id and not job.deleted]

    async def purge_job(self, job_id: str) -> bool:
        self.calls.append(job_id)
        if job_id in self.hangs:
            await asyncio.Event().wait()
        if job_id in self.waits:
            await self.waits[job_id].wait()
        if job_id in self.fails_first:
            self.fails_first.discard(job_id)
            raise RuntimeError("store is locked")
        if job_id in self.fails:
            raise RuntimeError("store is locked")
        for job in self._jobs:
            if job.id == job_id:
                job.deleted = True
                return True
        return False  # The store no longer knows the job.


@pytest.fixture
def quick_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    # No waiting between the passes over an account: the pauses themselves
    # are not what the tests that ask for this are about.
    monkeypatch.setattr(cron_cleanup, "RETRY_DELAYS_SECONDS", (0.0, 0.0))
    monkeypatch.setattr(cron_cleanup, "CONFIRM_DELAY_SECONDS", 0.0)


async def _until(what: Callable[[], bool]) -> None:
    """Wait until *what*() holds; give up after a while so a test cannot hang."""
    async def wait() -> None:
        while not what():
            await asyncio.sleep(0)

    await asyncio.wait_for(wait(), timeout=5)


async def _settled(cleaner: CronCleaner) -> None:
    """Wait until the cleaner watches no account any more."""
    await _until(lambda: cleaner.pending == ())


# ── One pass over the account ────────────────────────────────────────────────


async def test_every_job_of_the_account_is_deleted_and_counted() -> None:
    controller = Controller(_job("j1", "alice"), _job("j2", "alice"))

    assert await delete_account_jobs(controller, _mark()) == 2
    assert controller.calls == ["j1", "j2"]


async def test_jobs_of_other_accounts_are_left_alone() -> None:
    controller = Controller(_job("j1", "alice"), _job("j2", "bob"), _job("j3", "bobby"))

    assert await delete_account_jobs(controller, _mark()) == 1
    assert controller.calls == ["j1"]


async def test_jobs_recorded_under_the_uuid_are_deleted_too() -> None:
    # Cron jobs normally carry the username; a deployment may record the UUID.
    controller = Controller(_job("by-name", "alice"), _job("by-uuid", ALICE))

    assert await delete_account_jobs(controller, _mark()) == 2
    assert sorted(controller.calls) == ["by-name", "by-uuid"]


async def test_a_job_listed_under_both_identities_is_deleted_once() -> None:
    job = _job("j1", "alice")
    controller = Controller(job)

    async def jobs_of_user(user_id: str) -> list[SimpleNamespace]:
        return [job]  # The stand-in lists it whichever identity is asked.

    controller.jobs_of_user = jobs_of_user  # type: ignore[method-assign]

    assert await delete_account_jobs(controller, _mark()) == 1
    assert controller.calls == ["j1"]


async def test_a_job_without_a_name_or_uuid_deletes_nothing() -> None:
    controller = Controller(_job("j1", "alice"))

    assert await delete_account_jobs(controller, _mark(username="")) == 0
    assert controller.calls == []


async def test_an_account_without_jobs_makes_no_delete_call() -> None:
    controller = Controller(_job("j1", "bob"))

    assert await delete_account_jobs(controller, _mark()) == 0
    assert controller.calls == []


async def test_a_failing_job_does_not_keep_the_others() -> None:
    controller = Controller(_job("j1", "alice"), _job("j2", "alice"))
    controller.fails.add("j1")

    with pytest.raises(CronCleanupIncomplete) as left:
        await delete_account_jobs(controller, _mark())

    assert left.value.left == 1
    assert controller.calls == ["j1", "j2"]  # Both were attempted.


async def test_a_job_whose_delete_fails_is_reported_with_its_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    controller = Controller(_job("j1", "alice"))
    controller.fails.add("j1")

    with caplog.at_level(logging.WARNING, logger=cron_cleanup.logger.name), pytest.raises(
        CronCleanupIncomplete
    ):
        await delete_account_jobs(controller, _mark())

    assert "revocation.cron_job_delete_failed" in caplog.text
    assert "RuntimeError: store is locked" in caplog.text


async def test_a_pass_can_be_run_without_reporting(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The cleaner reports an account that keeps failing itself, once in a
    # while, so that the passes in between do not flood the log.
    controller = Controller(_job("j1", "alice"))
    controller.fails.add("j1")

    with caplog.at_level(logging.WARNING, logger=cron_cleanup.logger.name), pytest.raises(
        CronCleanupIncomplete
    ):
        await delete_account_jobs(controller, _mark(), report=False)

    assert "revocation.cron_job_delete_failed" not in caplog.text
    assert "revocation.cron_jobs_deleted" not in caplog.text


async def test_a_job_the_store_no_longer_knows_counts_as_left_behind() -> None:
    # The controller does not delete it, but cannot tell "gone" from "cannot
    # be read" (the etcd store answers both with "no such job"). The account
    # is gone from the subscription by now, so the pass must not be taken for
    # complete: the next pass lists the account again and finds out.
    controller = Controller()

    async def jobs_of_user(user_id: str) -> list[SimpleNamespace]:
        return [_job("gone", "alice")]

    controller.jobs_of_user = jobs_of_user  # type: ignore[method-assign]

    with pytest.raises(CronCleanupIncomplete) as left:
        await delete_account_jobs(controller, _mark())

    assert left.value.left == 1
    assert left.value.unreadable == 0


async def test_an_identity_that_cannot_be_read_does_not_hide_the_other_identities_jobs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The jobs found by the username are deleted although the UUID cannot be
    # read; the pass is still not complete, because the UUID may know more.
    controller = Controller(_job("j1", "alice"), _job("j2", ALICE))
    controller.unreadable.add(ALICE)

    with caplog.at_level(logging.WARNING, logger=cron_cleanup.logger.name), pytest.raises(
        CronCleanupIncomplete
    ) as left:
        await delete_account_jobs(controller, _mark())

    assert controller.calls == ["j1"]
    assert (left.value.unreadable, left.value.left) == (1, 0)
    assert "revocation.cron_jobs_unreadable" in caplog.text
    assert "RuntimeError: etcd is unreachable" in caplog.text


async def test_an_identity_that_cannot_be_read_does_not_stop_the_next_one() -> None:
    controller = Controller(_job("j1", "alice"), _job("j2", ALICE))
    controller.unreadable.add("alice")

    with pytest.raises(CronCleanupIncomplete) as left:
        await delete_account_jobs(controller, _mark())

    assert controller.calls == ["j2"]
    assert left.value.unreadable == 1


# ── In the background ────────────────────────────────────────────────────────


async def test_the_callback_returns_before_a_slow_delete_has_finished() -> None:
    # Deleting a job stops its runs and drops its sessions, which waits on the
    # network. The subscription must not wait with it.
    controller = Controller(_job("j1", "alice"))
    controller.hangs.add("j1")
    cleaner = CronCleaner(controller)

    await asyncio.wait_for(cleaner.on_revoke(_mark()), timeout=5)  # Returns although the delete never does.

    await asyncio.wait_for(cleaner.aclose(), timeout=5)


async def test_the_jobs_are_deleted_by_the_background_job() -> None:
    controller = Controller(_job("j1", "alice"), _job("j2", "bob"))
    cleaner = CronCleaner(controller)

    await cleaner.on_revoke(_mark())
    await cleaner.drain()

    assert controller.calls == ["j1"]
    await cleaner.aclose()


async def test_a_record_that_arrives_again_deletes_the_account_once_more(
    quick_checks: None,
) -> None:
    # The account's record is applied again (a new round after a reconnect)
    # while its first deletion is still running. No second job starts beside
    # the first; the jobs are deleted once more when it has finished, going
    # by the record that arrived last.
    gate = asyncio.Event()
    controller = Controller(_job("j1", "alice"), _job("j2", "alicia"))
    controller.waits["j1"] = gate
    cleaner = CronCleaner(controller)

    await cleaner.on_revoke(_mark())
    for _ in range(5):
        await asyncio.sleep(0)
    assert controller.calls == ["j1"]  # Asked for once; the delete is waiting.

    await cleaner.on_revoke(_mark(username="alicia"))
    gate.set()
    await _settled(cleaner)

    assert controller.calls == ["j1", "j2"]


async def test_drain_waits_for_a_slow_delete() -> None:
    gate = asyncio.Event()
    controller = Controller(_job("j1", "alice"))
    controller.waits["j1"] = gate
    cleaner = CronCleaner(controller)
    await cleaner.on_revoke(_mark())

    drained = asyncio.create_task(cleaner.drain())
    for _ in range(5):
        await asyncio.sleep(0)
    assert not drained.done()
    gate.set()
    await asyncio.wait_for(drained, timeout=5)

    assert controller.calls == ["j1"]
    await cleaner.aclose()


async def test_closing_gives_up_on_the_delete_still_running() -> None:
    controller = Controller(_job("j1", "alice"))
    controller.hangs.add("j1")
    cleaner = CronCleaner(controller)
    await cleaner.on_revoke(_mark())
    for _ in range(5):
        await asyncio.sleep(0)

    await asyncio.wait_for(cleaner.aclose(), timeout=5)

    await asyncio.wait_for(cleaner.drain(), timeout=5)  # Nothing is left to wait for.
    await cleaner.on_revoke(_mark())  # Closed: takes no more work.
    await cleaner.drain()
    assert controller.calls == ["j1"]
    assert cleaner.pending == ()


# ── What a pass leaves behind ────────────────────────────────────────────────


async def test_a_job_that_could_not_be_deleted_is_tried_again(quick_checks: None) -> None:
    # Nobody will hand the account to the cleaner again: the subscription
    # applies its record once. So the cleaner has to try again itself.
    controller = Controller(_job("j1", "alice"), _job("j2", "alice"))
    controller.fails_first.add("j1")
    cleaner = CronCleaner(controller)

    await cleaner.on_revoke(_mark())
    await _settled(cleaner)

    assert controller.calls == ["j1", "j2", "j1"]


async def test_jobs_that_could_not_be_read_are_read_again(quick_checks: None) -> None:
    controller = Controller(_job("j1", "alice"))
    controller.unreadable_once.update({"alice", ALICE})
    cleaner = CronCleaner(controller)

    await cleaner.on_revoke(_mark())
    await _settled(cleaner)

    assert controller.calls == ["j1"]


def test_the_pause_before_the_next_pass_grows_and_then_stays() -> None:
    pauses = [cron_cleanup.retry_delay(passes_failed) for passes_failed in range(1, 8)]

    assert pauses == [1.0, 5.0, 30.0, 120.0, 300.0, 300.0, 300.0]


async def test_an_account_is_never_given_up_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    # A store that is down for an hour must not leave the account's jobs
    # running for good. The passes go on for as long as the process runs;
    # once the pause has grown to its longest, every third one is reported.
    monkeypatch.setattr(cron_cleanup, "RETRY_DELAYS_SECONDS", (60.0, 60.0))
    monkeypatch.setattr(cron_cleanup, "REPORT_EVERY_ATTEMPTS", 3)
    controller = Controller(_job("j1", "alice"))
    controller.fails.add("j1")
    cleaner = CronCleaner(controller)

    with caplog.at_level(logging.WARNING, logger=cron_cleanup.logger.name):
        await cleaner.on_revoke(_mark())
        await _until(lambda: controller.calls == ["j1"])  # The next pass is a minute away.
        for passes in range(2, 7):
            cleaner.retry_now()
            await _until(lambda passes=passes: len(controller.calls) == passes)
        await cleaner.aclose()
        cleaner.retry_now()  # Closed: no more passes.
        await asyncio.sleep(0.01)

    assert cleaner.pending == ()
    assert len(controller.calls) == 6
    reported = [re.search(r"attempts=(\d+)", record.getMessage()) for record in caplog.records]
    assert [found.group(1) for found in reported if found] == ["1", "2", "3", "6"]


async def test_a_pass_that_fails_for_another_reason_is_tried_again_too(
    quick_checks: None, caplog: pytest.LogCaptureFixture,
) -> None:
    # Not a leftover this time but a defect: the pass must not stop either.
    controller = Controller(_job("j1", "alice"))

    async def jobs_of_user(user_id: str) -> None:
        return None  # A controller that does not answer as agreed.

    controller.jobs_of_user = jobs_of_user  # type: ignore[method-assign]
    cleaner = CronCleaner(controller)

    with caplog.at_level(logging.WARNING, logger=cron_cleanup.logger.name):
        await cleaner.on_revoke(_mark())
        await _until(lambda: "revocation.cron_cleanup_pending" in caplog.text)
        await cleaner.aclose()

    assert "TypeError" in caplog.text


async def test_retry_now_goes_over_a_waiting_account_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # For when the subscription starts over: whatever it missed may be
    # picked up by a pass right now rather than a minute from now.
    monkeypatch.setattr(cron_cleanup, "RETRY_DELAYS_SECONDS", (60.0,))
    monkeypatch.setattr(cron_cleanup, "CONFIRM_DELAY_SECONDS", 0.0)
    controller = Controller(_job("j1", "alice"))
    controller.fails_first.add("j1")
    cleaner = CronCleaner(controller)
    await cleaner.on_revoke(_mark())
    await _until(lambda: controller.calls == ["j1"])  # Failed once; the next pass is a minute away.

    cleaner.retry_now()
    await _settled(cleaner)

    assert controller.calls == ["j1", "j1"]


async def test_drain_does_not_wait_for_an_account_in_a_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Stopping the process must not wait for a store that is down.
    monkeypatch.setattr(cron_cleanup, "RETRY_DELAYS_SECONDS", (60.0,))
    controller = Controller(_job("j1", "alice"))
    controller.fails.add("j1")
    cleaner = CronCleaner(controller)
    await cleaner.on_revoke(_mark())

    await asyncio.wait_for(cleaner.drain(), timeout=5)  # The pass has run and failed.

    assert controller.calls == ["j1"]
    assert cleaner.pending == (ALICE,)
    await cleaner.aclose()


async def test_closing_cancels_the_passes_that_were_only_scheduled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cron_cleanup, "RETRY_DELAYS_SECONDS", (0.0,))
    controller = Controller(_job("j1", "alice"))
    controller.fails.add("j1")
    cleaner = CronCleaner(controller)
    await cleaner.on_revoke(_mark())
    await _until(lambda: len(controller.calls) >= 3)

    await asyncio.wait_for(cleaner.aclose(), timeout=5)
    stopped = len(controller.calls)
    await asyncio.sleep(0.05)

    assert len(controller.calls) == stopped
    assert cleaner.pending == ()


async def test_a_record_arriving_while_the_cleaner_waits_to_try_again_is_picked_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The pause is a timer, not a running job. A record that arrives during
    # it starts the next pass at once, in place of the one that was scheduled.
    monkeypatch.setattr(cron_cleanup, "RETRY_DELAYS_SECONDS", (60.0,))
    monkeypatch.setattr(cron_cleanup, "CONFIRM_DELAY_SECONDS", 0.0)
    controller = Controller(_job("j1", "alice"))
    controller.fails_first.add("j1")
    cleaner = CronCleaner(controller)
    await cleaner.on_revoke(_mark())
    await _until(lambda: controller.calls == ["j1"])  # Failed once; the next pass is a minute away.

    await cleaner.on_revoke(_mark())
    await _settled(cleaner)

    assert controller.calls == ["j1", "j1"]


# ── The check after a pass got through ───────────────────────────────────────


async def test_an_account_found_empty_is_looked_at_once_more(quick_checks: None) -> None:
    # The first pass may have listed the account just before a job was
    # written by a request that had passed the entry checks already.
    controller = Controller(_job("j1", "bob"))
    cleaner = CronCleaner(controller)

    await cleaner.on_revoke(_mark())
    await _settled(cleaner)

    assert controller.reads == 4  # Two passes; the username and the UUID each.
    assert controller.calls == []


async def test_a_job_written_after_the_account_was_cleaned_is_deleted_by_the_pass_that_follows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cron_cleanup, "CONFIRM_DELAY_SECONDS", 0.2)
    controller = Controller()
    cleaner = CronCleaner(controller)
    await cleaner.on_revoke(_mark())
    await _until(lambda: controller.reads == 2)  # The first pass found the account empty.

    controller.add(_job("late", "alice"))  # A request that was already on its way writes its job.
    await _settled(cleaner)

    assert controller.calls == ["late"]
    assert cleaner.pending == ()


async def test_a_cleaned_account_is_checked_again_and_then_let_go(quick_checks: None) -> None:
    controller = Controller(_job("j1", "alice"))
    cleaner = CronCleaner(controller)

    await cleaner.on_revoke(_mark())
    await _settled(cleaner)

    assert controller.calls == ["j1"]
    assert cleaner.pending == ()


# ── The controller's own delete and listing ─────────────────────────────────


def _real_controller(
    job: SimpleNamespace | None,
    *,
    delete_sessions_raises: Exception | None = None,
    list_jobs: Any = None,
) -> tuple[CronController, list[str]]:
    """A real ``CronController`` over a store and a scheduler that only record."""
    calls: list[str] = []

    async def update_job(job_id: str, patch: dict[str, Any]) -> None:
        calls.append("disable")

    async def reload() -> None:
        calls.append("reload")

    async def stop_job_runs(job_id: str) -> None:
        calls.append("stop")

    async def delete_sessions(job_id: str, user_id: str) -> None:
        calls.append("sessions")
        if delete_sessions_raises is not None:
            raise delete_sessions_raises

    async def delete_job(job_id: str, *, force: bool = False) -> bool:
        calls.append("job")
        return True

    store = SimpleNamespace(
        get_job=AsyncMock(return_value=job),
        update_job=update_job,
        delete_job=delete_job,
        list_jobs=list_jobs,
    )
    scheduler = SimpleNamespace(
        reload=reload, stop_job_runs=stop_job_runs, delete_cron_sessions=delete_sessions
    )
    return CronController(store=store, scheduler=scheduler), calls


async def test_the_system_delete_stops_the_runs_and_deletes_the_sessions_of_a_disabled_job() -> None:
    job = SimpleNamespace(id="j1", user_id="alice", enabled=False)
    controller, calls = _real_controller(job)

    assert await controller.purge_job("j1") is True

    assert calls == ["stop", "sessions", "job", "reload"]


async def test_the_system_delete_disables_a_running_job_first() -> None:
    job = SimpleNamespace(id="j1", user_id="alice", enabled=True)
    controller, calls = _real_controller(job)

    assert await controller.purge_job("j1") is True

    # Disabled and reloaded first, so that no new run starts while the
    # current one is being stopped.
    assert calls == ["disable", "reload", "stop", "sessions", "job", "reload"]


async def test_the_system_delete_also_stops_and_deletes_in_the_enterprise_edition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The enterprise delete_job only removes the record. That is left as it
    # is; the delete offered to the system does the whole job in both
    # editions, as the specification of the revocation promises.
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    job = SimpleNamespace(id="j1", user_id="alice", enabled=True)
    controller, calls = _real_controller(job)

    assert await controller.purge_job("j1") is True

    assert calls == ["disable", "reload", "stop", "sessions", "job", "reload"]


async def test_the_system_delete_of_an_unknown_job_does_nothing() -> None:
    controller, calls = _real_controller(None)

    assert await controller.purge_job("gone") is False

    assert calls == []


async def test_the_job_stays_when_its_sessions_cannot_be_deleted() -> None:
    # The record is removed only after the runs and the sessions are gone, so
    # a job whose sessions cannot be deleted now is still there to be found
    # by the next pass.
    job = SimpleNamespace(id="j1", user_id="alice", enabled=True)
    controller, calls = _real_controller(job, delete_sessions_raises=RuntimeError("agent server is down"))

    with pytest.raises(RuntimeError, match="agent server is down"):
        await controller.purge_job("j1")

    assert calls == ["disable", "reload", "stop", "sessions"]


async def test_the_account_cleanup_stops_runs_and_deletes_sessions_in_the_enterprise_edition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The whole way, from the deletion record to the scheduler: not only what
    # the arguments say, but what the controller does with them.
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    job = SimpleNamespace(id="j1", user_id="alice", enabled=True)

    async def list_jobs(*, strict: bool = False) -> list[SimpleNamespace]:
        return [job]

    controller, calls = _real_controller(job, list_jobs=list_jobs)

    assert await delete_account_jobs(controller, _mark()) == 1

    assert calls == ["disable", "reload", "stop", "sessions", "job", "reload"]


class _Store:
    """A store whose plain ``list_jobs`` answers "no jobs" when it cannot be read."""

    def __init__(self, *jobs: SimpleNamespace) -> None:
        self._jobs = list(jobs)
        self.listed: list[bool] = []  # The ``strict`` flag of every listing.

    async def list_jobs(self, *, strict: bool = False) -> list[SimpleNamespace]:
        self.listed.append(strict)
        if strict:
            return list(self._jobs)
        return []  # What the file and etcd stores do when the read fails.


class _EtcdStore(_Store):
    async def list_jobs_read_failure_safe(self) -> list[SimpleNamespace]:
        self.listed.append("read_failure_safe")
        return list(self._jobs)


async def test_the_controller_lists_a_users_jobs_without_any_other_check() -> None:
    # jobs_of_user is the system-cleanup listing: no ownership and no project
    # admission, unlike list_jobs, which needs them for business queries.
    store = _Store(_job("j1", "alice"), _job("j2", " bob "), _job("j3", ""))
    controller = SimpleNamespace(_store=store)

    jobs = await CronController.jobs_of_user(controller, "bob ")  # type: ignore[arg-type]

    assert [job.id for job in jobs] == ["j2"]
    assert store.listed == [True]  # A read failure must not look like "no jobs".


async def test_the_controller_asks_the_store_in_the_way_that_tells_a_read_failure() -> None:
    store = _EtcdStore(_job("j1", "alice"))
    controller = SimpleNamespace(_store=store)

    jobs = await CronController.jobs_of_user(controller, "alice")  # type: ignore[arg-type]

    assert [job.id for job in jobs] == ["j1"]
    assert store.listed == ["read_failure_safe"]  # Chosen over the plain listing.


async def test_the_controller_lets_a_read_failure_through() -> None:
    store = _EtcdStore(_job("j1", "alice"))

    async def unreachable() -> list[SimpleNamespace]:
        raise RuntimeError("etcd is unreachable")

    store.list_jobs_read_failure_safe = unreachable  # type: ignore[method-assign]
    controller = SimpleNamespace(_store=store)

    with pytest.raises(RuntimeError, match="etcd is unreachable"):
        await CronController.jobs_of_user(controller, "alice")  # type: ignore[arg-type]


async def test_the_controller_lists_nothing_for_an_empty_identity() -> None:
    # Otherwise every job that has no owner would be treated as someone's.
    store = _Store(_job("j1", ""))
    controller = SimpleNamespace(_store=store)

    assert await CronController.jobs_of_user(controller, "  ") == []  # type: ignore[arg-type]
    assert store.listed == []
