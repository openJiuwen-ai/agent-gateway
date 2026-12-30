# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway package management over the shared ``extension_pkgs`` store."""

from __future__ import annotations

import asyncio
import json
import sys
import types
import zipfile
from dataclasses import replace
from pathlib import Path
from shutil import rmtree
from types import SimpleNamespace

import pytest
import yaml

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.extension import ExtensionFailure
from openjiuwen.core.extension.schema.manifest import Manifest

from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.config import GatewayExtensionConfig
from agent_gateway.extensions_v2.loader import LoadedPackage
from agent_gateway.extensions_v2.management.install_state import (
    ActiveInstance,
    ExtensionInstallRecord,
    ExtensionInstallState,
)
from agent_gateway.extensions_v2.management.registry import GatewayPackageManager
from agent_gateway.extensions_v2.registry import HandlerDeclaration
from agent_gateway.extensions_v2.runtime import GatewayRuntime


class Channel:
    """Minimal channel: methods, responses and connection ids."""

    channel_id = "web"

    def __init__(self) -> None:
        self.methods: dict[str, object] = {}
        self.responses: list[dict] = []

    def register_method(self, name: str, handler) -> None:
        self.methods[name] = handler

    async def ensure_ws_id(self, ws) -> str:
        if not getattr(ws, "_jiuwen_ws_id", ""):
            ws._jiuwen_ws_id = "ws-1"
        return ws._jiuwen_ws_id

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append(
            {"id": req_id, "ok": ok, "payload": payload or {}, "error": error, "code": code}
        )


ENTRY = """\
class Extension:
    def register(self, registrar):
        async def handler(event, ops, next_handler):
            return await next_handler(event)

        registrar.register_event_handler("gateway.request", handler, {}, "user")


def create_extension():
    return Extension()
"""

BAD_ENTRY = """\
class Extension:
    def register(self, registrar):
        async def handler(event, ops, next_handler):
            return await next_handler(event)

        registrar.register_event_handler("gateway.request", handler, {}, "user")
        registrar.register_event_handler("not.a.gateway.event", handler, {}, "user")


def create_extension():
    return Extension()
"""


def _package_zip(
    tmp_path: Path,
    *,
    package_id: str = "demo.gateway",
    domain: str = "gateway",
    version: str = "0.1.0",
    entry: str = ENTRY,
    enable: bool | None = None,
    requires: dict | None = None,
) -> Path:
    source = tmp_path / "src" / package_id / version
    source.mkdir(parents=True)
    manifest_document = {
        "package_type": "extension",
        "schemaVersion": 1,
        "package": {"id": package_id, "version": version, "domain": domain},
        "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
    }
    if enable is not None:
        manifest_document["enable"] = enable
    if requires is not None:
        manifest_document["requires"] = requires
    manifest = json.dumps(manifest_document)
    (source / "manifest.json").write_text(manifest, encoding="utf-8")
    (source / "extension.py").write_text(entry, encoding="utf-8")
    archive = tmp_path / f"{package_id}-{version}.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for file in source.iterdir():
            bundle.write(file, file.name)
    return archive








async def _runtime(tmp_path: Path) -> GatewayRuntime:
    runtime = GatewayRuntime(
        channel=Channel(),
        config=GatewayExtensionConfig(
            install_dir=tmp_path / "extension_pkgs",
            recovery_data_dir=tmp_path / "extension",
        ),
    )
    await runtime.start()
    return runtime


async def test_gateway_package_install_publish_and_uninstall(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")

    reports = await manager.install([_package_zip(tmp_path)])

    assert [report.status for report in reports] == ["SUCCESS"]
    assert runtime.user_handler_count == 1
    assert [package.package_id for package in runtime.active_packages()] == ["demo.gateway"]
    state = manager.query()
    assert state["installed_packages"][0]["package_id"] == "demo.gateway"
    assert state["installed_packages"][0]["domain"] == "gateway"
    assert state["active"][0]["version"] == "0.1.0"

    report = await manager.uninstall("demo.gateway")

    assert report.status == "SUCCESS"
    assert runtime.user_handler_count == 0
    assert manager.installed() == []


async def test_gateway_install_switches_to_a_new_version_and_rejects_the_same_one(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")
    await manager.install([_package_zip(tmp_path)])

    upgraded = await manager.install([_package_zip(tmp_path, version="0.2.0")])

    assert [report.status for report in upgraded] == ["SUCCESS"]
    assert (tmp_path / "extension_pkgs" / "demo.gateway" / "0.1.0").is_dir()
    assert (tmp_path / "extension_pkgs" / "demo.gateway" / "0.2.0").is_dir()
    assert runtime.active_record("demo.gateway").version == "0.2.0"

    duplicate = await manager.install([_package_zip(tmp_path / "again", version="0.2.0")])

    assert duplicate[0].status == "FAILED"
    assert duplicate[0].error.code == "EXTENSION_PACKAGE_EXISTS"


async def test_gateway_uninstall_one_version_keeps_the_other(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")
    await manager.install([_package_zip(tmp_path)])
    await manager.install([_package_zip(tmp_path, version="0.2.0")])

    report = await manager.uninstall("demo.gateway", "0.2.0")

    assert report.status == "SUCCESS"
    assert (tmp_path / "extension_pkgs" / "demo.gateway" / "0.1.0").is_dir()
    assert not (tmp_path / "extension_pkgs" / "demo.gateway" / "0.2.0").exists()
    assert runtime.active_record("demo.gateway") is None


HELPER_ENTRY = """\
from .helpers import ANSWER


class Extension:
    def register(self, registrar):
        async def handler(event, ops, next_handler):
            return await next_handler(event)

        registrar.register_event_handler("gateway.request", handler, {}, "user")


def create_extension():
    return Extension()
"""


def _helper_package_zip(folder: Path, answer: str) -> Path:
    """demo.gateway 0.1.0 whose entry imports a sibling module holding ``answer``."""
    source = folder / "src"
    source.mkdir(parents=True)
    (source / "manifest.json").write_text(json.dumps({
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": "demo.gateway", "version": "0.1.0", "domain": "gateway"},
        "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
    }), encoding="utf-8")
    (source / "extension.py").write_text(HELPER_ENTRY, encoding="utf-8")
    (source / "helpers.py").write_text(f"ANSWER = {answer!r}\n", encoding="utf-8")
    archive = folder / "demo.gateway-0.1.0.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for file in source.iterdir():
            bundle.write(file, file.name)
    return archive


async def test_reinstalling_the_same_version_loads_fresh_submodules(tmp_path):
    """Each load uses new module names, so a reinstall at the same path never reuses cached sibling modules."""
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")
    try:
        for answer in ("first", "second"):
            reports = await manager.install([_helper_package_zip(tmp_path / answer, answer)])
            assert [report.status for report in reports] == ["SUCCESS"]
            [package] = runtime.active_packages()
            assert package.handlers[0].handler.__globals__["ANSWER"] == answer
            assert (await manager.uninstall("demo.gateway")).status == "SUCCESS"
    finally:
        await runtime.shutdown()


def _package_modules(package) -> list[str]:
    roots = package.module_names
    return [name for name in sys.modules if any(name == root or name.startswith(root + ".") for root in roots)]


async def test_released_loads_leave_sys_modules(tmp_path):
    """Loads no longer accumulate: each release drops the modules of its own load (S_01 invariant 11)."""
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")
    loads = []
    try:
        for index in range(6):
            reports = await manager.install([_helper_package_zip(tmp_path / f"load{index}", f"answer{index}")])
            assert [report.status for report in reports] == ["SUCCESS"]
            [package] = runtime.active_packages()
            assert len(_package_modules(package)) >= 2  # entry package and the helpers submodule
            loads.append(package)
            assert (await manager.uninstall("demo.gateway")).status == "SUCCESS"
            assert _package_modules(package) == []
        assert all(_package_modules(package) == [] for package in loads)

        await manager.install([_helper_package_zip(tmp_path / "reload", "kept")])
        assert (await manager.reload("demo.gateway")).status == "SUCCESS"
        [current] = runtime.active_packages()
        assert _package_modules(current) and all(_package_modules(package) == [] for package in loads)
    finally:
        await runtime.shutdown()
    assert _package_modules(current) == []


async def test_modules_stay_until_running_handlers_finish(tmp_path):
    runtime = await _runtime(tmp_path)
    started, resume = asyncio.Event(), asyncio.Event()
    root = tmp_path / "slow"
    root.mkdir()
    module_name = "jiuwenswarm_gateway_ext_test_slow"
    sys.modules[module_name] = types.ModuleType(module_name)

    async def slow(event, ops, next_handler):
        started.set()
        await resume.wait()
        return await next_handler(event)

    package = LoadedPackage(package_id="demo.slow", version="1.0.0", root=root, module_names=(module_name,),
                            handlers=(HandlerDeclaration("gateway.request", slow, {}, "slow"),))
    try:
        runtime.publish(package)
        request = asyncio.create_task(runtime.intercept(SimpleNamespace(closed=False), "req", "ping", {}))
        await started.wait()
        runtime.unpublish("demo.slow")
        assert module_name in sys.modules, "a running handler keeps its modules"
        resume.set()
        await request
        assert module_name not in sys.modules
    finally:
        sys.modules.pop(module_name, None)
        await runtime.shutdown()
async def test_gateway_disabled_package_keeps_the_copy_without_publishing(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")

    reports = await manager.install([_package_zip(tmp_path, enable=False)])

    assert [report.status for report in reports] == ["SUCCESS"]
    assert runtime.user_handler_count == 0
    assert manager.owns("demo.gateway")

    enabled = await manager.set_enabled("demo.gateway", True)

    assert enabled.status == "SUCCESS"
    assert runtime.user_handler_count == 1
    disabled = await manager.set_enabled("demo.gateway", False)
    assert disabled.status == "SUCCESS"
    assert runtime.user_handler_count == 0


async def test_pending_enable_is_detected_and_can_be_uninstalled(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        archive = _package_zip(tmp_path, enable=False,
                               requires={"packages": [{"id": "missing", "version": ">=1.0.0"}]})
        assert (await manager.install([archive]))[0].status == "SUCCESS"
        manager._diagnostics.set_pending_enable("gateway", "demo.gateway", "0.1.0")
        issues = await manager.conflict_snapshot()
        assert len(issues) == 1 and issues[0]["options"] == ["demo.gateway"]
        await manager.resolve_conflict(issues[0]["id"], "demo.gateway", action="uninstall")
        assert not (manager.install_dir / "demo.gateway" / "0.1.0").exists()
        assert manager._diagnostics.pending_enables() == {}
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_stale_pending_enable_cannot_block_queries_or_replace_running_version(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        manager._diagnostics.set_pending_enable("gateway", "demo.gateway", "0.2.0")
        assert await manager.conflict_snapshot() == []
        assert manager._diagnostics.pending_enables() == {}
        assert runtime.active_record("demo.gateway").version == "0.1.0"
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_uninstall_conflicting_gateway_upgrade_keeps_running_old_version(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        old = _package_zip(tmp_path / "old", version="0.1.0")
        new = _package_zip(tmp_path / "new", version="0.2.0", enable=False,
                           requires={"packages": [{"id": "missing", "version": ">=1.0.0"}]})
        assert (await manager.install([old]))[0].status == "SUCCESS"
        assert (await manager.install([new]))[0].status == "SUCCESS"
        running = runtime.active_record("demo.gateway")
        assert running is not None and running.version == "0.1.0"
        manager._diagnostics.set_pending_enable("gateway", "demo.gateway", "0.2.0")
        issue = (await manager.conflict_snapshot())[0]
        await manager.resolve_conflict(issue["id"], "demo.gateway", action="uninstall")
        assert (await manager._report.read_packages())["demo.gateway"].active_version == "0.1.0"
        assert not (manager.install_dir / "demo.gateway" / "0.2.0").exists()
        active = runtime.active_record("demo.gateway")
        assert active is not None and active.version == running.version
        assert (manager.install_dir / "demo.gateway" / "0.1.0").is_dir()
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_enable_version_republishes_a_disabled_copy_and_persists_enablement(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = runtime.packages
    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        assert (await manager.disable_version("demo.gateway", "0.1.0")).status == "SUCCESS"
        assert runtime.active_record("demo.gateway") is None

        report = await manager.enable_version("demo.gateway", "0.1.0")

        assert report.status == "SUCCESS"
        active = runtime.active_record("demo.gateway")
        assert active is not None and active.version == "0.1.0"
        assert json.loads((Path(active.root) / "manifest.json").read_text())["enable"] is True
    finally:
        await runtime.shutdown()


async def test_installing_a_disabled_copy_releases_an_active_gateway_package(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")
    await manager.install([_package_zip(tmp_path / "enabled")])
    assert runtime.user_handler_count == 1

    reports = await manager.install([_package_zip(tmp_path / "disabled", version="0.2.0", enable=False)])

    assert [report.status for report in reports] == ["SUCCESS"]
    assert runtime.user_handler_count == 0
    manifest = json.loads(
        (tmp_path / "extension_pkgs" / "demo.gateway" / "0.2.0" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["enable"] is False

    # Enabling again has to activate the newer copy instead of reporting the running one.
    enabled = await manager.set_enabled("demo.gateway", True)
    assert enabled.status == "SUCCESS"
    assert runtime.user_handler_count == 1
    assert runtime.active_record("demo.gateway").version == "0.2.0"


async def test_reload_of_a_disabled_gateway_package_succeeds_without_enabling_it(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")
    await manager.install([_package_zip(tmp_path, enable=False)])

    report = await manager.reload("demo.gateway")

    assert report.status == "SUCCESS"
    assert report.error is None
    assert runtime.user_handler_count == 0
    manifest = json.loads(
        (tmp_path / "extension_pkgs" / "demo.gateway" / "0.1.0" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["enable"] is False


async def test_agent_package_is_rejected_without_copying(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")

    reports = await manager.install([_package_zip(tmp_path, package_id="demo.agent", domain="agentserver")])

    assert [report.status for report in reports] == ["FAILED"]
    assert reports[0].error.code == "EXTENSION_DOMAIN_MISMATCH"
    assert manager.installed() == []
    assert runtime.user_handler_count == 0


async def test_reload_republishes_the_installed_copy(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")
    await manager.install([_package_zip(tmp_path)])
    runtime.unpublish("demo.gateway")
    assert runtime.user_handler_count == 0

    report = await manager.reload("demo.gateway")

    assert report.status == "SUCCESS"
    assert runtime.user_handler_count == 1








async def test_partial_registration_failure_rolls_the_package_back(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")

    reports = await manager.install([_package_zip(tmp_path, entry=BAD_ENTRY)])

    assert [report.status for report in reports] == ["FAILED"]
    assert reports[0].error.code == "EXTENSION_LOAD_FAILED"
    assert runtime.user_handler_count == 0
    assert runtime.active_packages() == ()
    assert manager.installed() == []


async def test_uninstall_reports_failure_when_the_copy_cannot_be_deleted(tmp_path, monkeypatch):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")
    await manager.install([_package_zip(tmp_path)])

    def deny_delete(package_id: str, version: str) -> None:
        raise ExtensionFailure(
            StatusCode.EXTENSION_INSTALL_COPY_FAILED,
            reason="file is locked",
        )

    monkeypatch.setattr(manager._store, "remove_installed", deny_delete)

    report = await manager.uninstall("demo.gateway")

    assert report.status == "FAILED"
    assert report.error.code == "EXTENSION_INSTALL_COPY_FAILED"
    assert runtime.user_handler_count == 0
    assert manager.installed() != []


async def test_uninstall_retries_a_transient_delete_lock(tmp_path, monkeypatch):
    runtime = await _runtime(tmp_path)
    manager = GatewayPackageManager(runtime, tmp_path / "extension_pkgs")
    await manager.install([_package_zip(tmp_path)])
    original = manager._store.remove_installed
    calls = {"count": 0}

    def flaky(package_id: str, version: str) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise ExtensionFailure(StatusCode.EXTENSION_INSTALL_COPY_FAILED, reason="file is locked")
        original(package_id, version)

    monkeypatch.setattr(manager._store, "remove_installed", flaky)

    report = await manager.uninstall("demo.gateway")

    assert report.status == "SUCCESS"
    assert calls["count"] == 2
    assert manager.installed() == []














































# ── shared install report (production path) ──────────────────────────────────


def _report_path(tmp_path: Path) -> Path:
    return tmp_path / "extension" / "extension_install_report.yaml"


async def _reported_manager(tmp_path: Path, runtime: GatewayRuntime | None = None) -> GatewayPackageManager:
    runtime = runtime or await _runtime(tmp_path)
    manager = GatewayPackageManager(
        runtime,
        tmp_path / "extension_pkgs",
        report_path=_report_path(tmp_path),
        poll_interval=0.05,
        dependency_timeout=5.0,
        lock_timeout=2.0,
    )
    await manager.init()
    return manager


async def test_reported_conflict_stages_then_installs_disabled_candidate(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        source = _package_zip(
            tmp_path, requires={"packages": [{"id": "missing", "version": ">=1.0.0"}]},
        )
        assert await manager.install([source]) == []
        assert manager.gateway_installed("demo.gateway") == []
        issue = (await manager.conflict_snapshot())[0]
        assert issue["options"] == ["demo.gateway"]
        assert "missing" in issue["message"]

        result = await manager.resolve_conflict(issue["id"], "demo.gateway")

        assert result["conflicts"] == []
        root = manager.gateway_installed("demo.gateway")[0].root
        assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["enable"] is False
        assert runtime.user_handler_count == 0
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_reported_disabled_copy_skips_enable_conditions(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        source = _package_zip(
            tmp_path, enable=False,
            requires={"host": ">=99.0.0", "packages": [{"id": "missing", "version": ">=1.0.0"}]},
        )
        report = (await manager.install([source]))[0]

        assert report.status == "SUCCESS"
        assert runtime.user_handler_count == 0
        assert (await manager.set_enabled("demo.gateway", True)).status == "FAILED"
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_startup_conflict_disables_the_selected_newest_version(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        for version in ("0.1.0", "0.2.0"):
            archive = _package_zip(
                tmp_path / version, version=version,
                requires={"host": ">=99.0.0"} if version == "0.2.0" else None,
            )
            root = manager.install_dir / "demo.gateway" / version
            root.mkdir(parents=True)
            with zipfile.ZipFile(archive) as package:
                package.extractall(root)
        assert await manager.load_installed() == []
        issue = (await manager.conflict_snapshot())[0]

        manager._diagnostics.replace_domain("agentserver", manager._diagnostics.issues())
        result = await manager.resolve_conflict(issue["id"], "demo.gateway")

        assert result["conflicts"] == []
        old = json.loads((manager.install_dir / "demo.gateway/0.1.0/manifest.json").read_text())
        newest = json.loads((manager.install_dir / "demo.gateway/0.2.0/manifest.json").read_text())
        assert old.get("enable", True) is True
        assert newest["enable"] is False
        assert runtime.active_packages() == ()
    finally:
        await manager.close()
        await runtime.shutdown()


@pytest.mark.parametrize("direct_close", [False, True])
async def test_stopping_conflict_retry_keeps_staged_work_for_restart(tmp_path, direct_close):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        archive = _package_zip(tmp_path, requires={"host": ">=99.0.0"})
        assert await manager.install([archive]) == []
        staged = manager._diagnostics.candidates("gateway")
        manager._diagnostics.set_pending_enable("gateway", "demo.other", "0.1.0")
        pending = manager._diagnostics.pending_enables()
        retry = manager._conflict_retry_task
        assert staged and retry is not None

        if direct_close:
            await manager.close()
        else:
            await manager.begin_shutdown()
        assert retry.cancelled()
        manager._start_conflict_retry()
        assert manager._conflict_retry_task is None
        assert manager._diagnostics.candidates("gateway") == staged
        assert manager._diagnostics.pending_enables() == pending
        assert all(root.is_dir() for _, root in staged)
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_runtime_keeps_handlers_until_conflict_retry_cleanup_finishes(tmp_path, monkeypatch):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    runtime._management = manager
    entered, cancelling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    closing = []

    async def retry():
        async with manager._lock:
            entered.set()
            try:
                await release.wait()
            finally:
                cancelling.set()
                await release.wait()

    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        monkeypatch.setattr(manager, "_retry_conflicts", retry)
        manager._start_conflict_retry()
        await asyncio.wait_for(entered.wait(), 2)
        closing.append(asyncio.create_task(runtime.shutdown()))
        await asyncio.wait_for(cancelling.wait(), 2)
        closing.append(asyncio.create_task(manager.begin_shutdown()))
        await asyncio.sleep(0)
        assert not any(task.done() for task in closing)
        assert manager._conflict_retry_task.cancelling() == 1
        assert runtime.user_handler_count == 1
        release.set()
        await asyncio.wait_for(asyncio.gather(*closing), 2)
        assert runtime.user_handler_count == 0
        assert manager._conflict_retry_task is None
    finally:
        release.set()
        await asyncio.gather(*closing, return_exceptions=True)
        await runtime.shutdown()


async def test_cancelled_conflict_replay_preserves_staged_candidate(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        archive = _package_zip(tmp_path, requires={"host": ">=99.0.0"})
        assert await manager.install([archive]) == []
        manager._diagnostics.disable_candidate("gateway", "demo.gateway")
        before = manager._diagnostics.candidates("gateway")
        monkeypatch.setattr(manager, "_install_batch", AsyncMock(side_effect=asyncio.CancelledError))

        with pytest.raises(asyncio.CancelledError):
            await manager._resume_conflicts_locked()

        assert manager._diagnostics.candidates("gateway") == before
        assert all(root.is_dir() for _, root in before)
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_disabling_staged_upgrade_keeps_the_running_version_and_claim(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert (await manager.install([_package_zip(tmp_path / "old")]))[0].status == "SUCCESS"
        state = ExtensionInstallState.for_install_dir(manager.install_dir)
        old_root = manager.install_dir / "demo.gateway/0.1.0"
        state.upsert(ExtensionInstallRecord(
            package_id="demo.gateway", version="0.1.0", origin="user", domain="gateway",
            install_path=str(old_root), enabled=True, active=True, status="active",
        ))
        source = _package_zip(tmp_path / "new", version="0.2.0", requires={"host": ">=99.0.0"})
        assert await manager.install([source]) == []
        issue = (await manager.conflict_snapshot())[0]

        await manager.resolve_conflict(issue["id"], "demo.gateway")

        assert state.active_instance("demo.gateway").version == "0.1.0"
        assert runtime.active_record("demo.gateway").version == "0.1.0"
        newest = manager.install_dir / "demo.gateway/0.2.0/manifest.json"
        assert json.loads(newest.read_text())["enable"] is False
        assert await manager.conflict_snapshot() == []
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_conflict_scan_accepts_a_legitimate_peer_dependency_after_startup(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        await manager.load_installed()
        dependency = _package_zip(tmp_path / "peer", package_id="demo.peer", domain="agentserver")
        peer_root = manager.install_dir / "demo.peer/0.1.0"
        peer_root.mkdir(parents=True)
        with zipfile.ZipFile(dependency) as package:
            package.extractall(peer_root)
        consumer = _package_zip(
            tmp_path / "consumer", requires={"packages": [{"id": "demo.peer", "version": ">=0.1.0"}]},
        )
        with manager._store.open_source(consumer) as opened:
            assert manager._scan_conflicts((opened.root,))
            state = ExtensionInstallState.for_install_dir(manager.install_dir)
            state.upsert(ExtensionInstallRecord(
                package_id="demo.peer", version="0.1.0", origin="user", domain="agentserver",
                install_path=str(peer_root), enabled=True, active=True, status="active",
            ))
            assert manager._scan_conflicts((opened.root,)) == ()
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_conflict_selection_ignores_shadowed_domain_but_rejects_competing_domains(tmp_path):
    from agent_gateway.common.extension_conflicts import select_conflict_packages

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert (await manager.install([_package_zip(tmp_path / "first")]))[0].status == "SUCCESS"
        peer = _package_zip(tmp_path / "peer", domain="agentserver", version="0.2.0")
        with manager._store.open_source(peer) as opened:
            manager._accepted_roots.add(opened.root)
            manager._scan_conflicts()
            assert manager._conflict_roots["demo.gateway"] == manager.install_dir / "demo.gateway/0.1.0"
            manager._diagnostics.set_pending_enable("gateway", "demo.gateway", "0.1.0")
            manager._scan_conflicts()
            assert manager._conflict_roots["demo.gateway"] == manager.install_dir / "demo.gateway/0.1.0"
            manager._diagnostics.clear_pending_enable("gateway", "demo.gateway")
            selected = select_conflict_packages(
                manager._store, manager._diagnostics, accepted=manager._accepted_roots,
                active=(), packages=(), bundles=(), starting=True,
            )
            assert "demo.gateway" not in selected.roots
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_background_retry_preserves_the_enable_until_it_succeeds(tmp_path, monkeypatch):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        with zipfile.ZipFile(_package_zip(tmp_path, enable=False)) as archive:
            archive.extractall(manager.install_dir / "demo.gateway/0.1.0")
        await manager.load_installed()
        assert ExtensionInstallState.for_install_dir(manager.install_dir).get("demo.gateway").status == "disabled"
        manager._diagnostics.set_pending_enable("gateway", "demo.gateway", "0.1.0")
        original = manager._enable_version_locked
        attempts = []

        async def enable(package_id, version):
            assert manager._diagnostics.pending_enables()["gateway"]["version"] == version
            attempts.append(package_id)
            if len(attempts) == 1:
                return SimpleNamespace(status="FAILED")
            return await original(package_id, version)

        monkeypatch.setattr(manager, "_enable_version_locked", enable)
        await asyncio.wait_for(manager._retry_conflicts(), timeout=10)
        assert attempts == ["demo.gateway", "demo.gateway"]
        assert manager._diagnostics.pending_enables() == {}
        assert runtime.active_record("demo.gateway") is not None
    finally:
        await manager.close()
        await runtime.shutdown()


@pytest.mark.parametrize("action", ["disabled", "uninstalling"])
async def test_peer_startup_allows_removal_without_starting_pending_packages(tmp_path, action):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    runtime._management = manager
    try:
        with zipfile.ZipFile(_package_zip(tmp_path)) as archive:
            archive.extractall(manager.install_dir / "demo.gateway/0.1.0")
        await manager.load_installed()
        store = ExtensionInstallState.for_install_dir(manager.install_dir)
        assert store.get("demo.gateway").status == "active"
        store.mark("demo.gateway", version="0.1.0", active=False, enabled=False, status=action)
        other = manager.install_dir / "demo.next/0.1.0"
        with zipfile.ZipFile(_package_zip(tmp_path / "next", package_id="demo.next")) as archive:
            archive.extractall(other)
        store.upsert(ExtensionInstallRecord(
            package_id="demo.next", version="0.1.0", origin="user", domain="gateway",
            install_path=str(other), enabled=True, active=True, status="pending",
        ))
        manager._diagnostics.set_startup_pending("agentserver", True)
        assert runtime.user_handler_count == 1
        assert await runtime.sync_container_members() == []
        assert runtime.user_handler_count == 0
        assert runtime.active_record("demo.gateway") is None
        assert (manager.install_dir / "demo.gateway/0.1.0").exists() == (action == "disabled")
        assert store.get("demo.next", "0.1.0").status == "pending"
        assert runtime._package_retry_task is not None
    finally:
        await runtime.shutdown()


async def test_peer_startup_retries_a_busy_disable_without_promoting_another_copy(tmp_path, monkeypatch):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    runtime._management = manager
    try:
        with zipfile.ZipFile(_package_zip(tmp_path)) as archive:
            archive.extractall(manager.install_dir / "demo.gateway/0.1.0")
        await manager.load_installed()
        manager._diagnostics.set_startup_pending("agentserver", True)
        state = ExtensionInstallState.for_install_dir(manager.install_dir)
        state.disable_instance("demo.gateway", kind="standalone", version="0.1.0")
        original = manager.disable_version
        attempts = []

        async def disable(package_id, version):
            attempts.append((package_id, version))
            if len(attempts) < 3:
                return SimpleNamespace(status="FAILED")
            return await original(package_id, version)

        monkeypatch.setattr(manager, "disable_version", disable)
        await runtime.sync_container_members()
        assert runtime.user_handler_count == 1
        assert runtime._package_retry_task is not None
        await asyncio.wait_for(runtime._package_retry_task, timeout=8)
        assert attempts == [("demo.gateway", "0.1.0")] * 3
        assert runtime.user_handler_count == 0
    finally:
        await runtime.shutdown()


async def test_container_recovery_waits_for_startup_conflict_resolution(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from agent_gateway.extensions_v2.management import containers

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    runtime._management = manager
    manager._startup_roots = ()
    sync = AsyncMock(return_value=[])
    monkeypatch.setattr(containers, "sync_members", sync)
    try:
        assert await runtime.sync_container_members() == []
        sync.assert_not_awaited()
        manager._startup_loaded = True
        await runtime.sync_container_members()
        sync.assert_awaited_once()
    finally:
        await runtime.shutdown()


async def test_invalid_installed_identity_is_not_a_conflict(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        archive = _package_zip(tmp_path / "source", requires={"host": ">=99.0.0"})
        root = manager.install_dir / "wrong.id/0.1.0"
        root.mkdir(parents=True)
        with zipfile.ZipFile(archive) as package:
            package.extractall(root)
        manager._accepted_roots.add(root.resolve())
        assert manager._scan_conflicts() == ()
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_candidate_cannot_hide_an_installed_cross_domain_identity_collision(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        archive = _package_zip(tmp_path / "peer", domain="agentserver")
        root = manager.install_dir / "demo.gateway/0.1.0"
        root.mkdir(parents=True)
        with zipfile.ZipFile(archive) as package:
            package.extractall(root)
        manager._accepted_roots.add(root.resolve())
        candidate = _package_zip(tmp_path / "candidate", version="0.2.0", requires={"host": ">=99.0.0"})
        with manager._store.open_source(candidate) as opened:
            assert manager._scan_conflicts((opened.root,)) == ()
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_startup_conflict_refuses_new_installs_before_opening_source(tmp_path):
    from openjiuwen.core.extension.conflicts import StartupConflictPendingError

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        source = _package_zip(tmp_path / "source", requires={"host": ">=99.0.0"})
        root = manager.install_dir / "demo.gateway/0.1.0"
        root.mkdir(parents=True)
        with zipfile.ZipFile(source) as archive:
            archive.extractall(root)
        await manager.load_installed()

        with pytest.raises(StartupConflictPendingError, match="请先处理启动时发现的插件冲突"):
            await manager.install([tmp_path / "does-not-exist.zip"])

        assert manager._diagnostics.candidates("gateway") == ()
        issue = (await manager.conflict_snapshot())[0]
        await manager.resolve_conflict(issue["id"], "demo.gateway")
        assert manager.startup_pending is False
        fresh = _package_zip(tmp_path / "fresh", package_id="demo.fresh")
        assert (await manager.install([fresh]))[0].status == "SUCCESS"
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_peer_startup_blocks_install_and_is_rechecked_after_source_open(tmp_path, monkeypatch):
    from openjiuwen.core.extension.conflicts import StartupConflictPendingError

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        await manager.load_installed()
        archive = _package_zip(tmp_path / "source")
        original = manager._inspection.open_source

        def peer_starts(path):
            opened = original(path)
            manager._diagnostics.set_startup_pending("agentserver", True)
            return opened

        monkeypatch.setattr(manager._inspection, "open_source", peer_starts)
        with pytest.raises(StartupConflictPendingError):
            await manager.install([archive])
        assert manager.gateway_installed() == []
        assert manager._diagnostics.candidates("gateway") == ()
        with pytest.raises(StartupConflictPendingError):
            await manager.install([tmp_path / "missing.zip"])
    finally:
        manager._diagnostics.set_startup_pending("agentserver", False)
        await manager.close()
        await runtime.shutdown()


async def test_restart_candidates_do_not_satisfy_startup_dependencies(tmp_path, monkeypatch):
    from openjiuwen.core.extension.manifest import load_manifest
    from unittest.mock import Mock

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    sync = Mock()
    monkeypatch.setattr(runtime, "request_member_sync", sync)
    try:
        candidate = _package_zip(tmp_path / "candidate", package_id="demo.dependency")
        with manager._inspection.open_source(candidate) as opened:
            manager._diagnostics.stage("gateway", ((opened.manifest, opened.root),))
        source = _package_zip(
            tmp_path / "startup", requires={"packages": [{"id": "demo.dependency", "version": ">=0.1.0"}]},
        )
        root = manager.install_dir / "demo.gateway/0.1.0"
        root.mkdir(parents=True)
        with zipfile.ZipFile(source) as archive:
            archive.extractall(root)
        manager._diagnostics.set_startup_pending("agentserver", True)

        assert await manager.load_installed() == []
        issue = (await manager.conflict_snapshot())[0]
        assert issue["options"] == ["demo.gateway"]
        await manager.resolve_conflict(issue["id"], "demo.gateway")
        assert manager._startup_loaded is True
        assert manager._diagnostics.candidates("gateway")
        assert runtime.active_packages() == ()
        assert load_manifest(root).enable is False
        sync.assert_not_called()

        manager._diagnostics.set_startup_pending("agentserver", False)
        assert await manager.conflict_snapshot() == []
        assert manager._diagnostics.candidates("gateway") == ()
        assert {item.package_id for item in runtime.active_packages()} == {"demo.dependency"}
        sync.assert_called_once()
    finally:
        manager._diagnostics.set_startup_pending("agentserver", False)
        await manager.close()
        await runtime.shutdown()


async def test_startup_choice_does_not_modify_a_same_id_old_candidate(tmp_path):
    from openjiuwen.core.extension.manifest import load_manifest

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        candidate = _package_zip(tmp_path / "candidate", version="0.2.0", requires={"host": ">=99.0.0"})
        with manager._inspection.open_source(candidate) as opened:
            manager._diagnostics.stage("gateway", ((opened.manifest, opened.root),))
        source = _package_zip(tmp_path / "startup", requires={"host": ">=99.0.0"})
        root = manager.install_dir / "demo.gateway/0.1.0"
        root.mkdir(parents=True)
        with zipfile.ZipFile(source) as archive:
            archive.extractall(root)
        await manager.load_installed()
        issue = (await manager.conflict_snapshot())[0]

        result = await manager.resolve_conflict(issue["id"], "demo.gateway")

        assert load_manifest(root).enable is False
        staged = manager._diagnostics.candidates("gateway")
        assert len(staged) == 1 and load_manifest(staged[0][1]).enable is True
        assert result["conflicts"] and result["conflicts"][0]["id"] != issue["id"]
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_explicitly_disabled_gateway_clears_its_stale_startup_marker(tmp_path, monkeypatch):
    from openjiuwen.core.extension.conflicts import ConflictDiagnostics

    diagnostics = ConflictDiagnostics(_report_path(tmp_path))
    diagnostics.set_startup_pending("gateway", True)
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)

    result = await assembly.install_gateway_extensions(
        Channel(), GatewayExtensionConfig(enabled=False, report_path=_report_path(tmp_path)),
    )

    assert result is None
    assert diagnostics.startup_pending() is False


async def test_failed_startup_keeps_installation_guard(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from openjiuwen.core.extension.conflicts import StartupConflictPendingError

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    monkeypatch.setattr(manager._report, "prepare_startup", AsyncMock(side_effect=RuntimeError("startup failed")))
    try:
        with pytest.raises(RuntimeError, match="startup failed"):
            await manager.load_installed()
        assert manager._diagnostics.startup_pending() is True
        with pytest.raises(StartupConflictPendingError):
            await manager.install([tmp_path / "missing.zip"])
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_reported_late_file_copy_is_not_accepted(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert await manager.load_installed() == []
        archive = _package_zip(tmp_path)
        raw = manager.install_dir / "demo.gateway" / "0.1.0"
        raw.mkdir(parents=True)
        with zipfile.ZipFile(archive) as package:
            package.extractall(raw)

        assert manager.gateway_installed("demo.gateway") == []
        assert manager.query()["installed"] == []
        assert await manager.load_installed() == []
        assert runtime.user_handler_count == 0
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_reported_disable_and_enable_keep_copy_and_settle_report(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        root = manager.gateway_installed("demo.gateway")[0].root
        for enabled in (False, True):
            report = await manager.set_enabled("demo.gateway", enabled)
            assert report.status == "SUCCESS"
            assert report.operation == ("enable" if enabled else "disable")
            assert runtime.user_handler_count == int(enabled)
            assert root.exists()
            assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["enable"] is enabled
            state = (await manager._report.read_packages("demo.gateway")).get("demo.gateway")
            if enabled:
                assert state is not None
                assert state.pending is None
                assert state.active_version == "0.1.0"
            else:
                assert state is None
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_reported_install_switches_to_a_new_version_and_rejects_the_same_one(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"

        upgraded = await manager.install([_package_zip(tmp_path, version="0.2.0")])

        assert [report.status for report in upgraded] == ["SUCCESS"]
        assert (tmp_path / "extension_pkgs" / "demo.gateway" / "0.1.0").is_dir()
        assert runtime.active_record("demo.gateway").version == "0.2.0"

        duplicate = await manager.install([_package_zip(tmp_path / "again", version="0.2.0")])

        assert duplicate[0].status == "FAILED"
        assert duplicate[0].error.code == "EXTENSION_PACKAGE_EXISTS"
    finally:
        await manager.close()
        await runtime.shutdown()








async def test_reported_uninstall_one_version_keeps_the_other(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        await manager.install([_package_zip(tmp_path)])
        await manager.install([_package_zip(tmp_path, version="0.2.0")])

        report = await manager.uninstall("demo.gateway", "0.2.0")

        assert report.status == "SUCCESS"
        assert (tmp_path / "extension_pkgs" / "demo.gateway" / "0.1.0").is_dir()
        assert not (tmp_path / "extension_pkgs" / "demo.gateway" / "0.2.0").exists()
        assert runtime.active_record("demo.gateway") is None
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_reported_disable_rejects_active_dependents_without_side_effects(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    released = []
    manager._on_released = released.append
    try:
        sources = [
            _package_zip(tmp_path),
            _package_zip(tmp_path, package_id="demo.consumer", requires={
                "packages": [{"id": "demo.gateway", "version": ">=0.1.0"}],
            }),
        ]
        assert all(report.status == "SUCCESS" for report in await manager.install(sources))
        before = runtime.active_record("demo.gateway")
        root = manager.gateway_installed("demo.gateway")[0].root
        original = (root / "manifest.json").read_bytes()

        report = await manager.set_enabled("demo.gateway", False)

        assert report.status == "FAILED"
        assert report.error.code == "EXTENSION_PACKAGE_IN_USE"
        assert runtime.active_record("demo.gateway") == before
        assert runtime.user_handler_count == 2
        assert (root / "manifest.json").read_bytes() == original
        assert released == []
        assert (await manager._report.read_packages("demo.gateway"))["demo.gateway"].pending is None

        assert (await manager.set_enabled("demo.consumer", False)).status == "SUCCESS"
        assert (await manager.set_enabled("demo.gateway", False)).status == "SUCCESS"
        consumer_root = manager.gateway_installed("demo.consumer")[0].root
        original = (consumer_root / "manifest.json").read_bytes()
        report = await manager.set_enabled("demo.consumer", True)
        assert report.status == "FAILED"
        assert report.error.code == "EXTENSION_DEPENDENCY_NOT_MET"
        assert runtime.user_handler_count == 0
        assert (consumer_root / "manifest.json").read_bytes() == original
        state = (await manager._report.read_packages("demo.consumer"))["demo.consumer"]
        assert state.pending is None
        assert state.active_version is None
    finally:
        await manager.close()
        await runtime.shutdown()


@pytest.mark.parametrize("enabled", [False, True])
async def test_reported_enabled_write_failure_keeps_previous_state(tmp_path, monkeypatch, enabled):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        await manager.install([_package_zip(tmp_path)])
        if enabled:
            assert (await manager.set_enabled("demo.gateway", False)).status == "SUCCESS"
        before = runtime.active_record("demo.gateway")
        root = manager.gateway_installed("demo.gateway")[0].root
        original = (root / "manifest.json").read_bytes()

        def fail_write(*args):
            raise OSError("manifest write failed")

        monkeypatch.setattr(manager._store, "set_enabled", fail_write)
        report = await manager.set_enabled("demo.gateway", enabled)

        assert report.status == "FAILED"
        assert runtime.active_record("demo.gateway") == before
        assert runtime.user_handler_count == int(not enabled)
        assert (root / "manifest.json").read_bytes() == original
        state = (await manager._report.read_packages("demo.gateway"))["demo.gateway"]
        assert state.pending is None
        assert state.active_version == (None if enabled else "0.1.0")
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_reported_failed_enable_restores_disabled_manifest(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        await manager.install([_package_zip(tmp_path)])
        assert (await manager.set_enabled("demo.gateway", False)).status == "SUCCESS"
        root = manager.gateway_installed("demo.gateway")[0].root
        (root / "extension.py").write_text(BAD_ENTRY, encoding="utf-8")

        report = await manager.set_enabled("demo.gateway", True)

        assert report.status == "FAILED"
        assert report.error.code == "EXTENSION_LOAD_FAILED"
        assert runtime.user_handler_count == 0
        assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["enable"] is False
        state = (await manager._report.read_packages("demo.gateway"))["demo.gateway"]
        assert state.pending is None
        assert state.active_version is None
    finally:
        await manager.close()
        await runtime.shutdown()


async def test_reported_install_records_generation_and_domain(tmp_path):
    manager = await _reported_manager(tmp_path)
    try:
        reports = await manager.install([_package_zip(tmp_path)])

        assert [report.status for report in reports] == ["SUCCESS"]
        assert reports[0].current_generation is not None
        assert manager.query()["active"][0]["generation"] == reports[0].current_generation
        assert await manager.get_package_domain("demo.gateway") == "gateway"
        states = await manager._report.read_packages("demo.gateway")
        assert states["demo.gateway"].active_version == "0.1.0"
        assert states["demo.gateway"].pending is None
    finally:
        await manager.close()


async def test_reported_reload_keeps_the_running_copy_on_failure(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        await manager.install([_package_zip(tmp_path)])
        before = runtime.active_record("demo.gateway")
        root = manager.gateway_installed("demo.gateway")[0].root
        (root / "extension.py").write_text(BAD_ENTRY, encoding="utf-8")

        report = await manager.reload("demo.gateway")

        assert report.status == "FAILED"
        after = runtime.active_record("demo.gateway")
        assert after is not None
        assert after.generation == before.generation
        assert runtime.user_handler_count == 1
        states = await manager._report.read_packages("demo.gateway")
        assert states["demo.gateway"].active_version == "0.1.0"
        assert states["demo.gateway"].pending is None
    finally:
        await manager.close()


async def test_reported_uninstall_is_refused_while_handlers_run(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        await manager.install([_package_zip(tmp_path)])
        started, resume = asyncio.Event(), asyncio.Event()
        original = runtime.intercept

        async def slow(event, ops, next_handler):
            started.set()
            await resume.wait()
            return await next_handler(event)

        root = manager.gateway_installed("demo.gateway")[0].root
        runtime.unpublish("demo.gateway")
        runtime.publish(
            LoadedPackage(package_id="demo.gateway", version="0.1.0", root=root, module_names=(),
                          handlers=(HandlerDeclaration("gateway.request", slow, {}, "slow"),))
        )
        request = asyncio.create_task(original(SimpleNamespace(closed=False), "req", "ping", {}))
        await started.wait()

        report = await manager.uninstall("demo.gateway")

        assert report.status == "FAILED"
        assert report.error.code == "EXTENSION_PACKAGE_BUSY"
        assert manager.gateway_installed("demo.gateway")
        resume.set()
        await request
    finally:
        await manager.close()


async def test_reported_startup_loads_only_gateway_packages(tmp_path):
    first = await _reported_manager(tmp_path)
    await first.install([_package_zip(tmp_path)])
    await first.close()
    agent_root = tmp_path / "extension_pkgs" / "demo.agent" / "0.1.0"
    agent_root.mkdir(parents=True)
    agent_root.joinpath("manifest.json").write_text(json.dumps({
        "package_type": "extension",
        "schemaVersion": 1,
        "package": {"id": "demo.agent", "version": "0.1.0", "domain": "agentserver"},
        "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
    }), encoding="utf-8")
    agent_root.joinpath("extension.py").write_text(ENTRY, encoding="utf-8")

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        reports = await manager.load_installed()

        assert [(report.package_id, report.status) for report in reports] == [("demo.gateway", "SUCCESS")]
        assert [package.package_id for package in runtime.active_packages()] == ["demo.gateway"]
        assert {package.package_id for package in manager.installed()} == {"demo.gateway", "demo.agent"}
    finally:
        await manager.close()


async def test_reported_uninstall_finishes_after_the_caller_is_cancelled(tmp_path, monkeypatch):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        await manager.install([_package_zip(tmp_path)])
        entered = asyncio.Event()
        original = runtime.cleanup_package_data

        async def slow_cleanup(package_id: str) -> None:
            entered.set()
            await asyncio.sleep(0.1)
            await original(package_id)

        monkeypatch.setattr(runtime, "cleanup_package_data", slow_cleanup)
        task = asyncio.create_task(manager.uninstall("demo.gateway"))
        await entered.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert manager.gateway_installed("demo.gateway") == []
        assert runtime.active_record("demo.gateway") is None
        states = await manager._report.read_packages("demo.gateway")
        state = states.get("demo.gateway")
        assert state is None or (state.pending is None and state.active_version is None)
    finally:
        await manager.close()


def _installed_package(tmp_path: Path, package_id: str, domain: str | None) -> Path:
    root = tmp_path / "extension_pkgs" / package_id / "0.1.0"
    root.mkdir(parents=True)
    package: dict[str, str] = {"id": package_id, "version": "0.1.0"}
    if domain is not None:
        package["domain"] = domain
    root.joinpath("manifest.json").write_text(json.dumps({
        "package_type": "extension",
        "schemaVersion": 1,
        "package": package,
        "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
    }), encoding="utf-8")
    root.joinpath("extension.py").write_text(ENTRY, encoding="utf-8")
    return root


def _requires(root: Path, package_id: str) -> None:
    path = root / "manifest.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["requires"] = {"packages": [{"id": package_id, "version": ">=0.1.0"}]}
    path.write_text(json.dumps(document), encoding="utf-8")


async def test_gateway_waits_for_planned_agentserver_dependency_at_startup(tmp_path):
    from openjiuwen.core.extension.install_report import PackageInstallReport
    from openjiuwen.core.extension.package_manager import PackageManager
    from openjiuwen.core.extension.schema.records import ActivationReport, ActivePackageRecord

    _requires(_installed_package(tmp_path, "demo.gateway", "gateway"), "demo.agent")
    agent_root = _installed_package(tmp_path, "demo.agent", "agentserver")
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    startup = asyncio.create_task(manager.load_installed())
    agent = PackageInstallReport(_report_path(tmp_path), conflict_detection=True)
    store = PackageManager(manager.install_dir, domain="agentserver", allowed_domains=("gateway", "agentserver"))
    store.install_report = agent
    try:
        async with asyncio.timeout(3):
            while not (await manager._report.read_packages()).get("demo.gateway"):
                await asyncio.sleep(0.02)
        assert not startup.done()
        assert not manager._diagnostics.issues()
        await agent.open(store.store, domain="agentserver")
        plan = await agent.prepare_startup(store)
        assert [item.package_id for item in plan.ordered] == ["demo.agent", "demo.gateway"]
        token = await agent.begin_operation(plan.ordered[0], "install", startup=True)
        await agent.wait_for_dependencies(token)
        await agent.finish_operation(
            token, report=ActivationReport("", "demo.agent", "install", "SUCCESS", None, 1),
            active=ActivePackageRecord("demo.agent", "0.1.0", agent_root, 1, (), "agentserver"),
        )
        await agent.mark_started()
        assert (await asyncio.wait_for(startup, timeout=3))[0].status == "SUCCESS"
        assert runtime.active_record("demo.gateway").version == "0.1.0"
    finally:
        startup.cancel()
        await asyncio.gather(startup, return_exceptions=True)
        await agent.close()
        await manager.close()
        await runtime.shutdown()


async def test_gateway_pauses_before_wait_if_agentserver_dependency_has_a_conflict(tmp_path):
    _requires(_installed_package(tmp_path, "demo.gateway", "gateway"), "demo.agent")
    _requires(_installed_package(tmp_path, "demo.agent", "agentserver"), "missing")
    manager = await _reported_manager(tmp_path)
    try:
        assert await asyncio.wait_for(manager.load_installed(), timeout=2) == []
        issue = (await manager.conflict_snapshot())[0]
        assert issue["options"] == ["demo.agent"]
        assert "missing" in issue["message"]
        assert manager._report._read()["startup_order"] is None
        with pytest.raises(ValueError):
            await manager.resolve_conflict(issue["id"], "demo.agent", action="uninstall")
        assert (manager.install_dir / "demo.agent" / "0.1.0").is_dir()
    finally:
        await manager.close()


async def test_startup_standalone_stays_loaded_after_sync_and_disabled_copy_can_be_managed(tmp_path):
    root = _installed_package(tmp_path, "demo.gateway", "gateway")
    other = _installed_package(tmp_path, "demo.off", "gateway")
    path = other / "manifest.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "enable": False}))
    _requires(other, "missing")
    runtime = GatewayRuntime(
        channel=Channel(), config=GatewayExtensionConfig(
            install_dir=root.parent.parent, report_path=_report_path(tmp_path), recovery_data_dir=tmp_path / "extension",
        ),
    )
    try:
        await runtime.start()
        await runtime.sync_container_members()
        diagnostics = _report_path(tmp_path).with_name("extension_install_report-conflicts.json")
        assert json.loads(diagnostics.read_text(encoding="utf-8"))["workspace_install_dir"] == str(root.parent.parent)
        assert runtime.active_record("demo.gateway").root == root
        state = ExtensionInstallState.for_install_dir(root.parent.parent)
        assert state.get("demo.gateway").status == "active"
        assert state.get("demo.off").status == "disabled"
        assert not await runtime.packages.conflict_snapshot()
        runtime.packages._diagnostics.set_pending_enable("gateway", "demo.off", "0.1.0")
        issue = (await asyncio.wait_for(runtime.packages.conflict_snapshot(), timeout=2))[0]
        assert issue["options"] == ["demo.off"]
        await runtime.packages.resolve_conflict(issue["id"], "demo.off")
        assert not state.get("demo.off").enabled
        assert runtime.active_record("demo.gateway").root == root
    finally:
        await runtime.shutdown()


def _installed_bundle_member(manager, tmp_path, *, package_id, domain, requires=None):
    from agent_gateway.extensions_v2.management import containers
    from agent_gateway.extensions_v2.management.install_state import (
        BundleMemberRecord, ExtensionBundleMember, ExtensionBundleRecord,
    )

    state = ExtensionInstallState.for_install_dir(manager.install_dir)
    bundle = manager.install_dir / "demo.bundle" / "1.0.0"
    root = bundle / "plugins" / package_id
    root.mkdir(parents=True)
    (bundle / "manifest.json").write_text(json.dumps({
        "package_type": "extension", "schemaVersion": 1, "is_bundle": True,
        "package": {"id": "demo.bundle", "version": "1.0.0", "displayName": "Demo Suite"},
        "members": [{"id": package_id, "version": "0.1.0", "domain": domain}],
    }), encoding="utf-8")
    archive = _package_zip(tmp_path, package_id=package_id, domain=domain, requires=requires)
    with zipfile.ZipFile(archive) as package:
        package.extractall(root)
    state.upsert_bundle(ExtensionBundleRecord(
        "demo.bundle", "1.0.0", "user",
        members=(ExtensionBundleMember(package_id, "0.1.0", domain),),
        member_records=(BundleMemberRecord(
            package_id, "0.1.0", domain, str(root), enabled=True, active=True, status="active",
        ),), active=True, status="active",
    ))
    containers.register_active_managed_roots(manager)
    return root


async def test_gateway_plans_agentserver_bundle_member_without_owning_it(tmp_path):
    manager = await _reported_manager(tmp_path)
    try:
        root = _installed_bundle_member(manager, tmp_path, package_id="demo.agent", domain="agentserver")
        assert await manager.load_installed() == []
        assert manager._report._read()["startup_order"] == ["demo.agent"]
        assert not manager._store.is_managed_root(root)
        assert not manager.owns("demo.agent")
        assert not manager.active_records()
    finally:
        await manager.close()


async def test_startup_bundle_shows_exact_owner_and_routes_only_uninstall_to_agentserver(tmp_path, monkeypatch):
    from agent_gateway.channel_manager.web.extension_package_handlers import _resolve_gateway_conflict

    manager = await _reported_manager(tmp_path)
    try:
        root = _installed_bundle_member(
            manager, tmp_path, package_id="demo.gateway", domain="gateway",
            requires={"packages": [{"id": "missing", "version": ">=0.1.0"}]},
        )
        assert await manager.load_installed() == []
        issue = (await manager.conflict_snapshot())[0]
        assert issue["bundles"] == {
            "demo.gateway": {"id": "demo.bundle", "name": "Demo Suite", "version": "1.0.0", "staged": False},
        }
        channel = Channel()
        runtime = SimpleNamespace(config=SimpleNamespace(report_path=_report_path(tmp_path)), packages=manager)
        monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
        params = {"issue_id": issue["id"], "package_id": "demo.gateway", "enable": False}
        assert not await _resolve_gateway_conflict(
            channel, None, "uninstall", {**params, "conflict_action": "uninstall"},
        )
        assert not channel.responses
        assert await _resolve_gateway_conflict(channel, None, "disable", params)
        assert channel.responses[0]["ok"]
        assert json.loads((root / "manifest.json").read_text())["enable"] is False
        assert not await manager.conflict_snapshot()
    finally:
        await manager.close()


async def test_reported_startup_rejects_packages_outside_the_host_domains(tmp_path):
    _installed_package(tmp_path, "demo.gateway", "gateway")
    _installed_package(tmp_path, "demo.agent", "agentserver")
    _installed_package(tmp_path, "demo.nodomain", None)
    _installed_package(tmp_path, "demo.other", "other")

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        reports = await manager.load_installed()

        assert [(report.package_id, report.status) for report in reports] == [("demo.gateway", "SUCCESS")]
        report = manager._report
        data = report._read()
        assert sorted(data["startup_order"]) == ["demo.agent", "demo.gateway"]
        assert {"demo.nodomain", "demo.other"}.isdisjoint(data["packages"])
        assert {package.package_id for package in manager.installed()} == {
            "demo.gateway", "demo.agent", "demo.nodomain", "demo.other",
        }
        assert [package.package_id for package in runtime.active_packages()] == ["demo.gateway"]
    finally:
        await manager.close()


async def test_reported_startup_order_is_shared_across_both_domains(tmp_path):
    _installed_package(tmp_path, "demo.gateway", "gateway")
    _installed_package(tmp_path, "demo.agent", "agentserver")
    manager = await _reported_manager(tmp_path)
    try:
        await manager.load_installed()
    finally:
        await manager.close()

    from openjiuwen.core.extension.install_report import PackageInstallReport
    from openjiuwen.core.extension.package_manager import PackageManager

    agent_report = PackageInstallReport(_report_path(tmp_path), poll_interval=0.05, dependency_timeout=5.0, lock_timeout=2.0)
    agent_store = PackageManager(
        tmp_path / "extension_pkgs", domain="agentserver", allowed_domains=("gateway", "agentserver"),
    )
    agent_store.install_report = agent_report
    await agent_report.open(agent_store.store, domain="agentserver")
    try:
        plan = await agent_report.prepare_startup(agent_store)

        assert [(manifest.package_id, manifest.domain) for manifest in plan.ordered] == [
            ("demo.agent", "agentserver"),
            ("demo.gateway", "gateway"),
        ]
        assert plan.rejected == ()
    finally:
        await agent_report.close()


async def test_gateway_assembly_survives_an_invalid_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_gateway.common.paths.get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setenv("GATEWAY_PORT", "19002")
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    conflicting = {
        "extensions": {
            "install_dir": str(tmp_path / "shared"),
            "gateway": {"install_dir": str(tmp_path / "legacy")},
        }
    }

    result = await assembly.install_gateway_extensions(Channel(), conflicting)

    assert result is None
    assert assembly._ASSEMBLY is None

    from agent_gateway.extensions_v2.splash_hint import installed_splash_providers

    def broken_config(*args, **kwargs):
        raise ValueError("bad config")

    monkeypatch.setattr("agent_gateway.extensions_v2.splash_hint.load_gateway_config", broken_config)
    assert installed_splash_providers() == []


@pytest.mark.asyncio
async def test_managed_member_root_is_visible_after_the_startup_snapshot(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        await manager.load_installed()
        root = tmp_path / "extension_pkgs" / "demo.bundle" / "2.0.0" / "plugins" / "demo.gateway"
        root.mkdir(parents=True)
        document = {
            "package_type": "extension",
            "schemaVersion": 1,
            "package": {"id": "demo.gateway", "version": "0.1.0", "domain": "gateway"},
            "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
        }
        (root / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
        (root / "extension.py").write_text(ENTRY, encoding="utf-8")

        registered = manager.register_managed_root("demo.gateway", "0.1.0", root)

        assert registered == root.resolve()
        assert [item.root for item in manager.gateway_installed("demo.gateway")] == [root.resolve()]
        manager.unregister_managed_root("demo.gateway", "0.1.0")
        assert manager.gateway_installed("demo.gateway") == []
    finally:
        await manager.close()
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_sync_loads_a_bundle_member_after_the_startup_snapshot(tmp_path):
    from openjiuwen.core.events import HostPackageInstallRequest

    from agent_gateway.extensions_v2.management import containers
    from agent_gateway.extensions_v2.management.install_state import (
        ActiveInstance,
        BundleMemberRecord,
        ExtensionBundleMember,
        ExtensionBundleRecord,
        ExtensionInstallState,
    )

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    install_dir = tmp_path / "extension_pkgs"
    store = ExtensionInstallState.for_install_dir(install_dir)
    try:
        await manager.load_installed()
        root = install_dir / "demo.bundle" / "2.0.0" / "plugins" / "demo.gateway"
        root.mkdir(parents=True)
        document = {
            "package_type": "extension",
            "schemaVersion": 1,
            "package": {"id": "demo.gateway", "version": "0.1.0", "domain": "gateway"},
            "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
        }
        (root / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
        (root / "extension.py").write_text(ENTRY, encoding="utf-8")
        store.upsert_bundle(
            ExtensionBundleRecord(
                bundle_id="demo.bundle",
                version="2.0.0",
                origin="user",
                members=(ExtensionBundleMember("demo.gateway", "0.1.0", "gateway"),),
                member_records=(
                    BundleMemberRecord(
                        package_id="demo.gateway",
                        version="0.1.0",
                        domain="gateway",
                        root=str(root),
                        enabled=True,
                        active=True,
                        status="pending",
                    ),
                ),
                status="partial",
                active=True,
            )
        )
        store.switch_active_instance(
            ActiveInstance(
                package_id="demo.gateway",
                version="0.1.0",
                kind="bundle",
                bundle_id="demo.bundle",
                bundle_version="2.0.0",
                root=str(root),
            )
        )

        async def trigger(operation, package_id, version, container_id, container_version):
            report = await manager.enable_version(package_id, version, skip_dependencies=True)
            request = HostPackageInstallRequest(
                package_id=package_id, version=version, operation=operation,
                container_id=container_id, container_version=container_version,
            )
            return containers.record_install_outcome(
                store, request, event_id="", success=report.status == "SUCCESS",
                error="" if report.status == "SUCCESS" else str(report.error),
            )

        await containers.sync_members(manager, store, trigger)

        member = store.get_bundle_member("demo.bundle", "2.0.0", "demo.gateway")
        assert member is not None and member.status == "active" and member.active is True
        assert runtime.user_handler_count == 1
    finally:
        await manager.close()
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_sync_loads_a_runtime_standalone_after_the_startup_snapshot(tmp_path):
    from openjiuwen.core.events import HostPackageInstallRequest

    from agent_gateway.extensions_v2.management import containers
    from agent_gateway.extensions_v2.management.install_state import (
        ActiveInstance,
        ExtensionInstallRecord,
        ExtensionInstallState,
    )

    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    install_dir = tmp_path / "extension_pkgs"
    store = ExtensionInstallState.for_install_dir(install_dir)
    try:
        await manager.load_installed()
        root = install_dir / "demo.gateway" / "0.1.0"
        root.mkdir(parents=True)
        document = {
            "package_type": "extension",
            "schemaVersion": 1,
            "package": {"id": "demo.gateway", "version": "0.1.0", "domain": "gateway"},
            "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
        }
        (root / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
        (root / "extension.py").write_text(ENTRY, encoding="utf-8")
        store.upsert(
            ExtensionInstallRecord(
                package_id="demo.gateway",
                version="0.1.0",
                origin="hub",
                install_path=str(root),
                active=True,
                enabled=True,
                domain="gateway",
                status="pending",
            )
        )
        store.switch_active_instance(
            ActiveInstance(package_id="demo.gateway", version="0.1.0", kind="standalone")
        )

        async def trigger(operation, package_id, version, container_id, container_version):
            report = await manager.enable_version(package_id, version, skip_dependencies=True)
            request = HostPackageInstallRequest(
                package_id=package_id, version=version, operation=operation,
                container_id=container_id, container_version=container_version,
            )
            return containers.record_install_outcome(
                store, request, event_id="", success=report.status == "SUCCESS",
                error="" if report.status == "SUCCESS" else str(report.error),
            )

        await containers.sync_members(manager, store, trigger)

        record = store.get("demo.gateway", "0.1.0")
        assert record is not None and record.status == "active" and record.active is True
        assert runtime.user_handler_count == 1
    finally:
        await manager.close()
        await runtime.shutdown()


def _write_gateway_copy(root: Path) -> None:
    root.mkdir(parents=True)
    document = {
        "package_type": "extension",
        "schemaVersion": 1,
        "package": {"id": "demo.gateway", "version": "0.1.0", "domain": "gateway"},
        "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
    }
    (root / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
    (root / "extension.py").write_text(ENTRY, encoding="utf-8")


@pytest.mark.asyncio
async def test_root_resolution_prefers_the_registered_member(tmp_path):
    from types import SimpleNamespace

    from agent_gateway.extensions_v2.management.registry import GatewayPackageManager

    install_dir = tmp_path / "extension_pkgs"
    standard = install_dir / "demo.gateway" / "0.1.0"
    member = install_dir / "demo.bundle" / "1.0.0" / "plugins" / "demo.gateway"
    _write_gateway_copy(standard)
    _write_gateway_copy(member)
    manager = GatewayPackageManager(
        SimpleNamespace(active_record=lambda package_id: None),
        install_dir,
        recovery_data_dir=tmp_path / "extension",
    )
    manager.register_managed_root("demo.gateway", "0.1.0", member)
    manager._startup_loaded = True
    manager._accepted_roots.add(standard.resolve())

    assert manager._find_root("demo.gateway", "0.1.0") == member.resolve()
    manager._prefer_managed_roots()
    assert [item.root for item in manager.gateway_installed("demo.gateway")] == [member.resolve()]

    manager._accepted_roots.add(standard.resolve())
    report = await manager.remove_standalone_copy("demo.gateway", "0.1.0")

    assert report.status == "SUCCESS"
    assert not standard.exists()
    assert member.is_dir()
    assert [item.root for item in manager.gateway_installed("demo.gateway")] == [member.resolve()]


@pytest.mark.asyncio
async def test_accept_version_replaces_a_same_version_member_root(tmp_path):
    from types import SimpleNamespace

    from agent_gateway.extensions_v2.management.registry import GatewayPackageManager

    install_dir = tmp_path / "extension_pkgs"
    standard = install_dir / "demo.gateway" / "0.1.0"
    member = install_dir / "demo.bundle" / "1.0.0" / "plugins" / "demo.gateway"
    _write_gateway_copy(standard)
    _write_gateway_copy(member)
    manager = GatewayPackageManager(
        SimpleNamespace(active_record=lambda package_id: None),
        install_dir,
        recovery_data_dir=tmp_path / "extension",
    )
    manager.register_managed_root("demo.gateway", "0.1.0", member)

    manager.accept_version("demo.gateway", "0.1.0")

    assert manager._store.is_managed_root(member.resolve()) is False
    assert manager._find_root("demo.gateway", "0.1.0") == standard.resolve()


@pytest.mark.asyncio
@pytest.mark.parametrize("run_member", [False, True])
async def test_reported_remove_standalone_copy_deletes_only_the_standard_copy(tmp_path, run_member):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    install_dir = tmp_path / "extension_pkgs"
    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        assert (await manager.disable_version("demo.gateway", "0.1.0")).status == "SUCCESS"
        standard = install_dir / "demo.gateway" / "0.1.0"
        member = install_dir / "demo.bundle" / "1.0.0" / "plugins" / "demo.gateway"
        _write_gateway_copy(member)
        manager.register_managed_root("demo.gateway", "0.1.0", member)
        if run_member:
            assert (await manager.enable_version("demo.gateway", "0.1.0", skip_dependencies=True)).status == "SUCCESS"
            assert runtime.active_record("demo.gateway").root == member

        report = await manager.remove_standalone_copy("demo.gateway", "0.1.0")

        assert report.status == "SUCCESS"
        assert not standard.exists()
        assert member.is_dir()
        if run_member:
            assert runtime.active_record("demo.gateway").root == member
    finally:
        await manager.close()
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_remove_standalone_copy_refuses_the_running_instance(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        active = runtime.active_record("demo.gateway")
        report = await manager.remove_standalone_copy("demo.gateway", "0.1.0")
        assert report.status == "FAILED"
        assert active.root.is_dir()
        assert runtime.active_record("demo.gateway") == active
    finally:
        await manager.close()
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_remove_bundle_version_deletes_only_that_copy(tmp_path):
    from types import SimpleNamespace

    from agent_gateway.extensions_v2.management.registry import GatewayPackageManager

    install_dir = tmp_path / "extension_pkgs"
    first = install_dir / "demo.bundle" / "1.0.0"
    second = install_dir / "demo.bundle" / "1.0.1"
    _write_gateway_copy(first)
    _write_gateway_copy(second)
    manager = GatewayPackageManager(
        SimpleNamespace(active_record=lambda package_id: None),
        install_dir,
        recovery_data_dir=tmp_path / "extension",
    )

    error = await manager.remove_bundle_version("demo.bundle", "1.0.0")

    assert error == ""
    assert not first.exists()
    assert second.is_dir()


async def test_reinstall_after_manual_delete_clears_the_stale_report_row(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        root = manager.gateway_installed("demo.gateway")[0].root
        rmtree(root.parent)

        await manager.discard_stale_report_row("demo.gateway")

        state = (await manager._report.read_packages("demo.gateway")).get("demo.gateway")
        assert state is None
        assert runtime.active_packages() == ()
        report = await manager.install([_package_zip(tmp_path / "second")])
        assert [item.status for item in report] == ["SUCCESS"]
        state = (await manager._report.read_packages("demo.gateway")).get("demo.gateway")
        assert state is not None and state.active_version == "0.1.0"
        assert [item.package_id for item in runtime.active_packages()] == ["demo.gateway"]
    finally:
        await manager.close()


async def test_sync_releases_a_copy_deleted_while_loaded(tmp_path):
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        root = manager.gateway_installed("demo.gateway")[0].root
        store = ExtensionInstallState.for_install_dir(manager.install_dir)
        store.upsert(ExtensionInstallRecord(
            package_id="demo.gateway", version="0.1.0", origin="user",
            active=True, enabled=True, domain="gateway", status="active",
            install_path=str(root),
        ))
        store.switch_active_instance(ActiveInstance("demo.gateway", "0.1.0", "standalone"))
        rmtree(root.parent)
        triggered = []

        async def trigger(*args):
            triggered.append(args)

        from agent_gateway.extensions_v2.management import containers

        await containers.sync_members(manager, store, trigger)

        assert triggered == []
        assert runtime.active_packages() == ()
        state = (await manager._report.read_packages("demo.gateway")).get("demo.gateway")
        assert state is None
        record = store.get("demo.gateway")
        assert record is not None and record.active is False and record.status == "disabled"
    finally:
        await manager.close()


@pytest.mark.parametrize("with_report", [True, False])
async def test_prepared_builtin_is_loaded_but_not_exposed_to_package_management(
    tmp_path: Path, with_report: bool,
) -> None:
    from agent_gateway.common.extension_packages import BuiltinPackageError

    package_id = "demo.gateway"
    local = _installed_package(tmp_path, package_id, "gateway")
    store = local.parent.parent
    target = tmp_path / "builtin_extension_pkgs" / package_id / local.name
    target.parent.mkdir(parents=True)
    local.rename(target)
    path = target / "manifest.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "enable": False}))
    original = path.read_bytes()
    _installed_package(tmp_path, package_id, "gateway")
    state = ExtensionInstallState.for_install_dir(store)
    state.shared.update(lambda data: data.update(
        schema_version=2, builtin_install_dir=str(target.parent.parent),
        builtins=[{
            "package_id": package_id, "version": target.name, "domain": "gateway", "install_path": str(target),
        }],
        packages=[], conflicts={"domains": {}}, last_active_version={}, extra_field="keep",
    ))
    runtime = GatewayRuntime(channel=Channel(), config=GatewayExtensionConfig(
        install_dir=store, report_path=_report_path(tmp_path) if with_report else None,
        recovery_data_dir=tmp_path / "extension",
    ))
    try:
        await runtime.start()
        assert runtime.active_record(package_id).root == target
        await runtime.sync_container_members()
        assert runtime.active_record(package_id).root == target
        assert runtime.packages.query()["package_ids"] == []
        assert runtime.packages.query(package_id)["installed"] == []
        with pytest.raises(BuiltinPackageError):
            await runtime.packages.set_enabled(package_id, False)
        with pytest.raises(BuiltinPackageError):
            await runtime.packages.uninstall(package_id)
        assert state.shared.read()["extra_field"] == "keep"
        assert not _report_path(tmp_path).with_name("extension_install_report-conflicts.json").exists()
        assert path.read_bytes() == original
        assert local.is_dir()
    finally:
        await runtime.shutdown()


async def test_prepared_gateway_uses_switch_without_rewriting_manifest(tmp_path):
    root = _installed_package(tmp_path, "demo.gateway", "gateway")
    store = root.parent.parent
    state = ExtensionInstallState.for_install_dir(store)
    state.shared.update(lambda data: data.update(
        schema_version=2, packages=[], conflicts={"domains": {}}, last_active_version={}, builtin_conflicts=[],
    ))
    state.upsert(ExtensionInstallRecord(
        "demo.gateway", root.name, "user", domain="gateway", install_path=str(root),
        active=False, enabled=False, status="disabled",
    ))
    path = root / "manifest.json"
    original = path.read_bytes()
    runtime = GatewayRuntime(channel=Channel(), config=GatewayExtensionConfig(
        install_dir=store, report_path=_report_path(tmp_path), recovery_data_dir=tmp_path / "extension",
    ))
    try:
        await runtime.start()
        assert runtime.active_record("demo.gateway") is None
        assert (await runtime.packages.set_enabled("demo.gateway", True)).status == "SUCCESS"
        assert state.get("demo.gateway").enabled
        assert (await runtime.packages.set_enabled("demo.gateway", False)).status == "SUCCESS"
        assert not state.get("demo.gateway").enabled
        assert state.shared.read()["last_active_version"]["demo.gateway"] == root.name
        assert path.read_bytes() == original
    finally:
        await runtime.shutdown()


def _prepared_store(tmp_path: Path) -> ExtensionInstallState:
    state = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    state.shared.update(lambda data: data.update(
        schema_version=2, packages=[], conflicts={"domains": {}}, last_active_version={}, builtin_conflicts=[],
    ))
    return state


@pytest.mark.parametrize("with_report", [False, True])
@pytest.mark.parametrize("keep_enabled", [False, True])
async def test_bundle_release_preserves_member_choice(
    tmp_path: Path, with_report: bool, keep_enabled: bool,
) -> None:
    state = _prepared_store(tmp_path)
    runtime = GatewayRuntime(channel=Channel(), config=GatewayExtensionConfig(
        install_dir=tmp_path / "extension_pkgs", recovery_data_dir=tmp_path / "extension",
        report_path=_report_path(tmp_path) if with_report else None,
    ))
    package_id = "demo.gateway"
    root = _installed_bundle_member(runtime.packages, tmp_path, package_id=package_id, domain="gateway")
    manifest = root / "manifest.json"
    original = manifest.read_bytes()
    try:
        await runtime.start()
        assert runtime.user_handler_count == 1
        # The peer stops the whole bundle but keeps each member's individual choice.
        bundle = state.get_bundle("demo.bundle")
        state.deactivate_bundle(bundle.bundle_id, bundle.version)
        state.upsert_bundle(replace(bundle, active=False, status="disabled"))
        state.mark_bundle_member(
            bundle.bundle_id, bundle.version, package_id, enabled=keep_enabled, active=False, status="disabled",
        )
        await runtime.sync_container_members()
        await runtime.sync_container_members()
        assert runtime.user_handler_count == 0
        assert runtime.active_record(package_id) is None
        if with_report:
            report = yaml.safe_load(_report_path(tmp_path).read_text(encoding="utf-8"))
            assert package_id not in report["packages"]

        stopped = state.get_bundle("demo.bundle")
        member = stopped.member_records[0]
        assert (member.enabled, member.active, member.status) == (keep_enabled, False, "disabled")
        # Re-enable only the members selected in the shared state.
        state.upsert_bundle(replace(stopped, active=True, status="partial"))
        if member.enabled:
            state.mark_bundle_member(stopped.bundle_id, stopped.version, package_id, active=True, status="pending")
        await runtime.sync_container_members()
        assert runtime.user_handler_count == int(keep_enabled)
        assert runtime.is_active_package(package_id) is keep_enabled
        if with_report:
            report = yaml.safe_load(_report_path(tmp_path).read_text(encoding="utf-8"))
            assert (package_id in report["packages"]) is keep_enabled
        assert manifest.read_bytes() == original
    finally:
        await runtime.shutdown()


@pytest.mark.parametrize("operation", ["enable", "install", "upgrade"])
async def test_prepared_write_failure_releases_only_the_new_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str,
) -> None:
    state = _prepared_store(tmp_path)
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    package_id = "demo.gateway"
    target = "0.2.0"
    save = manager.prepared_packages.set_enabled

    def fail_target(root: Path, manifest: Manifest, enabled: bool) -> None:
        if enabled and manifest.version == target:
            raise PermissionError("install state is read-only")
        save(root, manifest, enabled)

    try:
        if operation == "upgrade":
            assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        archive = _package_zip(tmp_path, version=target)
        if operation == "enable":
            assert (await manager.install([archive]))[0].status == "SUCCESS"
            assert (await manager.set_enabled(package_id, False)).status == "SUCCESS"
        with monkeypatch.context() as patch:
            patch.setattr(manager.prepared_packages, "set_enabled", fail_target)
            if operation == "enable":
                report = await manager.set_enabled(package_id, True)
            else:
                report = (await manager.install([archive]))[0]

        assert report.status == "FAILED"
        assert runtime.user_handler_count == int(operation == "upgrade")
        active = runtime.active_record(package_id)
        if operation == "upgrade":
            assert active.version == "0.1.0"
            assert state.get(package_id, "0.1.0").enabled
        else:
            assert active is None
        assert (manager.install_dir / package_id / target).is_dir() == (operation == "enable")
        if operation == "enable":
            assert not state.get(package_id, target).enabled
            assert (await manager.set_enabled(package_id, True)).status == "SUCCESS"
        else:
            assert state.get(package_id, target) is None
            assert (await manager.install([archive]))[0].status == "SUCCESS"
        assert runtime.active_record(package_id).version == target
        assert runtime.user_handler_count == 1
    finally:
        await manager.close()
        await runtime.shutdown()


def test_installed_packages_distinguish_missing_from_unreadable_state(tmp_path: Path) -> None:
    state = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    assert state.packages() == []
    state.path.mkdir(parents=True, exist_ok=True)
    with pytest.raises(OSError):
        state.packages()
    assert state.path.is_dir()


@pytest.mark.parametrize("damaged", ["{", "[]"])
async def test_corrupt_install_state_does_not_release_live_handlers(tmp_path: Path, damaged: str) -> None:
    from agent_gateway.extensions_v2.management import containers

    state = _prepared_store(tmp_path)
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime)
    try:
        assert (await manager.install([_package_zip(tmp_path)]))[0].status == "SUCCESS"
        active = runtime.active_record("demo.gateway")
        original = state.path.read_bytes()
        state.path.write_text(damaged, encoding="utf-8")
        try:
            with pytest.raises(ValueError):
                await containers.sync_members(manager, state, pytest.fail)
            assert state.path.read_text(encoding="utf-8") == damaged
            assert runtime.active_record("demo.gateway") == active
            assert runtime.user_handler_count == 1
        finally:
            state.path.write_bytes(original)
    finally:
        await manager.close()
        await runtime.shutdown()


@pytest.mark.parametrize("provider_ready", [False, True])
async def test_runtime_enable_checks_builtin_dependency_report(tmp_path: Path, provider_ready: bool) -> None:
    state = _prepared_store(tmp_path)
    consumer = _installed_package(tmp_path, "consumer.gateway", "gateway")
    provider = _installed_package(tmp_path / "builtin", "provider.gateway", "gateway")
    if not provider_ready:
        (provider / "extension.py").write_text(BAD_ENTRY, encoding="utf-8")
    _requires(consumer, provider.parent.name)
    state.shared.update(lambda data: data.update(
        builtin_install_dir=str(provider.parent.parent),
        builtins=[{
            "package_id": provider.parent.name, "version": provider.name,
            "domain": "gateway", "install_path": str(provider),
        }],
    ))
    state.upsert(ExtensionInstallRecord(
        consumer.parent.name, consumer.name, "user", domain="gateway", install_path=str(consumer),
        active=False, enabled=False, status="disabled",
    ))
    runtime = GatewayRuntime(channel=Channel(), config=GatewayExtensionConfig(
        install_dir=consumer.parent.parent, report_path=_report_path(tmp_path), recovery_data_dir=tmp_path / "extension",
    ))
    try:
        await runtime.start()
        await runtime.sync_container_members()
        assert runtime.is_active_package(provider.parent.name) is provider_ready
        assert not runtime.is_active_package(consumer.parent.name)
        state.mark(consumer.parent.name, active=True, enabled=True, status="pending")
        await runtime.sync_container_members()
        record = state.get(consumer.parent.name)
        assert runtime.is_active_package(consumer.parent.name) is provider_ready
        assert record.status == ("active" if provider_ready else "failed")
        assert record.enabled
    finally:
        await runtime.shutdown()


@pytest.mark.parametrize("enabled", [True, False])
async def test_prepared_start_without_report_uses_the_saved_switch(tmp_path: Path, enabled: bool) -> None:
    root = _installed_package(tmp_path, "demo.gateway", "gateway")
    path = root / "manifest.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "enable": not enabled}), encoding="utf-8")
    original = path.read_bytes()
    state = _prepared_store(tmp_path)
    if enabled:
        # The selected older version must survive discovery of a newer copy.
        _package_zip(tmp_path, version="0.2.0")
        (tmp_path / "src" / "demo.gateway" / "0.2.0").rename(root.parent / "0.2.0")
    state.upsert(ExtensionInstallRecord(
        "demo.gateway", root.name, "user", domain="gateway", install_path=str(root),
        active=enabled, enabled=enabled, status="active" if enabled else "disabled",
    ))
    runtime = await _runtime(tmp_path)
    try:
        assert runtime.is_active_package("demo.gateway") is enabled
        assert await runtime.packages.load_installed() == []
        if enabled:
            assert runtime.active_record("demo.gateway").root == root
        assert path.read_bytes() == original
        assert not _report_path(tmp_path).exists()
    finally:
        await runtime.shutdown()


@pytest.mark.parametrize("migrated", [True, False])
@pytest.mark.parametrize("with_report", [True, False])
async def test_uploaded_package_switch_depends_on_workspace_migration(
    tmp_path: Path, migrated: bool, with_report: bool,
) -> None:
    if migrated:
        _prepared_store(tmp_path)
    runtime = await _runtime(tmp_path)
    manager = await _reported_manager(tmp_path, runtime) if with_report else runtime.packages
    try:
        report = (await manager.install([_package_zip(tmp_path, enable=False)]))[0]
        assert report.status == "SUCCESS"
        assert runtime.is_active_package("demo.gateway") is migrated
        assert runtime.user_handler_count == int(migrated)
        root = manager.gateway_installed("demo.gateway")[0].root
        if migrated and not with_report:
            assert (await manager.set_enabled("demo.gateway", False)).status == "SUCCESS"
            assert (await manager.set_enabled("demo.gateway", True)).status == "SUCCESS"
            assert (await manager.reload("demo.gateway")).status == "SUCCESS"
        assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["enable"] is False
    finally:
        if with_report:
            await manager.close()
        await runtime.shutdown()


@pytest.mark.parametrize("provider", ["ready", "failed", "agentserver"])
async def test_prepared_start_without_report_requires_a_running_local_provider(tmp_path: Path, provider: str) -> None:
    _prepared_store(tmp_path)
    domain = "agentserver" if provider == "agentserver" else "gateway"
    root = _installed_package(tmp_path, "demo.provider", domain)
    if provider == "failed":
        (root / "extension.py").write_text(BAD_ENTRY, encoding="utf-8")
    _requires(_installed_package(tmp_path, "demo.consumer", "gateway"), "demo.provider")
    runtime = await _runtime(tmp_path)
    try:
        assert runtime.is_active_package("demo.provider") is (provider == "ready")
        assert runtime.is_active_package("demo.consumer") is (provider == "ready")
    finally:
        await runtime.shutdown()
