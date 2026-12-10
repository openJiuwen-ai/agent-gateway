# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from contextvars import ContextVar

import pytest

from agent_gateway.storage.async_bridge import run_awaitable


@pytest.mark.parametrize("active_loop", [False, True])
def test_storage_coroutine_inherits_context_without_overwriting_caller(active_loop):
    marker = ContextVar("request_marker", default=None)
    marker.set("caller")

    async def operation():
        inherited = marker.get()
        marker.set("storage")
        await asyncio.sleep(0)
        return inherited, marker.get()

    async def from_loop():
        return run_awaitable(operation())

    result = asyncio.run(from_loop()) if active_loop else run_awaitable(operation())
    assert result == ("caller", "storage")
    assert marker.get() == "caller"
