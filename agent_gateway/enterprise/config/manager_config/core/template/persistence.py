# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""企业模板落库的共享原语：按 template_id 读取 / upsert / 删除单行。

各模板模块只保留自身的字段建模与校验，读写与时间戳策略统一走这里，
避免 14 个模块各抄一份 get / upsert / delete 流程。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_gateway.config.enterprise.repository import EnterpriseRecordRepository

from ...infrastructure.utils import parse_iso_datetime, utc_now
from .template_id import normalize_template_id

RowBuilder = Callable[[Any], dict[str, Any]]


async def get_template_row(
    repo: EnterpriseRecordRepository,
    template_id: Any,
) -> dict[str, Any] | None:
    """按归一化后的 ``template_id`` 读取单行模板。"""
    return await repo.get(template_id=normalize_template_id(template_id))


async def upsert_template_row(
    repo: EnterpriseRecordRepository,
    template_id: Any,
    build_row: RowBuilder,
) -> None:
    """落库单行模板：缺失则 create，存在则保留 created_at 后整行 update。

    ``build_row`` 接收本次落库的 ``now``，返回完整行（含 ``template_id``）。
    """
    now = utc_now()
    tid = normalize_template_id(template_id)
    existing = await get_template_row(repo, tid)
    row_data = build_row(now)
    if existing is None:
        await repo.create(row_data)
        return
    created_at = existing.get("created_at")
    if created_at is not None:
        # existing 可能是 ISO 字符串；asyncpg 要求 datetime
        row_data["created_at"] = parse_iso_datetime(created_at) or now
    updates = {key: value for key, value in row_data.items() if key != "template_id"}
    updates["updated_at"] = utc_now()
    await repo.update({"template_id": tid}, updates)


async def delete_template_row(
    repo: EnterpriseRecordRepository,
    template_id: Any,
) -> bool:
    """删除单行模板；行不存在时不触发删除并返回 ``False``。"""
    tid = normalize_template_id(template_id)
    existing = await get_template_row(repo, tid)
    if existing is None:
        return False
    return await repo.delete(template_id=tid)


__all__ = ("RowBuilder", "get_template_row", "upsert_template_row", "delete_template_row")
