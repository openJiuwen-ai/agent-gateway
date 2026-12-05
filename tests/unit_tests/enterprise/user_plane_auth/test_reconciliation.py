# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""声明身份对账：固定输入，规则与 user-backend 的 ``_scope`` 逐项对应。"""

from __future__ import annotations

import pytest

from agent_gateway.enterprise.user_plane_auth.reconciliation import (
    AMBIGUOUS_USER_ID,
    GROUP_NOT_MEMBER,
    USER_MISMATCH,
    ScopeConflict,
    check_declared,
    declared_scope,
)


def _scope(headers: dict[str, list[str]] | None = None, query: dict[str, list[str]] | None = None, body=None):
    headers, query = headers or {}, query or {}
    return declared_scope(
        lambda name: headers.get(name, []),
        lambda name: query.get(name, []),
        body,
    )


class TestDeclaredScope:

    def test_nothing_declared(self):
        assert _scope() == {"user_id": "", "group_id": "", "bot_id": ""}

    def test_same_value_from_every_source_is_accepted(self):
        declared = _scope(
            {"x-user-id": ["u-alice"], "x-bot-id": ["bot-a"]},
            {"user_id": ["u-alice"], "bot_id": ["bot-a"]},
            {"user_id": "u-alice", "bot_id": "bot-a", "group_id": "org-a"},
        )
        assert declared == {"user_id": "u-alice", "group_id": "org-a", "bot_id": "bot-a"}

    @pytest.mark.parametrize("field", ["user_id", "group_id", "bot_id"])
    def test_conflict_between_header_and_query(self, field):
        header = {"x-" + field.replace("_", "-"): ["first"]}
        with pytest.raises(ScopeConflict) as caught:
            _scope(header, {field: ["second"]})
        assert caught.value.field == field

    def test_conflict_inside_repeated_headers(self):
        with pytest.raises(ScopeConflict):
            _scope({"x-bot-id": ["bot-a", "bot-b"]})

    def test_conflict_between_header_and_body(self):
        with pytest.raises(ScopeConflict):
            _scope({"x-group-id": ["org-a"]}, body={"group_id": "org-b"})

    @pytest.mark.parametrize("value", [None, 42, ["org-a"], {"id": "org-a"}, ""])
    def test_body_values_that_are_not_strings_are_ignored(self, value):
        declared = _scope({"x-group-id": ["org-a"]}, body={"group_id": value})
        assert declared["group_id"] == "org-a"

    def test_empty_values_are_dropped(self):
        declared = _scope({"x-user-id": ["", "u-alice"]}, {"user_id": [""]})
        assert declared["user_id"] == "u-alice"

    def test_values_are_compared_without_trimming(self):
        """与 user-backend 一致：声明值不做去空白处理"""
        with pytest.raises(ScopeConflict):
            _scope({"x-user-id": ["u-alice"]}, {"user_id": [" u-alice"]})


class TestCheckDeclared:

    def test_no_declaration_passes(self):
        assert check_declared({"user_id": "", "group_id": "", "bot_id": ""}, "u-alice", {"org-a": "A"}) == ""

    def test_matching_declarations_pass(self):
        declared = {"user_id": "u-alice", "group_id": "org-a", "bot_id": "bot-a"}
        assert check_declared(declared, "u-alice", {"org-a": "A", "org-b": "B"}) == ""

    def test_declared_user_must_match_the_authenticated_user(self):
        assert check_declared({"user_id": "u-mallory"}, "u-alice", {}) == USER_MISMATCH

    def test_declared_group_must_be_one_of_the_users_orgs(self):
        assert check_declared({"group_id": "org-x"}, "u-alice", {"org-a": "A"}) == GROUP_NOT_MEMBER
        assert check_declared({"group_id": "org-x"}, "u-alice", {}) == GROUP_NOT_MEMBER

    def test_user_mismatch_is_reported_before_group(self):
        declared = {"user_id": "u-mallory", "group_id": "org-x"}
        assert check_declared(declared, "u-alice", {}) == USER_MISMATCH

    def test_error_codes_reuse_the_gateway_handshake_names(self):
        """冲突与不一致沿用 Gateway 握手已有的两个错误码"""
        assert AMBIGUOUS_USER_ID == "AMBIGUOUS_USER_ID"
        assert USER_MISMATCH == "USER_MISMATCH"
