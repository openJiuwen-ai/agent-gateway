# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""团队配额上限选择：执行面与管理面共用同一份实现。

执行面 ``enterprise.team.quota_policy`` 与管理面
``enterprise.config.manager_config.core.quota.team_quota`` 需要从同一批策略行
解析出同样的上限，因此命中排序与上限计算只在这里实现一次，与通用策略工具
``policy_selection`` 并列。两侧各自的 ``OwnerIdentity`` 结构一致，这里用
``Protocol`` 描述，避免共享模块反向依赖任何一侧。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

from agent_gateway.common.match_expr import coerce_match_expr
from agent_gateway.config.enterprise.expressions import matches
from agent_gateway.enterprise.policy_selection import (
    expr_mentions_bot,
    is_org_policy,
    is_unconditional_match,
    policy_rank,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_TEAMS_PER_USER = 5

DEFAULT_MAX_TEAMMATES_PER_TEAM = 5


class QuotaIdentity(Protocol):
    """Routing identity both planes pass in (``OwnerIdentity``)."""

    user_id: str
    group_id: str
    bot_id: str


@dataclass
class QuotaLimits:
    max_teams_per_user: int
    max_teammates_per_team: int
    default_teams: int = DEFAULT_MAX_TEAMS_PER_USER
    default_teammates: int = DEFAULT_MAX_TEAMMATES_PER_TEAM
    policy_id: str = ""
    # 0 means the organization has no team cap.
    max_teams_per_org: int = 0
    default_org_teams: int = 0


def org_limit_value(row: dict[str, Any]) -> int:
    raw = row.get("max_teams_per_org")
    if raw is None or raw == "":
        return 0
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0
    if value < 0:
        return 0
    return min(value, 1000)


def select_limits(policies: list[dict[str, Any]], identity: QuotaIdentity) -> QuotaLimits:
    """Resolve X/Y limits for ``identity``; the highest-ranked match wins."""
    ident = {
        "user_id": identity.user_id,
        "group_id": identity.group_id,
        "bot_id": identity.bot_id,
    }
    hits: list[dict[str, Any]] = []
    for row in policies:
        if not bool(row.get("enabled", True)):
            continue
        expr = coerce_match_expr(row.get("match_expr"))
        try:
            if matches(expr, ident):
                hits.append(row)
        except Exception:  # noqa: BLE001
            logger.warning("[TeamQuota] skip invalid match_expr policy=%s", row.get("policy_id"))
    default_teams = DEFAULT_MAX_TEAMS_PER_USER
    default_teammates = DEFAULT_MAX_TEAMMATES_PER_TEAM
    for row in policies:
        if bool(row.get("enabled", True)) and is_unconditional_match(
            row.get("match_expr")
        ):
            default_teams = max(1, int(row.get("max_teams_per_user") or default_teams))
            default_teammates = max(1, int(row.get("max_teammates_per_team") or default_teammates))
            break
    if not hits:
        return QuotaLimits(
            max_teams_per_user=default_teams,
            max_teammates_per_team=default_teammates,
            default_teams=default_teams,
            default_teammates=default_teammates,
        )
    hits.sort(key=policy_rank, reverse=True)
    top = hits[0]
    limits = QuotaLimits(
        max_teams_per_user=max(1, int(top.get("max_teams_per_user") or default_teams)),
        max_teammates_per_team=max(1, int(top.get("max_teammates_per_team") or default_teammates)),
        default_teams=default_teams,
        default_teammates=default_teammates,
        policy_id=str(top.get("policy_id") or "").strip(),
    )
    # Surface the matched policy's Z so callers can fall back to it when no
    # org-scoped policy exists. A policy that names a bot (agent-scoped) is
    # not a user/workspace policy, so its Z must not be widened into an org
    # cap; only policies without bot_id participate in the fallback.
    if not expr_mentions_bot(top.get("match_expr")):
        limits.max_teams_per_org = org_limit_value(top)
    return limits


def select_org_limit(
    policies: list[dict[str, Any]], group_id: str
) -> tuple[int, int, bool]:
    """Return ``(limit, default, found)``. 0 means unlimited.

    ``found`` is False only when no enabled org-scoped policy matched this
    group; callers use it to decide whether to fall back to a user-policy Z.
    A policy that explicitly sets Z=0 is ``found`` with ``limit == 0``, so an
    explicit "no org cap" is honored instead of being tightened by the
    fallback.

    Only unconditional policies and policies that do not mention ``user_id`` or
    ``bot_id`` participate. Highest priority among those that match this org wins.
    """
    default_org = 0
    for row in policies:
        match_expr = row.get("match_expr")
        if not bool(row.get("enabled", True)):
            continue
        if not is_unconditional_match(match_expr):
            continue
        if not is_org_policy(match_expr):
            continue
        default_org = org_limit_value(row)
        break
    ident = {"user_id": "", "group_id": group_id, "bot_id": ""}
    hits: list[dict[str, Any]] = []
    for row in policies:
        if not bool(row.get("enabled", True)) or not is_org_policy(
            row.get("match_expr")
        ):
            continue
        expr = coerce_match_expr(row.get("match_expr"))
        try:
            if matches(expr, ident):
                hits.append(row)
        except Exception:  # noqa: BLE001
            logger.warning("[TeamQuota] skip invalid org match_expr policy=%s", row.get("policy_id"))
    if not hits:
        return default_org, default_org, False
    hits.sort(key=policy_rank, reverse=True)
    return org_limit_value(hits[0]), default_org, True


__all__ = [
    "DEFAULT_MAX_TEAMMATES_PER_TEAM",
    "DEFAULT_MAX_TEAMS_PER_USER",
    "QuotaIdentity",
    "QuotaLimits",
    "org_limit_value",
    "select_limits",
    "select_org_limit",
]
