# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deleting the cron jobs of a deleted account.

A stand-in controller records how each job is deleted; the tests check which
jobs are picked, how they are deleted, and that one job's failure leaves the
account's other jobs untouched. They also check that the deletion runs in the
background: the subscription's callback returns before a slow delete has
finished, and the jobs are deleted once more if the record arrives again
meanwhile.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from agent_gateway.cron.controller import CronController
from agent_gateway.extensions.agentos.auth_revocation import cron_cleanup
from agent_gateway.extensions.agentos.auth_revocation.cron_cleanup import (
    CronCleaner,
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
    """Answers ``jobs_of_user`` and ``delete_job`` the way the controller does."""

    def __init__(self, *jobs: SimpleNamespace) -> None:
        self._jobs = list(jobs)
        self.calls: list[tuple[str, bool, bool, bool]] = []
        self.hangs: set[str] = set()
        self.fails: set[str] = set()
        self.fails_first: set[str] = set()  # Fails once, succeeds afterwards.
        self.waits: dict[str, asyncio.Event] = {}

    async def jobs_of_user(self, user_id: str) -> list[SimpleNamespace]:
        return [job for job in self._jobs if job.user_id == user_id and not job.deleted]

    async def delete_job(
        self,
        job_id: str,
        *,
        force: bool = False,
        delete_sessions: bool = True,
        skip_ownership: bool = False,
    ) -> bool:
        self.calls.append((job_id, force, delete_sessions, skip_ownership))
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


def _deleted(controller: Controller) -> list[str]:
    return [job_id for job_id, *_flags in controller.calls]


async def test_every_job_of_the_account_is_deleted_and_counted() -> None:
    controller = Controller(_job("j1", "alice"), _job("j2", "alice"))

    assert await delete_account_jobs(controller, _mark()) == 2
    assert _deleted(controller) == ["j1", "j2"]
    # No ownership check: the system deletes on behalf of an account that no
    # longer exists. Runs and sessions go with the job, and so does the
    # "proactive" job, which only a living user is meant to keep.
    assert controller.calls == [("j1", True, True, True), ("j2", True, True, True)]


async def test_jobs_of_other_accounts_are_left_alone() -> None:
    controller = Controller(_job("j1", "alice"), _job("j2", "bob"), _job("j3", "bobby"))

    assert await delete_account_jobs(controller, _mark()) == 1
    assert _deleted(controller) == ["j1"]


async def test_jobs_recorded_under_the_uuid_are_deleted_too() -> None:
    # Cron jobs normally carry the username; a deployment may record the UUID.
    controller = Controller(_job("by-name", "alice"), _job("by-uuid", ALICE))

    assert await delete_account_jobs(controller, _mark()) == 2
    assert sorted(_deleted(controller)) == ["by-name", "by-uuid"]


async def test_a_job_listed_under_both_identities_is_deleted_once() -> None:
    job = _job("j1", "alice")
    controller = Controller(job)

    async def jobs_of_user(user_id: str) -> list[SimpleNamespace]:
        return [job]  # The stand-in lists it whichever identity is asked.

    controller.jobs_of_user = jobs_of_user  # type: ignore[method-assign]

    assert await delete_account_jobs(controller, _mark()) == 1
    assert _deleted(controller) == ["j1"]


async def test_a_job_without_a_name_or_uuid_deletes_nothing() -> None:
    controller = Controller(_job("j1", "alice"))
    controller.calls.clear()

    assert await delete_account_jobs(controller, _mark(username="")) == 0


async def test_a_failing_job_does_not_keep_the_others() -> None:
    controller = Controller(_job("j1", "alice"), _job("j2", "alice"))
    controller.fails.add("j1")

    assert await delete_account_jobs(controller, _mark()) == 1
    assert _deleted(controller) == ["j1", "j2"]  # Both were attempted.


async def test_a_job_whose_delete_fails_is_reported_with_its_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    controller = Controller(_job("j1", "alice"))
    controller.fails.add("j1")

    with caplog.at_level(logging.WARNING, logger=cron_cleanup.logger.name):
        assert await delete_account_jobs(controller, _mark()) == 0

    assert "revocation.cron_job_delete_failed" in caplog.text
    assert "RuntimeError: store is locked" in caplog.text


async def test_an_account_without_jobs_makes_no_delete_call() -> None:
    controller = Controller(_job("j1", "bob"))

    assert await delete_account_jobs(controller, _mark()) == 0
    assert controller.calls == []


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

    assert _deleted(controller) == ["j1"]


async def test_a_record_that_arrives_again_deletes_the_account_once_more() -> None:
    # The account's record is applied again (a new round after a reconnect)
    # while its first deletion is still running. No second job starts beside
    # the first; the jobs are deleted once more when it has finished, so a
    # delete that did not succeed is tried again.
    gate = asyncio.Event()
    controller = Controller(_job("j1", "alice"))
    controller.waits["j1"] = gate
    controller.fails_first.add("j1")
    cleaner = CronCleaner(controller)

    await cleaner.on_revoke(_mark())
    for _ in range(5):
        await asyncio.sleep(0)
    assert _deleted(controller) == ["j1"]  # Asked for once; the delete is waiting.

    await cleaner.on_revoke(_mark())
    gate.set()
    await cleaner.drain()

    assert _deleted(controller) == ["j1", "j1"]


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

    assert _deleted(controller) == ["j1"]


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
    assert _deleted(controller) == ["j1"]


class _Store:
    def __init__(self, *jobs: SimpleNamespace) -> None:
        self._jobs = list(jobs)
        self.listed = 0

    async def list_jobs(self) -> list[SimpleNamespace]:
        self.listed += 1
        return list(self._jobs)


async def test_the_controller_lists_a_users_jobs_without_any_other_check() -> None:
    # jobs_of_user is the system-cleanup listing: no ownership and no project
    # admission, unlike list_jobs, which needs them for business queries.
    store = _Store(_job("j1", "alice"), _job("j2", " bob "), _job("j3", ""))
    controller = SimpleNamespace(_store=store)

    jobs = await CronController.jobs_of_user(controller, "bob ")  # type: ignore[arg-type]

    assert [job.id for job in jobs] == ["j2"]
    assert store.listed == 1


async def test_the_controller_lists_nothing_for_an_empty_identity() -> None:
    # Otherwise every job that has no owner would be treated as someone's.
    store = _Store(_job("j1", ""))
    controller = SimpleNamespace(_store=store)

    assert await CronController.jobs_of_user(controller, "  ") == []  # type: ignore[arg-type]
    assert store.listed == 0
