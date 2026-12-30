# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Behavior contracts for the single-process optional-channel owner."""

from __future__ import annotations

import asyncio
import importlib
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.routing.keys import ChannelKey


def _owner(manager=None, homepage=None, initial=None, web_channel=None):
    from agent_gateway.application.optional_channels import OptionalChannels
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    manager = manager if manager is not None else ChannelManager(SimpleNamespace())
    owner = OptionalChannels(
        channel_manager=manager,
        message_handler=SimpleNamespace(handle_persistent_welink_event=AsyncMock()),
        im_inbound=object(),
        im_outbound=object(),
        agent_server_ext=SimpleNamespace(set_key_issuer=Mock()),
        web_channel=web_channel if web_channel is not None else SimpleNamespace(),
        initial_channels_conf=initial or {},
        homepage_request_dispatched=homepage or asyncio.Event(),
        schedule_agent_prewarm_sync=Mock(),
        log_stage=Mock(),
        deployment_profile=resolve_deployment_profile(),
    )
    owner.install()
    return owner, manager


async def _close(owner):
    await owner.stop_configuration()
    await owner.stop_a2a()
    await owner.stop_channels()


def _telegram(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.telegram.telegram_connect')
    instances = []

    class Channel:
        channel_id = 'telegram'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.started = asyncio.Event()
            self.cancelled = asyncio.Event()
            self.stop = AsyncMock()
            self.on_message = Mock()
            instances.append(self)

        async def start(self):
            self.started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled.set()

    monkeypatch.setattr(module, 'TelegramChannel', Channel)
    return instances


def _dingtalk(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')
    instances = []

    class Channel:
        channel_id = 'dingtalk'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            # 与真实通道一致：默认应用 app_id 固定为 default，非默认才用 client_id。
            self.app_id = 'default' if config.is_default else config.client_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'DingTalkChannel', Channel)
    return instances


async def test_disabled_placeholder_channels_do_not_import_their_sdks(monkeypatch):
    from agent_gateway.application import optional_channels

    prepare = AsyncMock(side_effect=AssertionError('Disabled channel imported an SDK'))
    monkeypatch.setattr(optional_channels, '_prepare_channel_module', prepare)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=Mock())
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock())
    try:
        await manager.set_conf('feishu', {'apps': [{'enabled': False}]})
        await manager.set_conf('feishu_enterprise', {'bot': {'enabled': False}})
        await manager.set_conf('xiaoyi', {'apps': [{'enabled': False}]})
        prepare.assert_not_awaited()
        assert not manager.get_channels_by_id('feishu')
    finally:
        await _close(owner)


async def test_optional_import_keeps_loop_responsive_and_joins_on_cancel(monkeypatch):
    import threading
    from agent_gateway.application import optional_channels

    entered, release = threading.Event(), threading.Event()

    def load(name):
        entered.set()
        assert release.wait(10)
        return object()

    monkeypatch.setattr(optional_channels, 'import_module', load)
    task = asyncio.create_task(optional_channels._prepare_channel_module('slow-fixture'))
    while not entered.is_set():
        await asyncio.sleep(0.001)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize('late_error', [False, True])
async def test_optional_import_repeated_cancel_waits_before_feishu_cleanup(monkeypatch, late_error):
    import threading
    from agent_gateway.application import optional_channels

    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    events = []
    loop_error = Mock(wraps=loop.call_exception_handler)
    monkeypatch.setattr(loop, 'call_exception_handler', loop_error)

    def load(name):
        events.append('import')
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        events.append('finished')
        if late_error:
            raise ImportError('late failure')
        return object()

    monkeypatch.setattr(optional_channels, 'import_module', load)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=lambda family: events.append(family))
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock())
    app = {'enabled': True, 'app_id': 'app', 'app_secret': 'test-secret'}
    save = asyncio.create_task(manager.set_conf('feishu', {'apps': [app]}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        save.cancel('first')
        await asyncio.sleep(0)
        save.cancel('second')
        done, _ = await asyncio.wait({save}, timeout=0.05)
        assert not done
        assert events == ['import']
        release.set()
        with pytest.raises(asyncio.CancelledError, match='first'):
            await save
        assert events == ['import', 'finished', 'feishu']
        loop_error.assert_not_called()
        saved, = manager.get_conf('feishu')['apps']
        assert app.items() <= saved.items()
        assert not manager.get_channels_by_id('feishu')
    finally:
        release.set()
        await asyncio.gather(save, return_exceptions=True)
        await _close(owner)


async def test_optional_import_propagates_uncancelled_failure(monkeypatch):
    from agent_gateway.application import optional_channels

    error = ImportError('missing dependency')
    monkeypatch.setattr(optional_channels, 'import_module', Mock(side_effect=error))
    with pytest.raises(ImportError) as caught:
        await optional_channels._prepare_channel_module('missing-fixture')
    assert caught.value is error


def test_import_keeps_optional_sdks_and_entrypoint_unloaded(tmp_path):
    env = os.environ.copy()
    for key in ('JIUWENSWARM_HOME', 'JIUWENSWARM_DATA_DIR', 'AGENTOS_GATEWAY_LOG_DIR'):
        env[key] = str(tmp_path / key)
    result = subprocess.run(
        [sys.executable, '-c', '''
import importlib, os, sys
from pathlib import Path
importlib.import_module('agent_gateway.application.optional_channels')
for module in ('agent_gateway.app_gateway', 'telegram', 'discord', 'slack_bolt', 'asyncssh', 'lark_oapi', 'dingtalk_stream'):
    assert module not in sys.modules, module
for key in ('JIUWENSWARM_HOME', 'JIUWENSWARM_DATA_DIR', 'AGENTOS_GATEWAY_LOG_DIR'):
    assert not Path(os.environ[key]).exists(), key
'''], env=env, capture_output=True, text=True, timeout=25,
    )
    assert result.returncode == 0, result.stderr


def test_channel_package_import_keeps_optional_sdks_unloaded(tmp_path):
    env = os.environ.copy()
    for key in ('JIUWENSWARM_HOME', 'JIUWENSWARM_DATA_DIR', 'AGENTOS_GATEWAY_LOG_DIR'):
        env[key] = str(tmp_path / key)
    result = subprocess.run(
        [sys.executable, '-c', '''
import importlib, sys
importlib.import_module('agent_gateway.channel_manager')
for module in ('telegram', 'discord', 'slack_bolt', 'dingtalk_stream', 'wecom_aibot_sdk', 'lark_oapi'):
    assert module not in sys.modules, module
'''], env=env, capture_output=True, text=True, timeout=25,
    )
    assert result.returncode == 0, result.stderr


async def test_configuration_enable_unchanged_update_disable_owns_one_instance(monkeypatch):
    instances = _telegram(monkeypatch)
    owner, manager = _owner()
    try:
        first = {'enabled': True, 'bot_token': 'test-token-one'}
        await manager.set_conf('telegram', first)
        await instances[0].started.wait()
        await manager.set_conf('telegram', first)
        assert len(instances) == 1
        await manager.set_conf('telegram', {'enabled': True, 'bot_token': 'test-token-two'})
        await instances[1].started.wait()
        assert len(instances) == 2
        instances[0].stop.assert_awaited_once()
        assert instances[0].cancelled.is_set()
        await manager.set_conf('telegram', {'enabled': False})
        instances[1].stop.assert_awaited_once()
        assert instances[1].cancelled.is_set()
        assert manager.get_channel('telegram') is None
    finally:
        await _close(owner)


@pytest.mark.parametrize('disable', [True, False], ids=['disable', 'replace'])
async def test_cancelled_reload_finishes_stop_before_reusing_same_key(monkeypatch, disable):
    from agent_gateway.application.channel_runtime import LifecycleState

    instances = _telegram(monkeypatch)
    owner, manager = _owner()
    key = ChannelKey('telegram', 'default')
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stop():
        entered.set()
        await release.wait()
        finished.set()

    replacement = {'enabled': True, 'bot_token': 'second'}
    published = {'enabled': False} if disable else replacement
    saving = None
    try:
        await manager.set_conf('telegram', {'enabled': True, 'bot_token': 'first'})
        previous = owner._runtimes[key]
        await asyncio.wait_for(instances[0].started.wait(), 2)
        instances[0].stop.side_effect = stop
        saving = asyncio.create_task(manager.set_conf('telegram', published))
        await asyncio.wait_for(entered.wait(), 2)
        saving.cancel()
        await asyncio.sleep(0)
        saving.cancel()
        await asyncio.sleep(0)
        assert not saving.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await saving
        assert finished.is_set()
        instances[0].stop.assert_awaited_once()
        assert previous.state is LifecycleState.STOPPED
        assert manager.get_by_key(key) is None
        assert manager.get_conf('telegram') == published

        await manager.set_conf('telegram', replacement)
        assert len(instances) == 2
        assert manager.get_by_key(key) is instances[1]
        await asyncio.wait_for(instances[1].started.wait(), 2)
    finally:
        release.set()
        if saving is not None:
            await asyncio.gather(saving, return_exceptions=True)
        await _close(owner)


async def test_retry_cancelled_replacement_applies_remaining_families_without_restarting_siblings(monkeypatch):
    instances = _dingtalk(monkeypatch)
    telegram = _telegram(monkeypatch)
    owner, manager = _owner()
    default = {'enabled': True, 'client_id': 'ordinary', 'client_secret': 'old'}
    sibling = {'enabled': True, 'client_id': 'other', 'client_secret': 's', 'persistent_agent_id': 'p'}
    updated = {
        'dingtalk': {'apps': [{**default, 'client_secret': 'new'}, sibling]},
        'telegram': {'enabled': True, 'bot_token': 'second'},
    }
    try:
        await manager.set_conf('dingtalk', {'apps': [default, sibling]})
        await asyncio.wait_for(asyncio.gather(*(ch.started.wait() for ch in instances)), 2)
        old = manager.get_by_key(ChannelKey('dingtalk', 'default'))
        keep = manager.get_by_key(ChannelKey('dingtalk', 'other'))
        old.stop.side_effect = asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await manager.set_config(updated)
        assert not telegram

        await manager.set_config(updated)
        assert manager.get_by_key(ChannelKey('dingtalk', 'default')).config.client_secret == 'new'
        assert manager.get_by_key(ChannelKey('dingtalk', 'other')) is keep
        keep.stop.assert_not_awaited()
        assert len(telegram) == 1
        assert manager.get_by_key(ChannelKey('telegram', 'default')) is telegram[0]
    finally:
        await _close(owner)


async def test_cancel_during_start_task_exit_still_joins_before_stop():
    from agent_gateway.application.channel_runtime import ChannelSpec, constant_factory

    owner, manager = _owner()
    key = ChannelKey('telegram', 'default')
    started, exiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    events = []

    async def start():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            exiting.set()
            await release.wait()
            events.append('exited')

    channel = SimpleNamespace(
        channel_id='telegram', on_message=Mock(), start=start,
        stop=AsyncMock(side_effect=lambda: events.append('stopped')),
    )
    await owner.mount_runtime(ChannelSpec(key, {}, constant_factory(channel)))
    await asyncio.wait_for(started.wait(), 2)
    stopping = asyncio.create_task(owner.unmount_runtime(key))
    try:
        await asyncio.wait_for(exiting.wait(), 2)
        stopping.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await stopping
        assert events == ['exited', 'stopped']
        assert manager.get_by_key(key) is None
    finally:
        release.set()
        await asyncio.gather(stopping, return_exceptions=True)
        await _close(owner)


@pytest.mark.parametrize('replace', [False, True])
async def test_cancelled_stop_hook_releases_only_its_own_registration(replace):
    from agent_gateway.application.channel_runtime import ChannelSpec, LifecycleState, constant_factory

    owner, manager = _owner()
    key = ChannelKey('telegram', 'default')
    old = SimpleNamespace(channel_id='telegram', on_message=Mock())
    replacement = SimpleNamespace(channel_id='telegram')
    cleanup = Mock()
    owner._runtime_cleanup_hooks['telegram'] = cleanup

    async def stop(rt):
        if replace:
            manager.unregister_channel(key)
            manager.register_external_channel(key, replacement)
        raise asyncio.CancelledError

    rt = await owner.mount_runtime(ChannelSpec(
        key, {}, constant_factory(old), on_start=AsyncMock(), on_stop=stop,
    ))
    try:
        with pytest.raises(asyncio.CancelledError):
            await owner.unmount_runtime(key)
        await owner.unmount_runtime(key)
        assert manager.get_by_key(key) is (replacement if replace else None)
        assert rt.state is LifecycleState.STOPPED
        cleanup.assert_called_once_with(rt)
    finally:
        await _close(owner)


async def test_unmount_cancels_queued_start_before_yielding():
    from agent_gateway.application.channel_runtime import ChannelSpec, constant_factory

    owner, manager = _owner()
    key = ChannelKey('telegram', 'default')
    channel = SimpleNamespace(channel_id='telegram', on_message=Mock(), start=AsyncMock(), stop=AsyncMock())
    try:
        await owner.mount_runtime(ChannelSpec(key, {}, constant_factory(channel)))
        await owner.unmount_runtime(key)
        channel.start.assert_not_awaited()
        channel.stop.assert_awaited_once()
        assert manager.get_by_key(key) is None
    finally:
        await _close(owner)


async def test_failed_channel_save_does_not_drop_another_active_channel(monkeypatch):
    from agent_gateway.application import optional_channels

    entered, release = asyncio.Event(), asyncio.Event()

    async def fail_discord(section):
        entered.set()
        await release.wait()
        raise ValueError('discord unavailable')

    monkeypatch.setattr(optional_channels, '_create_discord', fail_discord)
    instances = _telegram(monkeypatch)
    owner, manager = _owner()
    conf = {'enabled': True, 'bot_token': 'test-token'}
    saving = asyncio.create_task(manager.set_conf('discord', conf))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        await asyncio.wait_for(manager.set_conf('telegram', conf), timeout=2)
        await asyncio.wait_for(instances[0].started.wait(), timeout=2)
        release.set()
        with pytest.raises(ValueError, match='discord unavailable'):
            await saving
        assert manager.get_conf_section('discord') is None
        assert manager.get_conf_section('telegram') == conf
        assert ChannelKey('discord', 'default') in owner._runtimes
        await manager.set_conf('slack', {'enabled': False})
        assert manager.get_channel('telegram') is instances[0]
        instances[0].stop.assert_not_awaited()
        assert ChannelKey('discord', 'default') not in owner._runtimes
    finally:
        release.set()
        await asyncio.gather(saving, return_exceptions=True)
        await _close(owner)


async def test_initial_configuration_waits_for_homepage_and_preserves_delay(monkeypatch):
    from agent_gateway.application import optional_channels as module

    gate = asyncio.Event()
    owner, manager = _owner(None, gate, {'telegram': {'enabled': False}})
    manager.set_conf = AsyncMock(wraps=manager.set_conf)
    original_sleep = asyncio.sleep
    delays = []

    async def sleep(delay):
        delays.append(delay)
        await original_sleep(0)

    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(
        create_task=asyncio.create_task, wait_for=asyncio.wait_for,
        sleep=sleep, TimeoutError=asyncio.TimeoutError,
    ))
    task = owner.schedule_initial_configuration()
    assert owner.schedule_initial_configuration() is task
    await original_sleep(0)
    assert manager.get_conf('telegram') == {}
    gate.set()
    await task
    assert manager.get_conf('telegram') == {'enabled': False}
    manager.set_conf.assert_not_awaited()
    assert delays == [0.75]
    owner._log_stage.assert_any_call('channel_configuration_applied')
    monkeypatch.setattr(module, 'asyncio', asyncio)
    await _close(owner)


async def test_initial_configuration_headless_timeout_still_applies(monkeypatch):
    from agent_gateway.application import optional_channels as module

    owner, manager = _owner(None, initial={'telegram': {'enabled': False}})
    timeouts = []

    async def timeout(awaitable, timeout):
        timeouts.append(timeout)
        awaitable.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(
        create_task=asyncio.create_task, wait_for=timeout,
        sleep=AsyncMock(), TimeoutError=asyncio.TimeoutError,
    ))
    await owner.schedule_initial_configuration()
    assert timeouts == [5.0]
    assert manager.get_conf('telegram') == {'enabled': False}
    monkeypatch.setattr(module, 'asyncio', asyncio)
    await _close(owner)


async def test_initial_failure_resets_snapshot_and_does_not_skip_other_channels(monkeypatch):
    from agent_gateway.application import optional_channels as module

    owner, manager = _owner(None, initial={
        'telegram': {'enabled': True, 'bot_token': 'tok'},
        'discord': {'enabled': False},
    })
    owner._homepage_request_dispatched.set()

    def fail_telegram(section):
        if section:
            raise RuntimeError('SDK unavailable')
        return {}

    owner._spec_builders['telegram'] = Mock(side_effect=fail_telegram)
    retries = Mock()
    monkeypatch.setattr(owner, '_schedule_channel_config_retry', retries)
    await owner.schedule_initial_configuration()

    assert manager.get_conf('telegram') == {}
    assert owner._last_channels_conf['telegram'] == {}
    assert manager.get_conf('discord') == {'enabled': False}
    assert manager.get_conf_revision('telegram') == 2
    retries.assert_called_once_with(
        'telegram', {'enabled': True, 'bot_token': 'tok'}, expected_revision=2,
    )
    await _close(owner)


async def test_initial_snapshot_does_not_overwrite_user_write_before_mount():
    owner, manager = _owner(None, initial={'telegram': {'enabled': True, 'bot_token': 'old'}})
    owner._homepage_request_dispatched.set()
    await manager.set_conf('telegram', {'enabled': False})
    await owner.schedule_initial_configuration()
    assert manager.get_conf('telegram') == {'enabled': False}
    await _close(owner)


async def test_set_config_during_initial_window_skips_only_written_families():
    owner, manager = _owner(None, initial={
        'telegram': {'enabled': True, 'bot_token': 'stale'},
        'discord': {'enabled': False},
    })
    owner._homepage_request_dispatched.set()
    # 整体替换只把 telegram 写入新配置；telegram revision 递增，未写入的 discord 保持 0。
    await manager.set_config({'telegram': {'enabled': False}})
    await owner.schedule_initial_configuration()
    assert manager.get_conf('telegram') == {'enabled': False}
    assert manager.get_conf('discord') == {'enabled': False}
    await _close(owner)


async def test_initial_apply_failure_does_not_reset_concurrent_user_write(monkeypatch):
    owner, manager = _owner(None, initial={'telegram': {'enabled': True, 'bot_token': 'old'}})
    owner._homepage_request_dispatched.set()
    applying = asyncio.Event()
    release_apply = asyncio.Event()
    calls = 0

    async def apply_once(*, force=False):
        nonlocal calls
        calls += 1
        if calls == 1:
            applying.set()
            await release_apply.wait()
            raise RuntimeError('SDK unavailable')

    owner._family_appliers['telegram'] = apply_once
    retries = Mock()
    monkeypatch.setattr(owner, '_schedule_channel_config_retry', retries)
    task = owner.schedule_initial_configuration()
    await applying.wait()
    await manager.set_conf('telegram', {'enabled': False})
    release_apply.set()
    await task

    assert manager.get_conf('telegram') == {'enabled': False}
    assert owner._last_channels_conf['telegram'] == {'enabled': False}
    retries.assert_not_called()
    await _close(owner)


async def test_retry_does_not_reset_user_write_made_during_retry_apply(monkeypatch):
    from agent_gateway.application import optional_channels as module

    owner, manager = _owner()
    applying = asyncio.Event()
    release_apply = asyncio.Event()
    retry_calls = 0

    async def apply(*, force=False):
        nonlocal retry_calls
        if force:
            retry_calls += 1
            applying.set()
            await release_apply.wait()
            raise RuntimeError('still failing')

    owner._family_appliers['telegram'] = apply
    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(create_task=asyncio.create_task, sleep=AsyncMock()))
    owner._schedule_channel_config_retry('telegram', {'enabled': True}, expected_revision=0)
    await applying.wait()
    await manager.set_conf('telegram', {'enabled': False})
    release_apply.set()
    await asyncio.gather(*tuple(owner._channel_retry_tasks))

    assert retry_calls == 1
    assert manager.get_conf('telegram') == {'enabled': False}
    assert owner._last_channels_conf['telegram'] == {'enabled': False}
    monkeypatch.setattr(module, 'asyncio', asyncio)
    await _close(owner)


async def test_old_retry_cannot_resurrect_a_disabled_channel(monkeypatch):
    from agent_gateway.application import optional_channels as module

    instances = _telegram(monkeypatch)
    owner, manager = _owner()
    sleeping = asyncio.Event()
    resume = asyncio.Event()

    async def sleep(delay):
        assert delay == 2.0
        sleeping.set()
        await resume.wait()

    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(create_task=asyncio.create_task, sleep=sleep))
    owner._schedule_channel_config_retry('telegram', {'enabled': True, 'bot_token': 'test-token'}, expected_revision=0)
    await sleeping.wait()
    await manager.set_conf('telegram', {'enabled': False})
    resume.set()
    await asyncio.gather(*tuple(owner._channel_retry_tasks))
    assert instances == []
    assert manager.get_conf('telegram') == {'enabled': False}
    monkeypatch.setattr(module, 'asyncio', asyncio)
    await _close(owner)


async def test_retry_failure_resets_then_backs_off_until_success(monkeypatch):
    from agent_gateway.application import optional_channels as module

    owner, manager = _owner()
    committed = []
    real_commit = manager.commit_conf_snapshot

    def commit(sections):
        committed.append(sections)
        return real_commit(sections)

    monkeypatch.setattr(manager, 'commit_conf_snapshot', commit)
    applies = []

    async def apply_once_failing(*, force=False):
        applies.append(force)
        if len(applies) == 1:
            raise RuntimeError('transient SDK error')

    owner._family_appliers['telegram'] = apply_once_failing
    delays = []
    real_sleep = asyncio.sleep

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(create_task=asyncio.create_task, sleep=sleep))
    owner._schedule_channel_config_retry('telegram', {'enabled': False}, expected_revision=0)
    await asyncio.gather(*tuple(owner._channel_retry_tasks))
    assert committed == [{'telegram': {'enabled': False}}, {'telegram': {}}, {'telegram': {'enabled': False}}]
    assert applies == [True, False, True]
    assert delays == [2.0, 4.0]
    assert manager.get_conf('telegram') == {'enabled': False}
    monkeypatch.setattr(module, 'asyncio', asyncio)
    await _close(owner)


async def test_shutdown_cancels_configuration_and_joins_background_stop(monkeypatch):
    from agent_gateway.application.channel_runtime import ChannelSpec, constant_factory

    owner, manager = _owner()
    task = owner.schedule_initial_configuration()
    owner._schedule_channel_config_retry('example', {'enabled': True}, expected_revision=0)
    started = asyncio.Event()
    finished = asyncio.Event()

    async def run():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    key = ChannelKey('temporary', 'default')
    channel = SimpleNamespace(channel_id='temporary', on_message=Mock(), start=run, stop=AsyncMock())
    await owner.mount_runtime(ChannelSpec(key, {}, constant_factory(channel)))
    await started.wait()
    await owner.unmount_runtime(key, background_wait=True)
    assert manager.get_by_key(key) is None
    await owner.stop_configuration()
    await owner.stop_a2a()
    await owner.stop_channels()
    assert task.done()
    assert not owner._channel_retry_tasks
    assert not owner._background_stop_tasks
    assert finished.is_set()
    channel.stop.assert_awaited_once()


async def test_stop_channels_uses_runtime_records_and_declared_family_stop_order():
    from agent_gateway.application.channel_runtime import ChannelRuntime
    from agent_gateway.routing.keys import ChannelKey

    owner, manager = _owner()
    manager.pop_channels_by_id = Mock(side_effect=AssertionError('legacy pop stop path used'))
    events = []
    owner._welink_runtime_instance = SimpleNamespace(
        stop=AsyncMock(side_effect=lambda: events.append('reader.stop')),
    )
    instance = SimpleNamespace(
        channel_id='welink', on_message=Mock(),
        stop=AsyncMock(side_effect=lambda: events.append('instance.stop')),
    )
    key = ChannelKey('welink', 'default')
    owner._runtimes[key] = ChannelRuntime(
        key=key, descriptor=None, desired={}, channel=instance, start_task=None,
    )
    orphan = SimpleNamespace(channel_id='feishu', stop=AsyncMock(), start_task=None)
    manager.register_external_channel(ChannelKey('feishu', 'orphan'), orphan)

    await owner.stop_channels()

    assert events == ['reader.stop', 'instance.stop']
    assert owner._runtimes == {}
    manager.pop_channels_by_id.assert_not_called()
    orphan.stop.assert_not_awaited()
    await _close(owner)


async def test_web_proxy_mount_tracks_lifecycle_record_without_channel_registration(monkeypatch):
    from dataclasses import replace

    from agent_gateway.application.channel_runtime import LifecycleState
    from agent_gateway.application.web_proxy_mount import WebProxyMount
    from agent_gateway.channel_manager.protocol.web_proxy import web_proxy_listen
    from agent_gateway.common import config
    from agent_gateway.extensions.agentos.registry_watcher import service
    from agent_gateway.routing.keys import ChannelKey
    from agent_gateway.cron import factory
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    monkeypatch.setattr(config, 'get_config', lambda: {})
    monkeypatch.setattr(factory, 'load_cron_store_settings',
                       lambda cfg: SimpleNamespace(endpoints=['http://etcd:2379']))

    class Manager:
        def __init__(self, channel, cfg):
            self.closed = 0

        def start(self):
            pass

        async def reconcile(self, desired):
            pass

        async def close_all(self):
            self.closed += 1

    class Watcher:
        def __init__(self, *, etcd_endpoints, on_desired):
            self.enabled = True

        async def start(self):
            pass

        async def stop(self):
            pass

    monkeypatch.setattr(web_proxy_listen, 'WebPortManager', Manager)
    monkeypatch.setattr(service, 'RegistryWatcherService', Watcher)
    profile = replace(resolve_deployment_profile(), agent_client_type='agentos_router')
    web = SimpleNamespace()
    mount = WebProxyMount(
        web_channel=web,
        agent_server_ext=SimpleNamespace(resolve_web_endpoint=AsyncMock()),
        deployment_profile=profile,
    )
    key = ChannelKey('web_proxy', 'default')

    await mount.reconcile({'enabled': False})
    assert mount.runtime.state is LifecycleState.STOPPED and mount.runtime.effective == {'enabled': False}
    await mount.reconcile({'listen_host': '127.0.0.1'})
    assert mount.runtime.state is LifecycleState.STOPPED
    assert web.web_proxy_enabled is False
    await mount.reconcile({'enabled': True})
    assert mount.runtime.state is LifecycleState.RUNNING and web.web_proxy_enabled is True
    assert mount.runtime.key == key
    assert ChannelManager(SimpleNamespace()).get_by_key(key) is None
    await mount._release()


async def test_dingtalk_shutdown_waits_for_start_task_before_stop(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')
    events = []
    started = asyncio.Event()

    class Config:
        @classmethod
        def model_validate(cls, settings):
            return SimpleNamespace(**settings)

    class Channel:
        channel_id = 'dingtalk'

        def __init__(self, config, bus):
            self.config = config
            self.on_message = Mock()
            self.start_task = None

        async def start(self):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                events.append('task_stopped')

        async def stop(self):
            events.append('stopped')

    monkeypatch.setattr(module, 'DingTalkConfig', Config)
    monkeypatch.setattr(module, 'DingTalkChannel', Channel)
    owner, manager = _owner()
    try:
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'cli', 'client_secret': 'secret', 'allow_from': []},
        ]})
        await asyncio.wait_for(started.wait(), timeout=2)
        await owner.stop_channels()
        assert events == ['task_stopped', 'stopped']
    finally:
        await _close(owner)


async def test_shutdown_stops_owned_channel_once_and_preserves_web_resources(monkeypatch):
    instances = _telegram(monkeypatch)
    owner, manager = _owner()
    watcher = SimpleNamespace(stop=AsyncMock())
    ports = SimpleNamespace(close_all=AsyncMock())
    owner._web_channel.web_registry_watcher = watcher
    owner._web_channel.web_port_manager = ports
    await manager.set_conf('telegram', {'enabled': True, 'bot_token': 'test-token'})
    await instances[0].started.wait()
    await _close(owner)
    await _close(owner)
    instances[0].stop.assert_awaited_once()
    assert instances[0].cancelled.is_set()
    watcher.stop.assert_not_awaited()
    ports.close_all.assert_not_awaited()


async def test_a2a_is_lazy_single_owned_and_stopped_before_other_channels(monkeypatch):
    from agent_gateway.application.optional_channels import OptionalChannels
    module = importlib.import_module('agent_gateway.channel_manager.protocol.a2a.a2a_connect')
    instances = []

    class Channel:
        channel_id = 'a2a'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.started = asyncio.Event()
            self.stop = AsyncMock()
            self.on_message = Mock()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'A2AChannel', Channel)
    monkeypatch.delenv('A2A_SERVER_ENABLED', raising=False)
    owner, manager = _owner()
    owner.start_a2a()
    assert not instances
    monkeypatch.setenv('A2A_SERVER_ENABLED', 'true')
    monkeypatch.setenv('A2A_SERVER_PORT', '0')
    owner.start_a2a()
    owner.start_a2a()
    await instances[0].started.wait()
    assert len(instances) == 1
    assert instances[0].config.port == 0
    await owner.stop_configuration()
    await owner.stop_a2a()
    instances[0].stop.assert_awaited_once()
    assert manager.get_channel('a2a') is None
    await owner.stop_channels()


async def test_a2a_runtime_record_uses_precise_key_unregister(monkeypatch):
    from agent_gateway.application.optional_channels import OptionalChannels
    module = importlib.import_module('agent_gateway.channel_manager.protocol.a2a.a2a_connect')
    instances = []

    class Channel:
        channel_id = 'a2a'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.started = asyncio.Event()
            self.stop = AsyncMock()
            self.on_message = Mock()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'A2AChannel', Channel)
    monkeypatch.setenv('A2A_SERVER_ENABLED', 'true')
    monkeypatch.setenv('A2A_SERVER_PORT', '0')
    owner, manager = _owner()
    key = ChannelKey('a2a', 'default')
    sibling_key = ChannelKey('a2a', 'other')
    sibling = SimpleNamespace(channel_id='a2a')
    manager.register_external_channel(sibling_key, sibling)
    owner.start_a2a()
    await instances[0].started.wait()

    assert owner._runtimes[key].channel is instances[0]
    assert manager.get_by_key(key) is instances[0]
    assert instances[0].on_message.call_args.args[0] == manager._on_channel_message

    await owner.stop_a2a()
    assert key not in owner._runtimes
    assert manager.get_by_key(key) is None
    # 按 ChannelKey 注销，不得误删同 channel_id 的其它实例键。
    assert manager.get_by_key(sibling_key) is sibling


async def test_a2a_stop_cancels_pending_start_task(monkeypatch):
    from agent_gateway.application.optional_channels import OptionalChannels
    module = importlib.import_module('agent_gateway.channel_manager.protocol.a2a.a2a_connect')
    instances = []

    class Channel:
        channel_id = 'a2a'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.stop = AsyncMock()
            self.on_message = Mock()
            instances.append(self)

        async def start(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'A2AChannel', Channel)
    monkeypatch.setenv('A2A_SERVER_ENABLED', 'true')
    monkeypatch.setenv('A2A_SERVER_PORT', '0')
    owner, manager = _owner()
    owner.start_a2a()
    start_task = owner._a2a_start_task
    await owner.stop_a2a()

    assert start_task is not None and start_task.done() and start_task.cancelled()
    assert owner._a2a_start_task is None
    instances[0].stop.assert_awaited_once()
    assert ChannelKey('a2a', 'default') not in owner._runtimes
    assert manager.get_channel('a2a') is None


async def test_a2a_stop_uses_graceful_wait_without_timeout(monkeypatch):
    from agent_gateway.application.optional_channels import OptionalChannels
    module = importlib.import_module('agent_gateway.channel_manager.protocol.a2a.a2a_connect')
    instances = []

    class Channel:
        channel_id = 'a2a'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self._running = False
            self.started = asyncio.Event()
            self.stop_entered = asyncio.Event()
            self.release_stop = asyncio.Event()
            self.stop_completed = False
            self.on_message = Mock()
            instances.append(self)

        async def start(self):
            self._running = True
            self.started.set()

        async def stop(self):
            self.stop_entered.set()
            await self.release_stop.wait()
            self.stop_completed = True

    monkeypatch.setattr(module, 'A2AChannel', Channel)
    monkeypatch.setenv('A2A_SERVER_ENABLED', 'true')
    monkeypatch.setenv('A2A_SERVER_PORT', '0')
    owner, manager = _owner()
    captured = {}
    original = owner._finish_channel_stop

    async def spy(channel, task, channel_name, background_wait=False, *, stop_timeout=10.0):
        captured['stop_timeout'] = stop_timeout
        await original(channel, task, channel_name, background_wait, stop_timeout=stop_timeout)

    monkeypatch.setattr(owner, '_finish_channel_stop', spy)
    owner.start_a2a()
    await asyncio.wait_for(instances[0].started.wait(), timeout=1)
    stop_task = asyncio.create_task(owner.stop_a2a())
    await asyncio.wait_for(instances[0].stop_entered.wait(), timeout=1)
    await asyncio.sleep(0)
    assert not stop_task.done()
    instances[0].release_stop.set()
    await asyncio.wait_for(stop_task, timeout=1)

    assert captured == {'stop_timeout': None}
    assert instances[0].stop_completed
    assert ChannelKey('a2a', 'default') not in owner._runtimes
    assert manager.get_by_key(ChannelKey('a2a', 'default')) is None


@pytest.mark.parametrize('wait_start', [False, True])
async def test_a2a_stop_preserves_instance_registered_by_other_path(monkeypatch, wait_start):
    from agent_gateway.application.optional_channels import OptionalChannels
    module = importlib.import_module('agent_gateway.channel_manager.protocol.a2a.a2a_connect')
    instances = []

    class Channel:
        channel_id = 'a2a'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.stop = AsyncMock()
            self.on_message = Mock()
            instances.append(self)

        async def start(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'A2AChannel', Channel)
    monkeypatch.setenv('A2A_SERVER_ENABLED', 'true')
    monkeypatch.setenv('A2A_SERVER_PORT', '0')
    owner, manager = _owner()
    key = ChannelKey('a2a', 'default')
    sibling = SimpleNamespace(channel_id='a2a')
    manager.register_external_channel(key, sibling)
    owner.start_a2a()
    if wait_start:
        await owner._a2a_start_task
    await owner.stop_a2a()

    assert manager.get_by_key(key) is sibling
    assert key not in owner._runtimes
    instances[0].stop.assert_awaited_once()


async def test_start_runtime_propagates_inbound_declaration_error():
    from dataclasses import replace
    from agent_gateway.application.channel_runtime import ChannelSpec
    from agent_gateway.channel_manager.catalog import InboundMode, describe

    owner, _ = _owner()
    key = ChannelKey('telegram', 'default')
    channel = SimpleNamespace(channel_id='telegram', on_message=Mock(), stop=AsyncMock())
    factory = AsyncMock(return_value=channel)
    spec = ChannelSpec(
        key=key,
        config={},
        factory=factory,
        mount=replace(describe('telegram').mount, inbound_mode=InboundMode.CUSTOM),
    )
    with pytest.raises(ValueError, match='on_message'):
        await owner._start_runtime(key, spec)
    # 非法挂载声明在写入运行记录与构造通道前失败，无需调用方手工兜底清理。
    assert key not in owner._runtimes
    factory.assert_not_awaited()
    channel.stop.assert_not_awaited()


async def test_start_runtime_rolls_back_channel_and_runtime_on_register_error():
    from agent_gateway.application.channel_runtime import ChannelSpec

    owner, manager = _owner()
    key = ChannelKey('telegram', 'default')
    channel = SimpleNamespace(
        channel_id='telegram',
        on_message=Mock(side_effect=RuntimeError('wire failed')),
        stop=AsyncMock(),
    )
    cleanup = Mock()
    owner._runtime_cleanup_hooks['telegram'] = cleanup
    spec = ChannelSpec(key=key, config={}, factory=AsyncMock(return_value=channel))

    with pytest.raises(RuntimeError, match='wire failed'):
        await owner._start_runtime(key, spec)

    assert key not in owner._runtimes
    assert manager.get_by_key(key) is None
    channel.stop.assert_awaited_once()
    cleanup.assert_called_once()


@pytest.mark.parametrize('raw_timeout', ['', 'not-a-number', '0', '-1', 'nan', 'inf'])
async def test_a2a_request_timeout_env_falls_back_to_default(monkeypatch, raw_timeout):
    module = importlib.import_module('agent_gateway.channel_manager.protocol.a2a.a2a_connect')
    instances = []

    class Channel:
        channel_id = 'a2a'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.started = asyncio.Event()
            self.stop = AsyncMock()
            self.on_message = Mock()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'A2AChannel', Channel)
    monkeypatch.setenv('A2A_SERVER_ENABLED', 'true')
    monkeypatch.setenv('A2A_SERVER_PORT', '0')
    monkeypatch.setenv('A2A_SERVER_REQUEST_TIMEOUT_SEC', raw_timeout)
    owner, _ = _owner()
    owner.start_a2a()
    await instances[0].started.wait()

    assert instances[0].config.request_timeout_sec == 600.0
    await owner.stop_configuration()
    await owner.stop_a2a()


@pytest.mark.parametrize('raw_allow', ['allowed-agent', 123, {'name': 'allowed'}])
async def test_xiaoyi_allow_from_non_list_is_rejected(raw_allow):
    from agent_gateway.application import optional_channels

    with pytest.raises(ValueError, match='allow_from'):
        await optional_channels._create_xiaoyi({'allow_from': raw_allow})


@pytest.mark.parametrize(
    'raw_allow,expected',
    [(None, []), ([' allowed ', 'other', ''], ['allowed', 'other'])],
)
async def test_xiaoyi_allow_from_is_parsed_from_app_config(raw_allow, expected):
    from agent_gateway.application import optional_channels

    channel = await optional_channels._create_xiaoyi(
        {'agent_id': 'bot', 'allow_from': raw_allow}
    )

    assert channel.config.allow_from == expected


@pytest.mark.parametrize('platform,class_name,config', [
    ('discord', 'DiscordChannel', {'enabled': True, 'bot_token': 'test-token'}),
    ('slack', 'SlackChannel', {'enabled': True, 'bot_token': 'test-token', 'app_token': 'test-app-token'}),
    ('whatsapp', 'WhatsAppChannel', {'enabled': True, 'bridge_url': 'ws://127.0.0.1:1'}),
    ('wecom', 'WecomChannel', {'enabled': True, 'bot_id': 'test-bot', 'secret': 'test-secret'}),
    ('wechat', 'WechatChannel', {'enabled': True}),
])
async def test_other_single_channels_keep_one_task_and_disable(monkeypatch, platform, class_name, config):
    module = importlib.import_module(f'agent_gateway.channel_manager.im_platforms.{platform}.{platform}_connect')
    instances = []

    class Channel:
        channel_id = platform

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, class_name, Channel)
    owner, manager = _owner()
    try:
        await manager.set_conf(platform, config)
        assert len(instances) == 1
        await instances[0].started.wait()
        await manager.set_conf(platform, config)
        assert len(instances) == 1
        await manager.set_conf(platform, {'enabled': False})
        instances[0].stop.assert_awaited_once()
        assert manager.get_channel(platform) is None
    finally:
        await _close(owner)


async def test_late_config_callback_uses_latest_committed_snapshot(monkeypatch):
    instances = _telegram(monkeypatch)
    owner, manager = _owner()
    first = {'enabled': True, 'bot_token': 'test-token-one'}
    second = {'enabled': True, 'bot_token': 'test-token-two'}
    try:
        await manager.set_conf('telegram', first)
        await instances[0].started.wait()
        await manager.set_conf('telegram', second)
        await instances[1].started.wait()
        # 较早的配置回调在新配置提交后迟到：锁内应以 manager 最新配置为准，不能回退实例。
        await owner._apply_channel_config({'telegram': dict(first)})
        assert len(instances) == 2
        assert manager.get_conf('telegram') == second
    finally:
        await _close(owner)


_WECOM_AVATAR_CONF = {
    'enabled': True,
    'bot_id': 'test-bot',
    'secret': 'test-secret',
    'my_user_id': 'me',
    'bot_name': 'bot',
}


def _wecom_digital_avatar(monkeypatch):
    connect = importlib.import_module('agent_gateway.channel_manager.im_platforms.wecom.wecom_connect')
    adapter_module = importlib.import_module('agent_gateway.channel_manager.im_platforms.wecom.wecom_im_adapter')
    adapters = []

    class Adapter:
        def __init__(self, *, my_user_id='', bot_name=''):
            self.my_user_id = my_user_id
            self.bot_name = bot_name
            adapters.append(self)

    class Channel:
        channel_id = 'wecom'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.on_message = Mock()
            self.stop = AsyncMock()

        async def start(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(connect, 'WecomChannel', Channel)
    monkeypatch.setattr(adapter_module, 'WecomIMPlatformAdapter', Adapter)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(register_adapter=Mock(), unregister_adapter=Mock())
    owner._im_outbound = SimpleNamespace(register_adapter=Mock(), unregister_adapter=Mock())
    return owner, manager, adapters


async def test_wecom_digital_avatar_adapter_is_unregistered_on_disable(monkeypatch):
    owner, manager, adapters = _wecom_digital_avatar(monkeypatch)
    try:
        await manager.set_conf('wecom', {**_WECOM_AVATAR_CONF, 'group_digital_avatar': True})
        assert (adapters[0].my_user_id, adapters[0].bot_name) == ('me', 'bot')
        owner._im_inbound.register_adapter.assert_called_once_with('wecom', adapters[0])
        owner._im_outbound.register_adapter.assert_called_once_with('wecom', adapters[0])
        await manager.set_conf('wecom', {'enabled': False})
        owner._im_inbound.unregister_adapter.assert_called_once_with('wecom')
        owner._im_outbound.unregister_adapter.assert_called_once_with('wecom')
    finally:
        await _close(owner)


async def test_wecom_digital_avatar_adapter_is_unregistered_when_toggled_off(monkeypatch):
    owner, manager, adapters = _wecom_digital_avatar(monkeypatch)
    try:
        await manager.set_conf('wecom', {**_WECOM_AVATAR_CONF, 'group_digital_avatar': True})
        await manager.set_conf('wecom', {**_WECOM_AVATAR_CONF, 'group_digital_avatar': False})
        owner._im_inbound.unregister_adapter.assert_called_once_with('wecom')
        owner._im_outbound.unregister_adapter.assert_called_once_with('wecom')
        # 关闭开关后的新实例不再创建数字分身 adapter。
        owner._im_inbound.register_adapter.assert_called_once()
        assert len(adapters) == 1
    finally:
        await _close(owner)


async def test_wecom_adapter_is_released_when_channel_construction_fails(monkeypatch):
    owner, manager, _adapters = _wecom_digital_avatar(monkeypatch)
    connect = importlib.import_module('agent_gateway.channel_manager.im_platforms.wecom.wecom_connect')

    class Boom:
        def __init__(self, *args, **kwargs):
            raise RuntimeError('boom')

    monkeypatch.setattr(connect, 'WecomChannel', Boom)
    try:
        with pytest.raises(RuntimeError):
            await manager.set_conf('wecom', {**_WECOM_AVATAR_CONF, 'group_digital_avatar': True})
        # factory 已注册 adapter，构造失败也必须注销，否则旧身份继续处理在途消息。
        owner._im_inbound.register_adapter.assert_called_once()
        owner._im_inbound.unregister_adapter.assert_called_once_with('wecom')
        owner._im_outbound.unregister_adapter.assert_called_once_with('wecom')
    finally:
        await _close(owner)


async def test_wecom_adapter_is_released_when_channel_key_is_occupied(monkeypatch):
    from agent_gateway.routing.keys import ChannelKey

    owner, manager, _adapters = _wecom_digital_avatar(monkeypatch)
    occupied = SimpleNamespace(channel_id='wecom', on_message=Mock(), stop=AsyncMock(), start_task=None)
    manager.register_channel_by_key(ChannelKey('wecom', 'default'), occupied)
    try:
        await manager.set_conf('wecom', {**_WECOM_AVATAR_CONF, 'group_digital_avatar': True})
        # 冲突键只跳过该实例；factory 已注册的 adapter 必须随之注销。
        owner._im_inbound.register_adapter.assert_called_once()
        owner._im_inbound.unregister_adapter.assert_called_once_with('wecom')
        owner._im_outbound.unregister_adapter.assert_called_once_with('wecom')
        assert manager.get_by_key(ChannelKey('wecom', 'default')) is occupied
    finally:
        await _close(owner)


async def test_dropping_a_section_stops_instead_of_starting_defaults(monkeypatch):
    instances = []
    for platform, class_name in (('wechat', 'WechatChannel'), ('whatsapp', 'WhatsAppChannel')):
        module = importlib.import_module(
            f'agent_gateway.channel_manager.im_platforms.{platform}.{platform}_connect'
        )

        class Channel:
            channel_id = platform

            def __init__(self, config, bus, *, im_platform_adapter=None):
                self.config = config
                self.on_message = Mock()
                self.stop = AsyncMock()
                instances.append(self)

            async def start(self):
                await asyncio.Event().wait()

        monkeypatch.setattr(module, class_name, Channel)

    owner, manager = _owner()
    try:
        await manager.set_conf('wechat', {'enabled': True})
        await manager.set_conf('whatsapp', {'enabled': True})
        assert len(instances) == 2
        # 整体替换配置并删掉这两个段：必须停用，不能按空段默认值再拉起实例。
        await manager.set_config({})
        assert len(instances) == 2
        assert not manager.get_channels_by_id('wechat')
        assert not manager.get_channels_by_id('whatsapp')
    finally:
        await _close(owner)


async def test_config_callback_preserves_detection_and_apply_order(monkeypatch):
    owner, manager = _owner()
    detected = []
    applied = []
    should_restart = owner._should_restart_channel

    def detect(family, old, new):
        detected.append(family)
        return should_restart(family, old, new)

    async def reconcile(family, *, force):
        applied.append((family, force))

    async def welink(*, force):
        applied.append(('welink-reader', force))

    async def proxy(*, force):
        applied.append(('proxy', force))

    appliers = {}
    for family in owner._family_appliers:
        if family == 'welink':
            appliers[family] = welink
        elif family == 'web_proxy':
            appliers[family] = proxy
        else:
            async def record(*, force, family=family):
                await reconcile(family, force=force)
            appliers[family] = record
    monkeypatch.setattr(owner, '_should_restart_channel', detect)
    monkeypatch.setattr(owner, '_family_appliers', appliers)
    families = [
        'feishu', 'feishu_enterprise', 'xiaoyi', 'dingtalk', 'welink', 'telegram',
        'whatsapp', 'discord', 'slack', 'wecom', 'wechat', 'ssh', 'web_proxy',
    ]
    manager.mark_channel_restart_pending('welink')
    manager.mark_channel_restart_pending('ssh')
    await manager.set_config({name: {'enabled': True} for name in reversed(families) if name not in ('welink', 'ssh')})

    assert detected == families
    assert applied == [
        ('feishu', False), ('feishu_enterprise', False), ('xiaoyi', False), ('welink-reader', True),
        ('dingtalk', False), ('telegram', False), ('discord', False), ('slack', False),
        ('whatsapp', False), ('wecom', False), ('wechat', False), ('ssh', True), ('proxy', False),
    ]
    owner._schedule_agent_prewarm_sync.assert_called_once_with(
        'agent-prewarm-sync-after-channel-change', delay_seconds=1.0,
    )


async def test_force_restart_pending_rebuilds_unchanged_config(monkeypatch):
    instances = _telegram(monkeypatch)
    owner, manager = _owner()
    try:
        conf = {'enabled': True, 'bot_token': 'test-token'}
        await manager.set_conf('telegram', conf)
        await instances[0].started.wait()
        # 配置内容不变，但标记强制重启（模拟微信解绑：凭据在内存/文件，YAML 不变）。
        manager.mark_channel_restart_pending('telegram')
        await manager.set_conf('telegram', dict(conf))
        assert len(instances) == 2
        instances[0].stop.assert_awaited_once()
        await instances[1].started.wait()
    finally:
        await _close(owner)


async def test_cancelled_apply_retries_only_outstanding_unsuperseded_restarts(monkeypatch):
    owner, manager = _owner()
    applied = AsyncMock()
    pending = AsyncMock()
    superseded = AsyncMock()

    async def interrupt(*, force):
        await manager.set_conf('web_proxy', {'enabled': False})
        raise asyncio.CancelledError

    async def save_other_family(*, force):
        await manager.set_conf('slack', {'enabled': False})

    monkeypatch.setitem(owner._family_appliers, 'dingtalk', applied)
    monkeypatch.setitem(owner._family_appliers, 'telegram', interrupt)
    monkeypatch.setitem(owner._family_appliers, 'discord', pending)
    monkeypatch.setitem(owner._family_appliers, 'web_proxy', superseded)
    for family in ('dingtalk', 'discord', 'web_proxy'):
        manager.mark_channel_restart_pending(family)
    try:
        with pytest.raises(asyncio.CancelledError):
            await manager.set_config({'telegram': {'enabled': False}, 'web_proxy': {'enabled': True}})
        monkeypatch.setitem(owner._family_appliers, 'telegram', AsyncMock(side_effect=RuntimeError('retry failed')))
        with pytest.raises(RuntimeError, match='retry failed'):
            await manager.set_config({'telegram': {'enabled': False}, 'web_proxy': {'enabled': False}})
        retry = AsyncMock(side_effect=save_other_family)
        monkeypatch.setitem(owner._family_appliers, 'telegram', retry)
        await manager.set_conf('telegram', {'enabled': False})
        await manager.set_conf('telegram', {'enabled': False})
        applied.assert_awaited_once_with(force=True)
        retry.assert_awaited_once_with(force=False)
        pending.assert_awaited_once_with(force=True)
        superseded.assert_awaited_once_with(force=False)
        assert manager.get_conf('web_proxy') == {'enabled': False}
    finally:
        await _close(owner)


async def test_unified_runtime_state_transitions(monkeypatch):
    from agent_gateway.application.channel_runtime import LifecycleState
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.telegram.telegram_connect')

    class Channel:
        channel_id = 'telegram'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()

        async def start(self):
            self.started.set()
            token = self.config.bot_token
            if token == 'exit':
                return
            if token == 'fail':
                raise RuntimeError('boom')
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'TelegramChannel', Channel)
    owner, manager = _owner()
    key = ChannelKey('telegram', 'default')
    try:
        # 正常运行 → RUNNING。
        await manager.set_conf('telegram', {'enabled': True, 'bot_token': 'run'})
        rt = owner._runtimes[key]
        await rt.channel.started.wait()
        assert rt.state is LifecycleState.RUNNING
        # start() 返回但从未进入运行态 → FAILED（前置校验失败/未启动），不能与正常停止同构。
        await manager.set_conf('telegram', {'enabled': True, 'bot_token': 'exit'})
        rt = owner._runtimes[key]
        await _wait_done(rt.start_task)
        assert rt.state is LifecycleState.FAILED
        assert rt.last_error
        # start() 异常退出 → FAILED 且记录 last_error。
        await manager.set_conf('telegram', {'enabled': True, 'bot_token': 'fail'})
        rt = owner._runtimes[key]
        await _wait_done(rt.start_task)
        assert rt.state is LifecycleState.FAILED
        assert 'boom' in rt.last_error
    finally:
        await _close(owner)


@pytest.mark.parametrize('outcome', ['raise', 'exit', 'keep_running'])
async def test_start_task_publishes_state_before_completion_callbacks(outcome):
    from agent_gateway.application.channel_runtime import ChannelSpec, LifecycleState, constant_factory

    owner, _ = _owner()
    failed = Mock()
    owner._start_failed_hooks['ssh'] = failed
    key = ChannelKey('ssh', 'default')
    finishing = asyncio.Event()
    callbacks_done = asyncio.Event()
    error = RuntimeError('start failed')

    async def start():
        # Wake the observer before the task queues its done callbacks.
        finishing.set()
        if outcome == 'raise':
            raise error

    channel = SimpleNamespace(
        channel_id='ssh', on_message=Mock(), start=start, stop=AsyncMock(),
        _running=outcome == 'keep_running',
    )
    try:
        rt = await owner.mount_runtime(ChannelSpec(key, {}, constant_factory(channel)))
        rt.start_task.add_done_callback(lambda _: callbacks_done.set())
        async with asyncio.timeout(2):
            await finishing.wait()
        assert rt.start_task.done()
        assert not callbacks_done.is_set()
        failed.assert_not_called()
        if outcome == 'keep_running':
            assert rt.state is LifecycleState.RUNNING and rt.last_error is None
        else:
            assert rt.state is LifecycleState.FAILED
            assert rt.last_error
        if outcome == 'raise':
            assert rt.last_error == str(error)
            assert rt.start_task.exception() is error
        async with asyncio.timeout(2):
            await callbacks_done.wait()
        if outcome == 'raise':
            failed.assert_called_once_with(error)
        else:
            failed.assert_not_called()
    finally:
        await _close(owner)


@pytest.mark.parametrize('outcome', ['raise', 'exit', 'keep_running'])
async def test_background_start_completion_cannot_overwrite_stopped_runtime(outcome):
    from agent_gateway.application.channel_runtime import ChannelSpec, LifecycleState, constant_factory

    owner, manager = _owner()
    key = ChannelKey('dingtalk', 'default')
    started = asyncio.Event()
    release = asyncio.Event()

    async def start():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            if outcome == 'raise':
                raise RuntimeError('late failure') from None

    channel = SimpleNamespace(
        channel_id='dingtalk', app_id='default', on_message=Mock(), start=start,
        stop=AsyncMock(), _running=outcome == 'keep_running',
    )
    try:
        rt = await owner.mount_runtime(ChannelSpec(key, {}, constant_factory(channel)))
        async with asyncio.timeout(2):
            await started.wait()
        await owner.unmount_runtime(key, background_wait=True)
        assert not rt.start_task.done()
        assert rt.state is LifecycleState.STOPPED
        assert manager.get_by_key(key) is None
    finally:
        release.set()
        await _close(owner)

    assert rt.start_task.done()
    assert rt.state is LifecycleState.STOPPED
    assert rt.last_error is None
    channel.stop.assert_awaited_once()


async def test_duplicate_instance_key_skips_duplicate_app(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_connect')
    instances = []

    class Channel:
        channel_id = 'xiaoyi'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.agent_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'XiaoyiChannel', Channel)
    owner, manager = _owner()
    try:
        apps = [
            {'enabled': True, 'ak': 'a', 'sk': 's', 'agent_id': 'dup', 'api_id': 'one'},
            {'enabled': True, 'ak': 'a', 'sk': 's', 'agent_id': 'dup', 'api_id': 'two'},
        ]
        # 重复 agent_id 跳过并告警：保留首个合法 app，配置生效不回滚，不整族失败。
        await manager.set_conf('xiaoyi', {'apps': apps})
        await instances[0].started.wait()
        assert len(instances) == 1
        assert instances[0].config.api_id == 'one'
        assert manager.get_conf('xiaoyi') != {}
    finally:
        await _close(owner)


async def test_feishu_enterprise_bot_key_rename_restarts_instance(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.feishu.feishu_connect')
    instances = []

    class Channel:
        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.app_id
            self.channel_id = config.channel_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'FeishuChannel', Channel)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=Mock(), register_adapter=Mock())
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock(), register_adapter=Mock())
    try:
        await manager.set_conf('feishu_enterprise', {
            'old-name': {'enabled': True, 'app_id': 'app-1', 'app_secret': 's'},
        })
        await instances[0].started.wait()
        assert instances[0].config.bot_key == 'old-name'
        # 仅重命名外层 bot_key：运行键不变但比较配置变化，必须重启并用新键。
        await manager.set_conf('feishu_enterprise', {
            'new-name': {'enabled': True, 'app_id': 'app-1', 'app_secret': 's'},
        })
        assert len(instances) == 2
        instances[0].stop.assert_awaited_once()
        assert instances[1].config.bot_key == 'new-name'
    finally:
        await _close(owner)


async def test_occupied_channel_key_is_skipped_without_failing_family(monkeypatch):
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.feishu.feishu_connect')
    instances = []

    class Channel:
        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.app_id
            self.channel_id = config.channel_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            instances.append(self)

        async def start(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'FeishuChannel', Channel)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=Mock(), register_adapter=Mock())
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock(), register_adapter=Mock())
    occupied = SimpleNamespace(
        channel_id='feishu', on_message=Mock(), stop=AsyncMock(), start_task=None,
    )
    manager.register_channel_by_key(ChannelKey('feishu', 'a'), occupied)
    try:
        await manager.set_conf('feishu', {'apps': [
            {'enabled': True, 'app_id': 'a', 'app_secret': 's'},
            {'enabled': True, 'app_id': 'b', 'app_secret': 's'},
        ]})
        # 冲突键只跳过该实例：新构造的资源被释放，同族另一个应用照常 reconcile。
        assert [instance.app_id for instance in instances] == ['a', 'b']
        instances[0].stop.assert_awaited_once()
        assert manager.get_by_key(ChannelKey('feishu', 'a')) is occupied
        assert manager.get_by_key(ChannelKey('feishu', 'b')) is instances[1]
    finally:
        await _close(owner)


async def _wait_done(task):
    async def wait():
        while not task.done():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), timeout=5.0)


async def _wait_for_xiaoyi_entry(module, agent_id):
    for _ in range(200):
        channel = module.get_xiaoyi_channel()
        if channel is not None and channel.config.agent_id == agent_id and getattr(channel, '_running', False):
            return channel
        await asyncio.sleep(0.01)
    raise AssertionError(f'xiaoyi tool entry never reached {agent_id}')


def _reset_xiaoyi_registry(module):
    module._xiaoyi_channel_owners.clear()
    module._xiaoyi_channel_instances.clear()
    module._xiaoyi_channel_preferred.clear()


def _runtime_task(owner, platform):
    from agent_gateway.routing.keys import ChannelKey

    return owner._runtimes[ChannelKey(platform, 'default')].start_task


@pytest.mark.parametrize('platform,class_name,config', [
    ('telegram', 'TelegramChannel', {'enabled': True, 'bot_token': 'test-token'}),
    ('discord', 'DiscordChannel', {'enabled': True, 'bot_token': 'test-token'}),
    ('slack', 'SlackChannel', {'enabled': True, 'bot_token': 'test-token', 'app_token': 'test-app-token'}),
    ('whatsapp', 'WhatsAppChannel', {'enabled': True, 'bridge_url': 'ws://127.0.0.1:1'}),
    ('wecom', 'WecomChannel', {'enabled': True, 'bot_id': 'test-bot', 'secret': 'test-secret'}),
    ('wechat', 'WechatChannel', {'enabled': True}),
])
async def test_shutdown_survives_a_channel_whose_start_failed(monkeypatch, platform, class_name, config):
    module = importlib.import_module(f'agent_gateway.channel_manager.im_platforms.{platform}.{platform}_connect')
    stopped = []

    class Channel:
        channel_id = platform

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.on_message = Mock()

        async def start(self):
            raise RuntimeError(f'{platform} start failed: invalid token')

        async def stop(self):
            stopped.append(platform)

    monkeypatch.setattr(module, class_name, Channel)
    owner, manager = _owner()
    try:
        await manager.set_conf(platform, config)
        await _wait_done(_runtime_task(owner, platform))
        await owner.stop_channels()
        assert stopped == [platform]
    finally:
        await _close(owner)


@pytest.mark.parametrize('platform', ['feishu', 'xiaoyi'])
async def test_shutdown_survives_app_channels_whose_start_failed(monkeypatch, platform):
    class_name = 'FeishuChannel' if platform == 'feishu' else 'XiaoyiChannel'
    module = importlib.import_module(f'agent_gateway.channel_manager.im_platforms.{platform}.{platform}_connect')
    stopped = []

    class Channel:
        channel_id = platform

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.app_id if platform == 'feishu' else config.agent_id
            self.on_message = Mock()

        async def start(self):
            raise RuntimeError(f'{platform} start failed')

        async def stop(self):
            stopped.append(self.app_id)

    monkeypatch.setattr(module, class_name, Channel)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=Mock())
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock())
    try:
        apps = [
            {'enabled': True, 'app_id': name, 'app_secret': 'test-secret', 'ak': 'test-ak', 'sk': 'test-sk', 'agent_id': name, 'api_id': name}
            for name in ('first', 'second')
        ]
        await manager.set_conf(platform, {'apps': apps})
        channels = manager.get_channels_by_id(platform)
        assert len(channels) == 2
        for channel in channels:
            await _wait_done(channel.start_task)
        await owner.stop_channels()
        assert sorted(stopped) == ['first', 'second']
    finally:
        await _close(owner)


async def test_shutdown_survives_enterprise_feishu_channels_whose_start_failed(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.feishu.feishu_connect')
    stopped = []

    class Channel:
        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.app_id
            self.channel_id = config.channel_id
            self.on_message = Mock()

        async def start(self):
            raise RuntimeError('feishu start failed')

        async def stop(self):
            stopped.append(self.app_id)

    monkeypatch.setattr(module, 'FeishuChannel', Channel)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=Mock())
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock())
    try:
        await manager.set_conf('feishu_enterprise', {
            'bot-1': {'enabled': True, 'app_id': 'app-1', 'app_secret': 'test-secret'},
            'bot-2': {'enabled': True, 'app_id': 'app-2', 'app_secret': 'test-secret'},
        })
        tasks = [rt.start_task for rt in owner._runtimes.values()]
        assert len(tasks) == 2
        for task in tasks:
            await _wait_done(task)
        await owner.stop_channels()
        assert sorted(stopped) == ['app-1', 'app-2']
    finally:
        await _close(owner)


async def test_shutdown_stops_later_channels_after_an_earlier_start_failed(monkeypatch):
    telegram = importlib.import_module('agent_gateway.channel_manager.im_platforms.telegram.telegram_connect')
    discord = importlib.import_module('agent_gateway.channel_manager.im_platforms.discord.discord_connect')
    stopped = []

    class FailedTelegram:
        channel_id = 'telegram'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.on_message = Mock()

        async def start(self):
            raise RuntimeError('telegram start failed')

        async def stop(self):
            stopped.append('telegram')

    class RunningDiscord:
        channel_id = 'discord'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.on_message = Mock()

        async def start(self):
            await asyncio.Event().wait()

        async def stop(self):
            stopped.append('discord')

    monkeypatch.setattr(telegram, 'TelegramChannel', FailedTelegram)
    monkeypatch.setattr(discord, 'DiscordChannel', RunningDiscord)
    owner, manager = _owner()
    try:
        await manager.set_conf('telegram', {'enabled': True, 'bot_token': 'test-token'})
        await manager.set_conf('discord', {'enabled': True, 'bot_token': 'test-token'})
        await _wait_done(_runtime_task(owner, 'telegram'))
        await owner.stop_channels()
        assert stopped == ['telegram', 'discord']
    finally:
        await _close(owner)


async def test_shutdown_clears_ssh_key_issuer_after_ssh_start_failed(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.protocol.ssh.ssh_connect')
    from agent_gateway.common import config as config_module

    monkeypatch.setattr(config_module, 'get_config', lambda: {'gateway': {'agent_client': {'type': 'agentos_router'}}})
    stopped = []

    class Channel:
        channel_id = 'ssh'

        def __init__(self, config, bus, *, key_registry):
            self.config = config
            self.key_registry = key_registry
            self.key_issuer = object()
            self.on_message = Mock()

        async def start(self):
            raise RuntimeError('ssh start failed')

        async def stop(self):
            stopped.append('ssh')

    monkeypatch.setattr(module, 'SshChannel', Channel)
    owner, manager = _owner()
    try:
        await manager.set_conf('ssh', {'enabled': True, 'listen_port': 2222, 'auth': {'enabled': True}})
        await _wait_done(_runtime_task(owner, 'ssh'))
        owner._agent_server_ext.set_key_issuer.reset_mock()
        await owner.stop_channels()
        assert stopped == ['ssh']
        owner._agent_server_ext.set_key_issuer.assert_called_once_with(None, ephemeral_key_ttl_sec=300.0)
    finally:
        await _close(owner)


async def test_ssh_requires_explicit_enable_and_clears_key_issuer_on_disable(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.protocol.ssh.ssh_connect')
    from agent_gateway.common import config as config_module

    monkeypatch.setattr(config_module, 'get_config', lambda: {'gateway': {'agent_client': {'type': 'agentos_router'}}})
    instances = []

    class Channel:
        channel_id = 'ssh'

        def __init__(self, config, bus, *, key_registry):
            self.config = config
            self.key_registry = key_registry
            self.key_issuer = object()
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'SshChannel', Channel)
    owner, manager = _owner()
    try:
        ssh = {'listen_port': 2222, 'auth': {'enabled': True}}
        await manager.set_conf('ssh', ssh)
        assert not instances
        assert manager.get_channel('ssh') is None
        await manager.set_conf('ssh', {**ssh, 'enabled': True})
        await instances[0].started.wait()
        owner._agent_server_ext.set_key_issuer.assert_called_with(instances[0].key_issuer, ephemeral_key_ttl_sec=300.0)
        await manager.set_conf('ssh', {**ssh, 'enabled': False})
        instances[0].stop.assert_awaited_once()
        owner._agent_server_ext.set_key_issuer.assert_called_with(None, ephemeral_key_ttl_sec=300.0)
        assert manager.get_channel('ssh') is None
    finally:
        await _close(owner)


async def test_dingtalk_multi_app_uses_existing_lifecycle_and_cleans_every_task(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')
    instances = []

    class Channel:
        channel_id = 'dingtalk'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.client_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'DingTalkChannel', Channel)
    owner, manager = _owner()
    try:
        conf = {'apps': [
            {'enabled': True, 'client_id': 'ordinary', 'client_secret': 'test-secret'},
            {'enabled': True, 'client_id': 'persistent', 'client_secret': 'test-secret', 'persistent_agent_id': 'agent-1'},
        ]}
        await manager.set_conf('dingtalk', conf)
        await asyncio.gather(*(channel.started.wait() for channel in instances))
        assert len(instances) == 2
        await manager.set_conf('dingtalk', conf)
        assert len(instances) == 2
        assert len(manager.get_channels_by_id('dingtalk')) == 2
        await _close(owner)
        assert not manager.get_channels_by_id('dingtalk')
        for channel in instances:
            channel.stop.assert_awaited_once()
            assert channel.start_task.done()
    finally:
        await _close(owner)


@pytest.mark.parametrize('platform', ['feishu', 'xiaoyi'])
async def test_multi_app_channels_keep_registration_and_cleanup(monkeypatch, platform):
    class_name = 'FeishuChannel' if platform == 'feishu' else 'XiaoyiChannel'
    module = importlib.import_module(f'agent_gateway.channel_manager.im_platforms.{platform}.{platform}_connect')
    instances = []

    class Channel:
        channel_id = platform

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.app_id if platform == 'feishu' else config.agent_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, class_name, Channel)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=Mock())
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock())
    try:
        apps = [
            {'enabled': True, 'app_id': name, 'app_secret': 'test-secret', 'ak': 'test-ak', 'sk': 'test-sk', 'agent_id': name, 'api_id': name}
            for name in ('first', 'second')
        ]
        await manager.set_conf(platform, {'apps': apps})
        assert len(instances) == 2
        await asyncio.gather(*(channel.started.wait() for channel in instances))
        await _close(owner)
        for channel in instances:
            channel.stop.assert_awaited_once()
            assert channel.start_task.done()
        assert not manager.get_channels_by_id(platform)
    finally:
        await _close(owner)


async def test_dingtalk_instances_appear_in_unified_runtime_records(monkeypatch):
    from agent_gateway.application.channel_runtime import LifecycleState
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')
    instances = []

    class Channel:
        channel_id = 'dingtalk'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            # 与真实通道一致：默认应用 app_id 固定为 default，非默认才用 client_id。
            self.app_id = 'default' if config.is_default else config.client_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'DingTalkChannel', Channel)
    owner, manager = _owner()
    try:
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'c1', 'client_secret': 's'},
        ]})
        await instances[0].started.wait()
        # 单应用无 persistent_agent_id → is_default → 运行键为 default。
        rt = owner._runtimes[ChannelKey('dingtalk', 'default')]
        assert rt.channel is instances[0]
        assert rt.state is LifecycleState.RUNNING
        assert rt.desired.get('client_id') == 'c1'
        assert rt.desired.get('is_default') is True
        await _close(owner)
        assert not owner._runtimes
    finally:
        await _close(owner)


async def test_dingtalk_local_reload_keeps_unrelated_instance(monkeypatch):
    from agent_gateway.routing.keys import ChannelKey

    instances = _dingtalk(monkeypatch)
    owner, manager = _owner()
    try:
        apps = [
            {'enabled': True, 'client_id': 'ordinary', 'client_secret': 's1'},
            {'enabled': True, 'client_id': 'persistent', 'client_secret': 's2', 'persistent_agent_id': 'agent-1'},
        ]
        await manager.set_conf('dingtalk', {'apps': apps})
        await asyncio.gather(*(channel.started.wait() for channel in instances))
        default = manager.get_by_key(ChannelKey('dingtalk', 'default'))
        persistent = manager.get_by_key(ChannelKey('dingtalk', 'persistent'))
        assert default.config.client_id == 'ordinary'
        # 仅修改默认应用 secret：持久应用不得重启或注销。
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'ordinary', 'client_secret': 's1-new'},
            apps[1],
        ]})
        assert default.stop.await_count == 1
        assert persistent.stop.await_count == 0
        assert manager.get_by_key(ChannelKey('dingtalk', 'persistent')) is persistent
        assert owner._runtimes[ChannelKey('dingtalk', 'default')].channel.config.client_secret == 's1-new'
    finally:
        await _close(owner)


async def test_dingtalk_default_election_flip_rebinds_keys(monkeypatch):
    from agent_gateway.routing.keys import ChannelKey

    instances = _dingtalk(monkeypatch)
    owner, manager = _owner()
    try:
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'a', 'client_secret': 's'},
            {'enabled': True, 'client_id': 'b', 'client_secret': 's', 'persistent_agent_id': 'agent-1'},
        ]})
        await asyncio.gather(*(channel.started.wait() for channel in instances))
        assert manager.get_by_key(ChannelKey('dingtalk', 'default')).config.client_id == 'a'
        # 普通应用从 a 换到 b：default 键重投影，旧普通应用改按 client_id 运行。
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'a', 'client_secret': 's', 'persistent_agent_id': 'agent-2'},
            {'enabled': True, 'client_id': 'b', 'client_secret': 's'},
        ]})
        await asyncio.gather(*(channel.started.wait() for channel in instances))
        assert manager.get_by_key(ChannelKey('dingtalk', 'default')).config.client_id == 'b'
        assert manager.get_by_key(ChannelKey('dingtalk', 'a')).config.client_id == 'a'
        assert manager.get_by_key(ChannelKey('dingtalk', 'b')) is None
        assert set(owner._runtimes) == {ChannelKey('dingtalk', 'default'), ChannelKey('dingtalk', 'a')}
    finally:
        await _close(owner)


async def test_dingtalk_key_migration_stops_old_connection_before_new(monkeypatch):
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')
    active = {}
    overlaps = []

    class Channel:
        channel_id = 'dingtalk'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.client_id = config.client_id
            self.on_message = Mock()

        async def start(self):
            if self.client_id in active:
                overlaps.append(self.client_id)
            active[self.client_id] = self
            await asyncio.Event().wait()

        async def stop(self):
            # 让出一次事件循环，给未停止的旧连接与新连接制造可见的重叠窗口。
            await asyncio.sleep(0)
            active.pop(self.client_id, None)

    monkeypatch.setattr(module, 'DingTalkChannel', Channel)
    owner, manager = _owner()

    async def wait_active(expected):
        for _ in range(400):
            if set(active) == set(expected) and all(
                active[client_id] is manager.get_by_key(key) for client_id, key in expected.items()
            ):
                return
            await asyncio.sleep(0.001)
        identity = {
            client_id: active.get(client_id) is manager.get_by_key(key)
            for client_id, key in expected.items()
        }
        raise AssertionError(f'active channels never converged: {sorted(active)}; identity={identity}')
    try:
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'a', 'client_secret': 's'},
            {'enabled': True, 'client_id': 'b', 'client_secret': 's', 'persistent_agent_id': 'agent-1'},
        ]})
        await wait_active({
            'a': ChannelKey('dingtalk', 'default'), 'b': ChannelKey('dingtalk', 'b'),
        })
        # 默认选举翻转：a 获得绑定、b 变为普通应用，运行键在 default 与 client_id 之间迁移。
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'a', 'client_secret': 's', 'persistent_agent_id': 'agent-2'},
            {'enabled': True, 'client_id': 'b', 'client_secret': 's'},
        ]})
        await wait_active({
            'a': ChannelKey('dingtalk', 'a'), 'b': ChannelKey('dingtalk', 'default'),
        })
        assert overlaps == []
    finally:
        await _close(owner)


async def test_dingtalk_one_failed_instance_does_not_block_siblings(monkeypatch):
    from agent_gateway.application.channel_runtime import LifecycleState
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')
    instances = []

    class Channel:
        channel_id = 'dingtalk'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            if config.client_secret == 'broken':
                raise RuntimeError('dingtalk factory failed')
            self.config = config
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'DingTalkChannel', Channel)
    owner, manager = _owner()
    try:
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'a', 'client_secret': 's'},
            {'enabled': True, 'client_id': 'b', 'client_secret': 's', 'persistent_agent_id': 'agent-1'},
        ]})
        await asyncio.gather(*(channel.started.wait() for channel in instances))
        with pytest.raises(RuntimeError, match='dingtalk factory failed'):
            await manager.set_conf('dingtalk', {'apps': [
                {'enabled': True, 'client_id': 'a', 'client_secret': 'broken'},
                {'enabled': True, 'client_id': 'b', 'client_secret': 's2', 'persistent_agent_id': 'agent-1'},
            ]})
        # 默认应用 a 构造失败，持久应用 b 仍完成新实例启动。
        assert manager.get_by_key(ChannelKey('dingtalk', 'b')).config.client_secret == 's2'
        assert manager.get_by_key(ChannelKey('dingtalk', 'default')) is None
        failed = owner._runtimes[ChannelKey('dingtalk', 'default')]
        assert failed.state is LifecycleState.FAILED
        assert 'dingtalk factory failed' in (failed.last_error or '')
    finally:
        await _close(owner)


async def test_engine_runtime_records_track_later_task_failure(monkeypatch):
    from agent_gateway.application.channel_runtime import LifecycleState
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')

    class Channel:
        channel_id = 'dingtalk'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = 'default' if config.is_default else config.client_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()

        async def start(self):
            self.started.set()
            raise RuntimeError('dingtalk boom')

    monkeypatch.setattr(module, 'DingTalkChannel', Channel)
    owner, manager = _owner()
    try:
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'c1', 'client_secret': 's'},
        ]})
        rt = owner._runtimes[ChannelKey('dingtalk', 'default')]
        # 同步之后任务再失败，运行记录须更新为 FAILED 并记录 last_error。
        await _wait_done(rt.start_task)
        assert rt.state is LifecycleState.FAILED
        assert 'dingtalk boom' in rt.last_error
    finally:
        await _close(owner)


async def test_dingtalk_sdk_start_failure_marks_runtime_failed(monkeypatch):
    from agent_gateway.application.channel_runtime import LifecycleState
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')

    class FailingStreamClient:
        websocket = None

        async def start(self):
            raise RuntimeError('sdk boom')

    # 使用真实 DingTalkChannel，只把 SDK 客户端替换为抛错替身。
    monkeypatch.setattr(
        module.DingTalkChannel, '_initialize_stream_client',
        lambda self: setattr(self, '_client', FailingStreamClient()),
    )
    owner, manager = _owner()
    try:
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'c1', 'client_secret': 's'},
        ]})
        rt = owner._runtimes[ChannelKey('dingtalk', 'default')]
        await _wait_done(rt.start_task)
        # start() 捕获并上抛 SDK 异常后，运行记录须为 FAILED 且保留诊断信息。
        assert rt.state is LifecycleState.FAILED
        assert 'sdk boom' in (rt.last_error or '')
    finally:
        await _close(owner)


async def test_dingtalk_missing_sdk_marks_runtime_failed(monkeypatch):
    from agent_gateway.application.channel_runtime import LifecycleState
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')
    monkeypatch.setattr(module, 'DINGTALK_AVAILABLE', False)
    owner, manager = _owner()
    try:
        await manager.set_conf('dingtalk', {'apps': [
            {'enabled': True, 'client_id': 'c1', 'client_secret': 's'},
        ]})
        rt = owner._runtimes[ChannelKey('dingtalk', 'default')]
        await _wait_done(rt.start_task)
        # 前置校验失败须记录 FAILED 与具体原因，而不是空 last_error 的 STOPPED。
        assert rt.state is LifecycleState.FAILED
        assert 'SDK' in (rt.last_error or '')
    finally:
        await _close(owner)


async def test_multi_app_change_and_removal_keep_unrelated_instance(monkeypatch):
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.feishu.feishu_connect')
    instances = []

    class Channel:
        channel_id = 'feishu'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.app_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'FeishuChannel', Channel)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=Mock(), register_adapter=Mock())
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock(), register_adapter=Mock())
    try:
        apps = [
            {'enabled': True, 'app_id': 'keep', 'app_secret': 's'},
            {'enabled': True, 'app_id': 'change', 'app_secret': 's'},
        ]
        await manager.set_conf('feishu', {'apps': apps})
        await asyncio.gather(*(c.started.wait() for c in instances))
        keep = next(c for c in instances if c.app_id == 'keep')
        # 期望键、注册键与运行记录键保持一致。
        assert set(owner._runtimes) == {ChannelKey('feishu', 'keep'), ChannelKey('feishu', 'change')}
        # 只修改 change 应用：keep 实例不得被重启。
        apps[1] = {'enabled': True, 'app_id': 'change', 'app_secret': 'new-secret'}
        await manager.set_conf('feishu', {'apps': apps})
        assert keep.stop.await_count == 0
        assert manager.get_by_key(ChannelKey('feishu', 'keep')) is keep
        assert owner._runtimes[ChannelKey('feishu', 'keep')].channel is keep
        # 删除 change 应用：keep 仍保持运行。
        await manager.set_conf('feishu', {'apps': [apps[0]]})
        assert keep.stop.await_count == 0
        assert manager.get_by_key(ChannelKey('feishu', 'keep')) is keep
        assert manager.get_by_key(ChannelKey('feishu', 'change')) is None
        assert set(owner._runtimes) == {ChannelKey('feishu', 'keep')}
    finally:
        await _close(owner)


async def test_feishu_digital_avatar_adapter_follows_config_order(monkeypatch):
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.feishu.feishu_connect')
    instances = []

    class Channel:
        channel_id = 'feishu'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.app_id
            self._im_platform_adapter = im_platform_adapter
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'FeishuChannel', Channel)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=Mock(), register_adapter=Mock())
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock(), register_adapter=Mock())
    try:
        apps = [
            {'enabled': True, 'app_id': 'A', 'app_secret': 's', 'group_digital_avatar': True},
            {'enabled': True, 'app_id': 'B', 'app_secret': 's', 'group_digital_avatar': True},
        ]
        await manager.set_conf('feishu', {'apps': apps})
        await asyncio.gather(*(channel.started.wait() for channel in instances))
        beta = owner._runtimes[ChannelKey('feishu', 'B')].channel
        owner._im_inbound.register_adapter.assert_called_with('feishu', beta._im_platform_adapter)
        # 只轮换 A 的密钥：A 最后重启，共享 adapter 仍按配置顺序选 B。
        owner._im_inbound.register_adapter.reset_mock()
        owner._im_outbound.register_adapter.reset_mock()
        await manager.set_conf('feishu', {'apps': [{**apps[0], 'app_secret': 's2'}, apps[1]]})
        owner._im_inbound.register_adapter.assert_called_with('feishu', beta._im_platform_adapter)
        owner._im_outbound.register_adapter.assert_called_with('feishu', beta._im_platform_adapter)
        # 显式调整顺序后，共享 adapter 改为配置顺序最后的 A。
        alpha = owner._runtimes[ChannelKey('feishu', 'A')].channel
        owner._im_inbound.register_adapter.reset_mock()
        await manager.set_conf('feishu', {'apps': [apps[1], {**apps[0], 'app_secret': 's2'}]})
        owner._im_inbound.register_adapter.assert_called_with('feishu', alpha._im_platform_adapter)
    finally:
        await _close(owner)


async def test_welink_failure_keeps_restart_pending_and_reuses_runtime(monkeypatch, tmp_path):
    from agent_gateway.channel_manager.im_platforms.welink.welink_runtime import WelinkRuntime

    monkeypatch.setattr(WelinkRuntime, 'reconcile_reader', AsyncMock())
    monkeypatch.setattr(WelinkRuntime, 'stop_reader', AsyncMock())
    owner, manager = _owner()
    started = asyncio.Event()

    async def start():
        started.set()
        await asyncio.Event().wait()

    channel = SimpleNamespace(
        channel_id='welink', app_id='ak-a', config=SimpleNamespace(agent_id='a'),
        on_message=Mock(), stop=AsyncMock(), start=start, _running=True,
    )
    create = AsyncMock(side_effect=[RuntimeError('CLI unavailable'), channel])
    monkeypatch.setattr(owner, '_create_welink', create)
    conf = {
        'enabled': True, 'cli_authorized': True, 'account': 'reader',
        'reader_credential_dir': str(tmp_path / 'reader'),
        'bindings': [{
            'persistent_agent_id': 'a', 'assistant_credential_id': 'ak-a',
            'assistant_secret': 'secret-a', 'credential_dir': str(tmp_path / 'a'), 'enabled': True,
        }],
    }
    try:
        with pytest.raises(RuntimeError, match='CLI unavailable'):
            await manager.set_conf('welink', conf)
        assert manager.get_conf('welink') == {}
        runtime = owner._welink_runtime_instance
        await manager.set_conf('welink', conf)
        assert owner._welink_runtime_instance is runtime
        assert create.await_count == 2
        await asyncio.wait_for(started.wait(), timeout=2)
        await _close(owner)
        channel.stop.assert_awaited()
    finally:
        await _close(owner)


async def test_welink_binding_partial_reload_keeps_other_channel_and_reader(monkeypatch, tmp_path):
    from agent_gateway.channel_manager.im_platforms.welink import welink_connect
    from agent_gateway.channel_manager.im_platforms.welink.welink_reader import WelinkReader
    from agent_gateway.routing.keys import ChannelKey

    class Channel:
        channel_id = 'welink'

        def __init__(self, config, bus):
            self.config = config
            self.app_id = config.assistant_credential_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            self.inbound = None

        def set_inbound_handler(self, handler):
            self.inbound = handler

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    async def wait_forever(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(welink_connect, 'WelinkChannel', Channel)
    monkeypatch.setattr(WelinkReader, 'run', wait_forever)
    owner, manager = _owner()
    base = {
        'enabled': True, 'cli_authorized': True, 'account': 'reader',
        'reader_credential_dir': str(tmp_path / 'reader'),
        'bindings': [
            {'persistent_agent_id': 'a', 'assistant_credential_id': 'ak-a', 'assistant_secret': 'sa',
             'credential_dir': str(tmp_path / 'a'), 'enabled': True},
            {'persistent_agent_id': 'b', 'assistant_credential_id': 'ak-b', 'assistant_secret': 'sb',
             'credential_dir': str(tmp_path / 'b'), 'enabled': True},
        ],
    }
    try:
        await manager.set_conf('welink', base)
        alpha = owner._runtimes[ChannelKey('welink', 'ak-a')].channel
        beta = owner._runtimes[ChannelKey('welink', 'ak-b')].channel
        beta_task = beta.start_task
        await asyncio.wait_for(asyncio.gather(alpha.started.wait(), beta.started.wait()), timeout=2)
        runtime = owner._welink_runtime_instance
        reader = runtime.reader
        assert reader.channels is runtime.channel_view
        # 只轮换 A 的 secret：B 的 channel/task 不变，reader 不重建。
        rotated = {**base, 'bindings': [
            {**base['bindings'][0], 'assistant_secret': 'rotated'}, base['bindings'][1],
        ]}
        await manager.set_conf('welink', rotated)
        assert owner._runtimes[ChannelKey('welink', 'ak-b')].channel is beta
        assert beta.start_task is beta_task
        rotated_alpha = owner._runtimes[ChannelKey('welink', 'ak-a')].channel
        assert rotated_alpha is not alpha
        assert runtime.reader is reader
        assert runtime.channel_view == {'ak-a': rotated_alpha, 'ak-b': beta}
        # 删除 B：A 的 channel/task 不变，reader 不重建，视图原地收缩。
        await manager.set_conf('welink', {**rotated, 'bindings': [rotated['bindings'][0]]})
        assert owner._runtimes[ChannelKey('welink', 'ak-a')].channel is rotated_alpha
        assert runtime.reader is reader
        assert runtime.channel_view == {'ak-a': rotated_alpha}
        # 最后一个 binding 删除：reader 停止且视图清空。
        await manager.set_conf('welink', {**rotated, 'bindings': []})
        assert runtime.reader is None and not runtime.channel_view
    finally:
        await _close(owner)


async def test_welink_partial_start_failure_resyncs_view_and_restarts_reader(monkeypatch, tmp_path):
    from agent_gateway.channel_manager.im_platforms.welink import welink_connect
    from agent_gateway.channel_manager.im_platforms.welink.welink_reader import WelinkReader
    from agent_gateway.routing.keys import ChannelKey

    class Channel:
        channel_id = 'welink'

        def __init__(self, config, bus):
            if config.assistant_secret == 'broken':
                raise RuntimeError('binding start failed')
            self.config = config
            self.app_id = config.assistant_credential_id
            self.on_message = Mock()
            self.stop = AsyncMock()

        def set_inbound_handler(self, handler):
            pass

        async def start(self):
            await asyncio.Event().wait()

    async def wait_forever(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(welink_connect, 'WelinkChannel', Channel)
    monkeypatch.setattr(WelinkReader, 'run', wait_forever)
    owner, manager = _owner()
    base = {
        'enabled': True, 'cli_authorized': True, 'account': 'reader',
        'reader_credential_dir': str(tmp_path / 'reader'),
        'bindings': [
            {'persistent_agent_id': 'a', 'assistant_credential_id': 'ak-a', 'assistant_secret': 'sa',
             'credential_dir': str(tmp_path / 'a'), 'enabled': True},
            {'persistent_agent_id': 'b', 'assistant_credential_id': 'ak-b', 'assistant_secret': 'sb',
             'credential_dir': str(tmp_path / 'b'), 'enabled': True},
        ],
    }
    try:
        await manager.set_conf('welink', base)
        runtime = owner._welink_runtime_instance
        assert runtime.reader is not None
        # reader 设置与 B 的凭据同时变化，且 B 启动失败：视图与 reader 仍须反映实际存活实例。
        broken = {
            **base, 'poll_interval_seconds': 5,
            'bindings': [base['bindings'][0], {**base['bindings'][1], 'assistant_secret': 'broken'}],
        }
        with pytest.raises(RuntimeError, match='binding start failed'):
            await manager.set_conf('welink', broken)
        alive = owner._runtimes[ChannelKey('welink', 'ak-a')].channel
        assert owner._runtimes[ChannelKey('welink', 'ak-b')].channel is None
        assert runtime.channel_view == {'ak-a': alive}
        assert runtime.reader is not None
        assert runtime.reader.channels is runtime.channel_view
        assert runtime.reader_settings.poll_interval_seconds == 5
    finally:
        await _close(owner)


async def test_xiaoyi_tool_entry_follows_config_order_across_partial_reload():
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_connect')
    owner, manager = _owner()
    try:
        apps = [
            {'enabled': True, 'ak': 'a', 'sk': 's1', 'agent_id': 'A', 'api_id': 'one'},
            {'enabled': True, 'ak': 'a', 'sk': 's1', 'agent_id': 'B', 'api_id': 'two'},
        ]
        await manager.set_conf('xiaoyi', {'apps': apps})
        beta = await _wait_for_xiaoyi_entry(module, 'B')
        # 只轮换 A 的凭据并等待新实例启动：工具入口仍指向配置顺序最后的 B。
        await manager.set_conf('xiaoyi', {'apps': [{**apps[0], 'sk': 's2'}, apps[1]]})
        alpha = owner._runtimes[ChannelKey('xiaoyi', 'A')].channel
        for _ in range(200):
            if getattr(alpha, '_running', False):
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError('reloaded xiaoyi A never started')
        assert module.get_xiaoyi_channel() is beta
    finally:
        await _close(owner)
        _reset_xiaoyi_registry(module)


async def test_xiaoyi_start_returning_keeps_running_state():
    from agent_gateway.application.channel_runtime import LifecycleState
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_connect')
    owner, manager = _owner()
    try:
        await manager.set_conf('xiaoyi', {'apps': [
            {'enabled': True, 'ak': 'a', 'sk': 's', 'agent_id': 'A', 'api_id': 'one'},
        ]})
        rt = owner._runtimes[ChannelKey('xiaoyi', 'A')]
        await _wait_done(rt.start_task)
        # 真实 start() 建立保活任务后正常返回，不得被误判为 STOPPED。
        assert rt.channel._running is True
        assert rt.state is LifecycleState.RUNNING
        await manager.set_conf('xiaoyi', {'apps': []})
        assert rt.state is LifecycleState.STOPPED
    finally:
        await _close(owner)
        _reset_xiaoyi_registry(module)


async def test_enterprise_feishu_tasks_and_adapters_keep_original_ownership(monkeypatch):
    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.feishu.feishu_connect')
    instances = []

    class Channel:
        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.app_id = config.app_id
            self.channel_id = config.channel_id
            self.on_message = Mock()
            self.stop = AsyncMock()
            self.started = asyncio.Event()
            instances.append(self)

        async def start(self):
            self.started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, 'FeishuChannel', Channel)
    owner, manager = _owner()
    owner._im_inbound = SimpleNamespace(unregister_adapter=Mock())
    owner._im_outbound = SimpleNamespace(unregister_adapter=Mock())
    try:
        await manager.set_conf('feishu_enterprise', {'bot-1': {'enabled': True, 'app_id': 'app-1', 'app_secret': 'test-secret'}})
        await instances[0].started.wait()
        from agent_gateway.routing.keys import ChannelKey
        task = owner._runtimes[ChannelKey('feishu_enterprise:app-1', 'app-1')].start_task
        assert manager.get_channel('feishu_enterprise:app-1') is instances[0]
        await manager.set_conf('feishu_enterprise', {})
        instances[0].stop.assert_awaited_once()
        assert task.done()
        # 真实通道按 _channel_id 注销数字分身 adapter；显式键与注册时的 channel_id 一致。
        owner._im_inbound.unregister_adapter.assert_called_once_with('feishu_enterprise:app-1')
        owner._im_outbound.unregister_adapter.assert_called_once_with('feishu_enterprise:app-1')
        assert manager.get_channel('feishu_enterprise:app-1') is None
    finally:
        await _close(owner)


@pytest.mark.parametrize('fail_tui', [False, True])
async def test_single_retains_optional_startup_and_shutdown_stage_boundaries(monkeypatch, fail_tui):
    from agent_gateway.application import single
    from agent_gateway.application.optional_channels import OptionalChannels
    from agent_gateway.common import config as config_module
    from agent_gateway.cron import proactive_cron_sync

    events = []
    shutdown = asyncio.Event()
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    finalized_profile = DeploymentProfile(
        "personal", "", "", "websocket", shared_directory_layout=True,
        requires_initial_connection=True, agent_client_mode="websocket",
    )
    services = SimpleNamespace(
        credential_access=object(), auth_service_provider=lambda: None, credential_update_sink=object(),
        client=object(), third_agent=object(), agent_server_ext=object(), extension_registry=object(),
        message_handler=object(), im_inbound=object(), im_outbound=object(),
        cron_scheduler=object(), cron_controller=object(), heartbeat_controller=object(),
        heartbeat_service=object(), config_updater=None,
        channel_manager=SimpleNamespace(
            register_channel_with_inbound=Mock(), unregister_channel=Mock(),
        ),
        deployment_profile=finalized_profile, revocation=None,
        stop=AsyncMock(side_effect=lambda: events.append('services.stop')),
        start_preparation=Mock(),
    )
    monkeypatch.setattr(single, 'assemble_services', AsyncMock(return_value=services))
    from agent_gateway.application.channel_runtime import ChannelSpec
    from agent_gateway.channel_manager.catalog import describe
    from agent_gateway.routing.keys import ChannelKey

    web = SimpleNamespace(stop=AsyncMock(side_effect=lambda: events.append('web.stop')))
    web_factory = AsyncMock(return_value=web)
    web.mount_spec = ChannelSpec(
        key=ChannelKey('web', 'default'), config={}, factory=web_factory,
        mount=describe('web').mount, on_message=AsyncMock(),
    )
    homepage = asyncio.Event()
    assemble_web_mock = Mock(return_value=(web, homepage))
    monkeypatch.setattr(single, 'assemble_web', assemble_web_mock)

    async def start_web(*args):
        events.append('web.ready')
        return asyncio.create_task(asyncio.Event().wait())

    monkeypatch.setattr(single, 'start_web_core', start_web)
    runtime = SimpleNamespace(start=AsyncMock(side_effect=lambda: events.append('protocol.ready')), wait_until_closed=asyncio.Event().wait)
    tui = SimpleNamespace(
        protocol_runtime=runtime, specs=(),
        stop=AsyncMock(side_effect=lambda: events.append('tui.stop')),
    )
    assemble_tui_mock = AsyncMock(return_value=tui, side_effect=RuntimeError('TUI startup failed') if fail_tui else None)
    monkeypatch.setattr(single, 'assemble_tui_acp', assemble_tui_mock)
    monkeypatch.setattr(config_module, 'get_config', lambda: {})
    monkeypatch.setattr(proactive_cron_sync, 'sync_proactive_tick_job', AsyncMock())
    monkeypatch.setattr(single, 'shutdown_gateway_telemetry', AsyncMock(side_effect=lambda: events.append('telemetry.stop')))

    class Channels(OptionalChannels):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            assert kwargs['channel_manager'] is services.channel_manager
            assert kwargs['web_channel'] is web
            assert kwargs['homepage_request_dispatched'] is homepage
            assert kwargs['deployment_profile'] is finalized_profile
            events.append('optional.create')

        def start_a2a(self):
            events.append('optional.a2a')

        def install(self):
            events.append('optional.install')

        def schedule_initial_configuration(self):
            events.append('optional.schedule')
            return asyncio.create_task(asyncio.sleep(0))

        async def stop_configuration(self):
            events.append('optional.config.stop')

        async def stop_a2a(self):
            events.append('optional.a2a.stop')

        async def stop_channels(self):
            events.append('optional.channels.stop')

    monkeypatch.setattr(single, 'OptionalChannels', Channels)
    shutdown.set()
    from agent_gateway.startup.startup_context import StartupContext
    async def run():
        await single.run_single(StartupContext(
            agent_server_url='ws://example/ws', web_host='127.0.0.1', web_port=0, web_path='/ws',
            shutdown_event=shutdown, config_saved_factory=Mock(), restart_gateway=Mock(),
            process_start_t0=0.0, startup_import_phases=[],
            preprocessor=SimpleNamespace(with_credential_access=lambda access: object()),
            connect_with_retry=AsyncMock(),
        ))
    if fail_tui:
        with pytest.raises(RuntimeError, match='TUI startup failed'):
            await run()
        assert events == [
            'optional.create', 'web.ready', 'optional.config.stop', 'optional.a2a.stop',
            'web.stop', 'optional.channels.stop', 'services.stop', 'telemetry.stop',
        ]
        services.stop.assert_awaited_once()
        assert assemble_web_mock.call_args.kwargs['profile'] is finalized_profile
        return
    await run()
    assert events == [
        'optional.create', 'web.ready', 'optional.a2a', 'optional.install',
        'protocol.ready', 'optional.schedule', 'optional.config.stop',
        'optional.a2a.stop', 'tui.stop', 'web.stop', 'optional.channels.stop',
        'services.stop', 'telemetry.stop',
    ]
    assert assemble_web_mock.call_args.kwargs['profile'] is finalized_profile
    assert assemble_tui_mock.await_args.kwargs['profile'] is finalized_profile


async def test_single_shutdown_still_stops_services_after_a_channel_start_failed(monkeypatch):
    from agent_gateway.application import single
    from agent_gateway.application.optional_channels import OptionalChannels
    from agent_gateway.common import config as config_module
    from agent_gateway.cron import proactive_cron_sync

    events = []
    shutdown = asyncio.Event()
    manager = ChannelManager(SimpleNamespace())
    manager.pop_channels_by_id = Mock(return_value=[])
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    services = SimpleNamespace(
        credential_access=object(), auth_service_provider=lambda: None, credential_update_sink=object(),
        client=object(), third_agent=object(), agent_server_ext=SimpleNamespace(set_key_issuer=Mock()),
        extension_registry=object(), message_handler=object(), im_inbound=object(), im_outbound=object(),
        cron_scheduler=object(), cron_controller=object(), heartbeat_controller=object(),
        heartbeat_service=object(), config_updater=None, channel_manager=manager,
        deployment_profile=DeploymentProfile("personal", "", "", "websocket", requires_initial_connection=True),
        revocation=None,
        stop=AsyncMock(side_effect=lambda: events.append('services.stop')),
        start_preparation=Mock(),
    )
    monkeypatch.setattr(single, 'assemble_services', AsyncMock(return_value=services))
    from agent_gateway.application.channel_runtime import ChannelSpec
    from agent_gateway.routing.keys import ChannelKey

    web = SimpleNamespace(
        channel_id='web', on_message=Mock(),
        stop=AsyncMock(side_effect=lambda: events.append('web.stop')),
    )
    web.mount_spec = ChannelSpec(
        key=ChannelKey('web', 'default'), config={}, factory=AsyncMock(return_value=web),
        on_message=AsyncMock(),
    )
    homepage = asyncio.Event()
    homepage.set()
    monkeypatch.setattr(single, 'assemble_web', Mock(return_value=(web, homepage)))

    async def start_web(*args):
        events.append('web.ready')
        return asyncio.create_task(asyncio.Event().wait())

    monkeypatch.setattr(single, 'start_web_core', start_web)
    runtime = SimpleNamespace(start=AsyncMock(side_effect=lambda: events.append('protocol.ready')), wait_until_closed=asyncio.Event().wait)
    tui = SimpleNamespace(protocol_runtime=runtime, specs=(), stop=AsyncMock())
    monkeypatch.setattr(single, 'assemble_tui_acp', AsyncMock(return_value=tui))
    monkeypatch.setattr(config_module, 'get_config', lambda: {})
    monkeypatch.setattr(proactive_cron_sync, 'sync_proactive_tick_job', AsyncMock())
    monkeypatch.setattr(single, 'shutdown_gateway_telemetry', AsyncMock(side_effect=lambda: events.append('telemetry.stop')))

    owners = []

    class Channels(OptionalChannels):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            owners.append(self)

    monkeypatch.setattr(single, 'OptionalChannels', Channels)
    telegram = importlib.import_module('agent_gateway.channel_manager.im_platforms.telegram.telegram_connect')
    stopped = []

    class Channel:
        channel_id = 'telegram'

        def __init__(self, config, bus, *, im_platform_adapter=None):
            self.config = config
            self.on_message = Mock()

        async def start(self):
            raise RuntimeError('telegram start failed: invalid token')

        async def stop(self):
            stopped.append('telegram')

    monkeypatch.setattr(telegram, 'TelegramChannel', Channel)
    restart_gateway = Mock()
    from agent_gateway.startup.startup_context import StartupContext

    async def run():
        await single.run_single(StartupContext(
            agent_server_url='ws://example/ws', web_host='127.0.0.1', web_port=0, web_path='/ws',
            shutdown_event=shutdown, config_saved_factory=Mock(), restart_gateway=restart_gateway,
            process_start_t0=0.0, startup_import_phases=[],
            preprocessor=SimpleNamespace(with_credential_access=lambda access: object()),
            connect_with_retry=AsyncMock(),
        ))

    run_task = asyncio.create_task(run())
    while 'protocol.ready' not in events:
        await asyncio.sleep(0.01)
    await manager.set_conf('telegram', {'enabled': True, 'bot_token': 'test-token'})
    await _wait_done(_runtime_task(owners[0], 'telegram'))
    shutdown.set()
    await asyncio.wait_for(run_task, timeout=10)

    assert stopped == ['telegram']
    assert events == ['web.ready', 'protocol.ready', 'web.stop', 'services.stop', 'telemetry.stop']
    services.stop.assert_awaited_once()
    restart_gateway.assert_not_called()


async def test_web_proxy_reconfiguration_closes_old_resources_and_preserves_web_shutdown(monkeypatch):
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    from agent_gateway.channel_manager.protocol.web_proxy import web_proxy_listen
    from agent_gateway.extensions.agentos.registry_watcher import service
    from agent_gateway.common import config as config_module

    monkeypatch.setattr(config_module, 'get_config', lambda: {'gateway': {'agent_client': {'type': 'agentos_router'}}})
    manager_factory = Mock(side_effect=lambda channel, config: SimpleNamespace(
        start=Mock(), close_all=AsyncMock(), reconcile=AsyncMock(),
    ))
    watcher_factory = Mock(side_effect=lambda **values: SimpleNamespace(start=AsyncMock(), stop=AsyncMock(), enabled=True))
    monkeypatch.setattr(web_proxy_listen, 'WebPortManager', manager_factory)
    monkeypatch.setattr(service, 'RegistryWatcherService', watcher_factory)
    web = WebChannel(WebChannelConfig(host='127.0.0.1', port=0), _DummyBus())
    owner, manager = _owner(web_channel=web)
    owner._agent_server_ext.resolve_web_endpoint = AsyncMock(return_value='http://127.0.0.1:1')
    owner._agent_server_ext.release_web_endpoint = AsyncMock()
    try:
        await manager.set_conf('web_proxy', {'enabled': True})
        first_ports, first_watcher = web.web_port_manager, web.web_registry_watcher
        first_ports.start.assert_called_once()
        first_watcher.start.assert_awaited_once()
        await manager.set_conf('web_proxy', {'enabled': True, 'auth_enabled': False})
        first_ports.close_all.assert_awaited_once()
        first_watcher.stop.assert_awaited_once()
        assert manager_factory.call_count == 2
        second_ports, second_watcher = web.web_port_manager, web.web_registry_watcher
        ws_session = SimpleNamespace(closed=False, close=AsyncMock())
        http_session = SimpleNamespace(closed=False, close=AsyncMock())
        web.web_proxy_session = ws_session
        web.web_proxy_http_session = http_session
        await owner.stop_configuration()
        await owner.stop_a2a()
        second_watcher.stop.assert_not_awaited()
        await web.stop()
        await owner.stop_channels()
        second_ports.close_all.assert_awaited_once()
        second_watcher.stop.assert_awaited_once()
        ws_session.close.assert_awaited_once()
        http_session.close.assert_awaited_once()
    finally:
        await _close(owner)


async def test_web_proxy_start_failure_cleans_partial_resources_after_rollback(monkeypatch):
    from dataclasses import replace

    from agent_gateway.application.channel_runtime import LifecycleState
    from agent_gateway.channel_manager.protocol.web_proxy import web_proxy_listen
    from agent_gateway.common import config as config_module
    from agent_gateway.extensions.agentos.registry_watcher import service
    from agent_gateway.cron import factory
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    close_all = AsyncMock()
    watcher_stop = AsyncMock()

    class Manager:
        def __init__(self, channel, cfg):
            pass

        def start(self):
            pass

        async def close_all(self):
            await close_all()

        async def reconcile(self, desired):
            pass

    class Watcher:
        def __init__(self, *, etcd_endpoints, on_desired):
            self.enabled = True

        async def start(self):
            raise RuntimeError('etcd unavailable')

        async def stop(self):
            await watcher_stop()

    monkeypatch.setattr(web_proxy_listen, 'WebPortManager', Manager)
    monkeypatch.setattr(service, 'RegistryWatcherService', Watcher)
    monkeypatch.setattr(factory, 'load_cron_store_settings',
                       lambda cfg: SimpleNamespace(endpoints=['http://etcd:2379']))
    monkeypatch.setattr(config_module, 'get_config', lambda: {})
    web = SimpleNamespace()
    owner, manager = _owner(web_channel=web)
    owner._web_proxy_mount._deployment_profile = replace(
        resolve_deployment_profile(), agent_client_type='agentos_router',
    )
    owner._web_proxy_mount._agent_server_ext.resolve_web_endpoint = AsyncMock()
    mount = owner._web_proxy_mount
    try:
        with pytest.raises(RuntimeError, match='etcd unavailable'):
            await manager.set_conf('web_proxy', {'enabled': True})
    finally:
        await _close(owner)

    assert manager.get_conf('web_proxy') == {}
    assert manager.get_conf_revision('web_proxy') == 1
    assert close_all.await_count == 1
    assert watcher_stop.await_count == 1
    assert web.web_proxy_enabled is False
    assert web.web_resolver is None
    assert web.web_registry_watcher is None
    assert mount.runtime.state is LifecycleState.FAILED
    assert 'etcd unavailable' in mount.runtime.last_error


@pytest.mark.parametrize('replacement', [
    {'enabled': False}, {'enabled': True, 'bot_token': 'test-new-token'},
])
async def test_real_revision_edit_invalidates_retry_without_overwriting_user_choice(monkeypatch, replacement):
    from agent_gateway.application import optional_channels as module

    instances = _telegram(monkeypatch)
    owner, manager = _owner()
    sleeping = asyncio.Event()
    resume = asyncio.Event()

    async def sleep(delay):
        sleeping.set()
        await resume.wait()

    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(create_task=asyncio.create_task, sleep=sleep))
    owner._schedule_channel_config_retry('telegram', {'enabled': True, 'bot_token': 'test-old-token'}, expected_revision=0)
    await sleeping.wait()
    await manager.set_conf('telegram', replacement)
    resume.set()
    await asyncio.gather(*tuple(owner._channel_retry_tasks))
    assert manager.get_conf('telegram') == replacement
    assert len(instances) == (1 if replacement['enabled'] else 0)
    monkeypatch.setattr(module, 'asyncio', asyncio)
    await _close(owner)


def test_build_specs_keys_match_declared_instance_identity():
    from agent_gateway.routing.keys import ChannelKey

    owner, _ = _owner()
    feishu = owner._build_specs('feishu', {'apps': [
        {'enabled': True, 'app_id': 'cli_a', 'app_secret': 's'},
        {'enabled': True, 'app_id': 'cli_b', 'app_secret': 's'},
    ]})
    assert set(feishu) == {ChannelKey('feishu', 'cli_a'), ChannelKey('feishu', 'cli_b')}

    enterprise = owner._build_specs(
        'feishu_enterprise', {'bot-a': {'enabled': True, 'app_id': 'app-a', 'app_secret': 's'}},
    )
    assert set(enterprise) == {ChannelKey('feishu_enterprise:app-a', 'app-a')}

    xiaoyi = owner._build_specs(
        'xiaoyi', {'apps': [{'enabled': True, 'ak': 'a', 'sk': 's', 'agent_id': 'agent-a'}]},
    )
    assert set(xiaoyi) == {ChannelKey('xiaoyi', 'agent-a')}

    for family, section in (
        ('telegram', {'enabled': True, 'bot_token': 't'}),
        ('discord', {'enabled': True, 'bot_token': 't'}),
        ('wecom', {'enabled': True, 'bot_id': 'b', 'secret': 's'}),
    ):
        assert set(owner._build_specs(family, section)) == {ChannelKey(family, 'default')}


def test_dingtalk_keys_follow_real_channel_app_id_projection():
    from agent_gateway.channel_manager.im_platforms.dingtalk.configuration import dingtalk_channel_settings
    from agent_gateway.routing.keys import ChannelKey

    module = importlib.import_module('agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect')

    def keys(section):
        settings = dingtalk_channel_settings(section, api_base='https://api', oapi_base='https://oapi')
        # 用真实配置模型与真实 app_id 语义计算运行键，避免替身与实现共同漂移。
        return {
            ChannelKey('dingtalk', module.DingTalkChannel(
                module.DingTalkConfig.model_validate(item), Mock(),
            ).app_id)
            for item in settings
        }

    assert keys({'apps': [
        {'enabled': True, 'client_id': 'ordinary', 'client_secret': 's'},
        {'enabled': True, 'client_id': 'persistent', 'client_secret': 's', 'persistent_agent_id': 'agent-1'},
    ]}) == {ChannelKey('dingtalk', 'default'), ChannelKey('dingtalk', 'persistent')}

    # 默认选举按完整应用列表重算：普通应用换人后 default 键随之重投影。
    assert keys({'apps': [
        {'enabled': True, 'client_id': 'bound', 'client_secret': 's', 'persistent_agent_id': 'agent-2'},
        {'enabled': True, 'client_id': 'ordinary', 'client_secret': 's'},
    ]}) == {ChannelKey('dingtalk', 'bound'), ChannelKey('dingtalk', 'default')}
