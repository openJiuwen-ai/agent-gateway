# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager.protocol.ag_ui.http import ANONYMOUS_PRINCIPAL, RUN_PATH
from tests.unit_tests.gateway.test_ag_ui import body, client, decode, make_app, user

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def business_bus(monkeypatch):
    from openjiuwen.core.events import Event, ExtensionEventBus, OPS_BUILD_EVENT_TYPE
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.business_runtime import register_business_events

    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return bus


@pytest.mark.parametrize("mode", ["native", "rewrite", "rewrite_empty", "multiple", "direct", "drop", "reject", "empty"])
async def test_business_normalize_consumes_wire_input_and_final_result(tmp_path, business_bus, mode):
    from openjiuwen.core.events import Event
    from agent_gateway.extensions_v2.business_models import (
        BusinessMessage, DirectResponse, Dropped, NormalizedMessages, Rejected,
    )

    app, host, store = make_app(tmp_path)
    wire = body([user(text=[{"type": "text", "text": "original"}])],
                state={"value": 1}, context=[{"description": "desc", "value": "ctx"}],
                forwardedProps={"session_id": "untrusted", "nested": {"v": 2}})
    seen = []

    async def normalization(event, ops, next_handler):
        message = event.event_input.message
        assert message.parts == ({"type": "text", "text": "original"},)
        assert message.metadata["run"]["forwardedProps"] == wire["forwardedProps"]
        assert message.metadata["run"]["state"] == wire["state"]
        assert "create_token" not in repr(message)
        seen.append(message)
        if mode == "direct":
            return DirectResponse("local answer")
        if mode == "drop":
            return Dropped("ignored")
        if mode == "reject":
            return Rejected("DENIED", "blocked")
        if mode == "multiple":
            return NormalizedMessages((BusinessMessage(text="first"), BusinessMessage(parts=({"type": "text", "text": "second"},))))
        if mode == "empty":
            return NormalizedMessages(())
        if mode == "rewrite_empty":
            value = replace(event.event_input, message=replace(message, text="", parts=()))
            return await next_handler(Event(event.event_type, value))
        if mode == "rewrite":
            value = replace(event.event_input, message=replace(message, text="rewritten", parts=()))
            result = await next_handler(Event(event.event_type, value))
        else:
            result = await next_handler(event)
        assert result.messages[0].text == ("rewritten" if mode == "rewrite" else "original")
        assert "query" not in result.messages[0].metadata
        return result

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=wire)
    assert len(seen) == 1
    if mode in ("empty", "rewrite_empty"):
        assert response.status_code == 400
        assert response.json()["code"] == "EMPTY_INPUT"
        assert not host.inputs and not host.creates
        return
    events = decode(response)
    assert events[-1]["type"] == ("RUN_ERROR" if mode == "reject" else "RUN_FINISHED")
    if mode in ("direct", "drop", "reject"):
        assert not host.inputs and not host.creates and not host.cancelled
        claim = store.claim("alice", "thread", "next")
        if mode == "direct":
            assert [item["delta"] for item in events if item["type"] == "TEXT_MESSAGE_CONTENT"] == ["local answer"]
            message_id = next(item["messageId"] for item in events if item["type"] == "TEXT_MESSAGE_START")
            assert claim["messages"] == [
                {"id": "u1", "role": "user", "request_id": message_id, "local": True},
                {"id": message_id, "role": "assistant", "request_id": message_id, "local": True},
            ]
            assert claim["pending"] == []
        elif mode == "drop":
            assert [(item["id"], item["role"]) for item in claim["messages"]] == [("u1", "user")]
            assert claim["pending"] == []
        else:
            assert not claim["messages"]
        if mode == "reject":
            assert events[-1]["code"] == "DENIED"
        store.save("alice", "thread", claim, release=True)
    else:
        assert len(host.inputs) == 1
        params = host.inputs[0][3]
        assert params["query"] == {"native": "original", "rewrite": "rewritten", "multiple": "first\nsecond"}[mode]


async def test_dropped_input_is_replayable_by_next_run(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, _ = make_app(tmp_path)
    calls = []

    async def normalization(event, ops, next_handler):
        calls.append(event)
        if len(calls) == 1:
            return Dropped("ignored")
        return await next_handler(event)

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body()))
        assert first[-1]["type"] == "RUN_FINISHED"
        second = decode(await http.post(RUN_PATH, json=body([user(), user("u2", "next")], "r2")))
    assert second[-1]["type"] == "RUN_FINISHED"
    assert len(host.inputs) == 1


async def test_direct_response_cannot_consume_pending_tool_batch(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import DirectResponse

    app, host, store = make_app(tmp_path)
    host.behavior = "tools"
    calls = []

    async def normalization(event, ops, next_handler):
        raw = event.event_input.message.metadata["run"]
        if raw["messages"][-1]["role"] == "tool":
            calls.append(raw)
            return DirectResponse("done")
        return await next_handler(event)

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    tools = [{"name": "set_value", "description": "Set", "parameters": {}}]
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body(tools=tools)))
        aid = next(item["parentMessageId"] for item in first if item["type"] == "TOOL_CALL_START")
        old = [user(), {"id": aid, "role": "assistant", "toolCalls": [
            {"id": "call1", "type": "function", "function": {"name": "set_value", "arguments": "{}"}},
        ]}]
        results = [{"id": "result1", "role": "tool", "toolCallId": "call1", "content": "ok"}]
        host.behavior = "text"
        # 短路无法通知宿主收尾挂起的工具中断，消费这批结果会让两侧状态永久分叉。
        second = await http.post(RUN_PATH, json=body(old + results, "r2", tools=tools, state=None))
        assert second.status_code == 409
        assert second.json()["code"] == "TOOL_RESULTS_MISMATCH"
        claim = store.claim("alice", "thread", "check")
        assert [call["id"] for call in claim["pending"]] == ["call1", "call2"]
        assert [(item["id"], item["role"]) for item in claim["messages"]] == [
            ("u1", "user"), (aid, "assistant"),
        ]
        store.save("alice", "thread", claim, release=True)
    assert len(calls) == 1
    assert len(host.inputs) == 1


async def test_text_and_parts_override_match_generated_input(tmp_path, business_bus):
    from openjiuwen.core.events import Event

    app, host, _ = make_app(tmp_path)

    async def normalization(event, ops, next_handler):
        message = event.event_input.message
        merged = replace(message, text="head", parts=({"type": "text", "text": " tail"},))
        return await next_handler(Event(event.event_type, replace(event.event_input, message=merged)))

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_FINISHED"
    assert host.inputs[0][3]["query"] == "head tail"


async def test_text_and_multiple_parts_follow_text_first_wire_order(tmp_path, business_bus):
    from openjiuwen.core.events import Event

    app, host, _ = make_app(tmp_path)

    async def normalization(event, ops, next_handler):
        message = event.event_input.message
        merged = replace(message, text="head", parts=(
            {"type": "text", "text": " one"},
            {"type": "text", "text": " two"},
        ))
        return await next_handler(Event(event.event_type, replace(event.event_input, message=merged)))

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_FINISHED"
    assert host.inputs[0][3]["query"] == "head one two"


@pytest.mark.parametrize("parts", [
    ({"type": "bogus"},),
    ({"type": "image", "source": {"type": "url", "value": "https://example.invalid/x.png"}},),
])
async def test_non_text_extension_parts_are_rejected_with_not_supported(tmp_path, business_bus, parts):
    from openjiuwen.core.events import Event

    app, host, _ = make_app(tmp_path)

    async def normalization(event, ops, next_handler):
        message = event.event_input.message
        merged = replace(message, text="", parts=parts)
        return await next_handler(Event(event.event_type, replace(event.event_input, message=merged)))

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=body())
    assert response.status_code == 400
    assert response.json()["code"] == "NOT_SUPPORTED"
    assert not host.inputs


async def test_direct_response_is_replayable_by_next_run(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import DirectResponse

    app, host, _ = make_app(tmp_path)
    calls = []

    async def normalization(event, ops, next_handler):
        calls.append(event)
        if len(calls) == 1:
            return DirectResponse("local answer")
        return await next_handler(event)

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body()))
        message_id = next(item["messageId"] for item in first if item["type"] == "TEXT_MESSAGE_START")
        messages = [
            user(),
            {"id": message_id, "role": "assistant", "content": "local answer"},
            user("u2", "next"),
        ]
        second = decode(await http.post(RUN_PATH, json=body(messages, "r2")))
        host_message_id = next(item["messageId"] for item in second if item["type"] == "TEXT_MESSAGE_START")
        third = decode(await http.post(RUN_PATH, json=body(
            [*messages, {"id": host_message_id, "role": "assistant", "content": "hello world"},
             user("u3", "third")], "r3",
        )))
    assert second[-1]["type"] == "RUN_FINISHED"
    assert third[-1]["type"] == "RUN_FINISHED"
    assert len(host.inputs) == 2


async def test_empty_direct_response_is_replayable_by_next_run(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import DirectResponse

    app, host, store = make_app(tmp_path)
    calls = []

    async def normalization(event, ops, next_handler):
        calls.append(event)
        if len(calls) == 1:
            return DirectResponse("")
        return await next_handler(event)

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body()))
        # 空文本不下发任何 TextMessage 事件，客户端历史里不会再出现 assistant 消息。
        assert not [item for item in first if item["type"].startswith("TEXT_MESSAGE")]
        claim = store.claim("alice", "thread", "check")
        assert [(item["id"], item["role"]) for item in claim["messages"]] == [("u1", "user")]
        store.save("alice", "thread", claim, release=True)
        second = decode(await http.post(RUN_PATH, json=body([user(), user("u2", "next")], "r2")))
    assert second[-1]["type"] == "RUN_FINISHED"
    assert host.inputs[0][3]["query"] == "next"


async def test_extension_cannot_drop_pending_tool_results(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import BusinessMessage, NormalizedMessages

    app, host, store = make_app(tmp_path)
    host.behavior = "tools"
    calls = []

    async def normalization(event, ops, next_handler):
        raw = event.event_input.message.metadata["run"]
        if raw["messages"][-1]["role"] == "tool":
            calls.append(raw)
            return NormalizedMessages((BusinessMessage(text="ignored results"),))
        return await next_handler(event)

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    tools = [{"name": "set_value", "description": "Set", "parameters": {}}]
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body(tools=tools)))
        aid = next(item["parentMessageId"] for item in first if item["type"] == "TOOL_CALL_START")
        old = [user(), {"id": aid, "role": "assistant", "toolCalls": [
            {"id": "call1", "type": "function", "function": {"name": "set_value", "arguments": "{}"}},
            {"id": "call2", "type": "function", "function": {"name": "set_value", "arguments": "{}"}},
        ]}]
        results = [
            {"id": "result1", "role": "tool", "toolCallId": "call1", "content": "ok"},
            {"id": "result2", "role": "tool", "toolCallId": "call2", "content": "ok"},
        ]
        host.behavior = "text"
        # 扩展丢弃工具结果时不能按新 query 下发，否则宿主挂起的中断无人应答。
        second = await http.post(RUN_PATH, json=body(old + results, "r2", tools=tools, state=None))
        assert second.status_code == 409
        assert second.json()["code"] == "TOOL_RESULTS_MISMATCH"
        claim = store.claim("alice", "thread", "check")
        assert [call["id"] for call in claim["pending"]] == ["call1", "call2"]
        assert [(item["id"], item["role"]) for item in claim["messages"]] == [
            ("u1", "user"), (aid, "assistant"),
        ]
        store.save("alice", "thread", claim, release=True)
    assert len(calls) == 1
    assert len(host.inputs) == 1


async def test_extension_tool_answers_require_pending_batch(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import BusinessMessage, NormalizedMessages

    app, host, _ = make_app(tmp_path)

    async def normalization(event, ops, next_handler):
        answer = {
            "interrupt_id": "interrupt1", "request_id": "call1",
            "result": {"content": [], "is_error": False},
        }
        return NormalizedMessages((
            BusinessMessage(parts=(answer,), metadata={"source": "client_tool_interrupt"}),
        ))

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=body())
    assert response.status_code == 409
    assert response.json()["code"] == "TOOL_RESULTS_MISMATCH"
    assert not host.inputs


async def test_direct_response_still_validates_client_history(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import DirectResponse

    app, host, _ = make_app(tmp_path)

    async def normalization(event, ops, next_handler):
        return DirectResponse("local answer")

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=body([
            user(), {"id": "stale", "role": "assistant", "content": "not sent"}, user("u2", "next"),
        ]))
    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"
    assert not host.inputs


async def test_business_normalize_preserves_complete_tool_batch(tmp_path, business_bus):
    app, host, _ = make_app(tmp_path)
    host.behavior = "tools"
    seen = []

    async def normalization(event, ops, next_handler):
        raw = event.event_input.message.metadata["run"]
        result = await next_handler(event)
        if raw["messages"][-1]["role"] == "tool":
            seen.append(result)
            assert "state" in raw and raw["state"] is None
            assert result.messages[0].metadata["source"] == "client_tool_interrupt"
            assert [part["interrupt_id"] for part in result.messages[0].parts] == ["interrupt1", "interrupt2"]
        return result

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    tools = [{"name": "set_value", "description": "Set", "parameters": {}}]
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body(tools=tools)))
        aid = next(item["parentMessageId"] for item in first if item["type"] == "TOOL_CALL_START")
        old = [user(), {"id": aid, "role": "assistant", "toolCalls": [
            {"id": f"call{n}", "type": "function", "function": {"name": "set_value", "arguments": "{}"}}
            for n in (1, 2)]}]
        results = [{"id": f"result{n}", "role": "tool", "toolCallId": f"call{n}", "content": "ok"} for n in (1, 2)]
        host.behavior = "text"
        events = decode(await http.post(RUN_PATH, json=body(old + results, "r2", tools=tools, state=None)))
    assert events[-1]["type"] == "RUN_FINISHED"
    assert len(seen) == 1
    assert len(host.inputs) == 2
    assert host.inputs[-1][3]["source"] == "client_tool_interrupt"
    assert host.inputs[-1][3]["run_context"]["state"] is None


async def test_direct_normalized_messages_still_validates_client_history(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import BusinessMessage, NormalizedMessages

    app, host, _ = make_app(tmp_path)

    async def normalization(event, ops, next_handler):
        return NormalizedMessages((BusinessMessage(text="original"),))

    business_bus.register_event_handler("gateway.message_normalize", normalization, {})
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=body([
            user(), {"id": "stale", "role": "assistant", "content": "not sent"}, user("u2", "next"),
        ]))
    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"
    assert not host.inputs


async def test_normalization_input_without_run_metadata_is_bad_request():
    from agent_gateway.channel_manager.protocol.ag_ui.adapter import normalize_input
    from agent_gateway.channel_manager.protocol.ag_ui.store import AGUIError
    from agent_gateway.extensions_v2.business_models import BusinessMessage

    with pytest.raises(AGUIError) as excinfo:
        normalize_input(BusinessMessage(text="detached"), {"messages": [], "pending": []})
    assert excinfo.value.code == "BAD_REQUEST"


async def test_pending_tool_batch_without_results_is_rejected():
    from agent_gateway.channel_manager.protocol.ag_ui.adapter import normalize_input
    from agent_gateway.channel_manager.protocol.ag_ui.store import AGUIError
    from agent_gateway.extensions_v2.business_models import BusinessMessage

    thread = {"messages": [], "pending": [{"id": "call1", "interrupt_id": "intr"}]}
    message = BusinessMessage(text="hello", metadata={"run": body(state={})})
    with pytest.raises(AGUIError) as excinfo:
        normalize_input(message, thread)
    assert excinfo.value.code == "TOOL_RESULTS_MISMATCH"


async def test_native_non_text_parts_keep_baseline_rejection(tmp_path):
    app, host, _ = make_app(tmp_path)
    parts = [
        {"type": "text", "text": "hello"},
        {"type": "image", "source": {"type": "url", "value": "https://example.invalid/x.png"}},
    ]
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=body([user("u1", parts)]))
    assert response.status_code == 400
    assert response.json()["error"] == "only text user messages are supported"
    assert not host.inputs and not host.creates


async def test_native_non_text_parts_are_checked_after_history(tmp_path):
    app, host, _ = make_app(tmp_path)
    parts = [
        {"type": "text", "text": "next"},
        {"type": "image", "source": {"type": "url", "value": "https://example.invalid/x.png"}},
    ]
    messages = [
        user(),
        {"id": "stale", "role": "assistant", "content": "not sent"},
        user("u2", parts),
    ]
    async with client(app) as http:
        decode(await http.post(RUN_PATH, json=body()))
        response = await http.post(RUN_PATH, json=body(messages, "r2"))
    assert response.status_code == 409
    assert response.json()["code"] == "HISTORY_MISMATCH"
    assert len(host.inputs) == 1
