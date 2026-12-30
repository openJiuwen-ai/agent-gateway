# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TableApplyContext:
    rows: list[dict[str, Any]]
    removed_channel_ids: frozenset[str] = frozenset()


ApplyTableFn = Callable[[TableApplyContext], Awaitable[None]]


def local_overlay_state(table: str) -> tuple[int, bool] | None:
    """返回审计和脱敏的本机发布版本及覆盖状态；集群身份另行核对。"""
    if table == "content_masking_config":
        from agent_gateway.channel_manager.web.sensitive_mask import content_masking_state

        return content_masking_state()
    if table == "audit_log_config":
        try:
            from agent_gateway.enterprise.capabilities.audit.audit_gate import audit_config_state
        except ImportError:
            return None
        return audit_config_state()
    return None


def _select_singleton_row(
    table: str,
    rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if len(rows) > 1:
        logger.warning(
            "[ConfigPoll] %s expected one row, got %d; using first",
            table,
            len(rows),
        )
    row = rows[0] if rows else None
    return row if isinstance(row, dict) else None


def _enabled_log_masking_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    enabled_rows: list[dict[str, Any]] = []
    for row in rows:
        enabled = row.get("enabled", True)
        if isinstance(enabled, int):
            enabled = bool(enabled)
        if enabled:
            enabled_rows.append(row)
    enabled_rows.sort(
        key=lambda item: (int(item.get("priority") or 0), int(item.get("id") or 0)),
    )
    return enabled_rows


async def apply_logging_config_table(ctx: TableApplyContext) -> None:
    from agent_gateway.common.logging_setup import (
        apply_logging_config_payload,
        logging_config_row_to_dict,
    )

    row = _select_singleton_row("logging_config", ctx.rows)
    apply_logging_config_payload(
        logging_config_row_to_dict(row) if row is not None else None,
    )
    logger.info("[ConfigPoll] logging_config applied rows=%d", len(ctx.rows))


async def apply_cluster_identity_table(ctx: TableApplyContext) -> None:
    from agent_gateway.config.cluster_identity import remember_cluster_identity_row

    row = _select_singleton_row("cluster_identity", ctx.rows)
    remember_cluster_identity_row(row)
    logger.info("[ConfigPoll] cluster_identity applied rows=%d", len(ctx.rows))


async def apply_audit_log_config_table(ctx: TableApplyContext) -> None:
    try:
        from agent_gateway.config.audit.access import apply_audit_log_config_row
    except ImportError:
        logger.warning(
            "[ConfigPoll] audit_log_config apply skipped "
            "(gateway.config.audit.access not present)"
        )
        return

    row = _select_singleton_row("audit_log_config", ctx.rows)
    apply_audit_log_config_row(row)
    logger.info("[ConfigPoll] audit_log_config applied rows=%d", len(ctx.rows))


async def apply_log_masking_rule_table(ctx: TableApplyContext) -> None:
    try:
        from agent_gateway.common.log_masking.engine import LogMaskingEngine
    except ImportError:
        logger.warning(
            "[ConfigPoll] log_masking_rule apply skipped "
            "(gateway.common.log_masking not present)"
        )
        return

    rows = _enabled_log_masking_rows(ctx.rows)
    LogMaskingEngine.reload_from_rows(rows, db_authoritative=True)
    logger.info("[ConfigPoll] log_masking_rule applied rows=%d", len(rows))


async def apply_content_masking_config_table(ctx: TableApplyContext) -> None:
    from agent_gateway.channel_manager.web.sensitive_mask import (
        apply_content_masking_row,
        select_content_masking_row,
    )

    apply_content_masking_row(select_content_masking_row(ctx.rows))
    logger.info("[ConfigPoll] content_masking_config applied rows=%d", len(ctx.rows))


async def apply_channel_config_table(ctx: TableApplyContext) -> None:
    """Apply channel_config rows via overlay reload hooks.

    Overlay modules may be absent; missing imports must not fail the poll cycle
    (syncer only keeps the snapshot after a successful apply return).
    """
    try:
        from agent_gateway.channel_config_overlay import ChannelConfigChange
        from agent_gateway.channel_config_reload import (
            maybe_trigger_channel_config_reload,
        )
    except ImportError:
        logger.warning(
            "[ConfigPoll] channel_config reload skipped "
            "(gateway.channel_config_overlay/reload not present); "
            "audit/logging/masking poll unaffected"
        )
        return

    for channel_id in sorted(ctx.removed_channel_ids):
        await maybe_trigger_channel_config_reload(
            ChannelConfigChange.remove({"channel_id": channel_id})
        )

    for record in ctx.rows:
        status = str(record.get("status") or "").strip().lower()
        if status == "active":
            await maybe_trigger_channel_config_reload(ChannelConfigChange.upsert(record))
        else:
            await maybe_trigger_channel_config_reload(ChannelConfigChange.remove(record))

    logger.info(
        "[ConfigPoll] channel_config reloaded rows=%d removed=%d",
        len(ctx.rows),
        len(ctx.removed_channel_ids),
    )


TABLE_APPLIERS: dict[str, ApplyTableFn] = {
    "channel_config": apply_channel_config_table,
    "logging_config": apply_logging_config_table,
    "log_masking_rule": apply_log_masking_rule_table,
    "audit_log_config": apply_audit_log_config_table,
    "cluster_identity": apply_cluster_identity_table,
    "content_masking_config": apply_content_masking_config_table,
}
