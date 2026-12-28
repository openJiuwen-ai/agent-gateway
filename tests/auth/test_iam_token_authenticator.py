# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""测试 U3 ``IamTokenAuthenticator``：契约、身份来源与日志事件。

与既有结果逐字段等价由 ``test_agentos_gate_characterization.py`` 按固定输入矩阵覆盖；
这里只看契约层面的性质。
"""

from __future__ import annotations

import logging

import pytest
from starlette.datastructures import Headers

import agent_gateway.extensions.agentos.agentos_router.iam_token_authenticator as iam_module
from agent_gateway.channel_manager.base import ChannelType
from agent_gateway.extensions.agentos.agentos_router.iam_token_authenticator import (
    IamTokenAuthenticator,
)
from agent_gateway.extensions.auth.common import header_values
from agent_gateway.extensions.auth.credential_authenticator import AuthResult
from agent_gateway.extensions.auth.gate import (
    GateEntry,
    GateOutcome,
    GateRequest,
    UnifiedGate,
)
from agent_gateway.extensions.auth.identity import AuthMethod, IdentitySource
from tests.unit_tests.extensions.test_agentos_router import (
    FakeAdxControlClient,
    _router_client,
)

_LOGGER = logging.getLogger("agent_gateway.extensions.agentos.agentos_router.router_client")
_IAM_USER_ID = "d8e63255-9dfd-4aa0-8b59-2b9096442154"


class _Iam:
    def __init__(self, *, username="alice", user_id=_IAM_USER_ID, fail=None) -> None:
        self.username = username
        self.user_id = user_id
        self.fail = fail
        self.calls = 0

    async def authenticate(self, context) -> AuthResult:
        self.calls += 1
        if isinstance(self.fail, BaseException):
            raise self.fail
        if self.fail is not None:
            error, code = self.fail
            return AuthResult(success=False, error=error, extensions={"error_code": code, "k": 1})
        return AuthResult(
            success=True,
            user_id=self.user_id,
            extensions={"username": self.username, "role": "user", "auth_method": "token"},
        )


def _request(**kwargs) -> GateRequest:
    kwargs.setdefault("entry", GateEntry.HTTP_REQUEST)
    kwargs.setdefault("channel", "web")
    kwargs.setdefault("path", "/ws?token=t")
    kwargs.setdefault("headers", {})
    return GateRequest(**kwargs)


def _authenticator(verifier) -> IamTokenAuthenticator:
    return IamTokenAuthenticator(verifier, logger=_LOGGER)


class TestScenario:

    def test_scenario_name_and_enabled(self):
        """场景名固定；是否启用取决于有没有认证器"""
        iam = _Iam()
        assert _authenticator(iam).scenario == "agentos"
        assert _authenticator(iam).enabled is True
        assert _authenticator(None).enabled is False

    @pytest.mark.asyncio
    async def test_router_wires_the_gate_with_the_same_verifier(self):
        """ManagedAgentClient 用同一个认证器构造门禁，auth_enabled 仍看认证器"""
        iam = _Iam()
        client = _router_client(FakeAdxControlClient(), auth_client=iam)
        try:
            assert client.auth_enabled is True
            assert client._gate.scenario == "agentos"
            assert client._auth_client is iam
        finally:
            await client.shutdown()


class TestHandshakeAndFrame:

    @pytest.mark.asyncio
    async def test_handshake_shares_the_http_decision(self):
        """V1 握手回调与 HTTP 共用一段判定"""
        iam = _Iam()
        authenticator = _authenticator(iam)
        request = _request(path="/ws?token=t&user_id=alice")
        by_http = await authenticator.authenticate_http(request)
        by_handshake = await authenticator.authenticate_handshake(request)
        assert by_http.outcome is GateOutcome.ALLOW
        assert by_handshake.to_auth_result() == by_http.to_auth_result()
        assert iam.calls == 2

    @pytest.mark.asyncio
    async def test_frame_reuses_the_connection_identity_without_calling_iam(self):
        """WS 帧沿用握手绑定的连接身份，不外呼 IAM"""
        iam = _Iam()
        decision = await _authenticator(iam).authenticate_frame(
            _request(entry=GateEntry.WS_FRAME, connection_user_id="alice")
        )
        assert decision.outcome is GateOutcome.ALLOW
        assert decision.identity.user_id == "alice"
        assert decision.identity.identity_source is None
        assert iam.calls == 0


class TestIdentityContract:

    @pytest.mark.asyncio
    async def test_verified_identity_on_iam_success(self):
        """IAM 通过：来源 verified，方式 token，Web 记录核对过的名字"""
        decision = await _authenticator(_Iam()).authenticate_http(
            _request(path="/ws?token=t&user_id=alice")
        )
        identity = decision.identity
        assert identity.user_id == _IAM_USER_ID
        assert identity.auth_method == AuthMethod.TOKEN
        assert identity.identity_source is IdentitySource.VERIFIED
        assert identity.extensions["connection_user_id"] == "alice"
        assert decision.to_auth_result().extensions["identity_source"] == "verified"

    @pytest.mark.asyncio
    async def test_fallback_declared_identity_when_auth_is_off(self):
        """鉴权关闭：来源 fallback-declared，方式 declared，Web 用 query 覆盖"""
        decision = await _authenticator(None).authenticate_http(
            _request(path="/ws?user_id=alice", headers={"X-User-Id": "bob"})
        )
        identity = decision.identity
        assert identity.user_id == "alice"
        assert identity.auth_method == AuthMethod.DECLARED
        assert identity.identity_source is IdentitySource.FALLBACK_DECLARED
        assert decision.to_auth_result().extensions == {"identity_source": "fallback-declared"}

    @pytest.mark.asyncio
    async def test_fallback_ignores_query_outside_web(self):
        """鉴权关闭时 file-api 只认头，不看 query"""
        decision = await _authenticator(None).authenticate_http(
            _request(channel="file-api", path="/file-api?user_id=alice", headers={"X-User-Id": "bob"})
        )
        assert decision.identity.user_id == "bob"

    @pytest.mark.asyncio
    async def test_tui_is_checked_but_gets_no_connection_identity(self):
        """TUI 做对账，但不写 connection_user_id"""
        decision = await _authenticator(_Iam()).authenticate_http(
            _request(channel="tui", path="/ws?token=t&user_id=alice")
        )
        assert decision.outcome is GateOutcome.ALLOW
        assert "connection_user_id" not in decision.identity.extensions

    @pytest.mark.asyncio
    async def test_verifier_failure_passes_its_extensions_through(self):
        """认证器的失败结果原样透出，包括它自带的额外键"""
        iam = _Iam(fail=("Token 无效或已过期", "INVALID_TOKEN"))
        decision = await _authenticator(iam).authenticate_http(_request())
        assert decision.outcome is GateOutcome.DENY
        assert decision.code == "INVALID_TOKEN"
        assert decision.to_auth_result() == AuthResult(
            success=False,
            error="Token 无效或已过期",
            extensions={"error_code": "INVALID_TOKEN", "k": 1},
        )

    @pytest.mark.asyncio
    async def test_web_refuses_an_empty_iam_identity(self):
        """Web 且 IAM 没给 user_id 时拒绝，且不带错误码键"""
        decision = await _authenticator(_Iam(user_id="")).authenticate_http(_request())
        assert decision.outcome is GateOutcome.DENY
        assert decision.to_auth_result() == AuthResult(
            success=False, error="authenticated user identity is missing"
        )

    @pytest.mark.asyncio
    async def test_verifier_exception_propagates(self):
        """认证器抛出的异常原样向上抛"""
        iam = _Iam(fail=RuntimeError("iam down"))
        with pytest.raises(RuntimeError, match="iam down"):
            await _authenticator(iam).authenticate_http(_request())

    @pytest.mark.asyncio
    async def test_gate_decision_line_is_logged(self, caplog):
        """经过 UnifiedGate 时多一行门禁决策日志"""
        with caplog.at_level(logging.INFO, logger="agent_gateway.extensions.auth.gate"):
            await UnifiedGate(_authenticator(_Iam())).decide(_request(channel="tui"))
        record = next(r for r in caplog.records if "[AuthGate] decision" in r.getMessage())
        assert "entry=http_request scenario=agentos channel=tui outcome=allow" in record.getMessage()
        assert "identity_source=verified" in record.getMessage()


class TestLogEvents:

    @pytest.mark.asyncio
    async def test_existing_event_names_are_kept(self, caplog):
        """既有的四个事件名不变：auth.skip、auth.ok、auth.deny、auth.user_mismatch"""
        with caplog.at_level(logging.DEBUG, logger=_LOGGER.name):
            await _authenticator(None).authenticate_http(_request(headers={"X-User-Id": "bob"}))
            await _authenticator(_Iam()).authenticate_http(_request())
            await _authenticator(_Iam(fail=("bad", "INVALID_TOKEN"))).authenticate_http(_request())
            await _authenticator(_Iam()).authenticate_http(_request(path="/ws?token=t&user_id=bob"))
        events = [
            r.getMessage().split(" ")[1]
            for r in caplog.records
            if r.getMessage().startswith("[AgentOS] auth.")
        ]
        assert events == ["auth.skip", "auth.ok", "auth.deny", "auth.ok", "auth.user_mismatch"]

    @pytest.mark.asyncio
    async def test_mismatch_log_keeps_its_fields(self, caplog):
        """对账拒绝的日志字段与归一前相同"""
        with caplog.at_level(logging.WARNING, logger=_LOGGER.name):
            await _authenticator(_Iam()).authenticate_http(
                _request(path="/ws?token=t&user_id=bob", remote="client.example:1000")
            )
        record = next(r for r in caplog.records if "auth.user_mismatch" in r.getMessage())
        message = record.getMessage()
        # user_id 可能被 logutil 的隐私开关脱敏成指纹，不依赖它的原值；其余字段与归一前相同。
        assert "user_id=" in message
        assert "declared=bob" in message
        assert "declared=bob" in message
        assert "channel=web" in message
        assert "remote=client.example:1000" in message
        assert "error=USER_MISMATCH" in message


class TestDeclaredIdentityChannels:

    def test_channel_values_are_the_names_callers_pass(self):
        """声明身份对账只对 Web 和 TUI 生效；它依据的渠道取值必须就是调用方传入的渠道名"""
        assert ChannelType.WEB.value == "web"
        assert ChannelType.CLI.value == "tui"
        assert iam_module._DECLARED_IDENTITY_CHANNELS == frozenset({"web", "tui"})

    def test_header_values_supports_starlette_websockets_and_mappings(self):
        starlette_headers = Headers(
            scope={
                "type": "http",
                "headers": [(b"x-user-id", b"alice"), (b"x-user-id", b"bob")],
            }
        )
        assert header_values(starlette_headers, "X-User-Id") == ["alice", "bob"]

        class _WsHeaders:
            def get_all(self, key: str) -> list[str]:
                return ["alice", "carol"] if key.lower() == "x-user-id" else []

        assert header_values(_WsHeaders(), "x-user-id") == ["alice", "carol"]
        assert header_values({"X-User-Id": "alice", "Other": "1"}, "x-user-id") == ["alice"]
        assert header_values(None, "x-user-id") == []

    @pytest.mark.asyncio
    async def test_repeated_declared_x_user_id_header_is_rejected_as_ambiguous(self):
        repeated = Headers(
            scope={
                "type": "http",
                "headers": [(b"x-user-id", b"alice"), (b"x-user-id", b"alice")],
            }
        )
        decision = await _authenticator(_Iam()).authenticate_http(
            _request(path="/ws?token=t", headers=repeated)
        )
        assert decision.outcome is GateOutcome.DENY
        assert decision.code == "AMBIGUOUS_USER_ID"
