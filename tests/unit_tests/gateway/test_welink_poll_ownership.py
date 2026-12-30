# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A retired subscription poll must not overwrite its successor's state."""

import asyncio
import json
import threading
from contextvars import ContextVar
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.im_platforms.welink import welink_connect
from agent_gateway.channel_manager.im_platforms.welink.welink_cli import WelinkCli, WelinkCliResult
from agent_gateway.channel_manager.im_platforms.welink.welink_connect import WelinkChannel, WelinkConfig
from agent_gateway.channel_manager.im_platforms.welink.welink_poller import CursorStore, WelinkPoller
from agent_gateway.channel_manager.im_platforms.welink.welink_reader import WelinkReader
from agent_gateway.channel_manager.im_platforms.welink.welink_runtime import WelinkReaderSettings, WelinkRuntime
from agent_gateway.channel_manager.im_platforms.welink.welink_subscriptions import MentionSubscriptions


def _history(code, sender='dig_echo'):
    return WelinkCliResult(returncode=0, stdout=json.dumps({
        'resultCode': code,
        'messages': [{'messageId': '10', 'senderAccount': sender, 'text': 'hello'}],
    }), stderr='')


@pytest.fixture
def channel(tmp_path, monkeypatch):
    logged_in = WelinkCliResult(returncode=0, stdout='logged in\nUID: reader', stderr='')
    monkeypatch.setattr(WelinkCli, 'auth_status', lambda self: logged_in)
    MentionSubscriptions(tmp_path / 'mention-subscriptions.sqlite3', 'reader').register('key', 'a', 'g')
    CursorStore(tmp_path / 'cursors.json').set('g', '9')
    item = WelinkChannel(WelinkConfig(
        enabled=True, account='reader', agent_id='a', assistant_credential_id='key', credential_dir=str(tmp_path),
    ), None)
    item._deliver = AsyncMock(return_value=True)
    return item


@pytest.mark.parametrize('mode', ['shared', 'cancel', 'stop'])
@pytest.mark.parametrize('code', [0, 403], ids=['echo', 'revoked'])
async def test_retired_query_cannot_change_successor(tmp_path, monkeypatch, channel, mode, code):
    loop = asyncio.get_running_loop()
    entered, finished = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    read = WelinkPoller._read_history

    def query(self, group, cursor):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return _history(code)

    def observed(self, *args, **kwargs):
        try:
            return read(self, *args, **kwargs)
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(WelinkCli, 'query_history', query)
    monkeypatch.setattr(WelinkPoller, '_read_history', observed)
    runtime = WelinkRuntime()
    if mode == 'shared':
        runtime.replace_channels({'key': channel})
        await runtime.reconcile_reader(WelinkReaderSettings('reader', str(tmp_path)))
        task = runtime.reader_task
    else:
        task = asyncio.create_task(channel.start())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        if mode == 'shared':
            await asyncio.wait_for(runtime.stop_reader(), 2)
            assert task.cancelled()
        elif mode == 'cancel':
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        else:
            await asyncio.wait_for(channel.stop(), 2)
        assert not finished.is_set()
        db = tmp_path / 'mention-subscriptions.sqlite3'
        MentionSubscriptions(db, 'reader').register('new', 'b', 'g')
        CursorStore(tmp_path / 'cursors.json').set('g', '20')
        release.set()
        await asyncio.wait_for(finished.wait(), 3)
        if mode == 'stop':
            await asyncio.wait_for(task, 2)
        assert CursorStore(tmp_path / 'cursors.json').get('g') == '20'
        assert MentionSubscriptions(db, 'reader').targets('g') == {('key', 'a'), ('new', 'b')}
        assert not list(tmp_path.glob('*pending*.json'))
        channel._deliver.assert_not_awaited()
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.stop()


@pytest.mark.parametrize('code', [0, 403], ids=['echo', 'revoked'])
async def test_live_query_applies_only_its_group(tmp_path, monkeypatch, channel, code):
    db = tmp_path / 'mention-subscriptions.sqlite3'
    MentionSubscriptions(db, 'reader').register('key', 'a', 'other')
    monkeypatch.setattr(WelinkCli, 'query_history', lambda *args: _history(code))
    reader = WelinkReader(channel._cli, 'reader', str(tmp_path), 4, {'key': channel})
    await reader.scan()
    assert CursorStore(tmp_path / 'cursors.json').get('g') == ('9' if code == 403 else '10')
    assert MentionSubscriptions(db, 'reader').targets('g') == (set() if code == 403 else {('key', 'a')})
    assert MentionSubscriptions(db, 'reader').targets('other') == {('key', 'a')}
    channel._deliver.assert_not_awaited()


async def test_failed_revoke_backs_off_only_affected_group(tmp_path, monkeypatch, channel):
    db = tmp_path / 'mention-subscriptions.sqlite3'
    MentionSubscriptions(db, 'reader').register('key', 'a', 'other')
    queries = []

    def query(self, group, cursor):
        queries.append(group)
        return _history(403 if group == 'g' else 0)

    def unavailable(self, group):
        raise OSError('storage unavailable')

    monkeypatch.setattr(WelinkCli, 'query_history', query)
    monkeypatch.setattr(MentionSubscriptions, 'revoke', unavailable)
    reader = WelinkReader(channel._cli, 'reader', str(tmp_path), 4, {'key': channel})
    for _ in range(3):
        await reader.scan()
    assert queries == ['g', 'other', 'other']
    assert MentionSubscriptions(db, 'reader').targets('g') == {('key', 'a')}
    assert CursorStore(tmp_path / 'cursors.json').get('other') == '10'


@pytest.mark.parametrize('mode', ['cancel', 'stop'])
@pytest.mark.parametrize('operation', ['revoke', 'cursor', 'checkpoint', 'failed_checkpoint'])
async def test_shutdown_joins_one_started_write(tmp_path, monkeypatch, channel, operation, mode):
    loop = asyncio.get_running_loop()
    entered, finished = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    calls = []
    context = ContextVar('reader', default=None)
    target, name = {
        'revoke': (MentionSubscriptions, 'revoke'),
        'cursor': (CursorStore, 'set'),
    }.get(operation, (welink_connect, 'write_checkpoint'))
    write = getattr(target, name)

    def blocked(*args):
        calls.append((threading.get_ident(), context.get()))
        loop.call_soon_threadsafe(entered.set)
        try:
            assert release.wait(5)
            if operation == 'failed_checkpoint':
                raise OSError('storage unavailable')
            write(*args)
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(target, name, blocked)
    code = 403 if operation == 'revoke' else 0
    sender = 'dig_echo' if operation == 'cursor' else 'human'
    monkeypatch.setattr(WelinkCli, 'query_history', lambda *args: _history(code, sender))
    token = context.set('reader')
    task = asyncio.create_task(channel.start())
    context.reset(token)
    tasks = [task]
    try:
        await asyncio.wait_for(entered.wait(), 3)
        if mode == 'stop':
            tasks.append(asyncio.create_task(channel.stop()))
            await asyncio.sleep(0)
            assert not tasks[-1].done()
        else:
            for reason in ('first', 'again'):
                task.cancel(reason)
                await asyncio.sleep(0)
                assert not task.done()
        release.set()
        if mode == 'stop':
            await asyncio.wait_for(asyncio.gather(*tasks), 3)
        else:
            with pytest.raises(asyncio.CancelledError, match='first'):
                await asyncio.wait_for(task, 3)
        assert len(calls) == 1 and calls[0][0] != threading.get_ident()
        assert calls[0][1] == 'reader'
        if operation == 'revoke':
            assert MentionSubscriptions(tmp_path / 'mention-subscriptions.sqlite3', 'reader').targets('g') == set()
        elif operation == 'cursor':
            assert CursorStore(tmp_path / 'cursors.json').get('g') == '10'
        elif operation == 'failed_checkpoint':
            assert not list(tmp_path.glob('registered-pending-*.json'))
        else:
            path, = tmp_path.glob('registered-pending-*.json')
            assert json.loads(path.read_text(encoding='utf-8'))[0]['message_id'] == '10'
        channel._deliver.assert_not_awaited()
    finally:
        release.set()
        for current in tasks:
            current.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if calls:
            await asyncio.wait_for(finished.wait(), 3)


@pytest.mark.parametrize('outcome', ['handled', 'rejected', 'retryable', 'self_stop'])
async def test_stop_settles_current_delivery_before_restart(tmp_path, monkeypatch, channel, outcome):
    entered, release = asyncio.Event(), asyncio.Event()
    seen = []

    async def handle(event):
        seen.append(event['message_id'])
        entered.set()
        if outcome == 'self_stop':
            await first.stop()
            return 'handled'
        await release.wait()
        return outcome

    first = WelinkChannel(channel.config, None)
    first.set_inbound_handler(handle)
    monkeypatch.setattr(WelinkCli, 'query_history', lambda *args: _history(0, 'human'))
    tasks = [asyncio.create_task(first.start())]
    try:
        await asyncio.wait_for(entered.wait(), 3)
        if outcome != 'self_stop':
            tasks.append(asyncio.create_task(first.stop()))
            await asyncio.sleep(0)
            stopped_early = tasks[-1].done()
            release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 3)
        retry = outcome == 'retryable'
        assert CursorStore(tmp_path / 'cursors.json').get('g') == ('9' if retry else '10')
        path, = tmp_path.glob('registered-pending-*.json')
        pending = json.loads(path.read_text(encoding='utf-8'))
        assert [m['message_id'] for m in pending] == (['10'] if retry else [])

        polled = asyncio.Event()
        loop = asyncio.get_running_loop()

        def next_query(self, group, cursor):
            loop.call_soon_threadsafe(polled.set)
            return _history(0, 'human')

        async def replay(event):
            seen.append(event['message_id'])
            polled.set()
            return 'handled'

        monkeypatch.setattr(WelinkCli, 'query_history', next_query)
        second = WelinkChannel(channel.config, None)
        second.set_inbound_handler(replay)
        tasks.append(asyncio.create_task(second.start()))
        await asyncio.wait_for(polled.wait(), 3)
        await asyncio.wait_for(second.stop(), 3)
        assert seen == (['10', '10'] if retry else ['10'])
        if outcome != 'self_stop':
            assert not stopped_early
    finally:
        release.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_stop_waits_for_ack_checkpoint_and_leaves_next_message(tmp_path, monkeypatch, channel):
    loop = asyncio.get_running_loop()
    delivering, accept, writing = asyncio.Event(), asyncio.Event(), asyncio.Event()
    release = threading.Event()
    write = welink_connect.write_checkpoint

    def checkpoint(path, pending):
        if len(pending) == 1:
            loop.call_soon_threadsafe(writing.set)
            assert release.wait(5)
        write(path, pending)

    async def deliver(message):
        delivering.set()
        await accept.wait()
        return True

    history = WelinkCliResult(returncode=0, stderr='', stdout=json.dumps({
        'messages': [{'messageId': i, 'senderAccount': 'human', 'text': i} for i in ('10', '11')],
    }))
    channel._deliver.side_effect = deliver
    monkeypatch.setattr(WelinkCli, 'query_history', lambda *args: history)
    monkeypatch.setattr(welink_connect, 'write_checkpoint', checkpoint)
    tasks = [asyncio.create_task(channel.start())]
    try:
        await asyncio.wait_for(delivering.wait(), 3)
        stop = asyncio.create_task(channel.stop())
        tasks.append(stop)
        await asyncio.sleep(0)
        assert not stop.done()
        accept.set()
        await asyncio.wait_for(writing.wait(), 3)
        assert not stop.done()
        release.set()
        await asyncio.wait_for(stop, 3)
        path, = tmp_path.glob('registered-pending-*.json')
        assert [m['message_id'] for m in json.loads(path.read_text(encoding='utf-8'))] == ['11']
        assert CursorStore(tmp_path / 'cursors.json').get('g') == '10'
        await asyncio.wait_for(tasks[0], 3)
        channel._deliver.assert_awaited_once()
    finally:
        accept.set()
        release.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
