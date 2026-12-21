# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Select one AG-UI store per WebChannel, before opening its listener."""

from __future__ import annotations

import os
from pathlib import Path

from agent_gateway.channel_manager.protocol.ag_ui.store import SqliteThreadStore, ThreadStoreProtocol
from agent_gateway.common.paths import get_user_workspace_dir
from agent_gateway.enterprise import is_enterprise
from agent_gateway.storage.errors import StorageUnavailableError
from agent_gateway.storage_assembly.db_connection import resolve_gateway_replicas

_SHARED_MODES = frozenset({"distributed", "active-standby"})


async def build_ag_ui_store(store_path: Path | None = None) -> ThreadStoreProtocol:
    backend = os.getenv("AGENT_GATEWAY_AG_UI_STORE_BACKEND", "auto").strip().lower()
    if backend not in {"auto", "db", "sqlite"}:
        raise StorageUnavailableError("AGENT_GATEWAY_AG_UI_STORE_BACKEND must be auto, db or sqlite")

    if is_enterprise():
        from agent_gateway.extensions.redis.redis_runtime import get_declared_deployment_mode

        # The declared topology survives Redis outages and scale-down to one Pod.
        # Embedders may only have environment settings at this point.
        shared = (
            resolve_gateway_replicas() > 1
            or get_declared_deployment_mode() in _SHARED_MODES
            or os.getenv("DEPLOYMENT_MODE", "").strip().lower() in _SHARED_MODES
        )
        if shared and backend == "sqlite":
            raise StorageUnavailableError("distributed or active-standby AG-UI requires a shared Gateway DB")
        if backend != "sqlite":
            from agent_gateway.enterprise.db.database import Database
            from openjiuwen_runtime.foundation.db.utils import is_mysql, is_postgresql, is_sqlite

            database = Database.current()
            db_type = database.settings.gateway_db_type
            if not is_sqlite(db_type):
                from agent_gateway.channel_manager.protocol.ag_ui.db_store import DbThreadStore

                handler = await database.ensure_ready(log_prefix="ag_ui")
                dialect = handler.get_engine().dialect.name
                if not ((is_mysql(db_type) and dialect in {"mysql", "mariadb"})
                        or (is_postgresql(db_type) and dialect == "postgresql")):
                    raise StorageUnavailableError("AG-UI database dialect does not match GATEWAY_DB_TYPE")
                store = DbThreadStore(handler)
                await store.check_ready()
                return store
            if shared or backend == "db":
                raise StorageUnavailableError("AG-UI requires a shared GATEWAY_DB_TYPE")
    elif backend == "db":
        raise StorageUnavailableError("AG-UI Gateway DB requires enterprise edition")

    path = store_path or get_user_workspace_dir() / "agent" / ".checkpoint" / "ag_ui.sqlite3"
    return SqliteThreadStore(path)
