# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Wait for storage cleanup to finish before propagating caller cancellation."""

import asyncio


async def wait_for_cleanup(task: asyncio.Task[None]) -> None:
    cancelled = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if cancelled is None:
                cancelled = exc
        except Exception:
            break
    if cancelled is not None:
        if not task.cancelled():
            task.exception()
        raise cancelled
    task.result()
