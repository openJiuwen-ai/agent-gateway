# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""logging_config 领域：整段 ``/logging``。"""

from __future__ import annotations

from copy import copy
from typing import Any

from e2a.logging_config import LOGGING_LEVEL_FIELDS

from agent_gateway.config.section import (
    DbFlatSectionCodec,
    SectionDocument,
    SectionDocumentRepository,
    YamlSectionCodec,
)
from agent_gateway.storage.protocols.persistent import PersistentStore

# 只入库。不进入 update_gateway_log_levels，避免被根 logger 的 min() 纳入。
HARNESS_LOG_LEVEL_FIELD = "harness"
LOGGING_STORED_FIELDS = LOGGING_LEVEL_FIELDS + (HARNESS_LOG_LEVEL_FIELD,)
# The enterprise logging_config row follows the E2A field list. YAML also accepts permissions.
YAML_LOGGING_LEVEL_FIELDS = LOGGING_LEVEL_FIELDS + ("permissions",)
LOGGING_CONFIG_STORE_NAME = "logging_config"


def merge_yaml_logging_levels(section: dict[str, Any], updates: dict[str, Any]) -> None:
    """Update YAML levels in place while preserving their placement and sibling keys."""
    for key, value in updates.items():
        server = section.get("server")
        if key in ("agent_server", "permissions") and isinstance(server, dict) and key in server:
            updated = copy(server)
            updated[key] = value
            section["server"] = updated
            continue
        current = section.get(key)
        if isinstance(current, dict):
            updated = copy(current)
            updated[key] = value
            section[key] = updated
        else:
            section[key] = value


class LoggingConfigRepository(SectionDocumentRepository):
    """``logging_config`` 读写；不判断 edition。"""

    def __init__(
        self,
        store: PersistentStore,
        codec: YamlSectionCodec | DbFlatSectionCodec,
        *,
        instance_id: str = "",
    ) -> None:
        super().__init__(
            store,
            codec,
            LOGGING_CONFIG_STORE_NAME,
            instance_id=instance_id,
        )

    async def merge_levels(self, updates: dict[str, Any]) -> SectionDocument:
        fields = (
            YAML_LOGGING_LEVEL_FIELDS + (HARNESS_LOG_LEVEL_FIELD,)
            if self.stores_yaml else LOGGING_STORED_FIELDS
        )
        cleaned = {
            key: value
            for key, value in updates.items()
            if key in fields and value is not None
        }
        if self.stores_yaml:
            return await self.mutate(lambda body: merge_yaml_logging_levels(body, cleaned))
        return await self.merge(cleaned)

    @property
    def stores_yaml(self) -> bool:
        return isinstance(self._codec, YamlSectionCodec)


__all__ = [
    "HARNESS_LOG_LEVEL_FIELD",
    "LOGGING_CONFIG_STORE_NAME",
    "LOGGING_LEVEL_FIELDS",
    "LOGGING_STORED_FIELDS",
    "LoggingConfigRepository",
]
