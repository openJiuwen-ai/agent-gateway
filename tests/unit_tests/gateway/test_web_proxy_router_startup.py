# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise Gateway Web proxy startup and listener reconciliation."""
import asyncio
from asyncio import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.application.channel_runtime import LifecycleState
from agent_gateway.application.optional_channels import OptionalChannels
from agent_gateway.application.web_proxy_mount import WebProxyMount
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.channel_manager.protocol.web_proxy import web_proxy_listen
from agent_gateway.common import config
from agent_gateway.extensions.agentos.registry_watcher import service
from agent_gateway.cron import factory


@pytest.mark.asyncio
@pytest.mark.parametrize('router,enabled,resolver,starts', [
    ('adx_router', True, True, False),
    ('agentos_router', True, True, True),
    ('websocket', True, True, False),
    ('agentos_router', False, True, False),
    ('agentos_router', True, False, False),
])
async def test_web_proxy_starts_registry_driven_listeners(monkeypatch, router, enabled, resolver, starts):
    managers = []
    watchers = []
    previous_watcher = SimpleNamespace(stop=AsyncMock())
    previous_manager = SimpleNamespace(close_all=AsyncMock())
    channel = SimpleNamespace(web_registry_watcher=previous_watcher, web_port_manager=previous_manager)
    extension = SimpleNamespace(resolve_web_endpoint=AsyncMock() if resolver else None,
                                release_web_endpoint=AsyncMock(), acquire_web_endpoint=AsyncMock())

    class Manager:
        def __init__(self, web_channel, config):
            assert web_channel is channel
            self.started = False
            self.desired = {}
            managers.append(self)

        def start(self):
            self.started = True

        async def reconcile(self, desired):
            self.desired = desired

    class Watcher:
        def __init__(self, *, etcd_endpoints, on_desired):
            assert etcd_endpoints == ['http://etcd.test:2379']
            self.on_desired = on_desired
            self.enabled = True
            self.started = False
            watchers.append(self)

        async def start(self):
            self.started = True
            await self.on_desired({'registered-agent': 19107})

    monkeypatch.setattr(service, 'RegistryWatcherService', Watcher)
    monkeypatch.setattr(factory, 'load_cron_store_settings',
                        lambda config: SimpleNamespace(endpoints=['http://etcd.test:2379']))
    monkeypatch.setattr(web_proxy_listen, 'WebPortManager', Manager)
    monkeypatch.setattr(config, 'get_config', lambda: {'gateway': {'agent_client': {'type': router}}})
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile
    manager = ChannelManager(SimpleNamespace())
    optional = OptionalChannels(
        channel_manager=manager,
        message_handler=None,
        im_inbound=None,
        im_outbound=None,
        agent_server_ext=extension,
        web_channel=channel,
        initial_channels_conf={},
        homepage_request_dispatched=Event(),
        schedule_agent_prewarm_sync=lambda *args, **kwargs: None,
        log_stage=lambda stage: None,
        deployment_profile=resolve_deployment_profile(),
    )
    optional.install()
    try:
        await manager.set_conf('web_proxy', {'enabled': enabled})
    finally:
        await optional.stop_configuration()
    previous_watcher.stop.assert_awaited_once()
    previous_manager.close_all.assert_awaited_once()
    assert channel.web_proxy_enabled is starts
    assert len(managers) == len(watchers) == int(starts)
    if starts:
        assert managers[0].started and watchers[0].started
        assert managers[0].desired == {'registered-agent': 19107}
        assert channel.web_registry_watcher is watchers[0]
        await watchers[0].on_desired({})
        assert managers[0].desired == {}


@pytest.mark.parametrize('mode', ['reload', 'shutdown', 'listener-failure'])
async def test_watcher_stop_cancellation_drains_web_resources(mode):
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    started, closing, release, closed = Event(), Event(), Event(), Event()
    draining, finish = Event(), Event()

    async def watch(_handler):
        started.set()
        await Event().wait()

    async def close():
        closing.set()
        await release.wait()
        closed.set()

    async def close_ports():
        assert closed.is_set()
        draining.set()
        await finish.wait()

    web = WebChannel(WebChannelConfig(host='127.0.0.1', port=0), RobotMessageRouter())
    mount = WebProxyMount(web_channel=web, agent_server_ext=None, deployment_profile=None)
    web.web_proxy_enabled = True
    web.web_registry_watcher = service.RegistryWatcherService(
        etcd_endpoints=['http://etcd.test:2379'], on_desired=AsyncMock(),
        client=SimpleNamespace(watch_loop=watch, aclose=close),
    )
    web.web_port_manager = SimpleNamespace(close_all=AsyncMock(side_effect=close_ports))
    shutdown = mode != 'reload'
    error = RuntimeError('listener failed') if mode == 'listener-failure' else None
    web._listener = SimpleNamespace(stop=AsyncMock(side_effect=error))
    web._shutdown_all_writers = AsyncMock()
    ws = web.web_proxy_session = SimpleNamespace(closed=False, close=AsyncMock())
    http = web.web_proxy_http_session = SimpleNamespace(closed=False, close=AsyncMock())
    await web.web_registry_watcher.start()
    await asyncio.wait_for(started.wait(), 2)
    task = asyncio.create_task(web.stop() if shutdown else mount.reconcile(None))
    try:
        await asyncio.wait_for(closing.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        await asyncio.wait_for(draining.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and web.web_registry_watcher is None
    web.web_port_manager.close_all.assert_awaited_once()
    if shutdown:
        ws.close.assert_awaited_once()
        http.close.assert_awaited_once()
        web._listener.stop.assert_awaited_once()
        web._shutdown_all_writers.assert_awaited_once()
    else:
        assert mount.runtime.state is LifecycleState.FAILED and mount.runtime.effective is None
        assert not web.web_proxy_enabled
        web._listener.stop.assert_not_awaited()


@pytest.mark.parametrize('stage', ['ports', 'session'])
async def test_watcher_stop_late_cancellation_still_drains_listeners(stage):
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    entered, finish, completed = Event(), Event(), Event()

    async def slow_close():
        entered.set()
        await finish.wait()
        completed.set()

    web = WebChannel(WebChannelConfig(host='127.0.0.1', port=0), RobotMessageRouter())
    if stage == 'ports':
        web.web_registry_watcher = SimpleNamespace(stop=AsyncMock())
    ports = AsyncMock(side_effect=slow_close if stage == 'ports' else None)
    session = AsyncMock(side_effect=slow_close if stage == 'session' else None)
    web.web_port_manager = SimpleNamespace(close_all=ports)
    web.web_proxy_session = SimpleNamespace(closed=False, close=session)
    web._listener = SimpleNamespace(stop=AsyncMock())
    web._shutdown_all_writers = AsyncMock()
    task = asyncio.create_task(web.stop())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
    finally:
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and completed.is_set()
    ports.assert_awaited_once()
    session.assert_awaited_once()
    web._listener.stop.assert_awaited_once()
    web._shutdown_all_writers.assert_awaited_once()


@pytest.mark.parametrize('starting', [False, True], ids=['release', 'rollback'])
async def test_watcher_stop_failure_still_closes_manager(monkeypatch, starting):
    watcher = SimpleNamespace(start=AsyncMock(side_effect=RuntimeError('start failed')),
                              stop=AsyncMock(side_effect=RuntimeError('stop failed')))
    manager = SimpleNamespace(start=Mock(), reconcile=AsyncMock(), close_all=AsyncMock())
    web = SimpleNamespace() if starting else SimpleNamespace(web_registry_watcher=watcher, web_port_manager=manager)
    mount = WebProxyMount(web_channel=web, agent_server_ext=SimpleNamespace(resolve_web_endpoint=AsyncMock()),
                          deployment_profile=SimpleNamespace(agent_client_type='agentos_router'))
    monkeypatch.setattr(config, 'get_config', lambda: {})
    monkeypatch.setattr(factory, 'load_cron_store_settings', lambda cfg: SimpleNamespace(endpoints=[]))
    monkeypatch.setattr(web_proxy_listen, 'WebPortManager', Mock(return_value=manager))
    monkeypatch.setattr(service, 'RegistryWatcherService', Mock(return_value=watcher))
    with pytest.raises(RuntimeError, match='start failed' if starting else 'stop failed'):
        await mount.reconcile({'enabled': True})
    assert mount.runtime.state is LifecycleState.FAILED
    assert not web.web_proxy_enabled and web.web_registry_watcher is None
    assert watcher.start.await_count == int(starting)
    watcher.stop.assert_awaited_once()
    manager.close_all.assert_awaited_once()
