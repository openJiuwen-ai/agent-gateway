# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Standalone enable acknowledgements from the Web management entry point."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.message import ReqMethod
from openjiuwen.core.events import PackageInstallOutcome

from agent_gateway.channel_manager.web import extension_package_handlers as handlers
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.config import GatewayExtensionConfig
from agent_gateway.extensions_v2.management.install_state import ExtensionInstallRecord, ExtensionInstallState
from agent_gateway.extensions_v2.runtime import GatewayRuntime
from tests.unit_tests.gateway.extensions_v2.test_gateway_package_management import Channel


PACKAGE = "workswarm-theme"
VERSION = "2.2.6"


def outcome(status="success", version=VERSION, container="", package_id=PACKAGE):
    return PackageInstallOutcome(
        event_id="load", operation="install", package_id=package_id, version=version,
        status=status, active=status == "success", enabled=True,
        error="theme entry is invalid" if status == "failed" else "", container_id=container,
    )


@pytest.fixture
def enable(tmp_path, monkeypatch):
    directory = tmp_path / "extensions"
    store = ExtensionInstallState.for_install_dir(directory)
    store.upsert(ExtensionInstallRecord(
        package_id=PACKAGE, version=VERSION, origin="user", domain="gateway",
        active=False, enabled=False, status="disabled",
    ))
    channel = Channel()
    runtime = GatewayRuntime(
        channel=channel, config=GatewayExtensionConfig(install_dir=directory, dependency_timeout=1.0),
    )
    runtime.sync_container_members = AsyncMock(return_value=[])
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    monkeypatch.setattr(handlers, "_SYNC_POLL_SECONDS", 0.002)
    client = SimpleNamespace(server_ready=True)
    handlers.register_extension_package_handlers(channel, lambda: client)

    async def request(report_status="SUCCESS"):
        async def acknowledge(envelope):
            assert envelope.params == {"package_id": PACKAGE, "enable": True}
            if report_status == "SUCCESS":
                store.mark(PACKAGE, version=VERSION, status="pending", active=True, enabled=True)
            report = {
                "operation": "enable", "package_id": PACKAGE, "status": report_status,
                "error": None if report_status == "SUCCESS" else {"message": "agent rejected"},
            }
            return SimpleNamespace(ok=True, payload={"reports": [report]})

        client.send_request = acknowledge
        await channel.methods[ReqMethod.EXTENSIONS_V2_SET_ENABLED.value](
            None, "enable", {"package_id": PACKAGE, "enable": True}, None, None,
        )
        response = channel.responses[-1]
        assert response["ok"]
        return response["payload"]["reports"][0]

    return store, runtime, request


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["success", "failed"])
async def test_enable_uses_target_loader_outcome(enable, status):
    _, runtime, request = enable
    runtime.sync_container_members.return_value = [outcome(status)]
    report = await request()
    if status == "failed":
        assert report["status"] == "FAILED"
        assert report["error"]["message"] == "theme entry is invalid"
    else:
        assert report["status"] == "SUCCESS"


@pytest.mark.asyncio
@pytest.mark.parametrize("final", ["active", "failed", "disabled", "removed"])
async def test_pending_enable_waits_for_same_standalone_instance(enable, final):
    store, runtime, request = enable
    started = asyncio.Event()

    async def first_sync():
        started.set()
        return [outcome(version="1.0.0"), outcome(container="demo.bundle"), outcome(package_id="another")]

    runtime.sync_container_members.side_effect = first_sync
    task = asyncio.create_task(request())
    try:
        await started.wait()
        await asyncio.sleep(0.015)
        assert not task.done()
        if final == "removed":
            store.remove(PACKAGE, VERSION)
        else:
            if final == "active":
                root = runtime.config.install_dir / PACKAGE / VERSION
                runtime.active_record = Mock(return_value=SimpleNamespace(version=VERSION, root=root))
            store.mark(PACKAGE, version=VERSION, active=final == "active", enabled=final == "active",
                       status=final, error="dependency rejected" if final == "failed" else "")
        report = await asyncio.wait_for(task, timeout=1.0)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    if final == "active":
        assert report["status"] == "SUCCESS"
    else:
        assert report["status"] == "FAILED"
        if final == "failed":
            assert report["error"]["message"] == "dependency rejected"
    runtime.sync_container_members.assert_awaited_once()


@pytest.mark.asyncio
async def test_pending_conflict_bypasses_both_member_sync_and_ack_wait(enable):
    store, runtime, _ = enable
    runtime.config = replace(runtime.config, dependency_timeout=300.0)
    runtime.sync_container_members.side_effect = AssertionError("No load was admitted")
    callback = handlers._standalone_enable_reply({"package_id": PACKAGE, "enable": True})
    payload = {"pending_conflict": True, "reports": []}
    assert await asyncio.wait_for(callback(payload), timeout=1.0) == payload
    await handlers._sync_after_management(True, payload)
    runtime.sync_container_members.assert_not_awaited()
    assert store.get(PACKAGE, VERSION).status == "disabled"


@pytest.mark.asyncio
async def test_web_enable_ack_does_not_use_the_full_startup_wait(enable, monkeypatch):
    _, runtime, request = enable
    runtime.config = replace(runtime.config, dependency_timeout=300.0)
    monkeypatch.setattr(handlers, "_ENABLE_ACK_TIMEOUT", 0.02)
    report = await asyncio.wait_for(request(), timeout=1.0)
    assert report["error"]["code"] == "EXTENSION_ENABLE_TIMEOUT"


@pytest.mark.asyncio
async def test_enable_timeout_leaves_retryable_record(enable):
    store, runtime, request = enable
    runtime.config = replace(runtime.config, dependency_timeout=0.015)
    report = await asyncio.wait_for(request(), timeout=1.0)
    assert report["status"] == "FAILED"
    assert report["error"]["code"] == "EXTENSION_ENABLE_TIMEOUT"
    assert VERSION in report["error"]["message"]
    assert store.get(PACKAGE, VERSION).status == "pending"


@pytest.mark.asyncio
async def test_enable_preserves_agentserver_rejection(enable):
    _, runtime, request = enable
    report = await request("FAILED")
    assert report["error"] == {"message": "agent rejected"}
    runtime.sync_container_members.assert_awaited_once()


@pytest.mark.asyncio
async def test_timeout_does_not_cancel_inflight_load(enable):
    store, runtime, request = enable
    runtime.config = replace(runtime.config, dependency_timeout=0.02)
    resume = asyncio.Event()
    finished = asyncio.Event()

    async def slow_load():
        await resume.wait()
        store.mark(PACKAGE, version=VERSION, active=True, enabled=True, status="active")
        finished.set()
        return [outcome()]

    runtime.sync_container_members.side_effect = slow_load
    try:
        report = await asyncio.wait_for(request(), timeout=1.0)
        assert report["error"]["code"] == "EXTENSION_ENABLE_TIMEOUT"
        assert store.get(PACKAGE, VERSION).status == "pending"
        resume.set()
        await asyncio.wait_for(finished.wait(), timeout=1.0)
        assert store.get(PACKAGE, VERSION).status == "active"
    finally:
        resume.set()
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_active_claim_alone_does_not_prove_target_was_loaded(enable):
    store, runtime, request = enable
    runtime.config = replace(runtime.config, dependency_timeout=0.04)

    async def claimed_only():
        store.mark(PACKAGE, version=VERSION, active=True, enabled=True, status="active")
        return []

    runtime.sync_container_members.side_effect = claimed_only
    report = await request()
    assert report["error"]["code"] == "EXTENSION_ENABLE_TIMEOUT"


@pytest.mark.asyncio
async def test_runtime_shutdown_releases_waiter_and_cancels_sync(enable):
    _, runtime, request = enable
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def load():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    runtime.sync_container_members.side_effect = load
    task = asyncio.create_task(request())
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await runtime.shutdown()
    report = await asyncio.wait_for(task, timeout=1.0)
    assert stopped.is_set()
    assert report["error"]["code"] == "SERVICE_UNAVAILABLE"
