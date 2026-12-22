# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""团队配额管理面投影：策略 upsert / 删除与本集群用量只读。

执行面（租约准入、团队创建限额）仍在 AgentServer；本模块只读写 Gateway
侧 ``team_quota_policy`` / ``team_quota_lease`` 表，不依赖 AgentServer 代码。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DataError

from agent_gateway.config.enterprise.expressions import validate_match_expr
from agent_gateway.enterprise.db.team_store_actor import (
    fetch_all,
    get_team_store_actor,
    list_record_dicts,
    policy_enabled_value,
    run_team_store,
    run_tx,
    upsert_policy_sql,
    use_shared_team_store,
)
from agent_gateway.enterprise.team_quota_selection import (
    QuotaLimits,
    select_limits as _select_limits,
    select_org_limit as _select_org_limit,
)

from ...schemas.quota_schemas import INT32_MAX, INT32_MIN, TeamQuotaPolicyUpsertRequest

KIND_TEAM_CREATE = "team_create"
KIND_TEAMMATE_SPAWN = "teammate_spawn"
STATUS_COMMITTED = "committed"
STATUS_RESERVED = "reserved"
DEFAULT_LEADER_MEMBER_NAME = "team-leader"

#: Team statuses that still hold quota. Mirrors the AgentServer control-store
#: vocabulary; ``stopped`` and ``deleted`` teams must not keep counting.
TEAM_ACTIVE_STATUSES: frozenset[str] = frozenset(
    {"creating", "running", "paused", "stopping"}
)

_POLICY_TABLE = "team_quota_policy"
_LEASE_TABLE = "team_quota_lease"
_ENTITY_TABLE = "team_entity"

_DELETE_POLICY_SQL = text("DELETE FROM team_quota_policy WHERE policy_id = :pid")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OwnerIdentity:
    user_id: str
    group_id: str
    bot_id: str


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _row_occupies(row: dict[str, Any], now: float) -> bool:
    """Committed rows occupy. A reserved row occupies until its expiry.

    ``released`` does not occupy, even when ``expires_at`` was cleared by a hold.
    A still-reserved hold keeps ``expires_at`` empty and continues to occupy.
    """
    status = row.get("status")
    if status == STATUS_COMMITTED:
        return True
    if status != STATUS_RESERVED:
        return False
    expires_at = row.get("expires_at")
    if expires_at is None:
        return True
    return float(expires_at) > now


def _active_team_ids(actor: Any) -> set[str] | None:
    """Team ids whose runtime still counts towards quota.

    Returns ``None`` when the control table cannot be read. Callers must then
    keep every lease instead of treating missing ids as stale.
    """
    statuses = sorted(TEAM_ACTIVE_STATUSES)
    placeholders = ", ".join(f":status{i}" for i in range(len(statuses)))
    sql = f"SELECT team_id FROM {_ENTITY_TABLE} WHERE status IN ({placeholders})"
    params = {f"status{i}": status for i, status in enumerate(statuses)}
    try:
        rows = actor.call(lambda: fetch_all(actor.handler, sql, params))
    except Exception:  # noqa: BLE001 - usage stays readable without the filter
        logger.warning("team quota usage: team_entity read failed", exc_info=True)
        return None
    return {_clean(row.get("team_id")) for row in rows if _clean(row.get("team_id"))}


def _lease_counts(row: dict[str, Any], live_ids: set[str] | None) -> bool:
    """Drop leases of teams that are no longer active.

    A lease without a team id is still a live reservation and always counts.
    """
    if live_ids is None:
        return True
    team_id = _clean(row.get("team_id"))
    return not team_id or team_id in live_ids


def _require_mysql() -> Any:
    if not use_shared_team_store():
        raise RuntimeError("team quota management requires the enterprise database")
    return get_team_store_actor()


class TeamQuotaPolicyService:
    """团队配额策略投影与本集群用量（只读）汇总。"""

    async def upsert(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("team quota policy upsert requires an object")
        req = TeamQuotaPolicyUpsertRequest.model_validate(body)
        expr = req.match_expr if req.match_expr is not None else []
        validate_match_expr(expr)
        actor = _require_mysql()
        now_mysql = _utc_text()
        row = {
            "policy_id": req.policy_id,
            "policy_name": req.policy_name,
            "policy_desc": req.policy_desc,
            "match_expr": json.dumps(expr, ensure_ascii=False),
            "priority": int(req.priority),
            "max_teams_per_user": int(req.max_teams_per_user),
            "max_teammates_per_team": int(req.max_teammates_per_team),
            "max_teams_per_org": int(req.max_teams_per_org),
            "enabled": policy_enabled_value(req.enabled),
            "source": req.source,
            "created_at": now_mysql,
            "created_by": None,
            "updated_at": now_mysql,
            "updated_by": None,
        }

        async def _op() -> None:
            async def _tx(conn: Any) -> None:
                await conn.execute(text(upsert_policy_sql()), row)

            await run_tx(actor.handler, _tx)

        try:
            actor.call(_op)
        except DataError as exc:
            # 兜底：Schema 校验被绕过时落库的 MySQL 1264 也要转成可读 4xx（issue #200）。
            # 不外泄原始 SQL/绑定参数：仅给出字段范围提示。
            raise ValueError(
                f"field out of MySQL INT range ({INT32_MIN}~{INT32_MAX}): {type(exc).__name__}"
            ) from exc
        return {**row, "match_expr": expr, "enabled": bool(req.enabled)}

    async def delete(self, policy_id: str) -> None:
        pid = _clean(policy_id)
        if not pid:
            raise ValueError("policy_id is required")
        actor = _require_mysql()

        async def _op() -> None:
            async def _tx(conn: Any) -> None:
                await conn.execute(
                    _DELETE_POLICY_SQL, {"pid": pid}
                )

            await run_tx(actor.handler, _tx)

        actor.call(_op)

    async def list_usage(self) -> dict[str, Any]:
        return await run_team_store(self._list_usage_sync)

    def _list_usage_sync(self) -> dict[str, Any]:
        actor = _require_mysql()
        now = _now()
        policies = actor.call(
            lambda: list_record_dicts(actor.handler, _POLICY_TABLE)
        )
        live_ids = _active_team_ids(actor)
        rows = [
            row
            for row in actor.call(
                lambda: list_record_dicts(
                    actor.handler,
                    _LEASE_TABLE,
                    filters={"kind": KIND_TEAM_CREATE},
                )
            )
            if _row_occupies(row, now) and _lease_counts(row, live_ids)
        ]
        grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for row in rows:
            key = (
                _clean(row.get("user_id")),
                _clean(row.get("group_id")),
                _clean(row.get("bot_id")),
            )
            grouped.setdefault(key, []).append(row)
        items = []
        for (uid, gid, bid), leases in grouped.items():
            limits = self._limits_for(policies, OwnerIdentity(uid, gid, bid))
            teams = [
                {
                    "team_id": tid,
                    "used": self._team_member_count(actor, tid, now),
                    "limit": limits.max_teammates_per_team,
                }
                for tid in (
                    _clean(r.get("team_id"))
                    for r in leases
                )
                if tid
            ]
            items.append(
                {
                    "user_id": uid,
                    "group_id": gid,
                    "bot_id": bid,
                    "used": len(leases),
                    "limit": limits.max_teams_per_user,
                    "default": limits.default_teams,
                    "teams": teams,
                }
            )
        by_org: dict[str, int] = {}
        for row in rows:
            gid = _clean(row.get("group_id"))
            if gid:
                by_org[gid] = by_org.get(gid, 0) + 1
        orgs = []
        for gid, used_n in sorted(by_org.items()):
            org_limit, _default, _found = _select_org_limit(policies, gid)
            orgs.append({"group_id": gid, "used": used_n, "limit": org_limit})
        return {"items": items, "count": len(items), "orgs": orgs}

    @staticmethod
    def _limits_for(policies: list[dict[str, Any]], identity: OwnerIdentity) -> QuotaLimits:
        limits = _select_limits(policies, identity)
        org_limit, org_default, found = _select_org_limit(policies, identity.group_id)
        if not found:
            # 无组织级策略匹配本 group 时，回落到命中用户策略的 Z（由
            # ``_select_limits`` 暴露），使单条用户/工作区策略同时设 X 与 Z
            # 时组织上限仍生效。显式组织级 Z=0 为 ``found``，原样保留。
            org_limit = limits.max_teams_per_org
        limits.max_teams_per_org = org_limit
        limits.default_org_teams = org_default
        return limits

    @staticmethod
    def _team_member_count(actor: Any, team_id: str, now: float) -> int:
        teammates = [
            row
            for row in actor.call(
                lambda: list_record_dicts(
                    actor.handler,
                    _LEASE_TABLE,
                    filters={"kind": KIND_TEAMMATE_SPAWN, "team_id": team_id},
                )
            )
            if _row_occupies(row, now)
            and _clean(row.get("member_name")) != DEFAULT_LEADER_MEMBER_NAME
        ]
        team_alive = any(
            _row_occupies(row, now)
            for row in actor.call(
                lambda: list_record_dicts(
                    actor.handler,
                    _LEASE_TABLE,
                    filters={"kind": KIND_TEAM_CREATE, "team_id": team_id},
                )
            )
        )
        return len(teammates) + (1 if team_alive else 0)


def _utc_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def _now() -> float:
    return time.time()


__all__ = ["QuotaLimits", "OwnerIdentity", "TeamQuotaPolicyService"]
