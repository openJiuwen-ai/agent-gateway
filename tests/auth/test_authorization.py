# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""测试 U4 授权接口 authorization.py"""

from dataclasses import FrozenInstanceError

import pytest

from agent_gateway.extensions.auth.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Authorizer,
    Outcome,
)
from agent_gateway.extensions.auth.identity import IdentityContract, IdentitySource


class TestOutcome:

    def test_values(self):
        """四种结论的取值"""
        assert [member.value for member in Outcome] == [
            "allow",
            "deny",
            "not_applicable",
            "error",
        ]


class TestAuthorizationRequest:

    def test_default_values(self):
        """主体、操作、资源和作用域都有默认值"""
        request = AuthorizationRequest()
        assert request.principal is None
        assert request.operation == ""
        assert request.resource == ("", "")
        assert request.scope == {}

    def test_is_frozen(self):
        """请求构造后不能改字段"""
        request = AuthorizationRequest(operation="chat.send")
        with pytest.raises(FrozenInstanceError):
            request.operation = "chat.resume"  # type: ignore[misc]

    def test_scope_default_is_independent(self):
        """scope 的默认值每个实例各一份"""
        first = AuthorizationRequest()
        second = AuthorizationRequest()
        first.scope["bot_id"] = "b1"
        assert second.scope == {}


class TestAuthorizationDecision:

    def test_allow_factory(self):
        """allow() 携带原因与领域结果"""
        decision = AuthorizationDecision.allow("active", payload=("g", "b", "u"))
        assert decision.outcome is Outcome.ALLOW
        assert decision.reason == "active"
        assert decision.payload == ("g", "b", "u")
        assert decision.legacy is None
        assert decision.allowed is True

    @pytest.mark.parametrize(
        "factory, outcome",
        [
            ("deny", Outcome.DENY),
            ("error", Outcome.ERROR),
        ],
    )
    def test_deny_and_error_carry_legacy(self, factory, outcome):
        """deny() 与 error() 可带调用点沿用的 (错误消息, 错误码)"""
        legacy = (
            "Agent admission repository is unavailable",
            "SERVICE_UNAVAILABLE",
        )
        decision = getattr(AuthorizationDecision, factory)(
            "repository_unavailable", legacy
        )
        assert decision.outcome is outcome
        assert decision.reason == "repository_unavailable"
        assert decision.legacy == legacy
        assert decision.allowed is False

    def test_not_applicable_is_not_allow(self):
        """NOT_APPLICABLE 表示未覆盖，allowed 为 False"""
        decision = AuthorizationDecision.not_applicable("method_out_of_scope")
        assert decision.outcome is Outcome.NOT_APPLICABLE
        assert decision.reason == "method_out_of_scope"
        assert decision.legacy is None
        assert decision.payload is None
        assert decision.allowed is False

    def test_is_frozen(self):
        """结论构造后不能改字段"""
        decision = AuthorizationDecision.allow()
        with pytest.raises(FrozenInstanceError):
            decision.outcome = Outcome.DENY  # type: ignore[misc]


class TestAuthorizer:

    @pytest.mark.asyncio
    async def test_minimal_adapter_satisfies_the_protocol(self):
        """一个只有 name 和 evaluate() 的适配器就能当授权器用"""
        class _AlwaysDeny:
            name = "test.always-deny"

            async def evaluate(self, request: AuthorizationRequest) -> AuthorizationDecision:
                return AuthorizationDecision.deny(
                    "not_owned", ("job not found", "NOT_FOUND")
                )

        principal = IdentityContract(
            user_id="alice", identity_source=IdentitySource.UPSTREAM_DECLARED
        )
        request = AuthorizationRequest(
            principal=principal,
            operation="cron.job.update",
            resource=("cron_job", "j1"),
            scope={"bot_id": "b1"},
        )
        adapter: Authorizer = _AlwaysDeny()
        decision = await adapter.evaluate(request)
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "not_owned"
        assert decision.legacy == ("job not found", "NOT_FOUND")
