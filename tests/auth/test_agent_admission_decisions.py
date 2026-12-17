# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""测试 M4 Agent 准入的决策化：每个分支的结论、原因与沿用的异常。

既有行为由 ``test_runtime_identity_admission.py``、``test_runtime_tenant_and_admission.py``
通过 ``authorize_agent`` 回归；这里看 ``evaluate_agent_admission`` 的结论本身。
"""

from __future__ import annotations

import builtins
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from e2a.models import E2AEnvelope

from agent_gateway.extensions.auth.authorization import AuthorizationRequest, Outcome
from agent_gateway.extensions.auth.identity import IdentityContract
from agent_gateway.extensions.runtime_management_extension import agent_authorization as admission
from agent_gateway.southbound.control.runtime import FatalRouteError

_LOGGER = "agent_gateway.extensions.runtime_management_extension.agent_authorization"
_DENIED = ("Agent access denied", "FORBIDDEN")


def _envelope(method="chat.send", *, routing=None, user_id="u") -> E2AEnvelope:
    return E2AEnvelope(
        method=method,
        request_id="r",
        session_id="s",
        channel_context={
            "routing": routing if routing is not None else {"group_id": "g", "bot_id": "b"},
            "user_id": user_id,
        },
    )


class _Repo:
    def __init__(self, row) -> None:
        self._row = row
        self.calls: list[str] = []

    async def get(self, resource_id):
        self.calls.append(resource_id)
        return self._row


@pytest.fixture()
def enterprise(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    return monkeypatch


def _install(monkeypatch, *, row=None, match=True, repo=True):
    repo_obj = _Repo(row) if repo else None
    getter = Mock(return_value=repo_obj)
    matches = Mock(return_value=match)
    monkeypatch.setattr(admission, "_enterprise_checkers", lambda: (getter, matches))
    return getter, matches, repo_obj


def _expired() -> dict:
    return {"resource_id": "b", "enabled": True,
            "expires_at": datetime.now(timezone.utc) - timedelta(days=1)}


class TestNotApplicable:

    @pytest.mark.asyncio
    async def test_personal_edition(self, monkeypatch):
        """个人版不做企业准入；不碰仓储"""
        monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
        getter, matches, _ = _install(monkeypatch)
        decision = await admission.evaluate_agent_admission(_envelope())
        assert decision.outcome is Outcome.NOT_APPLICABLE
        assert decision.reason == "personal_edition"
        assert await admission.authorize_agent(_envelope()) is None
        getter.assert_not_called()

    @pytest.mark.parametrize("method, reason", [
        (None, "method_missing"),
        ("", "method_missing"),
        ("other.method", "method_out_of_scope"),
    ], ids=["none", "empty", "out_of_scope"])
    @pytest.mark.asyncio
    async def test_method_not_admitted(self, enterprise, method, reason):
        """无方法或方法不在范围时不做准入"""
        _install(enterprise)
        decision = await admission.evaluate_agent_admission(_envelope(method))
        assert decision.outcome is Outcome.NOT_APPLICABLE
        assert decision.reason == reason

    @pytest.mark.asyncio
    async def test_non_chat_method_without_full_identity(self, enterprise):
        """非聊天方法缺路由身份时保持原行为，交给 Agent 校验"""
        _, matches, _ = _install(enterprise)
        decision = await admission.evaluate_agent_admission(
            _envelope("history.get", routing={"group_id": "g"})
        )
        assert decision.outcome is Outcome.NOT_APPLICABLE
        assert decision.reason == "identity_incomplete"
        matches.assert_not_called()


class TestDeny:

    @pytest.mark.asyncio
    async def test_chat_method_without_full_identity(self, enterprise):
        """聊天方法缺身份：FORBIDDEN，且不碰仓储"""
        getter, _, _ = _install(enterprise)
        decision = await admission.evaluate_agent_admission(
            _envelope("chat.send", routing={"group_id": "g"})
        )
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "identity_required"
        assert decision.legacy == ("Agent routing identity is required", "FORBIDDEN")
        with pytest.raises(FatalRouteError, match="identity is required") as exc:
            await admission.authorize_agent(_envelope("chat.send", routing={"group_id": "g"}))
        assert exc.value.code == "FORBIDDEN"
        getter.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_module_is_unavailable(self, enterprise):
        """企业准入模块缺失：SERVICE_UNAVAILABLE"""
        original_import = builtins.__import__

        def import_without_admission(name, *args, **kwargs):
            if name == "agent_gateway.config.enterprise.access":
                raise ModuleNotFoundError("admission dependency unavailable")
            return original_import(name, *args, **kwargs)

        enterprise.setattr(builtins, "__import__", import_without_admission)
        decision = await admission.evaluate_agent_admission(_envelope())
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "dependencies_unavailable"
        assert decision.legacy == (
            "Agent admission dependencies are unavailable", "SERVICE_UNAVAILABLE",
        )
        with pytest.raises(FatalRouteError) as exc:
            await admission.authorize_agent(_envelope())
        assert exc.value.code == "SERVICE_UNAVAILABLE"

    @pytest.mark.asyncio
    async def test_missing_repository_is_unavailable(self, enterprise):
        """仓储不可用：SERVICE_UNAVAILABLE，且不匹配规则"""
        getter, matches, _ = _install(enterprise, repo=False)
        decision = await admission.evaluate_agent_admission(_envelope())
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "repository_unavailable"
        assert decision.legacy == (
            "Agent admission repository is unavailable", "SERVICE_UNAVAILABLE",
        )
        getter.assert_called_once_with("instance_agent_resource")
        matches.assert_not_called()

    @pytest.mark.parametrize(
        "row", [None, {"enabled": False}, {"enabled": 0}], ids=["missing", "disabled", "zero"]
    )
    @pytest.mark.parametrize("method", ["chat.send", "session.rename"])
    @pytest.mark.asyncio
    async def test_missing_or_disabled_agent_denies_writing_methods(self, enterprise, row, method):
        """资源不存在或被禁用：会聊天或改动会话的方法一律不放行"""
        _, matches, _ = _install(enterprise, row=row)
        decision = await admission.evaluate_agent_admission(_envelope(method))
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "agent_disabled_or_missing"
        assert decision.legacy == _DENIED
        matches.assert_not_called()

    @pytest.mark.parametrize("method", ["history.get", "session.delete"])
    @pytest.mark.asyncio
    async def test_missing_agent_allows_read_only_and_cleanup(self, enterprise, method):
        """资源已删：只读查看和删除旧会话仍放行；没有资源行，无从核对规则"""
        _, matches, _ = _install(enterprise, row=None)
        decision = await admission.evaluate_agent_admission(_envelope(method))
        assert decision.outcome is Outcome.ALLOW
        assert decision.reason == "method_without_live_agent"
        assert decision.payload == ("g", "b", "u")
        assert await admission.authorize_agent(_envelope(method)) == ("g", "b", "u")
        matches.assert_not_called()

    @pytest.mark.parametrize("method", ["history.get", "session.delete"])
    @pytest.mark.asyncio
    async def test_disabled_agent_allows_read_only_and_cleanup_in_scope(self, enterprise, method):
        """资源被禁用但行还在：只读查看和删除旧会话放行，条件是身份匹配规则"""
        _, matches, _ = _install(enterprise, row={"enabled": False})
        decision = await admission.evaluate_agent_admission(_envelope(method))
        assert decision.outcome is Outcome.ALLOW
        assert decision.reason == "method_without_live_agent"
        assert matches.call_args.args[1] == {"group_id": "g", "bot_id": "b", "user_id": "u"}

    @pytest.mark.asyncio
    async def test_disabled_agent_still_requires_matching_identity(self, enterprise):
        """资源被禁用时，身份不匹配规则的人不能查看或删除会话"""
        _, _, _ = _install(enterprise, row={"enabled": False}, match=False)
        for method in ("history.get", "session.delete"):
            decision = await admission.evaluate_agent_admission(_envelope(method))
            assert decision.outcome is Outcome.DENY
            assert decision.reason == "rule_not_matched"
            assert decision.legacy == _DENIED

    def test_session_cleanup_is_neither_chat_nor_read_only(self):
        """删会话打扫与只读查看、聊天是三个互不重叠的方法集合"""
        assert admission.SESSION_CLEANUP_METHODS == frozenset({"session.delete"})
        assert not admission.SESSION_CLEANUP_METHODS & admission.READ_ONLY_METHODS
        assert not admission.SESSION_CLEANUP_METHODS & admission.CHAT_METHODS

    @pytest.mark.asyncio
    async def test_unreadable_expiry(self, enterprise):
        """到期时间读不出：按不可用处理"""
        _, _, _ = _install(enterprise, row={"enabled": True, "expires_at": "not-a-date"})
        decision = await admission.evaluate_agent_admission(_envelope())
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "expiry_unreadable"

    @pytest.mark.asyncio
    async def test_rule_not_matched(self, enterprise):
        """规则不匹配"""
        _, matches, _ = _install(enterprise, row={"enabled": True}, match=False)
        decision = await admission.evaluate_agent_admission(_envelope())
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "rule_not_matched"
        # 规则看到的变量就是三个身份键
        assert matches.call_args.args[1] == {"group_id": "g", "bot_id": "b", "user_id": "u"}

    @pytest.mark.asyncio
    async def test_expired_write_method(self, enterprise):
        """已过期的写方法被拒"""
        _, _, _ = _install(enterprise, row=_expired())
        decision = await admission.evaluate_agent_admission(_envelope("chat.send"))
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "expired_write_method"
        assert decision.legacy == _DENIED


class TestAllow:

    @pytest.mark.asyncio
    async def test_active_agent_returns_the_triple(self, enterprise):
        """有效资源：放行，payload 是信封里的三元组"""
        _, _, repo = _install(enterprise, row={"enabled": True})
        decision = await admission.evaluate_agent_admission(_envelope())
        assert decision.outcome is Outcome.ALLOW
        assert decision.reason == "active"
        assert decision.payload == ("g", "b", "u")
        assert await admission.authorize_agent(_envelope()) == ("g", "b", "u")

    @pytest.mark.parametrize("method", ["history.get", "session.delete"])
    @pytest.mark.asyncio
    async def test_expired_read_only_method_is_still_allowed(self, enterprise, method):
        """到期后只读查看和删除旧会话仍放行：用户对自己历史对话的权限不随授权到期消失"""
        _, _, _ = _install(enterprise, row=_expired())
        decision = await admission.evaluate_agent_admission(_envelope(method))
        assert decision.outcome is Outcome.ALLOW
        assert decision.reason == "active"

    @pytest.mark.parametrize("enabled", [True, 1, "1"], ids=["bool", "int", "str"])
    @pytest.mark.asyncio
    async def test_enabled_forms(self, enterprise, enabled):
        """PostgreSQL 的 bool、MySQL 的 1 与字符串 "1" 都算启用"""
        _, _, _ = _install(enterprise, row={"enabled": enabled})
        decision = await admission.evaluate_agent_admission(_envelope())
        assert decision.outcome is Outcome.ALLOW

    @pytest.mark.asyncio
    async def test_no_caching_between_requests(self, enterprise):
        """每次判定都查一次仓储"""
        _, _, repo = _install(enterprise, row={"enabled": True})
        await admission.evaluate_agent_admission(_envelope())
        await admission.evaluate_agent_admission(_envelope())
        assert repo.calls == ["b", "b"]

    def test_authorizer_satisfies_the_protocol(self):
        assert admission.AgentAdmissionAuthorizer().name == "runtime.agent_admission"
        assert callable(admission.AgentAdmissionAuthorizer().evaluate)


class TestRequest:

    def test_request_carries_operation_resource_and_scope(self, enterprise):
        """授权请求：操作是方法，资源是 (agent, bot_id)，作用域是三个身份键"""
        request = admission._request_from_envelope(_envelope("chat.send"))
        assert isinstance(request, AuthorizationRequest)
        assert request.operation == "chat.send"
        assert request.resource == ("agent", "b")
        assert request.scope == {"group_id": "g", "bot_id": "b", "user_id": "u"}
        assert request.principal.user_id == "u"
        assert request.principal.identity_source.value == "upstream-declared"


class TestLogging:

    @pytest.mark.asyncio
    async def test_levels(self, enterprise, caplog):
        """放行与未覆盖记 DEBUG，拒绝记 WARNING"""
        _, _, _ = _install(enterprise, row={"enabled": True})
        with caplog.at_level(logging.DEBUG, logger=_LOGGER):
            await admission.evaluate_agent_admission(_envelope())
            await admission.evaluate_agent_admission(_envelope("other.method"))
            await admission.evaluate_agent_admission(_envelope("chat.send", routing={}))
        records = [
            r for r in caplog.records if "agent_admission outcome=" in r.getMessage()
        ]
        outcomes = [
            (r.levelno, r.getMessage().split("outcome=")[1].split(" ")[0]) for r in records
        ]
        assert outcomes == [
            (logging.DEBUG, "allow"),
            (logging.DEBUG, "not_applicable"),
            (logging.WARNING, "deny"),
        ]


class TestScopeKeys:

    @pytest.mark.parametrize("method, outcome, reason", [
        ("history.get", Outcome.NOT_APPLICABLE, "identity_incomplete"),
        ("chat.send", Outcome.DENY, "identity_required"),
    ], ids=["non_chat", "chat"])
    @pytest.mark.parametrize(
        "scope", [{}, {"group_id": "g"}, {"group_id": "g", "bot_id": "b"}],
        ids=["empty", "one_key", "two_keys"],
    )
    @pytest.mark.asyncio
    async def test_missing_keys_are_treated_as_incomplete(self, enterprise, scope, method, outcome, reason):
        """作用域里缺少路由键时，与键的值为空同样处理，不会在取键时抛 KeyError"""
        getter, matches, _ = _install(enterprise)
        request = AuthorizationRequest(
            principal=IdentityContract(), operation=method, resource=("agent", ""), scope=scope
        )
        decision = await admission.AgentAdmissionAuthorizer().evaluate(request)
        assert decision.outcome is outcome
        assert decision.reason == reason
        getter.assert_not_called()
        matches.assert_not_called()
