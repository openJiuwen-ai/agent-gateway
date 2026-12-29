# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from e2a.models import E2AEnvelope
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.wire_codec import encode_agent_response_for_wire, encode_agent_chunk_for_wire
from agent_gateway import telemetry
from agent_gateway.southbound.data.websocket import DuplicateRequestIdError, RequestNotSentError, WebSocketConnection


def capture_spans(runtime):
    exporter = InMemorySpanExporter()
    runtime.provider.add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


@pytest.fixture
def traced_client(monkeypatch):
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    monkeypatch.delenv('OTEL_TRACES_SAMPLER', raising=False)
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {'enabled': True, 'exporter': 'none'}})
    client = WebSocketConnection()
    client._server_ready = True
    client._ws = type('Socket', (), {'closed': False})()
    try:
        yield client, capture_spans(runtime)
    finally:
        runtime.provider.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,targets', [('agent', 'tui'), ('agent', 'web'), ('team', 'web')])
async def test_cron_traces_only_the_executed_chat(tmp_path, monkeypatch, traced_client, mode, targets):
    from tests.unit_tests.gateway.test_cron_scheduler import (
        CronJobStore, FakeAgentClient, FakeMessageHandler, _create_one_job, _make_scheduler,
    )

    client, exporter = traced_client
    store = CronJobStore(path=tmp_path / 'jobs.json')
    job = await _create_one_job(store, targets=targets, mode=mode)
    handler = FakeMessageHandler()

    async def publish_without_subscribers(msg):
        queued = telemetry.queue_response_trace(msg)
        telemetry.release_response_trace(queued, reason='client_route_miss')

    monkeypatch.setattr(handler, 'publish_robot_messages', publish_without_subscribers)
    scheduler = _make_scheduler(store, agent_client=client, handler=handler)
    run_id = f'{job.id}:1234'
    rid = f'cron-{run_id}'
    sent = {}

    async def send(payload):
        sent.update(payload)
        frames = [
            {'event_type': 'workflow.updated', 'workflow': {'id': 'wf', 'status': 'completed'}},
            {'event_type': 'chat.final', 'content': 'done'},
        ]
        for i, body in enumerate(frames):
            chunk = AgentResponseChunk(request_id=rid, channel_id=payload['channel'], payload=body,
                                       is_complete=mode == 'agent' and i == 1)
            client._message_queues[rid].put_nowait(encode_agent_chunk_for_wire(chunk, response_id=rid, sequence=i))

    monkeypatch.setattr(client, 'send_request', FakeAgentClient().send_request)
    monkeypatch.setattr(client, '_send_wire_payload', send)
    await scheduler.check_store_changed()
    with telemetry.trace_operation('unrelated', root=True):
        await scheduler.on_wake(job, run_id)
        await asyncio.wait_for(scheduler.run_tasks[run_id], 5)
        await scheduler.on_wake(job, run_id)  # Duplicate wake must stay silent.
        call, run = exporter.get_finished_spans()
    assert run.name == 'gw.cron.run' and run.parent is None
    assert run.attributes['gateway.outcome'] == 'success'
    assert call.name == 'gw.e2a.request' and call.parent == run.context
    assert call.attributes['request_id'] == rid
    assert sent['traceparent'].split('-')[2] == f'{call.context.span_id:016x}'


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [
    None, 'chat.error', 'runtime.error', 'execution.error', 'team.error', 'error', 'legacy',
])
async def test_stream_ends_before_yielding_complete_and_ignores_tail(monkeypatch, traced_client, error):
    client, exporter = traced_client
    parent = telemetry.start_request_trace('r', 'chat.send', channel='web', connection_id='c')
    env = E2AEnvelope(request_id='r', method='chat.send', session_id='s', channel='web',
                      params={'message': 'private prompt'}, user_id='private user')
    monkeypatch.setattr('agent_gateway.southbound.data.websocket._STREAM_TRAILING_MESSAGE_GRACE_SECONDS', 0.01)

    event_error = error not in (None, 'legacy')

    async def send(payload):
        frames = [({'event_type': 'chat.delta'}, False)]
        if event_error:
            frames.append(({'event_type': error, 'error': 'private detail'}, False))
        terminal = {'error': 'private detail'} if error == 'legacy' else {}
        frames.extend([(terminal, True), ({'event_type': 'chat.processing_status'}, False), ({}, True)])
        for sequence, (body, complete) in enumerate(frames):
            chunk = AgentResponseChunk(request_id='r', channel_id='web', payload=body, is_complete=complete)
            client._message_queues['r'].put_nowait(encode_agent_chunk_for_wire(chunk, response_id='r', sequence=sequence))

    monkeypatch.setattr(client, '_send_wire_payload', send)
    with telemetry.bind_request_trace(parent):
        stream = client.send_request_stream(env)
        assert not (await anext(stream)).is_complete
        if event_error:
            assert not (await anext(stream)).is_complete
        assert not exporter.get_finished_spans()
        assert (await anext(stream)).is_complete
        call, = exporter.get_finished_spans()
        assert call.name == 'gw.e2a.request'
        assert call.attributes['session_id'] == 's'
        assert call.attributes['gateway.outcome'] == parent.outcome == ('failed' if error else 'success')
        assert call.attributes.get('error.type') == ('agent_response' if error == 'legacy' else error)
        assert (call.status.status_code == trace.StatusCode.ERROR) == bool(error)
        assert 'private' not in call.to_json()
        assert [e.name for e in call.events].count('response.first') == 1
        assert [chunk.is_complete async for chunk in stream] == [False, True]
        assert exporter.get_finished_spans() == (call,)
        assert telemetry.current_request_trace() is parent and not parent.finished
    parent.complete()
    assert not client._message_queues


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['no_owner', 'different_channel', 'control', 'sdk_failure'])
async def test_no_extra_root_and_propagation_fallback(monkeypatch, traced_client, mode):
    client, exporter = traced_client
    method = 'session.list' if mode == 'control' else 'chat.send'
    parent = telemetry.start_request_trace('r', method, channel='web', connection_id='c')
    original = '00-11111111111111111111111111111111-2222222222222222-01'
    env = E2AEnvelope(request_id='r', method=method, channel='cli' if mode == 'different_channel' else 'web',
                      traceparent=original)
    sent = {}

    async def send(payload):
        sent.update(payload)
        response = AgentResponse(request_id='r', channel_id='web', ok=True, payload={})
        client._message_queues['r'].put_nowait(encode_agent_response_for_wire(response, response_id='r'))

    def broken(*args, **kwargs):
        raise RuntimeError('broken tracer')

    monkeypatch.setattr(client, '_send_wire_payload', send)
    if mode == 'sdk_failure':
        monkeypatch.setattr(telemetry._runtime.tracer, 'start_span', broken)
    with telemetry.bind_request_trace(None if mode == 'no_owner' else parent):
        assert (await client.send_request(env)).ok
    if mode in ('no_owner', 'different_channel'):
        assert sent['traceparent'] == original
    else:
        _, tid, span_id, flags = sent['traceparent'].split('-')
        assert tid == parent.trace_id
        assert int(span_id, 16) == parent.span.get_span_context().span_id
        assert bool(int(flags, 16) & 1) == (mode != 'control')
    assert env.traceparent == original and not exporter.get_finished_spans()
    parent.complete()


@pytest.mark.asyncio
async def test_duplicate_request_never_starts_a_second_delivery(monkeypatch, traced_client):
    client, exporter = traced_client
    parent = telemetry.start_request_trace('r', 'chat.send', channel='web', connection_id='c')
    env = E2AEnvelope(request_id='r', method='chat.send', channel='web')
    sent = asyncio.Event()

    async def send(payload):
        sent.set()

    monkeypatch.setattr(client, '_send_wire_payload', send)
    with telemetry.bind_request_trace(parent):
        pending = asyncio.create_task(client.send_request(env))
        await asyncio.wait_for(sent.wait(), 2)
        try:
            with pytest.raises(DuplicateRequestIdError):
                await client.send_request(env)
        finally:
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
    call, = exporter.get_finished_spans()
    assert call.attributes['gateway.outcome'] == 'cancelled'
    assert not client._message_queues
    parent.complete()


@pytest.mark.asyncio
@pytest.mark.parametrize('stream', [False, True])
async def test_retired_delivery_cannot_send_or_clear_replacement_queue(traced_client, stream):
    client, exporter = traced_client
    parent = telemetry.start_request_trace('r', 'chat.send', channel='web', connection_id='c')
    env = E2AEnvelope(request_id='r', method='chat.send', channel='web')
    waiting = asyncio.Event()

    class SendLock(asyncio.Lock):
        async def acquire(self):
            if self.locked():
                waiting.set()
            return await super().acquire()

    client._lock = SendLock()
    client._ws = AsyncMock()
    replacement = asyncio.Queue()
    with telemetry.bind_request_trace(parent):
        async with client._lock:
            request = anext(client.send_request_stream(env)) if stream else client.send_request(env)
            pending = asyncio.create_task(request)
            await asyncio.wait_for(waiting.wait(), 2)
            await client.disconnect()
            # A new connection has registered the same ID before the old writer wakes.
            client._ws = AsyncMock()
            client._message_queues['r'] = replacement
        with pytest.raises(RequestNotSentError):
            await asyncio.wait_for(pending, 2)

    client._ws.send.assert_not_awaited()
    assert client._message_queues['r'] is replacement
    assert 'r' not in client._cancelled_request_ids
    call, = exporter.get_finished_spans()
    assert call.name == 'gw.e2a.request' and call.attributes['gateway.outcome'] == 'failed'
    assert [event.name for event in call.events] == ['send.failed', 'response.failed']
    parent.complete()
    await client.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('derived', [False, True])
async def test_wire_context_and_scope_cleanup(monkeypatch, stream, derived):
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {'enabled': True, 'exporter': 'none'}})
    exporter = capture_spans(runtime)
    parent = telemetry.start_request_trace('parent', 'chat.send', channel='web', connection_id='c')
    original_traceparent = '00-11111111111111111111111111111111-2222222222222222-01'
    channel_context = {'business': 'value', 'traceparent': 'business-trace', 'tracestate': 'business-state'}
    envelope = E2AEnvelope(request_id='child' if derived else 'parent', method='chat.send', channel='web',
                           channel_context=channel_context.copy(), params={'message': 'hello'},
                           traceparent=original_traceparent)
    client = WebSocketConnection()
    client._server_ready = True
    captured = {}

    class Socket:
        closed = False
        async def send(self, raw):
            captured['wire'] = json.loads(raw)
            captured['operation'] = telemetry.current_request_trace()
            if stream:
                response = AgentResponseChunk(request_id=envelope.request_id, channel_id='web', payload={'content': 'x'})
                wire = encode_agent_chunk_for_wire(response, response_id=envelope.request_id, sequence=0)
            else:
                response = AgentResponse(request_id=envelope.request_id, channel_id='web', ok=True, payload={})
                wire = encode_agent_response_for_wire(response, response_id=envelope.request_id)
            client._message_queues[envelope.request_id].put_nowait(wire)

    client._ws = Socket()
    with telemetry.bind_request_trace(parent):
        if stream:
            generator = client.send_request_stream(envelope)
            await anext(generator)
            assert telemetry.current_request_trace() is parent
            await generator.aclose()
        else:
            assert (await client.send_request(envelope)).ok
        assert telemetry.current_request_trace() is parent
    operation = captured['operation']
    wire = captured['wire']
    decoded = E2AEnvelope.from_dict(wire)
    assert decoded.traceparent == wire['traceparent']
    remote = trace.get_current_span(TraceContextTextMapPropagator().extract(
        {'traceparent': wire['traceparent']})).get_span_context()
    assert remote.trace_id == parent.span.get_span_context().trace_id
    call, = exporter.get_finished_spans()
    assert call.kind == trace.SpanKind.CLIENT
    assert call.name == ('gw.agent.request' if derived else 'gw.e2a.request')
    assert call.attributes['rpc.system'] == 'e2a'
    assert call.attributes['is_stream'] is stream
    assert call.attributes['gateway.outcome'] == ('cancelled' if stream else 'success')
    assert 'error.type' not in call.attributes
    assert ('response_wait_timeout_ms' in call.attributes) == (not stream)
    assert call.parent.span_id == parent.span.get_span_context().span_id
    assert remote.span_id == call.context.span_id
    assert not parent.finished
    assert (operation is not parent) == derived
    if derived:
        assert remote.span_id == operation.span.get_span_context().span_id
        assert operation.span.parent.span_id == parent.span.get_span_context().span_id
        assert operation.finished
    assert envelope.traceparent == original_traceparent
    assert envelope.channel_context == channel_context
    assert wire['channel_context'] == channel_context
    assert decoded.channel_context == channel_context
    assert wire['params'] == {'message': 'hello'}
    assert not client._message_queues
    parent.finish('success')
    runtime.provider.shutdown()


@pytest.mark.asyncio
async def test_send_failure_is_not_a_successful_send(monkeypatch):
    monkeypatch.setattr(telemetry, '_runtime', None)
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {'enabled': True, 'exporter': 'none'}})
    exporter = capture_spans(runtime)
    operation = telemetry.start_request_trace('r', 'chat.send', channel='web', connection_id='c')
    client = WebSocketConnection()
    client._server_ready = True
    class Socket:
        closed = False
        async def send(self, raw):
            raise ValueError('broken')
    client._ws = Socket()
    with telemetry.bind_request_trace(operation):
        with pytest.raises(ValueError, match='broken'):
            await client.send_request(E2AEnvelope(request_id='r', method='chat.send', channel='web'))
    names = [event.name for event in operation.span.events]
    assert 'send.failed' in names and 'send.returned' not in names
    call, = exporter.get_finished_spans()
    assert call.status.status_code == trace.StatusCode.ERROR
    assert call.attributes['gateway.reason'] == 'ValueError'
    assert call.attributes['error.type'] == 'ValueError'
    assert [event.name for event in call.events] == ['send.failed', 'response.failed']
    assert 'broken' not in call.to_json()
    assert not client._message_queues
    operation.finish('failed')
    runtime.provider.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('traceparent', [None, '00-11111111111111111111111111111111-2222222222222222-01'])
async def test_disabled_transport_preserves_envelope_and_cleanup(monkeypatch, stream, traceparent):
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    client = WebSocketConnection()
    client._server_ready = True
    captured = {}
    class Socket:
        closed = False
        async def send(self, raw):
            captured.update(json.loads(raw))
            if stream:
                response = AgentResponseChunk(request_id='r', channel_id='web', payload={'content': 'x'})
                wire = encode_agent_chunk_for_wire(response, response_id='r', sequence=0)
            else:
                response = AgentResponse(request_id='r', channel_id='web', ok=True, payload={})
                wire = encode_agent_response_for_wire(response, response_id='r')
            client._message_queues['r'].put_nowait(wire)
    client._ws = Socket()
    channel_context = {'business': 'value', 'traceparent': 'legacy', 'tracestate': 'business-state'}
    envelope = E2AEnvelope(request_id='r', method='chat.send', channel='web',
                           channel_context=channel_context.copy(), traceparent=traceparent)
    if stream:
        generator = client.send_request_stream(envelope)
        await anext(generator)
        await generator.aclose()
    else:
        assert (await client.send_request(envelope)).ok
    decoded = E2AEnvelope.from_dict(captured)
    assert captured['traceparent'] == traceparent
    assert decoded.traceparent == traceparent
    assert envelope.traceparent == traceparent
    assert captured['channel_context'] == channel_context
    assert decoded.channel_context == channel_context
    assert envelope.channel_context == channel_context
    assert not client._message_queues


@pytest.mark.asyncio
async def test_unary_timeout_cleans_queue_and_reports_timeout(monkeypatch):
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {'enabled': True, 'exporter': 'none'}})
    exporter = capture_spans(runtime)
    operation = telemetry.start_request_trace('r', 'chat.send', channel='web', connection_id='c')
    client = WebSocketConnection()
    client._server_ready = True
    class Socket:
        closed = False
        async def send(self, raw):
            pass
    client._ws = Socket()
    with telemetry.bind_request_trace(operation):
        with pytest.raises(RuntimeError, match='超时'):
            await client.send_request(E2AEnvelope(request_id='r', method='chat.send', channel='web'), timeout=0.01)
        assert telemetry.current_request_trace() is operation
    assert operation.outcome == 'timeout'
    call, = exporter.get_finished_spans()
    assert call.attributes['gateway.outcome'] == 'timeout'
    assert call.attributes['response_wait_timeout_ms'] == 10
    assert call.attributes['error.type'] == 'AgentServerUnaryTimeout'
    assert call.status.status_code == trace.StatusCode.ERROR
    assert not client._message_queues
    operation.finish('timeout')
    runtime.provider.shutdown()


@pytest.mark.asyncio
async def test_stream_producer_cancelled_error_reaches_consumer(monkeypatch):
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {'enabled': True, 'exporter': 'none'}})
    operation = telemetry.start_request_trace('r', 'chat.send', channel='web', connection_id='c')
    client = WebSocketConnection()
    client._server_ready = True
    class Socket:
        closed = False
        async def send(self, raw):
            raise asyncio.CancelledError()
    client._ws = Socket()
    with telemetry.bind_request_trace(operation):
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(anext(client.send_request_stream(
                E2AEnvelope(request_id='r', method='chat.send', channel='web'))), 1)
        assert telemetry.current_request_trace() is operation
    assert not client._message_queues
    operation.finish('cancelled')
    runtime.provider.shutdown()


@pytest.mark.asyncio
async def test_stream_close_cancels_blocked_producer_and_ends_child(monkeypatch):
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {'enabled': True, 'exporter': 'none'}})
    parent = telemetry.start_request_trace('parent', 'chat.send', channel='web', connection_id='c')
    client = WebSocketConnection()
    client._server_ready = True
    observed = {}
    class Socket:
        closed = False
        async def send(self, raw):
            observed['child'] = telemetry.current_request_trace()
            for sequence in range(5):
                chunk = AgentResponseChunk(request_id='child', channel_id='web', payload={'sequence': sequence})
                client._message_queues['child'].put_nowait(
                    encode_agent_chunk_for_wire(chunk, response_id='child', sequence=sequence))
    client._ws = Socket()
    envelope = E2AEnvelope(request_id='child', method='chat.send', channel='web')
    with telemetry.bind_request_trace(parent):
        stream = client.send_request_stream(envelope)
        await anext(stream)
        await asyncio.sleep(0)
        await asyncio.wait_for(stream.aclose(), 1)
        assert telemetry.current_request_trace() is parent
    assert observed['child'].finished
    assert not client._message_queues
    parent.finish('success')
    runtime.provider.shutdown()


@pytest.mark.asyncio
async def test_traced_stream_waits_for_consumer_before_advancing(monkeypatch):
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {'enabled': True, 'exporter': 'none'}})
    operation = telemetry.start_request_trace('r', 'chat.send', channel='web', connection_id='c')
    client = WebSocketConnection()
    advanced = []
    async def source(_envelope):
        for value in range(3):
            advanced.append(value)
            yield value
    monkeypatch.setattr(client, '_send_request_stream_scoped', source)
    with telemetry.bind_request_trace(operation):
        stream = client.send_request_stream(E2AEnvelope(request_id='r', method='chat.send', channel='web'))
        assert await anext(stream) == 0
        await asyncio.sleep(0)
        assert advanced == [0]
        assert await anext(stream) == 1
        await stream.aclose()
    operation.finish('success')
    runtime.provider.shutdown()

