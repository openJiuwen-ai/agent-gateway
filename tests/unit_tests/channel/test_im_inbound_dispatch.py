# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import types
from dataclasses import replace
from types import SimpleNamespace

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
from e2a.message import Message

from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import Admitted, AnonymousPrincipal, Rejected, ResolvedPrincipal
from agent_gateway.extensions_v2.business_runtime import register_business_events, run_business_handler

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.inbound_dispatch import (
    dispatch_inbound_message,
)

pytestmark = pytest.mark.asyncio


def _message() -> Message:
    return Message(
        id="inbound-1",
        type="req",
        channel_id="test",
        session_id="session-1",
        params={"content": "hello"},
        timestamp=0,
        ok=True,
    )


async def test_dispatch_uses_sync_callback_without_bus_fallback() -> None:
    router = RobotMessageRouter()
    message = _message()
    received: list[Message] = []

    await dispatch_inbound_message(
        message,
        router=router,
        callback=received.append,
    )

    assert received == [message]
    assert router.pending_incoming_count == 0


async def test_dispatch_awaits_async_callback_without_bus_fallback() -> None:
    router = RobotMessageRouter()
    message = _message()
    received: list[Message] = []

    async def callback(value: Message) -> None:
        received.append(value)

    await dispatch_inbound_message(
        message,
        router=router,
        callback=callback,
    )

    assert received == [message]
    assert router.pending_incoming_count == 0


async def test_dispatch_routes_to_bus_without_callback() -> None:
    router = RobotMessageRouter()
    message = _message()

    await dispatch_inbound_message(
        message,
        router=router,
        callback=None,
    )

    assert router.pending_incoming_count == 1
    assert await router.wait_for_user_message() is message


async def test_dispatch_callback_result_does_not_trigger_bus_fallback() -> None:
    router = RobotMessageRouter()
    message = _message()

    async def callback(_: Message) -> bool:
        return False

    await dispatch_inbound_message(
        message,
        router=router,
        callback=callback,
    )

    assert router.pending_incoming_count == 0


async def test_dispatch_awaits_generator_coroutine() -> None:
    router = RobotMessageRouter()
    callback_completed = []

    @types.coroutine
    def callback_result():
        yield from asyncio.sleep(0).__await__()
        callback_completed.append(True)

    result = callback_result()

    await dispatch_inbound_message(
        _message(),
        router=router,
        callback=lambda _: result,
    )

    assert callback_completed == [True]


async def test_dispatch_awaits_future() -> None:
    router = RobotMessageRouter()
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    future.set_result(True)

    await dispatch_inbound_message(
        _message(),
        router=router,
        callback=lambda _: future,
    )

    assert future.done() is True


@pytest.fixture(autouse=True)
def no_runtime(monkeypatch):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)


async def _install(monkeypatch, handlers, enabled=True):
    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    for name, handler in handlers.items():
        def wrap(callback):
            async def guarded(event, ops, next_handler):
                return await run_business_handler(callback, SimpleNamespace(_released=False), event, ops, next_handler)
            return guarded
        bus.register_event_handler(name, wrap(handler), {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=enabled), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


@pytest.mark.parametrize("callback_path", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
async def test_platform_native_identity_and_next_once(monkeypatch, callback_path, enabled):
    router = RobotMessageRouter()
    message = _message()
    message.provider = "slack"
    message.user_id = "platform-user"
    message.metadata = {"slack_user_id": "platform-user", "keep": "value"}
    seen, order = [], []

    async def passthrough(event, ops, next_handler):
        order.append(event.event_type)
        assert not seen
        assert router.pending_incoming_count == 0
        first = await next_handler(event)
        assert await next_handler(event) == first
        if event.event_type == "gateway.identity_resolve":
            assert event.event_input.hint["user_id"] == "platform-user"
            assert event.event_input.hint["channel_id"] == "test"
            assert event.event_input.hint["session_id"] == "session-1"
            assert first == ResolvedPrincipal("platform-user", provenance="platform", attributes={"provider": "slack"})
        else:
            assert event.event_input.context.principal_id == "platform-user"
            assert event.event_input.context.provenance == "platform"
        return first

    await _install(monkeypatch, {name: passthrough for name in (
        "gateway.identity_resolve", "gateway.admission_decide",
    )}, enabled=enabled)
    await dispatch_inbound_message(message, router=router, callback=seen.append if callback_path else None)
    received = seen[0] if callback_path else await router.wait_for_user_message()
    assert received is message
    assert received.user_id == received.metadata["user_id"] == "platform-user"
    assert received.metadata["gateway_identity"]["provenance"] == "platform"
    assert received.metadata["keep"] == "value"
    assert router.pending_incoming_count == 0
    assert len(seen) == int(callback_path)
    assert order == (["gateway.identity_resolve", "gateway.admission_decide"] if enabled else [])


@pytest.mark.parametrize("callback_path", [False, True])
@pytest.mark.parametrize("anonymous", [False, True])
async def test_replacement_is_consumed_by_admission_and_delivery(monkeypatch, callback_path, anonymous):
    message = _message()
    message.user_id = "old-user"
    message.metadata = {"user_id": "old-user", "feishu_open_id": "platform-open-id"}
    router = RobotMessageRouter()
    seen = []
    expected = AnonymousPrincipal({"role": "visitor"}) if anonymous else ResolvedPrincipal(
        "business-user", "tenant-1", "extension", {"role": "member"},
    )

    async def identity(event, ops, next_handler):
        return expected

    async def admission(event, ops, next_handler):
        context = event.event_input.context
        assert context.principal_id == (None if anonymous else "business-user")
        assert context.tenant_id == (None if anonymous else "tenant-1")
        assert context.provenance == ("anonymous" if anonymous else "extension")
        assert context.attributes == expected.attributes
        return Admitted({"locale": "zh"})

    await _install(monkeypatch, {"gateway.identity_resolve": identity, "gateway.admission_decide": admission})
    await dispatch_inbound_message(message, router=router, callback=seen.append if callback_path else None)
    received = seen[0] if callback_path else await router.wait_for_user_message()
    assert received.user_id == received.metadata["user_id"] == (None if anonymous else "business-user")
    assert received.metadata["feishu_open_id"] == "platform-open-id"
    assert received.metadata["gateway_identity"]["attributes"] == expected.attributes
    assert received.metadata["gateway_admission"] == {"locale": "zh"}


@pytest.mark.parametrize("key", ["user_id", "im_sender_user_id", "feishu_open_id", "open_id",
    "dingtalk_sender_id", "discord_user_id", "slack_user_id", "wecom_user_id", "wechat_user_id", "sender_id"])
async def test_native_maps_decoded_platform_metadata(key):
    message = _message()
    message.metadata = {key: "platform-user"}
    router = RobotMessageRouter()
    await dispatch_inbound_message(message, router=router, callback=None)
    assert (await router.wait_for_user_message()).user_id == "platform-user"


async def test_native_anonymous_keeps_default_bus_path():
    message = _message()
    router = RobotMessageRouter()
    await dispatch_inbound_message(message, router=router, callback=None)
    assert await router.wait_for_user_message() is message
    assert message.user_id is None
    assert "user_id" not in message.metadata
    assert message.metadata["gateway_identity"]["provenance"] == "anonymous"


@pytest.mark.parametrize("callback_path", [False, True])
@pytest.mark.parametrize("stage", ["gateway.identity_resolve", "gateway.admission_decide"])
@pytest.mark.parametrize("failure", ["reject", "exception", "invalid", "changed_input"])
async def test_decision_failure_never_dispatches(monkeypatch, callback_path, stage, failure):
    message = _message()
    message.user_id = "original"
    message.metadata = {"user_id": "original"}
    router = RobotMessageRouter()
    seen = []

    async def deny(event, ops, next_handler):
        if failure == "exception":
            raise RuntimeError("failure")
        if failure == "invalid":
            return object()
        if failure == "changed_input":
            changes = {"hint": {"user_id": "forged"}} if stage.endswith("identity_resolve") else {"intent": "other"}
            return await next_handler(Event(stage, replace(event.event_input, **changes)))
        return Rejected("FORBIDDEN")

    await _install(monkeypatch, {stage: deny})
    await dispatch_inbound_message(message, router=router, callback=seen.append if callback_path else None)
    assert not seen
    assert router.pending_incoming_count == 0
    assert message.user_id == "original"
    assert message.metadata == {"user_id": "original"}


async def test_business_runtime_exception_fails_closed(monkeypatch):
    from agent_gateway.channel_manager.im_platforms import inbound_dispatch

    async def fail(*args, **kwargs):
        raise RuntimeError("runtime failed")

    monkeypatch.setattr(inbound_dispatch, "invoke_business", fail)
    router = RobotMessageRouter()
    received = []
    await dispatch_inbound_message(_message(), router=router, callback=received.append)
    assert not received
    assert router.pending_incoming_count == 0


async def test_message_subject_precedes_metadata_identity():
    message = _message()
    message.user_id = "decoded-user"
    message.metadata = {"user_id": "stale-user", "im_sender_user_id": "platform-sender"}
    router = RobotMessageRouter()
    await dispatch_inbound_message(message, router=router, callback=None)
    received = await router.wait_for_user_message()
    assert received.user_id == received.metadata["user_id"] == "decoded-user"
    assert received.metadata["im_sender_user_id"] == "platform-sender"


async def test_callback_exception_is_not_swallowed_or_routed():
    router = RobotMessageRouter()

    def callback(message):
        raise RuntimeError("callback failed")

    with pytest.raises(RuntimeError, match="callback failed"):
        await dispatch_inbound_message(_message(), router=router, callback=callback)
    assert router.pending_incoming_count == 0
