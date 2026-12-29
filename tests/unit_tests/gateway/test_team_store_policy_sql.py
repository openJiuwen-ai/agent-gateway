# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared team-store SQL dialect and occupancy after a hold is released."""

from __future__ import annotations

import pytest

import agent_gateway.enterprise.db.team_store_actor as actor
from agent_gateway.enterprise.config.manager_config.core.quota.team_quota import (
    _row_occupies as manager_row_occupies,
)
from agent_gateway.enterprise.team.quota_policy import (
    _row_occupies as policy_row_occupies,
)


def test_upsert_policy_sql_uses_postgres_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(actor, "team_store_db_type", lambda: "postgres")
    sql = actor.upsert_policy_sql()
    assert "ON CONFLICT (policy_id) DO UPDATE" in sql
    assert "EXCLUDED.policy_name" in sql
    assert "CAST(:match_expr AS json)" in sql
    assert ":data" not in sql
    assert "ON DUPLICATE KEY" not in sql
    assert actor.policy_enabled_value(True) is True
    assert actor.policy_enabled_value(False) is False


def test_upsert_policy_sql_keeps_mysql_upsert(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(actor, "team_store_db_type", lambda: "mysql")
    sql = actor.upsert_policy_sql()
    assert "ON DUPLICATE KEY UPDATE" in sql
    assert "VALUES(policy_name)" in sql
    assert "CAST(" not in sql
    assert actor.policy_enabled_value(True) == 1
    assert actor.policy_enabled_value(False) == 0


def test_develop_mysql_names_stay_importable(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent_gateway.enterprise.db.team_mysql_actor as old
    from agent_gateway.enterprise.team.route_binding_mysql import MysqlTeamRouteBindingStore
    from agent_gateway.enterprise.team.route_binding_shared import SharedTeamRouteBindingStore

    monkeypatch.setattr(old, "_gateway_db_kind", lambda: "mysql")
    assert old.use_team_mysql() is True
    monkeypatch.setattr(old, "_gateway_db_kind", lambda: "postgresql")
    assert old.use_team_mysql() is False
    assert old.get_team_mysql_actor is old.get_team_store_actor
    assert old.TeamMysqlActor is old.TeamStoreActor
    assert MysqlTeamRouteBindingStore is SharedTeamRouteBindingStore


@pytest.mark.parametrize("occupies", [manager_row_occupies, policy_row_occupies])
def test_released_hold_does_not_occupy(occupies) -> None:
    now = 1_000.0
    assert occupies({"status": "released", "expires_at": None}, now) is False
    assert occupies({"status": "reserved", "expires_at": None}, now) is True
    assert occupies({"status": "committed", "expires_at": None}, now) is True
    assert occupies({"status": "reserved", "expires_at": now - 1}, now) is False


def test_upsert_swarmflow_policy_sql_uses_postgres_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(actor, "team_store_db_type", lambda: "postgres")
    sql = actor.upsert_swarmflow_policy_sql()
    assert "INSERT INTO team_swarmflow_policy" in sql
    assert "ON CONFLICT (policy_id) DO UPDATE" in sql
    assert "swarmflow=EXCLUDED.swarmflow" in sql
    assert "CAST(:swarmflow AS json)" in sql
    assert "ON DUPLICATE KEY" not in sql


def test_upsert_swarmflow_policy_sql_keeps_mysql_upsert(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(actor, "team_store_db_type", lambda: "mysql")
    sql = actor.upsert_swarmflow_policy_sql()
    assert "INSERT INTO team_swarmflow_policy" in sql
    assert "ON DUPLICATE KEY UPDATE" in sql
    assert "VALUES(swarmflow)" in sql
    assert "CAST(" not in sql


# 共享构造器按列顺序生成语句，这里逐字节钉住两种方言 x 两张表的完整 SQL：
# 列顺序、JSON cast 与冲突分支的赋值列表都是团队库的写入契约。
_POSTGRES_QUOTA_SQL = (
    "INSERT INTO team_quota_policy (policy_id, policy_name, policy_desc, match_expr, "
    "priority, max_teams_per_user, max_teammates_per_team, max_teams_per_org, enabled, "
    "source, created_at, created_by, updated_at, updated_by) VALUES (:policy_id, "
    ":policy_name, :policy_desc, CAST(:match_expr AS json), :priority, "
    ":max_teams_per_user, :max_teammates_per_team, :max_teams_per_org, :enabled, :source, "
    ":created_at, :created_by, :updated_at, :updated_by) "
    "ON CONFLICT (policy_id) DO UPDATE SET policy_name=EXCLUDED.policy_name, "
    "policy_desc=EXCLUDED.policy_desc, match_expr=EXCLUDED.match_expr, "
    "priority=EXCLUDED.priority, max_teams_per_user=EXCLUDED.max_teams_per_user, "
    "max_teammates_per_team=EXCLUDED.max_teammates_per_team, "
    "max_teams_per_org=EXCLUDED.max_teams_per_org, enabled=EXCLUDED.enabled, "
    "source=EXCLUDED.source, updated_at=EXCLUDED.updated_at, updated_by=EXCLUDED.updated_by"
)

_MYSQL_QUOTA_SQL = (
    "INSERT INTO team_quota_policy (policy_id, policy_name, policy_desc, match_expr, "
    "priority, max_teams_per_user, max_teammates_per_team, max_teams_per_org, enabled, "
    "source, created_at, created_by, updated_at, updated_by) VALUES (:policy_id, "
    ":policy_name, :policy_desc, :match_expr, :priority, :max_teams_per_user, "
    ":max_teammates_per_team, :max_teams_per_org, :enabled, :source, :created_at, "
    ":created_by, :updated_at, :updated_by) "
    "ON DUPLICATE KEY UPDATE policy_name=VALUES(policy_name), "
    "policy_desc=VALUES(policy_desc), match_expr=VALUES(match_expr), "
    "priority=VALUES(priority), max_teams_per_user=VALUES(max_teams_per_user), "
    "max_teammates_per_team=VALUES(max_teammates_per_team), "
    "max_teams_per_org=VALUES(max_teams_per_org), enabled=VALUES(enabled), "
    "source=VALUES(source), updated_at=VALUES(updated_at), updated_by=VALUES(updated_by)"
)

_POSTGRES_SWARMFLOW_SQL = (
    "INSERT INTO team_swarmflow_policy (policy_id, policy_name, policy_desc, match_expr, "
    "priority, swarmflow, enabled, source, created_at, created_by, updated_at, updated_by) "
    "VALUES (:policy_id, :policy_name, :policy_desc, CAST(:match_expr AS json), :priority, "
    "CAST(:swarmflow AS json), :enabled, :source, :created_at, :created_by, :updated_at, "
    ":updated_by) ON CONFLICT (policy_id) DO UPDATE SET policy_name=EXCLUDED.policy_name, "
    "policy_desc=EXCLUDED.policy_desc, match_expr=EXCLUDED.match_expr, "
    "priority=EXCLUDED.priority, swarmflow=EXCLUDED.swarmflow, enabled=EXCLUDED.enabled, "
    "source=EXCLUDED.source, updated_at=EXCLUDED.updated_at, updated_by=EXCLUDED.updated_by"
)

_MYSQL_SWARMFLOW_SQL = (
    "INSERT INTO team_swarmflow_policy (policy_id, policy_name, policy_desc, match_expr, "
    "priority, swarmflow, enabled, source, created_at, created_by, updated_at, updated_by) "
    "VALUES (:policy_id, :policy_name, :policy_desc, :match_expr, :priority, :swarmflow, "
    ":enabled, :source, :created_at, :created_by, :updated_at, :updated_by) "
    "ON DUPLICATE KEY UPDATE policy_name=VALUES(policy_name), "
    "policy_desc=VALUES(policy_desc), match_expr=VALUES(match_expr), "
    "priority=VALUES(priority), swarmflow=VALUES(swarmflow), enabled=VALUES(enabled), "
    "source=VALUES(source), updated_at=VALUES(updated_at), updated_by=VALUES(updated_by)"
)


@pytest.mark.parametrize(
    "kind,builder,expected",
    [
        pytest.param(
            "postgres", "upsert_policy_sql", _POSTGRES_QUOTA_SQL, id="postgres-quota"
        ),
        pytest.param(
            "mysql", "upsert_policy_sql", _MYSQL_QUOTA_SQL, id="mysql-quota"
        ),
        pytest.param(
            "postgres",
            "upsert_swarmflow_policy_sql",
            _POSTGRES_SWARMFLOW_SQL,
            id="postgres-swarmflow",
        ),
        pytest.param(
            "mysql",
            "upsert_swarmflow_policy_sql",
            _MYSQL_SWARMFLOW_SQL,
            id="mysql-swarmflow",
        ),
    ],
)
def test_policy_upsert_sql_is_pinned(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    builder: str,
    expected: str,
) -> None:
    monkeypatch.setattr(actor, "team_store_db_type", lambda: kind)
    assert getattr(actor, builder)() == expected
