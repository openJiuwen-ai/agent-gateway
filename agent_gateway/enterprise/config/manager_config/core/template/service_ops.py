# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""企业模板服务层（``XxxTemplateService``）的共享外壳。

``persistence`` 收敛的是行级原语（get / upsert / update / delete），这里收敛的是各
服务方法里重复的"校验 template_id → 取 Repository → 调原语 → 记日志"外壳。
"""

from __future__ import annotations

import logging
from typing import Any

from ...infrastructure.repository_access import require_enterprise_repository
from .persistence import delete_template_row
from .template_id import normalize_template_id


async def delete_template_via_service(
    table: str,
    template_id: Any,
    *,
    entity: str,
    logger: logging.Logger,
    not_found_label: str | None = None,
) -> None:
    """服务层 ``delete`` 的共享骨架：校验 template_id、取 Repository、删行并记日志。

    ``entity`` 是表名（如 ``a2ui_templates``），用于守卫与日志文案；``not_found_label``
    非空时（mcp / source_config）删不到行会抛
    ``f"{not_found_label} template_id={tid!r} not found"``，其余模块保持"删不到也正常
    返回"的既有语义。
    """
    if template_id is None:
        raise ValueError(f"{entity}.delete requires template_id")
    tid = normalize_template_id(template_id)
    repo = require_enterprise_repository(table)
    deleted = await delete_template_row(repo, tid)
    if not_found_label is not None and not deleted:
        raise ValueError(f"{not_found_label} template_id={tid!r} not found")
    logger.info("[ManagerConfigReceiver] %s delete template_id=%s", entity, tid)


__all__ = ("delete_template_via_service",)
