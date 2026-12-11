# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""memory_config 领域：整段 ``/memory``（不含 ``modes.claw.*.memory``）。"""

from __future__ import annotations

from typing import Any

from agent_gateway.config.section import (
    DbBodySectionCodec,
    SectionDocument,
    SectionDocumentRepository,
    YamlSectionCodec,
)
from agent_gateway.storage.protocols.persistent import PersistentStore

MEMORY_CONFIG_STORE_NAME = "memory_config"


def _ensure_forbidden_section(body: dict[str, Any]) -> dict[str, Any]:
    section = body.get("forbidden_memory_definition")
    if not isinstance(section, dict):
        section = {}
        body["forbidden_memory_definition"] = section
    return section


class MemoryConfigRepository(SectionDocumentRepository):
    """``memory_config`` 读写；不判断 edition。"""

    def __init__(
        self,
        store: PersistentStore,
        codec: YamlSectionCodec | DbBodySectionCodec,
        *,
        instance_id: str = "",
    ) -> None:
        super().__init__(
            store,
            codec,
            MEMORY_CONFIG_STORE_NAME,
            instance_id=instance_id,
        )

    async def set_forbidden_enabled(self, value: bool) -> SectionDocument:
        def _mutate(body: dict[str, Any]) -> None:
            _ensure_forbidden_section(body)["enabled"] = bool(value)

        return await self.mutate(_mutate)

    async def merge_forbidden(self, updates: dict[str, Any]) -> SectionDocument:
        def _mutate(body: dict[str, Any]) -> None:
            _ensure_forbidden_section(body).update(updates)

        return await self.mutate(_mutate)

    async def merge_forbidden_description(
        self, description: dict[str, str]
    ) -> SectionDocument:
        def _mutate(body: dict[str, Any]) -> None:
            section = _ensure_forbidden_section(body)
            current = section.get("description")
            if isinstance(current, dict) and description:
                section["description"] = {**current, **description}
            else:
                section["description"] = dict(description)

        return await self.mutate(_mutate)


__all__ = [
    "MEMORY_CONFIG_STORE_NAME",
    "MemoryConfigRepository",
]
