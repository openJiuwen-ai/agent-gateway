# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.extensions_v2.business_models import (
    BusinessContext, BusinessMessage, NormalizeInput, NormalizedMessages, Rejected, Dropped, DirectResponse,
)
from agent_gateway.extensions_v2.business_runtime import (
    invoke_business, register_business_events, run_business_handler, execute_operation,
)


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
