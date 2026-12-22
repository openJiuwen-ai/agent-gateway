# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from e2a.agent_compat import e2a_to_agent_request
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import BoundSession, Rejected
from agent_gateway.extensions_v2.business_runtime import run_business_handler
from agent_gateway.message_handler import message_handler as module
from tests.unit_tests.gateway.extensions_v2.test_business_runtime import _runtime
from tests.unit_tests.gateway.test_session_input_forwarding import gateway, message, receive

pytestmark = pytest.mark.asyncio


async def prepare(gateway, monkeypatch, extension):
    handler, client = gateway
    runtime = await _runtime()
    monkeypatch.setattr(assembly, 'get_gateway_runtime', lambda: runtime)
    handler._get_config_raw = lambda: {}
    handler._inbound_pipeline = AsyncMock()
    handler._inbound_pipeline.apply.return_value = True
    creates = []

    async def create(env):
        request = e2a_to_agent_request(env)
        if str(getattr(request.req_method, 'value', request.req_method)) != 'session.create':
            return await client.send_request(env)
        creates.append(request)
        return SimpleNamespace(ok=True, payload={'session_id': 'created-session'})

    monkeypatch.setattr(handler, '_send_non_stream_agent_request', create)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(extension, object(), event, ops, next_handler)

    runtime.bus.register_event_handler('gateway.session_bind_decide', wrapped, {})
    return handler, client, creates


async def test_next_once_and_normalize_consumes_final_session(gateway, monkeypatch):
    calls = []

    async def extension(event, ops, next_handler):
        calls.append(event)
        result = await next_handler(event)
        assert await next_handler(event) is result
        return BoundSession('final-session')

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    normalized = []
    original = handler._normalize_chat_message

    async def normalize(msg, is_input):
        normalized.append(msg.session_id)
        return await original(msg, is_input)

    monkeypatch.setattr(handler, '_normalize_chat_message', normalize)
    await handler.publish_user_messages(message('next', channel='xiaoyi'))
    await receive(handler, 'next', event_type='chat.final')
    assert len(calls) == len(creates) == 1
    assert normalized == ['final-session']
    assert client.calls[0].session_id == 'final-session'


async def test_direct_takeover_commits_alias_without_create(gateway, monkeypatch):
    calls = 0

    async def extension(event, ops, next_handler):
        nonlocal calls
        calls += 1
        if calls == 1:
            return BoundSession('takeover-session')
        return await next_handler(event)

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    await handler.publish_user_messages(message('takeover', channel='a2a'))
    await receive(handler, 'takeover', event_type='chat.final')
    await handler.publish_user_messages(message('reuse', channel='a2a'))
    await receive(handler, 'reuse', event_type='chat.final')
    assert not creates
    assert handler._external_session_aliases == {('a2a', 'sess-input-gateway'): 'takeover-session'}
    assert [call.session_id for call in client.calls] == ['takeover-session', 'takeover-session']


async def test_replacement_session_bypasses_create(gateway, monkeypatch):
    async def extension(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(event.event_input, session_id='replacement-session')))

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    await handler.publish_user_messages(message('replacement', channel='xiaoyi'))
    await receive(handler, 'replacement', event_type='chat.final')
    assert not creates
    assert client.calls[0].session_id == 'replacement-session'


async def test_changed_alias_metadata_is_used_by_native(gateway, monkeypatch):
    async def extension(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(
            event.event_input, session_id='new-alias',
            metadata={**event.event_input.metadata, 'params': {'mode': 'minimal', 'project_id': 'new-project'}},
        )))

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    await handler.publish_user_messages(message('alias', channel='a2a'))
    await receive(handler, 'alias', event_type='chat.final')
    assert list(handler._external_session_aliases) == [('a2a', 'new-alias')]
    assert creates[0].params['project_id'] == 'new-project'
    assert creates[0].params['mode'] == 'minimal'
    assert client.calls[0].session_id == 'created-session'


async def test_failed_create_does_not_commit_map(gateway, monkeypatch):
    async def extension(event, ops, next_handler):
        return await next_handler(event)

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    handler._session_map.set_session_id = AsyncMock()

    async def fail(env):
        return SimpleNamespace(ok=False, payload={'error': 'create failed'})

    monkeypatch.setattr(handler, '_send_non_stream_agent_request', fail)
    await handler.publish_user_messages(message('failed', channel='a2a'))
    await receive(handler, 'failed', ok=False)
    assert not handler._external_session_aliases
    assert not client.calls
    handler._session_map.set_session_id.assert_not_called()


async def test_concurrent_alias_keeps_one_create(gateway, monkeypatch):
    async def extension(event, ops, next_handler):
        return await next_handler(event)

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def create(env):
        creates.append(env)
        entered.set()
        await release.wait()
        return SimpleNamespace(ok=True, payload={'session_id': 'shared-session'})

    monkeypatch.setattr(handler, '_send_non_stream_agent_request', create)
    first = message('first', channel='a2a')
    second = message('second', channel='a2a')
    tasks = [asyncio.create_task(handler._resolve_external_channel_session(msg)) for msg in (first, second)]
    await asyncio.wait_for(entered.wait(), 5)
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(*tasks)
    assert len(creates) == 1
    assert first.session_id == second.session_id == 'shared-session'


async def test_new_control_binds_once(gateway, monkeypatch):
    calls = []

    async def extension(event, ops, next_handler):
        calls.append(event.event_input.intent)
        return await next_handler(event)

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    completed = asyncio.Event()

    async def notice(*args):
        completed.set()

    monkeypatch.setattr(handler, '_new_session_cancel_and_notice', notice)
    await handler.publish_user_messages(message('new', channel='xiaoyi', query='/new_session'))
    await asyncio.wait_for(completed.wait(), 5)
    assert calls == ['create']
    assert len(creates) == 1
    assert not client.calls


async def test_mode_switch_does_not_bind_session(gateway, monkeypatch):
    calls = []

    async def extension(event, ops, next_handler):
        calls.append(event)
        return await next_handler(event)

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    completed = asyncio.Event()

    async def notice(*args):
        completed.set()

    monkeypatch.setattr(handler, '_mode_change_cancel_and_notice', notice)
    monkeypatch.setattr(handler, 'send_channel_notice', notice)
    await handler.publish_user_messages(message('switch', channel='xiaoyi', query='/switch fast'))
    await asyncio.wait_for(completed.wait(), 5)
    assert not calls and not creates and not client.calls


@pytest.mark.parametrize('principal', ['final-user', None])
async def test_binding_and_normalize_keep_final_identity(gateway, monkeypatch, principal):
    handler, client = gateway
    handler._get_config_raw = lambda: {}
    handler._inbound_pipeline = AsyncMock()
    handler._inbound_pipeline.apply.return_value = True
    contexts = []

    async def invoke(event, value, native):
        contexts.append(value.context)
        if event == 'gateway.session_bind_decide':
            return BoundSession('identity-session')
        return await native(value)

    monkeypatch.setattr(module, 'invoke_business', invoke)
    msg = message('identity', channel='xiaoyi')
    msg.user_id = principal
    msg.metadata.update({
        'feishu_open_id': 'platform-original',
        'gateway_identity': {
            'principal_id': principal, 'tenant_id': 'tenant-final',
            'provenance': 'extension', 'attributes': {'role': 'final'},
        },
    })
    await handler.publish_user_messages(msg)
    await receive(handler, 'identity', event_type='chat.final')
    assert len(contexts) == 2
    assert all(context.principal_id == principal for context in contexts)
    assert all(context.tenant_id == 'tenant-final' for context in contexts)
    assert all(context.provenance == 'extension' for context in contexts)
    assert all(context.attributes == {'role': 'final'} for context in contexts)
    assert contexts[1].session_id == 'identity-session'


def transaction_message(rid, conversation='conversation'):
    msg = message(rid, channel='feishu')
    msg.session_id = conversation
    msg.provider = 'feishu'
    msg.chat_id = conversation
    msg.bot_id = 'bot'
    msg.user_id = 'user'
    return msg


def isolate_session_map(handler, monkeypatch):
    mappings = {}
    monkeypatch.setattr(handler._session_map, 'find_session_id', lambda *key: mappings.get(key))
    monkeypatch.setattr(handler._session_map, 'set_session_id', lambda *args: mappings.__setitem__(args[:-1], args[-1]))
    handler._session_map_channel_types = {'feishu'}
    return mappings


@pytest.mark.parametrize('intent', ['create', 'inbound', 'alias'])
@pytest.mark.parametrize('outcome', ['reject', 'exception', 'cancel'])
async def test_next_failure_never_publishes_binding(gateway, monkeypatch, intent, outcome):
    async def extension(event, ops, next_handler):
        await next_handler(event)
        if outcome == 'reject':
            return Rejected('DENIED', 'binding rejected')
        if outcome == 'cancel':
            raise asyncio.CancelledError()
        raise ValueError('binding failed')

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    mappings = isolate_session_map(handler, monkeypatch)
    msg = transaction_message('transaction') if intent != 'alias' else message('transaction', channel='a2a')
    state = module.ChannelControlState(session_id='previous') if intent == 'create' else None
    error = asyncio.CancelledError if outcome == 'cancel' else RuntimeError
    with pytest.raises(error):
        await handler._decide_channel_session(msg, intent, state)
    assert len(creates) == 1
    assert not mappings
    assert not handler._channel_states
    assert not handler._external_session_aliases
    assert not handler._external_session_alias_lock.locked()
    if state is not None:
        assert state.session_id == 'previous'


@pytest.mark.parametrize('intent', ['create', 'inbound', 'alias'])
@pytest.mark.parametrize('use_next', [False, True])
async def test_final_binding_commits_only_final_sid(gateway, monkeypatch, intent, use_next):
    async def extension(event, ops, next_handler):
        if use_next:
            await next_handler(event)
        return BoundSession('accepted-final')

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    mappings = isolate_session_map(handler, monkeypatch)
    msg = transaction_message('final') if intent != 'alias' else message('final', channel='a2a')
    state = module.ChannelControlState() if intent == 'create' else None
    assert await handler._decide_channel_session(msg, intent, state) == 'accepted-final'
    assert len(creates) == int(use_next)
    if intent == 'create':
        assert state.session_id == 'accepted-final'
    elif intent == 'inbound':
        assert handler._channel_states['feishu:conversation'].session_id == 'accepted-final'
    else:
        assert handler._external_session_aliases == {('a2a', 'sess-input-gateway'): 'accepted-final'}
    if intent != 'alias':
        assert mappings == {('feishu', 'conversation', 'bot', 'user'): 'accepted-final'}


@pytest.mark.parametrize('same_target', [False, True])
async def test_rejected_binding_preserves_concurrent_commit(gateway, monkeypatch, same_target):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def extension(event, ops, next_handler):
        await next_handler(event)
        if event.event_input.metadata['params'].get('project_id') == 'loser':
            entered.set()
            await release.wait()
            return Rejected('DENIED', 'binding rejected')
        return BoundSession('winner-session')

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    mappings = isolate_session_map(handler, monkeypatch)
    loser = transaction_message('loser', 'shared')
    loser.params['project_id'] = 'loser'
    winner = transaction_message('winner', 'shared' if same_target else 'other')
    winner.params['project_id'] = 'winner'
    task = asyncio.create_task(handler._decide_channel_session(loser, 'inbound'))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert await handler._decide_channel_session(winner, 'inbound') == 'winner-session'
    finally:
        release.set()
    with pytest.raises(RuntimeError, match='binding rejected'):
        await task
    target = 'shared' if same_target else 'other'
    assert mappings == {('feishu', target, 'bot', 'user'): 'winner-session'}
    assert handler._channel_states[f'feishu:{target}'].session_id == 'winner-session'
    if not same_target:
        assert 'feishu:shared' not in handler._channel_states


async def test_task_cancellation_after_next_keeps_previous_binding(gateway, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def extension(event, ops, next_handler):
        await next_handler(replace(event, event_input=replace(event.event_input, session_id='provisional')))
        entered.set()
        await release.wait()
        return BoundSession('unreachable')

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    mappings = isolate_session_map(handler, monkeypatch)
    msg = transaction_message('cancel-existing')
    key = ('feishu', 'conversation', 'bot', 'user')
    mappings[key] = 'previous'
    state = module.ChannelControlState(session_id='previous')
    handler._channel_states['feishu:conversation'] = state
    task = asyncio.create_task(handler._decide_channel_session(msg, 'inbound'))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert mappings == {key: 'previous'}
    assert state.session_id == 'previous'
    assert not creates


async def test_direct_alias_commit_waits_for_alias_lock(gateway, monkeypatch):
    entered = asyncio.Event()

    async def extension(event, ops, next_handler):
        entered.set()
        return BoundSession('locked-takeover')

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    await handler._external_session_alias_lock.acquire()
    msg = message('locked', channel='a2a')
    task = asyncio.create_task(handler._resolve_external_channel_session(msg))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.sleep(0)
        assert not task.done()
        assert not handler._external_session_aliases
        assert not creates
    finally:
        handler._external_session_alias_lock.release()
    await asyncio.wait_for(task, 5)
    assert handler._external_session_aliases == {('a2a', 'sess-input-gateway'): 'locked-takeover'}
    assert not handler._external_session_alias_lock.locked()


async def test_rewritten_alias_intent_does_not_commit_initial_alias(gateway, monkeypatch):
    async def extension(event, ops, next_handler):
        result = await next_handler(replace(event, event_input=replace(
            event.event_input, intent='create', session_id='rewritten-session',
        )))
        return result

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    msg = message('rewritten', channel='a2a')
    await handler._resolve_external_channel_session(msg)
    assert msg.session_id == 'rewritten-session'
    assert not handler._external_session_aliases
    assert not creates


async def test_binding_input_narrows_business_fields_and_preserves_host_metadata(gateway, monkeypatch):
    seen = {}

    async def extension(event, ops, next_handler):
        seen['input'] = event.event_input.metadata
        return await next_handler(replace(
            event,
            event_input=replace(
                event.event_input,
                metadata={
                    **event.event_input.metadata,
                    'params': {'project_id': 'ext-project'},
                },
            ),
        ))

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    isolate_session_map(handler, monkeypatch)
    msg = transaction_message('narrow')
    msg.metadata.update({
        'gateway_identity': {'user_id': 'trusted'},
        'feishu_open_id': 'ou_1',
    })
    msg.params['attachments'] = [{'type': 'image'}]
    await handler._decide_channel_session(msg, 'inbound')
    assert 'gateway_identity' not in seen['input']['metadata']
    assert seen['input']['metadata']['feishu_open_id'] == 'ou_1'
    assert 'query' not in seen['input']['params']
    assert 'attachments' not in seen['input']['params']
    assert msg.params['query'] == 'narrow'
    assert msg.params['attachments'] == [{'type': 'image'}]
    assert msg.params['project_id'] == 'ext-project'
    assert msg.metadata['gateway_identity'] == {'user_id': 'trusted'}
    assert msg.metadata['feishu_open_id'] == 'ou_1'
    assert msg.metadata['ws_id'] == 'original-connection'


async def test_missing_nested_metadata_falls_back_to_business_metadata(gateway, monkeypatch):
    async def extension(event, ops, next_handler):
        return await next_handler(replace(
            event,
            event_input=replace(
                event.event_input,
                metadata={
                    key: value for key, value in event.event_input.metadata.items()
                    if key != 'metadata'
                },
            ),
        ))

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    msg = transaction_message('fallback')
    msg.metadata['member_name'] = 'alice'
    await handler._decide_channel_session(msg, 'inbound')
    assert msg.session_id == 'conversation'
    assert msg.params['mode'] == 'team'
    assert not creates
    assert msg.metadata['member_name'] == 'alice'


async def test_persist_first_task_keeps_created_session(gateway, monkeypatch):
    async def extension(event, ops, next_handler):
        return await next_handler(event)

    handler, client, creates = await prepare(gateway, monkeypatch, extension)
    monkeypatch.setattr(handler, '_new_session_cancel_and_notice', AsyncMock())
    await handler.publish_user_messages(message(
        'persist', channel='feishu', query='/persist 跟进发布',
    ))
    await receive(handler, 'persist', event_type='chat.final')
    assert len(creates) == 1
    assert client.calls[0].session_id == 'created-session'
    assert handler._channel_states['feishu:sess-input-gateway'].session_id == 'created-session'
