# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Grant selection overrides admin workspace quota policies."""

from agent_gateway.enterprise.capabilities.workspace.quota import pick_grant, pick_policy


def test_pick_grant_matches_exact_triple() -> None:
    grants = [
        {
            "grant_id": "qp_1",
            "user_id": "u_123",
            "group_id": "g_sales",
            "bot_id": "bot_writer",
            "enabled": True,
            "limit_bytes": 20,
        },
        {
            "grant_id": "qp_off",
            "user_id": "u_123",
            "group_id": "g_sales",
            "bot_id": "bot_writer",
            "enabled": False,
            "limit_bytes": 99,
        },
    ]
    chosen = pick_grant(
        grants, user_id="u_123", group_id="g_sales", bot_id="bot_writer",
    )
    assert chosen is not None
    assert chosen["grant_id"] == "qp_1"


def test_pick_policy_ignores_leftover_approval_rows() -> None:
    policies = [
        {
            "policy_id": "qp_apr",
            "priority": -1,
            "enabled": True,
            "source": "approval",
            "match_expr": "user_id == 'u_123' and group_id == 'g_sales' and bot_id == 'bot_writer'",
            "limit_bytes": 50,
        },
        {
            "policy_id": "wide",
            "priority": 100,
            "enabled": True,
            "source": "manual",
            "match_expr": [],
            "limit_bytes": 10,
        },
    ]
    chosen = pick_policy(
        policies, user_id="u_123", group_id="g_sales", bot_id="bot_writer",
    )
    assert chosen is not None
    assert chosen["policy_id"] == "wide"
