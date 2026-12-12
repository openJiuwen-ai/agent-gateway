# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded open- and closed-loop load scheduling."""

import asyncio
from collections import Counter, deque
from dataclasses import dataclass
from math import ceil
from time import monotonic_ns
from uuid import uuid4

from .measure import Sample


@dataclass
class Batch:
    samples: list[Sample]
    start: int
    end: int
    load: dict
    resources: list


async def run_load(lanes, send, *, warmup: float, seconds: float, limit: int, rate: float = 0,
                   snapshot=None, sample_limit=2_000_000) -> Batch:
    origin = monotonic_ns()
    start = origin + round(warmup * 1e9)
    end = start + round(seconds * 1e9)
    available = deque(lanes)
    active = set()
    samples = []
    drops = Counter()
    prefix = uuid4().hex[:12]
    last = origin
    area = peak = count = quarantined = 0

    async def capture_at(deadline):
        await asyncio.sleep(max(0, (deadline - monotonic_ns()) / 1e9))
        return snapshot()

    def account(now):
        nonlocal last, area, peak
        elapsed = min(end, now) - max(start, last)
        if elapsed > 0:
            area += elapsed * len(active)
            peak = max(peak, len(active))
        last = now

    async def execute(lane, tag):
        nonlocal quarantined
        sample = await send(lane, tag)
        samples.append(sample)
        account(monotonic_ns())
        active.remove(asyncio.current_task())
        if sample.outcome == "ok":
            available.append(lane)
        else:
            quarantined += 1

    def launch(group):
        nonlocal count
        account(monotonic_ns())
        count += 1
        active.add(group.create_task(execute(available.popleft(), f"{prefix}-{count}")))

    async with asyncio.TaskGroup() as group:
        captures = [group.create_task(capture_at(when)) for when in (start, end)] if snapshot else []
        if rate:
            for phase_start, duration, measured in ((origin, warmup, False), (start, seconds, True)):
                interval = 1e9 / rate
                for index in range(ceil(duration * rate)):
                    due = phase_start + round(index * interval)
                    delay = (due - monotonic_ns()) / 1e9
                    if delay > 0:
                        await asyncio.sleep(delay)
                    now = monotonic_ns()
                    reason = None
                    if now >= phase_start + round(duration * 1e9) or now > due + max(interval, 2e6):
                        reason = "injector_lag"
                    elif len(active) >= limit:
                        reason = "in_flight_limit"
                    elif not available:
                        reason = "no_session"
                    elif count < sample_limit:
                        launch(group)
                    else:
                        reason = "sample_budget"
                    if measured:
                        drops["planned"] += 1
                        if reason:
                            drops[reason] += 1
        else:
            while monotonic_ns() < end and count < sample_limit:
                while available and len(active) < limit and monotonic_ns() < end and count < sample_limit:
                    launch(group)
                if not active:
                    break
                await asyncio.wait(active, timeout=max(0, (end - monotonic_ns()) / 1e9),
                                   return_when=asyncio.FIRST_COMPLETED)
    account(monotonic_ns())
    return Batch(samples, start, end, {"planned": drops["planned"] if rate else None,
                 "in_flight_limit": drops["in_flight_limit"], "injector_lag": drops["injector_lag"],
                 "no_session": drops["no_session"], "quarantined_sessions": quarantined,
                 "mean_in_flight": area / (end - start), "peak_in_flight": peak,
                 "sample_limit_reached": count >= sample_limit}, [task.result() for task in captures])
