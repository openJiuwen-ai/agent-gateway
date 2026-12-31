# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""工作区配额授权：Manager 按 grant_id upsert / 删除 Gateway 副本。"""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import DataError

from agent_gateway.config.enterprise.tables.quota_models import (
    WORKSPACE_QUOTA_GRANT_TABLE_DEF,
)

from ...infrastructure.repository_access import require_enterprise_repository
from ...infrastructure.utils import parse_iso_datetime, utc_now
from ...schemas.quota_schemas import GrantUpsertRequest, INT32_MAX, INT32_MIN

_TABLE = WORKSPACE_QUOTA_GRANT_TABLE_DEF.table_name
_PAGE = 500


class WorkspaceQuotaGrantService:
    async def upsert(self, body: dict[str, Any]) -> None:
        if not isinstance(body, dict):
            raise ValueError("workspace quota grant upsert requires an object")
        req = GrantUpsertRequest.model_validate(body)
        gid = req.grant_id.strip()
        repo = require_enterprise_repository(_TABLE)
        existing = await repo.get(grant_id=gid)
        await self._assert_unique_triple(
            repo,
            user_id=req.user_id,
            group_id=req.group_id,
            bot_id=req.bot_id,
            exclude_grant_id=gid,
        )
        now = utc_now()
        try:
            if existing is None:
                await repo.create(
                    {
                        "grant_id": gid,
                        "user_id": req.user_id,
                        "group_id": req.group_id,
                        "bot_id": req.bot_id,
                        "limit_bytes": int(req.limit_bytes),
                        "soft_percent": int(req.soft_percent),
                        "hard_percent": int(req.hard_percent),
                        "source_order_num": req.source_order_num,
                        "enabled": bool(req.enabled),
                        "created_at": now,
                        "created_by": None,
                        "updated_at": now,
                        "updated_by": None,
                    }
                )
                return
            created_at = parse_iso_datetime(existing.get("created_at")) or now
            updated = await repo.update(
                {"grant_id": gid},
                {
                    "user_id": req.user_id,
                    "group_id": req.group_id,
                    "bot_id": req.bot_id,
                    "limit_bytes": int(req.limit_bytes),
                    "soft_percent": int(req.soft_percent),
                    "hard_percent": int(req.hard_percent),
                    "source_order_num": req.source_order_num,
                    "enabled": bool(req.enabled),
                    "updated_at": now,
                    "created_at": created_at,
                },
            )
            if updated is None:
                raise ValueError(f"failed to upsert workspace quota grant id={gid!r}")
        except DataError as exc:
            raise ValueError(
                f"field out of MySQL INT range ({INT32_MIN}~{INT32_MAX}): {type(exc).__name__}"
            ) from exc

    async def delete(self, grant_id: str) -> None:
        gid = str(grant_id or "").strip()
        if not gid:
            raise ValueError("grant_id is required")
        repo = require_enterprise_repository(_TABLE)
        existing = await repo.get(grant_id=gid)
        if existing is None:
            return
        await repo.delete(grant_id=gid)

    async def _assert_unique_triple(
        self,
        repo: Any,
        *,
        user_id: str,
        group_id: str,
        bot_id: str,
        exclude_grant_id: str,
    ) -> None:
        rows = await _list_all(repo)
        for row in rows:
            gid = str(row.get("grant_id") or "")
            if gid == exclude_grant_id:
                continue
            if (
                str(row.get("user_id") or "") == user_id
                and str(row.get("group_id") or "") == group_id
                and str(row.get("bot_id") or "") == bot_id
            ):
                raise ValueError("grant already exists for this user, group and bot")


async def _list_all(repo: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        batch = await repo.list(limit=_PAGE, offset=offset)
        rows.extend(batch)
        if len(batch) < _PAGE:
            return rows
        offset += _PAGE
