# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""File-descriptor budget, classification, and runtime pressure control.

AgentOS appliance units typically start the Gateway with ``RLIMIT_NOFILE``
soft=1024 and hard=524288. Leaving soft at 1024 causes premature ``EMFILE``
failures, while blindly raising soft to 524288 masks descriptor leaks until
kernel or memory limits fail catastrophically.

This module provides:
1. A bounded soft-limit raise (default target 65536, configurable via
   ``AGENT_GATEWAY_NOFILE_LIMIT`` / ``AGENTOS_NOFILE_LIMIT``) that preserves
   any higher inherited soft limit.
2. Open-descriptor counting and ``/proc/self/fd`` target classification so
   high-usage logs report which descriptor class is growing.
3. A process-wide :class:`FdPressureController` combining two-watermark
   hysteresis (warn=80%, critical=90%, recovery=70%) with immediate
   ``EMFILE`` / ``ENFILE`` tripwire activation so admission control and
   disconnect cleanup react immediately instead of waiting for a 30s poll.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import errno
import logging
import os
import threading
import time
from typing import Callable

from agent_gateway.common.agentos_runtime import is_agentos_runtime

logger = logging.getLogger("gateway")

DEFAULT_NOFILE_TARGET = 65536
NOFILE_LIMIT_ENV_VARS = ("AGENT_GATEWAY_NOFILE_LIMIT", "AGENTOS_NOFILE_LIMIT")

FD_PRESSURE_WARN_THRESHOLD = 0.80
FD_PRESSURE_CRITICAL_THRESHOLD = 0.90
FD_PRESSURE_RECOVERY_THRESHOLD = 0.70
FD_PRESSURE_CHECK_INTERVAL_SECONDS = 30.0
FD_EXHAUSTION_COOLDOWN_SECONDS = 15.0
FD_RETRY_AFTER_SECONDS = 5

# Backward-compatible alias for single-threshold callers/tests.
FD_PRESSURE_THRESHOLD = FD_PRESSURE_WARN_THRESHOLD

_FINITE_NOFILE_CEILING = DEFAULT_NOFILE_TARGET
_MAX_CLASSIFIED_FDS = 65536
_FD_EXHAUSTION_ERRNOS = frozenset({errno.EMFILE, errno.ENFILE})


@dataclass(frozen=True)
class NofileLimit:
    """Effective ``RLIMIT_NOFILE`` after :func:`raise_nofile_soft_limit`."""

    soft: int
    hard: int
    previous_soft: int | None = None
    target: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class FdUsage:
    """Open descriptors measured against the current soft limit."""

    used: int
    soft: int

    @property
    def ratio(self) -> float:
        if self.soft <= 0:
            return 0.0
        return self.used / self.soft


@dataclass(frozen=True)
class FdClassification:
    """Breakdown of open file descriptors by kernel target type."""

    total: int
    by_kind: dict[str, int] = field(default_factory=dict)
    truncated: bool = False

    def format_summary(self) -> str:
        if not self.by_kind:
            return f"total={self.total}"
        ordered = sorted(self.by_kind.items(), key=lambda item: (-item[1], item[0]))
        parts = [f"{kind}={count}" for kind, count in ordered]
        if self.truncated:
            parts.append("truncated=yes")
        return ",".join(parts)


@dataclass(frozen=True)
class FdPressureSnapshot:
    """Immutable view of current process FD pressure state."""

    elevated: bool = False
    critical: bool = False
    used: int | None = None
    soft: int | None = None
    exhaustion_until: float = 0.0
    last_reason: str = ""


def _kernel_nofile_ceiling() -> int:
    """Highest ``RLIMIT_NOFILE`` the kernel accepts, for unlimited hard limits."""
    try:
        with open("/proc/sys/fs/nr_open", encoding="ascii") as handle:
            value = int(handle.read().strip())
    except (OSError, ValueError):
        return _FINITE_NOFILE_CEILING
    return value if value > 0 else _FINITE_NOFILE_CEILING


def resolve_nofile_target(explicit_target: int | None = None) -> int:
    """Resolve desired soft-limit ceiling from explicit argument or environment."""
    if explicit_target is not None:
        return max(1024, int(explicit_target))
    for env_name in NOFILE_LIMIT_ENV_VARS:
        raw = (os.getenv(env_name) or "").strip()
        if not raw:
            continue
        try:
            parsed = int(raw)
        except ValueError:
            logger.warning(
                "[App] fd limit: ignoring invalid %s=%r (expected positive integer)",
                env_name,
                raw,
            )
            continue
        if parsed <= 0:
            logger.warning(
                "[App] fd limit: ignoring non-positive %s=%r",
                env_name,
                raw,
            )
            continue
        return parsed
    return DEFAULT_NOFILE_TARGET


def raise_nofile_soft_limit(*, target_limit: int | None = None) -> NofileLimit | None:
    """Raise ``RLIMIT_NOFILE`` soft limit up to a bounded target ceiling.

    The soft limit is raised to ``min(hard_ceiling, desired_target)``. If the
    inherited soft limit is already higher than ``desired_target`` (for example,
    an operator explicitly configured ``LimitNOFILE=``), it is preserved rather
    than lowered. Returns ``None`` on platforms without ``resource`` (Windows).
    """
    try:
        import resource
    except ImportError:
        return None

    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    except Exception as exc:  # noqa: BLE001 - startup must not depend on this raise
        return NofileLimit(soft=0, hard=0, error=repr(exc))

    desired = resolve_nofile_target(target_limit)
    hard_ceiling = _kernel_nofile_ceiling() if hard == resource.RLIM_INFINITY else hard
    target = min(hard_ceiling, desired) if hard_ceiling > 0 else desired
    if soft >= target:
        return NofileLimit(soft=soft, hard=hard, target=target)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except Exception as exc:  # noqa: BLE001 - startup must not depend on this raise
        return NofileLimit(soft=soft, hard=hard, target=target, error=repr(exc))
    return NofileLimit(soft=target, hard=hard, previous_soft=soft, target=target)


def count_open_fds() -> int | None:
    """Number of file descriptors this process currently has open."""
    for path in ("/proc/self/fd", "/dev/fd"):
        try:
            return len(os.listdir(path))
        except OSError:
            continue
    return None


def _bucket_fd_target(target: str) -> str:
    if target.startswith("socket:"):
        return "socket"
    if target.startswith("pipe:") or target == "fifo":
        return "pipe"
    if target.startswith("anon_inode:"):
        detail = target[len("anon_inode:") :].strip("[]") or "anon_inode"
        return f"anon_inode:{detail}"
    if target.startswith("/dev/"):
        return "device"
    if target.startswith("/"):
        return "file"
    return "other"


def classify_open_fds(*, max_entries: int = _MAX_CLASSIFIED_FDS) -> FdClassification | None:
    """Classify open descriptors via ``/proc/self/fd`` symlink targets."""
    fd_dir = "/proc/self/fd"
    try:
        entries = os.listdir(fd_dir)
    except OSError:
        used = count_open_fds()
        return FdClassification(total=used) if used is not None else None

    counts: dict[str, int] = {}
    truncated = len(entries) > max_entries
    for entry in entries[:max_entries]:
        try:
            target = os.readlink(f"{fd_dir}/{entry}")
        except OSError:
            # Descriptors close concurrently (including listdir's own fd).
            continue
        kind = _bucket_fd_target(target)
        counts[kind] = counts.get(kind, 0) + 1
    return FdClassification(total=len(entries), by_kind=counts, truncated=truncated)


def fd_usage() -> FdUsage | None:
    """Return current open descriptor count against the soft limit."""
    used = count_open_fds()
    if used is None:
        return None
    try:
        import resource
    except ImportError:
        return None
    try:
        soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    except (OSError, ValueError):
        return None
    return FdUsage(used=used, soft=soft)


def log_nofile_limit(limit: NofileLimit | None) -> None:
    """Log the effective fd limit once at process startup."""
    if limit is None:
        logger.debug("[App] fd limit: RLIMIT_NOFILE is not supported on this platform")
        return
    used = count_open_fds()
    if limit.error is not None:
        logger.warning(
            "[App] fd limit: RLIMIT_NOFILE soft=%s hard=%s target=%s used=%s raise_failed=%s",
            limit.soft,
            limit.hard,
            limit.target,
            used,
            limit.error,
        )
        return
    logger.info(
        "[App] fd limit: RLIMIT_NOFILE soft=%s hard=%s target=%s used=%s raised_from=%s",
        limit.soft,
        limit.hard,
        limit.target,
        used,
        limit.previous_soft,
    )


def is_fd_exhaustion_error(exc: BaseException | None) -> bool:
    """Return True if *exc* or any chained cause/context is ``EMFILE`` / ``ENFILE``."""
    if exc is None:
        return False
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        marker = id(current)
        if marker in seen:
            continue
        seen.add(marker)
        err_no = getattr(current, "errno", None)
        if isinstance(err_no, int) and err_no in _FD_EXHAUSTION_ERRNOS:
            return True
        os_error = getattr(current, "os_error", None)
        if isinstance(os_error, BaseException):
            pending.append(os_error)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
        args = getattr(current, "args", ())
        for item in args:
            if isinstance(item, BaseException):
                pending.append(item)
    return False


class FdPressureController:
    """Process-wide FD pressure state machine with hysteresis and EMFILE tripwire."""

    def __init__(
        self,
        *,
        warn_threshold: float = FD_PRESSURE_WARN_THRESHOLD,
        critical_threshold: float = FD_PRESSURE_CRITICAL_THRESHOLD,
        recovery_threshold: float | None = FD_PRESSURE_RECOVERY_THRESHOLD,
        cooldown_seconds: float = FD_EXHAUSTION_COOLDOWN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not 0 < warn_threshold <= 1.0:
            raise ValueError("warn_threshold must be within (0, 1]")
        if critical_threshold < warn_threshold:
            critical_threshold = warn_threshold
        if recovery_threshold is None:
            resolved_recovery = warn_threshold
        else:
            resolved_recovery = min(max(0.0, recovery_threshold), warn_threshold)
        self._warn_threshold = warn_threshold
        self._critical_threshold = critical_threshold
        self._recovery_threshold = resolved_recovery
        self._cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._elevated = False
        self._critical = False
        self._used: int | None = None
        self._soft: int | None = None
        self._exhaustion_until = 0.0
        self._last_reason = ""

    def reset(self) -> None:
        with self._lock:
            self._elevated = False
            self._critical = False
            self._used = None
            self._soft = None
            self._exhaustion_until = 0.0
            self._last_reason = ""

    def snapshot(self) -> FdPressureSnapshot:
        now = self._clock()
        with self._lock:
            tripwire_active = now < self._exhaustion_until
            return FdPressureSnapshot(
                elevated=self._elevated or tripwire_active,
                critical=self._critical or tripwire_active,
                used=self._used,
                soft=self._soft,
                exhaustion_until=self._exhaustion_until,
                last_reason=self._last_reason,
            )

    def is_pressure_active(self) -> bool:
        return self.snapshot().elevated

    def is_critical_pressure(self) -> bool:
        return self.snapshot().critical

    def record_exhaustion(
        self,
        exc: BaseException | None = None,
        *,
        source: str = "runtime",
    ) -> bool:
        """Trip critical FD pressure immediately on ``EMFILE`` / ``ENFILE``."""
        if exc is not None and not is_fd_exhaustion_error(exc):
            return False
        now = self._clock()
        until = now + self._cooldown_seconds
        reason = f"{source}:{type(exc).__name__}" if exc is not None else source
        should_log = False
        with self._lock:
            if not (self._critical or now < self._exhaustion_until):
                should_log = True
            self._elevated = True
            self._critical = True
            self._exhaustion_until = max(self._exhaustion_until, until)
            self._last_reason = reason
        if should_log:
            logger.error(
                "[App] fd exhaustion detected: source=%s error=%r cooldown_s=%.1f",
                source,
                exc,
                self._cooldown_seconds,
            )
        return True

    def evaluate(self, usage: FdUsage | None = None) -> bool | None:
        """Evaluate current usage and update watermarks; returns elevated state."""
        measured = fd_usage() if usage is None else usage
        now = self._clock()
        if measured is None:
            with self._lock:
                if now < self._exhaustion_until:
                    return True
                if self._elevated or self._critical:
                    self._elevated = False
                    self._critical = False
                    self._last_reason = ""
            return None
        if measured.soft <= 0:
            with self._lock:
                if now < self._exhaustion_until:
                    return True
                self._used = measured.used
                self._soft = measured.soft
                self._elevated = False
                self._critical = False
                self._last_reason = ""
            return False

        ratio = measured.used / measured.soft
        used_pct = 100.0 * ratio
        over_warn = ratio > self._warn_threshold
        over_critical = ratio > self._critical_threshold
        below_recovery = ratio <= self._recovery_threshold

        log_transition: str | None = None
        with self._lock:
            prev_elevated = self._elevated
            prev_critical = self._critical
            tripwire_active = now < self._exhaustion_until
            self._used = measured.used
            self._soft = measured.soft

            if tripwire_active:
                next_elevated = True
                next_critical = True
            else:
                if over_critical:
                    next_critical = True
                    next_elevated = True
                    self._last_reason = "critical_watermark"
                elif over_warn:
                    next_elevated = True
                    next_critical = prev_critical and not below_recovery
                    if not prev_elevated:
                        self._last_reason = "warn_watermark"
                elif below_recovery:
                    next_elevated = False
                    next_critical = False
                    self._last_reason = ""
                else:
                    next_elevated = prev_elevated
                    next_critical = False

            self._elevated = next_elevated
            self._critical = next_critical

            if next_critical and not prev_critical:
                log_transition = "critical"
            elif next_elevated and not prev_elevated:
                log_transition = "warn"
            elif prev_elevated and not next_elevated:
                log_transition = "recovered"

        if log_transition in ("critical", "warn"):
            classification = classify_open_fds()
            breakdown = (
                classification.format_summary()
                if classification is not None
                else "unavailable"
            )
            threshold_pct = (
                self._critical_threshold * 100.0
                if log_transition == "critical"
                else self._warn_threshold * 100.0
            )
            logger.warning(
                "[App] fd usage %s: used=%s soft=%s used_pct=%.1f%% threshold_pct=%.0f%% "
                "breakdown=%s (new sockets and files fail with EMFILE at the soft limit)",
                "critical" if log_transition == "critical" else "high",
                measured.used,
                measured.soft,
                used_pct,
                threshold_pct,
                breakdown,
            )
        elif log_transition == "recovered":
            logger.info(
                "[App] fd usage back below threshold: used=%s soft=%s used_pct=%.1f%% "
                "recovery_pct=%.0f%%",
                measured.used,
                measured.soft,
                used_pct,
                self._recovery_threshold * 100.0,
            )
        return next_elevated


_DEFAULT_CONTROLLER = FdPressureController()


def get_fd_pressure_controller() -> FdPressureController:
    """Return the process-wide :class:`FdPressureController`."""
    return _DEFAULT_CONTROLLER


def reset_fd_pressure_state() -> None:
    """Reset process-wide FD pressure state (primarily for isolated tests)."""
    _DEFAULT_CONTROLLER.reset()


def record_fd_exhaustion(
    exc: BaseException | None = None,
    *,
    source: str = "runtime",
) -> bool:
    """Record an ``EMFILE`` / ``ENFILE`` error on the process-wide controller."""
    return _DEFAULT_CONTROLLER.record_exhaustion(exc, source=source)


def is_fd_pressure_active() -> bool:
    """Whether elevated or critical FD pressure is currently active."""
    return _DEFAULT_CONTROLLER.is_pressure_active()


def is_fd_admission_rejected() -> bool:
    """Whether new northbound AgentOS connections/requests should shed load."""
    return is_agentos_runtime() and _DEFAULT_CONTROLLER.is_critical_pressure()


def should_admit_background_work() -> bool:
    """Whether optional background socket/sandbox work should run."""
    return not _DEFAULT_CONTROLLER.is_pressure_active()


class FdPressureMonitor:
    """Periodic off-loop sampler driving an :class:`FdPressureController`."""

    def __init__(
        self,
        *,
        threshold: float = FD_PRESSURE_WARN_THRESHOLD,
        critical_threshold: float | None = None,
        recovery_threshold: float | None = None,
        interval_seconds: float = FD_PRESSURE_CHECK_INTERVAL_SECONDS,
        controller: FdPressureController | None = None,
    ) -> None:
        self._interval_seconds = interval_seconds
        if controller is not None:
            self._controller = controller
        elif (
            threshold == FD_PRESSURE_WARN_THRESHOLD
            and critical_threshold is None
            and recovery_threshold is None
        ):
            self._controller = _DEFAULT_CONTROLLER
        else:
            resolved_critical = (
                max(threshold, FD_PRESSURE_CRITICAL_THRESHOLD)
                if critical_threshold is None
                else critical_threshold
            )
            resolved_recovery = (
                min(threshold, FD_PRESSURE_RECOVERY_THRESHOLD)
                if recovery_threshold is None
                else recovery_threshold
            )
            self._controller = FdPressureController(
                warn_threshold=threshold,
                critical_threshold=resolved_critical,
                recovery_threshold=resolved_recovery,
            )

    @property
    def controller(self) -> FdPressureController:
        return self._controller

    def check(self) -> bool | None:
        """Measure usage now and return whether elevated FD pressure is active."""
        return self._controller.evaluate()

    async def run(self) -> None:
        """Sample immediately once, then check periodically until cancelled."""
        try:
            await asyncio.to_thread(self.check)
        except Exception:  # noqa: BLE001 - monitoring must never stop startup
            logger.exception("[App] fd usage check failed")
        while True:
            await asyncio.sleep(self._interval_seconds)
            try:
                await asyncio.to_thread(self.check)
            except Exception:  # noqa: BLE001 - monitoring must never stop the loop
                logger.exception("[App] fd usage check failed")
