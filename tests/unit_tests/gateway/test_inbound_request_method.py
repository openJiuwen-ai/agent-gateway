"""入站归一化不能假设 req_method 一定是本地枚举。

方法枚举归 AgentServer：未登记方法从 ACP 适配层进来时是纯字符串。归一化、
路由、投递都得按字符串处理，否则 ``req_method.value`` 会在赋值机上抛
``AttributeError``。
"""
from __future__ import annotations

from typing import Any

import pytest

from e2a.message import Message

from agent_gateway.application import inbound
from agent_gateway.application.inbound import (
    MessagePreprocessor,
    _normalize_gateway_message,
)
from agent_gateway.common.protocol_methods import ReqMethod


def _message(req_method: Any) -> Message:
    return Message(
        id="req-1",
        type="req",
        channel_id="acp",
        session_id="sess-1",
        params={"session_id": "sess-1"},
        timestamp=0.0,
        ok=True,
        req_method=req_method,
    )


class _ChannelManager:
    def __init__(self) -> None:
        self.delivered: list[Message] = []

    async def deliver_to_message_handler(self, msg: Message) -> None:
        self.delivered.append(msg)


async def _noop(_msg: Any) -> None:
    return None


def test_normalize_keeps_unknown_method_string() -> None:
    normalized = _normalize_gateway_message(_message("team.brand.new"))

    assert normalized.req_method == "team.brand.new"
    assert normalized.params["session_id"] == "sess-1"


def test_normalize_still_accepts_enum_method() -> None:
    normalized = _normalize_gateway_message(_message(ReqMethod.CHAT_SEND))

    assert normalized.req_method is ReqMethod.CHAT_SEND


@pytest.mark.asyncio
async def test_forward_delivers_unknown_method_string(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inbound, "_refresh_expired_login_credential", _noop)
    monkeypatch.setattr(inbound, "_inject_session_work_mode", lambda _msg: None)
    preprocessor = MessagePreprocessor()
    manager = _ChannelManager()

    await preprocessor.forward(_message("team.brand.new"), manager)

    assert len(manager.delivered) == 1
    assert manager.delivered[0].req_method == "team.brand.new"


@pytest.mark.asyncio
async def test_for_channel_routes_unknown_method_string_as_passthrough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inbound, "_refresh_expired_login_credential", _noop)
    monkeypatch.setattr(inbound, "_inject_session_work_mode", lambda _msg: None)
    preprocessor = MessagePreprocessor()
    manager = _ChannelManager()
    handle = preprocessor.for_channel(
        manager,
        forward_methods=frozenset(),
        no_local_methods=frozenset(),
        source_label="ACP",
        local_methods=frozenset({"session.create"}),
    )

    forwarded = await handle(_message("team.brand.new"))

    assert forwarded is True
    assert len(manager.delivered) == 1
    assert manager.delivered[0].req_method == "team.brand.new"


@pytest.mark.asyncio
async def test_for_channel_skips_local_and_denied_methods() -> None:
    preprocessor = MessagePreprocessor()
    manager = _ChannelManager()
    handle = preprocessor.for_channel(
        manager,
        forward_methods=frozenset({"chat.send"}),
        no_local_methods=frozenset(),
        source_label="Web",
        local_methods=frozenset({"session.list"}),
    )

    assert await handle(_message("session.list")) is False
    assert await handle(_message("gateway.internal.ping")) is False
    assert manager.delivered == []


@pytest.mark.asyncio
async def test_for_channel_injects_work_mode_for_session_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    injected: list[Message] = []

    def _inject(msg: Message) -> None:
        injected.append(msg)
        msg.params["work_mode"] = "code"

    monkeypatch.setattr(inbound, "_refresh_expired_login_credential", _noop)
    monkeypatch.setattr(inbound, "_inject_session_work_mode", _inject)
    preprocessor = MessagePreprocessor()
    manager = _ChannelManager()
    handle = preprocessor.for_channel(
        manager,
        forward_methods=frozenset({"session.create"}),
        no_local_methods=frozenset(),
        source_label="Web",
        local_methods=frozenset(),
    )

    await handle(_message(ReqMethod.SESSION_CREATE))

    assert len(injected) == 1
    assert manager.delivered[0].params["work_mode"] == "code"


@pytest.mark.asyncio
async def test_tui_inbound_never_invokes_registered_channel_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """守卫：真实 /tui 入站（含 register_ws 委托与转发）不得触发 TuiChannel 的入站回调。

    TUI 入站只走 protocol_runtime -> InboundQueue -> preprocessor.forward；
    TuiChannel 上的回调若被接线，本地方法与内部前缀方法会被直接投递给 AgentServer。
    """
    import dataclasses
    import json

    from agent_gateway.channel_manager.tui.tui_channel import TuiChannel, TuiChannelConfig
    from agent_gateway.channel_manager.web.app_web_handlers import _DummyBus
    from tests.unit_tests.gateway.test_app_gateway_acp import FakeWebSocket, build_server

    monkeypatch.delenv("AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS", raising=False)
    server = build_server()
    channel = TuiChannel(TuiChannelConfig(enabled=True), _DummyBus())
    calls: list[object] = []
    channel.on_message(calls.append)
    server.config.routes["/tui"] = dataclasses.replace(
        server.config.routes["/tui"], ws_channel=channel,
    )
    forwarded: list[Message] = []

    async def _on_message(msg: Message) -> None:
        forwarded.append(msg)

    server.on_message(_on_message)
    await server.handle_raw_message_public(
        FakeWebSocket(),
        json.dumps(
            {
                "type": "req",
                "id": "req-tui",
                "method": "chat.send",
                "params": {"session_id": "sess-tui", "content": "hi"},
            }
        ),
        path="/tui",
    )

    assert len(forwarded) == 1
    assert calls == []

