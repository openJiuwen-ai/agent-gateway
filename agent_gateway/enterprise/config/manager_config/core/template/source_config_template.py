# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""源配置模板：将 Claw Manager 下发的 source_config_templates 写入 Gateway 本地库。"""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.config.enterprise.repository import EnterpriseRecordRepository
from agent_gateway.config.enterprise.tables.template_models import (
    SOURCE_CONFIG_TEMPLATE_TABLE_DEF,
)

from ...infrastructure.repository_access import require_enterprise_repository
from ...infrastructure.utils import parse_iso_datetime, utc_now
from ...schemas.template_schemas import (
    SourceConfigTemplateUpdateRequest,
    validate_source_entry,
    validate_source_kind,
)
from .template_id import normalize_template_id

_TABLE = SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name
logger = logging.getLogger(__name__)


async def _get_row_for_instance(
    repo: EnterpriseRecordRepository,
    template_id: str,
) -> dict[str, Any] | None:
    return await repo.get(template_id=normalize_template_id(template_id))


async def update_source_config_template(
    repo: EnterpriseRecordRepository,
    template_id: str,
    request: SourceConfigTemplateUpdateRequest,
    *,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    tid = normalize_template_id(template_id)
    row = existing if existing is not None else await _get_row_for_instance(repo, tid)
    if row is None:
        return None

    updates = request.model_dump(exclude_unset=True)
    if "template_name" in updates and updates["template_name"] is not None:
        name = str(updates["template_name"]).strip()
        if not name:
            raise ValueError("template_name is required")
        updates["template_name"] = name
    if "kind" in updates and updates["kind"] is not None:
        updates["kind"] = validate_source_kind(updates["kind"])
    if "source_entry" in updates and updates["source_entry"] is not None:
        updates["source_entry"] = validate_source_entry(updates["source_entry"])

    if not updates:
        raise ValueError("请求未包含任何可更新的业务字段")

    updates["updated_at"] = utc_now()
    updated = await repo.update({"template_id": tid}, updates)
    if updated is None:
        return None
    return {"template_id": str(updated.get("template_id", tid))}


async def delete_source_config_template(
    repo: EnterpriseRecordRepository,
    template_id: str,
) -> bool:
    tid = normalize_template_id(template_id)
    existing = await _get_row_for_instance(repo, tid)
    if existing is None:
        return False
    return await repo.delete(template_id=tid)


def _build_row_from_template(
    template: dict[str, Any],
    *,
    now: Any,
) -> dict[str, Any]:
    template_uuid = normalize_template_id(template.get("template_id"))
    name = str(template.get("template_name") or "").strip()
    if not name:
        raise ValueError("template_name is required")
    return {
        "template_id": template_uuid,
        "template_name": name,
        "description": template.get("description"),
        "kind": validate_source_kind(template["kind"]),
        "source_entry": validate_source_entry(template["source_entry"]),
        "enabled": bool(template.get("enabled", True)),
        "data": template.get("data"),
        "created_at": parse_iso_datetime(template.get("created_at")) or now,
        "updated_at": parse_iso_datetime(template.get("updated_at")) or now,
    }


async def _upsert_source_config_template_from_sync(
    repo: EnterpriseRecordRepository,
    template: dict[str, Any],
) -> None:
    now = utc_now()
    tid = normalize_template_id(template.get("template_id"))
    existing = await _get_row_for_instance(repo, tid)
    row_data = _build_row_from_template(template, now=now)
    if existing is None:
        await repo.create(row_data)
        return
    created_at = existing.get("created_at")
    if created_at is not None:
        row_data["created_at"] = parse_iso_datetime(created_at) or now
    updates = {
        k: v for k, v in row_data.items() if k not in ("template_id",)
    }
    updates["updated_at"] = utc_now()
    await repo.update({"template_id": tid}, updates)


class SourceConfigTemplateService:

    async def create(
        self,
        template: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(template, dict):
            raise ValueError("source_config_templates.create requires template object")
        repo = require_enterprise_repository(_TABLE)
        await _upsert_source_config_template_from_sync(repo, template)
        result = {
            "template_id": normalize_template_id(template.get("template_id")),
        }
        logger.info(
            "[ManagerConfigReceiver] source_config_templates create template_id=%s",
            result["template_id"],
        )
        return result

    async def update(
        self,
        template_id: str,
        updates: dict[str, Any],
    ) -> None:
        if template_id is None:
            raise ValueError("source_config_templates.update requires template_id")
        if not isinstance(updates, dict) or not updates:
            raise ValueError("source_config_templates.update requires non-empty updates")
        req = SourceConfigTemplateUpdateRequest.model_validate(updates)
        tid = normalize_template_id(template_id)
        repo = require_enterprise_repository(_TABLE)
        existing = await _get_row_for_instance(repo, tid)
        row = await update_source_config_template(repo, tid, req, existing=existing)
        if row is None:
            raise ValueError(f"source config template template_id={tid!r} not found")
        logger.info(
            "[ManagerConfigReceiver] source_config_templates update template_id=%s",
            tid,
        )

    async def delete(self, template_id: str) -> None:
        if template_id is None:
            raise ValueError("source_config_templates.delete requires template_id")
        tid = normalize_template_id(template_id)
        repo = require_enterprise_repository(_TABLE)
        deleted = await delete_source_config_template(repo, tid)
        if not deleted:
            raise ValueError(f"source config template template_id={tid!r} not found")
        logger.info(
            "[ManagerConfigReceiver] source_config_templates delete template_id=%s",
            tid,
        )
