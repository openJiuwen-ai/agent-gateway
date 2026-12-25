# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Release quota bounds, defaults and legacy organization-row compatibility."""

import sqlite3
from contextlib import closing

import pytest
from pydantic import ValidationError

from agent_gateway.enterprise.team import quota_policy as execution
from agent_gateway.enterprise.config.manager_config.core.quota import team_quota as management
from agent_gateway.enterprise.config.manager_config.schemas.quota_schemas import TeamQuotaPolicyUpsertRequest

INT32_MAX = execution.INT32_MAX
FIELDS = ("max_teams_per_user", "max_teammates_per_team", "max_teams_per_org")


@pytest.fixture
def store(tmp_path):
    instance = execution.TeamQuotaPolicyStore(sqlite_path=tmp_path / "quota.db")
    try:
        yield instance
    finally:
        if instance._conn is not None:
            instance._conn.close()


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("value", [1, 1001, INT32_MAX])
def test_schema_accepts_bounds(field, value):
    req = TeamQuotaPolicyUpsertRequest(policy_id="p", **{field: value})
    assert getattr(req, field) == value


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("value", [-1, INT32_MAX + 1])
def test_schema_rejects_out_of_range(field, value):
    with pytest.raises(ValidationError):
        TeamQuotaPolicyUpsertRequest(policy_id="p", **{field: value})


@pytest.mark.parametrize("field", FIELDS[:2])
@pytest.mark.parametrize("value", [0, -1, INT32_MAX + 1])
def test_invalid_value_rejected_before_write(store, field, value):
    with pytest.raises(ValidationError):
        TeamQuotaPolicyUpsertRequest(policy_id="p", **{field: value})
    with pytest.raises(ValueError, match=field):
        store.upsert_policy({"policy_id": "p", field: value})
    assert store.list_policies() == []


def test_defaults_and_write_readback(store):
    req = TeamQuotaPolicyUpsertRequest(policy_id="p")
    assert [getattr(req, f) for f in FIELDS] == [INT32_MAX] * 3
    assert TeamQuotaPolicyUpsertRequest(policy_id="p", max_teams_per_org=0).max_teams_per_org == INT32_MAX
    row = store.upsert_policy({"policy_id": "p"})
    assert [row[f] for f in FIELDS] == [INT32_MAX] * 3
    row = store.upsert_policy({"policy_id": "p", "max_teams_per_user": 1,
                               "max_teammates_per_team": INT32_MAX, "max_teams_per_org": 0})
    assert [row[f] for f in FIELDS] == [1, INT32_MAX, INT32_MAX]


@pytest.mark.parametrize("plane", [execution, management])
def test_empty_and_legacy_explicit_policies(plane, monkeypatch):
    monkeypatch.setattr(plane, "matches", lambda *_: True)
    identity = plane.OwnerIdentity(user_id="u", group_id="g", bot_id="b")
    limits = plane._select_limits([], identity)
    assert [limits.max_teams_per_user, limits.max_teammates_per_team] == [INT32_MAX] * 2
    assert plane._select_org_limit([], "g") == (INT32_MAX, INT32_MAX)
    rows = [{"enabled": True, "match_expr": [], "max_teams_per_user": 3,
             "max_teammates_per_team": 7, "max_teams_per_org": 0}]
    limits = plane._select_limits(rows, identity)
    assert [limits.max_teams_per_user, limits.max_teammates_per_team] == [3, 7]
    assert plane._select_org_limit(rows, "g") == (INT32_MAX, INT32_MAX)
    rows[0]["max_teams_per_org"] = INT32_MAX
    assert plane._select_org_limit(rows, "g") == (INT32_MAX, INT32_MAX)


@pytest.mark.parametrize("has_org_column", [True, False])
def test_existing_database_keeps_explicit_limits(tmp_path, has_org_column, monkeypatch):
    monkeypatch.setattr(execution, "matches", lambda *_: True)
    path = tmp_path / "quota.db"
    schema = execution._SQLITE_SCHEMA.replace("DEFAULT 2147483647", "DEFAULT 5", 2)
    schema = schema.replace("max_teams_per_org INTEGER NOT NULL DEFAULT 2147483647,",
                            "max_teams_per_org INTEGER NOT NULL DEFAULT 0," if has_org_column else "")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(schema)
        conn.execute("INSERT INTO team_quota_policy "
                     "(policy_id, match_expr, max_teams_per_user, max_teammates_per_team, "
                     "enabled, created_at, updated_at) "
                     "VALUES ('legacy', '[]', 3, 7, 1, 't', 't')")
    store = execution.TeamQuotaPolicyStore(sqlite_path=path)
    try:
        rows = store.list_policies()
        assert len(rows) == 1
        assert rows[0]["policy_id"] == "legacy"
        assert [rows[0][field] for field in FIELDS] == [3, 7, 0]
        limits = store.resolve_limits(execution.OwnerIdentity(user_id="u", group_id="g"))
        assert limits.policy_id == "legacy"
        assert [limits.max_teams_per_user, limits.max_teammates_per_team, limits.max_teams_per_org] == [3, 7, INT32_MAX]
    finally:
        if store._conn is not None:
            store._conn.close()


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_non_finite_value_rejected_before_write(tmp_path, field, value):
    with pytest.raises(ValidationError):
        TeamQuotaPolicyUpsertRequest(policy_id="p", **{field: value})
    store = execution.TeamQuotaPolicyStore(sqlite_path=tmp_path / "quota.db")
    try:
        with pytest.raises(ValueError, match=field):
            store.upsert_policy({"policy_id": "p", field: value})
        assert store.list_policies() == []
    finally:
        if store._conn is not None:
            store._conn.close()


@pytest.mark.parametrize("plane", [execution, management])
@pytest.mark.parametrize("value", [-3, "junk", float("inf"), float("-inf"), float("nan")])
@pytest.mark.parametrize("unconditional", [True, False])
def test_corrupt_xy_read_fails_closed(plane, monkeypatch, caplog, value, unconditional):
    monkeypatch.setattr(plane, "matches", lambda *_: True)
    rows = [{"policy_id": "invalid", "enabled": True,
             "match_expr": [] if unconditional else "group_id == 'g'",
             **dict.fromkeys(FIELDS, value)}]
    limits = plane._select_limits(rows, plane.OwnerIdentity(user_id="u", group_id="g", bot_id="b"))
    assert limits.policy_id == "invalid"
    assert [limits.max_teams_per_user, limits.max_teammates_per_team] == [1, 1]
    assert "using 1" in caplog.text
    assert plane._select_org_limit(rows, "g") == (INT32_MAX, INT32_MAX)


@pytest.mark.parametrize("value", [None, "", 0])
def test_missing_and_legacy_zero_keep_default(value):
    assert execution._normalize_team_quota_limit(value, default=9) == 9


@pytest.mark.parametrize("plane", [execution, management])
def test_oversized_policy_xy_are_capped(plane, monkeypatch):
    monkeypatch.setattr(plane, "matches", lambda *_: True)
    rows = [{"enabled": True, "match_expr": [],
             "max_teams_per_user": INT32_MAX + 1, "max_teammates_per_team": INT32_MAX + 1}]
    limits = plane._select_limits(rows, plane.OwnerIdentity(user_id="u", group_id="g", bot_id="b"))
    assert [limits.max_teams_per_user, limits.max_teammates_per_team] == [INT32_MAX] * 2


@pytest.mark.parametrize("value, expected", [(7, 7), (INT32_MAX + 1, INT32_MAX), (-3, 1), ("junk", 1), (float("inf"), 1)])
def test_empty_store_normalizes_config_limit(monkeypatch, store, value, expected):
    monkeypatch.setattr(execution.TeamQuotaPolicyStore, "_quota_config",
                        staticmethod(lambda: {"team": {"max_teammates": value}}))
    limits = store.resolve_limits(execution.OwnerIdentity(user_id="u"))
    assert limits.max_teammates_per_team == expected
