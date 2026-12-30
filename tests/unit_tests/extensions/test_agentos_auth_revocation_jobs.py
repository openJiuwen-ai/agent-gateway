# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Running account cleanup in the background.

The subscription's callbacks rely on this: ``submit`` returns before the work
has finished, work for one key never runs twice at the same time, few jobs run
at once, and work that fails is reported without taking the others down.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from agent_gateway.extensions.agentos.auth_revocation.jobs import (
    DEFAULT_CONCURRENCY,
    BackgroundJobs,
)


class Work:
    """Records what ran; can be told to wait for a signal, and to fail."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.finished: list[str] = []
        self.running = 0
        self.peak_running = 0
        self.gates: dict[str, asyncio.Event] = {}
        self.failing: set[str] = set()

    async def __call__(self, key: str) -> None:
        self.started.append(key)
        self.running += 1
        self.peak_running = max(self.peak_running, self.running)
        try:
            if key in self.gates:
                await self.gates[key].wait()
            else:
                await asyncio.sleep(0)  # Let the other jobs start too.
            if key in self.failing:
                raise RuntimeError(f"{key} failed")
        finally:
            self.running -= 1
        self.finished.append(key)  # Only a run that was not cancelled gets here.


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


# ── What the callback can count on ───────────────────────────────────────────


async def test_submit_returns_before_the_work_has_finished() -> None:
    work = Work()
    work.gates["a"] = asyncio.Event()
    jobs = BackgroundJobs(work)

    jobs.submit("a")

    assert work.started == []  # Nothing has run before the caller yields.
    await _settle()
    assert work.started == ["a"] and work.finished == []


async def test_drain_waits_for_every_job_scheduled_so_far() -> None:
    work = Work()
    gate = work.gates.setdefault("a", asyncio.Event())
    jobs = BackgroundJobs(work)
    jobs.submit("a")

    drained = asyncio.create_task(jobs.drain())
    await _settle()
    assert not drained.done()
    gate.set()
    await asyncio.wait_for(drained, timeout=5)

    assert work.finished == ["a"]


async def test_drain_includes_a_rerun_when_only_the_done_callback_is_pending() -> None:
    calls: list[str] = []

    async def finish_immediately(key: str) -> None:
        calls.append(key)

    jobs = BackgroundJobs(finish_immediately)
    jobs.submit("a")
    jobs.submit("a")
    await asyncio.sleep(0)  # The first run has returned, but its callback has not run.
    assert calls == ["a"]

    await jobs.drain()

    assert calls == ["a", "a"]
    await jobs.drain()
    assert calls == ["a", "a"]


async def test_cancelling_drain_still_cancels_in_flight_work() -> None:
    work = Work()
    work.gates["a"] = asyncio.Event()
    jobs = BackgroundJobs(work)
    jobs.submit("a")
    draining = asyncio.create_task(jobs.drain())
    await asyncio.sleep(0)
    assert work.running == 1

    draining.cancel()
    with pytest.raises(asyncio.CancelledError):
        await draining

    assert work.running == 0 and work.finished == []
    await jobs.aclose()


# ── One job per key ──────────────────────────────────────────────────────────


async def test_work_for_one_key_never_runs_twice_at_the_same_time() -> None:
    work = Work()
    gate = work.gates.setdefault("a", asyncio.Event())
    jobs = BackgroundJobs(work)
    jobs.submit("a")
    await _settle()

    jobs.submit("a")  # Asked for again while the first run is still going.
    await _settle()
    assert work.started == ["a"]

    gate.set()
    await jobs.drain()

    assert work.started == ["a", "a"]  # Once more, for what arrived meanwhile.


async def test_asking_again_and_again_still_runs_once_more() -> None:
    work = Work()
    gate = work.gates.setdefault("a", asyncio.Event())
    jobs = BackgroundJobs(work)
    jobs.submit("a")
    await _settle()
    jobs.submit("a")
    jobs.submit("a")

    gate.set()
    await jobs.drain()

    assert len(work.started) == 2


async def test_a_request_after_the_job_finished_starts_a_new_one() -> None:
    work = Work()
    jobs = BackgroundJobs(work)

    jobs.submit("a")
    await jobs.drain()
    jobs.submit("a")
    await jobs.drain()

    assert work.started == ["a", "a"]


async def test_different_keys_run_independently() -> None:
    work = Work()
    work.gates["a"] = asyncio.Event()
    jobs = BackgroundJobs(work)
    jobs.submit("a")
    jobs.submit("b")
    await _settle()

    assert work.finished == ["b"]

    work.gates["a"].set()
    await jobs.drain()


# ── Few at a time ────────────────────────────────────────────────────────────


async def test_few_jobs_run_at_the_same_time() -> None:
    work = Work()
    for key in "abcdef":
        work.gates[key] = asyncio.Event()
    jobs = BackgroundJobs(work, concurrency=2)
    for key in "abcdef":
        jobs.submit(key)
    await _settle()

    assert work.peak_running == 2
    assert sorted(work.started) == ["a", "b"]  # The others wait their turn.

    for gate in work.gates.values():
        gate.set()
    await jobs.drain()

    assert sorted(work.finished) == list("abcdef") and work.peak_running == 2


def test_the_default_limits_how_many_jobs_run_at_once() -> None:
    assert DEFAULT_CONCURRENCY >= 1


def test_concurrency_must_be_positive() -> None:
    with pytest.raises(ValueError):
        BackgroundJobs(Work(), concurrency=0)


# ── Failures and shutdown ────────────────────────────────────────────────────


async def test_failing_work_is_reported_and_does_not_stop_the_others(
    caplog: pytest.LogCaptureFixture,
) -> None:
    work = Work()
    work.failing.add("a")
    jobs = BackgroundJobs(work)
    jobs.submit("a")
    jobs.submit("b")

    with caplog.at_level(logging.ERROR, logger="agent_gateway.extensions.agentos.auth_revocation.jobs"):
        await jobs.drain()

    assert sorted(work.started) == ["a", "b"] and work.finished == ["b"]
    assert "background job failed" in caplog.text


async def test_closing_gives_up_on_the_jobs_still_running() -> None:
    work = Work()
    work.gates["a"] = asyncio.Event()
    jobs = BackgroundJobs(work)
    jobs.submit("a")
    await _settle()

    await asyncio.wait_for(jobs.aclose(), timeout=5)

    assert work.finished == []  # The work was cancelled, not completed.
    await asyncio.wait_for(jobs.drain(), timeout=5)
    jobs.submit("b")
    await _settle()
    assert work.started == ["a"]  # Closed jobs take no more work.
