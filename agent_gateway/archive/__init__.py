# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""内存数据沉淀：记录在业务上不再需要之后，先写入归档存储，成功后才从内存移除。

接入方实现 ``ArchiveSource``，归档组件 ``RetentionArchive`` 负责收集、排队、写入、
回执和背压；真正保存记录的是 ``ArchiveStoreBackend`` 的实现，首版只有 JSON 文件后端。
"""

from agent_gateway.archive.factory import create_archive_service, create_archive_store
from agent_gateway.archive.service import RetentionArchive
from agent_gateway.archive.settings import ArchiveSettings, load_archive_settings
from agent_gateway.archive.source import ArchiveSource
from agent_gateway.archive.store_base import ArchiveStoreBackend
from agent_gateway.archive.types import (
    ArchiveFilter,
    ArchiveRecord,
    ArchiveStats,
    ArchiveVerifyReport,
)

__all__ = [
    "ArchiveFilter",
    "ArchiveRecord",
    "ArchiveSettings",
    "ArchiveSource",
    "ArchiveStats",
    "ArchiveStoreBackend",
    "ArchiveVerifyReport",
    "RetentionArchive",
    "create_archive_service",
    "create_archive_store",
    "load_archive_settings",
]
