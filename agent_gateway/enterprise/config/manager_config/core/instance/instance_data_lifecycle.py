# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Gateway 实例生命周期：响应 Manager purge 指令并清理本机库全部实例数据。"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_LIST_ALL_CAP = 10_000

INSTANCE_PURGE_TABLES: tuple[str, ...] = (
    "model_template",
    "embedding_template",
    "extension_config_template",
    "skill_prebuilt_template",
    "expert_package_template",
    "mcp_template",
    "source_config_template",
    "permissions_template",
    "execution_guard_template",
    "advanced_config_template",
    "a2ui_template",
    "recommendation_template",
    "react_template",
    "a2a_outbound_template",
    "a2a_access_policy_template",
    "a2a_outbound_user_state",
    "a2a_outbound_runtime_state",
    "a2a_outbound_dispatch",
    "agent_template",
    "instance_agent_resource",
    "log_masking_rule",
    "content_masking_config",
    "workspace_quota_policy",
    "workspace_quota_grant",
    "workspace_quota_usage",
    "logging_config",
    "task_memory_config",
    "audit_log_config",
    "cluster_identity",
    "cron_policy",
    "user_preference",
    "model_response_language_preference",
    "memory_config",
    "cron_job",
    "channel_config",
    "a4p_cron_intent_token",
    "manager_sign_pubkey",
)

_TEAM_POLICY_TABLES: tuple[str, ...] = (
    "team_quota_policy",
    "team_swarmflow_policy",
)

_ENTERPRISE_PURGE_TABLES: frozenset[str] = frozenset(INSTANCE_PURGE_TABLES)
_BULK_PURGE_TABLES: frozenset[str] = _ENTERPRISE_PURGE_TABLES


async def _enterprise_db_handler() -> Any:
    from agent_gateway.enterprise.db.database import Database

    return await Database.current().ensure_ready(log_prefix="instance_data_lifecycle")


async def _delete_all_table_rows(table_name: str) -> int:
    """Delete every row in one enterprise table and return the previous count."""
    from sqlalchemy import delete, func, select

    if table_name not in _BULK_PURGE_TABLES:
        raise ValueError(f"refusing to purge unknown table {table_name!r}")

    handler = await _enterprise_db_handler()
    table = handler.get_table(table_name)
    engine = handler.get_engine()
    async with engine.begin() as conn:
        count = int(
            (await conn.execute(select(func.count()).select_from(table))).scalar_one()
        )
        if count:
            await conn.execute(delete(table))
    return count


async def _purge_cluster_identity() -> int:
    """删掉唯一一行，并清掉本进程缓存。与 ClusterIdentityService.delete 同一契约。"""
    from ..application_config.cluster_identity import ClusterIdentityService

    return 1 if await ClusterIdentityService().delete() else 0


async def _purge_content_masking() -> int:
    """Delete pushed content-masking rows and restore the process fallback."""
    from ..application_config.content_masking_config import ContentMaskingConfigService

    count = await _delete_all_table_rows("content_masking_config")
    # 表已空时也要清进程内已应用的推送规则，避免 purge 后继续按旧配置脱敏。
    await ContentMaskingConfigService().delete()
    return count


async def _purge_team_policy_tables() -> dict[str, int]:
    """Delete team quota / swarmflow policies stored in the shared team DB."""
    from sqlalchemy import text

    from agent_gateway.enterprise.db.team_store_actor import (
        get_team_store_actor,
        list_record_dicts,
        run_team_store,
        use_shared_team_store,
    )

    from ..quota.policy_tx import run_policy_statement

    if not use_shared_team_store():
        return {}

    actor = get_team_store_actor()

    def _purge_one(table_name: str) -> int:
        rows = actor.call(lambda: list_record_dicts(actor.handler, table_name))
        count = len(rows)
        if count:
            run_policy_statement(actor, text(f"DELETE FROM {table_name}"), {})
        return count

    deleted_counts: dict[str, int] = {}
    for table in _TEAM_POLICY_TABLES:
        count = await run_team_store(_purge_one, table)
        if count:
            deleted_counts[table] = count
    return deleted_counts


def _a2a_restore_template_id(template_id: str, credential_ref: str) -> str:
    if template_id:
        return template_id
    prefix = "a2a/outbound/"
    suffix = ".api_key"
    if credential_ref.startswith(prefix) and credential_ref.endswith(suffix):
        return credential_ref[len(prefix) : -len(suffix)].strip()
    return ""


def _restore_purged_a2a_credentials(
    credentials: Any,
    snapshots: list[tuple[str, str]],
) -> None:
    for template_id, secret in snapshots:
        try:
            credentials.set_for_agent(template_id, secret)
        except Exception:
            logger.exception(
                "[instance_data_lifecycle] a2a outbound credential rollback failed "
                "template_id=%s",
                template_id,
            )


async def _purge_a2a_outbound_templates() -> int:
    """Drop outbound credentials, then delete the template table in one statement.

    Credentials are deleted first so a later table wipe cannot hide leftover
    secret refs. If a later step fails, restore the snapshotted secrets so
    remaining template rows stay usable until purge is retried.
    """
    from agent_gateway.enterprise.capabilities.a2a_manager.outbound.credentials import (
        A2AOutboundCredentialStore,
    )
    from agent_gateway.storage.backends.db.records import row_to_dict

    handler = await _enterprise_db_handler()
    credentials = A2AOutboundCredentialStore()
    snapshots: list[tuple[str, str]] = []
    try:
        offset = 0
        while True:
            rows = await handler.list_records(
                "a2a_outbound_template",
                {},
                limit=_LIST_ALL_CAP,
                offset=offset,
            )
            if not rows:
                break
            for raw in rows:
                row = row_to_dict(raw)
                template_id = str(row.get("template_id") or "").strip()
                credential_ref = str(row.get("credential_ref") or "").strip()
                if not credential_ref and template_id:
                    try:
                        credential_ref = credentials.reference_for(template_id)
                    except ValueError:
                        credential_ref = ""
                if not credential_ref:
                    continue
                try:
                    secret = str(credentials.get(credential_ref) or "")
                    restore_id = _a2a_restore_template_id(template_id, credential_ref)
                    if restore_id and secret:
                        snapshots.append((restore_id, secret))
                    credentials.delete(credential_ref)
                except ValueError:
                    logger.warning(
                        "[instance_data_lifecycle] skip invalid a2a credential_ref "
                        "template_id=%s",
                        template_id,
                    )
            if len(rows) < _LIST_ALL_CAP:
                break
            offset += len(rows)
        return await _delete_all_table_rows("a2a_outbound_template")
    except Exception:
        _restore_purged_a2a_credentials(credentials, snapshots)
        raise


async def purge_gateway_instance_data() -> dict[str, int]:
    """清空本 Gateway 本地库中的全部实例级数据（幂等）。

    前提：每网关独立数据库，无跨实例行级隔离。此操作不可逆，将删除本库内
    模板 / 资源 / 应用配置 / channel / cron / Manager 公钥等实例数据，
    而非按 ``cluster_id`` 过滤单实例。若未来改为多实例共享同一库，
    需重新引入按实例范围清理，否则会误删其它实例数据。
    """
    deleted_counts: dict[str, int] = {}

    for table in _ENTERPRISE_PURGE_TABLES:
        if table == "a2a_outbound_template":
            count = await _purge_a2a_outbound_templates()
        elif table == "cluster_identity":
            count = await _purge_cluster_identity()
        elif table == "content_masking_config":
            count = await _purge_content_masking()
        else:
            count = await _delete_all_table_rows(table)
        if count:
            deleted_counts[table] = count

    deleted_counts.update(await _purge_team_policy_tables())

    logger.info(
        "[instance_data_lifecycle] purged gateway instance data counts=%s",
        deleted_counts,
    )
    return deleted_counts


class InstanceDataLifecycleService:

    async def purge(self) -> dict[str, Any]:
        counts = await purge_gateway_instance_data()
        logger.info(
            "[ManagerConfigReceiver] instance_data_lifecycle purge counts=%s",
            counts,
        )
        return {"purged": counts}


__all__ = (
    "INSTANCE_PURGE_TABLES",
    "InstanceDataLifecycleService",
    "purge_gateway_instance_data",
)
