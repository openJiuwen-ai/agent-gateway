# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise shutdown through the service graph and the single-process host."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.application import single
from agent_gateway.application.channel_runtime import ChannelSpec, constant_factory
from agent_gateway.extensions.registry import ExtensionRegistry
from agent_gateway.routing.keys import ChannelKey
from tests.unit_tests.gateway.test_application_assembly_contract import _stub_service_assembly


@pytest.fixture
async def host(monkeypatch, request):
    events = []
    module, profile, ctx, tasks = _stub_service_assembly(monkeypatch, events)
    from agent_gateway.channel_manager.channel_manager import ChannelManager

    def stop(name):
        return AsyncMock(side_effect=lambda: events.append(name))

    ChannelManager.return_value = Mock(start_dispatch=AsyncMock(), stop_dispatch=stop("dispatch.stop"))
    profile = replace(profile, edition=getattr(request, "param", "enterprise"))
    graph = await module.assemble_services(profile, ctx)
    monkeypatch.setattr(ExtensionRegistry, "_instance", graph.extension_registry)
    graph.config_updater = SimpleNamespace(start=AsyncMock(), stop=stop("config.stop"))
    graph.revocation = SimpleNamespace(start=AsyncMock(), stop=stop("revocation.stop"))
    monkeypatch.setattr(single, "assemble_services", AsyncMock(return_value=graph))
    monkeypatch.setattr(single, "_web_tls_contexts", lambda _: (None, None))
    monkeypatch.setattr("agent_gateway.startup.deployment_profile.resolve_deployment_profile", lambda: profile)
    monkeypatch.setattr(single, "_sync_proactive_tick_job", AsyncMock())
    monkeypatch.setattr(single, "_agent_prewarm_enabled", lambda: False)

    async def wait():
        tasks.append(asyncio.current_task())
        await asyncio.Event().wait()

    web = Mock(start=wait, wait_ready=AsyncMock(), stop=stop("web.stop"))
    web.mount_spec = ChannelSpec(
        key=ChannelKey("web", "default"), config={}, factory=constant_factory(web), on_message=AsyncMock(),
    )
    monkeypatch.setattr(single, "assemble_web", Mock(return_value=(web, asyncio.Event())))
    runtime = SimpleNamespace(start=AsyncMock(), wait_until_closed=wait)
    protocol = SimpleNamespace(protocol_runtime=runtime, specs=(), stop=stop("protocol.stop"))
    monkeypatch.setattr(single, "assemble_tui_acp", AsyncMock(return_value=protocol))
    monkeypatch.setattr(single.OptionalChannels, "start_a2a", Mock())
    monkeypatch.setattr(single.OptionalChannels, "install", Mock())
    monkeypatch.setattr(single.OptionalChannels, "schedule_initial_configuration", Mock(return_value=None))
    monkeypatch.setattr(single.OptionalChannels, "stop_configuration", stop("configuration.stop"))
    monkeypatch.setattr(single.OptionalChannels, "stop_a2a", stop("a2a.stop"))
    monkeypatch.setattr(single.OptionalChannels, "stop_channels", stop("channels.stop"))
    monkeypatch.setattr(single, "shutdown_gateway_telemetry", stop("telemetry.stop"))
    ctx.restart_gateway.side_effect = lambda: events.append("restart")
    ctx.shutdown_event.set()
    events.clear()
    try:
        yield SimpleNamespace(ctx=ctx, graph=graph, events=events, tasks=tasks, runtime=runtime, protocol=protocol)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _request_restart(host, *, ready=True):
    host.ctx.shutdown_event.clear()

    def schedule(**kwargs):
        restart = kwargs["restart_request"]
        restart.requested = True
        if ready:
            restart.ready_event.set()
        return Mock()

    host.ctx.config_saved_factory.side_effect = schedule


@pytest.mark.parametrize("host", ["personal", "enterprise"], indirect=True)
async def test_shutdown_reaches_all_stages_in_order(host):
    graph = host.graph
    graph._callback_task = asyncio.create_task(asyncio.Event().wait())
    host.tasks.append(graph._callback_task)
    await single.run_single(host.ctx)
    expected = [
        "config.stop", "configuration.stop", "a2a.stop", "protocol.stop", "web.stop", "channels.stop",
        "revocation.stop", "cron.stop", "dispatch.stop", "health.stop", "forwarding.stop",
        "extensions.shutdown", "registry.close", "registry.reset", "client.disconnect",
    ]
    if graph.deployment_profile.is_enterprise:
        expected.append("storage.teardown")
    assert host.events == [*expected, "telemetry.stop"]
    assert all(task.done() for task in host.tasks)


async def test_service_errors_do_not_skip_later_resources_or_replace_first_error(host, caplog):
    first = OSError("forwarding-private-detail")
    host.graph.message_handler.stop_forwarding.side_effect = first
    host.graph.extension_manager.shutdown_all_extensions.side_effect = ValueError("extension-private-detail")
    host.graph.client.disconnect.side_effect = LookupError()
    with pytest.raises(OSError) as caught:
        await host.graph.stop()
    assert caught.value is first
    host.graph.extension_manager.shutdown_all_extensions.assert_awaited_once()
    host.graph.client.disconnect.assert_awaited_once()
    assert host.events[-3:] == ["registry.close", "registry.reset", "storage.teardown"]
    assert all(task.done() for task in host.tasks)
    assert "forwarding" in caplog.text and "extensions" in caplog.text
    assert "private-detail" not in caplog.text


async def test_synchronous_reset_failure_still_disconnects_and_stops_telemetry(host):
    _request_restart(host)
    ExtensionRegistry.reset_instance.side_effect = ValueError("reset")
    with pytest.raises(ValueError, match="reset"):
        await single.run_single(host.ctx)
    assert host.events[-3:] == ["client.disconnect", "storage.teardown", "telemetry.stop"]
    host.ctx.restart_gateway.assert_not_called()


async def test_tolerated_errors_and_replaced_registry_do_not_veto_restart(host, monkeypatch):
    from agent_gateway.enterprise.user_plane_auth import user_plane_gate
    from agent_gateway.storage_assembly import setup

    _request_restart(host)
    graph = host.graph
    graph.revocation.stop.side_effect = OSError()
    graph._stop_redis = AsyncMock(side_effect=OSError())
    graph.deployment_profile = replace(graph.deployment_profile, client_mode="runtime")
    gate = AsyncMock(side_effect=OSError())
    monkeypatch.setattr(user_plane_gate, "close_user_plane_gate", gate)
    setup.teardown_gateway_storage_repositories.side_effect = OSError()
    graph.extension_registry.aclose.side_effect = lambda: setattr(ExtensionRegistry, "_instance", object())
    await single.run_single(host.ctx)
    gate.assert_awaited_once()
    graph._stop_redis.assert_awaited_once_with()
    ExtensionRegistry.reset_instance.assert_not_called()
    setup.teardown_gateway_storage_repositories.assert_awaited_once_with(graph.storage_ctx)
    assert host.events[-2:] == ["telemetry.stop", "restart"]
    assert all(task.done() for task in host.tasks)


async def test_missing_final_profile_is_inside_shutdown_boundary(host):
    host.graph.deployment_profile = None
    with pytest.raises(RuntimeError, match="not finalized"):
        await single.run_single(host.ctx)
    single.assemble_web.assert_not_called()
    assert host.events[0] == "config.stop"
    assert host.events[-2:] == ["storage.teardown", "telemetry.stop"]


async def test_startup_error_survives_config_and_telemetry_failures(host):
    original = OSError("revocation startup")

    async def fail_start():
        raise original

    host.graph.revocation.start.side_effect = fail_start
    host.graph.config_updater.stop.side_effect = ValueError("config")
    single.shutdown_gateway_telemetry.side_effect = LookupError()
    with pytest.raises(OSError) as caught:
        await single.run_single(host.ctx)
    assert caught.value is original
    assert caught.traceback[-1].name == "fail_start"
    single.assemble_web.assert_not_called()
    host.graph.client.disconnect.assert_awaited_once()
    single.shutdown_gateway_telemetry.assert_awaited_once()
    host.ctx.restart_gateway.assert_not_called()


async def test_web_start_error_survives_repeated_cancellation_during_rollback(host):
    entered, release = asyncio.Event(), asyncio.Event()
    web, _ = single.assemble_web.return_value
    original = OSError("updater startup")
    host.graph.config_updater.start.side_effect = original

    async def stop_web():
        entered.set()
        await release.wait()
        host.events.append("web.drained")

    web.stop.side_effect = stop_web
    task = asyncio.create_task(single.run_single(host.ctx))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        for reason in ("first", "second"):
            task.cancel(reason)
            await asyncio.sleep(0)
            assert not task.done()
        release.set()
        with pytest.raises(OSError) as caught:
            await task
        assert caught.value is original
        web.stop.assert_awaited_once()
        assert host.events[:2] == ["web.drained", "config.stop"]
        assert host.events[-1] == "telemetry.stop"
        assert all(worker.done() for worker in host.tasks)
        single.assemble_tui_acp.assert_not_called()
        host.ctx.restart_gateway.assert_not_called()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_host_retains_first_error_across_both_layers(host, caplog):
    _request_restart(host)
    first = ValueError("config-private-detail")
    single.OptionalChannels.stop_configuration.side_effect = first
    host.graph.message_handler.stop_forwarding.side_effect = OSError()
    with caplog.at_level("INFO", logger="gateway"), pytest.raises(ValueError) as caught:
        await single.run_single(host.ctx)
    assert caught.value is first
    assert host.events[1:5] == ["a2a.stop", "protocol.stop", "web.stop", "channels.stop"]
    assert host.events[-2:] == ["storage.teardown", "telemetry.stop"]
    assert "private-detail" not in caplog.text and "Gateway stopped" not in caplog.text
    host.ctx.restart_gateway.assert_not_called()


@pytest.mark.parametrize("path", ["service", "host", "startup-error"])
async def test_repeated_cancellation_joins_one_shutdown(host, path):
    entered, release = asyncio.Event(), asyncio.Event()
    original = OSError("startup")

    async def block():
        entered.set()
        await release.wait()
        raise ValueError("late failure")

    if path == "startup-error":
        host.graph.revocation.start.side_effect = original
    host.graph.message_handler.stop_forwarding.side_effect = block
    host.graph._stop_redis = AsyncMock()
    task = asyncio.create_task(host.graph.stop() if path == "service" else single.run_single(host.ctx))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        for reason in ("first", "second"):
            task.cancel(reason)
            await asyncio.sleep(0)
            assert not task.done()
        release.set()
        with pytest.raises(OSError if path == "startup-error" else asyncio.CancelledError) as caught:
            await task
        if path == "startup-error":
            assert caught.value is original
        else:
            assert caught.value.args == ("first",)
        host.graph.message_handler.stop_forwarding.assert_awaited_once()
        host.graph.client.disconnect.assert_awaited_once()
        host.graph._stop_redis.assert_awaited_once_with()
        assert all(t.done() for t in host.tasks)
        if path != "service":
            single.shutdown_gateway_telemetry.assert_awaited_once()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_running_cancellation_is_a_normal_exit(host):
    host.ctx.shutdown_event.clear()
    listening = asyncio.Event()
    host.runtime.start.side_effect = listening.set
    task = asyncio.create_task(single.run_single(host.ctx))
    await asyncio.wait_for(listening.wait(), 2)
    task.cancel()
    await task
    assert host.events[-1] == "telemetry.stop"
    assert all(t.done() for t in host.tasks)


async def test_unexpected_step_cancellation_wins_over_cleanup_failure(host):
    _request_restart(host)
    host.graph.config_updater.stop.side_effect = OSError()
    host.graph.cron_scheduler.stop.side_effect = asyncio.CancelledError("step")
    with pytest.raises(asyncio.CancelledError, match="step"):
        await single.run_single(host.ctx)
    assert host.events[-2:] == ["storage.teardown", "telemetry.stop"]
    host.ctx.restart_gateway.assert_not_called()


@pytest.mark.parametrize("restart", [False, True])
async def test_protocol_wait_error_is_not_raised_twice(host, restart):
    host.ctx.shutdown_event.clear()
    failure = OSError("listener failed")
    host.runtime.wait_until_closed = AsyncMock(side_effect=failure)
    if restart:
        _request_restart(host, ready=False)
        await single.run_single(host.ctx)
        assert host.events[-2:] == ["telemetry.stop", "restart"]
        host.ctx.restart_gateway.assert_called_once_with()
    else:
        with pytest.raises(OSError) as caught:
            await single.run_single(host.ctx)
        assert caught.value is failure
        assert host.events[-1] == "telemetry.stop"
    assert host.events.count("web.stop") == 1
    assert all(t.done() for t in host.tasks)


@pytest.mark.parametrize("failure", ["wait", "during-configuration", "stop"])
async def test_new_protocol_error_prevents_restart(host, failure):
    _request_restart(host)
    if failure == "wait":
        async def fail_on_cancel():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise OSError("new failure") from None

        host.runtime.wait_until_closed = fail_on_cancel
    elif failure == "during-configuration":
        stopping, failed = asyncio.Event(), asyncio.Event()

        async def stop_configuration():
            stopping.set()
            await asyncio.wait_for(failed.wait(), 2)

        async def fail_during_shutdown():
            await stopping.wait()
            failed.set()
            raise OSError("new failure")

        single.OptionalChannels.stop_configuration.side_effect = stop_configuration
        host.runtime.wait_until_closed = fail_during_shutdown
    else:
        host.protocol.stop.side_effect = OSError("new failure")
    with pytest.raises(OSError, match="new failure"):
        await single.run_single(host.ctx)
    assert "web.stop" in host.events
    assert host.events[-1] == "telemetry.stop"
    host.ctx.restart_gateway.assert_not_called()


@pytest.mark.parametrize("when", ["same-turn", "during-cleanup"])
async def test_shutdown_request_wins_over_restart(host, when):
    _request_restart(host)
    if when == "same-turn":
        host.ctx.shutdown_event.set()
    else:
        host.graph.config_updater.stop.side_effect = host.ctx.shutdown_event.set
    await single.run_single(host.ctx)
    assert host.events[-1] == "telemetry.stop"
    host.ctx.restart_gateway.assert_not_called()


@pytest.mark.parametrize("failed", [False, True])
async def test_cancellation_while_joining_event_waiters_preserves_service_failure(failed):
    stopping, release = asyncio.Event(), asyncio.Event()
    failure = OSError("service failed")

    class SlowShutdownEvent(asyncio.Event):
        async def wait(self):
            try:
                await super().wait()
            finally:
                stopping.set()
                await release.wait()

    async def serve():
        if failed:
            raise failure

    service = asyncio.create_task(serve())
    restart = single.GatewayRestartRequest(requested=not failed)
    waiter = asyncio.create_task(single._wait_for_gateway_tasks_or_restart([service], restart, SlowShutdownEvent()))
    try:
        await asyncio.wait_for(stopping.wait(), 2)
        waiter.cancel()
        release.set()
        with pytest.raises(OSError if failed else asyncio.CancelledError) as caught:
            await waiter
        if failed:
            assert caught.value is failure
        assert not any(t.get_name() in {"gateway-restart", "gateway-shutdown"} for t in asyncio.all_tasks())
    finally:
        release.set()
        waiter.cancel()
        await asyncio.gather(waiter, service, return_exceptions=True)
