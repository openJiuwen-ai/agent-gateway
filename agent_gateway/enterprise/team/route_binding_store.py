# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``TeamRouteBinding`` persistence for the Gateway.

A binding records which AgentServer currently hosts a team runtime::

    team_session_id  -> endpoint (http base) / agent_service_id (pod id)
    team_id          -> same row, filled in once ``team.runtime_ready`` reports it
    owner identity   -> (group_id, bot_id, user_id) used to derive the tenant ids
                        for requests from *other* members

Phase 1 keeps agent-runtime's ``session_id`` affinity as the source of truth;
the binding is a fast path + explicit ``team_id`` mapping + owner carrier. When
the endpoint fails the caller falls back to ``route()`` and refreshes the row
(``route_version`` increments). Rows are keyed by ``team_session_id`` because a
binding exists before the team id is known (first ``chat.send`` of a session).

Storage: SQLite file (default ``<workspace>/profile/gateway/team_route_bindings.db``),
behind the ``TeamRouteBindingStore`` protocol.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from agent_gateway.common.local_env_config import read_env
from agent_gateway.common.paths import get_profile_data_dir

ROUTE_STATUS_CREATING = "creating"
ROUTE_STATUS_ACTIVE = "active"
ROUTE_STATUS_UNHEALTHY = "unhealthy"
ROUTE_STATUS_INACTIVE = "inactive"


@dataclass(frozen=True)
class TeamRouteBinding:
    team_session_id: str
    endpoint: str
    agent_service_id: str = ""
    route_request_id: str = ""
    team_id: str = ""
    owner_user_id: str = ""
    owner_group_id: str = ""
    owner_bot_id: str = ""
    gateway_id: str = ""
    status: str = ROUTE_STATUS_ACTIVE
    route_version: int = 1
    created_at: float = 0.0
    updated_at: float = 0.0
    last_heartbeat_at: float = 0.0

    @property
    def has_owner(self) -> bool:
        return bool(self.owner_user_id and self.owner_group_id and self.owner_bot_id)

    def owner_triple(self) -> tuple[str, str, str]:
        return self.owner_group_id, self.owner_bot_id, self.owner_user_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "team_session_id": self.team_session_id,
            "team_id": self.team_id,
            "endpoint": self.endpoint,
            "agent_service_id": self.agent_service_id,
            "route_request_id": self.route_request_id,
            "owner_user_id": self.owner_user_id,
            "owner_group_id": self.owner_group_id,
            "owner_bot_id": self.owner_bot_id,
            "gateway_id": self.gateway_id,
            "status": self.status,
            "route_version": self.route_version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_heartbeat_at": self.last_heartbeat_at,
        }


class TeamRouteBindingStore(Protocol):
    def get_by_session(self, team_session_id: str) -> TeamRouteBinding | None:
        ...

    def get_by_team_id(self, team_id: str) -> TeamRouteBinding | None:
        ...

    def upsert(
        self,
        *,
        team_session_id: str,
        endpoint: str,
        agent_service_id: str = "",
        route_request_id: str = "",
        team_id: str | None = None,
        owner: tuple[str, str, str] | None = None,
        gateway_id: str | None = None,
        status: str = ROUTE_STATUS_ACTIVE,
    ) -> TeamRouteBinding:
        ...

    def touch(self, team_session_id: str) -> None:
        ...

    def mark_status(self, team_session_id: str, status: str) -> TeamRouteBinding | None:
        ...

    def delete(self, team_session_id: str) -> bool:
        ...

    def list_all(self) -> list[TeamRouteBinding]:
        ...


_SCHEMA = """
CREATE TABLE IF NOT EXISTS team_route_binding (
    team_session_id   TEXT PRIMARY KEY,
    team_id           TEXT NOT NULL DEFAULT '',
    endpoint          TEXT NOT NULL,
    agent_service_id  TEXT NOT NULL DEFAULT '',
    route_request_id  TEXT NOT NULL DEFAULT '',
    owner_user_id     TEXT NOT NULL DEFAULT '',
    owner_group_id    TEXT NOT NULL DEFAULT '',
    owner_bot_id      TEXT NOT NULL DEFAULT '',
    gateway_id        TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL,
    route_version     INTEGER NOT NULL DEFAULT 1,
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL,
    last_heartbeat_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_team_route_team_id ON team_route_binding (team_id);
"""


def clean_binding_text(value: Any) -> str:
    """Trim a route-binding field; ``None`` and blanks collapse to ``""``."""
    return str(value or "").strip()


class _RowLike(Protocol):
    """Row access used by :func:`binding_from_row` (dict / ``sqlite3.Row`` / RowMapping)."""

    def __getitem__(self, key: str) -> Any:
        ...


def binding_from_row(row: _RowLike) -> TeamRouteBinding:
    """Build a binding from a ``team_route_binding`` row of either backend.

    Text columns that come back NULL collapse to ``""``: the shared-DB mapper
    already did this, and the SQLite schema declares them ``NOT NULL DEFAULT
    ''``, so the two backends now agree on every read.
    """
    return TeamRouteBinding(
        team_session_id=row["team_session_id"],
        team_id=row["team_id"] or "",
        endpoint=row["endpoint"],
        agent_service_id=row["agent_service_id"] or "",
        route_request_id=row["route_request_id"] or "",
        owner_user_id=row["owner_user_id"] or "",
        owner_group_id=row["owner_group_id"] or "",
        owner_bot_id=row["owner_bot_id"] or "",
        gateway_id=row["gateway_id"] or "",
        status=row["status"],
        route_version=int(row["route_version"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        last_heartbeat_at=float(row["last_heartbeat_at"]),
    )


def new_binding(
    *,
    team_session_id: str,
    endpoint: str,
    agent_service_id: str = "",
    route_request_id: str = "",
    team_id: str | None = None,
    owner: tuple[str, str, str] | None = None,
    gateway_id: str | None = None,
    status: str = ROUTE_STATUS_ACTIVE,
    now: float,
) -> TeamRouteBinding:
    """First write of a session: the offered owner is taken, version starts at 1.

    The stores validate ``team_session_id`` / ``endpoint`` before calling.
    """
    return TeamRouteBinding(
        team_session_id=clean_binding_text(team_session_id),
        endpoint=clean_binding_text(endpoint),
        agent_service_id=clean_binding_text(agent_service_id),
        route_request_id=clean_binding_text(route_request_id),
        team_id=clean_binding_text(team_id),
        owner_group_id=clean_binding_text(owner[0]) if owner else "",
        owner_bot_id=clean_binding_text(owner[1]) if owner else "",
        owner_user_id=clean_binding_text(owner[2]) if owner else "",
        gateway_id=clean_binding_text(gateway_id),
        status=status,
        route_version=1,
        created_at=now,
        updated_at=now,
        last_heartbeat_at=now,
    )


def merged_binding(
    existing: TeamRouteBinding,
    *,
    endpoint: str,
    agent_service_id: str = "",
    route_request_id: str = "",
    team_id: str | None = None,
    owner: tuple[str, str, str] | None = None,
    gateway_id: str | None = None,
    status: str = ROUTE_STATUS_ACTIVE,
    now: float,
) -> TeamRouteBinding:
    """Re-bind an existing session, keeping the merge rules of both backends.

    The owner is rewritten while the stored row lacks a complete triple and is
    write-once afterwards; a blank ``team_id`` never erases the stored one; and
    the route version advances only when the endpoint changes or a non-blank
    ``agent_service_id`` differs - a blank one keeps the stored id and never
    bumps the version. The stores validate ``endpoint`` before calling.
    """
    ep = clean_binding_text(endpoint)
    endpoint_changed = existing.endpoint != ep or (
        clean_binding_text(agent_service_id)
        and existing.agent_service_id != clean_binding_text(agent_service_id)
    )
    set_owner = (
        owner is not None and clean_binding_text(owner[2]) and not existing.has_owner
    )
    return replace(
        existing,
        endpoint=ep,
        agent_service_id=(
            clean_binding_text(agent_service_id) or existing.agent_service_id
        ),
        route_request_id=(
            clean_binding_text(route_request_id) or existing.route_request_id
        ),
        team_id=(
            clean_binding_text(team_id)
            if team_id is not None and clean_binding_text(team_id)
            else existing.team_id
        ),
        owner_group_id=(
            clean_binding_text(owner[0]) if set_owner else existing.owner_group_id
        ),
        owner_bot_id=(
            clean_binding_text(owner[1]) if set_owner else existing.owner_bot_id
        ),
        owner_user_id=(
            clean_binding_text(owner[2]) if set_owner else existing.owner_user_id
        ),
        gateway_id=(
            clean_binding_text(gateway_id) if gateway_id is not None else existing.gateway_id
        ),
        status=status,
        route_version=existing.route_version + (1 if endpoint_changed else 0),
        updated_at=now,
        last_heartbeat_at=now,
    )


class SqliteTeamRouteBindingStore:
    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            explicit = read_env("GATEWAY_TEAM_ROUTE_DB", "").strip()
            path = Path(explicit) if explicit else (
                get_profile_data_dir() / "gateway" / "team_route_bindings.db"
            )
        self._path = path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._path), check_same_thread=False, isolation_level=None)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            conn.execute("PRAGMA busy_timeout=5000")
            conn.executescript(_SCHEMA)
            self._conn = conn
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def get_by_session(self, team_session_id: str) -> TeamRouteBinding | None:
        sid = clean_binding_text(team_session_id)
        if not sid:
            return None
        with self._lock:
            row = self._connect().execute(
                "SELECT * FROM team_route_binding WHERE team_session_id = ?", (sid,)
            ).fetchone()
        return binding_from_row(row) if row else None

    def get_by_team_id(self, team_id: str) -> TeamRouteBinding | None:
        tid = clean_binding_text(team_id)
        if not tid:
            return None
        with self._lock:
            row = self._connect().execute(
                "SELECT * FROM team_route_binding WHERE team_id = ? ORDER BY updated_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
        return binding_from_row(row) if row else None

    def upsert(
        self,
        *,
        team_session_id: str,
        endpoint: str,
        agent_service_id: str = "",
        route_request_id: str = "",
        team_id: str | None = None,
        owner: tuple[str, str, str] | None = None,
        gateway_id: str | None = None,
        status: str = ROUTE_STATUS_ACTIVE,
    ) -> TeamRouteBinding:
        sid = clean_binding_text(team_session_id)
        ep = clean_binding_text(endpoint)
        if not sid or not ep:
            raise ValueError("team_session_id and endpoint are required")
        now = time.time()
        with self._lock:
            conn = self._connect()
            existing_row = conn.execute(
                "SELECT * FROM team_route_binding WHERE team_session_id = ?", (sid,)
            ).fetchone()
            if existing_row is None:
                binding = new_binding(
                    team_session_id=sid,
                    endpoint=ep,
                    agent_service_id=agent_service_id,
                    route_request_id=route_request_id,
                    team_id=team_id,
                    owner=owner,
                    gateway_id=gateway_id,
                    status=status,
                    now=now,
                )
                conn.execute(
                    "INSERT INTO team_route_binding (team_session_id, team_id, endpoint, "
                    "agent_service_id, route_request_id, owner_user_id, owner_group_id, "
                    "owner_bot_id, gateway_id, status, route_version, created_at, updated_at, "
                    "last_heartbeat_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        binding.team_session_id, binding.team_id, binding.endpoint,
                        binding.agent_service_id, binding.route_request_id,
                        binding.owner_user_id, binding.owner_group_id, binding.owner_bot_id,
                        binding.gateway_id, binding.status, binding.route_version,
                        binding.created_at, binding.updated_at, binding.last_heartbeat_at,
                    ),
                )
                return binding

            binding = merged_binding(
                binding_from_row(existing_row),
                endpoint=ep,
                agent_service_id=agent_service_id,
                route_request_id=route_request_id,
                team_id=team_id,
                owner=owner,
                gateway_id=gateway_id,
                status=status,
                now=now,
            )
            conn.execute(
                "UPDATE team_route_binding SET team_id=?, endpoint=?, agent_service_id=?, "
                "route_request_id=?, owner_user_id=?, owner_group_id=?, owner_bot_id=?, "
                "gateway_id=?, status=?, route_version=?, updated_at=?, last_heartbeat_at=? "
                "WHERE team_session_id=?",
                (
                    binding.team_id, binding.endpoint, binding.agent_service_id,
                    binding.route_request_id, binding.owner_user_id, binding.owner_group_id,
                    binding.owner_bot_id, binding.gateway_id, binding.status,
                    binding.route_version, binding.updated_at, binding.last_heartbeat_at,
                    sid,
                ),
            )
            return binding

    def touch(self, team_session_id: str) -> None:
        sid = clean_binding_text(team_session_id)
        if not sid:
            return
        with self._lock:
            self._connect().execute(
                "UPDATE team_route_binding SET last_heartbeat_at = ? WHERE team_session_id = ?",
                (time.time(), sid),
            )

    def mark_status(self, team_session_id: str, status: str) -> TeamRouteBinding | None:
        sid = clean_binding_text(team_session_id)
        if not sid:
            return None
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                "UPDATE team_route_binding SET status = ?, updated_at = ? WHERE team_session_id = ?",
                (status, time.time(), sid),
            )
            if cur.rowcount == 0:
                return None
        return self.get_by_session(sid)

    def delete(self, team_session_id: str) -> bool:
        sid = clean_binding_text(team_session_id)
        if not sid:
            return False
        with self._lock:
            cur = self._connect().execute(
                "DELETE FROM team_route_binding WHERE team_session_id = ?", (sid,)
            )
            return cur.rowcount > 0

    def list_all(self) -> list[TeamRouteBinding]:
        with self._lock:
            rows = self._connect().execute(
                "SELECT * FROM team_route_binding ORDER BY updated_at DESC"
            ).fetchall()
        return [binding_from_row(r) for r in rows]


class InMemoryTeamRouteBindingStore(SqliteTeamRouteBindingStore):
    """SQLite ``:memory:`` variant for tests / ephemeral gateways."""

    def __init__(self) -> None:  # noqa: D107
        super().__init__(path=Path(":memory:"))

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.executescript(_SCHEMA)
            self._conn = conn
        return self._conn


_DEFAULT: TeamRouteBindingStore | None = None
_DEFAULT_LOCK = threading.Lock()


def get_team_route_binding_store() -> TeamRouteBindingStore:
    global _DEFAULT
    if _DEFAULT is None:
        with _DEFAULT_LOCK:
            if _DEFAULT is None:
                from agent_gateway.enterprise.db.team_store_actor import (
                    use_shared_team_store,
                )

                if use_shared_team_store():
                    from agent_gateway.enterprise.team.route_binding_shared import (
                        SharedTeamRouteBindingStore,
                    )

                    _DEFAULT = SharedTeamRouteBindingStore()
                else:
                    _DEFAULT = SqliteTeamRouteBindingStore()
    return _DEFAULT


def set_team_route_binding_store(store: TeamRouteBindingStore | None) -> None:
    global _DEFAULT
    with _DEFAULT_LOCK:
        _DEFAULT = store


__all__ = [
    "InMemoryTeamRouteBindingStore",
    "ROUTE_STATUS_ACTIVE",
    "ROUTE_STATUS_CREATING",
    "ROUTE_STATUS_INACTIVE",
    "ROUTE_STATUS_UNHEALTHY",
    "SqliteTeamRouteBindingStore",
    "TeamRouteBinding",
    "TeamRouteBindingStore",
    "binding_from_row",
    "clean_binding_text",
    "get_team_route_binding_store",
    "merged_binding",
    "new_binding",
    "set_team_route_binding_store",
]
