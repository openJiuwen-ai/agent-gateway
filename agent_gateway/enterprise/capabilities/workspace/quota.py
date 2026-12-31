# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway 工作区配额：策略选路 + usage 缓存写入.

状态计算等纯函数留在本模块（不依赖 ``jiuwenswarm.enterprise``），
与 AgentServer 侧 ``jiuwenswarm.enterprise.capabilities.workspace.quota`` 语义对齐。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

logger = logging.getLogger(__name__)

DEFAULT_FALLBACK_LIMIT_BYTES = 10 * 1024**4
FALLBACK_POLICY_ID = "local_default"
FALLBACK_LIMIT_ENV = "AGENT_WORKSPACE_QUOTA_DEFAULT_LIMIT_BYTES"
UNLIMITED_LIMIT_BYTES = -1
USAGE_CACHE_TTL_ENV = "GATEWAY_WORKSPACE_USAGE_CACHE_TTL_SECONDS"
# 与 Agent 校准周期对齐：过期后先回旧值，再后台向 Agent 刷新。
DEFAULT_USAGE_CACHE_TTL_SECONDS = 300.0


def _utc_now() -> datetime:
    """本地 UTC now，避免顶层 import manager_config 触发循环依赖。"""
    return datetime.now(timezone.utc)


def usage_cache_ttl_seconds() -> float:
    raw = os.environ.get(USAGE_CACHE_TTL_ENV)
    if raw is None or not str(raw).strip():
        return DEFAULT_USAGE_CACHE_TTL_SECONDS
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_USAGE_CACHE_TTL_SECONDS
    if value <= 0:
        return DEFAULT_USAGE_CACHE_TTL_SECONDS
    return value


def _parse_reported_at(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def usage_cache_is_stale(
    reported_at: datetime | None,
    *,
    now: datetime | None = None,
    ttl_seconds: float | None = None,
) -> bool:
    """判断用量缓存是否超过 TTL。

    ``reported_at`` 缺失或无法解析时返回 False：用量仍回缓存，不调度后台刷新。
    表字段 ``workspace_quota_usage.reported_at`` 为非空；现行 ``upsert_usage_cache``
    与 Agent 用量上报都会写入该时间戳。有时间戳且 ``age > TTL`` 才算过期；
    ``age == TTL`` 仍视为未过期。
    """
    if reported_at is None:
        return False
    current = now or _utc_now()
    ttl = usage_cache_ttl_seconds() if ttl_seconds is None else float(ttl_seconds)
    age = (current - reported_at).total_seconds()
    return age > ttl

QuotaStatus = Literal["ok", "warn", "block"]


@dataclass(frozen=True)
class CachedUsage:
    used_bytes: int
    reported_at: datetime | None = None


@dataclass(frozen=True)
class QuotaSnapshot:
    used_bytes: int
    limit_bytes: int
    percent: float
    status: QuotaStatus
    source_policy_id: str
    soft_percent: int = 80
    hard_percent: int = 100
    unlimited: bool = False


def _is_unlimited_limit(limit_bytes: int) -> bool:
    try:
        return int(limit_bytes) == UNLIMITED_LIMIT_BYTES
    except (TypeError, ValueError):
        return False


def fallback_limit_bytes() -> int:
    """无策略时的默认配额。``0`` / 负数 / 非法值回落 10 TiB。"""
    raw = os.getenv(FALLBACK_LIMIT_ENV, "").strip()
    if not raw:
        return DEFAULT_FALLBACK_LIMIT_BYTES
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "[workspace.quota] invalid %s=%r; using default %s",
            FALLBACK_LIMIT_ENV,
            raw,
            DEFAULT_FALLBACK_LIMIT_BYTES,
        )
        return DEFAULT_FALLBACK_LIMIT_BYTES
    if value <= 0:
        logger.warning(
            "[workspace.quota] non-positive %s=%r; using default %s",
            FALLBACK_LIMIT_ENV,
            raw,
            DEFAULT_FALLBACK_LIMIT_BYTES,
        )
        return DEFAULT_FALLBACK_LIMIT_BYTES
    return value


def coerce_policy_int(value: Any, default: int) -> int:
    """把策略字段转成 int。缺失或非数值用 ``default``；``0`` 保留。"""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        logger.warning(
            "[workspace.quota] invalid policy integer %r; using default %s",
            value,
            default,
        )
        return default


def compute_quota_status(
    used_bytes: int,
    limit_bytes: int,
    *,
    soft_percent: int = 80,
    hard_percent: int = 100,
    source_policy_id: str = "",
) -> QuotaSnapshot:
    """由 used / limit / 阈值计算 ``ok`` / ``warn`` / ``block``。"""
    used = max(0, int(used_bytes))
    soft = int(soft_percent) if soft_percent is not None else 80
    hard = int(hard_percent) if hard_percent is not None else 100
    if hard <= soft:
        hard = soft + 1

    raw_limit = int(limit_bytes)
    if _is_unlimited_limit(raw_limit):
        return QuotaSnapshot(
            used_bytes=used,
            limit_bytes=UNLIMITED_LIMIT_BYTES,
            percent=0.0,
            status="ok",
            source_policy_id=str(source_policy_id or ""),
            soft_percent=soft,
            hard_percent=hard,
            unlimited=True,
        )

    limit = max(0, raw_limit)
    if limit <= 0:
        percent = 0.0 if used == 0 else 100.0
        status: QuotaStatus = "block"
    else:
        percent = (used / limit) * 100.0
        soft_bytes = limit * soft / 100.0
        hard_bytes = limit * hard / 100.0
        if used >= hard_bytes:
            status = "block"
        elif used >= soft_bytes:
            status = "warn"
        else:
            status = "ok"
    return QuotaSnapshot(
        used_bytes=used,
        limit_bytes=limit,
        percent=round(percent, 4),
        status=status,
        source_policy_id=str(source_policy_id or ""),
        soft_percent=soft,
        hard_percent=hard,
        unlimited=False,
    )


async def list_enabled_policies() -> list[dict[str, Any]]:
    """读取本集群启用中的配额策略；个人版 / 未装配时返回空。"""
    try:
        from agent_gateway.config.enterprise.access import (
            get_enterprise_record_repository,
        )
    except Exception:  # noqa: BLE001
        return []
    repo = get_enterprise_record_repository("workspace_quota_policy")
    if repo is None:
        return []
    try:
        rows = await _list_all_enabled(repo, order_by="priority")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[workspace.quota] list policies failed: %s", exc)
        return []
    return [row for row in rows if isinstance(row, dict)]


async def list_enabled_grants() -> list[dict[str, Any]]:
    """读取本集群启用中的配额授权；个人版 / 未装配时返回空。"""
    try:
        from agent_gateway.config.enterprise.access import (
            get_enterprise_record_repository,
        )
    except Exception:  # noqa: BLE001
        return []
    repo = get_enterprise_record_repository("workspace_quota_grant")
    if repo is None:
        return []
    try:
        rows = await _list_all_enabled(repo)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[workspace.quota] list grants failed: %s", exc)
        return []
    return [row for row in rows if isinstance(row, dict)]


async def _list_all_enabled(repo: Any, *, order_by: str = "") -> list[Any]:
    rows: list[Any] = []
    offset = 0
    page = 500
    while True:
        batch = await repo.list(
            filters={"enabled": True},
            order_by=order_by,
            limit=page,
            offset=offset,
        )
        rows.extend(batch)
        if len(batch) < page:
            return rows
        offset += page


def pick_grant(
    grants: list[dict[str, Any]],
    *,
    user_id: str,
    group_id: str,
    bot_id: str,
) -> dict[str, Any] | None:
    """命中启用且三元组完全相同的授权。"""
    uid = str(user_id or "")
    gid = str(group_id or "")
    bid = str(bot_id or "")
    for row in grants:
        if not bool(row.get("enabled", True)):
            continue
        if (
            str(row.get("user_id") or "") == uid
            and str(row.get("group_id") or "") == gid
            and str(row.get("bot_id") or "") == bid
        ):
            return row
    return None


def _is_admin_policy(row: dict[str, Any]) -> bool:
    source = str(row.get("source") or "").strip().lower()
    if source == "approval":
        return False
    if str(row.get("source_order_num") or "").strip() and source != "manual":
        return False
    return True


def pick_policy(
    policies: list[dict[str, Any]],
    *,
    user_id: str,
    group_id: str,
    bot_id: str,
) -> dict[str, Any] | None:
    """命中 enabled 管理员策略中 priority 最小的一条。"""
    from agent_gateway.config.enterprise.expressions import matches

    identity = {
        "user_id": str(user_id or ""),
        "group_id": str(group_id or ""),
        "bot_id": str(bot_id or ""),
    }
    hits: list[tuple[int, dict[str, Any]]] = []
    for row in policies:
        if not bool(row.get("enabled", True)) or not _is_admin_policy(row):
            continue
        expr = row.get("match_expr")
        try:
            if not matches(expr, identity):
                continue
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[workspace.quota] skip invalid match_expr policy_id=%s: %s",
                row.get("policy_id"),
                exc,
            )
            continue
        try:
            priority = int(row.get("priority", 0))
        except (TypeError, ValueError):
            priority = 0
        hits.append((priority, row))
    if not hits:
        return None
    hits.sort(key=lambda item: item[0])
    return hits[0][1]


def snapshot_to_dict(
    snap: QuotaSnapshot,
    *,
    user_id: str,
    group_id: str,
    bot_id: str,
) -> dict[str, Any]:
    """用量接口响应体（limit/status 由 Gateway 现算，不落用量表）。"""
    return {
        "user_id": user_id,
        "group_id": group_id,
        "bot_id": bot_id,
        "used_bytes": snap.used_bytes,
        "limit_bytes": snap.limit_bytes,
        "percent": snap.percent,
        "status": snap.status,
        "source_policy_id": snap.source_policy_id,
        "unlimited": bool(snap.unlimited),
        "quota_enabled": True,
    }


def disabled_usage_payload(
    *,
    user_id: str = "",
    group_id: str = "",
    bot_id: str = "",
) -> dict[str, Any]:
    """特性开关关闭时的固定载荷，前端据此隐藏用量条与扩容入口。"""
    return {
        "user_id": user_id,
        "group_id": group_id,
        "bot_id": bot_id,
        "used_bytes": 0,
        "limit_bytes": UNLIMITED_LIMIT_BYTES,
        "percent": 0.0,
        "status": "ok",
        "source_policy_id": "",
        "unlimited": True,
        "quota_enabled": False,
    }


async def resolve_quota_snapshot(
    used_bytes: int,
    *,
    user_id: str,
    group_id: str,
    bot_id: str,
) -> QuotaSnapshot:
    grants = await list_enabled_grants()
    grant = pick_grant(
        grants,
        user_id=user_id,
        group_id=group_id,
        bot_id=bot_id,
    )
    if grant is not None:
        return compute_quota_status(
            used_bytes,
            coerce_policy_int(grant.get("limit_bytes"), 0),
            soft_percent=coerce_policy_int(grant.get("soft_percent"), 80),
            hard_percent=coerce_policy_int(grant.get("hard_percent"), 100),
            source_policy_id=str(grant.get("grant_id") or ""),
        )
    policies = await list_enabled_policies()
    leftover = _pick_leftover_approval_policy(
        policies,
        user_id=user_id,
        group_id=group_id,
        bot_id=bot_id,
    )
    if leftover is not None:
        return compute_quota_status(
            used_bytes,
            coerce_policy_int(leftover.get("limit_bytes"), 0),
            soft_percent=coerce_policy_int(leftover.get("soft_percent"), 80),
            hard_percent=coerce_policy_int(leftover.get("hard_percent"), 100),
            source_policy_id=str(leftover.get("policy_id") or ""),
        )
    policy = pick_policy(
        policies,
        user_id=user_id,
        group_id=group_id,
        bot_id=bot_id,
    )
    if policy is None:
        # 无命中策略：环境变量 AGENT_WORKSPACE_QUOTA_DEFAULT_LIMIT_BYTES，默认 10 TiB。
        return compute_quota_status(
            used_bytes,
            fallback_limit_bytes(),
            soft_percent=80,
            hard_percent=100,
            source_policy_id=FALLBACK_POLICY_ID,
        )
    return compute_quota_status(
        used_bytes,
        coerce_policy_int(policy.get("limit_bytes"), 0),
        soft_percent=coerce_policy_int(policy.get("soft_percent"), 80),
        hard_percent=coerce_policy_int(policy.get("hard_percent"), 100),
        source_policy_id=str(policy.get("policy_id") or ""),
    )


def _pick_leftover_approval_policy(
    policies: list[dict[str, Any]],
    *,
    user_id: str,
    group_id: str,
    bot_id: str,
) -> dict[str, Any] | None:
    """Compatibility path for approval rows not yet moved into workspace_quota_grant."""
    from agent_gateway.config.enterprise.expressions import matches

    identity = {
        "user_id": str(user_id or ""),
        "group_id": str(group_id or ""),
        "bot_id": str(bot_id or ""),
    }
    for row in policies:
        if not bool(row.get("enabled", True)) or _is_admin_policy(row):
            continue
        try:
            if matches(row.get("match_expr"), identity):
                return row
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[workspace.quota] skip leftover approval policy_id=%s: %s",
                row.get("policy_id"),
                exc,
            )
    return None


async def get_cached_usage(
    *,
    user_id: str,
    group_id: str,
    bot_id: str,
) -> CachedUsage | None:
    """读 Gateway ``workspace_quota_usage`` 缓存；无行 / 未装配 / 非法值返回 ``None``。

    供企业版 ``workspace.usage`` 轮询走缓存，避免每次 forward 到 AS 触发
    Runtime ``route``/``touch``、干扰空闲 Pod 的 ``pod_ttl`` 计时。
    """
    try:
        from agent_gateway.config.enterprise.access import (
            get_enterprise_record_repository,
        )
    except Exception:  # noqa: BLE001
        return None
    repo = get_enterprise_record_repository("workspace_quota_usage")
    if repo is None:
        return None

    uid = str(user_id or "").strip()
    gid = str(group_id or "").strip()
    bid = str(bot_id or "").strip()
    if not uid or not bid:
        return None
    key = {"user_id": uid, "group_id": gid, "bot_id": bid}
    try:
        existing = await repo.get(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[workspace.usage] read cache failed: %s", exc)
        return None
    if not isinstance(existing, dict):
        return None
    raw = existing.get("used_bytes")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return None
    return CachedUsage(
        used_bytes=raw,
        reported_at=_parse_reported_at(existing.get("reported_at")),
    )


async def get_cached_used_bytes(
    *,
    user_id: str,
    group_id: str,
    bot_id: str,
) -> int | None:
    """读 Gateway 用量缓存字节数；无行时返回 ``None``。"""
    cached = await get_cached_usage(user_id=user_id, group_id=group_id, bot_id=bot_id)
    if cached is None:
        return None
    return cached.used_bytes


async def upsert_usage_cache(
    *,
    user_id: str,
    group_id: str,
    bot_id: str,
    used_bytes: int,
) -> None:
    """按三元组 upsert Gateway ``workspace_quota_usage``；未装配时静默跳过。"""
    try:
        from agent_gateway.config.enterprise.access import (
            get_enterprise_record_repository,
        )
    except Exception:  # noqa: BLE001
        return
    repo = get_enterprise_record_repository("workspace_quota_usage")
    if repo is None:
        return

    uid = str(user_id or "").strip()
    gid = str(group_id or "").strip()
    bid = str(bot_id or "").strip()
    if not uid or not bid:
        logger.debug("[workspace.usage] skip cache upsert: missing user_id/bot_id")
        return

    now = _utc_now()
    used = max(0, int(used_bytes))
    key = {"user_id": uid, "group_id": gid, "bot_id": bid}
    try:
        existing = await repo.get(key)
        if existing is None:
            await repo.create(
                {
                    **key,
                    "used_bytes": used,
                    "reported_at": now,
                    "created_at": now,
                    "created_by": None,
                    "updated_at": now,
                    "updated_by": None,
                }
            )
            return
        await repo.update(
            key,
            {
                "used_bytes": used,
                "reported_at": now,
                "updated_at": now,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[workspace.usage] upsert cache failed: %s", exc)
