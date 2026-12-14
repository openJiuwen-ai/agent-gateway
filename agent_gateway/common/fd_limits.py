# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""File-descriptor limit and usage for the Gateway process.

systemd starts services with ``RLIMIT_NOFILE`` soft=1024 while the hard limit
is 524288, so a Gateway holding one socket per client and one per agent
instance runs out long before its real ceiling. Once ``EMFILE`` is hit every
new socket or file fails with ``[Errno 24]``, and the northbound disconnects
that causes arm the per-user delayed cleanup, which deletes sandboxes.

The AgentOS appliance deployment (``JIUWENSWARM_RUNTIME_PROFILE=agentos``)
starts the Gateway through such a unit, so its entrypoint raises the soft
limit to the hard limit before serving, and a background monitor warns once
usage crosses a fraction of the soft limit. Other deployments keep the limit
they inherit.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import os

logger = logging.getLogger("gateway")

# Share of the soft limit above which usage is reported as high.
FD_PRESSURE_THRESHOLD = 0.8
FD_PRESSURE_CHECK_INTERVAL_SECONDS = 30.0

# Used when the hard limit is unlimited and the kernel ceiling cannot be read.
_FINITE_NOFILE_CEILING = 65536


@dataclass(frozen=True)
class NofileLimit:
    """Effective ``RLIMIT_NOFILE`` after :func:`raise_nofile_soft_limit`."""

    soft: int
    hard: int
    previous_soft: int | None = None
    error: str | None = None


def _kernel_nofile_ceiling() -> int:
    """Highest ``RLIMIT_NOFILE`` the kernel accepts, for unlimited hard limits."""
    try:
        with open("/proc/sys/fs/nr_open", encoding="ascii") as handle:
            value = int(handle.read().strip())
    except (OSError, ValueError):
        return _FINITE_NOFILE_CEILING
    return value if value > 0 else _FINITE_NOFILE_CEILING


def raise_nofile_soft_limit() -> NofileLimit | None:
    """Raise the ``RLIMIT_NOFILE`` soft limit up to the hard limit.

    Any process may do this, so no privilege is required. Returns ``None``
    where the platform has no such limit (Windows). A failed raise is
    reported through ``error`` instead of raising: startup must not depend
    on it.
    """
    try:
        import resource
    except ImportError:
        return None

    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    except Exception as exc:  # noqa: BLE001 - startup must not depend on this raise
        return NofileLimit(soft=0, hard=0, error=repr(exc))

    target = hard
    if hard == resource.RLIM_INFINITY:
        # The kernel refuses an unlimited NOFILE, so aim for its own ceiling.
        target = _kernel_nofile_ceiling()
    if soft >= target:
        return NofileLimit(soft=soft, hard=hard)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except Exception as exc:  # noqa: BLE001 - startup must not depend on this raise
        return NofileLimit(soft=soft, hard=hard, error=repr(exc))
    return NofileLimit(soft=target, hard=hard, previous_soft=soft)


def count_open_fds() -> int | None:
    """Number of file descriptors this process currently has open."""
    for path in ("/proc/self/fd", "/dev/fd"):
        try:
            return len(os.listdir(path))
        except OSError:
            continue
    return None


@dataclass(frozen=True)
class FdUsage:
    """Open descriptors measured against the current soft limit."""

    used: int
    soft: int


def fd_usage() -> FdUsage | None:
    """Return the current usage, or ``None`` when it cannot be measured."""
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
    """Log the effective fd limit, called once at process startup."""
    if limit is None:
        logger.debug("[App] fd limit: RLIMIT_NOFILE is not supported on this platform")
        return
    used = count_open_fds()
    if limit.error is not None:
        logger.warning(
            "[App] fd limit: RLIMIT_NOFILE soft=%s hard=%s used=%s raise_failed=%s",
            limit.soft, limit.hard, used, limit.error,
        )
        return
    logger.info(
        "[App] fd limit: RLIMIT_NOFILE soft=%s hard=%s used=%s raised_from=%s",
        limit.soft, limit.hard, used, limit.previous_soft,
    )


class FdPressureMonitor:
    """Warn once when open descriptors cross a share of the soft limit.

    Each crossing is logged once so that staying above the threshold does
    not flood the log; dropping back below it logs the recovery.
    """

    def __init__(
        self,
        *,
        threshold: float = FD_PRESSURE_THRESHOLD,
        interval_seconds: float = FD_PRESSURE_CHECK_INTERVAL_SECONDS,
    ) -> None:
        self._threshold = threshold
        self._interval_seconds = interval_seconds
        self._over_threshold = False

    def check(self) -> bool | None:
        """Measure usage now and return whether it is above the threshold."""
        usage = fd_usage()
        if usage is None:
            return None
        if usage.soft <= 0:
            # An unlimited soft limit cannot be approached.
            return False
        over = usage.used > usage.soft * self._threshold
        used_pct = 100.0 * usage.used / usage.soft
        if over and not self._over_threshold:
            logger.warning(
                "[App] fd usage high: used=%s soft=%s used_pct=%.1f%% threshold_pct=%.0f%% "
                "(new sockets and files fail with EMFILE at the soft limit)",
                usage.used, usage.soft, used_pct, self._threshold * 100,
            )
        elif self._over_threshold and not over:
            logger.info(
                "[App] fd usage back below threshold: used=%s soft=%s used_pct=%.1f%%",
                usage.used, usage.soft, used_pct,
            )
        self._over_threshold = over
        return over

    async def run(self) -> None:
        """Check periodically until the task is cancelled."""
        while True:
            await asyncio.sleep(self._interval_seconds)
            try:
                # Counting descriptors reads the whole fd table; keep it off the event loop.
                await asyncio.to_thread(self.check)
            except Exception:  # noqa: BLE001 - monitoring must never stop the loop
                logger.exception("[App] fd usage check failed")
