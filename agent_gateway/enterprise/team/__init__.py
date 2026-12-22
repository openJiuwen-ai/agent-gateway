# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Gateway enterprise Team: pod pinning for the routed agent client.

The route binding store is shared with execution-side session cleanup.
``TeamPolicyStoreBase`` is the dual-backend skeleton both team policy stores
build on; it lives here so neither store has to import the other.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any


class TeamPolicyStoreBase:
    """SQLite mirror + MySQL actor skeleton shared by the team policy stores."""

    #: Policy table read by :meth:`list_policies`.
    policy_table: str = ""
    #: Schema applied when the local SQLite mirror is created.
    sqlite_schema: str = ""

    @staticmethod
    def _default_sqlite_path() -> Path:
        from agent_gateway.common.paths import get_profile_data_dir

        return get_profile_data_dir() / "agent" / "teams" / "team_control.db"

    def __init__(self, sqlite_path: Path | None = None) -> None:
        self._sqlite_path = sqlite_path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def _use_mysql(self) -> bool:
        if self._sqlite_path is not None:
            return False
        from agent_gateway.enterprise.db.team_store_actor import use_shared_team_store

        return use_shared_team_store()

    def _sqlite(self) -> sqlite3.Connection:
        if self._conn is None:
            path = self._sqlite_path
            if path is None:
                path = self._default_sqlite_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            conn.execute("PRAGMA busy_timeout=5000")
            conn.executescript(self.sqlite_schema)
            self._conn = conn
        return self._conn

    @staticmethod
    def _mysql():
        from agent_gateway.enterprise.db.team_store_actor import get_team_store_actor

        return get_team_store_actor()

    def list_policies(self) -> list[dict[str, Any]]:
        if self._use_mysql():
            from agent_gateway.enterprise.db.team_store_actor import list_record_dicts

            actor = self._mysql()
            return actor.call(
                lambda: list_record_dicts(actor.handler, self.policy_table)
            )
        with self._lock:
            rows = self._sqlite().execute(f"SELECT * FROM {self.policy_table}").fetchall()
        return [dict(r) for r in rows]


__all__ = ("TeamPolicyStoreBase",)
