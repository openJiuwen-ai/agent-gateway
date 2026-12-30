# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""permissions_config 领域：整段 ``/permissions``。"""

from __future__ import annotations

from agent_gateway.config.section import (
    SectionDocumentRepository,
    YamlSectionCodec,
)
from agent_gateway.storage.protocols.persistent import PersistentStore

PERMISSIONS_CONFIG_STORE_NAME = "permissions_config"


class PermissionsConfigRepository(SectionDocumentRepository):
    """``permissions_config`` 读写；不判断 edition。"""

    def __init__(
        self,
        store: PersistentStore,
        codec: YamlSectionCodec,
        *,
        instance_id: str = "",
    ) -> None:
        super().__init__(
            store,
            codec,
            PERMISSIONS_CONFIG_STORE_NAME,
            instance_id=instance_id,
        )


__all__ = [
    "PERMISSIONS_CONFIG_STORE_NAME",
    "PermissionsConfigRepository",
]
