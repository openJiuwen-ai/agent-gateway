# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the host's prewarm triggers, requests and task lifetime together."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.application import single
from agent_gateway.startup.startup_context import StartupContext


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_AGENT_PREWARM", "1")
    monkeypatch.setattr("agent_gateway.common.config.get_config", lambda: {})
    monkeypatch.setattr("agent_gateway.cron.proactive_cron_sync.sync_proactive_tick_job", AsyncMock())
    services = Mock(config_updater=None, stop=AsyncMock())
    services.channel_manager.enabled_channels = ["web"]
    services.client.send_request = AsyncMock(return_value=SimpleNamespace(ok=True))
    monkeypatch.setattr(single, "assemble_services", AsyncMock(return_value=services))
    web = Mock(start=asyncio.Event().wait, wait_ready=AsyncMock(), stop=AsyncMock())
    monkeypatch.setattr(single, "assemble_web", Mock(return_value=(web, asyncio.Event())))
    services.channel_manager.start_dispatch = AsyncMock()
    runtime = Mock(start=AsyncMock(), wait_until_closed=asyncio.Event().wait)
    tui = Mock(protocol_runtime=runtime, stop=AsyncMock())
    monkeypatch.setattr(single, "assemble_tui_acp", AsyncMock(return_value=tui))
    optional = Mock(stop_configuration=AsyncMock(), stop_a2a=AsyncMock(), stop_channels=AsyncMock())
    optional.schedule_initial_configuration.return_value = None
    channels = Mock(return_value=optional)
    monkeypatch.setattr(single, "OptionalChannels", channels)
    monkeypatch.setattr(single, "shutdown_gateway_telemetry", AsyncMock())
    ctx = StartupContext(
        agent_server_url="ws://example/ws", web_host="127.0.0.1", web_port=0, web_path="/ws",
        shutdown_event=asyncio.Event(), config_saved_factory=Mock(), restart_gateway=Mock(),
        process_start_t0=0.0, startup_import_phases=[], preprocessor=Mock(), connect_with_retry=AsyncMock(),
    )
    ctx.shutdown_event.set()
    return SimpleNamespace(
        ctx=ctx, services=services, runtime=runtime, channels=channels,
        saved=ctx.config_saved_factory,
    )


def _prewarm_tasks():
    return {task.get_name(): task for task in asyncio.all_tasks() if task.get_name().startswith("agent-prewarm-")}


def _schedule(factory, name, *, delay_seconds=1.0):
    schedule = factory.call_args.kwargs["schedule_agent_prewarm_sync"]
    schedule(name, delay_seconds=delay_seconds)


async def test_save_and_channel_changes_share_one_debounce_and_read_live_channels(host):
    async def ready():
        _schedule(host.saved, "agent-prewarm-save", delay_seconds=30)
        previous = _prewarm_tasks()["agent-prewarm-save"]
        await asyncio.sleep(0)
        _schedule(host.channels, "agent-prewarm-change", delay_seconds=0)
        host.services.channel_manager.enabled_channels = ["web", "ACP", "tui", "web", "a2a"]
        await asyncio.wait_for(_prewarm_tasks()["agent-prewarm-change"], timeout=2)
        assert previous.done()

    host.runtime.start.side_effect = ready
    await single.run_single(host.ctx)
    send = host.services.client.send_request
    send.assert_awaited_once()
    request = send.await_args.args[0]
    assert request.method == "agent.prewarm.sync" and request.channel == ""
    assert request.request_id.startswith("agent-prewarm-sync-")
    assert request.params == {"enabled_channels": ["tui", "web"]}
    assert not _prewarm_tasks()


async def test_disabled_prewarm_creates_no_tasks(host, monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_AGENT_PREWARM")

    async def ready():
        _schedule(host.saved, "agent-prewarm-save")
        _schedule(host.channels, "agent-prewarm-change")
        assert not _prewarm_tasks()

    host.runtime.start.side_effect = ready
    await single.run_single(host.ctx)
    host.services.client.send_request.assert_not_awaited()


async def test_periodic_sync_survives_failure_and_rechecks_opt_in(host, monkeypatch):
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
    await single.run_single(host.ctx)
    assert not _prewarm_tasks()


async def test_tui_assembly_failure_drains_inflight_save_before_periodic_start(host):
    sending = asyncio.Event()
    events = []

    async def send(request):
        sending.set()
        try:
            await asyncio.Event().wait()
        finally:
            events.append("send.done")

    async def fail_assembly(**kwargs):
        _schedule(host.saved, "agent-prewarm-save", delay_seconds=0)
        await asyncio.wait_for(sending.wait(), timeout=2)
        assert set(_prewarm_tasks()) == {"agent-prewarm-save"}
        raise OSError("TUI assembly failed")

    host.services.client.send_request.side_effect = send
    host.services.stop.side_effect = lambda: events.append("services.stop")
    single.assemble_tui_acp.side_effect = fail_assembly
    with pytest.raises(OSError, match="TUI assembly failed"):
        await single.run_single(host.ctx)
    assert events == ["send.done", "services.stop"]
    assert not _prewarm_tasks()


async def test_startup_failure_drains_both_tasks_before_a2a_stop(host):
    async def fail_start():
        _schedule(host.saved, "agent-prewarm-save", delay_seconds=30)
        await asyncio.sleep(0)
        assert set(_prewarm_tasks()) == {"agent-prewarm-save", "agent-prewarm-periodic-sync"}
        raise OSError("listener failed")

    def check_stopped():
        assert not _prewarm_tasks()

    host.runtime.start.side_effect = fail_start
    host.channels.return_value.stop_a2a.side_effect = check_stopped
    with pytest.raises(OSError, match="listener failed"):
        await single.run_single(host.ctx)
    host.channels.return_value.stop_a2a.assert_awaited_once()
    host.services.client.send_request.assert_not_awaited()
    host.services.stop.assert_awaited_once()
