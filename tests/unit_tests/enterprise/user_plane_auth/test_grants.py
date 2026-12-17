# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""读 Manager 库视图的数据来源：在临时 SQLite 库上建视图，验证查询条件和故障归类。"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen_runtime.foundation.db.mysql_handler import MySQLHandler
from openjiuwen_runtime.foundation.db.postgresql_handler import PostgreSQLHandler
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler
from sqlalchemy import text

from agent_gateway.enterprise.user_plane_auth.grants import (
    GrantRow,
    GrantsUnavailable,
    ManagerDbGrantSource,
    create_manager_handler,
)
from agent_gateway.enterprise.user_plane_auth.settings import UserPlaneSettings

_ROWS = [
    ("cluster-a", "user", "u-alice", "allow", 1, None),
    ("cluster-a", "org", "org-a", "allow", 1, "2030-01-01T00:00:00"),
    ("cluster-a", "org", "org-b", "deny", 1, None),
    ("cluster-a", "user", "u-bob", "allow", 1, None),
    ("cluster-b", "user", "u-alice", "allow", 1, None),
]


@pytest.fixture
async def manager_db(tmp_path):
    handler = SQLiteHandler((tmp_path / "manager.db").as_posix())
    await handler.connect()
    async with handler.engine.begin() as connection:
        await connection.execute(text(
            "CREATE TABLE instance_grant (cluster_id TEXT, subject_type TEXT, subject_id TEXT, "
            "login_policy TEXT, enabled INTEGER, expires_at TEXT)"
        ))
        await connection.execute(text(
            "CREATE VIEW user_access_instance_grant AS SELECT cluster_id, subject_type, subject_id, "
            "login_policy, enabled, expires_at FROM instance_grant"
        ))
        await connection.execute(
            text("INSERT INTO instance_grant VALUES (:a, :b, :c, :d, :e, :f)"),
            [dict(zip("abcdef", row)) for row in _ROWS],
        )
    try:
        yield handler
    finally:
        await handler.disconnect()


def _source(handler, instance_id="cluster-a"):
    async def read_instance() -> str:
        return instance_id

    settings = UserPlaneSettings(manager_db_query_timeout_s=5)
    return ManagerDbGrantSource(settings, handler=handler, instance_id=read_instance)


class TestImports:

    def test_the_package_imports_without_the_runtime_foundation(self):
        """启动时会导入本包做配置校验；没有启用用户面认证的部署可以不安装 openjiuwen_runtime"""
        probe = textwrap.dedent(
            """
            import sys
            sys.modules["openjiuwen_runtime"] = None
            import agent_gateway.enterprise.user_plane_auth
            from agent_gateway.enterprise.user_plane_auth import grants, settings
            assert callable(settings.get_user_plane_settings)
            assert callable(grants.create_manager_handler)
            print("imported")
            """
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=Path(__file__).resolve().parents[4],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().endswith("imported")


class TestQuery:

    @pytest.mark.asyncio
    async def test_returns_the_users_rows_and_the_rows_of_the_given_orgs(self, manager_db):
        rows = await _source(manager_db).active_grants("u-alice", ["org-a", "org-b", "org-zz"])
        assert sorted((row.subject_type, row.subject_id) for row in rows) == [
            ("org", "org-a"), ("org", "org-b"), ("user", "u-alice"),
        ]

    @pytest.mark.asyncio
    async def test_other_instances_are_excluded(self, manager_db):
        rows = await _source(manager_db, instance_id="cluster-b").active_grants("u-alice", ["org-a"])
        assert [(row.subject_type, row.subject_id) for row in rows] == [("user", "u-alice")]

    @pytest.mark.asyncio
    async def test_no_orgs_means_only_the_users_own_rows(self, manager_db):
        rows = await _source(manager_db).active_grants("u-alice", {})
        assert [(row.subject_type, row.subject_id) for row in rows] == [("user", "u-alice")]

    @pytest.mark.asyncio
    async def test_row_values_keep_the_database_representation(self, manager_db):
        rows = await _source(manager_db).active_grants("u-alice", ["org-a", "org-b"])
        by_subject = {(row.subject_type, row.subject_id): row for row in rows}
        assert by_subject[("user", "u-alice")].enabled == 1
        assert by_subject[("user", "u-alice")].expires_at is None
        assert by_subject[("org", "org-a")].expires_at == "2030-01-01T00:00:00"
        assert by_subject[("org", "org-b")].login_policy == "deny"

    @pytest.mark.asyncio
    async def test_connection_is_reused_across_queries(self, manager_db):
        source = _source(manager_db)
        await source.active_grants("u-alice", [])
        await source.active_grants("u-bob", [])
        assert source._handler is manager_db


# 查询返回的一行，形状与真实驱动给出的映射相同。
_ROW = {"subject_type": "user", "subject_id": "u-alice", "login_policy": "allow", "enabled": 1, "expires_at": None}


class _FakeResult:
    def __init__(self, connection):
        self._connection = connection

    def mappings(self):
        return self

    def all(self):
        self._connection.fetch_state.append("open" if self._connection.open else "closed")
        return list(self._connection.rows)


class _FakeConnection:
    """记录取行发生在连接关闭之前还是之后。"""

    def __init__(self, rows):
        self.rows = rows
        self.open = False
        self.fetch_state = []

    async def __aenter__(self):
        self.open = True
        return self

    async def __aexit__(self, *exc):
        self.open = False
        return False

    async def execute(self, statement):
        return _FakeResult(self)


class _FakeHandler:
    """``connect`` 之后才有可用的引擎，与真实句柄的顺序相同。"""

    def __init__(self, connection):
        self._connection = connection
        self.engine = None
        self.calls = []

    async def connect(self):
        self.calls.append("connect")
        self.engine = SimpleNamespace(connect=lambda: self._connection)

    async def init_database(self):
        self.calls.append("init_database")


class TestFailures:

    @pytest.mark.asyncio
    async def test_missing_instance_identity(self, manager_db):
        with pytest.raises(GrantsUnavailable):
            await _source(manager_db, instance_id="").active_grants("u-alice", [])

    @pytest.mark.asyncio
    async def test_missing_view(self, manager_db):
        async with manager_db.engine.begin() as connection:
            await connection.execute(text("DROP VIEW user_access_instance_grant"))
        with pytest.raises(GrantsUnavailable):
            await _source(manager_db).active_grants("u-alice", [])

    @pytest.mark.asyncio
    async def test_connect_failure(self, tmp_path):
        class _Broken:
            async def connect(self):
                raise OSError("refused")

        settings = UserPlaneSettings()
        source = ManagerDbGrantSource(settings, handler=_Broken(), instance_id=lambda: "cluster-a")
        with pytest.raises(GrantsUnavailable):
            await source.active_grants("u-alice", [])

    @pytest.mark.asyncio
    async def test_rows_are_read_before_the_connection_is_returned(self):
        connection = _FakeConnection(rows=[_ROW])

        rows = await ManagerDbGrantSource(
            UserPlaneSettings(), handler=_FakeHandler(connection), instance_id=lambda: "cluster-a"
        ).active_grants("u-alice", [])

        assert rows == [GrantRow("user", "u-alice", "allow", 1, None)]
        assert connection.fetch_state == ["open"]

    @pytest.mark.asyncio
    async def test_a_query_that_exceeds_the_timeout_is_unavailable(self):
        class _SlowConnection(_FakeConnection):
            async def execute(self, statement):
                await asyncio.sleep(1)
                return await super().execute(statement)

        source = ManagerDbGrantSource(
            UserPlaneSettings(manager_db_query_timeout_s=0.05),
            handler=_FakeHandler(_SlowConnection(rows=[])),
            instance_id=lambda: "cluster-a",
        )
        with pytest.raises(GrantsUnavailable):
            await source.active_grants("u-alice", [])

    @pytest.mark.asyncio
    async def test_a_handler_without_an_engine_after_connecting_is_unavailable(self):
        class _NoEngine:
            async def connect(self):
                return None

        source = ManagerDbGrantSource(
            UserPlaneSettings(), handler=_NoEngine(), instance_id=lambda: "cluster-a"
        )
        with pytest.raises(GrantsUnavailable):
            await source.active_grants("u-alice", [])

    @pytest.mark.asyncio
    async def test_connecting_does_not_initialize_the_database(self):
        """Manager 库由 Manager 管理，这里用只读账号读取，不能执行建库、建 schema 的步骤。"""
        handler = _FakeHandler(_FakeConnection(rows=[]))
        source = ManagerDbGrantSource(
            UserPlaneSettings(), handler=handler, instance_id=lambda: "cluster-a"
        )

        await source.active_grants("u-alice", [])

        assert handler.calls == ["connect"]

    @pytest.mark.asyncio
    async def test_close_failure_is_not_raised(self):
        class _Broken:
            async def disconnect(self):
                raise OSError("already closed")

        await ManagerDbGrantSource(UserPlaneSettings(), handler=_Broken()).aclose()


class TestHandlerCreation:

    def test_unsupported_type(self):
        with pytest.raises(GrantsUnavailable):
            create_manager_handler(UserPlaneSettings())

    def test_mysql(self):
        handler = create_manager_handler(UserPlaneSettings(
            manager_db_type="mariadb",
            manager_db_host="manager-db.internal",
            manager_db_port=3306,
            manager_db_user="reader",
            manager_db_password="secret",
            manager_db_name="manager",
        ))
        assert isinstance(handler, MySQLHandler)
        assert handler.database == "manager"
        assert handler.port == 3306

    def test_postgresql_keeps_the_schema(self):
        handler = create_manager_handler(UserPlaneSettings(
            manager_db_type="postgresql",
            manager_db_host="manager-db.internal",
            manager_db_port=5432,
            manager_db_user="reader",
            manager_db_password="secret",
            manager_db_name="manager",
            manager_pg_schema="test",
        ))
        assert isinstance(handler, PostgreSQLHandler)
        assert handler.schema == "test"
        assert handler.connect_args == {"server_settings": {"search_path": "test"}}
