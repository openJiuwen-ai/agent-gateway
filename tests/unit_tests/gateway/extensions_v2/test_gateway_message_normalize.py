# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.extensions_v2.business_models import (
    BusinessContext, BusinessMessage, NormalizeInput, NormalizedMessages, Rejected, Dropped, DirectResponse,
)
from agent_gateway.extensions_v2.business_runtime import (
    invoke_business, register_business_events, run_business_handler, execute_operation,
)
from agent_gateway.message_handler.message_handler import MessageHandler


class Bus:
    def __init__(self, handler=None):
        self.handler = handler
        self.activation = SimpleNamespace(released=False)
        self.ops = SimpleNamespace()
        self.calls = 0
        register_business_events(self)

    def register_event_type(self, name, matcher, core):
        self.core = core

    async def trigger(self, event, session, trigger_context):
        self.calls += 1
        ops = type('Ops', (), {})()
        ops.trigger_context = trigger_context
        self.ops = ops

        async def next_handler(value=None):
            if isinstance(value, NormalizeInput):
                event.event_input = value
            return await self.core(event, ops, None)

        if self.handler is None:
            return await next_handler()
        return await run_business_handler(self.handler, self.activation, event, ops, next_handler)


def request(text='hello', session='session'):
    return NormalizeInput(BusinessContext('web', 'message_normalize', session_id=session), BusinessMessage(text))


def runtime(handler=None):
    return SimpleNamespace(config=SimpleNamespace(enabled=True), _started=True, bus=Bus(handler))


@pytest.mark.asyncio
async def test_no_extension_uses_registered_core_once():
    host = runtime()
    native = AsyncMock(return_value=NormalizedMessages((BusinessMessage('native'),)))
    result = await invoke_business('gateway.message_normalize', request(), native, runtime=host)
    assert result.messages[0].text == 'native'
    assert host.bus.calls == 1
    native.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('result', [Rejected('DENIED'), Dropped('policy'), DirectResponse('answer'), NormalizedMessages(())])
async def test_takeover_never_runs_native(result):
    async def handler(event, ops, next_handler):
        return result
    native = AsyncMock()
    assert await invoke_business('gateway.message_normalize', request(), native, runtime=runtime(handler)) == result
    native.assert_not_awaited()


@pytest.mark.asyncio
async def test_ops_rewrite_runs_native_without_reentering_bus_and_expires():
    saved = []

    async def handler(event, ops, next_handler):
        saved.append(ops)
        return await execute_operation(ops, 'gateway.message_normalize', {'message': BusinessMessage('rewrite')})

    async def native(value):
        return NormalizedMessages((BusinessMessage(value.message.text.upper()),))

    host = runtime(handler)
    result = await invoke_business('gateway.message_normalize', request(), native, runtime=host)
    assert result.messages[0].text == 'REWRITE'
    assert host.bus.calls == 1
    assert (await execute_operation(saved[0], 'gateway.message_normalize', {})).code == 'FORBIDDEN'


@pytest.mark.asyncio
async def test_handler_exception_fails_closed():
    async def handler(event, ops, next_handler):
        raise ValueError('private detail')
    native = AsyncMock()
    result = await invoke_business('gateway.message_normalize', request(), native, runtime=runtime(handler))
    assert result == Rejected('INTERNAL_ERROR', 'normalization handler failed')
    native.assert_not_awaited()


@pytest.mark.asyncio
async def test_context_replacement_is_rejected_before_native():
    async def handler(event, ops, next_handler):
        return await execute_operation(ops, 'gateway.message_normalize', {'context': BusinessContext('web', 'other')})
    native = AsyncMock()
    result = await invoke_business('gateway.message_normalize', request(), native, runtime=runtime(handler))
    assert result.code == 'FORBIDDEN'
    native.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_scopes_do_not_mix_inputs():
    async def handler(event, ops, next_handler):
        await asyncio.sleep(0)
        return await execute_operation(ops, 'gateway.message_normalize', {})

    async def native(value):
        await asyncio.sleep(0)
        return NormalizedMessages((value.message,))

    host = runtime(handler)
    results = await asyncio.gather(*(
        invoke_business('gateway.message_normalize', request(str(i), str(i)), native, runtime=host) for i in range(10)
    ))
    assert [result.messages[0].text for result in results] == [str(i) for i in range(10)]


@pytest.mark.asyncio
async def test_invalid_native_result_violates_postcondition():
    native = AsyncMock(return_value={'text': 'invalid'})
    with pytest.raises(TypeError):
        await invoke_business('gateway.message_normalize', request(), native, runtime=runtime())
    assert (await invoke_business('gateway.message_normalize', 'invalid', native, runtime=runtime())).code == 'INVALID_ARGUMENT'


@pytest.mark.asyncio
async def test_released_activation_cannot_call_normalize_ops():
    host = runtime()

    async def handler(event, ops, event_next):
        host.bus.activation.released = True
        return await execute_operation(ops, 'gateway.message_normalize', {})

    host.bus.handler = handler
    native = AsyncMock()
    assert (await invoke_business('gateway.message_normalize', request(), native, runtime=host)).code == 'INACTIVE_PACKAGE'
    native.assert_not_awaited()


def test_acp_prompt_content_separates_text_and_parts():
    from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayBridge

    text, parts = AcpGatewayBridge.extract_prompt_content({"prompt": [
        {"type": "text", "text": "hello"},
        {"type": "image", "data": "base64"},
        {"type": "resource_link", "uri": "file:///tmp/a.txt"},
        {"type": "bogus", "data": "unknown"},
        {"type": "text", "text": "world"},
    ]})
    assert text == "hello\nworld"
    assert parts == [
        {"type": "image", "data": "base64"},
        {"type": "resource_link", "uri": "file:///tmp/a.txt"},
    ]
    assert AcpGatewayBridge.extract_prompt_content({"content": " plain "}) == ("plain", [])
    # 全部为未知块时视为空 prompt，由调用方拒绝，而不是把未知结构透传下游。
    assert AcpGatewayBridge.extract_prompt_content({
        "prompt": [{"type": "bogus", "data": "unknown"}],
    }) == ("", [])


@pytest.mark.asyncio
async def test_core_native_runs_once_when_handler_calls_next_twice():
    first = NormalizedMessages((BusinessMessage('native'),))

    async def handler(event, ops, next_handler):
        assert await next_handler(event) is first
        assert await next_handler(event) is first
        return first

    native = AsyncMock(return_value=first)
    assert await invoke_business('gateway.message_normalize', request(), native, runtime=runtime(handler)) is first
    native.assert_awaited_once()


@pytest.mark.asyncio
async def test_rejected_prompt_keeps_acp_bridge_open_on_error():
    from e2a.message import Message, ReqMethod

    handler = object.__new__(MessageHandler)
    handler.publish_robot_messages = AsyncMock()
    handler.send_channel_notice = AsyncMock()
    handler._dispatch_agent_message = AsyncMock()
    msg = Message(id='request', type='req', channel_id='acp', session_id='session',
                  params={}, timestamp=0, ok=True, req_method=ReqMethod.CHAT_SEND,
                  metadata={'acp': {'method': 'session/prompt'}})
    await handler._consume_normalized_messages(msg, Rejected('DENIED', 'blocked'), {}, {})
    handler._dispatch_agent_message.assert_not_awaited()
    handler.send_channel_notice.assert_not_awaited()
    error = handler.publish_robot_messages.await_args.args[0]
    assert error.payload["code"] == 'DENIED'
    assert error.ok is False


@pytest.mark.asyncio
async def test_dropped_and_direct_response_do_not_dispatch():
    from e2a.message import Message, ReqMethod

    handler = object.__new__(MessageHandler)
    handler.publish_robot_messages = AsyncMock()
    handler.send_channel_notice = AsyncMock()
    handler._dispatch_agent_message = AsyncMock()
    msg = Message(id='request', type='req', channel_id='acp', session_id='session',
                  params={}, timestamp=0, ok=True, req_method=ReqMethod.CHAT_SEND,
                  metadata={'acp': {'method': 'session/prompt'}})
    await handler._consume_normalized_messages(msg, Dropped('policy'), {}, {})
    await handler._consume_normalized_messages(msg, DirectResponse('answer'), {}, {})
    await asyncio.sleep(0)
    handler._dispatch_agent_message.assert_not_awaited()
    assert [call.args[-1] for call in handler.send_channel_notice.await_args_list] == ['answer']
    statuses = [call.args[0].payload for call in handler.publish_robot_messages.await_args_list]
    assert statuses == [{'is_processing': False}, {'is_processing': False}]


@pytest.mark.asyncio
async def test_acp_normalized_children_complete_one_prompt_result():
    from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayBridge
    from e2a.message import EventType, Message

    bridge = object.__new__(AcpGatewayBridge)
    bridge._request_ctx_by_request_id = {}
    bridge._active_prompt_request_by_session = {}
    bridge._send_raw_jsonrpc_result = AsyncMock()
    bridge._send_raw_jsonrpc_error = AsyncMock()
    from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayRequestContext
    bridge._request_ctx_by_request_id['parent'] = AcpGatewayRequestContext(jsonrpc_id='rpc-1', session_id='s')
    bridge._active_prompt_request_by_session['s'] = 'parent'
    status = Message(id='parent', type='event', channel_id='acp', session_id='s', params={}, timestamp=0, ok=True,
                     event_type=EventType.CHAT_PROCESSING_STATUS,
                     payload={'normalized_request_ids': ['parent:normalized:0', 'parent:normalized:1']})
    assert await bridge.send_message(status, None) is True
    assert set(bridge._request_ctx_by_request_id) == {'parent', 'parent:normalized:0', 'parent:normalized:1'}
    for child in ('parent:normalized:0', 'parent:normalized:1'):
        await bridge._complete_prompt(child, None)
    bridge._send_raw_jsonrpc_result.assert_awaited_once()
    assert bridge._send_raw_jsonrpc_result.await_args.args[0] is None
    assert bridge._send_raw_jsonrpc_result.await_args.args[1] == 'rpc-1'


@pytest.mark.asyncio
@pytest.mark.parametrize('takeover', [False, True])
async def test_real_event_bus_normalize_core_and_takeover(takeover):
    from openjiuwen.core.events import ExtensionEventBus
    bus = ExtensionEventBus()
    register_business_events(bus)
    activation = SimpleNamespace(released=False)
    calls = []

    async def handler(event, ops, event_next):
        calls.append(event.event_input.message.text)
        if takeover:
            return DirectResponse('answer')
        return await execute_operation(ops, 'gateway.message_normalize', {'message': BusinessMessage('rewrite')})

    async def wrapped(event, ops, event_next):
        return await run_business_handler(handler, activation, event, ops, event_next)

    bus.register_event_handler('gateway.message_normalize', wrapped, {})
    from openjiuwen.core.events import Event, OPS_BUILD_EVENT_TYPE
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    native = AsyncMock(side_effect=lambda value: NormalizedMessages((value.message,)))
    host = SimpleNamespace(config=SimpleNamespace(enabled=True), _started=True, bus=bus)
    result = await invoke_business('gateway.message_normalize', request(), native, runtime=host)
    assert calls == ['hello']
    if takeover:
        assert result == DirectResponse('answer')
        native.assert_not_awaited()
    else:
        assert result.messages[0].text == 'rewrite'
        native.assert_awaited_once()


@pytest.mark.asyncio
async def test_native_domain_error_propagates_through_handler():
    class DomainError(Exception):
        code = 'HISTORY_MISMATCH'

    async def handler(event, ops, next_handler):
        return await next_handler(event)

    async def native(value):
        raise DomainError('bad history')

    with pytest.raises(DomainError):
        await invoke_business('gateway.message_normalize', request(), native, runtime=runtime(handler))


@pytest.mark.asyncio
async def test_ops_native_domain_error_is_not_folded():
    class DomainError(Exception):
        code = 'HISTORY_MISMATCH'

    async def handler(event, ops, next_handler):
        try:
            await execute_operation(ops, 'gateway.message_normalize', {})
        except DomainError:
            return Rejected('PROPAGATED', 'domain error escaped ops')
        return Rejected('FOLDED', 'domain error was swallowed')

    async def native(value):
        raise DomainError('bad history')

    result = await invoke_business('gateway.message_normalize', request(), native, runtime=runtime(handler))
    assert result.code == 'PROPAGATED'


@pytest.mark.asyncio
async def test_acp_prompt_direct_response_precedes_idle_completion():
    from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayBridge
    from e2a.message import EventType, Message

    ws = AsyncMock()
    bridge = AcpGatewayBridge(on_message_cb=AsyncMock(return_value=True), idle_finalize_seconds=0.01)
    assert await bridge.handle_jsonrpc_request(ws, {
        'jsonrpc': '2.0', 'id': 'rpc-1', 'method': 'session/prompt',
        'params': {'sessionId': 's', 'prompt': [{'type': 'text', 'text': 'hi'}]},
    })
    request_id = next(iter(bridge._request_ctx_by_request_id))
    final = Message(id=request_id, type='event', channel_id='acp', session_id='s', params={}, timestamp=0,
                    ok=True, payload={'content': 'local answer', 'is_complete': True},
                    event_type=EventType.CHAT_FINAL)
    idle = Message(id=request_id, type='event', channel_id='acp', session_id='s', params={}, timestamp=0,
                   ok=True, payload={'is_processing': False}, event_type=EventType.CHAT_PROCESSING_STATUS)
    assert await bridge.send_message(final, ws)
    assert await bridge.send_message(idle, ws)
    frames = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    update_index = next(i for i, f in enumerate(frames) if f.get('method') == 'session/update')
    result_index = next(i for i, f in enumerate(frames) if f.get('id') == 'rpc-1' and 'result' in f)
    assert 'local answer' in json.dumps(frames[update_index])
    assert update_index < result_index
    assert request_id not in bridge._request_ctx_by_request_id


@pytest.mark.asyncio
async def test_acp_cancel_clears_normalized_child_contexts():
    from agent_gateway.channel_manager.protocol.acp.acp_connect import (
        AcpGatewayBridge, AcpGatewayRequestContext,
    )
    from e2a.message import ReqMethod

    ws = AsyncMock()
    bridge = AcpGatewayBridge(on_message_cb=AsyncMock(return_value=True))
    bridge._channel_id = 'acp'
    bridge._dispatch_message = AsyncMock()
    bridge._request_ctx_by_request_id = {
        'parent': AcpGatewayRequestContext(jsonrpc_id='rpc-1', session_id='s', client_ws=ws),
        'child': AcpGatewayRequestContext(jsonrpc_id='rpc-1', session_id='s', client_ws=ws,
                                          parent_request_id='parent'),
    }
    bridge._request_ctx_by_request_id['parent'].child_request_ids = {'child'}
    bridge._active_prompt_request_by_session = {'s': 'parent'}
    assert await bridge.handle_jsonrpc_request(ws, {
        'jsonrpc': '2.0', 'id': 'rpc-2', 'method': 'session/cancel', 'params': {'sessionId': 's'},
    })
    assert bridge._request_ctx_by_request_id == {}
    assert 's' not in bridge._active_prompt_request_by_session
    bridge._dispatch_message.assert_awaited_once()
    assert bridge._dispatch_message.await_args.args[0].req_method == ReqMethod.CHAT_CANCEL


@pytest.mark.asyncio
async def test_acp_child_interrupt_completes_parent_only_once():
    from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayBridge
    from e2a.message import EventType, Message

    ws = AsyncMock()
    bridge = AcpGatewayBridge(on_message_cb=AsyncMock(return_value=True))
    assert await bridge.handle_jsonrpc_request(ws, {
        'jsonrpc': '2.0', 'id': 'rpc-1', 'method': 'session/prompt',
        'params': {'sessionId': 's', 'prompt': [{'type': 'text', 'text': 'hi'}]},
    })
    parent_id = next(iter(bridge._request_ctx_by_request_id))
    child_ids = [f'{parent_id}:normalized:0', f'{parent_id}:normalized:1']
    status = Message(id=parent_id, type='event', channel_id='acp', session_id='s', params={},
                     timestamp=0, ok=True, event_type=EventType.CHAT_PROCESSING_STATUS,
                     payload={'normalized_request_ids': child_ids})
    assert await bridge.send_message(status, ws)
    for child_id in child_ids:
        interrupt = Message(id=child_id, type='event', channel_id='acp', session_id='s', params={},
                            timestamp=0, ok=True, event_type=EventType.CHAT_INTERRUPT_RESULT,
                            payload={'is_processing': False})
        await bridge.send_message(interrupt, ws)
    results = [
        json.loads(call.args[0]) for call in ws.send.await_args_list
        if 'result' in json.loads(call.args[0])
    ]
    assert len(results) == 1
    assert results[0]['id'] == 'rpc-1'
    assert bridge._request_ctx_by_request_id == {}


@pytest.mark.asyncio
async def test_acp_child_final_without_idle_completes_parent():
    from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayBridge
    from e2a.message import EventType, Message

    ws = AsyncMock()
    bridge = AcpGatewayBridge(on_message_cb=AsyncMock(return_value=True))
    assert await bridge.handle_jsonrpc_request(ws, {
        'jsonrpc': '2.0', 'id': 'rpc-1', 'method': 'session/prompt',
        'params': {'sessionId': 's', 'prompt': [{'type': 'text', 'text': 'hi'}]},
    })
    parent_id = next(iter(bridge._request_ctx_by_request_id))
    child_ids = [f'{parent_id}:normalized:0', f'{parent_id}:normalized:1']
    status = Message(id=parent_id, type='event', channel_id='acp', session_id='s', params={},
                     timestamp=0, ok=True, event_type=EventType.CHAT_PROCESSING_STATUS,
                     payload={'normalized_request_ids': child_ids})
    assert await bridge.send_message(status, ws)
    for child_id in child_ids:
        final = Message(id=child_id, type='event', channel_id='acp', session_id='s', params={},
                        timestamp=0, ok=True, event_type=EventType.CHAT_FINAL,
                        payload={'content': child_id, 'is_complete': True})
        assert await bridge.send_message(final, ws)
    frames = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    assert any(frame.get('id') == 'rpc-1' and 'result' in frame for frame in frames)
    assert bridge._request_ctx_by_request_id == {}
