# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Management responses must reconcile this host even when they fail."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agent_gateway.channel_manager.web import extension_package_handlers as handlers


def test_cancelled_candidate_has_no_installed_versions_or_read_error(tmp_path, monkeypatch, caplog):
    from types import SimpleNamespace
    from agent_gateway.extensions_v2 import assembly

    runtime = SimpleNamespace(
        config=SimpleNamespace(enabled=True, install_dir=tmp_path),
        packages=SimpleNamespace(active_records=lambda: ()),
    )
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    assert handlers._gateway_package_state("demo.cancelled") == (None, None, frozenset())
    assert "could not read the installed" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("ok", [True, False])
async def test_management_sync_runs_after_failed_responses(monkeypatch, ok: bool) -> None:
    calls: list[int] = []

    async def fake_sync() -> None:
        calls.append(1)

    monkeypatch.setattr(handlers, "_sync_gateway_members", fake_sync)

    await handlers._sync_after_management(ok, {})

    assert calls == [1]


@pytest.mark.asyncio
async def test_container_forward_requires_all_gateway_members(monkeypatch) -> None:
    from e2a.message import ReqMethod

    captured: dict = {}

    async def fake_proxy(**kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(handlers, "proxy_unary_request", fake_proxy)

    await handlers._forward_with_member_sync(
        channel=object(),
        resolve_client=lambda: object(),
        ws=object(),
        req_id="req-1",
        params={"paths": ["/tmp/demo.zip"]},
        session_id=None,
        user_id=None,
        method=ReqMethod.EXTENSIONS_V2_INSTALL,
    )

    assert captured["metadata"] == {"extensions_v2_require_all_members": True}


@pytest.mark.asyncio
async def test_container_forward_drains_proxy_task_when_caller_is_cancelled(monkeypatch) -> None:
    from e2a.message import ReqMethod

    started = asyncio.Event()
    drained = asyncio.Event()

    async def fake_proxy(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0)
            raise
        finally:
            drained.set()

    async def fake_sync():
        return None

    monkeypatch.setattr(handlers, "proxy_unary_request", fake_proxy)
    monkeypatch.setattr(handlers, "_sync_gateway_members", fake_sync)
    monkeypatch.setattr(handlers, "_SYNC_POLL_SECONDS", 0.001)
    task = asyncio.create_task(handlers._forward_with_member_sync(
        channel=object(),
        resolve_client=lambda: object(),
        ws=object(),
        req_id="req-cancel",
        params={},
        session_id=None,
        user_id=None,
        method=ReqMethod.EXTENSIONS_V2_INSTALL,
    ))
    await started.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert drained.is_set()


@pytest.mark.asyncio
async def test_container_forward_logs_proxy_error_when_caller_is_cancelled(
    monkeypatch, caplog
) -> None:
    from e2a.message import ReqMethod

    fail_proxy = asyncio.Event()
    proxy_failed = asyncio.Event()

    async def fake_proxy(**kwargs):
        await fail_proxy.wait()
        try:
            raise RuntimeError("proxy failed during member sync")
        finally:
            proxy_failed.set()

    async def fake_sync():
        fail_proxy.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(handlers, "proxy_unary_request", fake_proxy)
    monkeypatch.setattr(handlers, "_sync_gateway_members", fake_sync)
    monkeypatch.setattr(handlers, "_SYNC_POLL_SECONDS", 0.001)
    task = asyncio.create_task(handlers._forward_with_member_sync(
        channel=object(),
        resolve_client=lambda: object(),
        ws=object(),
        req_id="req-error",
        params={},
        session_id=None,
        user_id=None,
        method=ReqMethod.EXTENSIONS_V2_INSTALL,
    ))
    await proxy_failed.wait()

    task.cancel()
    with caplog.at_level("WARNING", logger=handlers.__name__):
        with pytest.raises(asyncio.CancelledError):
            await task

    messages = [record.message for record in caplog.records]
    assert messages.count(
        "[GatewayExtensions] forwarded management task failed while draining"
    ) == 1


@pytest.mark.asyncio
async def test_container_forward_repeated_cancel_still_drains_proxy_task(monkeypatch) -> None:
    from e2a.message import ReqMethod

    started = asyncio.Event()
    cancelling = asyncio.Event()
    release = asyncio.Event()
    drained = asyncio.Event()

    async def fake_proxy(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelling.set()
            await release.wait()
            raise
        finally:
            drained.set()

    async def fake_sync():
        return None

    monkeypatch.setattr(handlers, "proxy_unary_request", fake_proxy)
    monkeypatch.setattr(handlers, "_sync_gateway_members", fake_sync)
    monkeypatch.setattr(handlers, "_SYNC_POLL_SECONDS", 0.001)
    task = asyncio.create_task(handlers._forward_with_member_sync(
        channel=object(),
        resolve_client=lambda: object(),
        ws=object(),
        req_id="req-repeated-cancel",
        params={},
        session_id=None,
        user_id=None,
        method=ReqMethod.EXTENSIONS_V2_INSTALL,
    ))
    await started.wait()
    task.cancel()
    await cancelling.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert drained.is_set()


def test_bundle_projection_forces_disabled_for_an_inactive_record(tmp_path) -> None:
    from agent_gateway.extensions_v2.management.install_state import (
        BundleMemberRecord,
        ExtensionBundleMember,
        ExtensionBundleRecord,
        ExtensionInstallState,
    )

    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert_bundle(
        ExtensionBundleRecord(
            bundle_id="demo.bundle",
            version="1.0.0",
            origin="user",
            members=(ExtensionBundleMember("demo.gw", "1.0.0", "gateway"),),
            member_records=(
                BundleMemberRecord(
                    package_id="demo.gw", version="1.0.0", domain="gateway",
                    enabled=True, active=True, status="active",
                ),
            ),
            status="partial",
            active=False,
        )
    )

    projection = handlers._project_bundle(
        store, {"bundleId": "demo.bundle", "version": "1.0.0", "overallStatus": "enabled"},
    )

    assert projection["overallStatus"] == "disabled"


@pytest.fixture
def bundle_state_read(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from agent_gateway.extensions_v2 import assembly

    runtime = SimpleNamespace(config=SimpleNamespace(install_dir=tmp_path))
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    store = handlers.ExtensionInstallState.for_install_dir(tmp_path)
    monkeypatch.setattr(handlers.ExtensionInstallState, "for_install_dir", lambda _: store)
    read = Mock(return_value={})
    monkeypatch.setattr(store.shared, "read", read)
    return read


def test_management_bundle_results_share_one_read_and_refresh_next_time(bundle_state_read) -> None:
    member = {"package_id": "gw", "version": "1", "domain": "gateway"}
    bundle = {
        "bundle_id": "suite", "members": [member],
        "member_records": [dict(member, active=True, enabled=True, status="active")],
    }
    old = dict(bundle, version="2", active=False)
    latest = dict(bundle, version="10", active=True)
    bundle_state_read.return_value = {"bundles": [old, latest]}
    missing = {"bundleId": "suite", "version": "7", "overallStatus": "remote"}
    payload = {
        "bundle": {"bundleId": "suite", "label": "local"},
        "bundles": [{"bundleId": "suite", "version": "2"}, None, {"bundleId": "suite"}, missing],
    }

    result = handlers._refresh_management_payload(payload)
    assert bundle_state_read.call_count == 1
    assert result["bundle"]["overallStatus"] == "enabled"
    assert result["bundle"]["label"] == "local"
    assert result["bundles"][0]["overallStatus"] == "disabled"
    assert result["bundles"][1] is None
    assert result["bundles"][2]["overallStatus"] == "enabled"
    assert result["bundles"][2]["members"] == result["bundle"]["members"]
    assert result["bundles"][3] is missing

    bundle_state_read.return_value = {"bundles": [old]}
    assert handlers._refresh_management_payload(payload)["bundle"]["overallStatus"] == "disabled"
    assert bundle_state_read.call_count == 2


def test_management_bundle_list_keeps_remote_results_when_store_is_empty(bundle_state_read) -> None:
    assert handlers._refresh_management_payload({"bundles": [None]}) == {"bundles": [None]}
    bundle_state_read.assert_not_called()
    payload = {"bundles": [{"bundleId": "one"}, {"bundleId": "two", "overallStatus": "partial"}]}
    assert handlers._refresh_management_payload(payload) == payload
    bundle_state_read.assert_called_once_with()


def test_management_payload_reflects_a_failed_standalone_load(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.management.install_state import (
        ExtensionInstallRecord,
        ExtensionInstallState,
    )

    install_dir = tmp_path / "extension_pkgs"
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(
        ExtensionInstallRecord(
            package_id="demo.gw", version="1.0.0", origin="hub",
            active=False, enabled=False, domain="gateway", status="failed", error="load failed",
        )
    )
    monkeypatch.setattr(
        assembly,
        "get_gateway_runtime",
        lambda: SimpleNamespace(config=SimpleNamespace(install_dir=install_dir)),
    )

    refreshed = handlers._refresh_management_payload(
        {"reports": [{"package_id": "demo.gw", "status": "SUCCESS", "error": None}]},
    )

    assert refreshed["reports"][0]["status"] == "FAILED"
    assert refreshed["reports"][0]["error"]["message"] == "load failed"


class _FakeChannel:
    """Capture locally answered frames and registered handlers."""

    def __init__(self) -> None:
        self.methods: dict = {}
        self.responses: list[dict] = []

    def register_method(self, name: str, handler) -> None:
        self.methods[name] = handler

    async def send_response(self, ws, req_id: str, *, ok: bool, payload=None, error=None, code=None) -> None:
        self.responses.append({"req_id": req_id, "ok": ok, "payload": payload, "error": error, "code": code})


class _FakeManager:
    """Stand-in for GatewayPackageManager exposing only what the query needs."""

    def __init__(self, state: dict, domains: dict[str, str] | None = None) -> None:
        self.state = state
        self.domains = domains or {}

    def query(self, package_id: str | None = None) -> dict:
        if package_id is None:
            return self.state
        return {
            "active": [item for item in self.state["active"] if item["package_id"] == package_id],
            "package_ids": [package_id] if any(item["package_id"] == package_id for item in self.state["active"]) else [],
            "installed": [
                item["install_path"] for item in self.state["installed_packages"]
                if item["package_id"] == package_id
            ],
            "installed_packages": [
                item for item in self.state["installed_packages"] if item["package_id"] == package_id
            ],
            "inflight": {},
            "published": {},
        }

    async def get_package_domain(self, package_id: str) -> str | None:
        return self.domains.get(package_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("startup_pending", [False, True])
async def test_conflict_choice_follows_staging_owner_before_installed_domain(monkeypatch, tmp_path, startup_pending):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from agent_gateway.extensions_v2 import assembly

    manager = SimpleNamespace(
        get_package_domain=AsyncMock(return_value="gateway"),
        resolve_conflict=AsyncMock(return_value={"resolved": True, "conflicts": []}),
        startup_pending=startup_pending,
    )
    runtime = SimpleNamespace(packages=manager, config=SimpleNamespace(report_path=tmp_path / "report.yaml"))
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    monkeypatch.setattr(handlers, "ConflictDiagnostics", lambda _: SimpleNamespace(
        candidates=lambda owner: (("demo.gateway", tmp_path / "staged"),) if owner == "agentserver" else (),
        pending_enables=lambda: {},
    ))

    handled = await handlers._resolve_gateway_conflict(
        _FakeChannel(), object(), "req", {"issue_id": "issue", "package_id": "demo.gateway", "enable": False},
    )

    assert handled is startup_pending
    if startup_pending:
        manager.resolve_conflict.assert_awaited_once()
    else:
        manager.resolve_conflict.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", ["zh", "en"])
@pytest.mark.parametrize("failure", ["query", "cancelled", "route", "resolve"])
async def test_conflict_request_failures_do_not_leak_internal_details(monkeypatch, tmp_path, locale, failure):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from openjiuwen.core.common.exception.codes import StatusCode
    from openjiuwen.core.extension import ExtensionFailure
    from agent_gateway.extensions_v2 import assembly

    channel = _FakeChannel()
    manager = SimpleNamespace(
        conflict_snapshot=AsyncMock(return_value=[]),
        get_package_domain=AsyncMock(return_value="gateway"),
        resolve_conflict=AsyncMock(side_effect=ExtensionFailure(
            StatusCode.EXTENSION_MANIFEST_INVALID, reason="private-path",
        )),
    )
    runtime = SimpleNamespace(packages=manager, config=SimpleNamespace(report_path=tmp_path / "report.yaml"))
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    if failure == "query":
        manager.conflict_snapshot.side_effect = ValueError("private-path")
    elif failure == "cancelled":
        def broken_operations(self):
            raise OSError("private-path")

        monkeypatch.setattr(handlers.ConflictDiagnostics, "cancelled_operations", broken_operations)
    elif failure == "route":
        manager.get_package_domain.side_effect = KeyError("private-path")
    if failure in {"query", "cancelled"}:
        await handlers._forward_query_with_local_state(
            channel=channel, resolve_client=lambda: None, ws=object(), req_id="req",
            params={"conflicts": True, "locale": locale}, session_id=None, user_id=None,
        )
    else:
        assert await handlers._resolve_gateway_conflict(
            channel, object(), "req",
            {"enable": False, "package_id": "demo.gateway", "issue_id": "id", "locale": locale},
        )
    response, = channel.responses
    assert not response["ok"] and response["code"] is None
    assert "private-path" not in response["error"]
    assert ("Please try again" if locale == "en" else "请重试") in response["error"]


@pytest.mark.asyncio
async def test_missing_conflict_root_returns_stale_choice_instead_of_a_key_error(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.management.registry import GatewayPackageManager

    config = SimpleNamespace(report_path=tmp_path / "report.yaml", recovery_data_dir=tmp_path)
    runtime = SimpleNamespace(config=config)
    manager = GatewayPackageManager(runtime, tmp_path / "pkgs", report_path=config.report_path)
    runtime.packages = manager
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    monkeypatch.setattr(manager, "get_package_domain", AsyncMock(return_value="gateway"))
    monkeypatch.setattr(manager, "_scan_conflicts", lambda: [
        SimpleNamespace(issue_id="issue", options=("demo.gateway",)),
    ])
    channel = _FakeChannel()
    assert await handlers._resolve_gateway_conflict(
        channel, object(), "req", {"package_id": "demo.gateway", "issue_id": "issue", "enable": False},
    )
    reply, = channel.responses
    assert not reply["ok"] and reply["code"] is None
    assert reply["error"] == "冲突内容已变化，请重新选择。"


@pytest.mark.asyncio
async def test_conflict_query_is_forwarded_when_gateway_runtime_is_unavailable(monkeypatch):
    from agent_gateway.extensions_v2 import assembly
    from unittest.mock import AsyncMock

    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    proxy = AsyncMock()
    monkeypatch.setattr(handlers, "proxy_unary_request", proxy)
    channel = _FakeChannel()

    await handlers._forward_query_with_local_state(
        channel=channel, resolve_client=lambda: object(), ws=object(), req_id="req",
        params={"conflicts": True, "locale": "zh"}, session_id=None, user_id=None,
    )

    proxy.assert_awaited_once()
    assert proxy.call_args.kwargs["params"] == {"conflicts": True, "locale": "zh"}
    assert channel.responses == []


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["extensions.v2.install", "extensions.v2.import"])
@pytest.mark.parametrize("locale", ["zh", "en"])
async def test_new_install_is_refused_before_forwarding_during_startup(monkeypatch, method, locale):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from agent_gateway.extensions_v2 import assembly
    from openjiuwen.core.extension.conflicts import StartupConflictPendingError

    runtime = SimpleNamespace(packages=SimpleNamespace(
        ensure_install_allowed=Mock(side_effect=StartupConflictPendingError),
    ))
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    forwarded = AsyncMock()
    monkeypatch.setattr(handlers, "_forward_with_member_sync", forwarded)
    channel = _FakeChannel()
    handlers.register_extension_package_handlers(channel, lambda: object())

    await channel.methods[method](object(), "req", {"locale": locale, "package_ids": ["demo.plugin"]}, None)

    forwarded.assert_not_awaited()
    assert channel.responses[0]["ok"] is False
    assert channel.responses[0]["error"] == StartupConflictPendingError().message(locale)
    assert channel.responses[0]["code"] is None


@pytest.mark.asyncio
async def test_import_inspection_remains_available_during_startup(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from agent_gateway.extensions_v2 import assembly
    from openjiuwen.core.extension.conflicts import StartupConflictPendingError

    guard = Mock(side_effect=StartupConflictPendingError)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: SimpleNamespace(
        packages=SimpleNamespace(ensure_install_allowed=guard),
    ))
    forwarded = AsyncMock()
    monkeypatch.setattr(handlers, "_forward_with_member_sync", forwarded)
    channel = _FakeChannel()
    handlers.register_extension_package_handlers(channel, lambda: object())
    params = {"path": "/tmp/demo.zip", "inspect": True}

    await channel.methods["extensions.v2.import"](object(), "req", params, None)

    guard.assert_not_called()
    forwarded.assert_awaited_once()
    assert forwarded.call_args.kwargs["params"] == params
    assert channel.responses == []


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", ["zh", "en"])
async def test_local_cli_refuses_new_installs_during_startup(monkeypatch, locale):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from agent_gateway.extensions_v2.management import local_cli
    from openjiuwen.core.extension.conflicts import StartupConflictPendingError

    monkeypatch.setattr(local_cli, "LocalControl", lambda _name, handle, **_kwargs: SimpleNamespace(
        start=AsyncMock(), close=AsyncMock(), handler=handle,
    ))
    runtime = SimpleNamespace(packages=SimpleNamespace(
        ensure_install_allowed=Mock(side_effect=StartupConflictPendingError),
    ))
    control = await local_cli.start_local_cli(runtime)

    response = await control.handler("install", {"paths": ["missing.zip"], "locale": locale})

    assert response == {"ok": False, "payload": {"error": StartupConflictPendingError().message(locale)}}


@pytest.fixture
async def cli_install(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from agent_gateway.extensions_v2.management import local_cli

    archive = tmp_path / "demo.zip"
    archive.touch()
    runtime = SimpleNamespace(
        channel=SimpleNamespace(agent_client=object()),
        config=SimpleNamespace(install_dir=tmp_path, dependency_timeout=12),
        packages=SimpleNamespace(ensure_install_allowed=Mock()),
        sync_container_members=AsyncMock(),
    )
    monkeypatch.setattr(local_cli.LocalControl, "start", AsyncMock())
    monkeypatch.setattr(local_cli, "_SYNC_POLL_SECONDS", 0.001)
    control = await local_cli.start_local_cli(runtime)
    return control._handler, {"paths": [str(archive)], "locale": "en"}, runtime


@pytest.mark.parametrize("during_sync", [False, True])
async def test_cli_install_cancellation_drains_forwarding(cli_install, monkeypatch, during_sync, caplog):
    from agent_gateway.extensions_v2.management import local_cli

    handle, params, runtime = cli_install
    started = asyncio.Event()
    syncing = asyncio.Event()
    cancelling = asyncio.Event()
    release = asyncio.Event()
    child = None

    async def forward(**kwargs):
        nonlocal child
        child = asyncio.current_task()
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelling.set()
            await release.wait()
            raise OSError("forward cleanup failed")

    async def sync():
        syncing.set()
        await asyncio.Event().wait()

    runtime.sync_container_members.side_effect = sync
    monkeypatch.setattr(local_cli, "fetch_agent_unary", forward)
    request = asyncio.create_task(handle("install", params))
    try:
        async with asyncio.timeout(5):
            await (syncing if during_sync else started).wait()
            request.cancel("first")
            await asyncio.sleep(0)
            assert not request.done()
            await cancelling.wait()
            request.cancel("second")
            await asyncio.sleep(0)
            assert not request.done() and not child.done()
            release.set()
            with pytest.raises(asyncio.CancelledError, match="first"):
                await request
        assert child.done()
        assert "forward cleanup failed" in caplog.text
    finally:
        release.set()
        for task in (request, child):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


async def test_cli_install_keeps_forward_result_after_sync_error(cli_install, monkeypatch):
    from agent_gateway.extensions_v2.management import local_cli

    handle, params, runtime = cli_install
    synced = asyncio.Event()
    captured = {}

    async def forward(**kwargs):
        captured.update(kwargs)
        await synced.wait()
        return True, {"reports": []}

    async def sync():
        if not synced.is_set():
            synced.set()
            raise OSError("sync unavailable")

    runtime.sync_container_members.side_effect = sync
    monkeypatch.setattr(local_cli, "fetch_agent_unary", forward)
    async with asyncio.timeout(5):
        assert await handle("install", params) == {"ok": True, "payload": {"reports": []}}
    assert captured["metadata"] == {"extensions_v2_require_all_members": True}
    assert captured["params"] == params
    assert captured["timeout_seconds"] == 42
    assert runtime.sync_container_members.await_count == 2


def _query_fixture() -> tuple[_FakeManager, dict]:
    local_state = {
        "active": [
            {
                "package_id": "workswarm.theme", "version": "2.2.3", "root": "/shared/gw/theme",
                "generation": 1, "requires_packages": [], "domain": "gateway",
            },
        ],
        "package_ids": ["workswarm.theme"],
        "installed": ["/shared/gw/theme", "/shared/gw/freeze"],
        "installed_packages": [
            {
                "package_id": "workswarm.theme", "version": "2.2.3",
                "domain": "gateway", "install_path": "/shared/gw/theme",
            },
            {
                "package_id": "manual.freeze", "version": "1.0.0",
                "domain": "gateway", "install_path": "/shared/gw/freeze",
            },
        ],
        "inflight": {},
        "published": {"workswarm.theme": ["theme"]},
    }
    remote_state = {
        "active": [
            {
                "package_id": "token.weather.glass", "version": "1.2.1", "root": "/shared/as/weather",
                "generation": 1, "requires_packages": [], "domain": "agentserver",
            },
        ],
        "installed": ["/shared/as/weather"],
        "installed_packages": [
            {
                "package_id": "token.weather.glass", "version": "1.2.1",
                "domain": "agentserver", "install_path": "/shared/as/weather",
            },
        ],
        "inflight": {},
        "published": {"token.weather.glass": ["weather"]},
        "packages": [
            {
                "package_id": "token.weather.glass", "domain": "agentserver",
                "active_version": "1.2.1", "status": "success",
            },
        ],
        "package_ids": ["token.weather.glass"],
    }
    return _FakeManager(local_state), remote_state


@pytest.mark.asyncio
async def test_query_merges_gateway_state_into_agentserver_response(monkeypatch) -> None:
    from types import SimpleNamespace

    from e2a.message import ReqMethod

    from agent_gateway.extensions_v2 import assembly

    manager, remote_state = _query_fixture()
    captured: dict = {}

    async def fake_proxy(**kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(handlers, "proxy_unary_request", fake_proxy)
    monkeypatch.setattr(
        assembly,
        "get_gateway_runtime",
        lambda: SimpleNamespace(
            config=SimpleNamespace(enabled=True, dependency_timeout=300.0),
            packages=manager,
        ),
    )

    channel = _FakeChannel()
    handlers.register_extension_package_handlers(channel, lambda: object())
    await channel.methods[ReqMethod.EXTENSIONS_V2_QUERY.value](None, "req-1", {}, None, None)

    assert captured["transform_payload"] is not None
    merged = captured["transform_payload"]({"state": remote_state})["state"]
    rows = {row["package_id"]: row for row in merged["packages"]}

    assert set(rows) == {"workswarm.theme", "manual.freeze", "token.weather.glass"}
    assert rows["workswarm.theme"]["active_version"] == "2.2.3"
    assert rows["manual.freeze"]["active_version"] is None
    assert rows["token.weather.glass"]["active_version"] == "1.2.1"
    assert merged["installed"][0] == "/shared/gw/theme"
    assert "/shared/as/weather" in merged["installed"]
    assert merged["published"] == {"workswarm.theme": ["theme"], "token.weather.glass": ["weather"]}
    # Installed-but-inactive ids are not successful activations.
    assert set(merged["package_ids"]) == {"workswarm.theme", "token.weather.glass"}


@pytest.mark.asyncio
async def test_conflict_query_reads_current_snapshot_without_forwarding(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from e2a.message import ReqMethod

    from agent_gateway.extensions_v2 import assembly

    class Manager:
        async def conflict_snapshot(self, locale):
            assert locale == "en"
            return [{"id": "stable", "message": "A requires B", "packages": ["a", "b"],
                     "options": ["a"], "domain": "agentserver"}]

    monkeypatch.setattr(
        assembly, "get_gateway_runtime",
        lambda: SimpleNamespace(config=SimpleNamespace(report_path=tmp_path / "report.yaml"),
                                packages=Manager()),
    )
    channel = _FakeChannel()
    handlers.register_extension_package_handlers(channel, lambda: None)

    await channel.methods[ReqMethod.EXTENSIONS_V2_QUERY.value](
        None, "req-conflict", {"conflicts": True, "locale": "en"}, None, None,
    )

    assert channel.responses[0]["payload"]["conflicts"][0]["message"] == "A requires B"
    assert "code" not in channel.responses[0]["payload"]["conflicts"][0]


@pytest.mark.asyncio
async def test_query_for_gateway_package_is_answered_without_forwarding(monkeypatch) -> None:
    from types import SimpleNamespace

    from e2a.message import ReqMethod

    from agent_gateway.extensions_v2 import assembly

    manager, _ = _query_fixture()
    manager.domains = {"workswarm.theme": "gateway"}
    forwarded: list[dict] = []

    async def fake_proxy(**kwargs):
        forwarded.append(kwargs)
        return True

    monkeypatch.setattr(handlers, "proxy_unary_request", fake_proxy)
    monkeypatch.setattr(
        assembly,
        "get_gateway_runtime",
        lambda: SimpleNamespace(
            config=SimpleNamespace(enabled=True, dependency_timeout=300.0),
            packages=manager,
        ),
    )

    channel = _FakeChannel()
    handlers.register_extension_package_handlers(channel, lambda: object())
    await channel.methods[ReqMethod.EXTENSIONS_V2_QUERY.value](
        None, "req-2", {"package_id": "workswarm.theme"}, None, None,
    )

    assert forwarded == []
    assert channel.responses[0]["ok"] is True
    state = channel.responses[0]["payload"]["state"]
    assert [row["package_id"] for row in state["packages"]] == ["workswarm.theme"]
    assert state["packages"][0]["active_version"] == "2.2.3"


def test_query_survives_an_unavailable_local_snapshot() -> None:
    _, remote_state = _query_fixture()

    class FailingManager:
        def query(self, package_id=None):
            raise RuntimeError("store unavailable")

    state, records = handlers._read_local_query_state(FailingManager(), None, None)
    assert state is None
    assert records == {}

    merged = handlers._merge_remote_query(state, records)({"state": remote_state})

    assert [row["package_id"] for row in merged["state"]["packages"]] == ["token.weather.glass"]


@pytest.mark.asyncio
async def test_query_for_gateway_package_fails_when_local_state_is_unavailable(monkeypatch) -> None:
    from types import SimpleNamespace

    from e2a.message import ReqMethod

    from agent_gateway.extensions_v2 import assembly

    class FailingManager:
        async def get_package_domain(self, package_id: str) -> str:
            return "gateway"

        def query(self, package_id=None):
            raise RuntimeError("store unavailable")

    monkeypatch.setattr(
        assembly,
        "get_gateway_runtime",
        lambda: SimpleNamespace(
            config=SimpleNamespace(enabled=True, dependency_timeout=300.0),
            packages=FailingManager(),
        ),
    )

    channel = _FakeChannel()
    handlers.register_extension_package_handlers(channel, lambda: object())
    await channel.methods[ReqMethod.EXTENSIONS_V2_QUERY.value](
        None, "req-3", {"package_id": "workswarm.theme"}, None, None,
    )

    assert channel.responses[0]["ok"] is False
    assert channel.responses[0]["code"] == "SERVICE_UNAVAILABLE"


@pytest.mark.asyncio
@pytest.mark.parametrize("search,locale", [("", "zh"), ("demo.gateway", "en"), ("builtin.only", "zh")])
async def test_query_reports_only_ordinary_copy_of_reserved_gateway_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, search: str, locale: str,
) -> None:
    from types import SimpleNamespace

    from e2a.message import ReqMethod

    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.management.install_state import ExtensionInstallRecord, ExtensionInstallState

    package_id = "demo.gateway"
    store = tmp_path / "extension_pkgs"
    root = store / package_id / "1.0.0"
    root.mkdir(parents=True)
    (root / "manifest.json").write_text("{}", encoding="utf-8")
    state = ExtensionInstallState.for_install_dir(store)
    state.upsert(ExtensionInstallRecord(
        package_id, root.name, "user", domain="gateway", install_path=str(root), active=True, status="active",
    ))
    manager = _FakeManager({"active": [], "installed_packages": [], "installed": []})
    manager.prepared_packages = SimpleNamespace(reserved={package_id, "builtin.only"})
    config = SimpleNamespace(enabled=True, install_dir=store, dependency_timeout=300.0)
    runtime = SimpleNamespace(config=config, packages=manager)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    remote = {
        "packages": [{"package_id": package_id, "domain": "gateway", "status": "failed"}],
        "active": [{"package_id": package_id, "domain": "gateway", "root": "/builtin/copy"}],
        "published": {package_id: ["builtin"]}, "package_ids": [package_id],
    }
    channel = _FakeChannel()

    async def forward(*, transform_payload, **kwargs) -> None:
        payload = transform_payload({"state": remote})
        await channel.send_response(None, "query", ok=True, payload=payload)

    monkeypatch.setattr(handlers, "proxy_unary_request", forward)
    handlers.register_extension_package_handlers(channel, lambda: object())
    params = {"package_id": search, "locale": locale} if search else {"locale": locale}
    await channel.methods[ReqMethod.EXTENSIONS_V2_QUERY.value](None, "query", params, None, None)
    result = channel.responses[0]["payload"]["state"]

    assert result["active"] == result["package_ids"] == []
    assert result["published"] == {}
    if search == "builtin.only":
        assert result["installed"] == result["packages"] == []
    else:
        assert result["installed"] == [str(root)]
        assert result["installed_packages"][0]["install_path"] == str(root)
        row, = result["packages"]
        assert row["package_id"] == package_id and row["status"] == "failed"
        assert row["active_version"] is None
        message = "已被内置" if locale == "zh" else "built-in system plugin"
        assert message in row["reason"]["message"]
    assert state.get(package_id).status == "active"


def test_query_preserves_unknown_state_fields() -> None:
    manager, remote_state = _query_fixture()
    remote_state["generation"] = 7
    remote_state["bundles"] = [{"bundle_id": "demo.bundle"}]

    merged = handlers._merge_query_states(manager.state, remote_state)

    assert merged["generation"] == 7
    assert merged["bundles"] == [{"bundle_id": "demo.bundle"}]


def test_query_reports_real_status_for_installed_but_inactive_packages() -> None:
    from agent_gateway.extensions_v2.management.install_state import ExtensionInstallRecord

    manager, _ = _query_fixture()
    state = {
        **manager.state,
        "installed_packages": [
            *manager.state["installed_packages"],
            {
                "package_id": "workswarm.theme.failed", "version": "1.0.0",
                "domain": "gateway", "install_path": "/shared/gw/failed",
            },
            {
                "package_id": "workswarm.theme.standby", "version": "1.0.0",
                "domain": "gateway", "install_path": "/shared/gw/standby",
            },
        ],
    }
    records = {
        "manual.freeze": ExtensionInstallRecord(
            package_id="manual.freeze", version="1.0.0", origin="hub",
            active=False, enabled=False, domain="gateway", status="disabled",
        ),
        "workswarm.theme.failed": ExtensionInstallRecord(
            package_id="workswarm.theme.failed", version="1.0.0", origin="hub",
            domain="gateway", status="failed", error="load failed",
        ),
        "workswarm.theme.standby": ExtensionInstallRecord(
            package_id="workswarm.theme.standby", version="1.0.0", origin="hub",
            active=False, enabled=True, domain="gateway", status="active",
        ),
    }

    rows = {
        row["package_id"]: row
        for row in handlers._gateway_query_packages(state, records)
    }

    assert rows["manual.freeze"]["status"] == "disabled"
    assert rows["manual.freeze"]["reason"] is None
    assert rows["workswarm.theme.failed"]["status"] == "failed"
    assert rows["workswarm.theme.failed"]["reason"] == {"message": "load failed"}
    assert rows["workswarm.theme.standby"]["status"] == "standby"


def test_query_strips_legacy_cross_domain_rows_from_agentserver_state() -> None:
    manager, remote_state = _query_fixture()
    remote_state["active"].append({"package_id": "workswarm.theme", "domain": "gateway"})
    remote_state["package_ids"].append("workswarm.theme")

    merged = handlers._merge_query_states(manager.state, remote_state)

    active_ids = [row["package_id"] for row in merged["active"]]
    assert active_ids.count("workswarm.theme") == 1
    assert "workswarm.theme" in merged["package_ids"]


def _install_handlers(monkeypatch, states, *, ok: bool = True):
    """Register handlers with a fake proxy that answers and syncs immediately."""

    calls: list[tuple[str, str]] = []

    async def fake_record(action: str, package_id: str) -> None:
        calls.append((action, package_id))

    async def fake_sync() -> None:
        return None

    async def fake_proxy(**kwargs):
        on_done = kwargs.get("on_done")
        if on_done is not None:
            await on_done(ok, {})
        return True

    monkeypatch.setattr(handlers, "_record_recovery_change", fake_record)
    monkeypatch.setattr(handlers, "_sync_gateway_members", fake_sync)
    monkeypatch.setattr(handlers, "proxy_unary_request", fake_proxy)
    monkeypatch.setattr(handlers, "_gateway_package_state", lambda package_id: next(states))
    channel = _FakeChannel()
    handlers.register_extension_package_handlers(channel, lambda: object())
    return channel, calls


@pytest.mark.asyncio
async def test_gateway_disable_records_after_the_package_stops_running(monkeypatch) -> None:
    from e2a.message import ReqMethod

    states = iter([
        ("1.0.0", "1.0.0", frozenset({"1.0.0"})),
        (None, None, frozenset({"1.0.0"})),
    ])
    channel, calls = _install_handlers(monkeypatch, states)

    await channel.methods[ReqMethod.EXTENSIONS_V2_SET_ENABLED.value](
        None, "req-1", {"package_id": "workswarm.theme", "enable": False}, None, None,
    )

    assert calls == [("disable", "workswarm.theme")]


@pytest.mark.asyncio
async def test_gateway_uninstall_records_a_copy_that_was_already_disabled(monkeypatch) -> None:
    from e2a.message import ReqMethod

    states = iter([(None, None, frozenset({"1.0.4"})), (None, None, frozenset())])
    channel, calls = _install_handlers(monkeypatch, states)

    await channel.methods[ReqMethod.EXTENSIONS_V2_UNINSTALL.value](
        None, "req-2", {"package_id": "webui.login-demo"}, None, None,
    )

    assert calls == [("uninstall", "webui.login-demo")]


@pytest.mark.asyncio
async def test_gateway_uninstall_records_a_removed_version_when_another_stays(monkeypatch) -> None:
    from e2a.message import ReqMethod

    states = iter([
        (None, None, frozenset({"1.0.0", "2.0.0"})),
        (None, None, frozenset({"2.0.0"})),
    ])
    channel, calls = _install_handlers(monkeypatch, states)

    await channel.methods[ReqMethod.EXTENSIONS_V2_UNINSTALL.value](
        None, "req-6", {"package_id": "demo.gw"}, None, None,
    )

    assert calls == [("uninstall", "demo.gw")]


@pytest.mark.asyncio
async def test_gateway_uninstall_records_a_copy_loaded_from_a_member_root(monkeypatch) -> None:
    from e2a.message import ReqMethod

    states = iter([
        ("1.0.0", None, frozenset({"1.0.0"})),
        (None, None, frozenset()),
    ])
    channel, calls = _install_handlers(monkeypatch, states)

    await channel.methods[ReqMethod.EXTENSIONS_V2_UNINSTALL.value](
        None, "req-7", {"package_id": "demo.gw"}, None, None,
    )

    assert calls == [("uninstall", "demo.gw")]


@pytest.mark.asyncio
async def test_gateway_uninstall_of_a_loaded_standard_copy_is_left_to_the_manager(monkeypatch) -> None:
    from e2a.message import ReqMethod

    states = iter([
        ("1.0.0", "1.0.0", frozenset({"1.0.0"})),
        (None, None, frozenset()),
    ])
    channel, calls = _install_handlers(monkeypatch, states)

    await channel.methods[ReqMethod.EXTENSIONS_V2_UNINSTALL.value](
        None, "req-8", {"package_id": "demo.gw"}, None, None,
    )

    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "params", "before", "after"),
    [
        (
            "EXTENSIONS_V2_SET_ENABLED",
            {"package_id": "demo.gw", "enable": False},
            ("1.0.0", "1.0.0", frozenset({"1.0.0", "2.0.0"})),
            ("2.0.0", "2.0.0", frozenset({"1.0.0", "2.0.0"})),
        ),
        (
            "EXTENSIONS_V2_SET_ENABLED",
            {"package_id": "demo.gw", "enable": False},
            (None, None, frozenset()),
            (None, None, frozenset()),
        ),
    ],
    ids=["version-switch", "already-disabled"],
)
async def test_gateway_sync_without_a_user_transition_adds_no_record(
    monkeypatch, method_name: str, params: dict, before: tuple, after: tuple,
) -> None:
    from e2a.message import ReqMethod

    states = iter([before, after])
    channel, calls = _install_handlers(monkeypatch, states)

    await channel.methods[getattr(ReqMethod, method_name).value](
        None, "req-3", dict(params), None, None,
    )

    assert calls == []


@pytest.mark.asyncio
async def test_gateway_disable_record_waits_for_a_successful_response(monkeypatch) -> None:
    from e2a.message import ReqMethod

    states = iter([
        ("1.0.0", "1.0.0", frozenset({"1.0.0"})),
        (None, None, frozenset({"1.0.0"})),
    ])
    channel, calls = _install_handlers(monkeypatch, states, ok=False)

    await channel.methods[ReqMethod.EXTENSIONS_V2_SET_ENABLED.value](
        None, "req-4", {"package_id": "workswarm.theme", "enable": False}, None, None,
    )

    assert calls == []


@pytest.mark.asyncio
async def test_gateway_enable_keeps_the_existing_sync_only_path(monkeypatch) -> None:
    from e2a.message import ReqMethod

    channel, calls = _install_handlers(monkeypatch, iter(()))

    await channel.methods[ReqMethod.EXTENSIONS_V2_SET_ENABLED.value](
        None, "req-5", {"package_id": "workswarm.theme", "enable": True}, None, None,
    )

    assert calls == []


@pytest.mark.asyncio
async def test_recovery_record_lands_in_the_shared_ledger(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from agent_gateway.common.system_plugin_recovery import SystemPluginRecovery
    from agent_gateway.extensions_v2 import assembly

    runtime = SimpleNamespace(
        config=SimpleNamespace(
            enabled=True,
            install_dir=tmp_path / "extension_pkgs",
            recovery_data_dir=tmp_path / "extension",
        ),
    )
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)

    await handlers._record_recovery_change("disable", "demo.gw")

    records = SystemPluginRecovery(
        tmp_path / "extension_pkgs", tmp_path / "extension",
    ).records()
    assert records[0]["action"] == "disable"
    assert records[0]["package_ids"] == ["demo.gw"]
