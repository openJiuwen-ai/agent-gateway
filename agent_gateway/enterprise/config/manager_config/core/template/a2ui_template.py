# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved

"""A2UI 模板：将 Manager 下发的 a2ui_templates 写入 Gateway 本地库。"""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.config.enterprise.repository import EnterpriseRecordRepository
from agent_gateway.config.enterprise.tables.template_models import (
    A2UI_TEMPLATE_TABLE_DEF,
)

from ...infrastructure.repository_access import require_enterprise_repository
from ...schemas.a2ui_fields import (
    A2UI_BOOL_FIELDS,
    A2UI_FIXED_INTERNAL_SWITCHES,
    DEFAULT_A2UI_PROTOCOL_VERSION,
    DEFAULT_A2UI_SWITCHES,
    normalize_a2ui_protocol_version,
    normalize_a2ui_switches,
    pin_fixed_a2ui_switches,
    validate_a2ui_data,
)
from ...schemas.template_schemas import A2UITemplateUpdateRequest
from .persistence import (
    apply_template_update,
    delete_template_row,
    get_template_row,
    upsert_template_row,
)
from .template_id import normalize_template_id

_TABLE = A2UI_TEMPLATE_TABLE_DEF.table_name
logger = logging.getLogger(__name__)


async def update_a2ui_template(
    repo: EnterpriseRecordRepository,
    template_id: str,
    request: A2UITemplateUpdateRequest,
    *,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    def _normalize_updates(updates: dict[str, Any]) -> None:
        if "template_name" in updates and updates["template_name"] is not None:
            updates["template_name"] = updates["template_name"].strip()

        bool_payload = {
            key: updates[key]
            for key in A2UI_BOOL_FIELDS
            if key in updates
        }
        if bool_payload:
            updates.update(normalize_a2ui_switches(bool_payload))

        if "protocol_version" in updates:
            updates["protocol_version"] = normalize_a2ui_protocol_version(
                updates["protocol_version"]
            )

        if "data" in updates:
            updates["data"] = validate_a2ui_data(updates["data"])

        # 改名等无关更新不能塞入内部开关，否则会破坏共享更新契约。
        # 仅当请求显式带上这两项时，才回写成固定默认值。
        if any(key in updates for key in A2UI_FIXED_INTERNAL_SWITCHES):
            pin_fixed_a2ui_switches(updates)

    return await apply_template_update(
        repo, template_id, request, existing=existing, normalize_updates=_normalize_updates,
    )


def _merge_switches_for_create(template: dict[str, Any]) -> dict[str, bool]:
    payload = dict(DEFAULT_A2UI_SWITCHES)
    for key in A2UI_BOOL_FIELDS:
        if key in template:
            payload[key] = template[key]
    switches = normalize_a2ui_switches(payload, require_all=True)
    pin_fixed_a2ui_switches(switches)
    return switches


def _build_row_from_template(
    template: dict[str, Any],
    *,
    now: Any,
) -> dict[str, Any]:
    switches = _merge_switches_for_create(template)
    protocol = template.get("protocol_version", DEFAULT_A2UI_PROTOCOL_VERSION)
    return {
        "template_id": normalize_template_id(template.get("template_id")),
        "template_name": str(template["template_name"]).strip(),
        "description": template.get("description"),
        "enabled": bool(template.get("enabled", True)),
        **switches,
        "protocol_version": normalize_a2ui_protocol_version(protocol),
        "data": validate_a2ui_data(template.get("data")),
        "created_at": now,
        "updated_at": now,
    }


class A2UITemplateService:

    async def create(self, template: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(template, dict):
            raise ValueError("a2ui_templates.create requires template object")
        tid_raw = template.get("template_id")
        name_raw = template.get("template_name")
        if tid_raw is None or not str(tid_raw).strip():
            raise ValueError("a2ui_templates.create requires template_id")
        if name_raw is None or not str(name_raw).strip():
            raise ValueError("a2ui_templates.create requires template_name")
        repo = require_enterprise_repository(_TABLE)
        await upsert_template_row(
            repo,
            template.get("template_id"),
            lambda now: _build_row_from_template(template, now=now),
        )
        result = {"template_id": normalize_template_id(template.get("template_id"))}
        logger.info(
            "[ManagerConfigReceiver] a2ui_templates create template_id=%s",
            result["template_id"],
        )
        return result

    async def update(self, template_id: str, updates: dict[str, Any]) -> None:
        if template_id is None:
            raise ValueError("a2ui_templates.update requires template_id")
        if not isinstance(updates, dict) or not updates:
            raise ValueError("a2ui_templates.update requires non-empty updates")
        req = A2UITemplateUpdateRequest.model_validate(updates)
        tid = normalize_template_id(template_id)
        repo = require_enterprise_repository(_TABLE)
        existing = await get_template_row(repo, tid)
        row = await update_a2ui_template(repo, tid, req, existing=existing)
        if row is None:
            raise ValueError(f"a2ui template template_id={tid!r} not found")
        logger.info(
            "[ManagerConfigReceiver] a2ui_templates update template_id=%s",
            tid,
        )

    async def delete(self, template_id: str) -> None:
        if template_id is None:
            raise ValueError("a2ui_templates.delete requires template_id")
        tid = normalize_template_id(template_id)
        repo = require_enterprise_repository(_TABLE)
        await delete_template_row(repo, tid)
        logger.info(
            "[ManagerConfigReceiver] a2ui_templates delete template_id=%s",
            tid,
        )
