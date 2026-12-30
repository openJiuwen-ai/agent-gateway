# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A failed file replacement must not advance a WeLink store."""
import json
import os
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.im_platforms.welink.welink_messages import WelinkHistoryMessage
from agent_gateway.channel_manager.im_platforms.welink.welink_poller import CursorStore, MembershipStore
from agent_gateway.channel_manager.im_platforms.welink.welink_reader import WelinkReader, write_checkpoint


def _store(path):
    if path.name == 'cursors.json':
        store = CursorStore(path)
        return store.set, store.get
    if path.name == 'membership.json':
        store = MembershipStore(path)

        def put(group, value):
            store.set(group, shared=True, assistants={value})

        def get(group):
            shared, assistants = store.get(group)
            assert shared and len(assistants) == 1
            return next(iter(assistants))

        return put, get
    return (lambda group, value: write_checkpoint(path, {group: value}),
            lambda group: json.loads(path.read_bytes())[group])


def _refuse(monkeypatch, path, code, count):
    attempts = []
    replace = Path.replace

    def blocked(staged, target):
        if target == path:
            attempts.append(staged)
            if len(attempts) <= count:
                error = PermissionError('refused')
                error.winerror = code
                raise error
        return replace(staged, target)

    monkeypatch.setattr(Path, 'replace', blocked)
    return attempts


@pytest.mark.parametrize('name', ['fanout-pending.json', 'cursors.json', 'membership.json'])
@pytest.mark.parametrize('code', [5, 32])
def test_transient_denial_retries_only_replacement(tmp_path, monkeypatch, name, code):
    path = tmp_path / name
    put, get = _store(path)
    put('g', '10')
    attempts = _refuse(monkeypatch, path, code, 3)
    syncs = []
    monkeypatch.setattr(os, 'fsync', syncs.append)
    put('g', '11')
    assert len(attempts) == 4 and len(set(attempts)) == 1
    assert len(syncs) == (1 if name == 'fanout-pending.json' else 0)
    assert get('g') == _store(path)[1]('g') == '11'
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('name', ['fanout-pending.json', 'cursors.json', 'membership.json'])
@pytest.mark.parametrize(('code', 'limit'), [(5, 4), (None, 1)])
def test_denied_publication_preserves_previous_state(tmp_path, monkeypatch, name, code, limit):
    path = tmp_path / name
    put, get = _store(path)
    put('g', '10')
    previous = path.read_bytes()
    with monkeypatch.context() as patch:
        attempts = _refuse(patch, path, code, 10)
        with pytest.raises(PermissionError, match='refused'):
            put('g', '11')
    assert path.read_bytes() == previous
    assert get('g') == _store(path)[1]('g') == '10'
    assert list(tmp_path.iterdir()) == [path]
    assert len(attempts) == limit
    if name != 'fanout-pending.json':
        put('other', '12')
        assert _store(path)[1]('g') == '10'


async def test_recovered_delivery_retries_cursor_replace_without_redelivery(tmp_path, monkeypatch):
    path = tmp_path / 'cursors.json'
    CursorStore(path).set('g', '10')
    pending = tmp_path / 'fanout-pending.json'
    message = WelinkHistoryMessage(message_id='11', group_id='g', sender_id='u', sender_name='U', text='text')
    write_checkpoint(pending, [{'message': asdict(message), 'targets': ['ak'],
                                'target_agents': {'ak': 'a'}, 'commit': True}])
    channel = SimpleNamespace(config=SimpleNamespace(agent_id='a'), _link=None, _deliver=AsyncMock(return_value=True))
    reader = WelinkReader(object(), 'reader', str(tmp_path), 4, {'ak': channel})
    reader._subscriptions.register('ak', 'a', 'g')
    attempts = _refuse(monkeypatch, path, 5, 1)
    await reader.scan()
    assert len(attempts) == 2
    channel._deliver.assert_awaited_once()
    assert CursorStore(path).get('g') == '11'
    assert json.loads(pending.read_bytes()) == []
