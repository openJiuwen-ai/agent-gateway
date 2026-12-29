# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from unittest.mock import AsyncMock
from dataclasses import replace

from tests.unit_tests.gateway.extensions_v2.test_business_runtime import _runtime
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_runtime import execute_operation, run_business_handler

import pytest

from agent_gateway.extensions_v2.business_models import (
    BusinessMessage, DirectResponse, Dropped, NormalizedMessages, Rejected,
)
from agent_gateway.message_handler import message_handler as module
from tests.unit_tests.gateway.test_session_input_forwarding import gateway, message, receive

pytestmark = pytest.mark.asyncio


async def test_native_normalizes_once_before_real_agent_consumer(gateway, monkeypatch):
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock()

    async def apply(msg):
        msg.params['query'] = 'rewritten @agent-planner'
        msg.metadata['interaction_context'] = 'resume'
        return True

    handler._inbound_pipeline.apply.side_effect = apply
    handler._resolve_structured_attachments = lambda text, parts, **kw: text + ' attachment'
    handler.get_or_create_channel_state(message('native', channel='feishu')).session_id = 'sess-input-gateway'
    seen = []

    async def invoke(event, value, native):
        seen.append(event)
        result = await native(value)
        assert not client.calls
        return result

    monkeypatch.setattr(module, 'invoke_business', invoke)
    await handler.publish_user_messages(message('native', channel='feishu', attachments=[{'name': 'a'}]))
    await receive(handler, 'native', event_type='chat.final')
    assert seen == ['gateway.session_bind_decide', 'gateway.message_normalize']
    assert handler._inbound_pipeline.apply.await_count == 1
    assert len(client.calls) == 1
    assert 'rewritten' in client.calls[0].params['query']
    assert 'attachment' in client.calls[0].params['query']
    assert 'planner' in client.calls[0].params['query']


@pytest.mark.parametrize('result', [Dropped('irrelevant'), Rejected('DENIED'), NormalizedMessages(())])
async def test_terminal_results_never_send_agent(gateway, monkeypatch, result):
    handler, client = gateway

    async def invoke(*args):
        return result

    monkeypatch.setattr(module, 'invoke_business', invoke)
    handler.send_channel_notice = AsyncMock()
    handler._consume_normalized_messages = AsyncMock(wraps=handler._consume_normalized_messages)
    await handler.publish_user_messages(message('terminal'))
    async with asyncio.timeout(5):
        while not handler._consume_normalized_messages.await_count:
            await asyncio.sleep(0)
    assert not client.calls
    handler.send_channel_notice.assert_not_awaited()


async def test_direct_response_uses_channel_reply_without_agent(gateway, monkeypatch):
    handler, client = gateway
    done = asyncio.Event()

    async def invoke(*args):
        return DirectResponse('local answer')

    async def notice(*args):
        done.set()

    monkeypatch.setattr(module, 'invoke_business', invoke)
    handler.send_channel_notice = AsyncMock(side_effect=notice)
    await handler.publish_user_messages(message('direct'))
    await asyncio.wait_for(done.wait(), 5)
    assert handler.send_channel_notice.call_args.args[-1] == 'local answer'
    assert not client.calls


@pytest.mark.parametrize('stream', [False, True])
async def test_multiple_replacement_messages_have_unique_single_dispatch(gateway, monkeypatch, stream):
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock()

    async def invoke(event, value, native):
        return NormalizedMessages((BusinessMessage('one'), BusinessMessage('two')))

    monkeypatch.setattr(module, 'invoke_business', invoke)
    await handler.publish_user_messages(message('multi', stream=stream))
    await receive(handler, 'multi:normalized:0', event_type='chat.final')
    await receive(handler, 'multi:normalized:1', event_type='chat.final')
    assert [env.params['query'] for env in client.calls] == ['one', 'two']
    handler._inbound_pipeline.apply.assert_not_awaited()


async def test_public_ops_and_next_normalize_without_sending_until_final_result(gateway, monkeypatch):
    handler, client = gateway
    runtime = await _runtime()
    monkeypatch.setattr(assembly, 'get_gateway_runtime', lambda: runtime)
    handler._inbound_pipeline = AsyncMock()
    handler._inbound_pipeline.apply.return_value = True

    async def extension(event, ops, next_handler):
        independent = await execute_operation(ops, 'gateway.message_normalize', {
            'message': BusinessMessage('independent'),
        })
        assert independent.messages[0].text == 'independent'
        first = await next_handler(event)
        assert await next_handler(event) is first
        assert not client.calls
        return NormalizedMessages((replace(first.messages[0], text='final only'),))

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(extension, object(), event, ops, next_handler)

    runtime.bus.register_event_handler('gateway.message_normalize', wrapped, {})
    await handler.publish_user_messages(message('ops'))
    await receive(handler, 'ops', event_type='chat.final')
    assert len(client.calls) == 1
    assert client.calls[0].params['query'] == 'final only'
    assert handler._inbound_pipeline.apply.await_count == 2


async def test_native_normalization_does_not_mutate_source_nested_params(gateway):
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock()
    source = message('isolated', attachments=[{'name': 'original'}])

    async def apply(candidate):
        candidate.params['attachments'][0]['name'] = 'normalized'
        return True

    handler._inbound_pipeline.apply.side_effect = apply
    handler._resolve_structured_attachments = lambda text, parts, **kw: text
    result, params, native_params = await handler._normalize_chat_message(source, False)
    assert source.params['attachments'] == [{'name': 'original'}]
    assert params['attachments'] == [{'name': 'original'}]
    assert result.messages[0].parts == ({'name': 'normalized'},)
    assert not client.calls


async def test_pipeline_exception_falls_back_to_forwarding(gateway):
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock()
    handler._inbound_pipeline.apply.side_effect = RuntimeError('normalize failed')
    await handler.publish_user_messages(message('failure'))
    await receive(handler, 'failure', event_type='chat.final')
    assert len(client.calls) == 1
