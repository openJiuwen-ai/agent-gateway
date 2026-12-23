# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""团队策略语句在共享团队库连接线程上的执行骨架（team_quota / team_swarmflow 共用）。"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest
from sqlalchemy.exc import DataError

import agent_gateway.enterprise.db.team_store_actor as team_store_actor
from agent_gateway.enterprise.config.manager_config.core.quota import team_quota, team_swarmflow


class _Conn:
    """记录 execute 调用，可在连接线程上抛出指定异常。"""

    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.executed: list[tuple[Any, dict[str, Any], int]] = []

    async def execute(self, statement: Any, params: Any) -> None:
        self.executed.append((statement, dict(params), threading.get_ident()))
        if self.error is not None:
            raise self.error


class _Begin:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _Conn:
        return self._conn

    async def __aexit__(self, *exc_info: Any) -> bool:
        return False


class _Engine:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn
        self.begun = 0

    def begin(self) -> _Begin:
        self.begun += 1
        return _Begin(self._conn)


class _Handler:
    def __init__(self, engine: _Engine) -> None:
        self._engine = engine

    def get_engine(self) -> _Engine:
        return self._engine


class _Actor:
    """在独立线程上执行协程，模拟团队库 actor 的连接线程。"""

    def __init__(self, conn: _Conn) -> None:
        self.conn = conn
        self.engine = _Engine(conn)
        self.handler = _Handler(self.engine)
        self.calls = 0
        self.call_threads: list[int] = []

    def call(self, coro_fn) -> Any:
        self.calls += 1
        self.call_threads.append(threading.get_ident())
        box: dict[str, Any] = {}

        def _runner() -> None:
            try:
                box["value"] = asyncio.run(coro_fn())
            except BaseException as exc:  # noqa: BLE001 - 原样回传给调用线程
                box["error"] = exc

        thread = threading.Thread(target=_runner)
        thread.start()
        thread.join()
        if "error" in box:
            raise box["error"]
        return box["value"]


_SERVICES = (
    (team_quota, team_quota.TeamQuotaPolicyService, "team_quota_policy"),
    (team_swarmflow, team_swarmflow.TeamSwarmflowPolicyService, "team_swarmflow_policy"),
)


def _install(monkeypatch: pytest.MonkeyPatch, module: Any, actor: _Actor) -> None:
    monkeypatch.setattr(module, "_require_mysql", lambda: actor)
    monkeypatch.setattr(team_store_actor, "team_store_db_type", lambda: "mysql")


@pytest.mark.parametrize(("module", "service", "table"), _SERVICES)
def test_delete_runs_one_statement_on_the_store_thread(monkeypatch, module, service, table) -> None:
    conn = _Conn()
    actor = _Actor(conn)
    _install(monkeypatch, module, actor)

    asyncio.run(service().delete("  policy-1  "))

    assert actor.calls == 1
    assert actor.call_threads == [threading.get_ident()]
    assert actor.engine.begun == 1
    assert len(conn.executed) == 1
    statement, params, thread_ident = conn.executed[0]
    assert statement is module._DELETE_POLICY_SQL
    assert str(statement) == f"DELETE FROM {table} WHERE policy_id = :pid"
    assert params == {"pid": "policy-1"}
    # 语句必须落在 actor 的连接线程上，而不是调用方线程。
    assert thread_ident != threading.get_ident()


@pytest.mark.parametrize(("module", "service", "table"), _SERVICES)
@pytest.mark.parametrize("policy_id", ["", "   ", None])
def test_delete_rejects_blank_policy_id_without_touching_the_store(
        monkeypatch, module, service, table, policy_id,
) -> None:
    conn = _Conn()
    actor = _Actor(conn)
    _install(monkeypatch, module, actor)

    with pytest.raises(ValueError, match="policy_id is required"):
        asyncio.run(service().delete(policy_id))

    assert actor.calls == 0
    assert conn.executed == []


@pytest.mark.parametrize(("module", "service", "table"), _SERVICES)
def test_upsert_executes_the_service_statement_with_its_row(monkeypatch, module, service, table) -> None:
    conn = _Conn()
    actor = _Actor(conn)
    _install(monkeypatch, module, actor)

    row = asyncio.run(service().upsert({"policy_id": "policy-1", "priority": 3, "enabled": True}))

    assert actor.calls == 1
    assert actor.engine.begun == 1
    assert len(conn.executed) == 1
    statement, params, thread_ident = conn.executed[0]
    sql = str(statement)
    assert sql.startswith(f"INSERT INTO {table} (")
    assert "ON DUPLICATE KEY UPDATE" in sql
    assert params["policy_id"] == "policy-1"
    assert params["priority"] == 3
    assert thread_ident != threading.get_ident()
    assert row["policy_id"] == "policy-1"
    assert row["priority"] == 3


def test_team_quota_upsert_converts_data_error_but_swarmflow_propagates(monkeypatch) -> None:
    error = DataError("out of range", "INSERT INTO policy", {}, ValueError("orig"))

    quota_actor = _Actor(_Conn(error))
    _install(monkeypatch, team_quota, quota_actor)
    with pytest.raises(ValueError, match="field out of MySQL INT range") as excinfo:
        asyncio.run(team_quota.TeamQuotaPolicyService().upsert({"policy_id": "policy-1"}))
    assert "DataError" in str(excinfo.value)
    assert quota_actor.calls == 1

    swarmflow_actor = _Actor(_Conn(error))
    _install(monkeypatch, team_swarmflow, swarmflow_actor)
    with pytest.raises(DataError):
        asyncio.run(team_swarmflow.TeamSwarmflowPolicyService().upsert({"policy_id": "policy-1"}))
    assert swarmflow_actor.calls == 1
