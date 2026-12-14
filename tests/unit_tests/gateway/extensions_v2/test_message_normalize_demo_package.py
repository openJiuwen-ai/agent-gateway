# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""End-to-end checks for ``tests/fixtures/gateway_message_normalize_demo``.

The package is loaded from disk through the real manifest/loader path so these
checks cover the contract an extension author actually sees: a packaged handler
can take over, drop, reject, or rewrite the prompt through
``ops.gateway.message_normalize``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

from agent_gateway.extensions_v2.business_models import (
    BusinessContext,
    BusinessMessage,
    DirectResponse,
    Dropped,
    NormalizeInput,
    NormalizedMessages,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business
from agent_gateway.extensions_v2.config import GatewayExtensionConfig
from agent_gateway.extensions_v2.runtime import GatewayRuntime
from tests.unit_tests.gateway.extensions_v2._gateway_runtime_stubs import FakeChannel

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "gateway_message_normalize_demo"


def _input(text: str) -> NormalizeInput:
    return NormalizeInput(
        BusinessContext("web", "message_normalize", session_id="demo"),
        BusinessMessage(text),
    )


async def _runtime(tmp_path) -> GatewayRuntime:
    runtime = GatewayRuntime(
        channel=FakeChannel(),
        config=GatewayExtensionConfig(install_dir=FIXTURES, data_dir=tmp_path / "data"),
    )
    await runtime.start()
    return runtime


async def test_packaged_handler_rewrites_through_ops_namespace(tmp_path):
    runtime = await _runtime(tmp_path)
    try:
        native = AsyncMock(side_effect=lambda value: NormalizedMessages((value.message,)))

        result = await invoke_business("gateway.message_normalize", _input("hello"), native, runtime=runtime)

        assert result.messages[0].text == "HELLO"
        native.assert_awaited_once()
    finally:
        await runtime.shutdown()


async def test_packaged_handler_terminal_outcomes_skip_native(tmp_path):
    runtime = await _runtime(tmp_path)
    try:
        native = AsyncMock()

        assert await invoke_business(
            "gateway.message_normalize", _input("answer"), native, runtime=runtime,
        ) == DirectResponse("demo answer")
        assert await invoke_business(
            "gateway.message_normalize", _input("drop"), native, runtime=runtime,
        ) == Dropped("demo policy")
        rejected = await invoke_business("gateway.message_normalize", _input("reject"), native, runtime=runtime)

        assert rejected.code == "DEMO_DENIED"
        native.assert_not_awaited()
    finally:
        await runtime.shutdown()
