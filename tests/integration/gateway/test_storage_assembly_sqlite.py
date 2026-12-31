# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Check real DDL and retries without sharing Runtime Foundation's mapper registry."""

import asyncio
import os
import sqlite3
import subprocess
import sys
import warnings
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.mark.integration
def test_sqlite_storage_retry(tmp_path):
    root = Path(__file__).resolve().parents[3]
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join([str(root), os.environ.get("PYTHONPATH", "")]),
        JIUWENSWARM_EDITION="enterprise", GATEWAY_REPLICAS="1", GATEWAY_DB_TYPE="sqlite",
        GATEWAY_SQLITE_PATH=str(tmp_path / "probe.db"), GATEWAY_EPHEMERAL_BACKEND="memory",
        GATEWAY_CONFIG_POLL_ENABLED="0", GATEWAY_CONFIG_POLL_INTERVAL_SECONDS="10",
        JIUWENSWARM_LINK_MTLS_MODE="off", JIUWENCLAW_DATA_DIR=str(tmp_path),
    )
    subprocess.run([sys.executable, str(Path(__file__).resolve())], env=env, cwd=root, check=True, timeout=60)


async def _probe():
    from sqlalchemy.exc import SAWarning

    from agent_gateway.config.enterprise.tables.table_init import ALL_TABLE_DEFINITIONS
    from agent_gateway.enterprise.db import database
    from agent_gateway.routing.session_map_access import get_session_map_repository
    from agent_gateway.routing.session_map_repository import Session
    from agent_gateway.storage_assembly.setup import start_gateway_storage, teardown_gateway_storage_repositories

    path = os.environ["GATEWAY_SQLITE_PATH"]
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE sentinel (value INTEGER)")
        conn.execute("INSERT INTO sentinel VALUES (42)")
        conn.commit()

    async def fail_after_first_table(handler):
        await handler.init_table(ALL_TABLE_DEFINITIONS[0])
        raise ConnectionError("after DDL")

    db = database.Database.current()
    cfg = {"gateway": {"storage": {"session_map_repository": True, "repositories": True}}}
    with patch.object(database, "init_all_tables", fail_after_first_table):
        with pytest.raises(ConnectionError, match="after DDL"):
            await start_gateway_storage(cfg)
    with pytest.raises(RuntimeError, match="not initialized"):
        _ = db.handler
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM gateway_enc_keypair").fetchone() == (0,)

    # Some pinned handlers re-declare ORM classes when a database is reopened.
    with warnings.catch_warnings():
        warnings.simplefilter("error", SAWarning)
        try:
            strict = await start_gateway_storage(cfg)
        except SAWarning as exc:
            assert "same class name" in str(exc)
            assert not db.tables_registered
            with pytest.raises(RuntimeError, match="not initialized"):
                _ = db.handler
        else:
            await teardown_gateway_storage_repositories(strict)

    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always", SAWarning)
        first = await start_gateway_storage(cfg)
        session = Session("session", "service", None)
        try:
            await get_session_map_repository().upsert("key", session)
        finally:
            await teardown_gateway_storage_repositories(first)
        second = await start_gateway_storage(cfg)
        try:
            await teardown_gateway_storage_repositories(first)
            assert await get_session_map_repository().get("key") == session
        finally:
            await teardown_gateway_storage_repositories(second)
        orm_warnings = [item for item in seen if issubclass(item.category, SAWarning)]
        assert all("same class name" in str(item.message) for item in orm_warnings)
        print(f"Repeated mapper declarations: {len(orm_warnings)}")
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT value FROM sentinel").fetchall() == [(42,)]
        assert conn.execute("SELECT identity_key, session_id FROM session_map").fetchall() == [("key", "session")]
    await database.Database.release()


if __name__ == "__main__":
    asyncio.run(_probe())
