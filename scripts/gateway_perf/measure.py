# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Protocol-independent delivery checking and stable-window statistics."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil


def segment(tag: str, index: int, size: int) -> str:
    prefix = f"{tag}:{index:04d}:"
    if len(prefix) > size:
        raise ValueError("segment size is too small for its marker")
    return prefix.ljust(size, "x")


class Delivery:
    def __init__(self, tag: str, session: str, chunks: int, size: int):
        self.session = session
        self.size = size
        self.expected = "".join(segment(tag, index, size) for index in range(chunks))
        self.content = ""
        self.received_ns: list[int] = []
        self.error_code = ""
        self.terminal_ns = None

    def event(self, name: str, payload: dict, now: int) -> str | None:
        if payload.get("session_id") not in (None, "", self.session):
            return "wrong_session"
        if name == "chat.error":
            self.error_code = str(payload.get("code", ""))[:64]
            return "busy" if self.error_code.upper() == "BUSY" else "remote_error"
        if name == "chat.delta":
            text = payload.get("content", "")
            if not isinstance(text, str) or not self.expected.startswith(self.content + text):
                return "invalid_content"
            self.content += text
            self.received_ns.extend([now] * (len(self.content) // self.size - len(self.received_ns)))
        elif name == "chat.final":
            text = payload.get("content")
            if text not in (None, "", self.expected):
                return "invalid_content"
        elif name == "chat.processing_status" and payload.get("is_processing") is False:
            if not payload.get("idle"):
                self.terminal_ns = now
                return "ok" if self.content == self.expected else "incomplete"
        return None


@dataclass
class Sample:
    tag: str
    session: str
    target: int
    started_ns: int
    ended_ns: int
    outcome: str
    received_ns: list[int]
    error_code: str = ""
    terminal_ns: int | None = None
    user: str = ""


def distribution(values: list[float]) -> dict:
    ordered = sorted(values)
    return {
        "count": len(ordered),
        **{f"p{pct}": ordered[ceil(len(ordered) * pct / 100) - 1] if ordered else None
           for pct in (50, 95, 99)},
    }


def collect(samples: list[Sample], downstream: list[dict], start: int, end: int,
            size: int, transport: str) -> dict:
    by_tag = defaultdict(list)
    for record in downstream:
        by_tag[record["tag"]].append(record)
    timings = defaultdict(list)
    errors = Counter()
    error_codes = Counter()
    integrity = Counter()
    successes = completed = drained = window_segments = 0
    cohort = received_window = in_flight_start = in_flight_end = 0
    hard_errors = {"invalid_content", "wrong_session", "wrong_request", "wrong_target", "wrong_user",
                   "duplicate_downstream", "missing_downstream", "incomplete_downstream"}
    for records in by_tag.values():
        received_window += sum(start <= row.get("received_ns", 0) < end for row in records)
    for sample in samples:
        in_cohort = start <= sample.started_ns < end
        cohort += in_cohort
        in_flight_start += sample.started_ns < start <= sample.ended_ns
        in_flight_end += sample.started_ns < end <= sample.ended_ns
        outcome = sample.outcome
        records = by_tag.get(sample.tag, [])
        finished_ns = sample.terminal_ns or sample.ended_ns
        if any(row.get("target") != sample.target or row.get("session") != sample.session for row in records):
            outcome = "wrong_target"
        elif transport == "http" and sample.user and any(row.get("user") != sample.user for row in records):
            outcome = "wrong_user"
        elif len(records) > 1:
            outcome = "duplicate_downstream"
        elif outcome == "ok" and not records:
            outcome = "missing_downstream"
        elif outcome == "ok":
            row = records[0]
            if (row.get("transport") != transport or not row.get("complete") or not sample.received_ns or
                    len(row.get("events", [])) != len(sample.received_ns)):
                outcome = "incomplete_downstream"
            elif (row["received_ns"] < sample.started_ns or
                  any(sent > seen for sent, seen in zip(row["events"], sample.received_ns)) or
                  row["events"][0] < row["received_ns"] or
                  not row["events"][-1] <= row.get("terminal_ns", finished_ns) <= finished_ns):
                outcome = "invalid_clock"
        if outcome != "ok":
            if outcome in hard_errors:
                integrity[outcome] += 1
            if in_cohort:
                errors[outcome] += 1
                if sample.error_code:
                    error_codes[sample.error_code] += 1
            continue
        if not in_cohort:
            continue
        completed += finished_ns < end
        window_segments += sum(seen < end for seen in sample.received_ns)
        successes += 1
        drained += finished_ns >= end
        row = records[0]
        returned = [(seen - sent) / 1e6 for sent, seen in zip(row["events"], sample.received_ns)]
        forward = (row["received_ns"] - sample.started_ns) / 1e6
        timings["forward"].append(forward)
        timings["first_return"].append(returned[0])
        timings["all_returns"].extend(returned)
        timings["worst_return"].append(max(returned))
        timings["first_text"].append((sample.received_ns[0] - sample.started_ns) / 1e6)
        timings["first_text_net"].append(forward + returned[0])
        timings["completion"].append((finished_ns - sample.started_ns) / 1e6)
        timings["mock_first_wait"].append((row["events"][0] - row["received_ns"]) / 1e6)
        if row.get("terminal_ns") is not None:
            timings["mock_production"].append((row["terminal_ns"] - row["received_ns"]) / 1e6)
    seconds = (end - start) / 1e9
    return {
        "seconds": seconds, "sent": cohort, "successes": successes, "drained": drained,
        "errors": dict(errors), "error_codes": dict(error_codes), "integrity_errors": dict(integrity),
        "failure_ratio": (cohort - successes) / cohort if cohort else 1.0,
        "in_flight_at_start": in_flight_start, "in_flight_at_end": in_flight_end,
        "injected_req_s": cohort / seconds,
        "completed_req_s": completed / seconds, "completed_in_window": completed,
        "downstream_req_s": received_window / seconds,
        "delivered_segments_s": window_segments / seconds,
        "delivered_bytes_s": window_segments * size / seconds,
        "latency_ms": {name: distribution(values) for name, values in timings.items()},
    }


def compare(baseline: dict, candidate: dict, *, throughput_drop_pct: float | None = None,
            latency_growth_pct: float | None = None, latency_growth_ms: float = 0.0,
            max_failure_ratio: float | None = None) -> dict:
    if (not isinstance(baseline, dict) or not isinstance(candidate, dict) or
            not baseline.get("valid") or not candidate.get("valid") or
            baseline.get("schema_version") != 1 or candidate.get("schema_version") != 1 or
            not isinstance(baseline.get("config"), dict) or not isinstance(candidate.get("config"), dict)):
        raise ValueError("invalid or incompatible report")
    if baseline.get("dirty_worktree") is not False or candidate.get("dirty_worktree") is not False:
        raise ValueError("compare requires a clean worktree on both sides")
    if baseline["config"] != candidate["config"]:
        changed = sorted(key for key in baseline["config"].keys() | candidate["config"].keys()
                         if key not in baseline["config"] or key not in candidate["config"] or
                         baseline["config"][key] != candidate["config"][key])
        raise ValueError(f"incompatible configuration: {', '.join(changed)}")
    if baseline["config"].get("profile") in ("quick", "capacity"):
        raise ValueError("compare requires two baseline runs")
    before, after = baseline["metrics"], candidate["metrics"]
    old, new = before["completed_req_s"], after["completed_req_s"]
    if isinstance(old, bool) or not isinstance(old, (int, float)) or not 0 < old < float("inf"):
        raise ValueError("baseline completed_req_s must be a positive finite number; not comparable")
    throughput = (new - old) / old * 100
    result = {"baseline_revision": baseline.get("revision"), "candidate_revision": candidate.get("revision"),
              "throughput_change_pct": throughput,
              "failure_change_pp": (after["failure_ratio"] - before["failure_ratio"]) * 100,
              "latency_changes": {}, "regressions": []}
    if throughput_drop_pct is not None and throughput < -throughput_drop_pct:
        result["regressions"].append("throughput")
    if max_failure_ratio is not None and after["failure_ratio"] > max_failure_ratio:
        result["regressions"].append("failure_ratio")
    for name in ("forward", "first_return", "first_text", "first_text_net", "completion"):
        old_stats = before["latency_ms"].get(name, {})
        new_stats = after["latency_ms"].get(name, {})
        old, new = old_stats.get("p95"), new_stats.get("p95")
        if old is None or new is None:
            continue
        change = new - old
        pct = change / old * 100 if old else None
        enough = min(old_stats["count"], new_stats["count"]) >= 1000
        result["latency_changes"][name] = {"ms": change, "pct": pct, "enough_samples": enough}
        if (enough and pct is not None and latency_growth_pct is not None and
                pct > latency_growth_pct and change > latency_growth_ms):
            result["regressions"].append(name)
    return result
