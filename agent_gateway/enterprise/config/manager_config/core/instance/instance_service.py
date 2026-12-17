# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Gateway 实例启动辅助（无主动心跳）。

存活由 Manager 周期探活本机 ``/api/health`` 确认。
"""

from __future__ import annotations

import logging

from ...infrastructure.config import Settings, get_settings
from ...infrastructure.public_endpoint import resolve_public_endpoint

logger = logging.getLogger(__name__)


def resolve_manager_http_base(cfg: Settings | None = None) -> str:
    cfg = cfg or get_settings()
    return (cfg.gateway_manager_http_url or "").strip().rstrip("/")


class InstanceService:
    """启动时确保企业库连接可用。"""

    def __init__(self, cfg: Settings | None = None) -> None:
        self._cfg = cfg or get_settings()

    async def start(self) -> None:
        try:
            from agent_gateway.enterprise.db.database import Database

            Database.current()
        except Exception:  # noqa: BLE001
            logger.debug("[InstanceService] Database.current failed", exc_info=True)
            return
        logger.info(
            "[InstanceService] endpoint=%s (Manager health-probes this Gateway)",
            resolve_public_endpoint(self._cfg),
        )

    async def stop(self) -> None:
        return
