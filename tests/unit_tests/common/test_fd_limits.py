# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for file-descriptor budget, classification, and pressure control."""

from __future__ import annotations

import asyncio
import errno
import sys
from types import SimpleNamespace

import pytest

from agent_gateway.common import fd_limits
from agent_gateway.common.fd_limits import (
    DEFAULT_NOFILE_TARGET,
    FdPressureController,
    FdPressureMonitor,
    FdUsage,
    NofileLimit,
    classify_open_fds,
    count_open_fds,
    fd_usage,
    is_fd_admission_rejected,
    is_fd_exhaustion_error,
    is_fd_pressure_active,
    log_nofile_limit,
    raise_nofile_soft_limit,
    record_fd_exhaustion,
    reset_fd_pressure_state,
    resolve_nofile_target,
    should_admit_background_work,
)


@pytest.fixture(autouse=True)
def _clean_fd_pressure_state():
    reset_fd_pressure_state()
    yield
    reset_fd_pressure_state()


def _install_fake_resource(
    monkeypatch,
    *,
    soft: int,
    hard: int,
    rlim_infinity: int = -1,
    get_exc: Exception | None = None,
    set_exc: Exception | None = None,
):
    calls: list[tuple[int, tuple[int, int]]] = []

    def fake_getrlimit(which: int) -> tuple[int, int]:
        assert which == 7
        if get_exc is not None:
            raise get_exc
        return soft, hard

    def fake_setrlimit(which: int, limits: tuple[int, int]) -> None:
        calls.append((which, limits))
        if set_exc is not None:
            raise set_exc

    fake_mod = SimpleNamespace(
        RLIMIT_NOFILE=7,
        RLIM_INFINITY=rlim_infinity,
        getrlimit=fake_getrlimit,
        setrlimit=fake_setrlimit,
    )
    monkeypatch.setitem(sys.modules, "resource", fake_mod)
    return calls


def test_raise_nofile_soft_limit_bounds_default_to_65536(monkeypatch) -> None:
    monkeypatch.delenv("AGENT_GATEWAY_NOFILE_LIMIT", raising=False)
    monkeypatch.delenv("AGENTOS_NOFILE_LIMIT", raising=False)
    calls = _install_fake_resource(monkeypatch, soft=1024, hard=524288)

    result = raise_nofile_soft_limit()

    assert result == NofileLimit(
        soft=DEFAULT_NOFILE_TARGET,
        hard=524288,
        previous_soft=1024,
        target=DEFAULT_NOFILE_TARGET,
    )
    assert calls == [(7, (DEFAULT_NOFILE_TARGET, 524288))]


@pytest.mark.parametrize(
    ("env_name", "env_val", "hard", "expected_soft"),
    [
        ("AGENT_GATEWAY_NOFILE_LIMIT", "32768", 524288, 32768),
        ("AGENTOS_NOFILE_LIMIT", "131072", 524288, 131072),
        ("AGENT_GATEWAY_NOFILE_LIMIT", "131072", 65536, 65536),
    ],
)
def test_raise_nofile_soft_limit_respects_env_and_hard_cap(
    monkeypatch,
    env_name: str,
    env_val: str,
    hard: int,
    expected_soft: int,
) -> None:
    monkeypatch.delenv("AGENT_GATEWAY_NOFILE_LIMIT", raising=False)
    monkeypatch.delenv("AGENTOS_NOFILE_LIMIT", raising=False)
    monkeypatch.setenv(env_name, env_val)
    calls = _install_fake_resource(monkeypatch, soft=1024, hard=hard)

    result = raise_nofile_soft_limit()

    assert result is not None
    assert result.soft == expected_soft
    assert result.previous_soft == 1024
    assert calls == [(7, (expected_soft, hard))]


def test_resolve_nofile_target_ignores_invalid_env_and_falls_back(monkeypatch) -> None:
    monkeypatch.setenv("AGENT_GATEWAY_NOFILE_LIMIT", "not-an-int")
    monkeypatch.setenv("AGENTOS_NOFILE_LIMIT", "-10")
    assert resolve_nofile_target() == DEFAULT_NOFILE_TARGET
    assert resolve_nofile_target(512) == 1024


def test_raise_nofile_soft_limit_preserves_higher_inherited_soft(monkeypatch) -> None:
    monkeypatch.delenv("AGENT_GATEWAY_NOFILE_LIMIT", raising=False)
    monkeypatch.delenv("AGENTOS_NOFILE_LIMIT", raising=False)
    calls = _install_fake_resource(monkeypatch, soft=131072, hard=524288)

    result = raise_nofile_soft_limit()

    assert result == NofileLimit(
        soft=131072,
        hard=524288,
        previous_soft=None,
        target=DEFAULT_NOFILE_TARGET,
    )
    assert calls == []


def test_raise_nofile_soft_limit_uses_kernel_ceiling_for_infinity(monkeypatch) -> None:
    monkeypatch.delenv("AGENT_GATEWAY_NOFILE_LIMIT", raising=False)
    monkeypatch.setenv("AGENTOS_NOFILE_LIMIT", "100000")
    monkeypatch.setattr(fd_limits, "_kernel_nofile_ceiling", lambda: 80000)
    calls = _install_fake_resource(
        monkeypatch,
        soft=1024,
        hard=-1,
        rlim_infinity=-1,
    )

    result = raise_nofile_soft_limit()

    assert result == NofileLimit(
        soft=80000,
        hard=-1,
        previous_soft=1024,
        target=80000,
    )
    assert calls == [(7, (80000, -1))]


def test_raise_nofile_soft_limit_reports_errors_and_missing_resource(monkeypatch) -> None:
    _install_fake_resource(
        monkeypatch,
        soft=1024,
        hard=65536,
        set_exc=ValueError("rejected by kernel"),
    )
    failed = raise_nofile_soft_limit()
    assert failed is not None
    assert failed.soft == 1024
    assert failed.error is not None and "rejected by kernel" in failed.error
    log_nofile_limit(failed)
    log_nofile_limit(NofileLimit(soft=65536, hard=524288, previous_soft=1024, target=65536))

    monkeypatch.setitem(sys.modules, "resource", None)
    assert raise_nofile_soft_limit() is None
    log_nofile_limit(None)


def test_classify_open_fds_buckets_targets_and_tolerates_closed_entries(
    monkeypatch,
) -> None:
    entries = ["0", "1", "2", "3", "4", "5", "6", "7"]
    links = {
        "/proc/self/fd/0": "/dev/null",
        "/proc/self/fd/1": "pipe:[101]",
        "/proc/self/fd/2": "socket:[202]",
        "/proc/self/fd/3": "socket:[203]",
        "/proc/self/fd/4": "anon_inode:[eventpoll]",
        "/proc/self/fd/5": "/var/log/gateway.log",
        "/proc/self/fd/7": "net:[4026531992]",
    }

    monkeypatch.setattr(
        fd_limits.os,
        "listdir",
        lambda path: entries if path == "/proc/self/fd" else (_ for _ in ()).throw(FileNotFoundError(path)),
    )

    def fake_readlink(path: str) -> str:
        if path not in links:
            raise FileNotFoundError(path)
        return links[path]

    monkeypatch.setattr(fd_limits.os, "readlink", fake_readlink)

    classified = classify_open_fds(max_entries=7)

    assert classified is not None
    assert classified.total == 8
    assert classified.truncated is True
    assert classified.by_kind == {
        "socket": 2,
        "pipe": 1,
        "anon_inode:eventpoll": 1,
        "device": 1,
        "file": 1,
    }
    summary = classified.format_summary()
    assert summary.startswith("socket=2,")
    assert "truncated=yes" in summary
    assert count_open_fds() == 8

    _install_fake_resource(monkeypatch, soft=100, hard=200)
    usage = fd_usage()
    assert usage == FdUsage(used=8, soft=100)
    assert usage.ratio == pytest.approx(0.08)


def test_is_fd_exhaustion_error_detects_direct_and_chained_emfile_enfile() -> None:
    assert not is_fd_exhaustion_error(None)
    assert not is_fd_exhaustion_error(OSError(errno.ECONNRESET, "Connection reset"))
    assert is_fd_exhaustion_error(OSError(errno.EMFILE, "Too many open files"))
    assert is_fd_exhaustion_error(OSError(errno.ENFILE, "File table overflow"))

    cause_wrapped = RuntimeError("http transport failed")
    cause_wrapped.__cause__ = OSError(errno.EMFILE, "Too many open files")
    assert is_fd_exhaustion_error(cause_wrapped)

    try:
        try:
            raise OSError(errno.ENFILE, "File table overflow")
        except OSError:
            raise ValueError("context failure")
    except ValueError as context_wrapped:
        assert is_fd_exhaustion_error(context_wrapped)

    class _AiohttpLikeConnectorError(Exception):
        def __init__(self, os_error: OSError) -> None:
            super().__init__("Cannot connect")
            self.os_error = os_error

    assert is_fd_exhaustion_error(
        _AiohttpLikeConnectorError(OSError(errno.EMFILE, "Too many open files"))
    )


def test_fd_pressure_controller_hysteresis_and_emfile_tripwire(monkeypatch) -> None:
    now = [100.0]
    controller = FdPressureController(
        warn_threshold=0.80,
        critical_threshold=0.90,
        recovery_threshold=0.70,
        cooldown_seconds=15.0,
        clock=lambda: now[0],
    )
    monkeypatch.setattr(fd_limits, "classify_open_fds", lambda: None)

    assert controller.evaluate(FdUsage(used=75, soft=100)) is False
    assert not controller.is_pressure_active()
    assert not controller.is_critical_pressure()

    # Cross warn (80%) -> elevated=True, critical=False
    assert controller.evaluate(FdUsage(used=85, soft=100)) is True
    assert controller.is_pressure_active()
    assert not controller.is_critical_pressure()

    # Drop to 75% (still above 70% recovery) -> stays elevated due to hysteresis
    assert controller.evaluate(FdUsage(used=75, soft=100)) is True
    assert controller.is_pressure_active()

    # Cross critical (90%) -> critical=True
    assert controller.evaluate(FdUsage(used=95, soft=100)) is True
    assert controller.is_critical_pressure()

    # Drop to 85% -> critical remains latched until recovery_threshold, or drops to elevated:
    # verify elevated remains True until <= 70%.
    assert controller.evaluate(FdUsage(used=85, soft=100)) is True
    assert controller.is_pressure_active()
    assert controller.is_critical_pressure()

    # Drop to 70% -> fully recovered
    assert controller.evaluate(FdUsage(used=70, soft=100)) is False
    assert not controller.is_pressure_active()
    assert not controller.is_critical_pressure()

    # Non-EMFILE error is ignored by record_exhaustion
    assert not controller.record_exhaustion(OSError(errno.EPIPE, "Broken pipe"))
    assert not controller.is_pressure_active()

    # EMFILE trips critical immediately even before next poll
    assert controller.record_exhaustion(
        OSError(errno.EMFILE, "Too many open files"),
        source="unit.test",
    )
    assert controller.is_pressure_active()
    assert controller.is_critical_pressure()

    # During 15s cooldown, low usage poll keeps critical latched
    now[0] = 110.0
    assert controller.evaluate(FdUsage(used=20, soft=100)) is True
    assert controller.is_critical_pressure()

    # After cooldown expires, low usage poll clears pressure
    now[0] = 116.0
    assert controller.evaluate(FdUsage(used=20, soft=100)) is False
    assert not controller.is_pressure_active()
    assert not controller.is_critical_pressure()


def test_process_wide_admission_helpers_respect_agentos_profile(monkeypatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    record_fd_exhaustion(OSError(errno.EMFILE, "Too many open files"), source="test")

    assert is_fd_pressure_active()
    assert not should_admit_background_work()
    # Personal/non-AgentOS runtime does not shed northbound requests via AgentOS gate
    assert not is_fd_admission_rejected()

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    assert is_fd_admission_rejected()


@pytest.mark.asyncio
async def test_fd_pressure_monitor_samples_immediately_and_periodically(
    monkeypatch,
) -> None:
    samples = [
        FdUsage(used=85, soft=100),
        FdUsage(used=60, soft=100),
    ]
    calls = 0

    def fake_fd_usage() -> FdUsage:
        nonlocal calls
        idx = min(calls, len(samples) - 1)
        calls += 1
        return samples[idx]

    monkeypatch.setattr(fd_limits, "fd_usage", fake_fd_usage)
    monkeypatch.setattr(fd_limits, "classify_open_fds", lambda: None)

    controller = FdPressureController()
    monitor = FdPressureMonitor(interval_seconds=0.02, controller=controller)
    task = asyncio.create_task(monitor.run())
    try:
        await asyncio.sleep(0.06)
        assert calls >= 2
        assert not controller.is_pressure_active()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
