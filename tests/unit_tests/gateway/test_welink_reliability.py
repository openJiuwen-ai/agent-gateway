"""Regression cases for retry, membership revocation and reply correlation."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager.im_platforms.welink.welink_connect import WelinkChannel, WelinkConfig
from agent_gateway.channel_manager.im_platforms.welink.welink_poller import CursorStore, MembershipStore, WelinkPoller
from agent_gateway.channel_manager.im_platforms.welink.welink_messages import WelinkHistoryMessage
from agent_gateway.channel_manager.im_platforms.welink.welink_assistant_link import AssistantLink, _QaSlot, _match_key


def result(payload, code=0):
    return SimpleNamespace(stdout=json.dumps(payload), stderr='', returncode=code, ok=code == 0)


class MemberCli:
    def __init__(self):
        self.members = result({'respData': [{'memberAccount': 'reader', 'memberType': 'TYPE_NORMAL'}]})
        self.history_calls = 0
        self.member_calls = 0

    def query_recent_conversations(self):
        return result({'conversations': [{'groupId': 'g', 'type': 'group'}]})

    def query_group_members(self, group_id):
        self.member_calls += 1
        return self.members

    def query_history(self, group_id, cursor):
        self.history_calls += 1
        return result({'messages': [{'messageId': '12', 'senderAccount': 'human', 'text': 'hello'}]})


def test_shared_group_is_rechecked_and_removed_assistant_stops_reads(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr('time.time', lambda: clock[0])
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    membership = MembershipStore(tmp_path / 'membership.json')
    membership.set('g', shared=True, assistants={'dig_reader_assistant'})
    cli = MemberCli()
    poller = WelinkPoller(cli, 'reader', CursorStore(tmp_path / 'cursor.json'), membership=membership)
    assert poller.poll()
    clock[0] += 61
    poller.poll()
    assert cli.member_calls == 1
    before = cli.history_calls
    for _ in range(3):
        poller.poll()
    assert cli.history_calls == before


def test_failed_membership_refresh_keeps_grace_then_expires_across_restart(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr('time.time', lambda: clock[0])
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    membership = MembershipStore(tmp_path / 'membership.json')
    membership.set('g', shared=True, assistants={'dig_reader_assistant'})
    cli = MemberCli()
    cli.members = result({}, 429)
    poller = WelinkPoller(cli, 'reader', CursorStore(tmp_path / 'cursor.json'), membership=membership)
    clock[0] += 61
    poller.poll()
    assert poller.poll(), 'one failed refresh must not immediately revoke recent access'
    clock[0] += 600
    restarted = WelinkPoller(cli, 'reader', CursorStore(tmp_path / 'cursor.json'))
    before = cli.history_calls
    for _ in range(3):
        assert restarted.poll() == []
    assert cli.history_calls == before


def test_failed_delivery_retries_same_batch_before_polling_new_messages(tmp_path, monkeypatch):
    channel = WelinkChannel(WelinkConfig(account='reader', agent_id='mate', credential_dir=str(tmp_path)), None)
    channel._running = True
    channel._auth_ok_at = 10**15
    seen = []
    class Poller:
        def __init__(self):
            self.calls = 0
            self.committed = []
        def read_registered(self):
            self.calls += 1
            return [WelinkHistoryMessage(message_id=str(self.calls), sender_id='u', sender_name='U', text='hello', group_id='g')]
        def commit(self, group_id, message_id):
            self.committed.append(message_id)
    poller = Poller()
    async def handler(event):
        seen.append(event['message_id'])
        if len(seen) == 1:
            return 'retryable'
        channel._running = False
        return 'handled'
    async def no_sleep(*args):
        return None
    monkeypatch.setattr(asyncio, 'sleep', no_sleep)
    channel.set_inbound_handler(handler)
    asyncio.run(channel._poll_loop(poller))
    assert seen == ['1', '1']
    assert poller.committed == ['1']


def slot(message_id='mention-1', *, group_id='g', sender_id='u', text='@mate hello'):
    return _QaSlot(
        message_id=message_id, group_id=group_id, match_key=_match_key(group_id, sender_id, text),
        tool_session_id='session', trace_id='trace', reply_message_id='reply', part_id='part',
        opened=True, created_at=0, accepted=True,
    )


def test_other_message_never_consumes_the_only_mention_slot():
    link = AssistantLink('ak', 'sk')
    link._add_slot_locked(slot())
    assert link._take_slot('other', 'g') is None
    assert link._take_slot('mention-1', 'other-group') is None
    assert link._take_slot('mention-1', 'g').reply_message_id == 'reply'


def test_reply_without_source_uses_oldest_remaining_slot_in_its_group():
    link = AssistantLink('ak', 'sk')
    link._add_slot_locked(slot('unrelated', group_id='other'))
    link._add_slot_locked(slot('first'))
    link._add_slot_locked(slot('second'))
    link._add_slot_locked(slot('third'))

    assert link._take_slot('second', 'g').message_id == 'second'
    assert link._take_slot('', 'g').message_id == 'first'
    assert link._take_slot('', 'g').message_id == 'third'
    assert link._take_slot('', 'g') is None
    assert link._take_slot('', 'other').message_id == 'unrelated'


def test_history_alias_preserves_original_mention_key():
    link = AssistantLink('ak', 'sk')
    link._add_slot_locked(slot())
    assert link.claim_polled('g', 'history-1', 'hello', sender_id='u') is True
    assert link._take_slot('mention-1', 'g').reply_message_id == 'reply'
    link._add_slot_locked(slot())
    assert not link.claim_polled('g', 'history-2', 'hello', sender_id='u')
    assert link._take_slot('history-1', 'g').reply_message_id == 'reply'


def test_same_text_from_another_sender_is_not_an_alias():
    link = AssistantLink('ak', 'sk')
    link._add_slot_locked(slot())
    assert link.claim_polled('g', 'history-1', 'hello', sender_id='other') is False


def test_inflight_mention_is_not_acknowledged_before_request_acceptance():
    link = AssistantLink('ak', 'sk')
    pending = slot()
    pending.accepted = False
    link._add_slot_locked(pending)
    assert link.claim_polled('g', 'history-1', 'hello', sender_id='u') is False
    assert link.canonical_message_id('g', 'history-1') == 'mention-1'
    pending.accepted = True
    assert link.claim_polled('g', 'history-1', 'hello', sender_id='u')


@pytest.mark.parametrize('remove', ['reply', 'oldest', 'close', 'abort', 'expire'])
def test_ambiguous_history_waits_for_one_remaining_mention(remove, monkeypatch):
    monkeypatch.setattr(
        'agent_gateway.channel_manager.im_platforms.welink.welink_assistant_link.time',
        SimpleNamespace(monotonic=lambda: 5.0),
    )
    link = AssistantLink('ak', 'sk', slot_ttl_seconds=5)
    link._add_slot_locked(slot('old'))
    link._add_slot_locked(replace(slot('unrelated', group_id='other'), tool_session_id='other'))
    link._add_slot_locked(replace(slot('new'), tool_session_id='other', created_at=1.0))
    socket = SimpleNamespace(send=lambda raw: None)

    assert not link.claim_polled('g', 'history', 'hello', sender_id='u')
    assert link.canonical_message_id('g', 'history') == 'history'
    if remove == 'reply':
        link._take_slot('old', 'g')
    elif remove == 'oldest':
        link._take_slot('', 'g')
    elif remove == 'close':
        link._close_slot(socket, 'old', quiet=True)
    elif remove == 'abort':
        link._drop_session('session')
    else:
        link._expire_slots(socket)

    assert link.claim_polled('g', 'history', '@mate h e\u200bllo', sender_id='u')
    assert link.canonical_message_id('g', 'history') == 'new'
    assert not link.claim_polled('g', 'duplicate', 'hello', sender_id='u')
    assert link._take_slot('history', 'g').message_id == 'new'


def test_expiry_closes_only_due_slots_in_opening_order(monkeypatch):
    monkeypatch.setattr(
        'agent_gateway.channel_manager.im_platforms.welink.welink_assistant_link.time',
        SimpleNamespace(monotonic=lambda: 5.0),
    )
    link = AssistantLink('ak', 'sk', slot_ttl_seconds=5)
    link._add_slot_locked(replace(slot('first'), tool_session_id='one'))
    link._add_slot_locked(replace(slot('second', group_id='other'), tool_session_id='two'))
    link._add_slot_locked(replace(slot('live'), created_at=0.1))
    frames = []

    def send(raw):
        assert not link._lock.locked()
        frame = json.loads(raw)
        frames.append((frame['toolSessionId'], frame.get('event', frame)['type']))

    link._expire_slots(SimpleNamespace(send=send))

    assert frames == [('one', 'step.done'), ('one', 'tool_done'), ('two', 'step.done'), ('two', 'tool_done')]
    assert link.claim_polled('g', 'history', 'hello', sender_id='u')
    assert link._take_slot('history', 'g').message_id == 'live'
    assert link._take_slot('', 'other') is None


def test_failed_expiry_send_leaves_remaining_tasks_for_reconnect():
    link = AssistantLink('ak', 'sk', slot_ttl_seconds=0)
    link._add_slot_locked(slot('first'))
    link._add_slot_locked(replace(slot('second'), tool_session_id='remaining'))

    def disconnect(raw):
        raise OSError('disconnected')

    with pytest.raises(OSError, match='disconnected'):
        link._expire_slots(SimpleNamespace(send=disconnect))

    frames = []
    link._expire_slots(SimpleNamespace(send=lambda raw: frames.append(json.loads(raw))))
    assert [(frame['toolSessionId'], frame['type']) for frame in frames] == [
        ('remaining', 'tool_event'), ('remaining', 'tool_done'),
    ]
    assert not link._slots
    assert not link._unclaimed


def test_history_alias_can_be_rebound_after_task_closes():
    link = AssistantLink('ak', 'sk')
    link._add_slot_locked(slot('first'))
    assert link.claim_polled('g', 'history', 'hello', sender_id='u')
    link._drop_session('session')
    link._add_slot_locked(slot('second'))
    assert link.claim_polled('g', 'history', 'hello', sender_id='u')
    assert link.canonical_message_id('g', 'history') == 'second'
    link._add_slot_locked(slot('first'))
    assert link.claim_polled('g', 'another', 'hello', sender_id='u')
    assert link.canonical_message_id('g', 'another') == 'first'


def test_history_matching_skips_empty_text_and_missing_sender():
    link = AssistantLink('ak', 'sk')
    link._add_slot_locked(slot(text='@mate \u200b'))
    link._add_slot_locked(slot('unknown', sender_id=''))
    assert not link.claim_polled('g', 'no-text', '@mate', sender_id='u')
    assert not link.claim_polled('g', 'no-sender', 'hello')
    assert link.claim_polled('g', 'mention-1', '')


def test_permanently_rejected_message_is_skipped(tmp_path):
    channel = WelinkChannel(WelinkConfig(account='reader', agent_id='mate', credential_dir=str(tmp_path)), None)
    async def reject(event):
        return 'rejected'
    channel.set_inbound_handler(reject)
    bad = WelinkHistoryMessage(message_id='bad', sender_id='u', sender_name='U', text='bad', group_id='g')
    assert asyncio.run(channel._deliver(bad)) is True


def test_unaccepted_batch_survives_gateway_restart(tmp_path, monkeypatch):
    class Poller:
        def __init__(self, identifier):
            self.identifier = identifier
            self.committed = []
        def read_registered(self):
            return [WelinkHistoryMessage(message_id=self.identifier, sender_id='u', sender_name='U', text='hello', group_id='g')]
        def commit(self, group, identifier):
            self.committed.append(identifier)
    async def no_sleep(*args):
        return None
    monkeypatch.setattr(asyncio, 'sleep', no_sleep)
    seen = []
    for status, identifier in [('retryable', '12'), ('handled', '30')]:
        channel = WelinkChannel(WelinkConfig(account='reader', agent_id='mate', credential_dir=str(tmp_path)), None)
        channel._running = True
        channel._auth_ok_at = 10**15
        async def handler(event):
            seen.append(event['message_id'])
            channel._running = False
            return status
        channel.set_inbound_handler(handler)
        poller = Poller(identifier)
        asyncio.run(channel._poll_loop(poller))
    assert seen == ['12', '12']
    assert poller.committed == ['12']


def test_unrelated_answer_is_active_push_while_aligned_answer_uses_qa():
    link = AssistantLink('ak', 'sk')
    link._add_slot_locked(slot())
    frames = []
    socket = SimpleNamespace(send=lambda raw: frames.append(json.loads(raw)))
    link._send_text(socket, 'g', 'ordinary answer', 'other-message')
    assert frames[0]['businessPushType'] == 'active_push'
    frames.clear()
    assert link.claim_polled('g', 'history-1', 'hello', sender_id='u')
    link._send_text(socket, 'g', 'mention answer', 'mention-1')
    assert frames[0]['businessPushType'] == 'q_a'
    assert frames[0]['toolSessionId'] == 'session'
