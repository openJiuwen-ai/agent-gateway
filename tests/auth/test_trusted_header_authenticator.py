# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""测试 U3 ``TrustedHeaderAuthenticator``：契约、身份来源与注入的版本判定。

与既有取值逐项等价由 ``test_enterprise_identity_characterization.py`` 覆盖；这里只看契约层面的性质。
"""

from __future__ import annotations

import logging

import pytest

from agent_gateway.channel_manager.web import web_http_dispatch as dispatch_mod
from agent_gateway.channel_manager.web import trusted_header_authenticator as trusted
from agent_gateway.extensions.auth.gate import GateEntry, GateOutcome, GateRequest, UnifiedGate
from agent_gateway.extensions.auth.identity import AuthMethod, IdentitySource

TRUST_ENV = "GATEWAY_WEB_HTTP_TRUST_CLIENT_HEADERS"


def _trust(monkeypatch, value) -> None:
    if value is None:
        monkeypatch.delenv(TRUST_ENV, raising=False)
    else:
        monkeypatch.setenv(TRUST_ENV, value)


def _authenticator(enterprise: bool) -> trusted.TrustedHeaderAuthenticator:
    return trusted.TrustedHeaderAuthenticator(is_enterprise=lambda: enterprise)


_FULL_HEADERS = {
    "X-User-Id": "alice",
    "X-Group-Id": "g1",
    "X-Bot-Id": "b1",
    "X-Runtime-Template-Id": "rt",
    "X-Agent-Template-Id": "at",
}


class TestScenario:

    def test_scenario_name(self):
        assert _authenticator(True).scenario == "enterprise"


class TestHttp:

    @pytest.mark.parametrize("trust", ["1", "0"])
    @pytest.mark.asyncio
    async def test_identity_follows_the_switch(self, monkeypatch, trust):
        """被信任时取 X-User-Id 与路由身份；不被信任时都没有，也不标来源"""
        _trust(monkeypatch, trust)
        decision = await _authenticator(False).authenticate_http(
            GateRequest(entry=GateEntry.HTTP_REQUEST, headers=_FULL_HEADERS, remote="client.example")
        )
        identity = decision.identity
        assert decision.outcome is GateOutcome.ALLOW
        if trust == "1":
            assert identity.user_id == "alice"
            assert identity.scope == {"user_id": "alice", "group_id": "g1", "bot_id": "b1"}
            assert identity.auth_method == AuthMethod.TRUSTED_HEADER
            assert identity.identity_source is IdentitySource.UPSTREAM_DECLARED
            assert identity.extensions["trusted"] is True
        else:
            assert identity.user_id is None
            assert identity.scope == {}
            assert identity.auth_method == ""
            assert identity.identity_source is None
            assert identity.extensions["trusted"] is False

    @pytest.mark.asyncio
    async def test_trusted_without_header_keeps_an_empty_user(self, monkeypatch):
        """被信任但没带 X-User-Id：既有结果是空串，不是 None"""
        _trust(monkeypatch, "1")
        identity = (await _authenticator(False).authenticate_http(GateRequest(
            entry=GateEntry.HTTP_REQUEST, headers={"X-Bot-Id": "b1"}, remote="client.example"
        ))).identity
        assert identity.user_id == ""
        assert identity.identity_source is None
        assert identity.scope == {"bot_id": "b1"}

    @pytest.mark.parametrize("enterprise", [True, False])
    @pytest.mark.asyncio
    async def test_template_reference_needs_the_injected_edition(self, monkeypatch, enterprise):
        """模板引用只看注入的 is_enterprise，不看环境变量"""
        _trust(monkeypatch, "1")
        monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
        identity = (await _authenticator(enterprise).authenticate_http(GateRequest(
            entry=GateEntry.HTTP_REQUEST, headers=_FULL_HEADERS, remote="client.example"
        ))).identity
        expected = {"runtime_template_id": "rt", "agent_template_id": "at"} if enterprise else {}
        assert identity.extensions["agent_identity"] == expected

    @pytest.mark.asyncio
    async def test_never_marks_a_declared_header_as_verified(self, monkeypatch):
        """这个认证器不做验证，来源不会是 verified"""
        _trust(monkeypatch, "1")
        decision = await _authenticator(True).authenticate_http(GateRequest(
            entry=GateEntry.HTTP_REQUEST, headers=_FULL_HEADERS, remote="client.example"
        ))
        assert decision.identity.identity_source is IdentitySource.UPSTREAM_DECLARED

    def test_routing_identity_helper_matches_the_dispatch_helper(self, monkeypatch):
        """web_http_dispatch.resolve_http_routing_identity 委托到同一份规则"""
        _trust(monkeypatch, "1")
        from starlette.datastructures import Headers

        headers = Headers(raw=[(b"x-user-id", b"alice"), (b"x-bot-id", b"b1")])
        expected = {"user_id": "alice", "bot_id": "b1"}
        assert dispatch_mod.resolve_http_routing_identity(headers, "client.example") == expected
        assert trusted.routing_identity_from_headers(headers, "client.example") == expected
        _trust(monkeypatch, "0")
        assert dispatch_mod.resolve_http_routing_identity(headers, "client.example") == {}

    @pytest.mark.asyncio
    async def test_gate_logs_allow_at_debug_for_this_entry(self, monkeypatch, caplog):
        """每个业务请求都经过的入口把放行决策记在 DEBUG"""
        _trust(monkeypatch, "1")
        with caplog.at_level(logging.DEBUG, logger="agent_gateway.extensions.auth.gate"):
            await UnifiedGate(_authenticator(False), allow_level=logging.DEBUG).decide(
                GateRequest(entry=GateEntry.HTTP_REQUEST, headers=_FULL_HEADERS, remote="client.example")
            )
        record = next(r for r in caplog.records if "[AuthGate] decision" in r.getMessage())
        assert record.levelno == logging.DEBUG
        assert "scenario=enterprise" in record.getMessage()
        assert "identity_source=upstream-declared" in record.getMessage()


class TestHandshake:

    @pytest.mark.parametrize(
        "verified, query, header, expected, source",
        [
            (
                "alice", {"user_id": "bob"}, {"X-User-Id": "carol"}, "alice",
                IdentitySource.VERIFIED,
            ),
            ("", {"user_id": "bob"}, {}, None, IdentitySource.VERIFIED),
            (
                None, {"user_id": "bob"}, {"X-User-Id": "carol"}, "bob",
                IdentitySource.UPSTREAM_DECLARED,
            ),
            (None, {}, {"X-User-Id": "carol"}, "carol", IdentitySource.UPSTREAM_DECLARED),
            (None, {}, {}, None, None),
        ],
        ids=["verified_wins", "verified_empty", "query_over_header", "header", "nothing"],
    )
    @pytest.mark.asyncio
    async def test_connection_user_and_source(
        self, monkeypatch, verified, query, header, expected, source
    ):
        """握手绑定值优先且记为 verified；否则是上游声明；都没有就没有身份"""
        _trust(monkeypatch, "0")
        identity = (await _authenticator(False).authenticate_handshake(GateRequest(
            entry=GateEntry.WS_HANDSHAKE,
            query=query,
            headers=header,
            remote=("127.0.0.1", 9),
            connection_user_id=verified,
        ))).identity
        assert identity.user_id == expected
        assert identity.identity_source is source
        if source is IdentitySource.VERIFIED:
            assert identity.auth_method == AuthMethod.TOKEN
        elif expected:
            assert identity.auth_method == AuthMethod.TRUSTED_HEADER
        else:
            assert identity.auth_method == ""

    @pytest.mark.asyncio
    async def test_routing_identity_comes_from_the_query_regardless_of_trust(self, monkeypatch):
        """路由身份取 query 的 group/bot/gateway，不看信任开关"""
        _trust(monkeypatch, "0")
        identity = (await _authenticator(False).authenticate_handshake(GateRequest(
            entry=GateEntry.WS_HANDSHAKE,
            query={"user_id": "alice", "group_id": "g1", "bot_id": "b1"},
            remote=("client.example", 9),
        ))).identity
        assert identity.scope == {"user_id": "alice", "group_id": "g1", "bot_id": "b1"}
        assert identity.extensions["display_trusted"] is False
        assert identity.extensions["agent_identity"] == {}

    @pytest.mark.parametrize("trust, enterprise, expected", [
        ("1", True, True), ("0", True, False), ("1", False, False),
    ], ids=["enterprise_trusted", "enterprise_untrusted", "personal_trusted"])
    @pytest.mark.asyncio
    async def test_template_reference_needs_enterprise_and_trust(
        self, monkeypatch, trust, enterprise, expected
    ):
        _trust(monkeypatch, trust)
        identity = (await _authenticator(enterprise).authenticate_handshake(GateRequest(
            entry=GateEntry.WS_HANDSHAKE,
            query={"runtime_template_id": "rt", "agent_template_id": "at"},
            remote=("client.example", 9),
        ))).identity
        assert identity.extensions["display_trusted"] is expected
        assert identity.extensions["agent_identity"] == (
            {"runtime_template_id": "rt", "agent_template_id": "at"} if expected else {}
        )

    @pytest.mark.asyncio
    async def test_frame_reuses_the_connection_identity(self):
        decision = await _authenticator(False).authenticate_frame(
            GateRequest(entry=GateEntry.WS_FRAME, connection_user_id="alice")
        )
        assert decision.identity.user_id == "alice"
        assert decision.identity.identity_source is None


class TestHelpers:

    def test_query_user_id_strips_and_drops_blank(self):
        assert trusted.query_user_id({"user_id": "  bob "}) == "bob"
        assert trusted.query_user_id({"user_id": "   "}) is None
        assert trusted.query_user_id({}) is None

    def test_header_user_id_reads_either_container_form(self):
        class _RequestHeaders:
            def __init__(self, mapping):
                self._mapping = mapping

            def get(self, key, default=None):
                return self._mapping.get(key, self._mapping.get(key.lower(), default))

        class _Ws:
            request_headers = _RequestHeaders({"x-user-id": "bob"})

        class _LegacyWs:
            class request:
                headers = _RequestHeaders({"X-User-Id": "  carol "})

        assert trusted.header_user_id(trusted.ws_header_source(_Ws())) == "bob"
        assert trusted.header_user_id(trusted.ws_header_source(_LegacyWs())) == "carol"

    def test_connection_user_id(self):
        assert trusted.connection_user_id("alice", {"user_id": "bob"}, object()) == "alice"
        assert trusted.connection_user_id("", {"user_id": "bob"}, object()) is None
        assert trusted.connection_user_id(None, {"user_id": "bob"}, object()) == "bob"
