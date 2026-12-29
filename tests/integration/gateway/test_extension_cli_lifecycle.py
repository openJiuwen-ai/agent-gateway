# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise shutdown through the CLI's loopback transport."""

import asyncio
import os

import pytest

from agent_gateway.common import extension_cli


@pytest.mark.parametrize("finish", [True, False])
async def test_local_control_drains_before_waiting_for_disconnection(tmp_path, monkeypatch, finish):
    key = extension_cli.ENV_PREFIX + "GATEWAY"
    record = tmp_path / "control.json"
    monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(extension_cli, "context_path", lambda domain: record)
    if not finish:
        monkeypatch.setattr(extension_cli, "_DRAIN_SECONDS", 0)
    entered = asyncio.Event()
    release = asyncio.Event()
    cancelled = asyncio.Event()

    async def handle(action, params):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return {"ok": True, "payload": {"action": action}}

    control = extension_cli.LocalControl("gateway", handle)
    await control.start()
    context = extension_cli.read_context("gateway")
    client = asyncio.create_task(extension_cli.request(context, "query", {}, 5))
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            assert record.exists()
            if finish:
                asyncio.get_running_loop().call_soon(release.set)
            await control.close()
            assert not control._tasks
            assert not record.exists() and key not in os.environ
            if finish:
                assert (await client)["payload"] == {"action": "query"}
                assert not cancelled.is_set()
            else:
                assert cancelled.is_set()
                with pytest.raises((extension_cli.ControlError, ConnectionError)):
                    await client
            await control.close()
    finally:
        release.set()
        await asyncio.gather(client, return_exceptions=True)
        await control.close()
