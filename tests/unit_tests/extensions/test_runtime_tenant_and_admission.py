# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""租户 ID 幂等、过期只读准入、个人版 runtime 拒绝。

三个都是「配错/重复执行才暴露」的问题：信封被多次处理时租户 ID 静默漂移、
资源到期后用户连自己的历史都读不了、个人版开 runtime 后配置面板才报错。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib

import pytest
from e2a.models import E2AEnvelope

from agent_gateway.extensions.runtime_management_extension import agent_authorization
from agent_gateway.extensions.runtime_management_extension.invoke_ids import (
    _md5_invoke_id,
    apply_invoke_ids_to_envelope,
    is_final_invoke_id,
)

# --------------------------------------------------------------------------- #
# 13：租户 ID 转换幂等
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", ["a" * 32, "0123456789abcdef0123456789abcdef", "A" * 32])
def test_final_id_is_recognised(value):
    assert is_final_invoke_id(value) is True


@pytest.mark.parametrize(
    "value", ["my-group", "a" * 31, "a" * 33, "g" * 32, "", "0" * 31 + "z"]
)
def test_non_final_id_is_not_recognised(value):
    assert is_final_invoke_id(value) is False


def test_final_id_is_returned_unchanged():
    final = "a" * 32
    assert _md5_invoke_id(final) == final


def test_logical_id_is_hashed():
    assert _md5_invoke_id("my-group") != "my-group"
    assert len(_md5_invoke_id("my-group")) == 32


def test_conversion_is_idempotent():
    """重复转换不得改变结果——这是原缺陷的核心（二次哈希不可逆）。"""
    once = _md5_invoke_id("my-group")
    assert _md5_invoke_id(once) == once
    assert _md5_invoke_id(_md5_invoke_id(once)) == once


def test_apply_twice_on_same_envelope_is_stable():
    """同一信封被处理两次（重试/重放）时租户 ID 必须不变。"""
    envelope = E2AEnvelope(
        method="chat.send",
        request_id="r",
        session_id="s",
        channel_context={"routing": {"group_id": "g", "bot_id": "b"}, "user_id": "u"},
    )
    apply_invoke_ids_to_envelope(envelope)
    first = (envelope.service_id, envelope.agent_id, envelope.workspace_key)
    apply_invoke_ids_to_envelope(envelope)
    second = (envelope.service_id, envelope.agent_id, envelope.workspace_key)
    assert first == second
    # 第一次的结果本身是 32hex，第二次应原样保留
    assert all(is_final_invoke_id(value) for value in first)


def _envelope_with_params(params: dict) -> E2AEnvelope:
    return E2AEnvelope(
        method="chat.send",
        request_id="r",
        session_id="s",
        params=params,
        channel_context={"routing": {"group_id": "g", "bot_id": "b"}, "user_id": "u"},
    )


def test_explicit_params_ids_change_service_and_agent_not_workspace():
    explicit = _envelope_with_params({
        "service_id": "issue6696-18g-fcab7df8-service",
        "agent_id": "issue6696-18g-fcab7df8-agent",
        "workspace_key": "should-not-promote",
    })
    default = _envelope_with_params({})
    apply_invoke_ids_to_envelope(explicit)
    apply_invoke_ids_to_envelope(default)
    assert explicit.service_id == hashlib.md5(b"issue6696-18g-fcab7df8-service").hexdigest()
    assert explicit.agent_id == hashlib.md5(b"issue6696-18g-fcab7df8-agent").hexdigest()
    assert default.service_id == hashlib.md5(b"gb").hexdigest()
    assert default.agent_id == hashlib.md5(b"gbu").hexdigest()
    assert explicit.workspace_key == default.workspace_key == hashlib.md5(b"gbu").hexdigest()


def test_blank_params_ids_stay_on_default_identity():
    envelope = _envelope_with_params({"service_id": "  ", "agent_id": ""})
    apply_invoke_ids_to_envelope(envelope)
    assert envelope.service_id == hashlib.md5(b"gb").hexdigest()
    assert envelope.agent_id == hashlib.md5(b"gbu").hexdigest()


def test_promoted_params_ids_stay_stable_on_second_apply():
    envelope = _envelope_with_params({
        "service_id": "issue6696-18g-fcab7df8-service",
        "agent_id": "issue6696-18g-fcab7df8-agent",
    })
    apply_invoke_ids_to_envelope(envelope)
    first = (envelope.service_id, envelope.agent_id, envelope.workspace_key)
    apply_invoke_ids_to_envelope(envelope)
    assert (envelope.service_id, envelope.agent_id, envelope.workspace_key) == first


# --------------------------------------------------------------------------- #
# 09：资源过期后只读放行
# --------------------------------------------------------------------------- #


def test_read_only_and_chat_methods_do_not_overlap():
    assert not (agent_authorization.CHAT_METHODS & agent_authorization.READ_ONLY_METHODS)
    assert not (
        agent_authorization.SESSION_CLEANUP_METHODS & agent_authorization.READ_ONLY_METHODS
    )
    assert not (
        agent_authorization.SESSION_CLEANUP_METHODS & agent_authorization.CHAT_METHODS
    )


@pytest.mark.parametrize(
    "method", ["session.rename", "session.fork", "session.switch"]
)
def test_mutating_methods_are_not_read_only(method, enterprise_env):
    """依赖活 Agent 的改会话方法不算只读，过期后必须拒绝。"""
    _set_row(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    with pytest.raises(agent_authorization.FatalRouteError, match="denied"):
        asyncio.run(agent_authorization.authorize_agent(_envelope(method)))


def test_expired_resource_allows_session_delete(enterprise_env):
    """过期后仍允许删会话，避免留下孤儿会话。"""
    _set_row(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope("session.delete"))
    ) == ("g", "b", "u")


def _envelope(method: str) -> E2AEnvelope:
    return E2AEnvelope(
        method=method,
        request_id="r",
        session_id="s",
        channel_context={"routing": {"group_id": "g", "bot_id": "b"}, "user_id": "u"},
    )


class _Repo:
    def __init__(self, row):
        self._row = row

    async def get(self, resource_id):
        return self._row


@pytest.fixture()
def enterprise_env(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        agent_authorization, "_enterprise_checkers", lambda: (_repo_getter, _always_match)
    )
    return monkeypatch


_ROW: dict = {}


def _repo_getter(_kind):
    return _Repo(_ROW)


def _always_match(_expr, _identity):
    return True


def _set_row(**values):
    _ROW.clear()
    _ROW.update({"resource_id": "b", "enabled": True, **values})


def test_expired_resource_allows_read_only(enterprise_env):
    _set_row(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    result = asyncio.run(
        agent_authorization.authorize_agent(_envelope("history.get"))
    )
    assert result == ("g", "b", "u")


@pytest.mark.parametrize("method", ["chat.send", "assets.publish.commit"])
def test_expired_resource_rejects_writes(enterprise_env, method):
    _set_row(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    with pytest.raises(agent_authorization.FatalRouteError) as caught:
        asyncio.run(
            agent_authorization.authorize_agent(_envelope(method))
        )
    assert caught.value.code == "FORBIDDEN"


def test_disabled_resource_allows_read_only_and_session_delete(enterprise_env):
    """禁用后仍可看历史、删会话；聊天继续拒绝。"""
    _set_row(enabled=False)
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope("history.get"))
    ) == ("g", "b", "u")
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope("session.delete"))
    ) == ("g", "b", "u")
    with pytest.raises(agent_authorization.FatalRouteError, match="denied"):
        asyncio.run(agent_authorization.authorize_agent(_envelope("chat.send")))


def test_missing_resource_allows_read_only_and_session_delete(enterprise_env):
    """资源已删：只读与删会话放行，其它写入口仍拒。"""
    _ROW.clear()
    monkeypatch_repo = _Repo(None)
    enterprise_env.setattr(
        agent_authorization, "_enterprise_checkers", lambda: (lambda _k: monkeypatch_repo, _always_match)
    )
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope("history.get"))
    ) == ("g", "b", "u")
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope("session.delete"))
    ) == ("g", "b", "u")
    with pytest.raises(agent_authorization.FatalRouteError, match="denied"):
        asyncio.run(agent_authorization.authorize_agent(_envelope("session.fork")))


def test_disabled_resource_still_requires_matching_identity(enterprise_env):
    """禁用行仍在时，跨用户 match 失败不能靠清理入口绕过。"""
    _set_row(enabled=False)
    enterprise_env.setattr(
        agent_authorization,
        "_enterprise_checkers",
        lambda: (_repo_getter, lambda *_args: False),
    )
    with pytest.raises(agent_authorization.FatalRouteError, match="denied"):
        asyncio.run(agent_authorization.authorize_agent(_envelope("history.get")))
    with pytest.raises(agent_authorization.FatalRouteError, match="denied"):
        asyncio.run(agent_authorization.authorize_agent(_envelope("session.delete")))


@pytest.mark.parametrize("prefix", agent_authorization._RESOURCE_METHOD_PREFIXES)
def test_new_method_in_resource_prefix_requires_active_resource(enterprise_env, prefix):
    method = f"{prefix}new_method"
    now = datetime.now(timezone.utc)
    _set_row(expires_at=now + timedelta(days=1))
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope(method))
    ) == ("g", "b", "u")

    _set_row(expires_at=now - timedelta(days=1))
    with pytest.raises(agent_authorization.FatalRouteError) as caught:
        asyncio.run(agent_authorization.authorize_agent(_envelope(method)))
    assert caught.value.code == "FORBIDDEN"


@pytest.mark.parametrize("method", ["skills.list", "assets.publisher.commit"])
def test_unrelated_method_skips_admission(enterprise_env, method):
    _set_row(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope(method))
    ) is None


@pytest.mark.parametrize("method", ["team.create", "team.snapshot", "team.history.get", "session.assets.rename", "history.get", "command.sandbox"])
@pytest.mark.parametrize("missing", ["group_id", "bot_id", "user_id"])
def test_non_chat_without_complete_bot_identity_skips_admission(enterprise_env, method, missing):
    envelope = _envelope(method)
    if missing == "user_id":
        envelope.channel_context.pop("user_id")
    else:
        envelope.channel_context["routing"].pop(missing)
    # 客户端业务参数不能补齐可信身份、触发错误的 bot 资源校验。
    envelope.params = {"group_id": "forged", "bot_id": "forged", "user_id": "forged"}
    enterprise_env.setattr(
        agent_authorization, "_enterprise_checkers",
        lambda: pytest.fail("no bot resource admission without complete identity"),
    )
    assert asyncio.run(agent_authorization.authorize_agent(envelope)) is None


@pytest.mark.parametrize("method", sorted(agent_authorization.CHAT_METHODS))
@pytest.mark.parametrize("missing", ["group_id", "bot_id", "user_id"])
def test_chat_still_requires_complete_identity(enterprise_env, method, missing):
    envelope = _envelope(method)
    if missing == "user_id":
        envelope.channel_context.pop("user_id")
    else:
        envelope.channel_context["routing"].pop(missing)
    with pytest.raises(agent_authorization.FatalRouteError, match="routing identity") as caught:
        asyncio.run(agent_authorization.authorize_agent(envelope))
    assert caught.value.code == "FORBIDDEN"


@pytest.mark.parametrize("method", [None, ""])
def test_methodless_envelope_skips_resource_admission(enterprise_env, method):
    assert asyncio.run(agent_authorization.authorize_agent(_envelope(method))) is None


# --------------------------------------------------------------------------- #
# 企业版用户面：组织归属、规则里的 bot_id、主体来源
# --------------------------------------------------------------------------- #


def _envelope_with_groups(method, groups):
    """入口随信封带上认证得出的组织列表；路由里的组织是 ``g``。"""
    envelope = _envelope(method)
    envelope.channel_context["user_groups"] = groups
    return envelope


def test_organization_outside_the_authenticated_list_is_denied(enterprise_env):
    """规则与 user-backend 相同：group_id 必须属于认证得出的组织列表。"""
    _set_row(expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    enterprise_env.setattr(
        agent_authorization, "_enterprise_checkers",
        lambda: pytest.fail("membership is checked before the Agent resource"),
    )
    with pytest.raises(agent_authorization.FatalRouteError) as caught:
        asyncio.run(
            agent_authorization.authorize_agent(_envelope_with_groups("chat.send", {"org-a": "A"}))
        )
    assert caught.value.code == "FORBIDDEN"


def test_organization_in_the_authenticated_list_is_allowed(enterprise_env):
    _set_row(expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope_with_groups("chat.send", {"org-a": "A", "g": "G"}))
    ) == ("g", "b", "u")


@pytest.mark.parametrize("method", ["history.get", "session.delete", "session.rename"])
def test_membership_is_required_for_every_admitted_method(enterprise_env, method):
    """组织归属对范围内的方法一律核对，不随资源状态放宽。"""
    _set_row(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    with pytest.raises(agent_authorization.FatalRouteError) as caught:
        asyncio.run(agent_authorization.authorize_agent(_envelope_with_groups(method, {"org-a": "A"})))
    assert caught.value.code == "FORBIDDEN"


def test_a_request_without_a_list_is_not_checked_for_membership(enterprise_env):
    """不经过用户面入口的请求没有组织列表，判定与之前相同。"""
    _set_row(expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    assert asyncio.run(agent_authorization.authorize_agent(_envelope("chat.send"))) == ("g", "b", "u")


def test_a_malformed_list_is_not_treated_as_a_list(enterprise_env):
    _set_row(expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope_with_groups("chat.send", ["g"]))
    ) == ("g", "b", "u")


def test_methods_outside_admission_are_not_checked_for_membership(enterprise_env):
    """带了 bot_id 但方法不在范围内：不做 Agent 准入，也不核对组织归属。"""
    envelope = _envelope_with_groups("skills.list", {"org-a": "A"})
    enterprise_env.setattr(
        agent_authorization, "_enterprise_checkers",
        lambda: pytest.fail("methods outside admission skip every Agent resource check"),
    )
    assert asyncio.run(agent_authorization.authorize_agent(envelope)) is None


def test_business_parameters_cannot_supply_the_organization_list(enterprise_env):
    """组织列表只认信封的 channel_context，不认客户端能填写的业务参数。"""
    _set_row(expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    envelope = _envelope("chat.send")
    envelope.params = {"user_groups": {"org-a": "A"}}
    assert asyncio.run(agent_authorization.authorize_agent(envelope)) == ("g", "b", "u")


def test_the_rule_is_matched_with_the_real_bot_id_and_the_envelope_user(enterprise_env):
    """规则匹配用到真实的 bot_id，用户取信封里的路由身份（用户面入口已用认证结果得出）。"""
    _set_row(expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    seen = []

    def _record(expr, identity):
        seen.append(dict(identity))
        return True

    enterprise_env.setattr(agent_authorization, "_enterprise_checkers", lambda: (_repo_getter, _record))
    assert asyncio.run(
        agent_authorization.authorize_agent(_envelope_with_groups("chat.send", {"g": "G"}))
    ) == ("g", "b", "u")
    assert seen == [{"group_id": "g", "bot_id": "b", "user_id": "u"}]


def test_the_request_principal_carries_the_authenticated_user_and_organizations():
    from agent_gateway.enterprise.user_plane_auth.platform_session_authenticator import GROUPS_KEY

    request = agent_authorization._request_from_envelope(_envelope_with_groups("chat.send", {"g": "G"}))
    assert request.principal.user_id == "u"
    assert request.principal.extensions[GROUPS_KEY] == {"g": "G"}


def test_new_resource_write_method_does_not_bypass_expiry(enterprise_env):
    _set_row(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    with pytest.raises(agent_authorization.FatalRouteError, match="denied"):
        asyncio.run(agent_authorization.authorize_agent(_envelope("session.future_write")))


# --------------------------------------------------------------------------- #
# 10：个人版不支持 runtime
# --------------------------------------------------------------------------- #


def test_personal_edition_rejects_runtime(monkeypatch):
    from agent_gateway.agent_client_mode import (
        AgentClientModeError,
        validate_agent_client_configuration,
    )

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    with pytest.raises(AgentClientModeError) as caught:
        validate_agent_client_configuration({}, mode="runtime")
    assert "仅支持企业版" in str(caught.value)


def test_enterprise_edition_allows_runtime(monkeypatch):
    from agent_gateway.agent_client_mode import validate_agent_client_configuration

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    validate_agent_client_configuration({}, mode="runtime")


def test_personal_edition_allows_websocket(monkeypatch):
    from agent_gateway.agent_client_mode import validate_agent_client_configuration

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    validate_agent_client_configuration({}, mode="")
    validate_agent_client_configuration({}, mode="websocket")


def test_expired_reader_still_requires_matching_identity(enterprise_env):
    _set_row(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    enterprise_env.setattr(agent_authorization, "_enterprise_checkers",
                           lambda: (_repo_getter, lambda *_args: False))
    with pytest.raises(agent_authorization.FatalRouteError, match="denied"):
        asyncio.run(agent_authorization.authorize_agent(_envelope("history.get")))


def test_generated_32hex_logical_id_retains_existing_workspace_mapping():
    envelope = _envelope("chat.send")
    envelope.channel_context = {"routing": {"group_id": "a" * 30, "bot_id": "b"}, "user_id": "c"}
    apply_invoke_ids_to_envelope(envelope)
    expected = hashlib.md5(("a" * 30 + "bc").encode()).hexdigest()
    assert envelope.workspace_key == expected
    apply_invoke_ids_to_envelope(envelope)
    assert envelope.workspace_key == expected
