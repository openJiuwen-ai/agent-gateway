# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise Gateway Web proxy startup and listener reconciliation."""
from asyncio import CancelledError, Event
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.application.optional_channels import OptionalChannels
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


@pytest.mark.parametrize("cancel", [False, True])
async def test_control_reply_keeps_release_binding_when_proxy_disabled(monkeypatch, cancel):
    from agent_gateway.application.web_proxy_mount import WebProxyMount

    async def listen(channel, agent_type, port, host):
        listener = SimpleNamespace(bound_addresses=(), stop=AsyncMock())
        return web_proxy_listen._PortBinding(agent_type, port, listener)

    monkeypatch.setattr(web_proxy_listen, "_start_listener", listen)
    monkeypatch.setattr(config, "get_config", lambda: {})
    monkeypatch.setattr(factory, "load_cron_store_settings", lambda _: SimpleNamespace(endpoints=[]))
    extension = SimpleNamespace(
        resolve_web_endpoint=AsyncMock(return_value="http://upstream/"),
        release_web_endpoint=AsyncMock(),
    )
    methods = {}
    channel = SimpleNamespace(register_method=methods.__setitem__)
    mount = WebProxyMount(
        web_channel=channel, agent_server_ext=extension,
        deployment_profile=SimpleNamespace(agent_client_type="agentos_router"),
    )

    async def reply(ws, req_id, *, ok, payload):
        assert ok and payload["port"] == 19107
        extension.release_web_endpoint.assert_not_awaited()
        await mount.reconcile({"enabled": False})
        assert channel.web_runtime_release is None
        if cancel:
            raise CancelledError

    channel.send_response = reply
    web_proxy_listen.register_3rdagent_web_method(channel)
    try:
        await mount.reconcile({"enabled": True, "advertise_host": "localhost"})
        await channel.web_port_manager.reconcile({"openclaw": 19107})
        ws = SimpleNamespace(path="/ws?token=test")
        request = methods["3rdagent.web"](ws, "1", {"agent_type": "openclaw"}, "s", user_id="alice")
        if cancel:
            with pytest.raises(CancelledError):
                await request
        else:
            await request
        extension.resolve_web_endpoint.assert_awaited_once_with("alice", "openclaw", "http", acquire=True)
        extension.release_web_endpoint.assert_awaited_once_with("alice", "openclaw")
    finally:
        await mount.reconcile({"enabled": False})
