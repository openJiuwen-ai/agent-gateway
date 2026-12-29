# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway import telemetry
from agent_gateway.extensions_v2.business_models import (
    BusinessMessage, DirectResponse, Dropped, NormalizedMessages, Rejected,
)
from agent_gateway.extensions_v2.business_runtime import execute_operation, run_business_handler
from agent_gateway.message_handler import message_handler as module
from tests.unit_tests.gateway.test_session_input_forwarding import gateway, message, receive

pytestmark = pytest.mark.asyncio


async def test_native_normalizes_once_before_real_agent_consumer(gateway, monkeypatch):
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock()

    async def apply(msg):
        msg.params["query"] = "rewritten @agent-planner"
        msg.metadata["interaction_context"] = "resume"
        return True

    handler._inbound_pipeline.apply.side_effect = apply
    handler._resolve_structured_attachments = lambda text, parts, **kw: text + " attachment"
    handler.get_or_create_channel_state(message("native", channel="feishu")).session_id = "sess-input-gateway"
    seen = []

    async def invoke(event_type, value, native):
        seen.append(event_type)
        result = await native(value)
        assert not client.calls
        return result

    monkeypatch.setattr(module, "invoke_business", invoke)
    await handler.publish_user_messages(message("native", channel="feishu", attachments=[{"name": "a"}]))
    await receive(handler, "native", event_type="chat.final")
    assert seen == ["gateway.session_bind_decide", "gateway.message_normalize"]
    assert handler._inbound_pipeline.apply.await_count == 1
    assert len(client.calls) == 1
    assert "rewritten" in client.calls[0].params["query"]
    assert "attachment" in client.calls[0].params["query"]
    assert "planner" in client.calls[0].params["query"]


async def test_degraded_normalize_context_sets_provenance_and_unknown_protocol(gateway, monkeypatch):
    handler, _ = gateway
    msg = message("context", channel="feishu")
    msg.user_id = "alice"
    context = handler._message_business_context(msg, "message_normalize")
    assert context.principal_id == "alice"
    assert context.provenance == "authenticated"
    monkeypatch.setattr(handler, "_resolve_control_channel_type", lambda current: "")
    assert handler._message_business_context(msg, "message_normalize").protocol == "unknown"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("count", [1, 2])
async def test_dispatched_normalization_defers_request_trace_completion(gateway, monkeypatch, stream, count):
    handler, client = gateway
    monkeypatch.setattr(telemetry, "_runtime", None)
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})

    async def normalize(event, value, native):
        return NormalizedMessages(tuple(BusinessMessage(str(i)) for i in range(count)))

    completed = asyncio.Queue()
    execute = client.execute

    async def observe_child(env):
        # Stream tracking is removed before the task releases its trace continuation.
        # Observe completion after the handler's callbacks, independently of the counter.
        asyncio.current_task().add_done_callback(lambda _: completed.put_nowait(env.request_id))
        return await execute(env)

    monkeypatch.setattr(client, "execute", observe_child)
    monkeypatch.setattr(module, "invoke_business", normalize)
    original = message("trace", stream=stream)
    try:
        await handler.publish_user_messages(original)
        operation = telemetry.get_message_trace(original)
        assert operation is not None
        # Hold the first reply as a slow writer while every child finishes.
        held = None
        finals = set()
        async with asyncio.timeout(5):
            while len(finals) < count:
                reply = await handler.consume_robot_messages()
                if (reply.payload or {}).get("event_type") == "chat.final":
                    assert telemetry.get_message_trace(reply) is operation
                    finals.add(reply.id)
                    if held is None:
                        held = reply
                        continue
                telemetry.release_response_trace(reply)
            assert {await completed.get() for _ in range(count)} == finals
        while (reply := await handler.consume_robot_messages(timeout=0)) is not None:
            telemetry.release_response_trace(reply)
        assert operation.producer_done and not operation.finished
        assert operation.pending_deliveries == 1
        telemetry.release_response_trace(held)
        assert operation.finished and operation.pending_deliveries == 0
    finally:
        await telemetry.shutdown_gateway_telemetry()


@pytest.mark.parametrize("result", [Dropped("irrelevant"), Rejected("DENIED"), NormalizedMessages(())])
async def test_terminal_results_never_send_agent(gateway, monkeypatch, result):
    handler, client = gateway
    consumptions = 0
    original = handler._consume_normalized_messages

    async def counted(*args, **kwargs):
        nonlocal consumptions
        consumptions += 1
        return await original(*args, **kwargs)

    async def invoke(*args):
        return result

    monkeypatch.setattr(module, "invoke_business", invoke)
    monkeypatch.setattr(handler, "_consume_normalized_messages", counted)
    handler.send_channel_notice = AsyncMock()
    await handler.publish_user_messages(message("terminal"))
    async with asyncio.timeout(5):
        while not consumptions:
            await asyncio.sleep(0)
    assert not client.calls
    handler.send_channel_notice.assert_not_awaited()


async def test_direct_response_uses_channel_reply_without_agent(gateway, monkeypatch):
    handler, client = gateway
    done = asyncio.Event()

    async def invoke(*args):
        return DirectResponse("local answer")

    async def notice(*args):
        done.set()

    monkeypatch.setattr(module, "invoke_business", invoke)
    handler.send_channel_notice = AsyncMock(side_effect=notice)
    await handler.publish_user_messages(message("direct"))
    await asyncio.wait_for(done.wait(), 5)
    assert handler.send_channel_notice.call_args.args[-1] == "local answer"
    assert not client.calls


@pytest.mark.parametrize("stream", [False, True])
async def test_multiple_replacement_messages_have_unique_single_dispatch(gateway, monkeypatch, stream):
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock()

    async def invoke(event, value, native):
        return NormalizedMessages((BusinessMessage("one"), BusinessMessage("two")))

    monkeypatch.setattr(module, "invoke_business", invoke)
    await handler.publish_user_messages(message("multi", stream=stream))
    await receive(handler, "multi:normalized:0", event_type="chat.final")
    await receive(handler, "multi:normalized:1", event_type="chat.final")
    assert [env.params["query"] for env in client.calls] == ["one", "two"]
    handler._inbound_pipeline.apply.assert_not_awaited()


async def test_public_ops_and_next_normalize_without_sending_until_final_result(gateway, monkeypatch):
    handler, client = gateway

    async def extension(event, ops, next_handler):
        independent = await execute_operation(ops, "gateway.message_normalize", {
            "message": BusinessMessage("independent"),
        })
        assert independent.messages[0].text == "independent"
        first = await next_handler(event)
        assert await next_handler(event) is first
        assert not client.calls
        return NormalizedMessages((replace(first.messages[0], text="final only"),))

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(extension, SimpleNamespace(released=False), event, ops, next_handler)

    bus = await _normalize_bus(wrapped)
    monkeypatch.setattr(
        "agent_gateway.extensions_v2.assembly.get_gateway_runtime",
        lambda: SimpleNamespace(config=SimpleNamespace(enabled=True), _started=True, bus=bus),
    )
    handler._inbound_pipeline = AsyncMock()
    handler._inbound_pipeline.apply.return_value = True
    await handler.publish_user_messages(message("ops"))
    await receive(handler, "ops", event_type="chat.final")
    assert len(client.calls) == 1
    assert client.calls[0].params["query"] == "final only"
    assert handler._inbound_pipeline.apply.await_count == 2


async def _normalize_bus(handler):
    from openjiuwen.core.events import Event, ExtensionEventBus, OPS_BUILD_EVENT_TYPE

    from agent_gateway.extensions_v2.business_runtime import register_business_events

    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler("gateway.message_normalize", handler, {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return bus


async def test_native_normalization_does_not_mutate_source_nested_params(gateway):
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock()
    source = message("isolated", attachments=[{"name": "original"}])

    async def apply(candidate):
        candidate.params["attachments"][0]["name"] = "normalized"
        return True

    handler._inbound_pipeline.apply.side_effect = apply
    handler._resolve_structured_attachments = lambda text, parts, **kw: text
    result, params, native_params = await handler._normalize_chat_message(source, False)
    assert source.params["attachments"] == [{"name": "original"}]
    assert params["attachments"] == [{"name": "original"}]
    assert result.messages[0].parts == ({"name": "normalized"},)
    assert not client.calls


async def test_structured_a2ui_client_event_survives_normalize(gateway, monkeypatch):
    """A2UI form submit is a dict; normalize must not Reject(INVALID_ARGUMENT)."""
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock(return_value=True)
    a2ui_event = {
        "type": "a2ui.client_event",
        "protocolVersion": "0.8",
        "event": {
            "userAction": {
                "name": "submit_registration",
                "surfaceId": "signup",
                "sourceComponentId": "submitBtn",
                "context": {"name": "张三", "email": "a@b.com"},
            }
        },
    }
    source = message(
        "a2ui-submit",
        query=a2ui_event,
        content=a2ui_event,
    )

    async def invoke(event_type, value, native):
        assert value.message.text == "[a2ui.client_event]"
        assert isinstance(value.message.text, str)
        return await native(value)

    monkeypatch.setattr(module, "invoke_business", invoke)
    result, _params, native_params = await handler._normalize_chat_message(source, False)
    assert isinstance(result, NormalizedMessages)
    assert len(result.messages) == 1
    assert result.messages[0].text == "[a2ui.client_event]"
    candidate_params, _ = next(iter(native_params.values()))
    assert candidate_params["query"]["type"] == "a2ui.client_event"
    assert candidate_params["query"]["event"]["userAction"]["context"]["name"] == "张三"
    assert candidate_params["content"]["type"] == "a2ui.client_event"

    # End-to-end: publish should forward the structured dict to AgentServer.
    await handler.publish_user_messages(source)
    await receive(handler, "a2ui-submit", event_type="chat.final")
    assert len(client.calls) == 1
    forwarded = client.calls[0].params["query"]
    assert isinstance(forwarded, dict)
    assert forwarded["type"] == "a2ui.client_event"
    assert forwarded["event"]["userAction"]["context"]["email"] == "a@b.com"


async def test_chat_inbound_payload_falls_back_past_empty_query():
    assert module.MessageHandler._chat_inbound_payload(
        {"query": "", "content": "from-content"}
    ) == "from-content"
    a2ui = {"type": "a2ui.client_event", "event": {}}
    assert module.MessageHandler._chat_inbound_payload(
        {"query": a2ui, "content": "ignored"}
    ) is a2ui


async def test_extension_rewritten_text_not_swallowed_by_fallback_dict(
    gateway, monkeypatch,
):
    """Extension-split messages must follow message.text, not leftover A2UI dict."""
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock(return_value=True)
    a2ui_event = {"type": "a2ui.client_event", "event": {"userAction": {}}}
    source = message("a2ui-rewrite", query=a2ui_event, content=a2ui_event)

    async def invoke(event_type, value, native):
        return NormalizedMessages((BusinessMessage(text="extension rewrote this"),))

    monkeypatch.setattr(module, "invoke_business", invoke)
    await handler.publish_user_messages(source)
    await receive(handler, "a2ui-rewrite", event_type="chat.final")
    assert len(client.calls) == 1
    assert client.calls[0].params["query"] == "extension rewrote this"


async def test_pipeline_exception_falls_back_to_forwarding(gateway):
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock()
    handler._inbound_pipeline.apply.side_effect = RuntimeError("normalize failed")
    await handler.publish_user_messages(message("failure"))
    await receive(handler, "failure", event_type="chat.final")
    assert len(client.calls) == 1


async def test_failed_child_dispatch_cancels_started_sibling_streams(gateway, monkeypatch):
    handler, client = gateway
    handler._inbound_pipeline = AsyncMock()

    async def invoke(event, value, native):
        return NormalizedMessages((BusinessMessage("one"), BusinessMessage("two")))

    monkeypatch.setattr(module, "invoke_business", invoke)

    cancelled: list[str] = []

    async def dispatch(msg, *, cancel_existing=True):
        if msg.id.endswith(":normalized:1"):
            raise RuntimeError("child dispatch failed")
        task = asyncio.create_task(asyncio.sleep(60))
        handler._stream_tasks[msg.id] = task
        handler._stream_channels[msg.id] = msg.channel_id
        handler._stream_sessions[msg.id] = msg.session_id
        task.add_done_callback(
            lambda done: cancelled.append(msg.id) if done.cancelled() else None
        )
        return True

    monkeypatch.setattr(handler, "_dispatch_agent_message", dispatch)
    await handler.publish_user_messages(message("sibling"))

    error = await receive(handler, "sibling", ok=False)
    assert "child dispatch failed" in (error.payload or {}).get("error", "")
    await asyncio.sleep(0)
    assert cancelled == ["sibling:normalized:0"]
    assert "sibling:normalized:0" not in handler._stream_tasks
