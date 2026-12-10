# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Sync callers 中运行 async 协程的桥接 helper。"""

from __future__ import annotations

import asyncio
import threading
from contextvars import copy_context
from typing import Any


def run_awaitable(awaitable: Any) -> Any:
    """在无运行中事件循环时用 asyncio.run；已有 loop 时放到临时线程执行。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)

    result: dict[str, Any] = {}
    error: dict[str, BaseException] = {}

    def _runner() -> None:
        try:
            result["value"] = asyncio.run(awaitable)
        except BaseException as exc:
            error["exc"] = exc

    thread = threading.Thread(target=copy_context().run, args=(_runner,), daemon=True)
    thread.start()
    thread.join()
    if "exc" in error:
        raise error["exc"]
    return result.get("value")


def schedule_awaitable(awaitable: Any) -> None:
    """同步调用方把持久化协程丢到当前 loop；无运行中 loop 时阻塞跑完。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        run_awaitable(awaitable)
        return
    loop.create_task(awaitable)


__all__ = ["run_awaitable", "schedule_awaitable"]
