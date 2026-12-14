from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import pytest

from agent_gateway.common import fd_limits


class _RecordingLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str]] = []

    def debug(self, message: str, *args: object) -> None:
        self.records.append(("debug", message % args))

    def info(self, message: str, *args: object) -> None:
        self.records.append(("info", message % args))

    def warning(self, message: str, *args: object) -> None:
        self.records.append(("warning", message % args))

    def exception(self, message: str, *args: object) -> None:
        self.records.append(("exception", message % args))


@pytest.fixture
def fake_resource(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    resource = SimpleNamespace(
        RLIMIT_NOFILE=7, RLIM_INFINITY=-1, limits=(1024, 524288), calls=[], fail=None,
    )

    def getrlimit(kind: int) -> tuple[int, int]:
        assert kind == resource.RLIMIT_NOFILE
        return resource.limits

    def setrlimit(kind: int, limits: tuple[int, int]) -> None:
        assert kind == resource.RLIMIT_NOFILE
        if resource.fail is not None:
            raise resource.fail
        resource.calls.append(limits)
        resource.limits = limits

    resource.getrlimit = getrlimit
    resource.setrlimit = setrlimit
    monkeypatch.setitem(sys.modules, "resource", resource)
    return resource


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> _RecordingLogger:
    recorder = _RecordingLogger()
    monkeypatch.setattr(fd_limits, "logger", recorder)
    return recorder


def test_raise_nofile_soft_limit_raises_soft_to_hard(fake_resource: SimpleNamespace) -> None:
    result = fd_limits.raise_nofile_soft_limit()

    assert result == fd_limits.NofileLimit(soft=524288, hard=524288, previous_soft=1024)
    assert fake_resource.calls == [(524288, 524288)]


def test_raise_nofile_soft_limit_keeps_limit_already_at_hard(fake_resource: SimpleNamespace) -> None:
    fake_resource.limits = (4096, 4096)

    result = fd_limits.raise_nofile_soft_limit()

    assert result == fd_limits.NofileLimit(soft=4096, hard=4096)
    assert fake_resource.calls == []


def test_raise_nofile_soft_limit_targets_kernel_ceiling_for_unlimited_hard(
    fake_resource: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_resource.limits = (1024, fake_resource.RLIM_INFINITY)
    monkeypatch.setattr(fd_limits, "_kernel_nofile_ceiling", lambda: 1048576)

    result = fd_limits.raise_nofile_soft_limit()

    assert result == fd_limits.NofileLimit(soft=1048576, hard=-1, previous_soft=1024)
    assert fake_resource.calls == [(1048576, -1)]


def test_kernel_nofile_ceiling_falls_back_when_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_open(*args: object, **kwargs: object) -> None:
        raise OSError("no procfs")

    # ``open`` is a builtin, not a module attribute; shadow it inside the module only.
    monkeypatch.setattr(fd_limits, "open", fail_open, raising=False)

    assert fd_limits._kernel_nofile_ceiling() == fd_limits._FINITE_NOFILE_CEILING


@pytest.mark.parametrize("error", [PermissionError("not allowed"), RuntimeError("unexpected")])
def test_raise_nofile_soft_limit_reports_failure_instead_of_raising(
    fake_resource: SimpleNamespace, error: Exception,
) -> None:
    fake_resource.fail = error

    result = fd_limits.raise_nofile_soft_limit()

    assert result is not None
    assert (result.soft, result.hard, result.previous_soft) == (1024, 524288, None)
    assert result.error is not None and type(error).__name__ in result.error


def test_raise_nofile_soft_limit_is_none_without_resource(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "resource", None)

    assert fd_limits.raise_nofile_soft_limit() is None


def test_log_nofile_limit_reports_effective_limits(
    log: _RecordingLogger, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fd_limits, "count_open_fds", lambda: 37)

    fd_limits.log_nofile_limit(fd_limits.NofileLimit(soft=524288, hard=524288, previous_soft=1024))

    assert log.records == [(
        "info",
        "[App] fd limit: RLIMIT_NOFILE soft=524288 hard=524288 used=37 raised_from=1024",
    )]


def test_log_nofile_limit_warns_when_raise_failed(
    log: _RecordingLogger, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fd_limits, "count_open_fds", lambda: 37)

    fd_limits.log_nofile_limit(
        fd_limits.NofileLimit(soft=1024, hard=524288, error="PermissionError('x')"),
    )

    assert len(log.records) == 1
    level, message = log.records[0]
    assert level == "warning"
    assert message == (
        "[App] fd limit: RLIMIT_NOFILE soft=1024 hard=524288 used=37 "
        "raise_failed=PermissionError('x')"
    )


def test_log_nofile_limit_skips_unsupported_platform(log: _RecordingLogger) -> None:
    fd_limits.log_nofile_limit(None)

    assert [level for level, _ in log.records] == ["debug"]


@pytest.mark.skipif(fd_limits.count_open_fds() is None, reason="no fd table on this platform")
def test_fd_usage_counts_the_process_fd_table() -> None:
    usage = fd_limits.fd_usage()

    assert usage is not None
    assert usage.used > 0
    # A negative soft limit means unlimited, and usage may sit exactly at a finite one.
    assert usage.soft < 0 or usage.soft >= usage.used


def test_fd_pressure_monitor_warns_once_per_crossing(
    log: _RecordingLogger, monkeypatch: pytest.MonkeyPatch,
) -> None:
    usage = fd_limits.FdUsage(used=10, soft=1000)
    monkeypatch.setattr(fd_limits, "fd_usage", lambda: usage)
    monitor = fd_limits.FdPressureMonitor()

    assert monitor.check() is False
    usage = fd_limits.FdUsage(used=801, soft=1000)
    assert monitor.check() is True
    assert monitor.check() is True
    usage = fd_limits.FdUsage(used=800, soft=1000)
    assert monitor.check() is False
    usage = fd_limits.FdUsage(used=950, soft=1000)
    assert monitor.check() is True

    assert [level for level, _ in log.records] == ["warning", "info", "warning"]
    assert "used=801 soft=1000 used_pct=80.1% threshold_pct=80%" in log.records[0][1]


def test_fd_pressure_monitor_ignores_unavailable_usage(
    log: _RecordingLogger, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fd_limits, "fd_usage", lambda: None)

    assert fd_limits.FdPressureMonitor().check() is None
    assert log.records == []


def test_fd_pressure_monitor_ignores_unlimited_soft_limit(
    log: _RecordingLogger, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fd_limits, "fd_usage", lambda: fd_limits.FdUsage(used=10, soft=-1))

    assert fd_limits.FdPressureMonitor().check() is False
    assert log.records == []


async def test_fd_pressure_monitor_run_checks_until_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    monitor = fd_limits.FdPressureMonitor(interval_seconds=0)
    calls: list[int] = []
    monkeypatch.setattr(monitor, "check", lambda: calls.append(1))

    task = asyncio.ensure_future(monitor.run())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(calls) >= 2


async def test_fd_pressure_monitor_run_survives_check_failure(
    log: _RecordingLogger, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor = fd_limits.FdPressureMonitor(interval_seconds=0)
    calls: list[int] = []

    def failing_check() -> None:
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(monitor, "check", failing_check)

    task = asyncio.ensure_future(monitor.run())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(calls) >= 2
    assert log.records[0] == ("exception", "[App] fd usage check failed")
