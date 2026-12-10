# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import io
import json
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic_ns

import httpx
import pytest

from scripts.gateway_perf import local, mock
from scripts.gateway_perf.cli import fixture_digest, worktree_dirty
from scripts.gateway_perf.measure import Delivery, Sample, collect, compare, segment
from scripts.gateway_perf.runner import run_load
from scripts.gateway_perf.wire import Clients, Lane


LANE = Lane("perf-session-0", "perf-user-0", 0, "perf-user-0")


class ReplaySocket:
    def __init__(self, frames):
        self.frames = frames

    async def send(self, message):
        return None

    def __aiter__(self):
        return self.replay()

    async def replay(self):
        for frame in self.frames:
            yield frame


@asynccontextmanager
async def http_clients(handler):
    clients = Clients("http://gateway/api/v1/chat/completions", [LANE], http_connections=1, timeout=1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as clients.http:
        yield clients


def ws_clients(frames):
    clients = Clients("ws://gateway/ws", [LANE], http_connections=0, timeout=1)
    clients.sockets[LANE.session] = ReplaySocket(frames)
    return clients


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


def test_missing_or_incomplete_downstream_is_an_integrity_error():
    samples = [Sample("missing", "session", 0, 10, 40, "ok", [30]),
               Sample("incomplete", "session", 0, 10, 40, "ok", [30])]
    downstream = [{"tag": "incomplete", "session": "session", "target": 0, "received_ns": 15, "events": [20],
                   "transport": "ws", "complete": False}]
    stats = collect(samples, downstream, 1, 50, 128, "ws")
    assert stats["integrity_errors"] == {"missing_downstream": 1, "incomplete_downstream": 1}
    assert stats["successes"] == 0


def test_warmup_success_does_not_inflate_measured_goodput():
    samples = [Sample("warmup", "session", 0, 10, 40, "ok", [30])]
    downstream = [{"tag": "warmup", "session": "session", "target": 0, "received_ns": 15,
                   "events": [20], "transport": "ws", "complete": True}]
    stats = collect(samples, downstream, 25, 50, 128, "ws")
    assert stats["completed_in_window"] == 0
    assert stats["delivered_segments_s"] == 0
    assert stats["in_flight_at_start"] == 1
    assert stats["in_flight_at_end"] == 0


def clean_report(**changes):
    report = {"schema_version": 1, "valid": True, "revision": "base", "dirty_worktree": False,
              "config": {"rate": 100},
              "metrics": {"completed_req_s": 99, "failure_ratio": 0,
                          "latency_ms": {"forward": {"p95": 1, "count": 1000}}}}
    report.update(changes)
    return report


def test_compare_refuses_different_loads_and_checks_thresholds():
    baseline = clean_report()
    with pytest.raises(ValueError, match="configuration: rate"):
        compare(baseline, clean_report(config={"rate": 120}))
    result = compare(baseline, clean_report(metrics={**baseline["metrics"], "completed_req_s": 88}),
                     throughput_drop_pct=10)
    assert result["regressions"] == ["throughput"]
    assert result["baseline_revision"] == result["candidate_revision"] == "base"


def test_compare_names_the_configuration_keys_that_differ():
    baseline = clean_report(config={"rate": 100, "host": {"arch": "arm64"}, "python": "3.12.14"})
    candidate = clean_report(config={"rate": 100, "host": {"arch": "x86_64"}, "python": "3.13.0"})
    with pytest.raises(ValueError, match="configuration: host, python"):
        compare(baseline, candidate)


@pytest.mark.parametrize("dirty", [True, None])
def test_compare_refuses_dirty_worktrees(dirty):
    baseline, candidate = clean_report(), clean_report()
    baseline["dirty_worktree"] = dirty
    with pytest.raises(ValueError, match="clean worktree"):
        compare(baseline, candidate)
    baseline["dirty_worktree"], candidate["dirty_worktree"] = False, dirty
    with pytest.raises(ValueError, match="clean worktree"):
        compare(baseline, candidate)


def test_compare_refuses_reports_without_worktree_state():
    baseline = clean_report()
    del baseline["dirty_worktree"]
    with pytest.raises(ValueError, match="clean worktree"):
        compare(baseline, clean_report())


@pytest.mark.parametrize("completed", [0, -5, True, None, "9"])
def test_compare_refuses_a_baseline_without_usable_throughput(completed):
    baseline = clean_report()
    with pytest.raises(ValueError, match="positive"):
        compare({**baseline, "metrics": {**baseline["metrics"], "completed_req_s": completed}}, clean_report())


def test_compare_names_a_key_that_only_one_side_declares():
    with pytest.raises(ValueError, match="configuration: extra"):
        compare(clean_report(config={"rate": 100, "extra": None}), clean_report())


def test_compare_rejects_reports_whose_config_is_not_a_mapping():
    with pytest.raises(ValueError, match="invalid or incompatible report"):
        compare(clean_report(config=["rate"]), clean_report())


def test_fixture_digest_follows_the_entry_file(monkeypatch):
    before = fixture_digest()
    original = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: b"changed" if self.name == "perf.py" else original(self))
    assert fixture_digest() != before


@pytest.mark.parametrize(("status", "dirty"), [
    ("", False),
    ("?? baseline.json\n?? candidate.json\n?? docs/notes.md\n", False),
    ("?? scripts/scratch.py\n", True),
    (" M scripts/gateway_perf/cli.py\n", True),
    ("A  scripts/gateway_perf/extra.py\n", True),
])
def test_worktree_dirty_ignores_untracked_artifacts_but_not_code(status, dirty):
    assert worktree_dirty(status) is dirty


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


@pytest.mark.parametrize("body", [[], "BUSY", {"error": "BUSY"}, {"error": None}, {"error": ["BUSY"]}])
async def test_malformed_error_body_fails_the_sample_not_the_run(body):
    async with http_clients(lambda request: httpx.Response(503, json=body)) as clients:
        assert (await clients.send(LANE, "tag", 64, 1, 64)).outcome == "protocol_error"


@pytest.mark.parametrize(("status", "body", "outcome"), [
    (429, [], "busy"),
    (503, {"error": {"code": "BUSY"}}, "busy"),
    (503, {"error": {"code": "INTERNAL"}}, "http_503"),
    (400, {"message": "invalid"}, "http_400"),
])
async def test_non_200_responses_keep_their_classification(status, body, outcome):
    async with http_clients(lambda request: httpx.Response(status, json=body)) as clients:
        assert (await clients.send(LANE, "tag", 64, 1, 64)).outcome == outcome


async def test_sse_payload_that_is_not_an_object_is_a_protocol_error():
    stream = b"event: chat.delta\ndata: []\n\n"
    handler = lambda request: httpx.Response(200, content=stream, headers={"content-type": "text/event-stream"})
    async with http_clients(handler) as clients:
        assert (await clients.send(LANE, "tag", 64, 1, 64)).outcome == "protocol_error"


@pytest.mark.parametrize("frames", [
    ["[]"],
])
async def test_ws_frames_that_are_not_objects_are_protocol_errors(frames):
    assert (await ws_clients(frames).send(LANE, "tag", 64, 1, 64)).outcome == "protocol_error"


@pytest.mark.parametrize("payload", ["[]", '""', "0", "false", "null", '["chat.delta"]'])
async def test_ws_event_payload_that_is_not_an_object_is_a_protocol_error(payload):
    frame = json.dumps({"type": "event", "event": "chat.delta", "payload": json.loads(payload)})
    assert (await ws_clients([frame]).send(LANE, "tag", 64, 1, 64)).outcome == "protocol_error"


async def test_undecodable_and_deeply_nested_responses_are_protocol_errors():
    handler = lambda request: httpx.Response(200, content=b"not gzip", headers={
        "content-type": "text/event-stream", "content-encoding": "gzip"})
    async with http_clients(handler) as clients:
        assert (await clients.send(LANE, "tag", 64, 1, 64)).outcome == "protocol_error"
    assert (await ws_clients(["[" * 100000 + "]" * 100000]).send(LANE, "tag", 64, 1, 64)).outcome == "protocol_error"


async def test_ws_stream_with_ordered_content_and_terminal_event_succeeds():
    frames = [json.dumps({"type": "event", "event": "chat.delta",
                          "payload": {"request_id": "tag", "content": segment("tag", 0, 64)}}),
              json.dumps({"type": "event", "event": "chat.processing_status",
                          "payload": {"request_id": "tag", "is_processing": False}})]
    assert (await ws_clients(frames).send(LANE, "tag", 64, 1, 64)).outcome == "ok"


async def test_local_run_retries_port_conflicts_but_not_other_failures(monkeypatch):
    attempts = []

    async def flaky(args, exercise):
        attempts.append("flaky")
        if attempts.count("flaky") == 1:
            raise RuntimeError("local fixture failed: process exited during readiness\nAddress already in use")
        return "result", []

    async def broken(args, exercise):
        attempts.append("broken")
        raise RuntimeError("local fixture failed: mock_error")

    monkeypatch.setattr(local, "local_run_once", flaky)
    assert await local.local_run(None, None) == ("result", [])
    assert attempts == ["flaky", "flaky"]
    monkeypatch.setattr(local, "local_run_once", broken)
    with pytest.raises(RuntimeError, match="mock_error"):
        await local.local_run(None, None)
    assert attempts == ["flaky", "flaky", "broken"]


async def test_local_run_gives_up_after_three_port_conflicts(monkeypatch):
    attempts = []

    async def always_busy(args, exercise):
        attempts.append(1)
        raise RuntimeError("local fixture failed: Address already in use")

    monkeypatch.setattr(local, "local_run_once", always_busy)
    with pytest.raises(RuntimeError, match="Address already in use"):
        await local.local_run(None, None)
    assert len(attempts) == 3


async def test_mock_chat_returns_400_when_request_id_or_session_id_missing():
    app = mock.build_mock(1, 8, 0.0, 0.0, "http://127.0.0.1:1", 0, io.StringIO())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mock") as client:
        missing_header = await client.post("/api/v1/chat/completions", json={"query": "gwperf:tag"})
        assert missing_header.status_code == 400
        assert missing_header.json() == {"error": "missing x-request-id header"}

        missing_session = await client.post("/api/v1/chat/completions", json={"query": "gwperf:tag"},
                                            headers={"x-request-id": "tag"})
        assert missing_session.status_code == 400
        assert missing_session.json() == {"error": "missing session_id"}
