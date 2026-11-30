"""团队 swarmflow 策略解析：优先级仲裁、无条件兜底与非法数据降级。"""

from __future__ import annotations

import json

from agent_gateway.enterprise.team.swarmflow_policy import (
    OwnerIdentity,
    _parse_swarmflow,
    _select_swarmflow,
)

_PAYLOAD_A = {"allowed": False, "max_workflows": 1}
_PAYLOAD_B = {"allowed": True, "default_enabled": True, "swarmflow_budget": 500}


def _row(
    policy_id: str,
    swarmflow: dict | str | None,
    *,
    priority: int = 0,
    match_expr=None,
    enabled: bool = True,
    updated_at: str = "2026-01-01 00:00:00",
) -> dict:
    return {
        "policy_id": policy_id,
        "match_expr": match_expr,
        "priority": priority,
        "swarmflow": swarmflow,
        "enabled": enabled,
        "updated_at": updated_at,
    }


class TestParseSwarmflow:
    def test_whitelists_keys_and_drops_rest(self):
        raw = {**_PAYLOAD_A, "unexpected": "x"}
        assert _parse_swarmflow(raw) == _PAYLOAD_A

    def test_json_string_roundtrip(self):
        assert _parse_swarmflow(json.dumps(_PAYLOAD_A)) == _PAYLOAD_A

    def test_bad_payload_returns_none(self):
        assert _parse_swarmflow("not-json") is None
        assert _parse_swarmflow([1, 2]) is None
        assert _parse_swarmflow({"foo": 1}) is None


class TestSelectSwarmflow:
    def test_no_rows_returns_none(self):
        assert _select_swarmflow([], OwnerIdentity(user_id="u1")) is None

    def test_unconditional_default_without_hits(self):
        rows = [_row("p1", _PAYLOAD_A, match_expr=None)]
        assert _select_swarmflow(rows, OwnerIdentity(user_id="u1")) == _PAYLOAD_A

    def test_no_rows_and_no_default_returns_none(self):
        rows = [_row("p1", _PAYLOAD_A, match_expr="user_id == 'u2'", enabled=True)]
        assert _select_swarmflow(rows, OwnerIdentity(user_id="u1")) is None

    def test_disabled_rows_are_ignored(self):
        rows = [
            _row("p1", _PAYLOAD_A, priority=100, match_expr=None, enabled=False),
        ]
        assert _select_swarmflow(rows, OwnerIdentity(user_id="u1")) is None

    def test_highest_priority_hit_wins_over_unconditional(self):
        rows = [
            _row("default", _PAYLOAD_A, priority=1, match_expr=None),
            _row("cond", _PAYLOAD_B, priority=10, match_expr="group_id == 'g1'"),
        ]
        hit = _select_swarmflow(rows, OwnerIdentity(user_id="u1", group_id="g1"))
        assert hit == _PAYLOAD_B
        other = _select_swarmflow(rows, OwnerIdentity(user_id="u1", group_id="g2"))
        assert other == _PAYLOAD_A

    def test_unconditional_competes_on_priority(self):
        """与团队配额一致：无条件策略参与优先级竞争，不输给低优先级条件策略。"""
        rows = [
            _row("default", _PAYLOAD_A, priority=10, match_expr=None),
            _row("cond", _PAYLOAD_B, priority=1, match_expr="group_id == 'g1'"),
        ]
        hit = _select_swarmflow(rows, OwnerIdentity(user_id="u1", group_id="g1"))
        assert hit == _PAYLOAD_A

    def test_tie_broken_by_updated_at(self):
        rows = [
            _row("old", _PAYLOAD_A, priority=5, match_expr=None, updated_at="2026-01-01 00:00:00"),
            _row("new", _PAYLOAD_B, priority=5, match_expr=None, updated_at="2026-02-01 00:00:00"),
        ]
        assert _select_swarmflow(rows, OwnerIdentity()) == _PAYLOAD_B

    def test_unparseable_top_falls_back_to_default(self):
        rows = [
            _row("default", _PAYLOAD_A, priority=1, match_expr=None),
            _row("broken", "not-json", priority=10, match_expr="user_id == 'u1'"),
        ]
        assert _select_swarmflow(rows, OwnerIdentity(user_id="u1")) == _PAYLOAD_A

    def test_conditional_row_without_payload_falls_back(self):
        rows = [
            _row("default", _PAYLOAD_A, priority=1, match_expr=None),
            _row("empty", {"foo": 1}, priority=10, match_expr="user_id == 'u1'"),
        ]
        assert _select_swarmflow(rows, OwnerIdentity(user_id="u1")) == _PAYLOAD_A
