from __future__ import annotations

import asyncio
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


class _StopBeforeServing(Exception):
    pass


def _set_runtime_profile(monkeypatch: pytest.MonkeyPatch, profile: str) -> None:
    if profile:
        monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", profile)
    else:
        monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        ("agentos", ["raise", "log", "lock", "serve"]),
        ("", ["lock", "serve"]),
        ("desktop", ["lock", "serve"]),
    ],
)
def test_main_handles_fd_limit_only_in_agentos_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str, expected: list[str],
) -> None:
    import agent_gateway.app_gateway as app_gateway
    from agent_gateway.common import fd_limits
    from agent_gateway.routing import mcp_remote, session_metadata_remote
    from agent_gateway.startup import lifecycle

    order: list[str] = []

    def stop_before_serving(**kwargs: object) -> None:
        order.append("serve")
        raise _StopBeforeServing

    def workspace_lock(path: Path) -> nullcontext:
        assert path == tmp_path
        order.append("lock")
        return nullcontext()

    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path))
    _set_runtime_profile(monkeypatch, profile)
    monkeypatch.setattr(sys, "argv", ["agent-gateway"])
    monkeypatch.setattr(fd_limits, "raise_nofile_soft_limit", lambda: order.append("raise"))
    monkeypatch.setattr(fd_limits, "log_nofile_limit", lambda limit: order.append("log"))
    monkeypatch.setattr(app_gateway, "install_fs_rwlock_task_affinity_patch", lambda: True)
    monkeypatch.setattr(session_metadata_remote, "install", lambda: None)
    monkeypatch.setattr(mcp_remote, "install", lambda: None)
    monkeypatch.setattr(app_gateway, "install_crash_exit_handler", lambda name: None)
    monkeypatch.setattr(app_gateway, "install_async_dump_handler", lambda name: None)
    monkeypatch.setattr(app_gateway, "get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "gateway_workspace_lock", workspace_lock)
    monkeypatch.setattr(app_gateway, "_run_with_shutdown_signals", stop_before_serving)

    with pytest.raises(_StopBeforeServing):
        app_gateway.main()

    assert order == expected


@pytest.mark.parametrize("agentos", [True, False])
async def test_run_single_runs_fd_monitor_only_in_agentos_runtime(
    monkeypatch: pytest.MonkeyPatch, agentos: bool,
) -> None:
    from agent_gateway.application import single
    from agent_gateway.common import config as config_module
    from agent_gateway.cron import proactive_cron_sync

    _set_runtime_profile(monkeypatch, "agentos" if agentos else "")
    events: list[str] = []

    class FakeMonitor:
        async def run(self) -> None:
            events.append("run")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                events.append("cancelled")
                raise

    monkeypatch.setattr(single, "FdPressureMonitor", FakeMonitor)
    shutdown = asyncio.Event()
    services = SimpleNamespace(
        credential_access=object(), auth_service_provider=lambda: None, credential_update_sink=object(),
        client=object(), third_agent=object(), agent_server_ext=object(), extension_registry=object(),
        message_handler=object(), im_inbound=object(), im_outbound=object(),
        cron_scheduler=object(), cron_controller=object(), heartbeat_controller=object(),
        heartbeat_service=object(), config_updater=None, channel_manager=object(),
        updater_service=object(), initial_channels_conf={}, full_cfg={},
        stop=AsyncMock(), start_preparation=Mock(),
    )
    monkeypatch.setattr(single, "assemble_services", AsyncMock(return_value=services))
    web = SimpleNamespace(stop=AsyncMock())
    monkeypatch.setattr(single, "assemble_web", Mock(return_value=(web, asyncio.Event())))

    async def start_web_core(*args: object) -> asyncio.Task[None]:
        return asyncio.create_task(asyncio.Event().wait())

    monkeypatch.setattr(single, "start_web_core", start_web_core)
    runtime = SimpleNamespace(start=AsyncMock(), wait_until_closed=asyncio.Event().wait)
    tui = SimpleNamespace(protocol_runtime=runtime, stop=AsyncMock())
    monkeypatch.setattr(single, "assemble_tui_acp", AsyncMock(return_value=tui))
    monkeypatch.setattr(config_module, "get_config", lambda: {})
    monkeypatch.setattr(proactive_cron_sync, "sync_proactive_tick_job", AsyncMock())
    monkeypatch.setattr(single, "shutdown_gateway_telemetry", AsyncMock())

    class Channels:
        def __init__(self, **kwargs: object) -> None:
            pass

        def start_a2a(self) -> None:
            pass

        def install(self) -> None:
            pass

        def schedule_initial_configuration(self) -> asyncio.Task[None]:
            return asyncio.create_task(asyncio.sleep(0))

        async def stop_configuration(self) -> None:
            pass

        async def stop_a2a(self) -> None:
            pass

        async def stop_channels(self) -> None:
            pass

    monkeypatch.setattr(single, "OptionalChannels", Channels)
    shutdown.set()

    await single.run_single(
        "ws://example/ws", "127.0.0.1", 0, "/ws", shutdown,
        config_saved_factory=Mock(), restart_gateway=Mock(), process_start_t0=0.0,
        startup_import_phases=[], preprocessor=SimpleNamespace(with_credential_access=lambda access: object()),
        connect_with_retry=AsyncMock(),
    )

    assert events == (["run", "cancelled"] if agentos else [])
