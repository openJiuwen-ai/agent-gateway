# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Local CLI shutdown ordering independent of asyncio.Server's Python version."""

import asyncio
from unittest.mock import AsyncMock, Mock

from agent_gateway.common import extension_cli


async def test_late_accept_does_not_read_another_request():
    control = extension_cli.LocalControl("gateway", AsyncMock())
    server = Mock(is_serving=Mock(return_value=False), wait_closed=AsyncMock())
    control._server = server
    reader = AsyncMock(readline=AsyncMock(return_value=b"{}\n"))
    writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock())

    # A scheduled client callback can first run while the listener is closing.
    await control._accept(reader, writer)

    reader.readline.assert_not_awaited()
    writer.close.assert_called_once()
    writer.wait_closed.assert_awaited_once()
    assert not control._tasks


async def test_shutdown_releases_a_connection_stuck_flushing(monkeypatch):
    control = extension_cli.LocalControl("gateway", AsyncMock())
    flushing = asyncio.Event()

    async def flush():
        flushing.set()
        await asyncio.Future()

    writer = Mock(drain=AsyncMock(), wait_closed=flush)
    reader = AsyncMock(readline=AsyncMock(return_value=b"{}\n"))

    async def wait_closed():
        writer.transport.abort.assert_called_once()
        assert not control._tasks

    control._server = Mock(is_serving=Mock(return_value=True), wait_closed=wait_closed)
    monkeypatch.setattr(extension_cli, "_DRAIN_SECONDS", 0)
    connection = asyncio.create_task(control._accept(reader, writer))
    try:
        async with asyncio.timeout(2):
            await flushing.wait()
            await control.close()
        assert connection.cancelled()
    finally:
        connection.cancel()
        await asyncio.gather(connection, return_exceptions=True)
