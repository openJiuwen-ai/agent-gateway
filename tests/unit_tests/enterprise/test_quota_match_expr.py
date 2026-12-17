# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared normalization for enterprise match expressions read from persistence."""

from __future__ import annotations

from datetime import datetime

import pytest

from agent_gateway.common.match_expr import coerce_match_expr
from agent_gateway.enterprise import policy_selection


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, []),
        ("", []),
        ("   ", []),
        ("null", None),
        ('{"user_id": "u1"}', {"user_id": "u1"}),
        (
            '["user_id == \'u1\'", "group_id == \'g1\'"]',
            ["user_id == 'u1'", "group_id == 'g1'"],
        ),
        ('"user_id == \'u1\'"', "user_id == 'u1'"),
        ("42", 42),
        ("not-json", "not-json"),
        ("  not-json  ", "not-json"),
        (42, 42),
        (True, "True"),
    ],
)
def test_coerce_match_expr_normalizes_persisted_values(raw, expected):
    assert coerce_match_expr(raw) == expected


def test_coerce_match_expr_preserves_list_and_dict_values():
    expression = ["user_id == 'u1'"]
    expression_object = {"user_id": "u1"}

    assert coerce_match_expr(expression) is expression
    assert coerce_match_expr(expression_object) is expression_object


def test_policy_selection_recognizes_unconditional_expressions():
    assert policy_selection.is_unconditional_match("[]") is True
    assert policy_selection.is_unconditional_match(None) is True
    assert policy_selection.is_unconditional_match('["user_id == \'u1\'"]') is False
    assert policy_selection.is_unconditional_match('["user_id in [\'u1\']"]') is False


def test_policy_selection_flattens_and_classifies_expressions():
    expression = '["user_id == \'u1\'", "group_id == \'g1\'"]'

    assert (
        policy_selection.match_expr_text(expression)
        == "user_id == 'u1'\ngroup_id == 'g1'"
    )
    assert policy_selection.is_org_policy("group_id == 'g1'") is True
    assert policy_selection.is_org_policy("user_id == 'u1'") is False
    assert policy_selection.is_org_policy("bot_id == 'b1'") is False
    assert policy_selection.expr_mentions_bot("bot_id == 'b1'") is True
    assert policy_selection.expr_mentions_bot("group_id == 'g1'") is False


def test_policy_selection_normalizes_updated_at():
    assert (
        policy_selection.updated_at_rank(datetime(2026, 2, 3, 4, 5, 6, 7))
        == "2026-02-03 04:05:06.000007"
    )
    assert (
        policy_selection.updated_at_rank("2026-02-03T04:05:06Z")
        == "2026-02-03 04:05:06"
    )
    assert policy_selection.updated_at_rank(None) == ""


def test_policy_selection_ranks_priority_before_update_time():
    rows = [
        {"priority": 10, "updated_at": "2026-01-01T00:00:00Z"},
        {"priority": 5, "updated_at": "2026-03-01T00:00:00Z"},
        {"priority": 10, "updated_at": "2026-02-01T00:00:00Z"},
    ]

    assert max(rows, key=policy_selection.policy_rank) is rows[2]
