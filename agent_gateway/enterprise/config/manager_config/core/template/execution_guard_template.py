# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""执行护栏模板：将 Manager 下发的 execution_guard_templates 写入 Gateway 本地库。"""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.config.enterprise.repository import EnterpriseRecordRepository
from agent_gateway.config.enterprise.tables.template_models import (
    EXECUTION_GUARD_TEMPLATE_TABLE_DEF,
)

from ...infrastructure.repository_access import require_enterprise_repository
from ...schemas.execution_guard_body import validate_execution_guard_body
from ...schemas.template_schemas import ExecutionGuardTemplateUpdateRequest
from .persistence import (
    apply_template_update,
    create_template_via_service,
    delete_template_via_service,
    finish_template_update,
    get_template_row,
    prepare_template_update,
)
from .template_id import normalize_template_id

_TABLE = EXECUTION_GUARD_TEMPLATE_TABLE_DEF.table_name
logger = logging.getLogger(__name__)


async def update_execution_guard_template(
    repo: EnterpriseRecordRepository,
    template_id: str,
    request: ExecutionGuardTemplateUpdateRequest,
    *,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    def _normalize_updates(updates: dict[str, Any]) -> None:
        if "template_name" in updates and updates["template_name"] is not None:
            updates["template_name"] = updates["template_name"].strip()
        if "body" in updates:
            updates["body"] = validate_execution_guard_body(updates["body"])

    return await apply_template_update(
        repo, template_id, request, existing=existing, normalize_updates=_normalize_updates,
    )


def _build_row_from_template(
    template: dict[str, Any],
    *,
    now: Any,
) -> dict[str, Any]:
    return {
        "template_id": normalize_template_id(template.get("template_id")),
        "template_name": str(template["template_name"]).strip(),
        "description": template.get("description"),
        "enabled": bool(template.get("enabled", True)),
        "body": validate_execution_guard_body(template.get("body")),
        "data": template.get("data"),
        "created_at": now,
        "updated_at": now,
    }


class ExecutionGuardTemplateService:

    async def create(self, template: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(template, dict):
            raise ValueError("execution_guard_templates.create requires template object")
        if "body" not in template:
            raise ValueError("execution_guard_templates.create requires body object")
        repo = require_enterprise_repository(_TABLE)
        return await create_template_via_service(
            repo,
            template,
            build_row=_build_row_from_template,
            logger=logger,
        )

    async def update(self, template_id: str, updates: dict[str, Any]) -> None:
        tid, req = prepare_template_update(
            _TABLE, template_id, updates, ExecutionGuardTemplateUpdateRequest.model_validate,
        )
        repo = require_enterprise_repository(_TABLE)
        existing = await get_template_row(repo, tid)
        row = await update_execution_guard_template(repo, tid, req, existing=existing)
        finish_template_update(_TABLE, tid, row, logger=logger)

    async def delete(self, template_id: str) -> None:
        await delete_template_via_service(_TABLE, template_id, logger=logger)
