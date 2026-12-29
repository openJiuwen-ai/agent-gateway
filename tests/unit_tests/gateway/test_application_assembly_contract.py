# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Boundaries and lifecycle contracts for the single-process composition root."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, call

import pytest


@pytest.mark.parametrize(
    "mode,shared,managed,owns_config",
    [
        ("websocket", True, False, True),
        ("websocket", False, False, False),
        ("runtime", False, False, True),
        ("adx_router", False, True, False),
    ],
)
def test_deployment_business_policies(mode, shared, managed, owns_config):
    from agent_gateway.application.client_policies import (
        select_harmonyos_local_execution,
        select_web_handler_policies,
    )
    from agent_gateway.startup.deployment_profile import DeploymentProfile

    profile = DeploymentProfile(
        edition="personal",
        runtime_profile="",
        client_mode="",
        agent_client_type="websocket",
        managed_routing=managed,
        shared_directory_layout=shared,
        requires_initial_connection=True,
        agent_client_mode=mode,
    )
    policies = select_web_handler_policies(profile)
    assert policies.gateway_owns_config is owns_config
    assert policies.native_file_picker is shared
    assert policies.personal_cron_browser is shared
    assert policies.inherit_cron_project is shared
    assert policies.install_external_cli is shared
    assert policies.restore_local_a4p_route is shared
    assert select_harmonyos_local_execution(profile) is shared


@pytest.mark.parametrize('module', [
    'services', 'web', 'tui_acp', 'single', 'config_saved_effects',
    'channel_mount', 'web_proxy_mount',
])
def test_application_import_does_not_initialize_entrypoint(tmp_path: Path, module: str) -> None:
    env = os.environ.copy()
    for key, suffix in [('JIUWENSWARM_HOME', 'home'), ('JIUWENSWARM_DATA_DIR', 'data'), ('AGENTOS_GATEWAY_LOG_DIR', 'logs')]:
        env[key] = str(tmp_path / suffix)
    result = subprocess.run(
        [sys.executable, '-c', f'''
import importlib, os, sys
from pathlib import Path
importlib.import_module('agent_gateway.application.{module}')
assert 'agent_gateway.app_gateway' not in sys.modules
assert 'agent_gateway.startup.bootstrap' not in sys.modules
assert 'agent_gateway.channel_manager.protocol.acp.acp_connect' not in sys.modules
for key in ('JIUWENSWARM_HOME', 'JIUWENSWARM_DATA_DIR', 'AGENTOS_GATEWAY_LOG_DIR'):
    assert not Path(os.environ[key]).exists(), key
'''], env=env, capture_output=True, text=True, timeout=25,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("profile", ["personal", "agentos"])
def test_non_enterprise_assembly_without_runtime_foundation(tmp_path: Path, profile: str) -> None:
    env = os.environ.copy()
    env["JIUWENSWARM_EDITION"] = "personal"
    env["JIUWENSWARM_RUNTIME_PROFILE"] = profile
    env["GATEWAY_AGENT_CLIENT_MODE"] = ""
    config_dir = tmp_path / "config"
    env["AGENT_GATEWAY_CONFIG_DIR"] = str(config_dir)
    if profile == "agentos":
        config_dir.mkdir()
        (config_dir / "config-gateway.yaml").write_text(
            "gateway:\n  agent_client:\n    type: agentos_router\n",
            encoding="utf-8",
        )
    for key, suffix in [
        ("JIUWENSWARM_HOME", "home"),
        ("JIUWENSWARM_DATA_DIR", "data"),
        ("AGENTOS_GATEWAY_LOG_DIR", "logs"),
    ]:
        env[key] = str(tmp_path / suffix)

    result = subprocess.run(
        [sys.executable, "-c", """
import asyncio
import importlib.abc
import os
import sys
from types import SimpleNamespace

class WithoutFoundation(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "openjiuwen_runtime" or fullname.startswith("openjiuwen_runtime."):
            raise ModuleNotFoundError("Runtime Foundation is not installed", name=fullname)

sys.meta_path.insert(0, WithoutFoundation())

from agent_gateway import app_gateway
from agent_gateway.application.preparation import preload_web_modules
from agent_gateway.southbound.orchestration.assembly import assemble_client
from agent_gateway.southbound.orchestration.static.client import StaticAgentClient
from agent_gateway.extensions.runtime_management_extension.extension import register_extensions
from agent_gateway.enterprise.team.abandoned_hold import (
    release_abandoned_holds, run_abandoned_hold_release_loop,
)

from agent_gateway.common.config import get_config
from agent_gateway.config.channel.access import get_channel_config_repository
from agent_gateway.config.logging.access import get_logging_config_repository
from agent_gateway.config.memory.access import get_memory_config_repository
from agent_gateway.config.permissions.access import get_permissions_config_repository
from agent_gateway.storage_assembly import (
    setup_gateway_storage_repositories, teardown_gateway_storage_repositories,
)

async def verify_storage():
    cfg = get_config()
    if os.environ["JIUWENSWARM_RUNTIME_PROFILE"] == "agentos":
        assert cfg["gateway"]["agent_client"]["type"] == "agentos_router"
    ctx = await setup_gateway_storage_repositories(cfg)
    assert ctx is not None
    try:
        assert get_channel_config_repository() is not None
        assert get_logging_config_repository() is not None
        assert get_memory_config_repository() is not None
        assert get_permissions_config_repository() is not None
    finally:
        await teardown_gateway_storage_repositories(ctx)

preload_web_modules()
asyncio.run(verify_storage())
from agent_gateway.startup.deployment_profile import resolve_deployment_profile
profile = resolve_deployment_profile()
if os.environ["JIUWENSWARM_RUNTIME_PROFILE"] == "agentos":
    from agent_gateway.extensions.adx.router_client import AdxRouterClient
    client = object.__new__(AdxRouterClient)
    extension = SimpleNamespace(get_client=lambda: client)
    assert assemble_client(extension, profile=profile, uri="ws://unused") is client
else:
    client = assemble_client(None, profile=profile, uri="ws://localhost:19002")
    assert isinstance(client, StaticAgentClient)
    assert client.shared_directory_layout is True

assert asyncio.run(register_extensions(None)) == []
release_abandoned_holds()
asyncio.run(run_abandoned_hold_release_loop())
assert not any(name.startswith("openjiuwen_runtime") for name in sys.modules)
assert "agent_gateway.common.security.link_mtls" not in sys.modules
assert "agent_gateway.southbound.data.http_sse" not in sys.modules
"""],
        env=env, capture_output=True, text=True, timeout=25,
    )
    assert result.returncode == 0, result.stderr


async def test_legacy_run_delegates_explicit_inputs_without_creating_services(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway import app_gateway
    from agent_gateway.application import single
    from agent_gateway.startup.startup_context import StartupContext

    run = AsyncMock()
    monkeypatch.setattr(single, 'run_single', run)
    shutdown = asyncio.Event()
    await app_gateway._run('ws://example/ws', '127.0.0.1', 0, '/ws', shutdown, True)
    run.assert_awaited_once()
    ctx = run.await_args.args[0]
    assert isinstance(ctx, StartupContext)
    assert ctx.agent_server_url == 'ws://example/ws'
    assert ctx.web_host == '127.0.0.1'
    assert ctx.web_port == 0
    assert ctx.web_path == '/ws'
    assert ctx.web_ws_deflate is True
    assert ctx.shutdown_event is shutdown
    assert ctx.config_saved_factory is app_gateway._build_config_saved_callback
    assert ctx.restart_gateway is app_gateway._exec_gateway_restart
    assert ctx.process_start_t0 == app_gateway._PROCESS_START_T0
    assert ctx.startup_import_phases is app_gateway._STARTUP_IMPORT_PHASES


async def test_single_web_start_retains_original_stage_order() -> None:
    from agent_gateway.application.single import start_web_core

    events = []
    running = asyncio.Event()
    stopped = asyncio.Event()

    async def serve():
        events.append('web.start')
        running.set()
        await stopped.wait()

    async def ready():
        await running.wait()
        events.append('web.ready')

    async def dispatch():
        events.append('dispatch')

    async def update():
        events.append('updater')

    channel = SimpleNamespace(start=serve, wait_ready=ready, config=SimpleNamespace(host='127.0.0.1', port=0, path='/ws'))
    services = SimpleNamespace(
        channel_manager=SimpleNamespace(start_dispatch=dispatch),
        config_updater=SimpleNamespace(start=update),
    )
    task = await start_web_core(channel, services, events.append)
    try:
        assert events == ['web.start', 'web.ready', 'web_channel_listening', 'dispatch', 'message_dispatch_started', 'updater', 'web_core_ready']
    finally:
        stopped.set()
        await task


async def test_single_web_start_propagates_bind_failure_without_starting_services() -> None:
    from agent_gateway.application.single import start_web_core

    async def fail():
        raise OSError('bind failed')

    manager = SimpleNamespace(start_dispatch=AsyncMock())
    services = SimpleNamespace(channel_manager=manager, config_updater=None)
    channel = SimpleNamespace(start=fail, wait_ready=asyncio.Event().wait, stop=AsyncMock())
    with pytest.raises(OSError, match='bind failed'):
        await start_web_core(channel, services, Mock())
    manager.start_dispatch.assert_not_awaited()
    channel.stop.assert_awaited_once()


def test_web_ready_timeout_is_configurable_and_keeps_cold_start_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.application.connection import (
        _resolve_web_ready_timeout_seconds,
    )

    monkeypatch.delenv('GATEWAY_WEB_READY_TIMEOUT_SECONDS', raising=False)
    assert _resolve_web_ready_timeout_seconds() == 40.0
    monkeypatch.setenv('GATEWAY_WEB_READY_TIMEOUT_SECONDS', ' 7.5 ')
    assert _resolve_web_ready_timeout_seconds() == 7.5
    monkeypatch.setenv('GATEWAY_WEB_READY_TIMEOUT_SECONDS', 'bad')
    assert _resolve_web_ready_timeout_seconds() == 40.0
    monkeypatch.setenv('GATEWAY_WEB_READY_TIMEOUT_SECONDS', '-1')
    assert _resolve_web_ready_timeout_seconds() == 40.0
    monkeypatch.setenv('GATEWAY_WEB_READY_TIMEOUT_SECONDS', '0')
    assert _resolve_web_ready_timeout_seconds() == 0.0


async def test_web_ready_timeout_zero_only_accepts_already_ready_listener() -> None:
    from agent_gateway.application.connection import _wait_for_web_channel_listening

    ready = asyncio.Event()
    channel = SimpleNamespace(wait_ready=ready.wait)
    worker = asyncio.create_task(asyncio.sleep(3600))
    try:
        with pytest.raises(TimeoutError, match='within 0s'):
            await _wait_for_web_channel_listening(channel, worker, timeout=0)
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


def test_entrypoint_keeps_acp_bridge_and_prewarm_policy_lazy(tmp_path: Path) -> None:
    env = os.environ.copy()
    for key, suffix in [('JIUWENSWARM_HOME', 'home'), ('JIUWENSWARM_DATA_DIR', 'data'), ('AGENTOS_GATEWAY_LOG_DIR', 'logs')]:
        env[key] = str(tmp_path / suffix)
    result = subprocess.run(
        [sys.executable, '-c', '''
import importlib, sys
app = importlib.import_module("agent_gateway.app_gateway")
single = importlib.import_module("agent_gateway.application.single")
assert "agent_gateway.channel_manager.protocol.acp.acp_connect" not in sys.modules
assert app._agent_prewarm_enabled is single._agent_prewarm_enabled
assert app._AGENT_PREWARM_EXCLUDED_CHANNELS is single._AGENT_PREWARM_EXCLUDED_CHANNELS
'''], env=env, capture_output=True, text=True, timeout=25,
    )
    assert result.returncode == 0, result.stderr


def _prewarm_tasks():
    return {task.get_name(): task for task in asyncio.all_tasks() if task.get_name().startswith("agent-prewarm-")}


def _schedule_prewarm(factory, name, *, delay_seconds=1.0):
    schedule = factory.call_args.kwargs["schedule_agent_prewarm_sync"]
    schedule(name, delay_seconds=delay_seconds)


class TestAgentPrewarmSync:
    """Exercise the host's prewarm triggers, requests and task lifetime together."""

    @pytest.fixture
    def host(self, monkeypatch):
        from agent_gateway.application import single
        from agent_gateway.application.channel_runtime import ChannelSpec, constant_factory
        from agent_gateway.routing.keys import ChannelKey
        from agent_gateway.startup.startup_context import StartupContext

        monkeypatch.setenv("JIUWENSWARM_AGENT_PREWARM", "1")
        monkeypatch.setattr("agent_gateway.common.config.get_config", lambda: {})
        monkeypatch.setattr("agent_gateway.cron.proactive_cron_sync.sync_proactive_tick_job", AsyncMock())
        # Revocation is not assembled here: Mock would otherwise stand in for it.
        services = Mock(config_updater=None, stop=AsyncMock(), revocation=None)
        services.channel_manager.enabled_channels = ["web"]
        services.client.send_request = AsyncMock(return_value=SimpleNamespace(ok=True))
        monkeypatch.setattr(single, "assemble_services", AsyncMock(return_value=services))
        web = Mock(start=asyncio.Event().wait, wait_ready=AsyncMock(), stop=AsyncMock())
        web.mount_spec = ChannelSpec(
            key=ChannelKey("web", "default"), config={}, factory=constant_factory(web), on_message=AsyncMock(),
        )
        monkeypatch.setattr(single, "assemble_web", Mock(return_value=(web, asyncio.Event())))
        services.channel_manager.start_dispatch = AsyncMock()
        runtime = Mock(start=AsyncMock(), wait_until_closed=asyncio.Event().wait)
        tui = Mock(protocol_runtime=runtime, specs=(), stop=AsyncMock())
        monkeypatch.setattr(single, "assemble_tui_acp", AsyncMock(return_value=tui))
        stop_a2a = AsyncMock()
        monkeypatch.setattr(single.OptionalChannels, "start_a2a", Mock())
        monkeypatch.setattr(single.OptionalChannels, "stop_a2a", stop_a2a)
        monkeypatch.setattr(single.OptionalChannels, "schedule_initial_configuration", Mock(return_value=None))
        channels = Mock(wraps=single.OptionalChannels)
        monkeypatch.setattr(single, "OptionalChannels", channels)
        monkeypatch.setattr(single, "shutdown_gateway_telemetry", AsyncMock())
        ctx = StartupContext(
            agent_server_url="ws://example/ws", web_host="127.0.0.1", web_port=0, web_path="/ws",
            shutdown_event=asyncio.Event(), config_saved_factory=Mock(), restart_gateway=Mock(),
            process_start_t0=0.0, startup_import_phases=[], preprocessor=Mock(), connect_with_retry=AsyncMock(),
        )
        ctx.shutdown_event.set()
        return SimpleNamespace(
            single=single, ctx=ctx, services=services, runtime=runtime, channels=channels,
            saved=ctx.config_saved_factory, stop_a2a=stop_a2a,
        )

    async def test_save_and_channel_changes_share_one_debounce_and_read_live_channels(self, host):
        async def ready():
            _schedule_prewarm(host.saved, "agent-prewarm-save", delay_seconds=30)
            previous = _prewarm_tasks()["agent-prewarm-save"]
            await asyncio.sleep(0)
            _schedule_prewarm(host.channels, "agent-prewarm-change", delay_seconds=0)
            host.services.channel_manager.enabled_channels = ["web", "ACP", "tui", "web", "a2a"]
            await asyncio.wait_for(_prewarm_tasks()["agent-prewarm-change"], timeout=2)
            assert previous.done()

        host.runtime.start.side_effect = ready
        await host.single.run_single(host.ctx)
        send = host.services.client.send_request
        send.assert_awaited_once()
        request = send.await_args.args[0]
        assert request.method == "agent.prewarm.sync" and request.channel == ""
        assert request.request_id.startswith("agent-prewarm-sync-")
        assert request.params == {"enabled_channels": ["tui", "web"]}
        assert not _prewarm_tasks()

    async def test_disabled_prewarm_creates_no_tasks(self, host, monkeypatch):
        monkeypatch.delenv("JIUWENSWARM_AGENT_PREWARM")

        async def ready():
            _schedule_prewarm(host.saved, "agent-prewarm-save")
            _schedule_prewarm(host.channels, "agent-prewarm-change")
            assert not _prewarm_tasks()

        host.runtime.start.side_effect = ready
        await host.single.run_single(host.ctx)
        host.services.client.send_request.assert_not_awaited()

    async def test_repeated_start_keeps_one_periodic_task_until_stop(self, host):
        sync = host.single.AgentPrewarmSync(host.services.client, host.services.channel_manager)
        try:
            sync.start()
            first = _prewarm_tasks()["agent-prewarm-periodic-sync"]
            sync.start()
            await sync.stop()
            assert first.done()
            assert not _prewarm_tasks()

            sync.start()
            assert _prewarm_tasks()["agent-prewarm-periodic-sync"] is not first
        finally:
            await sync.stop()
        assert not _prewarm_tasks()

    async def test_late_reload_and_channel_callbacks_cannot_reopen_prewarm(self, host):
        from agent_gateway.application.config_saved_effects import ConfigSavedEffectCoordinator

        reloading, release = asyncio.Event(), asyncio.Event()
        save = None
        late = []

        async def send(request):
            assert request.method == "agent.reload_config"
            reloading.set()
            await release.wait()
            return SimpleNamespace(ok=True)

        async def ready():
            nonlocal save
            callback = ConfigSavedEffectCoordinator(
                client=host.services.client,
                schedule_prewarm=host.saved.call_args.kwargs["schedule_agent_prewarm_sync"],
                sync_proactive_tick=AsyncMock(), schedule_channel_snapshot=Mock(),
                schedule_restart=Mock(), spawn_background=Mock(),
            )
            save = asyncio.create_task(callback())
            await asyncio.wait_for(reloading.wait(), timeout=2)

        async def after_prewarm_stop():
            release.set()
            assert await save
            late.extend(_prewarm_tasks().values())
            _schedule_prewarm(host.channels, "agent-prewarm-late", delay_seconds=0)
            late.extend(_prewarm_tasks().values())

        host.services.client.send_request.side_effect = send
        host.runtime.start.side_effect = ready
        host.stop_a2a.side_effect = after_prewarm_stop
        try:
            await host.single.run_single(host.ctx)
            host.stop_a2a.assert_awaited_once()
            assert not late
            host.services.client.send_request.assert_awaited_once()
        finally:
            release.set()
            if save is not None:
                await asyncio.gather(save, return_exceptions=True)
            for task in late:
                task.cancel()
            await asyncio.gather(*late, return_exceptions=True)

    async def test_stop_rejects_debounce_during_drain_until_explicit_restart(self, host):
        sync = host.single.AgentPrewarmSync(host.services.client, host.services.channel_manager)
        sending, draining, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def send(request):
            sending.set()
            try:
                await asyncio.Event().wait()
            finally:
                draining.set()
                await release.wait()

        host.services.client.send_request.side_effect = send
        sync.schedule("agent-prewarm-inflight", delay_seconds=0)
        await asyncio.wait_for(sending.wait(), timeout=2)
        _prewarm_tasks()["agent-prewarm-inflight"].add_done_callback(lambda _: sync.start())
        stopping = asyncio.create_task(sync.stop())
        try:
            await asyncio.wait_for(draining.wait(), timeout=2)
            sync.start()
            sync.schedule("agent-prewarm-late", delay_seconds=30)
            assert set(_prewarm_tasks()) == {"agent-prewarm-inflight"}
            stopping.cancel()
            with pytest.raises(asyncio.CancelledError):
                await stopping
            assert "agent-prewarm-inflight" in _prewarm_tasks()
            release.set()
            await sync.stop()
            assert not _prewarm_tasks()
            host.services.client.send_request.side_effect = None
            sync.start()
            sync.schedule("agent-prewarm-restarted", delay_seconds=0)
            await asyncio.wait_for(_prewarm_tasks()["agent-prewarm-restarted"], timeout=2)
            assert host.services.client.send_request.await_count == 2
        finally:
            release.set()
            await asyncio.gather(stopping, return_exceptions=True)
            await sync.stop()

    async def test_periodic_stops_when_client_returns_normally_on_cancel(self, host, monkeypatch):
        sync = host.single.AgentPrewarmSync(host.services.client, host.services.channel_manager)
        sleep = asyncio.sleep
        sending = asyncio.Event()

        async def tick(delay):
            if delay == 60 and not sending.is_set():
                return
            await sleep(delay)

        async def send(request):
            sending.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return SimpleNamespace(ok=True)

        monkeypatch.setattr(asyncio, "sleep", tick)
        host.services.client.send_request.side_effect = send
        sync.start()
        await asyncio.wait_for(sending.wait(), timeout=2)
        await asyncio.wait_for(sync.stop(), timeout=1)
        host.services.client.send_request.assert_awaited_once()
        assert not _prewarm_tasks()

    async def test_stop_drains_replaced_debounce_during_cancellation(self, host):
        sync = host.single.AgentPrewarmSync(host.services.client, host.services.channel_manager)
        sending = asyncio.Event()
        new_finished = asyncio.Event()

        async def delayed_cancel_send(_request):
            sending.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await new_finished.wait()
            return SimpleNamespace(ok=True)

        host.services.client.send_request.side_effect = delayed_cancel_send
        sync.schedule("agent-prewarm-old", delay_seconds=0)
        await asyncio.wait_for(sending.wait(), timeout=2)
        old = _prewarm_tasks()["agent-prewarm-old"]

        sync.schedule("agent-prewarm-new", delay_seconds=30)
        new = _prewarm_tasks()["agent-prewarm-new"]
        new.add_done_callback(lambda _task: new_finished.set())
        try:
            await sync.stop()
            assert old.done()
            assert not _prewarm_tasks()
        finally:
            new_finished.set()
            await asyncio.gather(old, new, return_exceptions=True)

    async def test_periodic_sync_survives_failure_and_rechecks_opt_in(self, host, monkeypatch):
        sleep = asyncio.sleep
        ticks = asyncio.Queue()
        waiting = asyncio.Event()

        async def step(delay):
            if asyncio.current_task().get_name() == "agent-prewarm-periodic-sync":
                assert delay == 60
                waiting.set()
                await ticks.get()
            else:
                await sleep(delay)

        monkeypatch.setattr(asyncio, "sleep", step)
        send = host.services.client.send_request
        send.side_effect = [OSError("offline"), SimpleNamespace(ok=False), SimpleNamespace(ok=True)]

        async def ready():
            await asyncio.wait_for(waiting.wait(), timeout=2)
            for enabled, count in [("1", 1), ("off", 1), ("1", 2), ("1", 3)]:
                monkeypatch.setenv("JIUWENSWARM_AGENT_PREWARM", enabled)
                waiting.clear()
                ticks.put_nowait(None)
                await asyncio.wait_for(waiting.wait(), timeout=2)
                assert send.await_count == count

        host.runtime.start.side_effect = ready
        await host.single.run_single(host.ctx)
        assert not _prewarm_tasks()

    async def test_tui_assembly_failure_drains_inflight_save_before_periodic_start(self, host):
        sending = asyncio.Event()
        events = []

        async def send(request):
            sending.set()
            try:
                await asyncio.Event().wait()
            finally:
                events.append("send.done")

        async def fail_assembly(**kwargs):
            _schedule_prewarm(host.saved, "agent-prewarm-save", delay_seconds=0)
            await asyncio.wait_for(sending.wait(), timeout=2)
            assert set(_prewarm_tasks()) == {"agent-prewarm-save"}
            raise OSError("TUI assembly failed")

        host.services.client.send_request.side_effect = send
        host.services.stop.side_effect = lambda: events.append("services.stop")
        host.single.assemble_tui_acp.side_effect = fail_assembly
        with pytest.raises(OSError, match="TUI assembly failed"):
            await host.single.run_single(host.ctx)
        assert events == ["send.done", "services.stop"]
        assert not _prewarm_tasks()

    async def test_startup_failure_drains_both_tasks_before_a2a_stop(self, host):
        async def fail_start():
            _schedule_prewarm(host.saved, "agent-prewarm-save", delay_seconds=30)
            await asyncio.sleep(0)
            assert set(_prewarm_tasks()) == {"agent-prewarm-save", "agent-prewarm-periodic-sync"}
            raise OSError("listener failed")

        def check_stopped():
            assert not _prewarm_tasks()

        host.runtime.start.side_effect = fail_start
        host.stop_a2a.side_effect = check_stopped
        with pytest.raises(OSError, match="listener failed"):
            await host.single.run_single(host.ctx)
        host.stop_a2a.assert_awaited_once()
        host.services.client.send_request.assert_not_awaited()
        host.services.stop.assert_awaited_once()


def test_entrypoint_installs_filelock_task_affinity_patch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway import app_gateway

    installed: list[bool] = []
    monkeypatch.setattr(
        app_gateway,
        'install_fs_rwlock_task_affinity_patch',
        lambda: installed.append(True) or True,
    )
    monkeypatch.setattr(app_gateway.sys, 'argv', ['agent-gateway', '--help'])

    with pytest.raises(SystemExit) as exc_info:
        app_gateway.main()

    assert exc_info.value.code == 0
    assert installed == [True]


async def _protocol_mount_testbed(monkeypatch: pytest.MonkeyPatch, events: list):
    from agent_gateway.application import tui_acp
    from agent_gateway.application.inbound import MessagePreprocessor
    from agent_gateway.application.optional_channels import OptionalChannels
    from agent_gateway.channel_manager.channel_manager import ChannelManager
    from agent_gateway.routing.keys import ChannelKey

    manager = ChannelManager(SimpleNamespace())
    original_register = manager.register_channel_with_inbound

    def record_register(channel, callback, *, key=None):
        events.append(f'{key.channel_id}.register' if key else 'register')
        original_register(channel, callback, key=key)

    def record_external(key, channel):
        events.append('acp.register')
        manager.__class__.register_external_channel(manager, key, channel)

    monkeypatch.setattr(manager, 'register_channel_with_inbound', record_register)
    monkeypatch.setattr(manager, 'register_external_channel', record_external)
    monkeypatch.setattr(manager, 'set_config_callback', Mock())

    def subscribe(value):
        assert value is manager and manager.get_by_key(ChannelKey('tui', 'default')) is not None
        events.append('client.subscribe')

    client = SimpleNamespace(set_channel_manager=subscribe)
    from agent_gateway.channel_manager.tui import tui_connect
    monkeypatch.setattr(
        tui_connect, 'build_cli_route_binding',
        lambda params: tui_acp.GatewayRouteBinding(
            path='/tui', channel_id='tui', ws_channel=params.ws_channel,
            install=lambda rt: events.append('route.install'),
        ),
    )
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    from agent_gateway.startup.startup_context import StartupContext
    profile = DeploymentProfile("personal", "", "", "websocket", requires_initial_connection=True)
    ctx = StartupContext(
        agent_server_url="ws://example/ws", web_host="127.0.0.1", web_port=0, web_path="/ws",
        shutdown_event=asyncio.Event(), config_saved_factory=Mock(), restart_gateway=Mock(),
        process_start_t0=0.0, startup_import_phases=[], preprocessor=MessagePreprocessor(),
        connect_with_retry=AsyncMock(), log_stage=events.append,
    )
    services = SimpleNamespace(
        client=client, message_handler=object(), channel_manager=manager,
        third_agent=object(), cron_controller=object(), heartbeat_controller=object(),
    )
    owner = OptionalChannels(
        channel_manager=manager, message_handler=SimpleNamespace(),
        im_inbound=None, im_outbound=None, agent_server_ext=SimpleNamespace(),
        web_channel=SimpleNamespace(), initial_channels_conf={},
        homepage_request_dispatched=asyncio.Event(), schedule_agent_prewarm_sync=Mock(),
        log_stage=Mock(), deployment_profile=profile,
    )
    assembly = await tui_acp.assemble_tui_acp(
        profile=profile, services=services, ctx=ctx, on_config_saved=AsyncMock(),
    )
    return owner, manager, assembly, services


async def _mount_stub_web_core(monkeypatch: pytest.MonkeyPatch, plan, events: list) -> None:
    from agent_gateway.application import single
    from agent_gateway.application.channel_runtime import ChannelSpec, constant_factory
    from agent_gateway.routing.keys import ChannelKey

    web = SimpleNamespace(channel_id='web', stop=AsyncMock(), on_message=Mock())
    web.mount_spec = ChannelSpec(
        key=ChannelKey('web', 'default'), config={}, factory=constant_factory(web),
        on_message=AsyncMock(),
    )

    async def fake_web_core(w, services, log):
        events.append('web.ready')
        return asyncio.create_task(asyncio.Event().wait())

    monkeypatch.setattr(single, 'start_web_core', fake_web_core)
    await plan.mount_web_core(web)


async def test_tui_assembly_registers_channels_before_client_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.application.channel_mount import ChannelMountPlan
    from agent_gateway.routing.keys import ChannelKey

    events: list = []
    owner, manager, assembly, services = await _protocol_mount_testbed(monkeypatch, events)
    plan = ChannelMountPlan(owner=owner, services=services, log_stage=events.append)
    assert manager.get_by_key(ChannelKey('tui', 'default')) is None
    try:
        # 未走公开 Web 挂载入口时前置条件不满足；先由公开入口完成 Web 挂载。
        with pytest.raises(RuntimeError, match='web_registered'):
            await plan.mount_protocol_channels(assembly)
        await _mount_stub_web_core(monkeypatch, plan, events)
        await plan.mount_protocol_channels(assembly)
        ordered = [
            e for e in events
            if e in {'web.register', 'tui.register', 'client.subscribe', 'acp.register', 'route.install'}
        ]
        assert ordered == ['web.register', 'tui.register', 'client.subscribe', 'acp.register', 'route.install']
        assert manager.get_by_key(ChannelKey('tui', 'default')) is assembly.tui_channel
        assert manager.get_by_key(ChannelKey('acp', 'default')) is assembly.protocol_runtime
        assert assembly.protocol_runtime.message_handler_ref is not None
        assert assembly.protocol_runtime._listener is None
        assert assembly.protocol_runtime.config.routes['/tui'].ws_channel is assembly.tui_channel
    finally:
        await assembly.stop()
        await plan.stop_web()
    assert manager.get_by_key(ChannelKey('tui', 'default')) is None
    assert manager.get_by_key(ChannelKey('acp', 'default')) is None


async def test_partial_protocol_mount_failure_cleans_already_mounted_tui(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.application.channel_mount import ChannelMountPlan
    from agent_gateway.routing.keys import ChannelKey

    events: list = []
    owner, manager, assembly, services = await _protocol_mount_testbed(monkeypatch, events)
    plan = ChannelMountPlan(owner=owner, services=services, log_stage=events.append)
    await _mount_stub_web_core(monkeypatch, plan, events)
    real_mount = owner.mount_runtime

    async def fail_acp(spec):
        if spec.key.channel_id == 'acp':
            raise RuntimeError('acp mount failed')
        return await real_mount(spec)

    monkeypatch.setattr(owner, 'mount_runtime', fail_acp)
    with pytest.raises(RuntimeError, match='acp mount failed'):
        await plan.mount_protocol_channels(assembly)
    # 模拟宿主 finally：TuiAcpAssembly.stop 经统一 unmount 回收已挂载的 TUI。
    await assembly.stop()
    await plan.stop_web()
    tui_key = ChannelKey('tui', 'default')
    assert tui_key not in owner._runtimes
    assert manager.get_by_key(tui_key) is None
    assert ChannelKey('acp', 'default') not in owner._runtimes


def _web_mount_testbed():
    from agent_gateway.application.channel_mount import ChannelMountPlan
    from agent_gateway.application.channel_runtime import ChannelSpec, constant_factory
    from agent_gateway.application.optional_channels import OptionalChannels
    from agent_gateway.channel_manager.channel_manager import ChannelManager
    from agent_gateway.routing.keys import ChannelKey

    from agent_gateway.startup.deployment_profile import DeploymentProfile

    manager = ChannelManager(SimpleNamespace())
    profile = DeploymentProfile('personal', '', '', 'websocket')
    owner = OptionalChannels(
        channel_manager=manager, message_handler=SimpleNamespace(),
        im_inbound=None, im_outbound=None, agent_server_ext=SimpleNamespace(),
        web_channel=SimpleNamespace(), initial_channels_conf={},
        homepage_request_dispatched=asyncio.Event(), schedule_agent_prewarm_sync=Mock(),
        log_stage=Mock(), deployment_profile=profile,
    )
    web = SimpleNamespace(
        channel_id='web', on_message=Mock(), stop=AsyncMock(),
        start=AsyncMock(side_effect=OSError('bind failed')),
        wait_ready=AsyncMock(),
    )
    web.mount_spec = ChannelSpec(
        key=ChannelKey('web', 'default'), config={}, factory=constant_factory(web),
        on_message=AsyncMock(),
    )
    services = SimpleNamespace(channel_manager=manager, config_updater=None)
    plan = ChannelMountPlan(owner=owner, services=services, log_stage=Mock())
    return plan, owner, services, web


@pytest.mark.parametrize('stop_fails', [False, True])
async def test_web_start_failure_stops_channel_only_once_and_unregisters(stop_fails) -> None:
    plan, owner, services, web = _web_mount_testbed()
    if stop_fails:
        web.stop.side_effect = ValueError('stop failed')
    with pytest.raises(OSError, match='bind failed') as caught:
        await plan.mount_web_core(web)
    assert caught.value is web.start.side_effect
    await plan.stop_web()
    assert web.stop.await_count == 1
    assert web.mount_spec.key not in owner._runtimes
    assert services.channel_manager.get_by_key(web.mount_spec.key) is None


@pytest.mark.parametrize('stage', ['ready', 'updater', 'replaced'])
async def test_web_mount_cancellation_releases_only_its_own_registration(stage) -> None:
    plan, owner, services, web = _web_mount_testbed()
    key = web.mount_spec.key
    manager = services.channel_manager
    entered = asyncio.Event()
    workers = []

    async def block():
        workers.append(asyncio.current_task())
        entered.set()
        await asyncio.Event().wait()

    async def serve():
        workers.append(asyncio.current_task())
        await asyncio.Event().wait()

    web.start.side_effect = serve
    web.config = SimpleNamespace(host='127.0.0.1', port=0, path='/ws')
    manager.start_dispatch = AsyncMock()
    services.config_updater = SimpleNamespace(start=AsyncMock(side_effect=block))
    if stage == 'ready':
        web.wait_ready.side_effect = block
    replacement = object() if stage == 'replaced' else None
    mounting = asyncio.create_task(plan.mount_web_core(web))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert manager.get_by_key(key) is web
        if replacement is not None:
            manager.register_external_channel(key, replacement)
        mounting.cancel('stop startup')
        with pytest.raises(asyncio.CancelledError, match='stop startup'):
            await mounting
        await plan.stop_web()
        assert manager.get_by_key(key) is replacement
        assert key not in owner._runtimes
        assert len(workers) == 2 and all(task.done() for task in workers)
        web.stop.assert_awaited_once()
        assert manager.start_dispatch.await_count == (0 if stage == 'ready' else 1)
    finally:
        mounting.cancel()
        await asyncio.gather(mounting, return_exceptions=True)


async def test_web_start_error_survives_cancellation_while_joining_ready_waiter() -> None:
    plan, owner, services, web = _web_mount_testbed()
    waiting, joining, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = OSError('listener failed')
    drained = asyncio.Event()

    async def fail():
        await waiting.wait()
        raise original

    async def ready():
        waiting.set()
        try:
            await asyncio.Event().wait()
        finally:
            joining.set()
            await release.wait()
            drained.set()

    web.start.side_effect = fail
    web.wait_ready.side_effect = ready
    mounting = asyncio.create_task(plan.mount_web_core(web))
    try:
        await asyncio.wait_for(joining.wait(), 2)
        mounting.cancel('late cancellation')
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(OSError) as caught:
            await mounting
        assert caught.value is original and drained.is_set()
        web.stop.assert_awaited_once()
        assert services.channel_manager.get_by_key(web.mount_spec.key) is None
        assert web.mount_spec.key not in owner._runtimes
    finally:
        release.set()
        await asyncio.gather(mounting, return_exceptions=True)


async def test_preprocessor_keeps_refresh_normalize_work_mode_and_local_dispatch_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.application import inbound
    from agent_gateway.application.inbound import MessagePreprocessor
    from agent_gateway.channel_manager.web.req_method_routing import UNKNOWN_METHOD_LOCAL
    from agent_gateway.common.protocol_methods import ReqMethod

    events = []
    msg = SimpleNamespace(req_method=ReqMethod.SESSION_CREATE, id='r', channel_id='web')
    async def refresh(value):
        assert value is msg
        events.append('refresh')
    def normalize(value):
        assert value is msg
        events.append('normalize')
        return msg
    async def deliver(value):
        assert value is msg
        events.append('deliver')
    monkeypatch.setattr(inbound, '_refresh_expired_login_credential', refresh)
    monkeypatch.setattr(inbound, '_normalize_gateway_message', normalize)
    monkeypatch.setattr(inbound, '_inject_session_work_mode', lambda value: events.append('work_mode'))
    processor = MessagePreprocessor()
    manager = SimpleNamespace(deliver_to_message_handler=deliver)
    handler = processor.for_channel(
        manager, frozenset({'session.create'}), frozenset(), 'Web',
        local_methods=frozenset(),
    )
    assert await handler(msg) is False
    assert events == ['refresh', 'normalize', 'work_mode', 'deliver']
    events.clear()
    # 无转发表且显式声明「未知即本地」时，分类即停，不进入分类后管道。
    strict = processor.for_channel(
        manager, frozenset(), frozenset(), 'Web',
        local_methods=frozenset(), unknown_method=UNKNOWN_METHOD_LOCAL,
    )
    assert await strict(msg) is False
    assert events == []


async def test_preprocessor_uses_web_local_method_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.application import inbound
    from agent_gateway.application.inbound import MessagePreprocessor

    events = []
    msg = SimpleNamespace(req_method=SimpleNamespace(value='session.list'), id='r', channel_id='web')
    monkeypatch.setattr(inbound, '_refresh_expired_login_credential', AsyncMock(side_effect=AssertionError('must not refresh')))
    monkeypatch.setattr(inbound, '_normalize_gateway_message', Mock(side_effect=AssertionError('must not normalize')))
    monkeypatch.setattr(inbound, '_inject_session_work_mode', Mock(side_effect=AssertionError('must not inject work mode')))
    processor = MessagePreprocessor()
    manager = SimpleNamespace(deliver_to_message_handler=AsyncMock())
    handler = processor.for_channel(
        manager, frozenset({'session.create'}), frozenset(), 'Web',
        local_methods={'session.list'},
    )
    assert await handler(msg) is False
    assert events == []


def test_normalize_gateway_message_preserves_app_id() -> None:
    from agent_gateway.application.inbound import _normalize_gateway_message
    from agent_gateway.common.protocol_methods import ReqMethod
    from e2a.message import Message

    msg = Message(
        id='r', type='req', channel_id='web', session_id='s', params={},
        timestamp=1.0, ok=True, app_id='app', req_method=ReqMethod.CHAT_SEND,
    )
    assert _normalize_gateway_message(msg, apply_model_auth=False).app_id == 'app'


def test_runtime_config_loading_does_not_call_removed_message_handler_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.application.configuration import _load_gateway_runtime_config
    from agent_gateway.common import config

    monkeypatch.setattr(config, 'migrate_legacy_heartbeat_probe_config', lambda: False)
    monkeypatch.setattr(config, 'get_config', lambda: {'channels': {}, 'health_check': {'every': 60}})
    full_cfg, health_cfg, channels_cfg = _load_gateway_runtime_config(SimpleNamespace())
    assert full_cfg == {'channels': {}, 'health_check': {'every': 60}}
    assert health_cfg == {'every': 60}
    assert channels_cfg == {}


@pytest.mark.parametrize('enterprise', [False, True])
@pytest.mark.parametrize('extension_client, etcd, reconcile', [
    (False, False, None), (True, False, None), (False, True, None),
    (True, True, None), (True, True, False), (True, True, True),
])
async def test_service_assembly_preserves_selection_storage_order_and_single_instances(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    enterprise: bool, extension_client: bool, etcd: bool, reconcile: bool | None,
) -> None:
    # Lazy imports such as cron.factory keep their reference to is_enterprise.
    edition = "enterprise" if enterprise else "personal"
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)

    from agent_gateway.application import services
    from agent_gateway.application import cron_startup
    from agent_gateway.common import config, external_providers
    from agent_gateway import cron, health_check, heartbeat, cleanup
    from agent_gateway.cron import FileCronJobStore
    from agent_gateway.cron.storage.db_store import GatewayDbCronJobStore
    from agent_gateway.extensions import registry, manager
    from agent_gateway.extensions import redis
    from agent_gateway.storage_assembly import setup
    from agent_gateway.routing import third_agent, session_metadata_remote, mcp_remote
    from agent_gateway.southbound.orchestration.static import client as static_client
    from agent_gateway.message_handler import message_handler
    from agent_gateway.channel_manager import channel_manager
    from agent_gateway.channel_manager.persistent_output import resolve_output_file_async
    from agent_gateway.im_pipeline import inbound as im_inbound, outbound as im_outbound
    from agent_gateway.common import model_migration
    from agent_gateway.enterprise.team import abandoned_hold

    events = []
    snapshots = {'channels': {'telegram': {'enabled': False}}, 'health_check': {'every': 60}}
    if reconcile is not None:
        snapshots['gateway'] = {'cron': {'reconcile_owner_on_login': reconcile}}
    monkeypatch.setattr(config, 'get_config', lambda: snapshots)
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    from agent_gateway.startup.startup_context import StartupContext
    profile = DeploymentProfile(
        edition=edition,
        runtime_profile="",
        client_mode="",
        agent_client_type="websocket",
        managed_routing=False,
        shared_directory_layout=not enterprise,
        requires_initial_connection=True,
        agent_client_mode="websocket",
    )
    monkeypatch.setattr(services, 'configure_gateway_telemetry', lambda *args, **kwargs: events.append('telemetry'))
    storage = object()
    async def initialize_redis(value):
        events.append('redis')
    async def start_storage(value):
        events.append('storage')
        return storage
    monkeypatch.setattr(redis, 'init_gateway_redis_from_config', initialize_redis)
    monkeypatch.setattr(setup, 'start_gateway_storage', start_storage)

    class StaticClient:
        requires_initial_connection = True

        def __init__(self, uri, *, shared_directory_layout=False, ssl_context=None,
                     restart_agentserver=None, prepare_envelope=None):
            assert uri == 'ws://example/ws'
            assert restart_agentserver is None
            assert (prepare_envelope is not None) is enterprise
            assert ssl_context is None
            events.append('client.created')
            self.connect = AsyncMock(side_effect=lambda uri: events.append('client.connected'))
            self.disconnect = AsyncMock()
            self.set_or_update_server_config = Mock()
            self.shared_directory_layout = shared_directory_layout
    monkeypatch.setattr(static_client, 'build_static_client', StaticClient)
    selected = SimpleNamespace(
        managed_routing=True, set_cron_owner_reconciler=Mock(),
        connect=AsyncMock(side_effect=lambda uri: events.append('extension.connected')),
        disconnect=AsyncMock(),
        set_or_update_server_config=Mock(),
    )
    config_updater = object()
    create_config_updater = Mock(return_value=config_updater)
    extension = SimpleNamespace(
        metadata=SimpleNamespace(id='external', name='external'),
        get_client=lambda: selected,
        create_config_updater=create_config_updater,
    ) if extension_client else None
    if extension_client:
        monkeypatch.setenv("AGENT_GATEWAY_AGENT_SERVER_TLS_CA_FILE", "/certs/ca")
    third = object()
    monkeypatch.setattr(third_agent, 'get_unsupported_third_agent', lambda: third)
    extensions = SimpleNamespace(get_agent_server_client_extension=lambda: extension, get_third_agent_extension=lambda: None)
    monkeypatch.setattr(registry.ExtensionRegistry, 'create_instance', Mock(return_value=extensions))
    extension_manager = SimpleNamespace(
        load_all_extensions=AsyncMock(side_effect=lambda: events.append('extensions')),
        list_extensions=lambda: [],
        shutdown_all_extensions=AsyncMock(),
    )
    monkeypatch.setattr(manager, 'ExtensionManager', Mock(return_value=extension_manager))

    handler = SimpleNamespace(
        set_credential_access=Mock(side_effect=lambda value: events.append('credentials.bound')),
        start_forwarding=AsyncMock(side_effect=lambda: events.append('forwarding')),
        stop_forwarding=AsyncMock(),
        set_inbound_pipeline=Mock(),
        set_outbound_pipeline=Mock(),
        set_cron_controller=Mock(),
        set_channel_manager=Mock(),
    )
    bindings_seen = []
    def create_handler(client, *, session_login_bindings):
        events.append('handler.created')
        if enterprise:
            assert events.index('storage') < events.index('handler.created')
        assert session_login_bindings is not None
        bindings_seen.append(session_login_bindings)
        return handler
    handler_factory = Mock(side_effect=create_handler)
    monkeypatch.setattr(message_handler, 'MessageHandler', handler_factory)
    inbound, outbound = object(), object()
    monkeypatch.setattr(im_inbound, 'IMInboundPipeline', Mock(return_value=inbound))
    monkeypatch.setattr(im_outbound, 'IMOutboundPipeline', Mock(return_value=outbound))
    cron_startup_kwargs = []

    class CapturedCronStartup:
        def __init__(self, *args, **kwargs):
            cron_startup_kwargs.append(kwargs)
            self.wait_ready = AsyncMock()
            self.stop = AsyncMock()

    monkeypatch.setattr(cron_startup, 'CronStartup', CapturedCronStartup)
    store = GatewayDbCronJobStore() if enterprise else FileCronJobStore(path=Path("cron_jobs.json"))
    if etcd and not enterprise:
        from agent_gateway.cron.storage.etcd_store import EtcdCronJobStore
        store = Mock(spec=EtcdCronJobStore)
    monkeypatch.setattr(cron, 'create_gateway_cron_store', AsyncMock(return_value=store))
    monkeypatch.setattr(model_migration, 'migrate_legacy_cron_selections', AsyncMock())
    scheduler = SimpleNamespace(
        set_credential_access=Mock(),
        start=AsyncMock(),
        stop=AsyncMock(),
    )
    scheduler_factory = Mock(return_value=scheduler)
    monkeypatch.setattr(cron, 'CronSchedulerService', scheduler_factory)
    controller = SimpleNamespace(reconcile_owner=AsyncMock(), set_credential_access=Mock(), set_on_channels_changed=Mock(), bind_agent_client=Mock(), bind_startup_waiter=Mock())
    monkeypatch.setattr(cron.CronController, 'get_instance', Mock(return_value=controller))
    provider_register = Mock()
    monkeypatch.setattr(external_providers, 'register', provider_register)
    session_bind = Mock()
    mcp_bind = Mock()
    monkeypatch.setattr(session_metadata_remote, 'bind_agent_client', session_bind)
    monkeypatch.setattr(mcp_remote, 'bind_agent_client', mcp_bind)
    monkeypatch.setattr(heartbeat, 'HeartbeatControllerProxy', Mock(return_value=object()))
    probe = SimpleNamespace(
        start=AsyncMock(side_effect=lambda: events.append('health')),
        stop=AsyncMock(),
    )
    monkeypatch.setattr(health_check, 'GatewayHealthCheckService', Mock(return_value=probe))
    async def background():
        await asyncio.Event().wait()
    monkeypatch.setattr(abandoned_hold, 'run_abandoned_hold_release_loop', background)
    monkeypatch.setattr(cleanup, 'start_background_cleanup', lambda: asyncio.create_task(background()))
    cm = SimpleNamespace(set_persistent_output_file_resolver=Mock(), start_dispatch=AsyncMock())
    cm_factory = Mock(return_value=cm)
    monkeypatch.setattr(channel_manager, 'ChannelManager', cm_factory)
    retry = AsyncMock(side_effect=lambda *args, **kwargs: events.append('client.connected'))
    ctx = StartupContext(
        agent_server_url='ws://example/ws', web_host='127.0.0.1', web_port=0, web_path='/ws',
        shutdown_event=asyncio.Event(), config_saved_factory=Mock(), restart_gateway=Mock(),
        process_start_t0=0.0, startup_import_phases=[], preprocessor=Mock(),
        connect_with_retry=retry, log_stage=events.append, startup_t0=0.0,
    )
    monkeypatch.setitem(
        sys.modules,
        "agent_gateway.extensions.agentos.auth_revocation",
        SimpleNamespace(assemble_revocation=lambda **_kwargs: None),
    )
    value = await services.assemble_services(profile, ctx)
    if extension_client:
        assert "AGENT_GATEWAY_AGENT_SERVER_TLS_* is ignored" in caplog.text
    try:
        assert value.client is selected if extension_client else type(value.client) is StaticClient
        assert getattr(value.client, 'shared_directory_layout', False) is (not enterprise and not extension_client)
        assert value.third_agent is third
        assert value.storage_ctx is storage if enterprise else value.storage_ctx is None
        assert value.message_handler is handler and value.channel_manager is cm
        assert value.deployment_profile is not None
        assert value.deployment_profile.edition == profile.edition
        assert value.revocation is None  # Accounts are not deleted through etcd in these deployments.
        assert call('cron_store_factory', cron.factory) in provider_register.call_args_list
        handler_factory.assert_called_once_with(
            value.client, session_login_bindings=bindings_seen[0],
        )
        cm_factory.assert_called_once_with(handler, config={}, im_attachment_guard=ANY)
        guard = cm_factory.call_args.kwargs["im_attachment_guard"]
        if extension_client:
            with pytest.raises(RuntimeError, match="authenticated AgentOS user_id"):
                guard()
        else:
            guard()
        handler.set_channel_manager.assert_called_once_with(cm)
        handler.set_inbound_pipeline.assert_called_once_with(inbound)
        handler.set_outbound_pipeline.assert_called_once_with(outbound)
        handler.set_cron_controller.assert_called_once_with(controller)
        controller.bind_agent_client.assert_called_once_with(value.client)
        if extension_client and etcd and not enterprise and reconcile is not False:
            selected.set_cron_owner_reconciler.assert_called_once_with(controller.reconcile_owner)
        else:
            selected.set_cron_owner_reconciler.assert_not_called()
        cm.set_persistent_output_file_resolver.assert_called_once_with(resolve_output_file_async)
        scheduler_factory.assert_called_once_with(store=store, agent_client=value.client, message_handler=handler)
        session_bind.assert_called_once_with(value.client)
        mcp_bind.assert_called_once_with(value.client)
        assert events.index('credentials.bound') < events.index('forwarding')
        assert bindings_seen[0]._auth_service_provider is value.auth_service_provider
        scheduler.set_credential_access.assert_called_once_with(value.credential_access)
        controller.set_credential_access.assert_called_once_with(value.credential_access)
        handler.set_credential_access.assert_called_once_with(value.credential_access)
        assert cron_startup_kwargs == [{}]
        assert value.credential_update_sink._message_handler is handler
        scheduler.start.assert_not_awaited()
        cm.start_dispatch.assert_not_awaited()
        assert events.index('telemetry') < events.index('handler.created')
        if extension_client:
            assert value.config_updater is config_updater
            create_config_updater.assert_called_once_with(snapshots, config_provider=config.get_config)
            retry.assert_not_awaited()
            selected.connect.assert_awaited_once_with('')
        else:
            assert value.config_updater is None
            create_config_updater.assert_not_called()
            retry.assert_awaited_once()
            assert retry.await_args.args == (value.client, 'ws://example/ws')
            value.client.connect.assert_not_awaited()
    finally:
        for task in (value._hold_release_task, value._cleanup_task):
            task.cancel()
        await asyncio.gather(value._hold_release_task, value._cleanup_task, return_exceptions=True)


def _stub_service_assembly(
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
    *,
    fail_health_start: bool = False,
    fail_channel_manager: bool = False,
    fail_forwarding_stop: bool = False,
):
    background_tasks: list[asyncio.Task] = []
    from agent_gateway.application import services
    from agent_gateway.common import config, external_providers
    from agent_gateway import cron, health_check, heartbeat, cleanup
    from agent_gateway.extensions import manager, registry
    from agent_gateway.extensions import redis
    from agent_gateway.storage_assembly import setup
    from agent_gateway.routing import third_agent, session_metadata_remote, mcp_remote
    from agent_gateway.southbound.orchestration import assembly as southbound_assembly
    from agent_gateway.message_handler import message_handler
    from agent_gateway.channel_manager import channel_manager
    from agent_gateway.im_pipeline import inbound as im_inbound, outbound as im_outbound
    from agent_gateway.enterprise.team import abandoned_hold
    from agent_gateway.application import preparation
    from agent_gateway.cron import factory as cron_factory
    from agent_gateway.startup import deployment_profile
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    from agent_gateway.startup.startup_context import StartupContext

    create_task = services.asyncio.create_task

    def track_background_task(coro, **kwargs):
        task = create_task(coro, **kwargs)
        name = kwargs.get("name")
        if name in {"abandoned-hold-release", "background-cleanup"}:
            background_tasks.append(task)
        return task

    monkeypatch.setattr(services.asyncio, "create_task", track_background_task)
    snapshots = {"channels": {}, "health_check": {"every": 60}}
    monkeypatch.setattr(config, "get_config", lambda: snapshots)
    monkeypatch.setattr(services, "_load_gateway_runtime_config", lambda _handler: (snapshots, snapshots["health_check"], {}))
    monkeypatch.setattr(services, "configure_gateway_telemetry", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(deployment_profile, "finalize_deployment_profile", lambda profile, **_kwargs: profile)
    monkeypatch.setattr(deployment_profile, "log_deployment_profile_drift", lambda *_args, **_kwargs: None)

    registry_value = SimpleNamespace(
        has_deferred_callbacks=False,
        get_agent_server_client_extension=lambda: None,
        get_third_agent_extension=lambda: None,
        aclose=AsyncMock(side_effect=lambda: events.append("registry.close")),
    )
    monkeypatch.setattr(registry.ExtensionRegistry, "create_instance", Mock(return_value=registry_value))
    monkeypatch.setattr(
        registry.ExtensionRegistry,
        "reset_instance",
        Mock(side_effect=lambda: events.append("registry.reset")),
    )
    extension_manager = SimpleNamespace(
        load_all_extensions=AsyncMock(),
        list_extensions=lambda: [],
        shutdown_all_extensions=AsyncMock(side_effect=lambda: events.append("extensions.shutdown")),
    )
    monkeypatch.setattr(manager, "ExtensionManager", Mock(return_value=extension_manager))

    storage = object()
    monkeypatch.setattr(redis, "init_gateway_redis_from_config", AsyncMock())
    monkeypatch.setattr(setup, "start_gateway_storage", AsyncMock(return_value=storage))
    monkeypatch.setattr(
        setup,
        "teardown_gateway_storage_repositories",
        AsyncMock(side_effect=lambda _value: events.append("storage.teardown")),
    )

    client = SimpleNamespace(
        connect=AsyncMock(),
        disconnect=AsyncMock(side_effect=lambda: events.append("client.disconnect")),
        set_or_update_server_config=Mock(),
    )
    monkeypatch.setattr(southbound_assembly, "assemble_client", lambda *_args, **_kwargs: client)
    monkeypatch.setattr(southbound_assembly, "start_client", AsyncMock())
    monkeypatch.setattr(third_agent, "get_unsupported_third_agent", lambda: object())
    monkeypatch.setattr(preparation, "preload_web_modules", lambda: None)

    async def stop_forwarding():
        events.append("forwarding.stop")
        if fail_forwarding_stop:
            raise RuntimeError("forwarding stop failed")

    handler = SimpleNamespace(
        set_credential_access=Mock(),
        start_forwarding=AsyncMock(side_effect=lambda: events.append("forwarding.start")),
        stop_forwarding=AsyncMock(side_effect=stop_forwarding),
        set_inbound_pipeline=Mock(),
        set_outbound_pipeline=Mock(),
        set_cron_controller=Mock(),
        set_channel_manager=Mock(),
    )
    monkeypatch.setattr(message_handler, "MessageHandler", Mock(return_value=handler))
    monkeypatch.setattr(im_inbound, "IMInboundPipeline", Mock(return_value=object()))
    monkeypatch.setattr(im_outbound, "IMOutboundPipeline", Mock(return_value=object()))

    scheduler = SimpleNamespace(
        set_credential_access=Mock(),
        start=AsyncMock(),
        stop=AsyncMock(side_effect=lambda: events.append("cron.stop")),
    )
    monkeypatch.setattr(cron, "create_gateway_cron_store", AsyncMock(return_value=object()))
    monkeypatch.setattr(cron, "CronSchedulerService", Mock(return_value=scheduler))
    controller = SimpleNamespace(
        set_credential_access=Mock(),
        bind_agent_client=Mock(),
        bind_startup_waiter=Mock(),
    )
    monkeypatch.setattr(cron.CronController, "get_instance", Mock(return_value=controller))
    monkeypatch.setitem(
        sys.modules,
        "agent_gateway.extensions.agentos.auth_revocation",
        SimpleNamespace(assemble_revocation=lambda **_kwargs: None),
    )
    monkeypatch.setattr(cron_factory, "load_cron_store_settings", lambda _config: SimpleNamespace(backend="file"))
    monkeypatch.setattr(external_providers, "register", Mock())
    monkeypatch.setattr(session_metadata_remote, "bind_agent_client", Mock())
    monkeypatch.setattr(mcp_remote, "bind_agent_client", Mock())
    monkeypatch.setattr(heartbeat, "HeartbeatControllerProxy", Mock(return_value=object()))

    health = SimpleNamespace(
        start=AsyncMock(side_effect=RuntimeError("health failed") if fail_health_start else None),
        stop=AsyncMock(side_effect=lambda: events.append("health.stop")),
    )
    monkeypatch.setattr(health_check, "GatewayHealthCheckService", Mock(return_value=health))

    async def hold_forever():
        await asyncio.Event().wait()

    monkeypatch.setattr(abandoned_hold, "run_abandoned_hold_release_loop", hold_forever)

    def start_background_cleanup():
        task = asyncio.create_task(hold_forever())
        background_tasks.append(task)
        return task

    monkeypatch.setattr(cleanup, "start_background_cleanup", start_background_cleanup)

    if fail_channel_manager:
        monkeypatch.setattr(
            channel_manager,
            "ChannelManager",
            Mock(side_effect=RuntimeError("channel manager failed")),
        )
    else:
        monkeypatch.setattr(channel_manager, "ChannelManager", Mock(return_value=SimpleNamespace()))

    profile = DeploymentProfile(
        edition="enterprise",
        runtime_profile="",
        client_mode="",
        agent_client_type="websocket",
        managed_routing=False,
        shared_directory_layout=False,
        requires_initial_connection=True,
        agent_client_mode="websocket",
    )
    ctx = StartupContext(
        agent_server_url="ws://example/ws",
        web_host="127.0.0.1",
        web_port=0,
        web_path="/ws",
        shutdown_event=asyncio.Event(),
        config_saved_factory=Mock(),
        restart_gateway=Mock(),
        process_start_t0=0.0,
        startup_import_phases=[],
        preprocessor=Mock(),
        connect_with_retry=AsyncMock(),
        log_stage=lambda _stage: None,
        startup_t0=0.0,
    )
    return services, profile, ctx, background_tasks


@pytest.fixture
async def redis_runtime(monkeypatch):
    from agent_gateway.extensions.redis import redis_runtime as runtime

    for name in ("_redis_client", "_health_task", "_gateway_instance_id"):
        monkeypatch.setattr(runtime, name, None)
    monkeypatch.setattr(runtime, "_declared_deployment_mode", "standalone")
    monkeypatch.setattr(runtime, "_redis_degraded", False)
    monkeypatch.setattr(runtime, "_consecutive_ping_failures", 0)
    monkeypatch.setattr(runtime, "is_enterprise", lambda: True)
    client = SimpleNamespace(open=AsyncMock(), ping=AsyncMock(return_value=True), close=AsyncMock())
    monkeypatch.setattr(runtime, "_load_gateway_redis_client_class", lambda: lambda cfg: client)
    try:
        yield runtime, client
    finally:
        client.close.side_effect = None
        await runtime.shutdown_gateway_redis()


@pytest.mark.parametrize("phase", ["open", "ping", "missing", "unreachable", "standalone", "personal"])
async def test_redis_startup_releases_unpublished_client(redis_runtime, monkeypatch, phase):
    runtime, client = redis_runtime
    cfg = {"gateway": {"deployment_mode": "distributed"}}
    if phase == "open":
        client.open.side_effect = OSError("open failed")
        client.close.side_effect = RuntimeError("cleanup failed")
        with pytest.raises(OSError, match="open failed"):
            await runtime.init_gateway_redis_from_config(cfg)
    elif phase == "ping":
        entered = asyncio.Event()

        async def ping():
            entered.set()
            await asyncio.Event().wait()

        client.ping.side_effect = ping
        task = asyncio.create_task(runtime.init_gateway_redis_from_config(cfg))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert runtime.get_gateway_redis_client_if_open() is None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
    else:
        if phase == "missing":
            client.open.side_effect = ImportError
        elif phase == "unreachable":
            monkeypatch.setattr(runtime, "_MAX_START_PINGS", 1)
            client.ping.return_value = False
        elif phase == "personal":
            monkeypatch.setattr(runtime, "is_enterprise", lambda: False)
        else:
            cfg = {}
        await runtime.init_gateway_redis_from_config(cfg)
    if phase in {"standalone", "personal"}:
        client.open.assert_not_awaited()
        client.close.assert_not_awaited()
    else:
        client.close.assert_awaited_once_with()
    assert runtime.get_gateway_redis_client_if_open() is None
    assert runtime._health_task is None


async def test_redis_health_cannot_publish_a_late_ping_after_shutdown(redis_runtime, monkeypatch):
    runtime, client = redis_runtime
    ticks = asyncio.Queue()
    waiting = asyncio.Event()
    probing = asyncio.Event()

    async def sleep(_delay):
        waiting.set()
        await ticks.get()

    async def late_ping():
        probing.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return False

    monkeypatch.setattr(runtime, "asyncio", SimpleNamespace(
        sleep=sleep, create_task=asyncio.create_task, CancelledError=asyncio.CancelledError, Event=asyncio.Event,
    ))
    await runtime.init_gateway_redis_from_config({"gateway": {"deployment_mode": "active-standby"}})
    await asyncio.wait_for(waiting.wait(), 2)
    for ok, degraded in [(False, False), (False, False), (False, True), (True, False)]:
        client.ping.return_value = ok
        waiting.clear()
        ticks.put_nowait(None)
        await asyncio.wait_for(waiting.wait(), 2)
        assert runtime.is_redis_degraded() is degraded
        assert runtime.get_gateway_redis_client() is (None if degraded else client)
        assert runtime.get_gateway_redis_client_if_open() is client

    client.ping.side_effect = late_ping
    ticks.put_nowait(None)
    await asyncio.wait_for(probing.wait(), 2)
    await asyncio.wait_for(runtime.shutdown_gateway_redis(), 2)
    assert runtime._consecutive_ping_failures == 0
    assert runtime.get_gateway_redis_client_if_open() is None
    client.close.assert_awaited_once_with()


@pytest.mark.parametrize("phase", ["storage", "health", "stop", "no_storage", "replaced", "close_error", "stop_error"])
async def test_service_graph_owns_only_its_redis_runtime(monkeypatch, redis_runtime, phase):
    from agent_gateway.channel_manager import channel_manager
    from agent_gateway.common import config
    from agent_gateway.extensions import redis
    from agent_gateway.storage_assembly import setup

    runtime, client = redis_runtime
    events = []
    services, profile, ctx, tasks = _stub_service_assembly(monkeypatch, events, fail_health_start=phase == "health")
    monkeypatch.setattr(redis, "init_gateway_redis_from_config", runtime.init_gateway_redis_from_config)
    cfg = {"gateway": {"deployment_mode": "distributed"}}
    monkeypatch.setattr(config, "get_config", lambda: cfg)
    monkeypatch.setattr(channel_manager, "ChannelManager", Mock(return_value=Mock(stop_dispatch=AsyncMock())))
    observed = []

    async def start_storage(_cfg):
        observed.append(runtime._health_task)
        if phase == "storage":
            raise OSError("storage failed")
        return None if phase == "no_storage" else object()

    async def close():
        events.append("redis.close" if observed[0].done() else "redis.still_running")
        if phase in {"health", "close_error", "stop_error"}:
            raise OSError("close failed")

    async def teardown(_storage):
        events.append("storage.teardown" if runtime.get_gateway_redis_client_if_open() is client else "storage.detached")

    monkeypatch.setattr(setup, "start_gateway_storage", start_storage)
    monkeypatch.setattr(setup, "teardown_gateway_storage_repositories", teardown)
    client.close.side_effect = close
    if phase in {"storage", "health"}:
        with pytest.raises(OSError if phase == "storage" else RuntimeError, match=f"{phase} failed"):
            await services.assemble_services(profile, ctx)
    else:
        graph = await services.assemble_services(profile, ctx)
        assert runtime.get_gateway_redis_client() is client
        if phase == "replaced":
            replacement = SimpleNamespace(open=AsyncMock(), ping=AsyncMock(return_value=True), close=AsyncMock())
            monkeypatch.setattr(runtime, "_load_gateway_redis_client_class", lambda: lambda cfg: replacement)
            await runtime.init_gateway_redis_from_config(cfg)
        else:
            monkeypatch.setattr(runtime, "_redis_degraded", True)
        if phase == "stop_error":
            graph.client.disconnect.side_effect = RuntimeError("disconnect failed")
            try:
                with pytest.raises(RuntimeError, match="disconnect failed"):
                    await graph.stop()
                assert all(task.done() for task in tasks)
                assert events[-2:] == ["storage.teardown", "redis.close"]
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        else:
            await graph.stop()
        assert all(task.done() for task in tasks)
    client.close.assert_awaited_once_with()
    assert observed[0].done()
    if phase == "replaced":
        assert runtime.get_gateway_redis_client() is replacement
        replacement.close.assert_not_awaited()
        return
    assert events[-1] == "redis.close"
    assert ("storage.teardown" in events) is (phase not in {"storage", "no_storage"})
    assert runtime.get_gateway_redis_client_if_open() is None
    assert runtime._health_task is None
    await runtime.shutdown_gateway_redis()
    client.close.assert_awaited_once_with()


@pytest.mark.parametrize("failed", [False, True])
async def test_service_assembly_only_registers_storage_after_handoff(monkeypatch, failed):
    from agent_gateway.storage_assembly import setup

    events = []
    services, profile, ctx, _ = _stub_service_assembly(monkeypatch, events, fail_health_start=True)
    setup.start_gateway_storage.return_value = None
    if failed:
        setup.start_gateway_storage.side_effect = RuntimeError("storage failed")
    with pytest.raises(RuntimeError, match="storage failed" if failed else "health failed"):
        await services.assemble_services(profile, ctx)
    setup.teardown_gateway_storage_repositories.assert_not_awaited()
    assert "registry.reset" in events


async def test_service_assembly_rolls_back_resources_when_health_start_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    services, profile, ctx, _background_tasks = _stub_service_assembly(
        monkeypatch, events, fail_health_start=True,
    )

    with pytest.raises(RuntimeError, match="health failed"):
        await services.assemble_services(profile, ctx)

    assert events == [
        "forwarding.start",
        "cron.stop",
        "health.stop",
        "forwarding.stop",
        "extensions.shutdown",
        "registry.close",
        "registry.reset",
        "client.disconnect",
        "storage.teardown",
    ]


async def test_service_assembly_cancels_background_tasks_when_final_service_creation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    services, profile, ctx, background_tasks = _stub_service_assembly(
        monkeypatch, events, fail_channel_manager=True,
    )

    with pytest.raises(RuntimeError, match="channel manager failed"):
        await services.assemble_services(profile, ctx)

    assert events[-8:] == [
        "cron.stop",
        "health.stop",
        "forwarding.stop",
        "extensions.shutdown",
        "registry.close",
        "registry.reset",
        "client.disconnect",
        "storage.teardown",
    ]
    assert len(background_tasks) == 2
    assert all(task.cancelled() for task in background_tasks)


async def test_service_assembly_rollback_preserves_original_error_when_cleanup_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    services, profile, ctx, _background_tasks = _stub_service_assembly(
        monkeypatch,
        events,
        fail_health_start=True,
        fail_forwarding_stop=True,
    )

    with pytest.raises(RuntimeError, match="health failed"):
        await services.assemble_services(profile, ctx)

    assert events[-5:] == [
        "extensions.shutdown",
        "registry.close",
        "registry.reset",
        "client.disconnect",
        "storage.teardown",
    ]


@pytest.mark.parametrize("cancel_startup", [False, True])
async def test_assembly_rollback_isolates_cancelled_extension_task(monkeypatch, cancel_startup):
    from agent_gateway import health_check
    from agent_gateway.extensions import manager

    events = []
    services, profile, ctx, _ = _stub_service_assembly(monkeypatch, events, fail_health_start=True)

    async def cancel_assembly():
        asyncio.current_task().cancel("startup cancelled")
        await asyncio.sleep(0)

    async def shutdown():
        task = asyncio.create_task(asyncio.sleep(0))
        task.cancel("extension cancelled")
        await task

    if cancel_startup:
        health_check.GatewayHealthCheckService.return_value.start.side_effect = cancel_assembly
    manager.ExtensionManager.return_value.shutdown_all_extensions.side_effect = shutdown
    error = asyncio.CancelledError if cancel_startup else RuntimeError
    with pytest.raises(error, match="startup cancelled" if cancel_startup else "health failed"):
        await asyncio.create_task(services.assemble_services(profile, ctx))

    assert events[-4:] == ["registry.close", "registry.reset", "client.disconnect", "storage.teardown"]


@pytest.mark.parametrize("cleanup_action", ["propagate", "suppress", "fail"])
async def test_assembly_rollback_propagates_caller_cancellation_after_remaining_cleanups(monkeypatch, cleanup_action):
    from agent_gateway.extensions import manager

    events = []
    services, profile, ctx, _ = _stub_service_assembly(monkeypatch, events, fail_health_start=True)
    closing = asyncio.Event()

    async def shutdown():
        closing.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            if cleanup_action == "propagate":
                raise
            if cleanup_action == "fail":
                raise RuntimeError("shutdown failed") from None

    manager.ExtensionManager.return_value.shutdown_all_extensions.side_effect = shutdown
    async with asyncio.timeout(5):
        assembly = asyncio.create_task(services.assemble_services(profile, ctx))
        try:
            await closing.wait()
            assembly.cancel("caller cancelled")
            with pytest.raises(asyncio.CancelledError) as cancelled:
                await assembly
            if cleanup_action == "propagate":
                assert cancelled.value.args == ("caller cancelled",)
            assert assembly.cancelled()
        finally:
            assembly.cancel()
            await asyncio.gather(assembly, return_exceptions=True)

    assert events[-4:] == ["registry.close", "registry.reset", "client.disconnect", "storage.teardown"]


async def test_service_shutdown_retains_original_order_and_tolerates_storage_teardown_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.application.services import GatewayServices
    from agent_gateway.storage_assembly import setup
    from dataclasses import fields

    events = []
    def stop(name):
        async def invoke():
            events.append(name)
        return invoke
    async def wait(name):
        try:
            await asyncio.Event().wait()
        finally:
            events.append(name)
    hold, cleanup = asyncio.create_task(wait('hold')), asyncio.create_task(wait('cleanup'))
    await asyncio.sleep(0)
    services = GatewayServices(*[None for _ in fields(GatewayServices)])
    services.cron_startup = SimpleNamespace(stop=stop('cron-preparation'))
    services.extension_manager = SimpleNamespace(shutdown_all_extensions=stop('extensions'))
    services.extension_registry = SimpleNamespace(aclose=stop('callbacks'))
    services.cron_scheduler = SimpleNamespace(stop=stop('cron'))
    services.channel_manager = SimpleNamespace(stop_dispatch=stop('dispatch'))
    services.heartbeat_service = SimpleNamespace(stop=stop('health'))
    services.message_handler = SimpleNamespace(stop_forwarding=stop('forwarding'))
    services.client = SimpleNamespace(disconnect=stop('client'))
    services.storage_ctx = object()
    services._hold_release_task, services._cleanup_task = hold, cleanup
    async def fail_storage(value):
        events.append('storage')
        raise RuntimeError('unavailable')
    monkeypatch.setattr(setup, 'teardown_gateway_storage_repositories', fail_storage)
    await services.stop()
    assert events == ['cron-preparation', 'cron', 'dispatch', 'health', 'forwarding', 'extensions', 'callbacks', 'client', 'storage', 'hold', 'cleanup']


async def test_service_shutdown_closes_the_user_plane_gate_only_when_it_is_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.application.services import GatewayServices
    from agent_gateway.enterprise.user_plane_auth import user_plane_gate as gate_module
    from dataclasses import fields

    async def noop(*_args):
        return None

    async def wait():
        await asyncio.Event().wait()

    def services() -> GatewayServices:
        value = GatewayServices(*[None for _ in fields(GatewayServices)])
        value.cron_startup = SimpleNamespace(stop=noop)
        value.cron_scheduler = SimpleNamespace(stop=noop)
        value.channel_manager = SimpleNamespace(stop_dispatch=noop)
        value.heartbeat_service = SimpleNamespace(stop=noop)
        value.message_handler = SimpleNamespace(stop_forwarding=noop)
        value.extension_manager = SimpleNamespace(shutdown_all_extensions=noop)
        value.extension_registry = SimpleNamespace(aclose=noop)
        value.client = SimpleNamespace(disconnect=noop)
        value._hold_release_task = asyncio.create_task(wait())
        value._cleanup_task = asyncio.create_task(wait())
        return value

    close = AsyncMock()
    monkeypatch.setattr(gate_module, 'close_user_plane_gate', close)

    await services().stop()
    close.assert_not_awaited()

    enabled_services = services()
    enabled_services.deployment_profile = SimpleNamespace(user_plane_enabled=True)
    await enabled_services.stop()
    close.assert_awaited_once()

    close.reset_mock()
    from agent_gateway.enterprise.user_plane_auth import enabled as enabled_module
    monkeypatch.setattr(enabled_module, 'user_plane_enabled', lambda: True)
    await services().stop()
    close.assert_awaited_once()


async def test_web_assembly_keeps_original_instances_and_first_request_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.application.web import assemble_web
    from agent_gateway.application.inbound import MessagePreprocessor
    from agent_gateway.channel_manager.web import app_web_handlers, web_connect, git_diff_watcher
    from agent_gateway.channel_manager.protocol.web_proxy import web_proxy_listen
    from e2a.message import PROMPT_SUGGESTION_READY_EVENT, TOPIC_STARTERS_READY_EVENT

    from agent_gateway.startup.deployment_profile import DeploymentProfile
    from agent_gateway.startup.startup_context import StartupContext
    profile = DeploymentProfile("personal", "", "", "websocket", requires_initial_connection=True)
    handler, client = SimpleNamespace(), object()
    auth_service_provider, credential_update_sink = Mock(return_value=object()), object()
    channel = SimpleNamespace(
        send=AsyncMock(), broadcast_event=AsyncMock(), channel_id='web',
        registered_methods=lambda: {'session.create'}, wrap_message_callback=Mock(),
    )
    def constructor(*args, **kwargs):
        channel.auth_service_provider = kwargs['auth_service_provider']
        channel.credential_update_sink = kwargs['credential_update_sink']
        return channel
    constructor = Mock(side_effect=constructor)
    monkeypatch.setattr(web_connect, 'WebChannel', constructor)
    monkeypatch.setattr(web_proxy_listen, 'register_3rdagent_web_method', Mock())
    watchers = SimpleNamespace(set_channel=Mock(), set_diff_status_fetcher=Mock())
    monkeypatch.setattr(git_diff_watcher, 'get_git_diff_watcher_registry', lambda: watchers)
    bind = Mock()
    monkeypatch.setattr(app_web_handlers, '_register_web_handlers', bind)
    plugins = SimpleNamespace(bind_application_plugins=Mock())
    manager = SimpleNamespace(register_channel_with_inbound=Mock(), deliver_to_message_handler=AsyncMock())
    save, health, cron, heartbeat = AsyncMock(), object(), object(), object()
    processor = MessagePreprocessor()
    ctx = StartupContext(
        agent_server_url="ws://example/ws", web_host="127.0.0.1", web_port=0, web_path="/ws",
        shutdown_event=asyncio.Event(), config_saved_factory=Mock(), restart_gateway=Mock(),
        process_start_t0=0.0, startup_import_phases=[], preprocessor=processor,
        connect_with_retry=AsyncMock(), web_ws_deflate=True, log_stage=Mock(),
    )
    services = SimpleNamespace(
        client=client, message_handler=handler, channel_manager=manager,
        extension_registry=plugins, heartbeat_service=health, cron_controller=cron,
        heartbeat_controller=heartbeat, revocation=None,
        auth_service_provider=auth_service_provider, credential_update_sink=credential_update_sink,
    )
    actual, gate = assemble_web(profile=profile, services=services, ctx=ctx, on_config_saved=save)
    assert actual is channel and not gate.is_set()
    constructor.assert_called_once()
    assert constructor.call_args.kwargs['agent_client'] is client
    assert actual.auth_service_provider is auth_service_provider
    assert actual.credential_update_sink is credential_update_sink
    assert constructor.call_args.args[0].ws_permessage_deflate is True
    params = bind.call_args.args[0]
    assert params.channel is channel and params.message_handler is handler and params.channel_manager is manager
    assert params.on_config_saved is save and params.cron_controller is cron and params.heartbeat_service is health
    assert params.heartbeat_controller is heartbeat
    watchers.set_channel.assert_called_once_with(channel)
    assert channel.git_watcher_registry is watchers
    manager.register_channel_with_inbound.assert_not_called()
    channel.wrap_message_callback.assert_not_called()
    spec = actual.mount_spec
    assert spec.mount.inbound_mode.value == 'custom'
    assert spec.key.channel_id == 'web' and spec.key.app_id == 'default'
    assert not gate.is_set()
    assert await spec.on_message(SimpleNamespace(req_method=None)) is False
    assert gate.is_set()
    plugins.bind_application_plugins.assert_called_once()
    await handler.on_prompt_suggestion('s', 'r', {'event_type': PROMPT_SUGGESTION_READY_EVENT, 'suggestion_id': 'p'})
    assert channel.send.await_args.args[0].session_id == 's'
    await handler.on_recommendation_event(TOPIC_STARTERS_READY_EVENT, {'ok': True})
    channel.broadcast_event.assert_awaited_once_with(TOPIC_STARTERS_READY_EVENT, {'ok': True})


@pytest.mark.parametrize('assembled', [False, True])
async def test_web_assembly_hands_the_channel_the_revocation_gate(monkeypatch: pytest.MonkeyPatch, assembled: bool) -> None:
    # Both entries (the WebSocket entry and the web_proxy listener) use the one
    # WebChannel, so the connection index it is given is what they all register with.
    from agent_gateway.application.inbound import MessagePreprocessor
    from agent_gateway.application.web import assemble_web
    from agent_gateway.channel_manager.protocol.web_proxy import web_proxy_listen
    from agent_gateway.channel_manager.web import (
        app_web_handlers,
        git_diff_watcher,
        web_connect,
    )
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    from agent_gateway.startup.startup_context import StartupContext

    profile = DeploymentProfile('personal', '', '', 'websocket', requires_initial_connection=True)
    gate = object()
    built = []
    def constructor(*args, **kwargs):
        built.append(kwargs)
        return SimpleNamespace(channel_id='web', registered_methods=lambda: set())
    monkeypatch.setattr(web_connect, 'WebChannel', constructor)
    monkeypatch.setattr(web_proxy_listen, 'register_3rdagent_web_method', Mock())
    watchers = SimpleNamespace(set_channel=Mock(), set_diff_status_fetcher=Mock())
    monkeypatch.setattr(git_diff_watcher, 'get_git_diff_watcher_registry', lambda: watchers)
    monkeypatch.setattr(app_web_handlers, '_register_web_handlers', Mock())
    ctx = StartupContext(
        agent_server_url='ws://example/ws', web_host='127.0.0.1', web_port=0, web_path='/ws',
        shutdown_event=asyncio.Event(), config_saved_factory=Mock(), restart_gateway=Mock(),
        process_start_t0=0.0, startup_import_phases=[], preprocessor=MessagePreprocessor(),
        connect_with_retry=AsyncMock(), log_stage=Mock(),
    )
    manager = SimpleNamespace(register_channel_with_inbound=Mock(), deliver_to_message_handler=AsyncMock())
    services = SimpleNamespace(
        client=object(), message_handler=SimpleNamespace(), channel_manager=manager,
        extension_registry=SimpleNamespace(bind_application_plugins=Mock()),
        heartbeat_service=None, cron_controller=None, heartbeat_controller=None,
        auth_service_provider=None, credential_update_sink=None,
        revocation=SimpleNamespace(gate=gate) if assembled else None,
    )

    assemble_web(profile=profile, services=services, ctx=ctx, on_config_saved=AsyncMock())

    assert built[0]['revocation_gate'] is (gate if assembled else None)


@pytest.mark.parametrize('records_read', [False, True])
async def test_single_start_reads_deletion_records_before_listening(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, records_read: bool,
) -> None:
    # Nothing listens before the process knows which accounts are already
    # deleted. When the records cannot be read, nothing listens at all.
    from agent_gateway.application import single
    from agent_gateway.application.channel_runtime import ChannelSpec, constant_factory
    from agent_gateway.routing.keys import ChannelKey
    from agent_gateway.startup.startup_context import StartupContext

    events = []
    async def start():
        events.append('revocation.start')
        if not records_read:
            raise RuntimeError('revocation subscription is not ready: etcd is unreachable')
    services = Mock(
        config_updater=None, stop=AsyncMock(),
        revocation=SimpleNamespace(start=start, stop=AsyncMock()),
    )
    services.channel_manager.start_dispatch = AsyncMock()
    monkeypatch.setattr(single, 'assemble_services', AsyncMock(return_value=services))

    def assemble_web(**kwargs):
        events.append('web.assembled')
        web = Mock(
            start=asyncio.Event().wait, stop=AsyncMock(),
            wait_ready=AsyncMock(side_effect=lambda: events.append('web.listening')),
        )
        web.mount_spec = ChannelSpec(
            key=ChannelKey('web', 'default'), config={}, factory=constant_factory(web), on_message=AsyncMock(),
        )
        return web, asyncio.Event()
    monkeypatch.setattr(single, 'assemble_web', assemble_web)
    monkeypatch.setattr(single, 'assemble_tui_acp', AsyncMock(return_value=Mock(
        protocol_runtime=Mock(start=AsyncMock(), wait_until_closed=lambda: asyncio.sleep(0)),
        specs=(), stop=AsyncMock(),
    )))
    monkeypatch.setattr(single.OptionalChannels, 'start_a2a', Mock())
    monkeypatch.setattr(single.OptionalChannels, 'schedule_initial_configuration', Mock(return_value=None))
    monkeypatch.setattr('agent_gateway.cron.proactive_cron_sync.sync_proactive_tick_job', AsyncMock())
    monkeypatch.setattr(single, 'shutdown_gateway_telemetry', AsyncMock())
    ctx = StartupContext(
        agent_server_url='ws://example/ws', web_host='127.0.0.1', web_port=0, web_path='/ws',
        shutdown_event=asyncio.Event(), config_saved_factory=Mock(), restart_gateway=Mock(),
        process_start_t0=0.0, startup_import_phases=[], preprocessor=Mock(), connect_with_retry=AsyncMock(),
    )
    ctx.shutdown_event.set()

    if records_read:
        with caplog.at_level(logging.INFO, logger='gateway'):
            await single.run_single(ctx)
        assert events[:3] == ['revocation.start', 'web.assembled', 'web.listening']
        assert 'startup stage=revocation_ready' in caplog.text
    else:
        with pytest.raises(RuntimeError, match='revocation subscription is not ready'):
            await single.run_single(ctx)
        assert events == ['revocation.start']
    services.stop.assert_awaited_once()
