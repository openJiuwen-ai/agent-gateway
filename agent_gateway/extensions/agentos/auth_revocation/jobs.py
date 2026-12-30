# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Run the cleanup of a deleted account in the background.

The subscription applies deletion records one at a time and expects every
callback to return at once. A callback that waits on the network holds up the
records behind it, and one that takes longer than the watchdog's timeout makes
the subscription pause and start over. Cleanup that waits on anything (closing
a connection, deleting a cron job, stopping an instance) therefore only asks
:class:`BackgroundJobs` to run it, and returns.

Jobs are keyed, by account as a rule. While the job for one key is running, a
later request for the same key does not start a second one; it only asks for
one more run once the running one has finished. A retry thus never piles up,
and whatever arrived in the meantime is still picked up. Few jobs run at the
same time; the others wait their turn, in the order they were requested.

Whatever assembles the subscription owns the jobs: ``drain`` waits for the jobs
scheduled so far and ``aclose`` gives up on them when the process stops. A
pause of the subscription, which happens on every reconnect, does not touch
them: work that has begun is finished.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, Generic, TypeVar

#: How many jobs run at the same time, unless the caller says otherwise. It
#: keeps a wave of deletions from turning into a wave of network operations.
DEFAULT_CONCURRENCY = 4

Key = TypeVar("Key")

logger = logging.getLogger(__name__)


class BackgroundJobs(Generic[Key]):
    """Run *work* for a key in the background, one job per key and few at a time."""

    def __init__(
        self,
        work: Callable[[Key], Awaitable[Any]],
        *,
        concurrency: int = DEFAULT_CONCURRENCY,
        name: str = "agentos-revocation-job",
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be positive")
        self._work = work
        self._limit = asyncio.Semaphore(int(concurrency))
        self._name = name
        self._running: dict[Key, asyncio.Task[None]] = {}
        self._again: set[Key] = set()
        self._closed = False

    def submit(self, key: Key) -> None:
        """Run the work for *key*; while that is running, only ask for one more run."""
        if self._closed:
            return
        if key in self._running:
            self._again.add(key)
            return
        task = asyncio.create_task(self._run(key), name=self._name)
        self._running[key] = task
        task.add_done_callback(partial(self._finished, key))

    async def _run(self, key: Key) -> None:
        async with self._limit:
            try:
                await self._work(key)
            except Exception:  # Reported; one job must not take the others down.
                logger.exception("[Revocation] background job failed key=%r", key)

    def _finished(self, key: Key, task: asyncio.Task[None]) -> None:
        self._running.pop(key, None)
        if key in self._again:
            self._again.discard(key)
            self.submit(key)

    async def drain(self) -> None:
        """Wait until every job scheduled so far has finished."""
        while self._running:
            if all(task.done() for task in self._running.values()):
                # Gathering finished tasks may not yield. Let _finished remove
                # each key or schedule its requested rerun before checking again.
                await asyncio.sleep(0)
            else:
                await asyncio.gather(*self._running.values(), return_exceptions=True)

    async def aclose(self) -> None:
        """Give up on the jobs still running, and wait until they have ended."""
        self._closed = True
        self._again.clear()
        tasks = list(self._running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


__all__ = [
    "DEFAULT_CONCURRENCY",
    "BackgroundJobs",
]
