# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""AgentServerClient 扩展入口契约。

归属：接口 ABC 不进 ``e2a``（协议仓只含纯数据），由 gateway
实现侧持有；``AgentServerClient`` 的真源在 ``agent_gateway.southbound.clients.base``。

实现方各自持有具体 client，跨仓实例经组装期注入传递。
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Mapping
from typing import Any

from agent_gateway.southbound.clients.base import AgentServerClient
from agent_gateway.extensions.sdk.base import BaseExtension


class AgentServerClientExtension(BaseExtension):
    """扩展入口：持有真正的 `AgentServerClient` 实现，通过 `get_client()` 暴露。"""

    @abstractmethod
    def get_client(self) -> AgentServerClient:
        """返回与 AgentServer 通信使用的客户端实例。"""
        ...

    def create_config_updater(
        self,
        config: Mapping[str, Any],
        *,
        config_provider: Callable[[], Mapping[str, Any]],
    ) -> Any:
        """Return a deployment-specific updater for the Gateway lifecycle."""
        return None

    async def shutdown(self) -> None:
        """扩展关闭"""
        pass


__all__ = ["AgentServerClientExtension"]
