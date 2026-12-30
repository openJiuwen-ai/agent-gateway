# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web 请求方法路由：本地白名单 + 默认透传。"""

import json

import pytest
from e2a.message import ReqMethod

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.req_method_routing import (
    ROUTE_DENIED,
    ROUTE_FORWARD,
    ROUTE_FORWARD_UNKNOWN,
    ROUTE_LOCAL,
    UNKNOWN_METHOD_FORWARD,
    UNKNOWN_METHOD_LOCAL,
    route_req_method,
)
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig


def test_forward_list_wins_over_local_registration():
    assert (
        route_req_method("session.create", forward_methods={"session.create"}, local_methods={"session.create"})
        == ROUTE_FORWARD
    )


def test_registered_local_method_stays_local():
    assert (
        route_req_method("session.list", forward_methods={"session.create"}, local_methods={"session.list"})
        == ROUTE_LOCAL
    )


def test_unknown_method_is_forwarded_by_default():
    assert route_req_method("feature.new", forward_methods=set(), local_methods=set()) == ROUTE_FORWARD_UNKNOWN


def test_unknown_method_not_forwarded_when_switch_is_off():
    assert (
        route_req_method("feature.new", forward_methods=set(), local_methods=set(), forward_unknown=False)
        == ROUTE_LOCAL
    )


@pytest.mark.parametrize(
    "method",
    [
        "gateway.internal.call",
        "admin.reset",
        "extension.internal.tick",
        "jiuwenmate.channel_config.sync",
    ],
)
def test_denied_prefixes_are_never_forwarded(method):
    assert route_req_method(method, forward_methods=set(), local_methods=set()) == ROUTE_DENIED


def test_channel_config_sync_is_denied_even_if_marked_forward():
    method = "jiuwenmate.channel_config.sync"
    assert (
        route_req_method(method, forward_methods={method}, local_methods=set())
        == ROUTE_DENIED
    )


def test_channel_declaring_local_policy_keeps_unknown_method_local():
    assert (
        route_req_method(
            "feature.new", forward_methods=set(), local_methods=set(),
            unknown_method=UNKNOWN_METHOD_LOCAL,
        )
        == ROUTE_LOCAL
    )


def test_forward_policy_defaults_to_passthrough():
    assert (
        route_req_method(
            "feature.new", forward_methods=set(), local_methods=set(),
            unknown_method=UNKNOWN_METHOD_FORWARD,
        )
        == ROUTE_FORWARD_UNKNOWN
    )


def test_env_switch_disables_passthrough(monkeypatch):
    monkeypatch.setenv("AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS", "0")
    assert route_req_method("feature.new", forward_methods=set(), local_methods=set()) == ROUTE_LOCAL


def test_ensure_req_method_registers_missing_member():
    from agent_gateway.common.protocol_compat import ensure_req_method

    member = ensure_req_method("feature.brand_new")
    assert member is not None
    assert member.value == "feature.brand_new"
    assert ensure_req_method("feature.brand_new") is member


def test_ensure_req_method_rejects_invalid_value():
    from agent_gateway.common.protocol_compat import ensure_req_method

    assert ensure_req_method("") is None
    assert ensure_req_method("!!!") is None


def test_personal_edition_does_not_register_team_control(monkeypatch):
    """个人版不能通过动态登记绕过团队控制面的 edition 门禁。"""
    from agent_gateway.enterprise import edition

    monkeypatch.setattr(edition, "is_enterprise", lambda: False)
    assert WebChannel._parse_req_method("team.create") is None


def test_known_method_uses_registered_member():
    assert WebChannel._parse_req_method(ReqMethod.CHAT_SEND.value) is ReqMethod.CHAT_SEND


def test_enterprise_edition_registers_team_control(monkeypatch):
    from agent_gateway.enterprise import edition

    monkeypatch.setattr(edition, "is_enterprise", lambda: True)
    member = WebChannel._parse_req_method("team.create")
    assert member is not None
    assert member.value == "team.create"


class _ClientSocket:
    """A browser tab double: records frames the Gateway writes back."""

    closed = False

    def __init__(self, port: int) -> None:
        self.remote_address = ("127.0.0.1", port)
        self.sent: list[dict] = []

    async def send(self, value: str) -> None:
        self.sent.append(json.loads(value))


@pytest.mark.asyncio
@pytest.mark.usefixtures("native_web_transport")
async def test_web_channel_registers_unknown_method_before_forwarding():
    """协议包没有的业务方法：Web 入站先动态登记 ReqMethod，再交给转发回调。"""
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    received = []

    async def record(msg):
        received.append(msg)
        return True

    channel.on_message(record)
    tab = _ClientSocket(1001)
    channel._resolve_connection_user_id({"user_id": "alice"}, tab)
    frame = json.dumps(
        {
            "type": "req",
            "id": "req-new-method",
            "method": "models.multimodal.list",
            "params": {"session_id": "s-1"},
        }
    )

    await channel._handle_raw_message(tab, frame, {})

    assert len(received) == 1
    assert received[0].req_method is not None
    assert received[0].req_method.value == "models.multimodal.list"
    # 转发回调返回 True，网关不再回 METHOD_NOT_FOUND。
    assert tab.sent == []
