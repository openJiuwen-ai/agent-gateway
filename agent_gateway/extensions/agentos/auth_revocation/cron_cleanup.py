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
A pass that leaves anything behind is not the end, though. The record of the
account is gone from the subscription by then, so nobody would ask again;
:class:`CronCleaner` runs the pass again a few times, with growing pauses,
and only then gives up with a warning.

Deleting a job stops its runs and asks the agent server to drop its sessions,
which waits on the network, so it does not run where the subscription calls
its callbacks: :class:`CronCleaner` hands it to :class:`BackgroundJobs` and
returns at once. The cleaner has jobs of its own, apart from the ones that
close connections, so that deleting one account's jobs never waits for
another account's connections. Its ``on_revoke`` is given to
:class:`RevocationSubscription` by whatever assembles the subscription, which
also calls ``drain`` and ``aclose``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent_gateway.extensions.agentos.agentos_router.logutil import log_agentos
from agent_gateway.extensions.agentos.auth_revocation.event import DeletionMark
from agent_gateway.extensions.agentos.auth_revocation.jobs import BackgroundJobs

#: How long to wait before each further pass over an account whose jobs could
#: not all be read or deleted. The pauses grow, because a store that is still
#: unreachable after a few seconds is likely to stay so for longer. A pass
#: that fails once and succeeds on the first retry is over in about a second.
RETRY_DELAYS_SECONDS: tuple[float, ...] = (1.0, 5.0, 30.0, 120.0)

logger = logging.getLogger(__name__)


class CronCleanupIncomplete(Exception):
    """Jobs of the account are left: some could not be read, some not deleted."""

    def __init__(self, *, unreadable: int, left: int) -> None:
        super().__init__(f"{unreadable} identities unreadable, {left} jobs not deleted")
        #: How many of the account's identities could not be read at all.
        self.unreadable = unreadable
        #: How many jobs were found but not deleted.
        self.left = left


async def _jobs_of_account(controller: Any, mark: DeletionMark) -> tuple[list[Any], int]:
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
        except Exception as exc:  # noqa: BLE001 - the other identity and the jobs found so far still get their turn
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


async def delete_account_jobs(controller: Any, mark: DeletionMark) -> int:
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
    """
    jobs, unreadable = await _jobs_of_account(controller, mark)

    deleted = 0
    for job in jobs:
        try:
            removed = await controller.purge_job(str(job.id))
        except Exception as exc:  # noqa: BLE001 - one failing job must not keep the others
            log_agentos(
                logger, logging.WARNING, "revocation.cron_job_delete_failed", job_id=str(job.id),
                error=f"{type(exc).__name__}: {exc}",
            )
            continue
        if removed:
            deleted += 1
    left = len(jobs) - deleted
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

    A pass that leaves jobs behind is repeated after the pauses in
    :data:`RETRY_DELAYS_SECONDS`. While the account waits for its next pass,
    its job is still running, so a record that arrives meanwhile is picked up
    by the pass that follows.
    ``drain`` waits for the deletions scheduled so far, retries included;
    ``aclose`` gives up on what is still running.
    """

    def __init__(self, controller: Any) -> None:
        self._controller = controller
        self._jobs: BackgroundJobs[str] = BackgroundJobs(
            self._delete, name="agentos-revocation-cron",
        )
        self._latest: dict[str, DeletionMark] = {}

    async def on_revoke(self, mark: DeletionMark) -> None:
        """Schedule the deletion of the deleted account's cron jobs."""
        self._latest[mark.user_id] = mark
        self._jobs.submit(mark.user_id)

    async def _delete(self, user_id: str) -> None:
        # Taken before the work starts, so that a record arriving meanwhile
        # is left for the run that follows it.
        mark = self._latest.pop(user_id, None)
        if mark is None:
            return
        attempts = len(RETRY_DELAYS_SECONDS) + 1
        for attempt in range(1, attempts + 1):
            try:
                await delete_account_jobs(self._controller, mark)
                return
            except CronCleanupIncomplete as exc:
                if attempt == attempts:
                    log_agentos(
                        logger, logging.WARNING, "revocation.cron_cleanup_given_up",
                        user_id=mark.user_id, attempts=attempt,
                        unreadable=exc.unreadable, left=exc.left,
                    )
                    return
                await asyncio.sleep(RETRY_DELAYS_SECONDS[attempt - 1])

    async def drain(self) -> None:
        """Wait until every deletion scheduled so far has finished."""
        await self._jobs.drain()

    async def aclose(self) -> None:
        """Give up on the deletions still running, and wait until they have ended."""
        await self._jobs.aclose()


__all__ = [
    "RETRY_DELAYS_SECONDS",
    "CronCleaner",
    "CronCleanupIncomplete",
    "delete_account_jobs",
]
