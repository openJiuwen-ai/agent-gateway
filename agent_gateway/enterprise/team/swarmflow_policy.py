# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Team swarmflow policy: cluster-level policies pushed by the manager.

The manager pushes rows into the shared ``team_swarmflow_policy`` table (or the
local SQLite mirror when no enterprise database is configured). Resolution is
identity-based and stateless: enabled rows whose ``match_expr`` matches the
requesting identity compete on ``(priority, updated_at)``, the highest wins;
an enabled unconditional row provides the cluster default when nothing else
matches. The winning row's ``swarmflow`` JSON is returned verbatim —
normalization (bool fallbacks, "invalid numeric key is not delivered") is the
consumer's job, mirroring the expert-package contract it replaces.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_gateway.common.match_expr import coerce_match_expr
from agent_gateway.common.paths import get_profile_data_dir
from agent_gateway.config.enterprise.expressions import matches
from agent_gateway.enterprise.team.quota_policy import OwnerIdentity

logger = logging.getLogger(__name__)

_POLICY_TABLE = "team_swarmflow_policy"

#: Keys the swarmflow payload may carry; anything else is dropped when reading.
_SWARMFLOW_KEYS = (
    "allowed",
    "default_enabled",
    "max_workflows",
    "agents_per_run",
    "max_agents_total",
    "swarmflow_budget",
)

_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS team_swarmflow_policy (
    policy_id TEXT PRIMARY KEY,
    policy_name TEXT NOT NULL DEFAULT '',
    policy_desc TEXT,
    match_expr TEXT,
    priority INTEGER NOT NULL DEFAULT 0,
    swarmflow TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'manual',
    data TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT,
    updated_at TEXT NOT NULL,
    updated_by TEXT
)
"""


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _updated_at_rank(raw: Any) -> str:
    if raw is None or raw == "":
        return ""
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%d %H:%M:%S.%f")
    return str(raw).strip().replace("T", " ").replace("Z", "")


def _policy_rank(row: dict[str, Any]) -> tuple[int, str]:
    """priority 高者优先；同优先级取较晚 ``updated_at``。"""
    return (int(row.get("priority") or 0), _updated_at_rank(row.get("updated_at")))


def _is_unconditional(expr: Any) -> bool:
    canon = coerce_match_expr(expr)
    if canon in (None, [], ""):
        return True
    if isinstance(canon, str):
        return not any(marker in canon for marker in ("==", "!=", " in "))
    return False


def _parse_swarmflow(raw: Any) -> dict[str, Any] | None:
    """Read the row's ``swarmflow`` payload; only whitelisted keys survive."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw, dict):
        return None
    payload = {key: raw[key] for key in _SWARMFLOW_KEYS if key in raw}
    return payload or None


def _identity_dict(identity: OwnerIdentity) -> dict[str, str]:
    return {
        "user_id": _clean(getattr(identity, "user_id", "")),
        "group_id": _clean(getattr(identity, "group_id", "")),
        "bot_id": _clean(getattr(identity, "bot_id", "")),
        "agent_id": _clean(getattr(identity, "agent_id", "")),
    }


def _select_swarmflow(
    rows: list[dict[str, Any]], identity: OwnerIdentity
) -> dict[str, Any] | None:
    """Resolve one swarmflow payload: highest-priority match wins.

    Unconditional rows match every identity (``matches(None)`` is True) and
    therefore compete on priority exactly like conditional ones, mirroring
    ``quota_policy._select_limits``; the first unconditional payload is kept
    only as the fallback when no row matches at all.
    """
    default: dict[str, Any] | None = None
    for row in rows:
        if not bool(row.get("enabled", True)):
            continue
        if not _is_unconditional(row.get("match_expr")):
            continue
        default = _parse_swarmflow(row.get("swarmflow"))
        if default is not None:
            break
    ident = _identity_dict(identity)
    hits: list[dict[str, Any]] = []
    for row in rows:
        if not bool(row.get("enabled", True)):
            continue
        expr = coerce_match_expr(row.get("match_expr"))
        try:
            if matches(expr, ident):
                hits.append(row)
        except Exception:  # noqa: BLE001 - 单条策略非法不应影响整体解析
            logger.debug(
                "[TeamSwarmflow] skip invalid match_expr policy=%s",
                _clean(row.get("policy_id")),
            )
            continue
    if not hits:
        return default
    hits.sort(key=_policy_rank, reverse=True)
    top = _parse_swarmflow(hits[0].get("swarmflow"))
    if top is not None:
        return top
    return default


class TeamSwarmflowPolicyStore:
    """Cluster swarmflow policies over the shared enterprise database."""

    @staticmethod
    def _default_sqlite_path() -> Path:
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
            conn.executescript(_SQLITE_SCHEMA)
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
                lambda: list_record_dicts(actor.handler, _POLICY_TABLE)
            )
        with self._lock:
            rows = self._sqlite().execute(f"SELECT * FROM {_POLICY_TABLE}").fetchall()
        return [dict(r) for r in rows]

    def resolve_swarmflow(self, identity: OwnerIdentity) -> dict[str, Any] | None:
        """Winning swarmflow payload for ``identity``, or ``None`` when unset."""
        return _select_swarmflow(self.list_policies(), identity)


_STORE: TeamSwarmflowPolicyStore | None = None


def get_team_swarmflow_policy_store() -> TeamSwarmflowPolicyStore:
    """Process-wide store singleton (double-checked, mirrors the quota service)."""
    global _STORE
    if _STORE is None:
        _STORE = TeamSwarmflowPolicyStore()
    return _STORE


__all__ = [
    "OwnerIdentity",
    "TeamSwarmflowPolicyStore",
    "get_team_swarmflow_policy_store",
    "resolve_swarmflow",
]


def resolve_swarmflow(identity: OwnerIdentity) -> dict[str, Any] | None:
    """Module-level convenience resolving against the process store."""
    return get_team_swarmflow_policy_store().resolve_swarmflow(identity)
