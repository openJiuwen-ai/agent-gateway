# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""本进程的集群身份。来源是 Gateway 库 ``cluster_identity`` 的唯一一行。

管理面写入该行。Gateway 多副本靠配置轮询比较 ``revision`` 发现变化并更新本进程缓存。
轮询未覆盖到的读取仍使用短缓存，避免每次对外调用都打库。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 30.0


@dataclass(frozen=True)
class ClusterIdentity:
    """集群身份声明。``loaded`` 为假表示还没有成功读到库。"""

    cluster_id: str = ""
    cluster_name: str = ""
    namespace: str = ""
    data: dict | None = None
    loaded: bool = False


_current = ClusterIdentity()
_cached_at = 0.0


def peek_cluster_identity() -> ClusterIdentity:
    """返回最近一次成功读库的结果，不访问数据库。"""
    return _current


def remember_cluster_identity(
    *,
    cluster_id: str,
    cluster_name: str,
    namespace: str,
    data: dict | None = None,
) -> ClusterIdentity:
    """写入本进程缓存。调用方已经确认这是一次成功的读或写。"""
    global _current, _cached_at
    _current = ClusterIdentity(
        cluster_id=str(cluster_id or "").strip(),
        cluster_name=str(cluster_name or "").strip(),
        namespace=str(namespace or "").strip(),
        data=dict(data) if isinstance(data, dict) else None,
        loaded=True,
    )
    _cached_at = time.monotonic()
    return _current


def _cache_fresh(max_age: float) -> bool:
    if not _current.loaded:
        return False
    return (time.monotonic() - _cached_at) < max_age


def remember_cluster_identity_row(row: dict | None) -> ClusterIdentity:
    """点查和轮询共用同一份行转换；成功读到空表才清空身份。"""
    if not isinstance(row, dict) or not row:
        return remember_cluster_identity(cluster_id="", cluster_name="", namespace="")
    raw_data = row.get("data")
    return remember_cluster_identity(
        cluster_id=str(row.get("cluster_id") or ""),
        cluster_name=str(row.get("cluster_name") or ""),
        namespace=str(row.get("namespace") or ""),
        data=raw_data if isinstance(raw_data, dict) else None,
    )


async def reload_cluster_identity_from_db() -> ClusterIdentity:
    """从 Gateway 库重读唯一一行。读失败时保留上一次成功结果。"""
    from agent_gateway.config.enterprise.access import get_enterprise_record_repository
    from agent_gateway.storage.errors import StorageUnavailableError

    before = _current
    try:
        repo = get_enterprise_record_repository("cluster_identity")
        if repo is None:
            raise StorageUnavailableError("cluster_identity repository is not wired")
        row = await repo.get()
    except Exception:
        # 读失败也刷新时间戳，按 TTL 节流重试，避免库挂期间每次取身份都打库告警。
        global _cached_at
        if _current is before:
            _cached_at = time.monotonic()
        logger.warning("[cluster_identity] read failed; keeping previous", exc_info=True)
        return _current
    # 写入、删除和轮询每次都会替换对象，即使发布的值相同。
    if _current is not before:
        return _current
    return remember_cluster_identity_row(row)


async def current_cluster_identity(*, max_age: float = _CACHE_TTL_SECONDS) -> ClusterIdentity:
    """返回集群身份。缓存未过期时不打库。"""
    if _cache_fresh(max_age):
        return _current
    return await reload_cluster_identity_from_db()
