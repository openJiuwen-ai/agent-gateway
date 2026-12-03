# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""测试 U1 身份契约 identity.py"""

from dataclasses import FrozenInstanceError

import pytest

from agent_gateway.extensions.auth import AuthMethod, IdentityContract, IdentitySource
from agent_gateway.extensions.auth.credential_authenticator import AuthResult


class TestEnums:

    def test_identity_source_values(self):
        """来源标签的三个取值：已验证、上游声明、回落声明"""
        assert IdentitySource.VERIFIED.value == "verified"
        assert IdentitySource.UPSTREAM_DECLARED.value == "upstream-declared"
        assert IdentitySource.FALLBACK_DECLARED.value == "fallback-declared"

    def test_auth_method_values(self):
        """AgentOS 的取值沿用既有 extensions["auth_method"] 的 "token\""""
        assert AuthMethod.TOKEN.value == "token"
        assert AuthMethod.TRUSTED_HEADER.value == "trusted-header"
        assert AuthMethod.DECLARED.value == "declared"


class TestIdentityContract:

    def test_default_values(self):
        """默认没有身份：user_id 与 identity_source 都是 None"""
        identity = IdentityContract()
        assert identity.user_id is None
        assert identity.scope == {}
        assert identity.auth_method == ""
        assert identity.identity_source is None
        assert identity.extensions == {}

    def test_mapping_defaults_are_independent(self):
        """scope 与 extensions 的默认值每个实例各一份"""
        first = IdentityContract()
        second = IdentityContract()
        first.scope["bot_id"] = "b1"
        first.extensions["username"] = "alice"
        assert second.scope == {}
        assert second.extensions == {}

    def test_is_frozen(self):
        """契约构造后不能改字段"""
        identity = IdentityContract(user_id="alice")
        with pytest.raises(FrozenInstanceError):
            identity.user_id = "bob"  # type: ignore[misc]

    def test_repr_omits_scope_and_extension_values(self):
        """repr 只列键名，不列作用域和扩展的值"""
        identity = IdentityContract(
            user_id="alice",
            scope={"bot_id": "bot-secret"},
            extensions={"username": "alice-secret", "role": "admin-secret"},
        )
        text = repr(identity)
        assert "bot-secret" not in text
        assert "alice-secret" not in text
        assert "admin-secret" not in text
        assert "user_id='alice'" in text
        assert "scope_keys=['bot_id']" in text
        assert "extension_keys=['role', 'username']" in text


class TestFromAuthResult:

    def test_maps_success_result(self):
        """user_id 与 extensions 原样进入契约，方式和来源由调用方指定"""
        result = AuthResult(
            success=True, user_id="u1", extensions={"username": "alice", "role": "admin"}
        )
        identity = IdentityContract.from_auth_result(
            result,
            auth_method=AuthMethod.TOKEN,
            identity_source=IdentitySource.VERIFIED,
            scope={"bot_id": "b1"},
        )
        assert identity.user_id == "u1"
        assert identity.auth_method == "token"
        assert identity.identity_source is IdentitySource.VERIFIED
        assert identity.scope == {"bot_id": "b1"}
        assert identity.extensions == {"username": "alice", "role": "admin"}

    def test_empty_user_id_becomes_none(self):
        """既有结果里 user_id 为空串时，契约记为 None"""
        identity = IdentityContract.from_auth_result(
            AuthResult(success=True, user_id=""),
            auth_method=AuthMethod.DECLARED,
            identity_source=IdentitySource.FALLBACK_DECLARED,
        )
        assert identity.user_id is None

    def test_copies_mappings(self):
        """契约持有的是副本，调用方之后再改原对象不影响契约"""
        scope = {"bot_id": "b1"}
        result = AuthResult(success=True, user_id="u1", extensions={"a": "1"})
        identity = IdentityContract.from_auth_result(
            result,
            auth_method=AuthMethod.TOKEN,
            identity_source=IdentitySource.VERIFIED,
            scope=scope,
        )
        scope["bot_id"] = "changed"
        result.extensions["a"] = "2"
        assert identity.scope == {"bot_id": "b1"}
        assert identity.extensions == {"a": "1"}

    def test_no_scope_and_no_extensions(self):
        """不传作用域、结果没有扩展时，两份映射都是空的"""
        identity = IdentityContract.from_auth_result(
            AuthResult(success=True, user_id="u1"),
            auth_method=AuthMethod.TRUSTED_HEADER,
            identity_source=IdentitySource.UPSTREAM_DECLARED,
        )
        assert identity.scope == {}
        assert identity.extensions == {}

    def test_failed_result_is_rejected(self):
        """失败结果不能装进契约，即使调用方把它标成已验证"""
        result = AuthResult(success=False, user_id="", error="invalid token")
        with pytest.raises(ValueError, match="successful AuthResult"):
            IdentityContract.from_auth_result(
                result,
                auth_method=AuthMethod.TOKEN,
                identity_source=IdentitySource.VERIFIED,
            )

    def test_direct_construction_copies_mappings(self):
        """直接构造时也留副本：调用方之后改原对象，不影响契约"""
        scope = {"bot_id": "b1"}
        extensions = {"a": "1"}
        identity = IdentityContract(
            user_id="u1",
            scope=scope,
            extensions=extensions,
            identity_source=IdentitySource.VERIFIED,
        )
        scope["bot_id"] = "changed"
        extensions["a"] = "2"
        assert identity.scope == {"bot_id": "b1"}
        assert identity.extensions == {"a": "1"}
