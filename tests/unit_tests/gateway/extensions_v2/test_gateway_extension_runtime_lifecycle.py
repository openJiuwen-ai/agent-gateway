# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway extension runtime lifecycle: start once, stop once, never restart."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE

from agent_gateway.extensions_v2 import assembly, bootstrap, init_gateway_extensions
from agent_gateway.extensions_v2.config import GatewayExtensionConfig
from agent_gateway.extensions_v2.loader import LoadedPackage
from agent_gateway.extensions_v2.management import local_cli
from agent_gateway.extensions_v2.models import EVENT_GATEWAY_REQUEST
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


def _config(tmp_path: Path, *, enabled: bool = True) -> GatewayExtensionConfig:
    return GatewayExtensionConfig(
        enabled=enabled,
        install_dir=tmp_path / "pkgs",
        data_dir=tmp_path / "data",
        recovery_data_dir=tmp_path / "recovery",
    )


def _runtime(tmp_path: Path, *, enabled: bool = True) -> GatewayRuntime:
    return GatewayRuntime(channel=Channel(), config=_config(tmp_path, enabled=enabled))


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


def _trace_handlers(bus, monkeypatch):
    registered, attempts, removed = {}, [], []
    register, unregister = bus.register_event_handler, bus.unregister_event_handler

    def add(event_type, *args, **kwargs):
        handler_id = register(event_type, *args, **kwargs)
        registered[handler_id] = event_type
        return handler_id

    def remove(handler_id):
        attempts.append(handler_id)
        unregister(handler_id)
        removed.append(handler_id)

    monkeypatch.setattr(bus, "register_event_handler", add)
    monkeypatch.setattr(bus, "unregister_event_handler", remove)
    return registered, attempts, removed


async def test_shutdown_removes_user_and_request_handlers_without_touching_frozen_build(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    registered, attempts, removed = _trace_handlers(runtime.bus, monkeypatch)
    await runtime.start()
    runtime.publish(_package(tmp_path))

    assert runtime.user_handler_count == 1
    assert {OPS_BUILD_EVENT_TYPE, EVENT_GATEWAY_REQUEST, "ui.ready"} <= set(registered.values())
    # Package preparation already removed its temporary handler.
    expected = {key for key, event in registered.items() if event != OPS_BUILD_EVENT_TYPE} - set(removed)
    assert {registered[key] for key in expected} == {EVENT_GATEWAY_REQUEST, "ui.ready"}
    attempts.clear()
    removed.clear()
    await runtime.shutdown()
    await runtime.shutdown()
    assert attempts == removed and len(removed) == len(expected) and set(removed) == expected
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


async def test_shutdown_releases_installed_runtime_even_when_cli_close_fails(
    tmp_path, monkeypatch, isolated_assembly,
):
    error = OSError("CLI close failed")
    cli = SimpleNamespace(close=AsyncMock(side_effect=error))
    monkeypatch.setattr(local_cli, "start_local_cli", AsyncMock(return_value=cli))
    runtime = await init_gateway_extensions(Channel(), _config(tmp_path))
    assert runtime is not None
    try:
        runtime.publish(_package(tmp_path))
        assert runtime.user_handler_count == 1 and runtime._data_store_bound
        with pytest.raises(OSError) as raised:
            await assembly.shutdown_gateway_extensions()
        assert raised.value is error
        await assembly.shutdown_gateway_extensions()
        cli.close.assert_awaited_once()
        assert assembly.get_gateway_runtime() is None
        assert runtime._closed and not runtime._data_store_bound
        assert runtime.user_handler_count == 0 and not runtime._builtin_ids
    finally:
        if not runtime._closed:
            await runtime.shutdown()


@pytest.mark.parametrize("phase", ["cli", "runtime"])
async def test_shutdown_waits_for_both_stages_despite_repeated_cancellation(
    monkeypatch, isolated_assembly, phase, caplog,
):
    entered, release = asyncio.Event(), asyncio.Event()
    steps = []

    async def close(name):
        steps.append((name, assembly._LOCK.locked()))
        if name == phase:
            entered.set()
            await release.wait()
        steps.append((name, "finished"))
        if name == "runtime":
            raise OSError("runtime close failed")

    runtime = SimpleNamespace(shutdown=lambda: close("runtime"))
    monkeypatch.setattr(assembly, "_ASSEMBLY", SimpleNamespace(runtime=runtime))
    monkeypatch.setattr(assembly, "_LOCAL_CLI", SimpleNamespace(close=lambda: close("cli")))
    async with asyncio.timeout(5):
        task = asyncio.create_task(assembly.shutdown_gateway_extensions())
        try:
            await entered.wait()
            assert assembly.get_gateway_runtime() is None and assembly._LOCAL_CLI is None
            task.cancel("first")
            await asyncio.sleep(0)
            task.cancel("second")
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError, match="first"):
            await task
    assert steps == [("cli", True), ("cli", "finished"), ("runtime", False), ("runtime", "finished")]
    assert "runtime shutdown also failed: OSError" in caplog.text


@pytest.mark.parametrize("with_cli", [False, True])
async def test_shutdown_keeps_first_error_and_leaves_replacement_alone(
    monkeypatch, isolated_assembly, caplog, with_cli,
):
    replacement = SimpleNamespace(runtime=AsyncMock())
    new_cli = AsyncMock()

    async def shutdown():
        assert not assembly._LOCK.locked()
        monkeypatch.setattr(assembly, "_ASSEMBLY", replacement)
        monkeypatch.setattr(assembly, "_LOCAL_CLI", new_cli)
        raise ValueError("runtime close failed")

    monkeypatch.setattr(assembly, "_ASSEMBLY", SimpleNamespace(runtime=SimpleNamespace(shutdown=shutdown)))
    if with_cli:
        cli = SimpleNamespace(close=AsyncMock(side_effect=OSError("first")))
        monkeypatch.setattr(assembly, "_LOCAL_CLI", cli)
    with pytest.raises(OSError if with_cli else ValueError):
        await assembly.shutdown_gateway_extensions()
    if with_cli:
        assert "runtime shutdown also failed: ValueError" in caplog.text
    assert assembly.get_gateway_assembly() is replacement and assembly._LOCAL_CLI is new_cli
    new_cli.close.assert_not_awaited()
    replacement.runtime.shutdown.assert_not_awaited()


async def test_shutdown_cancelled_before_lock_leaves_resources_owned(monkeypatch, isolated_assembly):
    current = SimpleNamespace(runtime=AsyncMock())
    cli = AsyncMock()
    monkeypatch.setattr(assembly, "_ASSEMBLY", current)
    monkeypatch.setattr(assembly, "_LOCAL_CLI", cli)
    async with assembly._LOCK:
        task = asyncio.create_task(assembly.shutdown_gateway_extensions())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert assembly.get_gateway_assembly() is current and assembly._LOCAL_CLI is cli
    await assembly.shutdown_gateway_extensions()
    cli.close.assert_awaited_once()
    current.runtime.shutdown.assert_awaited_once()


@pytest.mark.parametrize("phase", ["register_build", "register_request", "build", "after_build"])
async def test_failed_install_rolls_back_only_mutable_handlers(tmp_path, monkeypatch, isolated_assembly, phase):
    runtime = _runtime(tmp_path)
    registered, attempts, removed = _trace_handlers(runtime.bus, monkeypatch)
    candidate = assembly.GatewayAssembly(runtime.bus, runtime, runtime.store)
    monkeypatch.setattr(assembly, "_build_assembly", lambda *_: candidate)

    def fail(*args):
        raise RuntimeError(phase)

    if phase == "register_build":
        monkeypatch.setattr(runtime.webui, "register_handlers", fail)
    elif phase == "register_request":
        monkeypatch.setattr(bootstrap, "build_host_request_handler", fail)
    elif phase == "build":
        monkeypatch.setattr(runtime.bus, "trigger", AsyncMock(side_effect=fail))
    else:
        monkeypatch.setattr(runtime.browser.transfers, "purge", AsyncMock(side_effect=fail))

    assert await init_gateway_extensions(runtime.channel, runtime.config) is None
    assert OPS_BUILD_EVENT_TYPE in registered.values()
    if phase != "register_build":
        assert EVENT_GATEWAY_REQUEST in registered.values()
    expected = [key for key, event in registered.items() if phase != "after_build" or event != OPS_BUILD_EVENT_TYPE]
    assert attempts == removed == expected
    assert runtime._closed and not runtime._data_store_bound


async def test_request_handler_removal_failure_is_reported_and_does_not_stop_cleanup(tmp_path, monkeypatch, caplog):
    runtime = _runtime(tmp_path)
    registered, _, removed = _trace_handlers(runtime.bus, monkeypatch)
    await runtime.start()
    first, *remaining = [key for key, event in registered.items() if event == EVENT_GATEWAY_REQUEST]
    unregister = runtime.bus.unregister_event_handler

    def fail_first(handler_id):
        if handler_id == first:
            raise OSError("unavailable")
        unregister(handler_id)

    monkeypatch.setattr(runtime.bus, "unregister_event_handler", fail_first)
    await runtime.shutdown()
    assert f"failed to unregister {first}" in caplog.text
    assert remaining and removed == remaining
    assert not runtime._data_store_bound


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
