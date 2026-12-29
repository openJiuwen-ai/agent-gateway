# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway extension runtime lifecycle: start once, stop once, never restart."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from agent_gateway.extensions_v2 import assembly, init_gateway_extensions
from agent_gateway.extensions_v2.config import GatewayExtensionConfig
from agent_gateway.extensions_v2.loader import LoadedPackage
from agent_gateway.extensions_v2.management import local_cli
from agent_gateway.extensions_v2.registry import HandlerDeclaration
from agent_gateway.extensions_v2.runtime import GatewayRuntime

UI = {"apiVersion": 1, "items": [{"type": "web.slot.contribution", "slot": "application.sidebar.footer"}]}


class Channel:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    async def ensure_ws_id(self, ws) -> str:
        return "ws-1"

    async def send_event(self, ws, event, payload) -> None:
        self.events.append((event, payload))

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None) -> None:
        return None


def _runtime(tmp_path: Path, *, enabled: bool = True) -> GatewayRuntime:
    return GatewayRuntime(
        channel=Channel(),
        config=GatewayExtensionConfig(
            enabled=enabled,
            install_dir=tmp_path / "pkgs",
            data_dir=tmp_path / "data",
            recovery_data_dir=tmp_path / "recovery",
        ),
    )


def _package(root: Path) -> LoadedPackage:
    async def ready(event, ops, next_handler):
        return None

    return LoadedPackage(
        package_id="test.lifecycle",
        version="1.0.0",
        root=root,
        ui=UI,
        handlers=(
            HandlerDeclaration("ui.ready", ready, {"target.package_id": "test.lifecycle"}, "ready"),
        ),
    )


async def test_start_then_shutdown_releases_every_handler(tmp_path):
    runtime = _runtime(tmp_path)
    await runtime.start()
    runtime.publish(_package(tmp_path))

    assert runtime.user_handler_count == 1
    await runtime.shutdown()
    assert runtime.user_handler_count == 0


async def test_shutdown_is_idempotent_and_start_does_not_revive(tmp_path):
    runtime = _runtime(tmp_path)
    await runtime.start()
    await runtime.shutdown()

    await runtime.shutdown()
    await runtime.start()

    assert runtime.user_handler_count == 0


async def test_disabled_runtime_registers_nothing(tmp_path):
    runtime = _runtime(tmp_path, enabled=False)

    await runtime.start()

    assert runtime.user_handler_count == 0

    await runtime.shutdown()


@pytest.fixture
def isolated_assembly(monkeypatch):
    monkeypatch.setattr(assembly, "_LOCK", asyncio.Lock())
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "_LOCAL_CLI", None)


@pytest.mark.parametrize("phase", ["runtime", "cli"])
async def test_cancelled_install_releases_runtime_before_retry(tmp_path, monkeypatch, isolated_assembly, phase):
    runtime = _runtime(tmp_path)
    started = asyncio.Event()

    async def block(*args):
        started.set()
        await asyncio.Event().wait()

    try:
        with monkeypatch.context() as patch:
            candidate = assembly.GatewayAssembly(runtime.bus, runtime, runtime.store)
            patch.setattr(assembly, "_build_assembly", lambda *_: candidate)
            if phase == "runtime":
                patch.setattr(runtime.browser.transfers, "purge", block)
            patch.setattr(local_cli, "start_local_cli", block)
            async with asyncio.timeout(5):
                task = asyncio.create_task(init_gateway_extensions(runtime.channel, runtime.config))
                await started.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

        assert assembly.get_gateway_runtime() is None
        assert not runtime._data_store_bound
        assert not runtime._builtin_ids
        assert runtime._closed

        # The CLI is optional; a failed CLI start must not undo a healthy retry.
        monkeypatch.setattr(local_cli, "start_local_cli", AsyncMock(side_effect=OSError("unavailable")))
        channel = Channel()
        replacement = await init_gateway_extensions(channel, runtime.config)
        assert replacement.channel is channel
        assert await init_gateway_extensions(channel, runtime.config) is replacement
    finally:
        await assembly.shutdown_gateway_extensions()
        if not runtime._closed:
            await runtime.shutdown()


async def test_failed_channel_hook_rolls_back_started_runtime(tmp_path, monkeypatch, isolated_assembly):
    runtime = _runtime(tmp_path)
    candidate = assembly.GatewayAssembly(runtime.bus, runtime, runtime.store)
    monkeypatch.setattr(assembly, "_build_assembly", lambda *_: candidate)

    def broken_hook(callback):
        raise RuntimeError("cannot register disconnect hook")

    monkeypatch.setattr(runtime.channel, "on_disconnect", broken_hook, raising=False)
    assert await init_gateway_extensions(runtime.channel, runtime.config) is None
    assert assembly.get_gateway_runtime() is None
    assert runtime._closed
    assert not runtime._data_store_bound


@pytest.mark.parametrize("fail_start", [False, True])
async def test_install_waits_for_rollback_despite_repeated_cancellation(
    tmp_path, monkeypatch, isolated_assembly, caplog, fail_start,
):
    started = asyncio.Event()
    closing = asyncio.Event()
    release = asyncio.Event()

    async def start():
        started.set()
        if fail_start:
            raise OSError("startup failed")
        await asyncio.Event().wait()

    async def shutdown():
        closing.set()
        await release.wait()
        raise OSError("shutdown failed")

    runtime = _runtime(tmp_path)
    monkeypatch.setattr(runtime, "start", start)
    monkeypatch.setattr(runtime, "shutdown", shutdown)
    candidate = assembly.GatewayAssembly(runtime.bus, runtime, runtime.store)
    monkeypatch.setattr(assembly, "_build_assembly", lambda *_: candidate)
    async with asyncio.timeout(5):
        task = asyncio.create_task(init_gateway_extensions(runtime.channel, runtime.config))
        await (closing if fail_start else started).wait()
        task.cancel("first")
        await closing.wait()
        try:
            await asyncio.sleep(0)
            task.cancel("second")
            await asyncio.sleep(0)
            assert not task.done()
            assert assembly._LOCK.locked()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError, match="first"):
            await task
        assert "install rollback failed" in caplog.text
