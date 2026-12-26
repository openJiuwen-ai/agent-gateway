# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""B_20261225_1743_team-quota-int32max：团队配额三参数读时归一与写时校验。

覆盖 Q-V-02 / Q-V-03 / Q-V-04：
- X/Y（max_teams_per_user / max_teammates_per_team）取值 [1, INT32_MAX]，
  upsert 提交 0 / 负数 / 越界直接 ValueError 拒绝（0 不再是「不限制」别名）；
- Z（max_teams_per_org）取值 [0, INT32_MAX]，0 为旧「不限制」写法，
  upsert 落库前归一为 INT32_MAX；
- 读时缺失值与旧 0 回退默认值，损坏的 X/Y 按 1 处理并告警；
- 无策略集群的三参数默认值全部为 INT32_MAX（不限制）。
"""

from __future__ import annotations

import sys
import types

# 本地/轻量环境可能没有 openjiuwen-runtime-foundation，导致
# agent_gateway.config.enterprise 包整体导入失败；这里只 stub 掉表达式匹配
# 依赖（与 test_team_quota_policy_match_expr.py 相同的降级方式）。
try:  # pragma: no cover - 依赖是否完整由环境决定
    import agent_gateway.config.enterprise  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover
    for _name in ("agent_gateway.config", "agent_gateway.config.enterprise"):
        if _name not in sys.modules:
            _pkg = types.ModuleType(_name)
            _pkg.__path__ = []  # type: ignore[attr-defined]
            sys.modules[_name] = _pkg
    _expr = types.ModuleType("agent_gateway.config.enterprise.expressions")
    _expr.matches = lambda *_a, **_k: False  # type: ignore[attr-defined]
    _expr.validate_match_expr = lambda *_a, **_k: None  # type: ignore[attr-defined]
    sys.modules["agent_gateway.config.enterprise.expressions"] = _expr

import pytest

from agent_gateway.enterprise import team_quota_selection
from agent_gateway.enterprise.team import quota_policy
from agent_gateway.enterprise.team.quota_policy import (
    OwnerIdentity,
    TeamQuotaPolicyStore,
)
from agent_gateway.enterprise.team_quota_selection import INT32_MAX


@pytest.fixture
def store(tmp_path):
    instance = TeamQuotaPolicyStore(sqlite_path=tmp_path / "quota.db")
    try:
        yield instance
    finally:
        if instance._conn is not None:
            instance._conn.close()


class TestNormalizeTeamQuotaLimit:
    """normalize_team_quota_limit 单元契约：结果恒在 [1, INT32_MAX]。"""

    @staticmethod
    @pytest.mark.parametrize(
        "value",
        [None, 0, "", INT32_MAX + 1, 999_999_999_999],
    )
    def test_missing_legacy_zero_or_oversized_becomes_unlimited(value) -> None:
        assert team_quota_selection.normalize_team_quota_limit(value) == INT32_MAX

    @staticmethod
    @pytest.mark.parametrize("value", [1, 7, 1000, 1001, 2_000_000_000, INT32_MAX])
    def test_positive_value_kept_or_clamped(value) -> None:
        assert team_quota_selection.normalize_team_quota_limit(value) == value

    @staticmethod
    def test_custom_default_respected() -> None:
        # 显式 default 供调用方保留旧语义（如配置值兜底）。
        assert team_quota_selection.normalize_team_quota_limit(None, default=9) == 9
        assert team_quota_selection.normalize_team_quota_limit(0, default=9) == 9
        assert team_quota_selection.normalize_team_quota_limit("", default=9) == 9

    @staticmethod
    @pytest.mark.parametrize("value", [-3, "junk", "1,000", "5.5", float("inf"), float("-inf"), float("nan")])
    def test_corrupt_value_fails_closed(value, caplog) -> None:
        assert team_quota_selection.normalize_team_quota_limit(value, default=9) == 1
        assert "using 1" in caplog.text


class TestReadNormalization:
    """Q-V-03：存量 0 行读时归一为 INT32_MAX（不限制）。"""

    @staticmethod
    @pytest.mark.parametrize("expr", [[], "user_id == 'u1'"])
    def test_corrupt_policy_does_not_open_limits(monkeypatch, expr) -> None:
        monkeypatch.setattr(team_quota_selection, "matches", lambda *_: True)
        limits = quota_policy._select_limits(
            [{"policy_id": "bad", "enabled": True, "match_expr": expr,
              "max_teams_per_user": -3, "max_teammates_per_team": "junk"}],
            OwnerIdentity(user_id="u1"),
        )
        assert limits.policy_id == "bad"
        assert limits.max_teams_per_user == 1
        assert limits.max_teammates_per_team == 1

    @staticmethod
    @pytest.mark.parametrize("value", [0, -5, None, float("inf"), float("-inf"), float("nan")])
    def test_org_limit_value_normalizes_legacy_zero(value) -> None:
        assert team_quota_selection.org_limit_value({"max_teams_per_org": value}) == INT32_MAX
        assert team_quota_selection.org_limit_value({}) == INT32_MAX

    @staticmethod
    def test_org_limit_value_keeps_positive_and_clamps_overflow() -> None:
        assert team_quota_selection.org_limit_value({"max_teams_per_org": 12}) == 12
        assert team_quota_selection.org_limit_value({"max_teams_per_org": 2_000_000_000}) == 2_000_000_000
        assert team_quota_selection.org_limit_value({"max_teams_per_org": 999_999_999_999}) == INT32_MAX

    @staticmethod
    def test_select_limits_normalizes_legacy_zero_row(monkeypatch) -> None:
        monkeypatch.setattr(team_quota_selection, "matches", lambda _expr, _ident: True)
        limits = quota_policy._select_limits(
            [
                {
                    "policy_id": "legacy",
                    "enabled": True,
                    "match_expr": "user_id == 'u1'",
                    "max_teams_per_user": 0,
                    "max_teammates_per_team": 0,
                    "max_teams_per_org": 0,
                }
            ],
            OwnerIdentity(user_id="u1", group_id="g1", bot_id="b1"),
        )
        assert limits.max_teams_per_user == INT32_MAX
        assert limits.max_teammates_per_team == INT32_MAX
        assert limits.max_teams_per_org == INT32_MAX

    @staticmethod
    def test_select_org_limit_normalizes_legacy_zero(monkeypatch) -> None:
        monkeypatch.setattr(team_quota_selection, "matches", lambda _expr, _ident: True)
        limit, default, found = team_quota_selection.select_org_limit(
            [{"enabled": True, "match_expr": "group_id == 'g1'", "max_teams_per_org": 0}],
            "g1",
        )
        # 显式组织级 0（旧「不限制」）按 found 处理且归一为 INT32_MAX，
        # 不被用户策略 Z 回落收紧。
        assert found is True
        assert limit == INT32_MAX
        assert default == INT32_MAX

    @staticmethod
    def test_no_policy_returns_unlimited_defaults() -> None:
        limits = quota_policy._select_limits([], OwnerIdentity(user_id="u1"))
        assert limits.max_teams_per_user == INT32_MAX
        assert limits.max_teammates_per_team == INT32_MAX
        assert limits.max_teams_per_org == INT32_MAX


class TestWriteValidation:
    """Q-V-02：upsert 写时校验，落库值域恒为 [1, INT32_MAX]。

    X/Y 仅接受 [1, INT32_MAX]（0 拒绝）；Z 保留旧 0 别名，归一为 INT32_MAX。
    """

    @staticmethod
    @pytest.mark.parametrize("key", ["max_teams_per_user", "max_teammates_per_team", "max_teams_per_org"])
    @pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
    def test_upsert_policy_rejects_non_finite_limits(tmp_path, key, value) -> None:
        store = TeamQuotaPolicyStore(sqlite_path=tmp_path / "quota.db")
        try:
            with pytest.raises(ValueError, match=key):
                store.upsert_policy({"policy_id": "p-invalid", key: value})
            assert store.list_policies() == []
        finally:
            if store._conn is not None:
                store._conn.close()

    @staticmethod
    def test_upsert_policy_rejects_zero_for_user_limit(store) -> None:
        with pytest.raises(ValueError, match="max_teams_per_user"):
            store.upsert_policy({"policy_id": "p-zero", "max_teams_per_user": 0})
        assert store.list_policies() == []

    @staticmethod
    def test_upsert_policy_rejects_zero_for_teammate_limit(store) -> None:
        with pytest.raises(ValueError, match="max_teammates_per_team"):
            store.upsert_policy(
                {
                    "policy_id": "p-zero",
                    "max_teams_per_user": 5,
                    "max_teammates_per_team": 0,
                }
            )
        assert store.list_policies() == []

    @staticmethod
    def test_upsert_policy_rejects_out_of_range_limits(store) -> None:
        with pytest.raises(ValueError, match="max_teams_per_user"):
            store.upsert_policy({"policy_id": "p-neg", "max_teams_per_user": -1})
        with pytest.raises(ValueError, match="max_teammates_per_team"):
            store.upsert_policy({"policy_id": "p-overflow", "max_teammates_per_team": INT32_MAX + 1})
        assert store.list_policies() == []

    @staticmethod
    def test_upsert_policy_normalizes_org_zero_only(store) -> None:
        # Z 保留旧 0（不限制）别名：归一为 INT32_MAX；X/Y 按提交值落库。
        row = store.upsert_policy(
            {
                "policy_id": "p-zero",
                "max_teams_per_user": 5,
                "max_teammates_per_team": 7,
                "max_teams_per_org": 0,
            }
        )
        assert row["max_teams_per_user"] == 5
        assert row["max_teammates_per_team"] == 7
        assert row["max_teams_per_org"] == INT32_MAX
        stored = {r["policy_id"]: r for r in store.list_policies()}["p-zero"]
        assert stored["max_teams_per_user"] == 5
        assert stored["max_teammates_per_team"] == 7
        assert stored["max_teams_per_org"] == INT32_MAX

    @staticmethod
    def test_upsert_policy_defaults_to_unlimited_when_missing(store) -> None:
        row = store.upsert_policy({"policy_id": "p-min"})
        assert row["max_teams_per_user"] == INT32_MAX
        assert row["max_teammates_per_team"] == INT32_MAX
        assert row["max_teams_per_org"] == INT32_MAX

    @staticmethod
    def test_upsert_policy_accepts_values_above_1000(store) -> None:
        row = store.upsert_policy(
            {
                "policy_id": "p-big",
                "max_teams_per_user": 1001,
                "max_teammates_per_team": 2_000_000_000,
                "max_teams_per_org": 1_500_000_000,
            }
        )
        assert row["max_teams_per_user"] == 1001
        assert row["max_teammates_per_team"] == 2_000_000_000
        assert row["max_teams_per_org"] == 1_500_000_000

    @staticmethod
    def test_coerce_org_limit_rejects_out_of_range() -> None:
        with pytest.raises(ValueError):
            quota_policy._coerce_org_limit({"max_teams_per_org": -1})
        with pytest.raises(ValueError):
            quota_policy._coerce_org_limit({"max_teams_per_org": INT32_MAX + 1})


class TestLegacyRowCompatibility:
    """Q-V-03（SQLite 落库层）：直接写入的旧 0 行经读取归一为不限制。"""

    @staticmethod
    def test_legacy_zero_row_reads_unlimited(tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(team_quota_selection, "matches", lambda *_: True)
        store = TeamQuotaPolicyStore(sqlite_path=tmp_path / "quota.db")
        conn = store._sqlite()
        try:
            conn.execute(
                "INSERT INTO team_quota_policy ("
                "policy_id, policy_name, match_expr, priority, "
                "max_teams_per_user, max_teammates_per_team, max_teams_per_org, "
                "enabled, source, created_at, updated_at"
                ") VALUES ("
                "'legacy', '', '[]', 0, 0, 0, 0, 1, 'manual', 't', 't'"
                ")"
            )
            rows = store.list_policies()
            assert len(rows) == 1
            assert rows[0]["policy_id"] == "legacy"
            for key in ("max_teams_per_user", "max_teammates_per_team", "max_teams_per_org"):
                assert rows[0][key] == 0
            limits = store.resolve_limits(OwnerIdentity(user_id="u1", group_id="g1", bot_id="b1"))
            assert limits.policy_id == "legacy"
            assert limits.max_teams_per_user == INT32_MAX
            assert limits.max_teammates_per_team == INT32_MAX
            assert limits.max_teams_per_org == INT32_MAX
        finally:
            conn.close()


class TestNoPolicyDefaults:
    """Q-V-04：无策略集群默认全不限制（D-02 行为变化）。"""

    @staticmethod
    def test_resolve_limits_empty_store_returns_unlimited(monkeypatch, store) -> None:
        monkeypatch.setattr(
            TeamQuotaPolicyStore, "_quota_config", staticmethod(lambda: {})
        )
        limits = store.resolve_limits(OwnerIdentity(user_id="u1", group_id="g1", bot_id="b1"))
        assert limits.max_teams_per_user == INT32_MAX
        assert limits.max_teammates_per_team == INT32_MAX
        assert limits.max_teams_per_org == INT32_MAX

    @staticmethod
    @pytest.mark.parametrize("value, expected", [(7, 7), (INT32_MAX + 1, INT32_MAX), (-3, 1), ("junk", 1), (float("inf"), 1)])
    def test_empty_store_normalizes_config_limit(monkeypatch, store, value, expected) -> None:
        monkeypatch.setattr(TeamQuotaPolicyStore, "_quota_config", staticmethod(lambda: {"team": {"max_teammates": value}}))
        limits = store.resolve_limits(OwnerIdentity(user_id="u1"))
        assert limits.max_teammates_per_team == expected
