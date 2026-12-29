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

#: Upper bound of every team quota limit; also the canonical "unlimited"
#: sentinel. Legacy rows storing 0 (old "no cap" spelling for
#: ``max_teams_per_org``) are normalized to this value at read time.
INT32_MAX = 2_147_483_647

DEFAULT_MAX_TEAMS_PER_USER = INT32_MAX

DEFAULT_MAX_TEAMMATES_PER_TEAM = INT32_MAX


def normalize_team_quota_limit(value: Any, *, default: int = INT32_MAX) -> int:
    """Normalize one team quota limit (read-time normalization).

    Missing values and legacy zero resolve to ``default``. Corrupt values
    fail closed to 1 with a warning; positive integers are capped at INT32_MAX.
    """
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        logger.warning("[TeamQuota] invalid X/Y limit %r; using 1", value)
        return 1
    if parsed == 0:
        return default
    if parsed < 0:
        logger.warning("[TeamQuota] negative X/Y limit %r; using 1", value)
        return 1
    return min(parsed, INT32_MAX)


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
    # INT32_MAX means the organization has no team cap. Legacy rows with 0
    # (old "no cap" spelling) are normalized at read time, so 0 never reaches
    # this field (INV-1).
    max_teams_per_org: int = INT32_MAX
    default_org_teams: int = INT32_MAX


def org_limit_value(row: dict[str, Any]) -> int:
    """Read the org limit of a policy row, normalized (0/legacy -> unlimited)."""
    raw = row.get("max_teams_per_org")
    if raw is None or raw == "":
        return INT32_MAX
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return INT32_MAX
    if value <= 0:
        # Legacy "no cap" spelling (0) or invalid negative: unlimited.
        return INT32_MAX
    return min(value, INT32_MAX)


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
            default_teams = normalize_team_quota_limit(row.get("max_teams_per_user"))
            default_teammates = normalize_team_quota_limit(row.get("max_teammates_per_team"))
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
        max_teams_per_user=normalize_team_quota_limit(top.get("max_teams_per_user"), default=default_teams),
        max_teammates_per_team=normalize_team_quota_limit(top.get("max_teammates_per_team"), default=default_teammates),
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
    """Return ``(limit, default, found)``. INT32_MAX means unlimited.

    ``found`` is False only when no enabled org-scoped policy matched this
    group; callers use it to decide whether to fall back to a user-policy Z.
    A policy that explicitly sets Z to the unlimited value (legacy 0 or
    INT32_MAX) is ``found`` with ``limit == INT32_MAX``, so an explicit
    "no org cap" is honored instead of being tightened by the fallback.

    Only unconditional policies and policies that do not mention ``user_id`` or
    ``bot_id`` participate. Highest priority among those that match this org wins.
    """
    default_org = INT32_MAX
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
    "INT32_MAX",
    "QuotaIdentity",
    "QuotaLimits",
    "normalize_team_quota_limit",
    "org_limit_value",
    "select_limits",
    "select_org_limit",
]
