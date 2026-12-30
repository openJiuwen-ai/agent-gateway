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

# The enterprise AgentServer reads the stored harness level at startup.
HARNESS_LOG_LEVEL_FIELD = "harness"
LOGGING_STORED_FIELDS = LOGGING_LEVEL_FIELDS + (HARNESS_LOG_LEVEL_FIELD,)
YAML_LOGGING_LEVEL_FIELDS = LOGGING_LEVEL_FIELDS + ("permissions",)
YAML_LOGGING_STORED_FIELDS = YAML_LOGGING_LEVEL_FIELDS + (HARNESS_LOG_LEVEL_FIELD,)
LOGGING_CONFIG_STORE_NAME = "logging_config"
_GATEWAY_FILES = {"gateway", "channel", "agent_server", "permissions", "full"}


def _update_file_level(section: dict[str, Any], service: str, name: str, value: Any) -> bool:
    scoped = section.get(service)
    if not isinstance(scoped, dict):
        return False
    files = scoped.get("files")
    for levels_key, levels in (("files", files), (None, scoped)):
        if not isinstance(levels, dict):
            continue
        for key in (f"{name}.log", name):
            if key in levels:
                updated = copy(scoped)
                if levels_key is None:
                    updated[key] = value
                else:
                    updated[levels_key] = copy(levels)
                    updated[levels_key][key] = value
                section[service] = updated
                return True
    return False


def merge_yaml_logging_levels(section: dict[str, Any], updates: dict[str, Any]) -> None:
    """Update YAML levels in place while preserving their placement and sibling keys."""
    for key, value in updates.items():
        if key in _GATEWAY_FILES:
            if _update_file_level(section, "gateway", key, value):
                continue
            server = section.get("server")
            if key in ("agent_server", "permissions") and isinstance(server, dict) and key in server:
                section["server"] = {**server, key: value}
                continue
            gateway = section.get("gateway")
            scoped = copy(gateway) if isinstance(gateway, dict) else {}
            if isinstance(gateway, str):
                scoped["gateway"] = gateway
            files = scoped.get("files")
            scoped["files"] = {**(files if isinstance(files, dict) else {}), f"{key}.log": value}
            section["gateway"] = scoped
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
        fields = YAML_LOGGING_STORED_FIELDS if self.stores_yaml else LOGGING_STORED_FIELDS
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
