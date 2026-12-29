# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Backend selection, readiness and WebChannel injection for AG-UI."""

import sys
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.protocol.ag_ui.http import RUN_PATH
from agent_gateway.channel_manager.protocol.ag_ui.store import AGUIError, SqliteThreadStore, ThreadKey, ThreadStore
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.storage.errors import StorageUnavailableError
from agent_gateway.storage_assembly import ag_ui
from tests.unit_tests.gateway.test_ag_ui import body, client


@pytest.fixture(autouse=True)
def isolated_edition(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_CONFIG_URL", "off")
    for name in ("JIUWENSWARM_EDITION", "DEPLOYMENT_MODE", "GATEWAY_REPLICAS"):
        monkeypatch.delenv(name, raising=False)


async def test_personal_reopens_legacy_file_without_enterprise_dependencies(monkeypatch, tmp_path):
    monkeypatch.setattr(ag_ui, "get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setenv("GATEWAY_DB_TYPE", "postgresql")
    monkeypatch.setenv("DEPLOYMENT_MODE", "active-standby")
    monkeypatch.setenv("GATEWAY_REPLICAS", "2")
    for name in ("agent_gateway.enterprise.db.database", "openjiuwen_runtime.foundation.db.utils",
                 "agent_gateway.extensions.redis.redis_runtime",
                 "agent_gateway.channel_manager.protocol.ag_ui.db_store"):
        monkeypatch.setitem(sys.modules, name, None)

    legacy = ThreadStore(tmp_path / "agent" / ".checkpoint" / "ag_ui.sqlite3")
    data = legacy.claim("alice", "thread", "old")
    data["session_id"] = "bound"
    legacy.save("alice", "thread", data, release=True)
    store = await ag_ui.build_ag_ui_store()
    snapshot, owner = await store.load(ThreadKey("alice", "thread"))
    assert owner is None and snapshot["session_id"] == "bound"
    assert snapshot["create_token"] == data["create_token"]


@pytest.fixture
def enterprise(monkeypatch):
    pytest.importorskip("openjiuwen_runtime.foundation.db")
    from agent_gateway.channel_manager.protocol.ag_ui import db_store
    from agent_gateway.enterprise.db.database import Database

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr("agent_gateway.extensions.redis.redis_runtime.get_declared_deployment_mode",
                        lambda: "standalone")
    database = Mock()
    database.settings.gateway_db_type = "sqlite"
    database.ensure_ready = AsyncMock(return_value=Mock())
    monkeypatch.setattr(Database, "_current", database)
    factory = Mock(return_value=AsyncMock())
    monkeypatch.setattr(db_store, "DbThreadStore", factory)
    return database, factory


@pytest.mark.parametrize("filename", [None, "override.sqlite3"])
async def test_enterprise_single_node_sqlite(enterprise, monkeypatch, filename, tmp_path):
    monkeypatch.setattr(ag_ui, "get_user_workspace_dir", lambda: tmp_path)
    store = await ag_ui.build_ag_ui_store(tmp_path / filename if filename else None)
    assert isinstance(store, SqliteThreadStore)
    await store.claim(ThreadKey("alice", "thread"), "run")
    assert (tmp_path / (filename or "agent/.checkpoint/ag_ui.sqlite3")).is_file()
    enterprise[0].ensure_ready.assert_not_awaited()


@pytest.mark.parametrize("mode, replicas", [
    ("distributed", None), ("distributed", "1"),
    ("active-standby", None), ("active-standby", "1"),
    ("standalone", "2"),
])
async def test_shared_mode_never_falls_back_to_sqlite(enterprise, monkeypatch, mode, replicas, tmp_path):
    monkeypatch.setenv("DEPLOYMENT_MODE", mode)
    if replicas:
        monkeypatch.setenv("GATEWAY_REPLICAS", replicas)
    path = tmp_path / "override.sqlite3"
    with pytest.raises(StorageUnavailableError, match="shared GATEWAY_DB_TYPE"):
        await ag_ui.build_ag_ui_store(path)
    assert not path.exists()
    enterprise[0].ensure_ready.assert_not_awaited()


@pytest.mark.parametrize("replicas", ["0", "invalid"])
async def test_invalid_replica_count_prevents_startup(enterprise, monkeypatch, replicas):
    monkeypatch.setenv("GATEWAY_REPLICAS", replicas)
    with pytest.raises(StorageUnavailableError, match="invalid GATEWAY_REPLICAS"):
        await ag_ui.build_ag_ui_store()
    enterprise[0].ensure_ready.assert_not_awaited()


@pytest.mark.parametrize("mode", ["distributed", "active-standby"])
@pytest.mark.parametrize("replicas", [None, "1"])
async def test_configured_shared_mode_rejects_local_storage_before_listening(
    enterprise, monkeypatch, mode, replicas,
):
    from agent_gateway.extensions.redis import redis_runtime

    # The config file can declare a clustered mode without DEPLOYMENT_MODE.
    # Losing Redis must not turn a clustered gateway into a standalone one.
    monkeypatch.setattr(redis_runtime, "get_declared_deployment_mode", lambda: mode)
    monkeypatch.setattr(redis_runtime, "_redis_degraded", True)
    assert not redis_runtime.get_effective_distributed_redis_active()
    if replicas:
        monkeypatch.setenv("GATEWAY_REPLICAS", replicas)
    listener = Mock(return_value=AsyncMock())
    monkeypatch.setattr("agent_gateway.transport.uvicorn_listener.UvicornListener", listener)
    channel = WebChannel(WebChannelConfig(port=0), RobotMessageRouter())
    with pytest.raises(StorageUnavailableError):
        await channel._start_uvicorn_server()
    listener.assert_not_called()
    enterprise[0].ensure_ready.assert_not_awaited()


@pytest.mark.parametrize("configured, dialect", [("mariadb", "mysql"), ("pg", "postgresql")])
@pytest.mark.parametrize("mode, replicas", [
    ("standalone", "1"), ("distributed", "1"), ("active-standby", "1"), ("standalone", "2"),
])
async def test_enterprise_reuses_gateway_handler(
    enterprise, monkeypatch, configured, dialect, mode, replicas, tmp_path,
):
    database, factory = enterprise
    monkeypatch.setenv("DEPLOYMENT_MODE", mode)
    monkeypatch.setenv("GATEWAY_REPLICAS", replicas)
    database.settings.gateway_db_type = configured
    handler = database.ensure_ready.return_value
    handler.get_engine.return_value.dialect.name = dialect
    path = tmp_path / "override.sqlite3"
    assert await ag_ui.build_ag_ui_store(path) is factory.return_value
    assert not path.exists()
    database.ensure_ready.assert_awaited_once_with(log_prefix="ag_ui")
    factory.assert_called_once_with(handler)
    factory.return_value.check_ready.assert_awaited_once()


@pytest.mark.parametrize("failure", ["sqlite", "mysql", "connection", "schema"])
async def test_web_channel_does_not_listen_if_store_unavailable(enterprise, monkeypatch, failure):
    database, factory = enterprise
    database.settings.gateway_db_type = "postgresql"
    engine = database.ensure_ready.return_value.get_engine.return_value
    engine.dialect.name = failure if failure in ("sqlite", "mysql") else "postgresql"
    if failure == "connection":
        database.ensure_ready.side_effect = StorageUnavailableError("offline")
    if failure == "schema":
        factory.return_value.check_ready.side_effect = StorageUnavailableError("missing table")
    listener = Mock(return_value=AsyncMock())
    monkeypatch.setattr("agent_gateway.transport.uvicorn_listener.UvicornListener", listener)
    channel = WebChannel(WebChannelConfig(port=0), RobotMessageRouter())
    with pytest.raises(StorageUnavailableError):
        await channel._start_uvicorn_server()
    listener.assert_not_called()


async def test_web_channel_prepares_one_app_scoped_store_before_listening(monkeypatch):
    store = AsyncMock()
    store.claim.side_effect = AGUIError("busy", "THREAD_BUSY", 409)
    build = AsyncMock(return_value=store)
    monkeypatch.setattr(ag_ui, "build_ag_ui_store", build)
    listener = Mock(return_value=AsyncMock())
    monkeypatch.setattr("agent_gateway.transport.uvicorn_listener.UvicornListener", listener)
    channel = WebChannel(WebChannelConfig(port=0), RobotMessageRouter())
    await channel._start_uvicorn_server()
    listener.return_value.start.assert_awaited_once()
    app = listener.call_args.args[0]
    assert app.state.ag_ui_store is store
    build.assert_awaited_once()
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=body())
        repeated = await http.post(RUN_PATH, json=body())
    assert (response.status_code, response.json()["code"]) == (409, "THREAD_BUSY")
    assert (repeated.status_code, repeated.json()["code"]) == (409, "THREAD_BUSY")
    assert store.claim.await_count == 2
    build.assert_awaited_once()
