# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""身份投影出口与已声明入口差异的回归护栏。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayBridge
from agent_gateway.common.request_identity import (
    build_message_metadata,
    parse_cookie_value,
    read_cookie_value,
    read_gateway_user_id,
    read_header_value,
    resolve_auth_session,
)
from tests.unit_tests.gateway.test_app_gateway_acp import FakeWebSocket, build_server


@pytest.mark.parametrize(
    ("ws", "expected"),
    [
        (SimpleNamespace(_gateway_user_id=" owner "), "owner"),
        (SimpleNamespace(_gateway_user_id=" \t "), None),
        (SimpleNamespace(_gateway_user_id=""), None),
        (SimpleNamespace(_gateway_user_id=None), None),
        (SimpleNamespace(), None),
        (SimpleNamespace(_gateway_user_id=0), "0"),
    ],
)
def test_read_gateway_user_id(ws: SimpleNamespace, expected: str | None) -> None:
    assert read_gateway_user_id(ws) == expected


def test_no_identity_keeps_original_shape() -> None:
    """ACP 依赖：无身份输入不得补空 user_id / routing / agent_identity。"""
    metadata = build_message_metadata(extra={"acp": {"method": "session/cancel"}})

    assert metadata == {"acp": {"method": "session/cancel"}}


def test_full_identity_projection_writes_only_declared_keys() -> None:
    metadata = build_message_metadata(
        user_id="alice",
        routing={"group_id": "g", "bot_id": "b", "gateway_id": "gw"},
        agent_identity={"runtime_template_id": "svc", "agent_template_id": "a"},
        auth_session="login-1",
        extra={"method": "chat.send", "ws_id": "ws-1"},
    )

    assert metadata == {
        "method": "chat.send",
        "ws_id": "ws-1",
        "user_id": "alice",
        "routing": {"group_id": "g", "bot_id": "b", "gateway_id": "gw"},
        "agent_identity": {"runtime_template_id": "svc", "agent_template_id": "a"},
        "auth_session": "login-1",
    }


def test_include_user_id_preserves_ws_null_baseline() -> None:
    """Web WS 历史基线固定带 user_id=None；其它入口不补该键。"""
    assert build_message_metadata(include_user_id=True) == {"user_id": None}
    assert build_message_metadata() == {}


def test_routing_user_id_wins_over_explicit_user_id() -> None:
    """与既有 apply_routing_metadata 语义一致：路由里的主体优先。"""
    metadata = build_message_metadata(
        user_id="declared",
        routing={"user_id": "trusted"},
    )

    assert metadata["user_id"] == "trusted"


def test_explicit_user_id_fills_missing_routing_identity() -> None:
    metadata = build_message_metadata(
        user_id="alice",
        routing={"group_id": "g"},
    )

    assert metadata["user_id"] == "alice"
    assert metadata["routing"] == {"group_id": "g"}


def test_routing_fields_do_not_leak_to_top_level() -> None:
    metadata = build_message_metadata(
        routing={"user_id": "alice", "group_id": "g", "bot_id": "b"},
    )

    assert "group_id" not in metadata
    assert "bot_id" not in metadata


def test_auth_session_none_does_not_add_key() -> None:
    metadata = build_message_metadata(extra={"method": "chat.send"})

    assert "auth_session" not in metadata


@pytest.mark.parametrize(
    ("headers", "query", "expected"),
    [
        ({"X-Auth-Session": "header-session"}, None, "header-session"),
        ({"cookie": "a=1; jiuwenswarm_auth=cookie-session"}, None, "cookie-session"),
        ({"cookie": 'jiuwenswarm_auth="quoted-session"'}, None, "quoted-session"),
        # 只剥离首尾成对引号：内部引号与重复引号保持原样。
        ({"cookie": 'jiuwenswarm_auth="a"b"'}, None, 'a"b'),
        ({"cookie": 'jiuwenswarm_auth=""abc""'}, None, '"abc"'),
        (None, {"auth_session": ["query-session"]}, "query-session"),
        ({}, {"auth_session": []}, ""),
    ],
)
def test_resolve_auth_session_source_priority(headers, query, expected) -> None:
    assert resolve_auth_session(headers, query) == expected


def test_shared_header_and_cookie_readers_normalize_case_and_paired_quotes() -> None:
    from agent_gateway.channel_manager.web import trusted_header_authenticator as trusted_mod
    from agent_gateway.channel_manager.web import web_connect, web_http_dispatch

    headers = {
        "X-Request-Id": "  req-42  ",
        "X-User-Id": "  alice  ",
        "Cookie": 'empty=""; cluster_id="cluster_a"; token="a"b"; repeated=""xy""',
    }
    assert read_header_value(headers, "x-request-id") == "req-42"
    assert read_header_value(None, "x-request-id") == ""
    assert trusted_mod.header_user_id(headers) == "alice"

    assert read_cookie_value(headers, "empty") == ""
    assert read_cookie_value(headers, "cluster_id") == "cluster_a"
    assert read_cookie_value(headers, "token") == 'a"b'
    assert read_cookie_value(headers, "repeated") == '"xy"'
    assert web_http_dispatch._cluster_id_cookie(headers) == "cluster_a"

    ws = SimpleNamespace(request_headers=headers)
    assert web_connect._ws_cluster_id(ws) == "cluster_a"
    assert parse_cookie_value("", "cluster_id") == ""


def test_ws_headers_reads_unique_target_when_other_header_repeats() -> None:
    """websockets.Headers.items() 在任意头重复时会报错，目标头需按名称读取。"""
    from websockets.datastructures import Headers as WsHeaders

    from agent_gateway.channel_manager.web import web_connect

    ws_headers = WsHeaders(
        [
            ("X-Forwarded-For", "10.0.0.1"),
            ("X-Forwarded-For", "10.0.0.2"),
            ("Authorization", "  Bearer ws-token  "),
            ("Cookie", "first=1"),
            ("Cookie", 'cluster_id="cluster_b"; jiuwenswarm_auth="ws-sess"'),
        ]
    )
    ws = SimpleNamespace(request_headers=ws_headers)

    assert read_header_value(ws_headers, "authorization") == "Bearer ws-token"
    assert web_connect._ws_authorization(ws) == "Bearer ws-token"
    assert web_connect._ws_cluster_id(ws) == "cluster_b"
    assert resolve_auth_session(ws_headers) == "ws-sess"


def test_header_container_error_keeps_debug_trace(caplog: pytest.LogCaptureFixture) -> None:
    """头容器读取失败要留下带堆栈的 debug 线索，而不是静默当作缺失。"""

    class _BrokenHeaders:
        def items(self):
            raise RuntimeError("boom")

    with caplog.at_level("DEBUG", logger="agent_gateway.common.request_identity"):
        assert resolve_auth_session(_BrokenHeaders()) == ""

    assert "读取请求头失败" in caplog.text
    assert "Traceback" in caplog.text


@pytest.mark.asyncio
async def test_acp_session_prompt_message_has_no_identity_fields() -> None:
    """ACP 当前契约：session/prompt 产出的 Message 不含任何身份键。"""
    seen = []

    async def _capture(msg):
        seen.append(msg)
        return True

    bridge = AcpGatewayBridge(_capture)
    ws = FakeWebSocket()

    await bridge.handle_jsonrpc_request(
        ws,
        {
            "jsonrpc": "2.0",
            "id": "rpc-1",
            "method": "session/prompt",
            "params": {"sessionId": "sess-1", "prompt": [{"type": "text", "text": "hi"}]},
        },
    )

    assert len(seen) == 1
    msg = seen[0]
    assert msg.user_id is None
    assert "user_id" not in msg.metadata
    assert "routing" not in msg.metadata
    assert "agent_identity" not in msg.metadata
    assert msg.metadata["acp"]["method"] == "session/prompt"


@pytest.mark.asyncio
@pytest.mark.usefixtures("native_web_transport")
async def test_ws_anonymous_request_keeps_null_user_id_key() -> None:
    """Web WS 历史基线：匿名连接的 metadata 固定带顶层 user_id=None（随 E2A 信封上线）。"""
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    seen = []

    async def _capture(msg):
        seen.append(msg)
        return True

    channel.on_message(_capture)
    await channel._handle_request_message(
        SimpleNamespace(), {"is_stream": False}, {}, "req-anon", "history.get", {},
    )

    assert len(seen) == 1
    assert seen[0].user_id is None
    assert seen[0].metadata["user_id"] is None


def test_tui_identity_extraction_ignores_web_trust_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """已知差异：TUI 头取值不受企业 Web 信任开关影响。"""
    from agent_gateway.channel_manager.web import client_trust

    monkeypatch.setattr(client_trust, "trust_client_identity_headers", lambda _remote: False)
    ws = SimpleNamespace(request=SimpleNamespace(headers={"X-User-Id": "alice"}), path="/tui")

    assert build_server().extract_ws_user_id_for_test(ws) == "alice"


def test_tui_identity_extraction_prefers_header_over_query() -> None:
    ws = SimpleNamespace(
        request=SimpleNamespace(headers={"X-User-Id": "header-user"}),
        path="/tui?user_id=query-user",
    )

    assert build_server().extract_ws_user_id_for_test(ws) == "header-user"


@pytest.mark.asyncio
async def test_acp_route_metadata_has_no_user_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """/acp 路由保持无身份 metadata：Message.user_id 不投影成 metadata.user_id。"""
    monkeypatch.delenv("AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS", raising=False)
    server = build_server()
    ws = FakeWebSocket(user_id="alice")
    seen = []

    async def on_message(msg):
        seen.append(msg)

    server.on_message(on_message)
    await server.handle_raw_message_public(
        ws,
        json.dumps(
            {
                "type": "req",
                "id": "req-acp",
                "method": "chat.send",
                "params": {"session_id": "sess-acp", "content": "hi"},
            }
        ),
        path="/acp",
    )

    assert len(seen) == 1
    assert seen[0].user_id == "alice"
    assert "user_id" not in seen[0].metadata


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("connection_user_id", "expected_user_id"),
    [("alice", "alice"), (None, None)],
)
async def test_tui_route_projects_connection_user_id(
    monkeypatch: pytest.MonkeyPatch,
    connection_user_id: str | None,
    expected_user_id: str | None,
) -> None:
    """/tui 路由把连接身份投影为 metadata.user_id；无身份时不补该键。"""
    monkeypatch.delenv("AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS", raising=False)
    server = build_server()
    ws = FakeWebSocket(user_id=connection_user_id)
    seen = []

    async def on_message(msg):
        seen.append(msg)

    server.on_message(on_message)
    await server.handle_raw_message_public(
        ws,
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

    assert len(seen) == 1
    assert seen[0].user_id == expected_user_id
    if expected_user_id is None:
        assert "user_id" not in seen[0].metadata
    else:
        assert seen[0].metadata["user_id"] == expected_user_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("client_host", "headers", "expected"),
    [
        ("127.0.0.1", {"X-User-Id": "alice", "X-Auth-Session": "login-1"}, "login-1"),
        ("127.0.0.1", {"X-User-Id": "alice", "cookie": "jiuwenswarm_auth=login-2"}, "login-2"),
        # 信任开关关闭：伪造的 X-User-Id 不生效，登录会话不得采信。
        ("10.0.0.1", {"X-User-Id": "alice", "X-Auth-Session": "login-1"}, ""),
        # 信任开关开启但没有主体身份：同样不得采信。
        ("127.0.0.1", {"X-Auth-Session": "login-1"}, ""),
    ],
)
@pytest.mark.usefixtures("native_web_transport")
async def test_http_auth_session_requires_gate_subject(
    monkeypatch: pytest.MonkeyPatch,
    client_host: str,
    headers: dict[str, str],
    expected: str,
) -> None:
    """HTTP 登录会话只在门禁给出主体身份时采信，避免匿名请求盗用他人模型凭据。"""
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web import web_http_dispatch as dispatch_mod
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    captured = {}
    real_message = dispatch_mod.Message

    def _capture_message(**kwargs):
        captured.update(kwargs)
        return real_message(**kwargs)

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setattr(dispatch_mod, "Message", _capture_message)
    monkeypatch.setattr(dispatch_mod, "invoke_web_request", _noop)

    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    outbound, _rid, _sid = await dispatch_mod.dispatch_http_request(
        channel,
        method="chat.send",
        params={"content": "hi"},
        headers={"X-Request-Id": "req-1", **headers},
        client_host=client_host,
    )
    await channel.unregister_request_outbound(outbound)

    assert captured["metadata"]["auth_session"] == expected
    assert outbound._jiuwen_auth_session == expected
