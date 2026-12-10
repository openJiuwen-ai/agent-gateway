# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Command line and reporting for the Gateway forwarding benchmark."""

import argparse
import asyncio
import json
import math
import platform
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from time import monotonic_ns

import psutil

from .local import ROOT, local_run
from .measure import collect, compare
from .runner import run_load
from .wire import Clients, Lane


def fixture_digest():
    digest = sha256()
    package = Path(__file__).resolve().parent
    modules = [package / name for name in ("cli.py", "local.py", "measure.py", "mock.py", "runner.py", "wire.py")]
    for path in (*modules, package.parent / "perf.py"):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def worktree_dirty(status: str) -> bool:
    return any(not line.startswith("?? ") or line.endswith(".py") for line in status.splitlines())


def parser():
    commands = argparse.ArgumentParser(description=__doc__)
    subcommands = commands.add_subparsers(dest="command", required=True)
    run = subcommands.add_parser("run")
    run.add_argument("--scenario", choices=("personal", "enterprise", "agentos"), required=True)
    run.add_argument("--profile", choices=("quick", "baseline", "capacity"), default="quick")
    run.add_argument("--load-model", choices=("open", "closed"))
    for name in ("rate", "seconds", "warmup", "timeout", "interval-ms", "first-delay-ms", "max-p95-ms",
                 "max-failure-ratio", "max-drain-ratio"):
        run.add_argument(f"--{name}", type=float)
    for name in ("concurrency", "max-in-flight", "connections", "sessions", "http-max-connections", "users", "min-successes",
                 "chunks", "chunk-size", "request-size"):
        run.add_argument(f"--{name}", type=int)
    run.add_argument("--rates", nargs="+", type=float)
    run.add_argument("--output", type=Path)
    comparison = subcommands.add_parser("compare")
    comparison.add_argument("baseline", type=Path)
    comparison.add_argument("candidate", type=Path)
    comparison.add_argument("--throughput-drop-pct", type=float)
    comparison.add_argument("--latency-growth-pct", type=float)
    comparison.add_argument("--latency-growth-ms", type=float, default=0.0)
    comparison.add_argument("--max-failure-ratio", type=float)
    return commands


def configure(args):
    quick = args.profile == "quick"
    capacity = args.profile == "capacity"
    args.load_model = args.load_model or ("closed" if args.concurrency is not None or quick else "open")
    enterprise = args.scenario == "enterprise"
    multiuser = args.scenario != "personal"
    if args.load_model == "closed" and (args.rate is not None or args.max_in_flight is not None):
        raise ValueError("closed loop accepts --concurrency, not --rate or --max-in-flight")
    if args.load_model == "open" and args.concurrency is not None:
        raise ValueError("open loop accepts --rate and --max-in-flight, not --concurrency")
    if capacity and (args.load_model != "open" or args.rate is not None or not args.rates or args.max_p95_ms is None):
        raise ValueError("capacity requires open loop, increasing --rates and an explicit --max-p95-ms")
    if not capacity and args.rates is not None:
        raise ValueError("--rates is only accepted for capacity")
    if quick and (args.load_model != "closed" or args.concurrency not in (None, 2)):
        raise ValueError("quick always verifies two concurrent requests")
    if not enterprise and args.http_max_connections is not None:
        raise ValueError("--http-max-connections applies to enterprise only")
    if enterprise and args.connections is not None:
        raise ValueError("enterprise uses --sessions and --http-max-connections, not --connections")
    if not enterprise and args.sessions is not None:
        raise ValueError("WebSocket uses --connections, one session per connection")
    if not capacity and args.min_successes is not None:
        raise ValueError("--min-successes applies to capacity only")
    defaults = {"concurrency": 2 if quick else 8, "max_in_flight": 16, "rate": 20.0,
                "seconds": 60.0, "warmup": 15.0, "timeout": 5.0, "interval_ms": 4.0 if quick else 2.0,
                "first_delay_ms": 0.0, "max_failure_ratio": 0.0, "max_drain_ratio": 0.05,
                "chunks": 8, "chunk_size": 256, "request_size": 1024, "users": 2 if multiuser else 1,
                "min_successes": 1000}
    for key, value in defaults.items():
        if getattr(args, key) is None:
            setattr(args, key, value)
    args.limit = args.concurrency if args.load_model == "closed" else args.max_in_flight
    key = "sessions" if enterprise else "connections"
    lanes = getattr(args, key)
    args.lanes = max(args.limit, args.users) if lanes is None else lanes
    if enterprise and args.http_max_connections is None:
        args.http_max_connections = args.limit
    if args.http_max_connections is None:
        args.http_max_connections = 0
    checks = {
        "seconds": (0.01, 3600), "warmup": (0, 3600), "timeout": (0.01, 120),
        "interval_ms": (0, 60000), "first_delay_ms": (0, 60000), "rate": (0.01, 100000),
        "max_failure_ratio": (0, 1), "max_drain_ratio": (0, 1), "chunks": (1, 1000),
        "chunk_size": (40, 65536), "request_size": (40, 65536), "users": (2 if multiuser else 1, args.lanes),
        "limit": (1, 512), "lanes": (args.limit, 512), "min_successes": (1, 2_000_000),
        "http_max_connections": (args.limit if enterprise else 0, 512),
    }
    if args.max_p95_ms is not None:
        checks["max_p95_ms"] = (0.001, 120000)
    for key, (floor, ceiling) in checks.items():
        if not floor <= getattr(args, key) <= ceiling:
            raise ValueError(f"{key} must be between {floor} and {ceiling}")
    rates = args.rates or [args.rate if args.load_model == "open" else 0]
    if any(not 0 <= rate <= 100000 for rate in rates) or (args.rates and
            (not 1 <= len(rates) <= 20 or not all(rate > 0 for rate in rates) or rates != sorted(set(rates)))):
        raise ValueError("capacity rates must be distinct, positive, and increasing (max 20 stages)")
    if capacity and math.ceil(rates[0] * args.seconds) < args.min_successes:
        raise ValueError("the first capacity stage cannot reach --min-successes; increase --seconds or --rates")
    if (args.seconds + args.warmup) * max(rates) * args.chunks > 2_000_000:
        raise ValueError("planned load exceeds the in-memory sample budget; shorten the window or reduce load")
    if args.chunk_size * args.chunks > 1024 * 1024:
        raise ValueError("response payload must not exceed 1 MiB")
    if quick and args.max_p95_ms is not None:
        raise ValueError("quick has no latency gate")
    return rates


def lanes_for(args):
    return [Lane(f"perf-session-{index}", f"perf-user-{index % args.users}",
                 index % args.users if args.scenario == "agentos" else 0,
                 f"perf-user-{index % args.users}" if args.scenario == "enterprise" else "")
            for index in range(args.lanes)]


async def exercise(args, gateway, gateway_pid, mock_pid, rate):
    http = args.scenario == "enterprise"
    url = f"{gateway}/api/v1/chat/completions" if http else f"{gateway.replace('http:', 'ws:', 1)}/ws"
    lanes = lanes_for(args)
    processes = {"gateway": psutil.Process(gateway_pid), "mock": psutil.Process(mock_pid), "injector": psutil.Process()}
    async with Clients(url, lanes, http_connections=args.http_max_connections, timeout=args.timeout) as clients:
        await clients.prepare()

        async def send(lane, tag):
            return await clients.send(lane, tag, args.request_size, args.chunks, args.chunk_size)

        probe = await send(lanes[0], "probe-single")
        if probe.outcome != "ok":
            raise RuntimeError(f"single-stream probe failed: {probe.outcome} {probe.error_code}".rstrip())
        prepared = []
        for offset in range(0, len(lanes), args.limit):
            prepared.extend(await asyncio.gather(*(send(lane, f"probe-lane-{index}") for index, lane in
                                                    enumerate(lanes[offset:offset + args.limit], offset))))
        if any(sample.outcome != "ok" for sample in prepared):
            raise RuntimeError(f"session probes failed: {[sample.outcome for sample in prepared if sample.outcome != 'ok']}")
        if args.profile == "quick":
            start = min(sample.started_ns for sample in prepared)
            end = max(sample.ended_ns for sample in prepared) + 1
            overlap = min(sample.ended_ns for sample in prepared[:2]) > max(
                sample.started_ns for sample in prepared[:2])
            return [probe, *prepared], start, end, {"quick_overlap": overlap}, {}

        def capture():
            resource = {}
            for name, process in processes.items():
                cpu = process.cpu_times()
                resource[name] = (cpu.user + cpu.system, process.memory_info().rss)
            return resource

        batch = await run_load(lanes, send, warmup=args.warmup, seconds=args.seconds, limit=args.limit, rate=rate,
                               snapshot=capture, sample_limit=2_000_000 // args.chunks)
        before, after = batch.resources
        resources = {name: {"cpu_seconds": after[name][0] - before[name][0], "rss_bytes_at_end": after[name][1]}
                     for name in processes}
        return [probe, *prepared, *batch.samples], batch.start, batch.end, batch.load, resources


async def stage(args, rate):
    result, records = await local_run(args, lambda *fixture: exercise(args, *fixture, rate))
    samples, start, end, load, resources = result
    transport = "http" if args.scenario == "enterprise" else "ws"
    rows = [row for row in records if "tag" in row]
    metrics = collect(samples, rows, start, end, args.chunk_size, transport)
    probes = [sample for sample in samples if sample.tag.startswith("probe-")]
    probe_metrics = collect(probes, rows, min(sample.started_ns for sample in probes),
                            max(sample.ended_ns for sample in probes) + 1, args.chunk_size, transport)
    invalid = []
    if any("mock_error" in row for row in records):
        invalid.append("mock_error")
    if args.scenario == "agentos":
        connections = [row for row in records if "adx_connection_ns" in row]
        targets = {row["target"] for row in connections if row["adx_connection_ns"] <= start}
        if targets != set(range(args.users)) or any(start < row["adx_connection_ns"] < end for row in connections):
            invalid.append("agentos_targets_not_prewarmed_or_reconnected")
    if probe_metrics["errors"]:
        invalid.append(f"probe_integrity: {probe_metrics['errors']}")
    if args.profile == "quick" and not load["quick_overlap"]:
        invalid.append("no_concurrent_streams")
    if load.get("injector_lag", 0) > (load.get("planned") or 0) * 0.01:
        invalid.append("injector_lag")
    if metrics["errors"].get("invalid_clock"):
        invalid.append("invalid_clock")
    if load.get("sample_limit_reached"):
        invalid.append("sample_budget")
    metrics["delivery_failure_ratio"] = metrics["failure_ratio"]
    if load.get("planned"):
        load["planned_req_s"] = load["planned"] / metrics["seconds"]
        load["unaccounted"] = load["planned"] - metrics["sent"] - sum(
            load[key] for key in ("in_flight_limit", "injector_lag", "no_session"))
        if load["unaccounted"]:
            invalid.append("arrival_accounting")
        metrics["failure_ratio"] = (load["planned"] - metrics["successes"]) / load["planned"]
    if "gateway" in resources:
        gateway_resource = resources["gateway"]
        gateway_resource["cpu_s_per_1k_success"] = (gateway_resource["cpu_seconds"] * 1000 /
                                                    metrics["completed_in_window"]
                                                    if metrics["completed_in_window"] else None)
    failures = []
    if metrics["integrity_errors"]:
        failures.append("stream_integrity")
    if metrics["failure_ratio"] > args.max_failure_ratio:
        failures.append("failure_budget")
    p95 = metrics["latency_ms"].get("completion", {}).get("p95")
    if args.max_p95_ms is not None and (p95 is None or p95 > args.max_p95_ms):
        failures.append("completion_p95")
    if args.profile == "capacity" and metrics["drained"] / max(1, metrics["sent"]) > args.max_drain_ratio:
        failures.append("drain_budget")
    if args.profile == "capacity" and metrics["successes"] < args.min_successes:
        failures.append("insufficient_success_samples")
    if args.profile == "capacity" and metrics["in_flight_at_end"] - metrics["in_flight_at_start"] > max(
            1, math.ceil(metrics["sent"] * args.max_drain_ratio)):
        failures.append("backlog_growth")
    host = {"system": platform.platform(), "arch": platform.machine(), "cpu": platform.processor(),
            "logical_cpus": psutil.cpu_count(), "memory_bytes": psutil.virtual_memory().total}
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False)
    status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT,
                            capture_output=True, text=True, check=False)
    dirty = worktree_dirty(status.stdout) if status.returncode == 0 else None
    config = {name: getattr(args, name) for name in ("scenario", "profile", "load_model", "lanes", "users", "limit",
              "http_max_connections", "timeout", "request_size", "chunks", "chunk_size", "interval_ms",
              "first_delay_ms", "seconds", "warmup")}
    config.update(rate=rate, ingress="POST /api/v1/chat/completions" if transport == "http" else "WS /ws",
                  southbound={"personal": "fixed-ws", "enterprise": "runtime-http-sse", "agentos": "adx-ws"}[args.scenario],
                  fixture_version=1, fixture_sha256=fixture_digest(), python=platform.python_version(), host=host,
                  clock="local-monotonic-ns",
                  tls=False, ws_compression=False, gateway_logging="repository-default", trace="repository-default",
                  targets=args.users if args.scenario == "agentos" else 1,
                  auth={"personal": "local", "enterprise": "platform-session+instance+agent", "agentos": "local"}[args.scenario])
    return {"schema_version": 1, "revision": revision.stdout.strip() or None,
            "dirty_worktree": dirty,
            "config": config, "metrics": metrics, "load": load, "resources": resources,
            "valid": not invalid, "invalid_reasons": invalid, "failed_gates": failures,
            "gates": {"max_p95_ms": args.max_p95_ms, "max_failure_ratio": args.max_failure_ratio,
                      "max_drain_ratio": args.max_drain_ratio if args.profile == "capacity" else None,
                      "min_successes": args.min_successes if args.profile == "capacity" else None}}


async def run(args):
    rates = configure(args)
    reports = []
    for rate in rates:
        report = await stage(args, rate)
        reports.append(report)
        if not report["valid"] or report["failed_gates"]:
            break
    if args.profile != "capacity":
        result = reports[0]
        return result, 2 if not result["valid"] else int(bool(result["failed_gates"]))
    sustainable = None
    for report in reports:
        if not report["valid"] or report["failed_gates"]:
            break
        sustainable = report["config"]["rate"]
    valid = all(report["valid"] for report in reports)
    chosen = next((report for report in reports if report["config"]["rate"] == sustainable), None)
    return {"schema_version": 1, "stages": reports, "sustainable_rate": sustainable, "valid": valid,
            "sustainable_goodput_req_s": chosen["metrics"]["completed_req_s"] if chosen else None,
            "lower_bound_only": valid and sustainable == rates[-1]}, (
        2 if not valid else int(sustainable is None or "stream_integrity" in reports[-1]["failed_gates"]))


def main(argv=None):
    command = parser()
    args = command.parse_args(argv)
    try:
        if args.command == "run":
            report, code = asyncio.run(run(args))
        else:
            for name in ("throughput_drop_pct", "latency_growth_pct", "latency_growth_ms", "max_failure_ratio"):
                value = getattr(args, name)
                if value is not None and (not math.isfinite(value) or value < 0 or
                                          (name == "max_failure_ratio" and value > 1)):
                    raise ValueError(f"invalid comparison threshold: {name}")
            report = compare(json.loads(args.baseline.read_text()), json.loads(args.candidate.read_text()),
                             throughput_drop_pct=args.throughput_drop_pct, latency_growth_pct=args.latency_growth_pct,
                             latency_growth_ms=args.latency_growth_ms, max_failure_ratio=args.max_failure_ratio)
            code = int(bool(report["regressions"]))
        formatted = json.dumps(report, indent=2, allow_nan=False) + "\n"
        if getattr(args, "output", None):
            args.output.write_text(formatted)
        else:
            sys.stdout.write(formatted)
        return code
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
        print(f"perf: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
