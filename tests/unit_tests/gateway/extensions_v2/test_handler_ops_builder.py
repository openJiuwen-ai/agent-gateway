# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for shared ``ops.build`` namespace registration helpers."""

from __future__ import annotations

import pytest
from openjiuwen.core.events import Event, EventHandlerOpsBuilder

from agent_gateway.extensions_v2.handler_ops import (
    make_namespace_ops_build_handler,
    make_ops_build_handler,
)


async def test_make_namespace_ops_build_handler_registers_namespace_and_methods() -> None:
    async def ping(ops_view, value: str) -> str:
        del ops_view
        return f"pong:{value}"

    handler = make_namespace_ops_build_handler("demo_ns", {"ping": ping})
    seed_builder = EventHandlerOpsBuilder()

    async def next_handler(_event: Event) -> EventHandlerOpsBuilder:
        return seed_builder

    returned = await handler(Event("ops.build", None), None, next_handler)

    assert returned is seed_builder
    built_ops = returned.build()
    assert await built_ops.demo_ns.ping("ok") == "pong:ok"


async def test_make_ops_build_handler_rejects_non_builder_chain_output() -> None:
    called = False

    def configure(_builder: EventHandlerOpsBuilder) -> None:
        nonlocal called
        called = True

    handler = make_ops_build_handler(configure)

    async def bad_next(_event: Event) -> object:
        return object()

    with pytest.raises(TypeError, match="EventHandlerOpsBuilder"):
        await handler(Event("ops.build", None), None, bad_next)
    assert called is False
