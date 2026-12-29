# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from typing import Any

import pytest

from agent_gateway.channel_manager.protocol.acp.acp_connect import (
    AcpChannel,
    AcpChannelConfig,
)


class _DummyBus:
    @staticmethod
    async def publish_user_messages(_msg: Any) -> None:
        return None


class _ClosingWebSocket:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_close_gateway_connection_closes_ws_after_reader_cancellation() -> None:
    channel = AcpChannel(
        AcpChannelConfig(enabled=True),
        _DummyBus(),
        gateway_url="ws://127.0.0.1:1",
    )
    ws = _ClosingWebSocket()
    channel._gateway_ws = ws

    async def reader() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            if channel._gateway_ws is ws:
                channel._gateway_ws = None

    channel._gateway_reader_task = asyncio.create_task(reader())
    await asyncio.sleep(0)

    await channel._close_gateway_connection()

    assert ws.closed is True
    assert channel._gateway_ws is None
    assert channel._gateway_reader_task is None
