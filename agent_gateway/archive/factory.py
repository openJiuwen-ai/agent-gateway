# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""按配置创建归档存储后端和归档组件，做法与定时任务的 ``create_gateway_cron_store`` 相同。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from agent_gateway.archive.json_store import JsonFileArchiveStore
from agent_gateway.archive.service import RetentionArchive
from agent_gateway.archive.settings import (
    ArchiveSettings,
    load_archive_settings,
    missing_instance_id_warning,
    resolve_archive_instance_id,
)
from agent_gateway.archive.store_base import ArchiveStoreBackend

logger = logging.getLogger(__name__)


def create_archive_store(
    settings: ArchiveSettings,
    *,
    writer_instance_id: str | Callable[[], str] | None = None,
) -> ArchiveStoreBackend:
    """按 ``gateway.archive.store_backend`` 创建存储后端。

    ``writer_instance_id`` 为 None 表示只读不写，运维命令这样使用。配置了没有实现的
    后端时直接报错，不退回文件。
    """
    if settings.store_backend != "file":
        raise ValueError(
            "unsupported gateway.archive.store_backend="
            f"{settings.store_backend!r}; available: file"
        )
    return JsonFileArchiveStore(
        settings.directory,
        writer_instance_id=writer_instance_id,
        file_max_bytes=settings.file_max_bytes,
    )


def create_archive_service(config: dict[str, Any] | None = None) -> RetentionArchive | None:
    """创建归档组件。关闭 ``gateway.archive.enabled`` 时返回 None。"""
    if config is None:
        try:
            from agent_gateway.common.config import get_config

            config = get_config()
        except Exception:  # noqa: BLE001 - 读不到配置时按默认值工作
            config = {}
    settings = load_archive_settings(config)
    if not settings.enabled:
        logger.info("[Archive] disabled by gateway.archive.enabled")
        return None
    warning = missing_instance_id_warning(config)
    if warning:
        logger.warning("[Archive] %s", warning)
    store = create_archive_store(
        settings, writer_instance_id=resolve_archive_instance_id
    )
    return RetentionArchive(
        store, settings, instance_id=resolve_archive_instance_id
    )
