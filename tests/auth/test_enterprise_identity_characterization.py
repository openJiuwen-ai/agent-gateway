# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业场景的特征测试：HTTP 分发与 WS 连接建立时的身份取值。

先在改动前跑通，证明期望值就是既有行为；M2 把取值规则收进 ``TrustedHeaderAuthenticator``
之后，同一组测试必须继续通过。
"""

from __future__ import annotations

import asyncio
import urllib.parse
from typing import Any

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web import web_http_dispatch as dispatch_mod
from agent_gateway.channel_manager.web.web_connect import (
    _WEB_CONNECTION_USER_ID_ATTR,
    WebChannel,
    WebChannelConfig,
)

TRUST_ENV = "GATEWAY_WEB_HTTP_TRUST_CLIENT_HEADERS"
EDITION_ENV = "JIUWENSWARM_EDITION"
LOOPBACK = ("127.0.0.1", "::1", "localhost")

HTTP_HEADERS = {
    "full": {
        "X-User-Id": "alice",
        "X-Group-Id": "g1",
        "X-Bot-Id": "b1",
        "X-Gateway-Id": "gw1",
        "X-Agent-Name": "An",
        "X-Agent-Identity-Id": "aid",
        "X-Runtime-Template-Id": "rt",
        "X-Agent-Template-Id": "at",
    },
    "tenant_only": {"X-User-Id": "alice", "X-Bot-Id": "b1"},
    "none": {},
}

AGENT_IDENTITY_FULL = {
    "agent_name": "An",
    "agent_id": "aid",
    "runtime_template_id": "rt",
    "agent_template_id": "at",
}

_TENANT_HEADERS = (
    ("user_id", "X-User-Id"),
    ("group_id", "X-Group-Id"),
    ("bot_id", "X-Bot-Id"),
    ("gateway_id", "X-Gateway-Id"),
)


def _set_edition(monkeypatch, edition, trust_env) -> None:
    if edition == "enterprise":
        monkeypatch.setenv(EDITION_ENV, "enterprise")
    else:
        monkeypatch.delenv(EDITION_ENV, raising=False)
    if trust_env is None:
        monkeypatch.delenv(TRUST_ENV, raising=False)
    else:
        monkeypatch.setenv(TRUST_ENV, trust_env)


def _expected_trust(trust_env, edition, client_host) -> bool:
    """显式开、关优先；否则企业版信任，个人版只信回环地址。"""
    if trust_env == "1":
        return True
    if trust_env == "0":
        return False
    if edition == "enterprise":
        return True
    return str(client_host or "").strip().lower() in LOOPBACK


def _routing_projection(routing: dict[str, str]) -> tuple[str | None, dict[str, str]]:
    """``apply_routing_metadata`` 的投影：user_id 到顶层，其余三个到 metadata.routing。"""
    nested = {k: routing[k] for k in ("group_id", "bot_id", "gateway_id") if routing.get(k)}
    return routing.get("user_id"), nested


class _FakeRequestHeaders:
    def __init__(self, mapping: dict[str, str]) -> None:
        self._mapping = mapping

    def get(self, key: str, default=None):
        if key in self._mapping:
            return self._mapping[key]
        return self._mapping.get(key.lower(), default)


class _EmptyWs:
    """握手已完成、一条消息都不发就断开的 ws。"""

    def __init__(self, path: str, remote, headers=None, verified=...) -> None:
        self.path = path
        self.remote_address = remote
        self.request_headers = _FakeRequestHeaders(headers or {})
        if verified is not ...:
            self.verified_user_id = verified
        self.closed = None

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration

    async def close(self, code=1000, reason=""):
        self.closed = (code, reason)


def _capture_dispatch(monkeypatch) -> dict[str, Any]:
    captured: dict[str, Any] = {}
    real_message = dispatch_mod.Message

    def _capture_message(**kwargs):
        captured.update(kwargs)
        return real_message(**kwargs)

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(dispatch_mod, "Message", _capture_message)
    monkeypatch.setattr(dispatch_mod, "invoke_web_request", _noop)
    return captured


# ------------------------------------------------------------------ HTTP ----


@pytest.mark.parametrize(
    "trust_env", ["1", "0", None], ids=["trust_on", "trust_off", "trust_default"]
)
@pytest.mark.parametrize("edition", ["enterprise", "personal"])
@pytest.mark.parametrize("client_host", ["client.example", "127.0.0.1"], ids=["remote", "loopback"])
@pytest.mark.parametrize("headers_name", sorted(HTTP_HEADERS))
def test_http_dispatch_identity_follows_the_trust_switch(
    monkeypatch, trust_env, edition, client_host, headers_name
):
    """开关 × 版本 × 来源地址 × 请求头：user_id、路由身份、query 投影与展示身份的取值"""
    headers = HTTP_HEADERS[headers_name]
    _set_edition(monkeypatch, edition, trust_env)
    trusted = _expected_trust(trust_env, edition, client_host)
    captured = _capture_dispatch(monkeypatch)
    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    seen: dict[str, Any] = {}

    async def _run():
        outbound, _rid, _sid = await dispatch_mod.dispatch_http_request(
            channel,
            method="chat.send",
            params={"content": "hi"},
            headers={"X-Request-Id": "req-1", **headers},
            client_host=client_host,
        )
        try:
            seen["connection_user"] = getattr(outbound, _WEB_CONNECTION_USER_ID_ATTR)
            seen["routing"] = dict(getattr(outbound, "_web_routing"))
        finally:
            await channel.unregister_request_outbound(outbound)

    asyncio.run(_run())

    # 被信任但没带 X-User-Id 时，既有结果是空串而不是 None；不被信任时是 None。
    user_id = headers.get("X-User-Id", "") if trusted else None
    from agent_gateway.common.request_identity import normalize_routing_identity

    expected_routing = (
        normalize_routing_identity({k: headers.get(h, "") for k, h in _TENANT_HEADERS})
        if trusted
        else {}
    )
    assert seen["connection_user"] == user_id
    assert seen["routing"] == expected_routing
    assert captured["user_id"] == user_id
    metadata = captured["metadata"]
    top_user, nested = _routing_projection(expected_routing)
    assert metadata.get("user_id") == top_user
    assert metadata.get("routing", {}) == nested
    expected_query = (
        {k: [headers[h]] for k, h in _TENANT_HEADERS if headers.get(h)} if trusted else {}
    )
    assert metadata.get("query", {}) == expected_query
    if trusted and edition == "enterprise" and headers_name == "full":
        assert metadata["agent_identity"] == AGENT_IDENTITY_FULL
    else:
        assert "agent_identity" not in metadata


@pytest.mark.parametrize(
    "trust_env", ["1", "0", None], ids=["trust_on", "trust_off", "trust_default"]
)
@pytest.mark.parametrize("edition", ["enterprise", "personal"])
def test_http_dispatch_verified_identity_from_the_extension_overrides(
    monkeypatch, trust_env, edition
):
    """V2 回传已验证身份时覆盖 X-User-Id 与路由身份里的 user_id；开关关着时不补 group/bot"""
    client_host = "client.example"
    headers = HTTP_HEADERS["tenant_only"]
    _set_edition(monkeypatch, edition, trust_env)
    trusted = _expected_trust(trust_env, edition, client_host)
    captured = _capture_dispatch(monkeypatch)

    async def _intercept(**kwargs):
        return False, kwargs["params"], "carol"

    monkeypatch.setattr(dispatch_mod, "_intercept_http_dispatch", _intercept)
    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    seen: dict[str, Any] = {}

    async def _run():
        outbound, _rid, _sid = await dispatch_mod.dispatch_http_request(
            channel,
            method="chat.send",
            params={"content": "hi"},
            headers={"X-Request-Id": "req-1", **headers},
            client_host=client_host,
        )
        try:
            seen["routing"] = dict(getattr(outbound, "_web_routing"))
            seen["connection_user"] = getattr(outbound, _WEB_CONNECTION_USER_ID_ATTR)
        finally:
            await channel.unregister_request_outbound(outbound)

    asyncio.run(_run())

    assert seen["connection_user"] == "carol"
    from agent_gateway.common.request_identity import normalize_routing_identity

    expected_routing = (
        normalize_routing_identity({"user_id": "carol", "bot_id": "b1"}) if trusted
        else {"user_id": "carol"}
    )
    assert seen["routing"] == expected_routing
    assert captured["user_id"] == "carol"
    assert captured["metadata"].get("user_id") == "carol"
    assert captured["metadata"].get("routing", {}) == ({"bot_id": "b1"} if trusted else {})
    assert captured["metadata"].get("query", {}) == (
        {"user_id": ["carol"], "bot_id": ["b1"]} if trusted else {}
    )


# -------------------------------------------------------------------- WS ----


@pytest.mark.parametrize(
    "verified, query, header, expected",
    [
        (..., {}, {}, None),
        (..., {"user_id": "bob"}, {}, "bob"),
        (..., {}, {"X-User-Id": "carol"}, "carol"),
        (..., {"user_id": "bob"}, {"X-User-Id": "carol"}, "bob"),
        (..., {"user_id": "   "}, {"X-User-Id": " carol "}, "carol"),
        ("", {"user_id": "bob"}, {"X-User-Id": "carol"}, None),
        ("alice", {"user_id": "bob"}, {"X-User-Id": "carol"}, "alice"),
        ("alice", {}, {}, "alice"),
    ],
    ids=["nothing", "query", "header", "query_over_header", "blank_query",
         "verified_empty", "verified_wins", "verified_alone"],
)
def test_ws_connection_user_id_follows_the_existing_order(verified, query, header, expected):
    """握手绑定值优先（空串也算绑定）；否则 query user_id 优先于 X-User-Id 头"""
    ws = _EmptyWs("/ws", ("127.0.0.1", 9), header, verified)
    assert WebChannel._resolve_connection_user_id(query, ws) == expected
    assert WebChannel.connection_user_id(ws) == expected


@pytest.mark.parametrize(
    "trust_env", ["1", "0", None], ids=["trust_on", "trust_off", "trust_default"]
)
@pytest.mark.parametrize("edition", ["enterprise", "personal"])
@pytest.mark.parametrize("remote_host", ["client.example", "127.0.0.1"], ids=["remote", "loopback"])
@pytest.mark.parametrize(
    "verified", [..., "", "alice"], ids=["unverified", "verified_empty", "verified"]
)
@pytest.mark.parametrize(
    "query, expected_user",
    [
        ("", None),
        ("user_id=bob", "bob"),
        ("user_id=bob&group_id=g1&bot_id=b1&gateway_id=gw1", "bob"),
        ("group_id=g1&agent_name=An&agent_identity_id=aid", None),
    ],
    ids=["bare", "user", "user_and_scope", "scope_and_display"],
)
@pytest.mark.asyncio
async def test_ws_connect_identity_and_routing(
    monkeypatch, trust_env, edition, remote_host, verified, query, expected_user
):
    """连接建立时：连接身份、路由身份与展示身份；展示身份仅企业版且来源被信任时采信"""
    _set_edition(monkeypatch, edition, trust_env)
    trusted = _expected_trust(trust_env, edition, remote_host)
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(channel, "register_ws", _noop)
    monkeypatch.setattr(channel, "unregister_ws", _noop)
    monkeypatch.setattr(channel, "report_connect", lambda ws: None)
    monkeypatch.setattr(channel, "report_disconnect", lambda ws: None)
    monkeypatch.setattr(channel, "reconcile_expert_processing", _noop)

    user = expected_user if verified is ... else (verified or None)
    ws = _EmptyWs(f"/ws?{query}" if query else "/ws", (remote_host, 9), {}, verified)
    await channel._connection_handler(ws)

    from agent_gateway.common.request_identity import (
        normalize_agent_identity_query,
        normalize_routing_identity,
    )

    flat_query = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
    assert getattr(ws, _WEB_CONNECTION_USER_ID_ATTR) == user
    assert ws._web_routing == normalize_routing_identity(
        {"user_id": user} if user else None, flat_query
    )
    # 展示身份另要求企业版：个人版即使显式开启信任开关也不采信。
    if edition == "enterprise" and trusted:
        assert ws._web_agent_identity == normalize_agent_identity_query(flat_query)
    else:
        assert not hasattr(ws, "_web_agent_identity")
