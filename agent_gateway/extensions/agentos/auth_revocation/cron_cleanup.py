# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Delete the cron jobs a deleted account leaves behind.

A cron job records the user it was created for as the ``user_id`` of the
request that created it, which is the account's username; it does not record
the IAM UUID. So the jobs of a deleted account are found by the ``user_name``
of its deletion record. The record's ``user_id`` (the UUID) is matched as
well, for deployments whose jobs carry it: a UUID belongs to one account only,
so that can never hit somebody else's jobs. The username can be reused by a
later account, which is the same trade-off the design accepts for stopping
instances.

Nothing here decides that an account is deleted. The action runs once the
subscription says so, and it does not depend on the account's other cleanup.
Within one pass nothing is held up by a failure: an identity whose jobs
cannot be read does not stop the other identity from being read, and a job
that cannot be deleted is logged and left while the rest are still deleted.

A pass that leaves anything behind is not the end. The record of the account
is gone from the subscription by then, so nobody would ask again;
:class:`CronCleaner` goes over the account again after growing pauses, up to
five minutes, for as long as the process runs.

A pass that gets through is not the end either. A request that passed the
entry checks before the account was revoked may still be writing a job, and
may write it after the pass has listed the account. So the account is listed
once more, :data:`CONFIRM_DELAY_SECONDS` later. A job found then is deleted,
and the account is confirmed again.

Deleting a job stops its runs and asks the agent server to drop its sessions,
which waits on the network, so it does not run where the subscription calls
its callbacks: :class:`CronCleaner` hands it to :class:`BackgroundJobs` and
returns at once. The cleaner has jobs of its own, apart from the ones that
close connections, so that deleting one account's jobs never waits for
another account's connections. Its ``on_revoke`` is given to
:class:`RevocationSubscription` by whatever assembles the subscription, which
also calls ``retry_now`` when the subscription starts over, ``drain`` and
``aclose``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent_gateway.extensions.agentos.agentos_router.logutil import log_agentos
from agent_gateway.extensions.agentos.auth_revocation.event import DeletionMark
from agent_gateway.extensions.agentos.auth_revocation.jobs import BackgroundJobs

#: How long to wait before the next pass over an account whose jobs could not
#: all be read or deleted. The pauses grow, because a store that is still
#: unreachable after a few seconds is likely to stay so for longer, and then
#: stay at the last one. They never run out: a job of a deleted account must
#: not keep running because the store was down for an hour.
RETRY_DELAYS_SECONDS: tuple[float, ...] = (1.0, 5.0, 30.0, 120.0, 300.0)

#: How long to wait before the pass that confirms an account is clean.
CONFIRM_DELAY_SECONDS: float = 30.0

#: Once the pauses have grown to their longest, a pass that fails again is
#: reported every this many passes: not forgotten, not a flood either.
REPORT_EVERY_ATTEMPTS: int = 12

logger = logging.getLogger(__name__)


def retry_delay(failures: int) -> float:
    """How long to wait after *failures* passes over an account have failed."""
    return RETRY_DELAYS_SECONDS[min(failures, len(RETRY_DELAYS_SECONDS)) - 1]


def _reported(attempt: int) -> bool:
    """Whether the *attempt*-th pass over an account that keeps failing is logged."""
    return attempt <= len(RETRY_DELAYS_SECONDS) or attempt % REPORT_EVERY_ATTEMPTS == 0


class CronCleanupIncomplete(Exception):
    """Jobs of the account are left: some could not be read, some not deleted."""

    def __init__(self, *, unreadable: int, left: int) -> None:
        super().__init__(f"{unreadable} identities unreadable, {left} jobs not deleted")
        #: How many of the account's identities could not be read at all.
        self.unreadable = unreadable
        #: How many jobs were found but not deleted.
        self.left = left


async def _jobs_of_account(controller: Any, mark: DeletionMark, *, report: bool) -> tuple[list[Any], int]:
    """The account's jobs, and how many of its identities could not be read.

    Each identity is read on its own, so that one that fails neither hides
    the jobs of the other nor makes the pass give up before deleting them.
    """
    jobs: list[Any] = []
    seen: set[str] = set()
    unreadable = 0
    for identity in (mark.username, mark.user_id):
        if not identity:
            continue
        try:
            found = await controller.jobs_of_user(identity)
            # Check after the snapshot: a delayed retry may now see the new owner's jobs.
            matches = getattr(controller, "owner_matches", None)
            if found and identity == mark.username and callable(matches):
                if not await matches(identity, mark.user_id):
                    continue
        except Exception as exc:  # noqa: BLE001 - the other identity and the jobs found so far still get their turn
            if report:
                log_agentos(
                    logger, logging.WARNING, "revocation.cron_jobs_unreadable",
                    user_id=mark.user_id, identity=identity, error=f"{type(exc).__name__}: {exc}",
                )
            unreadable += 1
            continue
        for job in found:
            job_id = str(getattr(job, "id", "") or "")
            if job_id and job_id not in seen:
                seen.add(job_id)
                jobs.append(job)
    return jobs, unreadable


async def delete_account_jobs(controller: Any, mark: DeletionMark, *, report: bool = True) -> int:
    """Delete every cron job that belongs to the account of *mark*.

    Returns how many jobs were deleted. A job is deleted with its runs and
    sessions stopped, without the usual ownership check (the caller is the
    system, and a deleted account has no one left to speak for it) and
    without the guard that keeps the "proactive" job in place (that guard
    exists for a user who can still change the setting).

    Raises :class:`CronCleanupIncomplete` if anything is left behind: an
    identity whose jobs could not be read, or a job that was not deleted
    because its delete raised or the store no longer knew it. What could be
    deleted is deleted either way. Nothing here limits the time one pass
    takes: the action runs in the background, and each delete is bounded by
    the controller's own waits (up to 10 seconds for the runs to stop, up to
    120 seconds for the sessions to be dropped).

    With ``report`` off the pass is silent; the caller reports the account
    itself, as :class:`CronCleaner` does for the passes in between.
    """
    jobs, unreadable = await _jobs_of_account(controller, mark, report=report)

    deleted = 0
    for job in jobs:
        try:
            removed = await controller.purge_job(str(job.id))
        except Exception as exc:  # noqa: BLE001 - one failing job must not keep the others
            if report:
                log_agentos(
                    logger, logging.WARNING, "revocation.cron_job_delete_failed", job_id=str(job.id),
                    error=f"{type(exc).__name__}: {exc}",
                )
            continue
        if removed:
            deleted += 1
    left = len(jobs) - deleted
    if report:
        log_agentos(
            logger, logging.WARNING if left or unreadable else logging.INFO, "revocation.cron_jobs_deleted",
            user_id=mark.user_id, found=len(jobs), deleted=deleted, left=left, unreadable=unreadable,
        )
    if left or unreadable:
        raise CronCleanupIncomplete(unreadable=unreadable, left=left)
    return deleted


class CronCleaner:
    """Delete the cron jobs of deleted accounts in the background, one job per account.

    ``on_revoke`` is the subscription's callback. It returns as soon as the
    deletion is scheduled. A record for an account whose deletion is still
    running does not start a second one; the jobs are deleted once more when
    the running job has finished, going by the record that arrived last.

    An account stays watched until a pass has found nothing to delete and
    the pass after that, :data:`CONFIRM_DELAY_SECONDS` later, has found
    nothing either. A pass that fails is followed by another after the pause
    of :func:`retry_delay`; the account is never given up on while the
    process runs. An account waits outside its job, so waiting accounts do
    not take up the room for running ones.

    ``retry_now`` goes over every watched account at once instead of after
    its pause. ``drain`` waits for the passes that are running; the ones
    that are only scheduled are not waited for, and ``aclose`` cancels them
    along with what is still running.
    """

    def __init__(self, controller: Any) -> None:
        self._controller = controller
        self._jobs: BackgroundJobs[str] = BackgroundJobs(
            self._delete, name="agentos-revocation-cron",
        )
        self._accounts: dict[str, DeletionMark] = {}
        self._failures: dict[str, int] = {}  # Passes in a row that failed, per account.
        self._confirming: set[str] = set()  # Accounts found empty, awaiting the confirming pass.
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._closed = False

    @property
    def pending(self) -> tuple[str, ...]:
        """The accounts still watched, whether cleaned or not."""
        return tuple(self._accounts)

    async def on_revoke(self, mark: DeletionMark) -> None:
        """Schedule the deletion of the deleted account's cron jobs."""
        if self._closed:
            return
        user_id = mark.user_id
        self._accounts[user_id] = mark  # A later record replaces the earlier one.
        self._failures.pop(user_id, None)  # Asked for again: start over at once.
        self._confirming.discard(user_id)  # Jobs may have been created since.
        self._start(user_id)

    def retry_now(self) -> None:
        """Go over every watched account now, instead of after its pause."""
        for user_id in list(self._accounts):
            self._start(user_id)

    async def _delete(self, user_id: str) -> None:
        # Not taken out: the account stays watched until a pass lets it go.
        mark = self._accounts.get(user_id)
        if mark is None:
            return
        attempt = self._failures.get(user_id, 0) + 1
        try:
            deleted = await delete_account_jobs(
                self._controller, mark, report=_reported(attempt),
            )
        except Exception as exc:  # noqa: BLE001 - reported and tried again; nobody else will
            self._failed(user_id, attempt, exc)
            return
        self._failures.pop(user_id, None)
        if deleted:
            self._confirming.discard(user_id)  # Cleaned; now it has to be confirmed.
        elif user_id in self._confirming:
            self._forget(user_id)
            return
        else:
            self._confirming.add(user_id)
        self._schedule(user_id, CONFIRM_DELAY_SECONDS)

    def _failed(self, user_id: str, attempt: int, exc: Exception) -> None:
        failures = self._failures[user_id] = attempt
        self._confirming.discard(user_id)
        delay = retry_delay(failures)
        if _reported(attempt):
            unreadable = exc.unreadable if isinstance(exc, CronCleanupIncomplete) else 0
            left = exc.left if isinstance(exc, CronCleanupIncomplete) else 0
            log_agentos(
                logger, logging.WARNING, "revocation.cron_cleanup_pending",
                user_id=user_id, attempts=attempt, retry_in=delay,
                unreadable=unreadable, left=left,
                error=None if isinstance(exc, CronCleanupIncomplete) else f"{type(exc).__name__}: {exc}",
            )
        self._schedule(user_id, delay)

    def _schedule(self, user_id: str, delay: float) -> None:
        if self._closed:
            return
        self._cancel_timer(user_id)
        self._timers[user_id] = asyncio.get_running_loop().call_later(delay, self._start, user_id)

    def _start(self, user_id: str) -> None:
        self._cancel_timer(user_id)
        self._jobs.submit(user_id)

    def _cancel_timer(self, user_id: str) -> None:
        timer = self._timers.pop(user_id, None)
        if timer is not None:
            timer.cancel()

    def _forget(self, user_id: str) -> None:
        self._cancel_timer(user_id)
        self._accounts.pop(user_id, None)
        self._failures.pop(user_id, None)
        self._confirming.discard(user_id)

    async def drain(self) -> None:
        """Wait until the passes running now have finished."""
        await self._jobs.drain()

    async def aclose(self) -> None:
        """Cancel the passes that were only scheduled, and give up on those still running."""
        self._closed = True
        for user_id in list(self._timers):
            self._cancel_timer(user_id)
        self._accounts.clear()
        self._failures.clear()
        self._confirming.clear()
        await self._jobs.aclose()


__all__ = [
    "CONFIRM_DELAY_SECONDS",
    "REPORT_EVERY_ATTEMPTS",
    "RETRY_DELAYS_SECONDS",
    "CronCleaner",
    "CronCleanupIncomplete",
    "delete_account_jobs",
    "retry_delay",
]
