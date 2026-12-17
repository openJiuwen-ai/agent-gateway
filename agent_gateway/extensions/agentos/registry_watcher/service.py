# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Own the registry watcher task and hand the desired port map to the Gateway."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from agent_gateway.extensions.agentos.client_lifecycle import EtcdWatcherServiceBase
from agent_gateway.extensions.agentos.registry_watcher.client import (
    RegistryWatcherClient,
)

logger = logging.getLogger(__name__)

# Receives the full desired ``{agent_type: port}`` map.
ApplyHandler = Callable[[dict[str, int]], Awaitable[None]]


class RegistryWatcherService(EtcdWatcherServiceBase):
    """Watch the registry prefix; apply the desired map via an injected callback."""

    _log_tag = "RegistryWatcher"
    _task_name = "registry-watcher"

    def __init__(
        self,
        *,
        etcd_endpoints: list[str],
        on_desired: ApplyHandler,
        namespace: str | None = None,
        client: RegistryWatcherClient | None = None,
    ) -> None:
        super().__init__(etcd_endpoints=etcd_endpoints, logger=logger)
        self._namespace = namespace
        self._on_desired = on_desired
        self._client = client

    def _build_watch_coro(self) -> Awaitable[None]:
        client = self._client or RegistryWatcherClient(
            etcd_endpoints=self._endpoints,
            namespace=self._namespace,
            ssl_context=self._ssl_context,
        )
        return self._watch(client)

    async def _watch(self, client: RegistryWatcherClient) -> None:
        async def _apply(desired: dict[str, int]) -> None:
            try:
                await self._on_desired(dict(desired))
            except Exception:  # noqa: BLE001 - never take the gateway down
                logger.exception("[RegistryWatcher] apply failed")

        try:
            await client.watch_loop(_apply)
        except Exception as exc:  # noqa: BLE001 - watcher must not crash the gateway
            logger.warning("[RegistryWatcher] watcher exited: %s", exc)
        finally:
            await client.aclose()
            self._clear_current_task()


__all__ = ["ApplyHandler", "RegistryWatcherService"]
