# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""测试 U2 门禁接口 gate.py"""

from __future__ import annotations

import logging

import pytest

from agent_gateway.extensions.auth.credential_authenticator import AuthResult
from agent_gateway.extensions.auth.gate import (
    GateDecision,
    GateEntry,
    GateOutcome,
    GateRequest,
    UnifiedGate,
)
from agent_gateway.extensions.auth.identity import AuthMethod, IdentityContract, IdentitySource

_GATE_LOGGER = "agent_gateway.extensions.auth.gate"


class _FakeAuthenticator:
    """记录调用的场景认证器替身；error 不为空时抛出，否则返回 decision。"""

    scenario = "test"

    def __init__(self, decision=None, error: Exception | None = None) -> None:
        self.decision = decision
        self.error = error
        self.calls: list[tuple[str, GateRequest]] = []

    async def authenticate_handshake(self, request: GateRequest) -> GateDecision:
        return self._record("handshake", request)

    async def authenticate_frame(self, request: GateRequest) -> GateDecision:
        return self._record("frame", request)

    async def authenticate_http(self, request: GateRequest) -> GateDecision:
        return self._record("http", request)

    def _record(self, name: str, request: GateRequest):
        self.calls.append((name, request))
        if self.error is not None:
            raise self.error
        return self.decision


class TestGateEntry:

    def test_values(self):
        """三个入口的取值"""
        assert GateEntry.WS_HANDSHAKE.value == "ws_handshake"
        assert GateEntry.WS_FRAME.value == "ws_frame"
        assert GateEntry.HTTP_REQUEST.value == "http_request"

    def test_outcomes(self):
        """门禁只有放行和拒绝两种结论"""
        assert [member.value for member in GateOutcome] == ["allow", "deny"]


class TestGateRequest:

    def test_default_values(self):
        """除入口外都是可选事实"""
        request = GateRequest(entry=GateEntry.WS_FRAME)
        assert request.channel == ""
        assert request.path == ""
        assert request.query == {}
        assert request.headers is None
        assert request.remote is None
        assert request.connection_user_id is None

    def test_repr_hides_path_query_and_headers(self):
        """path 带 query，query 与 headers 可能携带凭据，repr 只记有没有"""
        request = GateRequest(
            entry=GateEntry.WS_HANDSHAKE,
            channel="web",
            path="/ws?token=secret-token",
            query={"user_id": "alice", "token": "secret-token"},
            headers={"Authorization": "Bearer abc"},
            remote="client.example:1000",
        )
        text = repr(request)
        for hidden in ("secret-token", "alice", "Bearer", "abc", "/ws"):
            assert hidden not in text
        assert "channel='web'" in text
        assert "remote='client.example:1000'" in text
        assert "has_query=True" in text
        assert "has_headers=True" in text

    def test_repr_without_optional_facts(self):
        """没有 query 和 headers 时 repr 标为 False"""
        text = repr(GateRequest(entry=GateEntry.HTTP_REQUEST))
        assert "has_query=False" in text
        assert "has_headers=False" in text


class TestGateDecision:

    def test_allow_factory(self):
        """allow() 带身份与不带身份两种构造"""
        identity = IdentityContract(user_id="u1", identity_source=IdentitySource.VERIFIED)
        with_identity = GateDecision.allow(identity)
        without_identity = GateDecision.allow()
        assert with_identity.outcome is GateOutcome.ALLOW
        assert with_identity.identity is identity
        assert with_identity.allowed is True
        assert without_identity.identity is None
        assert without_identity.allowed is True

    def test_deny_factory(self):
        """deny() 携带错误消息与错误码，allowed 为 False"""
        decision = GateDecision.deny("user_id 与 token 不匹配", "USER_MISMATCH")
        assert decision.outcome is GateOutcome.DENY
        assert decision.error == "user_id 与 token 不匹配"
        assert decision.code == "USER_MISMATCH"
        assert decision.allowed is False

    def test_allow_adds_identity_source(self):
        """放行结果在既有扩展之外只多一个 identity_source 键"""
        identity = IdentityContract(
            user_id="u1",
            auth_method=AuthMethod.TOKEN,
            identity_source=IdentitySource.VERIFIED,
            extensions={"username": "alice"},
        )
        result = GateDecision.allow(identity).to_auth_result()
        assert result.success is True
        assert result.user_id == "u1"
        assert result.extensions == {"username": "alice", "identity_source": "verified"}

    def test_allow_without_identity_source_adds_nothing(self):
        """契约没有来源时不写这个键"""
        identity = IdentityContract(user_id="u1", extensions={"username": "alice"})
        result = GateDecision.allow(identity).to_auth_result()
        assert result.extensions == {"username": "alice"}

    def test_allow_with_none_user_id_keeps_empty_string(self):
        """既有成功结果的 user_id 是空串，不是 None"""
        result = GateDecision.allow(IdentityContract()).to_auth_result()
        assert result.user_id == ""

    def test_allow_without_identity(self):
        """没有身份的放行等于一个空的成功结果"""
        result = GateDecision.allow().to_auth_result()
        assert result == AuthResult(success=True)
        assert result.extensions == {}

    def test_deny_matches_legacy_failure(self):
        """拒绝结果与既有失败结果逐字段相同"""
        legacy = AuthResult(
            success=False,
            error="user_id 与 token 不匹配",
            extensions={"error_code": "USER_MISMATCH"},
        )
        result = GateDecision.deny("user_id 与 token 不匹配", "USER_MISMATCH").to_auth_result()
        assert result == legacy

    def test_deny_without_code_has_no_error_code_key(self):
        """既有失败结果里有一类不带错误码，映射后连键都没有"""
        legacy = AuthResult(success=False, error="authenticated user identity is missing")
        result = GateDecision.deny("authenticated user identity is missing").to_auth_result()
        assert result == legacy
        assert "error_code" not in result.extensions

    def test_deny_with_extensions_passes_them_through(self):
        """调用方给了完整的 extensions 时原样透出，不按 code 另生成"""
        result = GateDecision.deny(
            "Token 无效或已过期", "INVALID_TOKEN", extensions={"error_code": "INVALID_TOKEN", "k": 1}
        ).to_auth_result()
        assert result == AuthResult(
            success=False,
            error="Token 无效或已过期",
            extensions={"error_code": "INVALID_TOKEN", "k": 1},
        )

    def test_deny_extensions_are_copied(self):
        """映射结果里的 extensions 是副本"""
        source = {"error_code": "INVALID_TOKEN"}
        decision = GateDecision.deny("bad", "INVALID_TOKEN", extensions=source)
        result = decision.to_auth_result()
        result.extensions["k"] = 1
        assert decision.extensions == {"error_code": "INVALID_TOKEN"}

    def test_to_auth_result_copies_extensions(self):
        """调用方改返回值里的 extensions，不影响契约"""
        identity = IdentityContract(
            user_id="u1", identity_source=IdentitySource.VERIFIED, extensions={"a": "1"}
        )
        result = GateDecision.allow(identity).to_auth_result()
        result.extensions["a"] = "2"
        assert identity.extensions == {"a": "1"}


class TestUnifiedGate:

    @pytest.mark.parametrize(
        "entry, method",
        [
            (GateEntry.WS_HANDSHAKE, "handshake"),
            (GateEntry.WS_FRAME, "frame"),
            (GateEntry.HTTP_REQUEST, "http"),
        ],
    )
    @pytest.mark.asyncio
    async def test_dispatches_by_entry(self, entry, method):
        """每个入口只调认证器对应的方法，请求原样传入，结论原样返回"""
        decision = GateDecision.allow()
        fake = _FakeAuthenticator(decision=decision)
        request = GateRequest(entry=entry, channel="web")
        assert await UnifiedGate(fake).decide(request) is decision
        assert fake.calls == [(method, request)]

    @pytest.mark.asyncio
    async def test_accepts_entry_given_as_plain_string(self):
        """入口用字符串传入时按取值解析"""
        fake = _FakeAuthenticator(decision=GateDecision.allow())
        await UnifiedGate(fake).decide(GateRequest(entry="ws_frame"))
        assert [name for name, _ in fake.calls] == ["frame"]

    def test_scenario_comes_from_authenticator(self):
        """场景名取自认证器"""
        assert UnifiedGate(_FakeAuthenticator()).scenario == "test"

    def test_rejects_authenticator_missing_a_method(self):
        """认证器缺任一入口方法时在构造时就报错"""
        class _Partial:
            scenario = "partial"

            async def authenticate_handshake(self, request):
                return GateDecision.allow()

        with pytest.raises(TypeError, match="authenticate_frame"):
            UnifiedGate(_Partial())

    @pytest.mark.asyncio
    async def test_authenticator_exception_propagates(self, caplog):
        """认证器抛出的异常原样向上抛，不记决策日志"""
        fake = _FakeAuthenticator(error=RuntimeError("iam down"))
        with caplog.at_level(logging.INFO, logger=_GATE_LOGGER):
            with pytest.raises(RuntimeError, match="iam down"):
                await UnifiedGate(fake).decide(GateRequest(entry=GateEntry.HTTP_REQUEST))
        assert "[AuthGate] decision" not in caplog.text

    @pytest.mark.asyncio
    async def test_rejects_non_decision_return(self, caplog):
        """认证器返回的不是 GateDecision 时报 TypeError"""
        fake = _FakeAuthenticator(decision="allow")
        with pytest.raises(TypeError, match="expected GateDecision"):
            await UnifiedGate(fake).decide(GateRequest(entry=GateEntry.HTTP_REQUEST))

    @pytest.mark.asyncio
    async def test_logs_allow_at_info(self, caplog):
        """放行记一行 INFO，带来源"""
        identity = IdentityContract(user_id="u1", identity_source=IdentitySource.VERIFIED)
        fake = _FakeAuthenticator(decision=GateDecision.allow(identity))
        with caplog.at_level(logging.INFO, logger=_GATE_LOGGER):
            await UnifiedGate(fake).decide(
                GateRequest(entry=GateEntry.HTTP_REQUEST, channel="file-api")
            )
        record = next(r for r in caplog.records if "[AuthGate] decision" in r.getMessage())
        assert record.levelno == logging.INFO
        assert record.getMessage() == (
            "[AuthGate] decision entry=http_request scenario=test channel=file-api "
            "outcome=allow identity_source=verified"
        )

    @pytest.mark.asyncio
    async def test_logs_deny_at_warning(self, caplog):
        """拒绝记一行 WARNING，带错误码，不带身份"""
        fake = _FakeAuthenticator(decision=GateDecision.deny("mismatch", "USER_MISMATCH"))
        with caplog.at_level(logging.INFO, logger=_GATE_LOGGER):
            await UnifiedGate(fake).decide(
                GateRequest(entry=GateEntry.WS_HANDSHAKE, channel="web")
            )
        record = next(r for r in caplog.records if "[AuthGate] decision" in r.getMessage())
        assert record.levelno == logging.WARNING
        assert record.getMessage() == (
            "[AuthGate] decision entry=ws_handshake scenario=test channel=web "
            "outcome=deny code=USER_MISMATCH"
        )
