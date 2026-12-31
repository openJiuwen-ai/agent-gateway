# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A rejected history request cannot withdraw a later group mention."""
import asyncio
import json
import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.im_platforms.welink import welink_connect
from agent_gateway.channel_manager.im_platforms.welink.welink_assistant_link import Mention
from agent_gateway.channel_manager.im_platforms.welink.welink_cli import WelinkCliResult
from agent_gateway.channel_manager.im_platforms.welink.welink_connect import WelinkChannel, WelinkConfig
from agent_gateway.channel_manager.im_platforms.welink.welink_reader import WelinkReader
from agent_gateway.channel_manager.im_platforms.welink.welink_subscriptions import MentionSubscriptions


def _response(code=403, returncode=0):
    return SimpleNamespace(returncode=returncode, stdout=json.dumps({'resultCode': code, 'messages': []}))


def _channel(root, key, *, shared=True):
    channel = WelinkChannel(WelinkConfig(
        enabled=True, account='Reader', agent_id=key, assistant_credential_id='ak-' + key,
        shared_reader=shared, reader_credential_dir=str(root), credential_dir=str(root / key),
    ), None)
    channel._deliver = AsyncMock(return_value=True)
    return channel


async def test_mentions_during_history_survive_rejection_and_restart(tmp_path):
    started, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    calls = []

    def query(group, cursor):
        calls.append((group, cursor))
        loop.call_soon_threadsafe(started.set)
        if not release.wait(5):
            raise TimeoutError
        return _response()

    channels = {'ak-' + key: _channel(tmp_path, key) for key in 'abc'}
    cli = SimpleNamespace(query_history=query)
    reader = WelinkReader(cli, 'reader', str(tmp_path), 4, channels)
    store = MentionSubscriptions(tmp_path / 'mention-subscriptions.sqlite3', 'READER')
    for key in ('a', 'c', 'offline'):
        store.register('ak-' + key, key, 'g')
    task = asyncio.create_task(reader.scan())
    try:
        await asyncio.wait_for(started.wait(), 3)
        for key in ('a', 'b'):
            assert await channels['ak-' + key]._on_mention(Mention(
                message_id='m-' + key, group_id='g', sender_id='human', sender_name='Human',
                text='hello', tool_session_id='', trace_id='',
            ))
    finally:
        release.set()
        await task

    assert store.targets('g') == {('ak-a', 'a'), ('ak-b', 'b')}
    restarted = WelinkReader(cli, 'reader', str(tmp_path), 4, channels)
    await restarted.scan()
    await restarted.scan()
    assert calls == [('g', None), ('g', None)]
    assert store.targets('g') == set()
    assert not (tmp_path / 'cursors.json').exists()
    assert [c._deliver.await_count for c in channels.values()] == [1, 1, 0]


async def test_standalone_remention_during_failed_cli_is_not_lost(tmp_path, monkeypatch):
    channel = _channel(tmp_path, 'a', shared=False)
    store = MentionSubscriptions(tmp_path / 'mention-subscriptions.sqlite3', 'reader')
    store.register('ak-a', 'a', 'g')
    calls = []

    def query(group, cursor):
        calls.append(group)
        if len(calls) == 1:
            store.register('ak-a', 'a', group)
        return _response('403', returncode=1)

    async def stop_after_tick(delay):
        await channel.stop()

    logged_in = WelinkCliResult(returncode=0, stdout='logged in\nUID: Reader', stderr='')
    channel._cli = SimpleNamespace(query_history=query, auth_status=lambda: logged_in)
    monkeypatch.setattr(welink_connect, 'asyncio', SimpleNamespace(to_thread=asyncio.to_thread, sleep=stop_after_tick))
    await channel.start()
    assert store.targets('g') == {('ak-a', 'a')}
    await channel.start()
    assert calls == ['g', 'g']
    assert store.targets('g') == set()
    channel._deliver.assert_not_awaited()


@pytest.mark.parametrize('refresh', [False, True])
def test_four_column_database_and_legacy_writer(tmp_path, refresh):
    path = tmp_path / 'mention-subscriptions.sqlite3'
    insert = 'INSERT OR IGNORE INTO subscriptions VALUES (?,?,?,?)'
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute('CREATE TABLE subscriptions (account TEXT, credential TEXT, agent TEXT, group_id TEXT, '
                     'PRIMARY KEY(account, credential, agent, group_id))')
        conn.execute(insert, ('reader', 'ak-a', 'a', 'g'))
        conn.execute(insert, ('reader', 'ak-a', 'previous', 'g'))
        conn.execute(insert, ('reader', 'ak-a', 'a', 'other'))
        conn.execute(insert, ('other', 'ak-a', 'a', 'g'))

    def query(group, cursor):
        if refresh:
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute(insert, ('reader', 'ak-a', 'a', group))
                conn.execute(insert, ('reader', 'ak-b', 'b', group))
        return _response()

    reader = WelinkReader(SimpleNamespace(query_history=query), 'reader', str(tmp_path), 4,
                          {'ak-a': _channel(tmp_path, 'a')})
    assert reader._poller.poll() == []
    store = MentionSubscriptions(path, 'reader')
    assert store.targets('g') == ({('ak-a', 'a'), ('ak-b', 'b')} if refresh else set())
    assert store.targets('other') == {('ak-a', 'a')}
    assert MentionSubscriptions(path, 'other').targets('g') == {('ak-a', 'a')}


def test_older_reader_cannot_revoke_same_identity_after_table_empties(tmp_path):
    channels = {'ak-a': _channel(tmp_path, 'a')}
    store = MentionSubscriptions(tmp_path / 'mention-subscriptions.sqlite3', 'reader')
    store.register('ak-a', 'a', 'g')
    during = []

    def query(group, cursor):
        newer = WelinkReader(SimpleNamespace(query_history=lambda *_: _response()), 'reader', str(tmp_path), 4, channels)
        newer._poller.poll()
        during.append(store.targets(group))
        store.register('ak-a', 'a', group)
        return _response()

    older = WelinkReader(SimpleNamespace(query_history=query), 'reader', str(tmp_path), 4, channels)
    older._poller.poll()
    assert during == [set()]
    assert store.targets('g') == {('ak-a', 'a')}


@pytest.mark.parametrize('code', [403, 429])
def test_rolled_back_mention_does_not_refresh_subscription(tmp_path, code):
    store = MentionSubscriptions(tmp_path / 'mention-subscriptions.sqlite3', 'reader')
    store.register('ak-a', 'a', 'g')
    calls = []

    def query(group, cursor):
        with closing(sqlite3.connect(store.path)) as conn:
            conn.execute('INSERT OR IGNORE INTO subscriptions VALUES (?,?,?,?)', ('reader', 'ak-a', 'a', group))
            conn.rollback()
        calls.append(group)
        return _response(code)

    reader = WelinkReader(SimpleNamespace(query_history=query), 'reader', str(tmp_path), 4,
                          {'ak-a': _channel(tmp_path, 'a')})
    reader._poller.poll()
    assert calls == ['g']
    assert store.targets('g') == (set() if code == 403 else {('ak-a', 'a')})


def test_independent_snapshots_and_revision_cleanup(tmp_path):
    store = MentionSubscriptions(tmp_path / 'mention-subscriptions.sqlite3', 'reader')
    store.register('ak-a', 'a', 'g')
    older = store.snapshot({'ak-a': 'a'})
    store.register('ak-a', 'a', 'g')
    newer = store.snapshot({'ak-a': 'a'})
    older.revoke('g')
    assert store.targets('g') == {('ak-a', 'a')}
    with closing(sqlite3.connect(store.path)) as conn:
        assert conn.execute('SELECT count(*) FROM subscription_revisions').fetchone() == (1,)
        newer.revoke('g')
        assert conn.execute('SELECT count(*) FROM subscription_revisions').fetchone() == (0,)
    assert store.targets('g') == set()


async def test_mention_waits_for_registration_off_loop_and_propagates_write_failure(tmp_path, monkeypatch):
    channel = _channel(tmp_path, 'a')
    store = MentionSubscriptions(tmp_path / 'mention-subscriptions.sqlite3', 'reader')
    mention = Mention(message_id='m', group_id='g', sender_id='human', sender_name='Human',
                      text='hello', tool_session_id='', trace_id='')
    threads = []
    register = MentionSubscriptions.register

    def track(*args):
        threads.append(threading.get_ident())
        return register(*args)

    async def deliver(*args, **kwargs):
        assert store.targets('g') == {('ak-a', 'a')}
        return True

    monkeypatch.setattr(MentionSubscriptions, 'register', track)
    channel._deliver.side_effect = deliver
    assert await channel._on_mention(mention)
    assert len(threads) == 1 and threads[0] != threading.get_ident()
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("""
            CREATE TRIGGER reject_refresh BEFORE INSERT ON subscription_revisions
            BEGIN SELECT RAISE(ABORT, 'write failed'); END
        """)
        before = conn.execute('SELECT revision FROM subscription_revisions').fetchall()
    with pytest.raises(sqlite3.IntegrityError, match='write failed'):
        await channel._on_mention(mention)
    with closing(sqlite3.connect(store.path)) as conn:
        assert before and conn.execute('SELECT revision FROM subscription_revisions').fetchall() == before
    channel._deliver.assert_awaited_once()
