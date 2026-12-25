# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unified cron store selection and construction factory."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from agent_gateway.common.cron_settings import CronStoreSettings, load_cron_store_settings
from agent_gateway.cron.storage.etcd_store import EtcdCronJobStore
from agent_gateway.cron.storage.file_migration import migrate_legacy_cron_files
from agent_gateway.cron.storage.store import FileCronJobStore
from agent_gateway.cron.storage.store_base import CronJobStoreBackend
from agent_gateway.enterprise import is_enterprise

logger = logging.getLogger(__name__)


def _require_enterprise_database_host() -> None:
    """企业版必须配了数据库地址。连没连上留给后面真正读写时再报。"""
    if not os.getenv("GATEWAY_DB_HOST", "").strip():
        raise RuntimeError(
            "企业版定时任务必须使用数据库，但没有配置数据库地址（GATEWAY_DB_HOST）"
        )


async def create_store_from_settings(
    settings: CronStoreSettings,
) -> CronJobStoreBackend:
    """Construct File or Etcd from already resolved settings without rereading config."""
    if settings.backend != "etcd":
        store = FileCronJobStore(path=settings.file_path)
        await asyncio.to_thread(migrate_legacy_cron_files, store.path)
        return store

    if not settings.endpoints:
        logger.error(
            "[Cron] gateway.cron.store_backend=etcd requires etcd_endpoints; "
            "not falling back to local file"
        )
    return EtcdCronJobStore(
        endpoints=list(settings.endpoints),
        prefix=settings.prefix,
    )


async def create_gateway_cron_store(
    config: dict[str, Any] | None = None,
) -> CronJobStoreBackend:
    """Select one cron store; affinity and enterprise gates precede File/Etcd.

    For non-affinity personal selection with ``config=None``, a ``get_config()``
    failure silently falls back to ``{}``, which defaults to a local File store.
    This preserves the historical fallback even if the deployment normally uses
    etcd, rather than re-raising the configuration read error. Affinity
    configuration-read failures are not swallowed by this fallback.
    """
    from agent_gateway.extensions.agentos.workspace_affinity import workspace_affinity_enabled

    settings: CronStoreSettings | None = None
    if workspace_affinity_enabled():
        if config is None:
            from agent_gateway.common.config import get_config

            config = get_config()
        settings = load_cron_store_settings(config)
        if settings.backend != "etcd" or not settings.endpoints:
            raise ValueError(
                "AgentOS workspace affinity requires a shared etcd cron store with endpoints"
            )

    if is_enterprise():
        _require_enterprise_database_host()
        from agent_gateway.cron.storage.db_store import GatewayDbCronJobStore

        logger.info("[Cron] gateway cron store: enterprise database")
        return GatewayDbCronJobStore()

    if settings is None:
        if config is None:
            try:
                from agent_gateway.common.config import get_config

                config = get_config()
            except Exception:
                config = {}
        settings = load_cron_store_settings(config)

    store = await create_store_from_settings(settings)
    logger.info("[Cron] gateway cron store: runtime file or etcd")
    return store
