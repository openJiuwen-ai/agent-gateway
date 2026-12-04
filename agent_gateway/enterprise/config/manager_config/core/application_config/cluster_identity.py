# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""集群身份：管理面下发的一行，写入本 Gateway 库。"""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.config.cluster_identity import remember_cluster_identity
from agent_gateway.config.enterprise.tables.application_config_models import (
    CLUSTER_IDENTITY_TABLE_DEF,
)
from agent_gateway.storage.revision import (
    RevisionConflictError,
    retry_on_revision_conflict,
    revision_of,
)

from ...infrastructure.repository_access import require_enterprise_repository
from ...infrastructure.utils import format_ts, utc_now

_TABLE = CLUSTER_IDENTITY_TABLE_DEF.table_name
logger = logging.getLogger(__name__)


def _text(raw: Any, *, limit: int) -> str:
    return str(raw or "").strip()[:limit]


def _require_id(raw: Any) -> str:
    value = _text(raw, limit=64)
    if not value:
        raise ValueError("cluster_id is required")
    return value


def _revision(row: dict[str, Any] | None) -> int:
    raw = (row or {}).get("revision")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0
    return value if value >= 0 else 0


def _read_data(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return dict(raw)
    return None


def _require_data(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return dict(raw)
    raise ValueError("data must be an object")


def _row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "cluster_id": _text(row.get("cluster_id"), limit=64),
        "cluster_name": _text(row.get("cluster_name"), limit=128),
        "namespace": _text(row.get("namespace"), limit=64),
        "revision": _revision(row),
        "data": _read_data(row.get("data")),
        "created_at": format_ts(row.get("created_at")),
        "updated_at": format_ts(row.get("updated_at")),
    }


def _remember(row: dict[str, Any]) -> None:
    remember_cluster_identity(
        cluster_id=_text(row.get("cluster_id"), limit=64),
        cluster_name=_text(row.get("cluster_name"), limit=128),
        namespace=_text(row.get("namespace"), limit=64),
        data=_read_data(row.get("data")),
    )


async def _upsert_cluster_identity(request: dict[str, Any]) -> dict[str, Any]:
    repo = require_enterprise_repository(_TABLE)
    cluster_id = _require_id(request.get("cluster_id"))
    now = utc_now()
    # 与 data 一致：未传不改；创建时未传的列走表默认值（namespace=default）。
    fields: dict[str, Any] = {
        "cluster_id": cluster_id,
        "updated_at": now,
    }
    for key, limit in (("cluster_name", 128), ("namespace", 64)):
        if key in request:
            fields[key] = _text(request.get(key), limit=limit)
    if "data" in request:
        fields["data"] = _require_data(request.get("data"))

    async def _write_once() -> dict[str, Any]:
        existing = await repo.get()
        if existing is None:
            created = await repo.create({**fields, "created_at": now})
            _remember(created)
            logger.info(
                "[ManagerConfigReceiver] cluster_identity created id=%s namespace=%s",
                cluster_id,
                created.get("namespace") or "default",
            )
            return _row_to_dict(created)
        expected = revision_of(existing)
        if expected is None:
            raise ValueError(
                "cluster_identity update requires the revision read with this change"
            )
        # 交给存储层的是刚读到的旧版本，由数据库把 revision 加 1。
        updated = await repo.update({}, {**fields, "revision": expected})
        if updated is None:
            raise RevisionConflictError("cluster_identity revision conflict")
        _remember(updated)
        logger.info(
            "[ManagerConfigReceiver] cluster_identity updated id=%s namespace=%s revision=%s",
            cluster_id,
            updated.get("namespace") or "default",
            _revision(updated),
        )
        return _row_to_dict(updated)

    return await retry_on_revision_conflict(_write_once)


class ClusterIdentityService:

    async def upsert(
        self,
        request: dict[str, Any] | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        payload = dict(request or {})
        payload.update(fields)
        if isinstance(payload.get("cluster_identity"), dict):
            payload = dict(payload["cluster_identity"])
        return await _upsert_cluster_identity(payload)

    async def delete(self) -> bool:
        repo = require_enterprise_repository(_TABLE)
        deleted = await repo.delete()
        remember_cluster_identity(cluster_id="", cluster_name="", namespace="")
        logger.info("[ManagerConfigReceiver] cluster_identity deleted")
        return bool(deleted)
