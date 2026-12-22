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
from typing import Any

from agent_gateway.common.match_expr import coerce_match_expr
from agent_gateway.config.enterprise.expressions import matches
from agent_gateway.enterprise.policy_selection import (
    is_unconditional_match,
    policy_rank,
)
from agent_gateway.enterprise.team.policy_store_base import TeamPolicyStoreBase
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
    created_at TEXT NOT NULL,
    created_by TEXT,
    updated_at TEXT NOT NULL,
    updated_by TEXT
)
"""


def _clean(value: Any) -> str:
    return str(value or "").strip()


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
        if not is_unconditional_match(row.get("match_expr")):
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
            logger.warning(
                "[TeamSwarmflow] skip invalid match_expr policy=%s",
                _clean(row.get("policy_id")),
            )
            continue
    if not hits:
        return default
    hits.sort(key=policy_rank, reverse=True)
    top = _parse_swarmflow(hits[0].get("swarmflow"))
    if top is not None:
        return top
    return default


class TeamSwarmflowPolicyStore(TeamPolicyStoreBase):
    """Cluster swarmflow policies over the shared enterprise database."""

    policy_table = _POLICY_TABLE
    sqlite_schema = _SQLITE_SCHEMA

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
