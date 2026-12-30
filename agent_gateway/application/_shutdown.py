# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Ordered cleanup for a single owner in the application graph."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
import logging

logger = logging.getLogger("gateway")


async def run_shutdown(
    steps: Sequence[tuple[str, Callable[[], Awaitable[None] | None]]],
    *,
    primary: BaseException | None = None,
) -> None:
    """Join every step before propagating cancellation or the first cleanup error."""
    failure: Exception | None = None
    cancelled: asyncio.CancelledError | None = None

    async def drain() -> None:
        nonlocal failure, cancelled
        for name, stop in steps:
            try:
                result = stop()
                if result is not None:
                    await result
            except asyncio.CancelledError as exc:
                if cancelled is None:
                    cancelled = exc
                logger.warning("[App] shutdown step cancelled: %s", name)
            except Exception as exc:
                secondary = primary is not None or failure is not None or cancelled is not None
                if failure is None:
                    failure = exc
                logger.error(
                    "[App] shutdown step failed: %s (%s, secondary=%s)", name, type(exc).__name__, secondary,
                )

    # A second cancellation must not detach or restart the in-flight cleanup.
    task = asyncio.create_task(drain(), name="gateway-shutdown-drain")
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if cancelled is None:
                cancelled = exc
    task.result()
    if primary is not None:
        return
    if cancelled is not None:
        raise cancelled
    if failure is not None:
        raise failure
