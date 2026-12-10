# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from time import monotonic_ns

import pytest

from scripts.gateway_perf.measure import Delivery, Sample, collect, compare, segment
from scripts.gateway_perf.runner import run_load


def test_delivery_requires_ordered_content_and_matching_non_idle_terminal():
    delivery = Delivery("tag", "session", 2, 128)
    delivery.event("chat.delta", {"content": segment("tag", 0, 128)[:50]}, 100)
    assert delivery.event("chat.processing_status", {"is_processing": False, "idle": True}, 130) is None
    contents = segment("tag", 0, 128)[50:] + segment("tag", 1, 128)
    delivery.event("chat.delta", {"content": contents}, 150)
    assert delivery.received_ns == [150, 150]
    assert delivery.event("chat.final", {}, 170) is None
    assert delivery.event("chat.processing_status", {"is_processing": False}, 180) == "ok"


@pytest.mark.parametrize("text", ["wrong request", segment("tag", 1, 128)])
def test_wrong_or_reordered_content_is_a_hard_failure(text):
    delivery = Delivery("tag", "session", 2, 128)
    assert delivery.event("chat.delta", {"content": text}, 100) == "invalid_content"


def test_busy_and_incomplete_are_not_successes():
    delivery = Delivery("tag", "session", 2, 128)
    assert delivery.event("web.response", {"accepted": True}, 20) is None
    assert delivery.event("chat.error", {"code": "BUSY"}, 30) == "busy"
    assert delivery.event("chat.processing_status", {"is_processing": False}, 40) == "incomplete"


def test_drained_success_is_in_cohort_but_not_window_throughput():
    start = 1_000_000_000
    end = 2_000_000_000
    samples = [
        Sample("first", "session", 0, start, end - 1, "ok", [start + 600_000]),
        Sample("drained", "session", 0, end - 1_000_000, end + 1, "ok", [end]),
    ]
    downstream = [{
        "tag": sample.tag, "session": "session", "target": 0, "events": [sample.started_ns + 300_000],
        "received_ns": sample.started_ns + 100_000, "transport": "ws", "complete": True,
    } for sample in samples]
    stats = collect(samples, downstream, start, end, 128, "ws")
    assert stats["successes"] == 2
    assert stats["completed_req_s"] == 1
    assert stats["drained"] == 1
    assert stats["latency_ms"]["forward"]["p95"] == pytest.approx(0.1)
    assert stats["latency_ms"]["first_return"]["p95"] == pytest.approx(0.7)


def test_missing_or_wrong_target_cannot_be_counted_as_success():
    samples = [Sample("tag", "session", 1, 10, 40, "ok", [30])]
    stats = collect(samples, [{"tag": "tag", "session": "session", "target": 0}], 1, 50, 128, "ws")
    assert stats["errors"] == {"wrong_target": 1}


def test_wrong_target_is_not_hidden_by_timeout():
    samples = [Sample("tag", "session", 1, 10, 40, "timeout", [])]
    stats = collect(samples, [{"tag": "tag", "session": "session", "target": 0}], 1, 50, 128, "ws")
    assert stats["errors"] == {"wrong_target": 1}


def test_enterprise_downstream_user_must_match_the_authenticated_lane():
    samples = [Sample("tag", "session", 0, 10, 40, "ok", [30], user="expected")]
    downstream = [{"tag": "tag", "session": "session", "target": 0, "user": "another-user"}]
    stats = collect(samples, downstream, 1, 50, 128, "http")
    assert stats["integrity_errors"] == {"wrong_user": 1}


def test_warmup_success_does_not_inflate_measured_goodput():
    samples = [Sample("warmup", "session", 0, 10, 40, "ok", [30])]
    downstream = [{"tag": "warmup", "session": "session", "target": 0, "received_ns": 15,
                   "events": [20], "transport": "ws", "complete": True}]
    stats = collect(samples, downstream, 25, 50, 128, "ws")
    assert stats["completed_in_window"] == 0
    assert stats["delivered_segments_s"] == 0
    assert stats["in_flight_at_start"] == 1
    assert stats["in_flight_at_end"] == 0


def test_compare_refuses_different_loads_and_checks_thresholds():
    baseline = {"schema_version": 1, "valid": True, "config": {"rate": 100}, "metrics": {
        "completed_req_s": 99, "failure_ratio": 0, "latency_ms": {"forward": {"p95": 1, "count": 1000}},
    }}
    candidate = {**baseline, "config": {"rate": 120}}
    with pytest.raises(ValueError, match="configuration"):
        compare(baseline, candidate)
    candidate = {**baseline, "metrics": {**baseline["metrics"], "completed_req_s": 88}}
    assert compare(baseline, candidate, throughput_drop_pct=10)["regressions"] == ["throughput"]


@pytest.mark.asyncio
async def test_open_loop_does_not_replay_dropped_arrivals():
    async def send(lane, tag):
        started = monotonic_ns()
        await asyncio.sleep(0.03)
        return Sample(tag, lane, 0, started, monotonic_ns(), "ok", [])

    batch = await run_load(["lane"], send, warmup=0, seconds=0.1, limit=1, rate=200)
    assert batch.load["planned"] == 20
    assert batch.load["in_flight_limit"] > 0
    assert batch.load["peak_in_flight"] == 1
    assert batch.load["planned"] == len(batch.samples) + sum(
        batch.load[key] for key in ("in_flight_limit", "injector_lag", "no_session")
    )


@pytest.mark.asyncio
async def test_closed_loop_quarantines_failed_session():
    async def send(lane, tag):
        now = monotonic_ns()
        return Sample(tag, lane, 0, now, now, "timeout", [])

    batch = await run_load(["lane"], send, warmup=0, seconds=0.02, limit=1)
    assert len(batch.samples) == 1
    assert batch.load["quarantined_sessions"] == 1
