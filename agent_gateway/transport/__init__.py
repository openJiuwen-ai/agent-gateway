# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Framework listeners without Gateway application initialization."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from contextlib import suppress
from typing import Any


def collect_bound_addresses(sockets: Iterable[Any]) -> tuple[tuple[str, int], ...]:
    """Snapshot ``(host, port)`` tuples from bound server sockets."""
    return tuple(
        (str(sock.getsockname()[0]), int(sock.getsockname()[1]))
        for sock in sockets
    )


def log_listener_stop_timeout(
    logger: logging.Logger,
    *,
    listener_name: str,
    task: asyncio.Task[Any],
    stop_timeout: float,
    bound_addresses: tuple[tuple[str, int], ...],
) -> None:
    """Log stack frames of a listener task that exceeded graceful stop timeout."""
    stack = "".join(
        f"  {frame.f_code.co_filename}:{frame.f_lineno} in {frame.f_code.co_name}\n"
        for frame in task.get_stack(limit=20)
    )
    logger.warning(
        "[App] %s stop timed out after %.2fs; "
        "cancelling listener task (bound_addresses=%s)\n%s",
        listener_name,
        stop_timeout,
        bound_addresses,
        stack.rstrip(),
    )


async def stop_listener_task(
    task: asyncio.Task[Any],
    *,
    listener_name: str,
    stop_timeout: float,
    cancel_timeout: float,
    bound_addresses: tuple[tuple[str, int], ...],
    logger: logging.Logger,
    on_stop_timeout: Callable[[], None] | None = None,
) -> None:
    """Wait for a listener task to exit, cancelling it if graceful stop times out."""
    try:
        await asyncio.wait_for(asyncio.shield(task), stop_timeout)
    except asyncio.CancelledError:
        if not task.cancelled():
            raise
    except TimeoutError:
        log_listener_stop_timeout(
            logger,
            listener_name=listener_name,
            task=task,
            stop_timeout=stop_timeout,
            bound_addresses=bound_addresses,
        )
        if on_stop_timeout is not None:
            on_stop_timeout()
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), cancel_timeout)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
        except TimeoutError:
            logger.warning(
                "[App] %s did not finish after cancellation; abandoning listener task",
                listener_name,
            )
        except BaseException as exc:  # noqa: BLE001 - task outcome stays on wait_closed()
            with suppress(Exception):
                logger.debug(
                    "[App] %s exited after cancellation: %r", listener_name, exc
                )
    except BaseException as exc:  # noqa: BLE001 - task outcome stays on wait_closed()
        with suppress(Exception):
            logger.debug("[App] %s exited during stop: %r", listener_name, exc)


__all__ = [
    "collect_bound_addresses",
    "log_listener_stop_timeout",
    "stop_listener_task",
]
