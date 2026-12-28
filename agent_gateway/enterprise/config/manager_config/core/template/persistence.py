# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""企业模板共享原语：按 template_id 读写单行，复用服务层创建、更新和删除的公共规则。

除 a2a_access_policy / a2a_outbound 外，14 个服务共享创建流程、更新入参检查和结果处理。
其中 11 个模块还复用行更新骨架，expert_package / extension_config / skill_prebuilt
仍自行处理行更新。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol, TypeVar

from agent_gateway.config.enterprise.repository import EnterpriseRecordRepository

from ...infrastructure.repository_access import require_enterprise_repository
from ...infrastructure.utils import parse_iso_datetime, utc_now
from .template_id import normalize_template_id

RowBuilder = Callable[[datetime], dict[str, Any]]
UpdatesNormalizer = Callable[[dict[str, Any]], None]
_Request = TypeVar("_Request")


class _TemplateRowBuilder(Protocol):
    def __call__(self, template: dict[str, Any], *, now: datetime) -> dict[str, Any]: ...


async def get_template_row(repo: EnterpriseRecordRepository, template_id: Any) -> dict[str, Any] | None:
    """按归一化后的 ``template_id`` 读取单行模板。"""
    return await repo.get(template_id=normalize_template_id(template_id))


async def upsert_template_row(repo: EnterpriseRecordRepository, template_id: Any, build_row: RowBuilder) -> None:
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


async def apply_template_update(
    repo: EnterpriseRecordRepository,
    template_id: Any,
    request: Any,
    *,
    existing: dict[str, Any] | None = None,
    normalize_updates: UpdatesNormalizer | None = None,
) -> dict[str, Any] | None:
    """按 ``template_id`` 更新单行模板的共享骨架。

    读行、dump 请求、空更新守卫、``updated_at`` 与返回形状在各模板模块完全一致；
    模块专属的字段校验与归一化交给 ``normalize_updates`` 原地改写 ``updates``。
    """
    tid = normalize_template_id(template_id)
    row = existing if existing is not None else await get_template_row(repo, tid)
    if row is None:
        return None
    updates = request.model_dump(exclude_unset=True)
    if normalize_updates is not None:
        normalize_updates(updates)
    if not updates:
        raise ValueError("请求未包含任何可更新的业务字段")
    updates["updated_at"] = utc_now()
    updated = await repo.update({"template_id": tid}, updates)
    if updated is None:
        return None
    return {"template_id": str(updated.get("template_id", tid))}


def prepare_template_update(
    table: str,
    template_id: str | None,
    updates: dict[str, Any],
    validate: Callable[[dict[str, Any]], _Request],
) -> tuple[str, _Request]:
    """先校验请求模型再归一化 ID，保留两者同时非法时的报错顺序。"""
    # Manager 的更新校验和成功日志使用复数集合名，仓库表名为单数。
    if template_id is None:
        raise ValueError(f"{table}s.update requires template_id")
    if not isinstance(updates, dict) or not updates:
        raise ValueError(f"{table}s.update requires non-empty updates")
    request = validate(updates)
    return normalize_template_id(template_id), request


def finish_template_update(
    table: str,
    tid: str,
    row: dict[str, Any] | None,
    *,
    logger: logging.Logger,
) -> None:
    """将更新未命中转为 Manager 的错误，仅成功时记录服务日志。"""
    if row is None:
        label = table.replace("_", " ")
        raise ValueError(f"{label} template_id={tid!r} not found")
    logger.info("[ManagerConfigReceiver] %s update template_id=%s", f"{table}s", tid, stacklevel=2)


async def delete_template_row(repo: EnterpriseRecordRepository, template_id: Any) -> bool:
    """删除单行模板；行不存在时不触发删除并返回 ``False``。"""
    tid = normalize_template_id(template_id)
    existing = await get_template_row(repo, tid)
    if existing is None:
        return False
    return await repo.delete(template_id=tid)


async def delete_template_via_service(
    table: str,
    template_id: Any,
    *,
    logger: logging.Logger,
    not_found_label: str | None = None,
) -> None:
    """服务层 ``delete`` 的共享外壳：校验 template_id、取 Repository、删行并记日志。

    ``table`` 是各模块的 ``_TABLE``，既用于取 Repository，也用于守卫与日志文案；
    ``not_found_label`` 非空时（mcp / source_config）删不到行会抛
    ``f"{not_found_label} template_id={tid!r} not found"``，其余模块保持"删不到也正常
    返回"的既有语义。
    """
    if template_id is None:
        raise ValueError(f"{table}.delete requires template_id")
    tid = normalize_template_id(template_id)
    repo = require_enterprise_repository(table)
    deleted = await delete_template_row(repo, tid)
    if not_found_label is not None and not deleted:
        raise ValueError(f"{not_found_label} template_id={tid!r} not found")
    logger.info("[ManagerConfigReceiver] %s delete template_id=%s", table, tid)


async def create_template_via_service(
    repo: EnterpriseRecordRepository,
    template: dict[str, Any],
    *,
    build_row: _TemplateRowBuilder,
    logger: logging.Logger,
) -> dict[str, Any]:
    """服务层 ``create`` 的共享外壳：upsert 行、组装返回并记日志。

    各模块的 ``create`` 负责入参校验，按 ``_TABLE`` 取仓库并传入自身的行建模函数。
    日志直接使用 ``repo.store_name``，与实际写入的表名一致。
    """
    await upsert_template_row(
        repo,
        template.get("template_id"),
        lambda now: build_row(template, now=now),
    )
    result = {"template_id": normalize_template_id(template.get("template_id"))}
    logger.info("[ManagerConfigReceiver] %s create template_id=%s", repo.store_name, result["template_id"])
    return result


__all__ = (
    "RowBuilder",
    "UpdatesNormalizer",
    "apply_template_update",
    "create_template_via_service",
    "prepare_template_update",
    "finish_template_update",
    "get_template_row",
    "upsert_template_row",
    "delete_template_row",
    "delete_template_via_service",
)
