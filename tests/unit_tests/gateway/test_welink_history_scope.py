# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A cursor-relative reply cannot establish another assistant's first observation."""
import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager.im_platforms.welink.welink_connect import WelinkChannel, WelinkConfig
from agent_gateway.channel_manager.im_platforms.welink.welink_reader import WelinkReader, write_checkpoint
from agent_gateway.channel_manager.im_platforms.welink.welink_runtime import WelinkRuntime
from agent_gateway.channel_manager.im_platforms.welink.welink_subscriptions import MentionSubscriptions


def _history(*ids, code=0):
    rows = [{'messageId': str(i), 'senderAccount': 'human' if i != 12 else 'dig_echo',
             'text': f'message {i}', 'serverSendTime': 1767225600000 + i * 1000} for i in ids]
    return SimpleNamespace(returncode=0, stdout=json.dumps({'resultCode': code, 'messages': rows}))


def _channel(root, credential, agent, events, *, retry=False):
    channel = WelinkChannel(WelinkConfig(
        account='reader', agent_id=agent, assistant_credential_id=credential, shared_reader=True,
        reader_credential_dir=str(root), credential_dir=str(root / agent),
    ), None)

    async def receive(event):
        events.append((event['expected_agent_id'], event['message_id'],
                       event['first_observation'], event['visible_from']))
        return 'retryable' if retry else 'handled'

    channel.set_inbound_handler(receive)
    return channel


@pytest.mark.parametrize('change', ['subscribe', 'enable', 'reassign'])
@pytest.mark.parametrize('increment', [(), (11,)], ids=['empty', 'new-message'])
async def test_subscription_during_incremental_query_waits_for_latest_page(tmp_path, change, increment):
    started, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    events, calls = [], []

    def query(group, cursor):
        calls.append((group, cursor))
        if len(calls) == 1:
            return _history(9)
        if len(calls) == 2:
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            return _history(*increment)
        return _history() if cursor else _history(12, *increment, 10, 9)

    runtime = WelinkRuntime()
    a = _channel(tmp_path, 'ak-a', 'a', events)
    b = _channel(tmp_path, 'ak-b', 'b', events)
    before = {'ak-a': a}
    if change == 'subscribe':
        before['ak-b'] = b
    elif change == 'reassign':
        before['ak-b'] = _channel(tmp_path, 'ak-b', 'previous', events)
    runtime.replace_channels(before)
    subscriptions = MentionSubscriptions(tmp_path / 'mention-subscriptions.sqlite3', 'reader')
    observations = tmp_path / 'assistant-observations.json'
    cursors = tmp_path / 'cursors.json'
    write_checkpoint(cursors, {'g': '10'})
    subscriptions.register('ak-a', 'a', 'g')
    if change != 'subscribe':
        subscriptions.register('ak-b', 'b', 'g')
    if change == 'reassign':
        subscriptions.register('ak-b', 'previous', 'g')
    cli = SimpleNamespace(query_history=query)
    reader = WelinkReader(cli, 'reader', str(tmp_path), 4, runtime.channel_view)
    # Exercise the same poller twice: its previous latest page must not leak into the increment.
    await reader.scan()
    seen = json.loads(observations.read_text(encoding='utf-8'))
    assert seen == [json.dumps([key, item.config.agent_id, 'g']) for key, item in before.items() if item is not b]
    events.clear()
    task = asyncio.create_task(reader.scan())
    try:
        await asyncio.wait_for(started.wait(), 3)
        if change == 'subscribe':
            subscriptions.register('ak-b', 'b', 'g')
        else:
            runtime.replace_channels({'ak-a': a, 'ak-b': b})
    finally:
        release.set()
        await task

    expected = [('a', '11', False, None)] if increment else []
    assert calls == [('g', None), ('g', '10')]
    assert events == expected
    assert json.loads(observations.read_text(encoding='utf-8')) == seen
    assert json.loads(cursors.read_text(encoding='utf-8')) == {'g': '11' if increment else '10'}

    restarted = WelinkReader(cli, 'reader', str(tmp_path), 4, runtime.channel_view)
    await restarted.scan()
    assert calls[-1] == ('g', None)
    assert events == expected + [('b', str(i), True, '2026-01-01T00:00:09+00:00')
                                 for i in (9, 10, *increment)]
    assert json.dumps(['ak-b', 'b', 'g']) in json.loads(observations.read_text(encoding='utf-8'))
    await restarted.scan()
    assert calls == [('g', None), ('g', '10'), ('g', None), ('g', '12')]


async def test_empty_latest_page_completes_observation_but_failure_does_not(tmp_path):
    calls, events = [], []
    replies = iter([_history(code=429), _history(), _history(11)])

    def query(group, cursor):
        calls.append(cursor)
        return next(replies)

    cli = SimpleNamespace(query_history=query)
    channels = {'ak': _channel(tmp_path, 'ak', 'a', events)}
    write_checkpoint(tmp_path / 'cursors.json', {'g': '10'})
    reader = WelinkReader(cli, 'reader', str(tmp_path), 4, channels)
    reader._subscriptions.register('ak', 'a', 'g')
    await reader.scan()
    observations = tmp_path / 'assistant-observations.json'
    assert not observations.exists()
    restarted = WelinkReader(cli, 'reader', str(tmp_path), 4, channels)
    await restarted.scan()
    assert json.loads(observations.read_text(encoding='utf-8')) == [json.dumps(['ak', 'a', 'g'])]
    await restarted.scan()
    assert calls == [None, None, '10']
    assert events == [('a', '11', False, None)]


async def test_unaccepted_latest_page_survives_restart_without_requery(tmp_path):
    events = []
    channels = {'ak': _channel(tmp_path, 'ak', 'a', events, retry=True)}
    write_checkpoint(tmp_path / 'cursors.json', {'g': '10'})
    cli = SimpleNamespace(query_history=lambda group, cursor: _history(9))
    reader = WelinkReader(cli, 'reader', str(tmp_path), 4, channels)
    reader._subscriptions.register('ak', 'a', 'g')
    await reader.scan()
    observations = tmp_path / 'assistant-observations.json'
    pending = tmp_path / 'fanout-pending.json'
    assert not observations.exists()
    assert json.loads(pending.read_text(encoding='utf-8'))[0]['targets'] == ['ak']
    channels['ak'] = _channel(tmp_path, 'ak', 'a', events)
    restarted = WelinkReader(object(), 'reader', str(tmp_path), 4, channels)
    await restarted.scan()
    assert events == [('a', '9', True, '2026-01-01T00:00:09+00:00')] * 2
    assert json.loads(observations.read_text(encoding='utf-8')) == [json.dumps(['ak', 'a', 'g'])]
    assert json.loads(pending.read_text(encoding='utf-8')) == []
