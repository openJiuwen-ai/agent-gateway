# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""etcd range + watch for the registry's 3rd-agent image records.

Emits the *full* desired ``{agent_type: port}`` map: once after the initial
range, then on every watch event. Emitting the whole map (rather than per-key
deltas) keeps the consumer idempotent and makes reconnect alignment trivial.
"""

from __future__ import annotations

import logging
import ssl
from typing import Awaitable, Callable

from agent_gateway.common.etcd.client import EtcdJsonClient, prefix_range_end
from agent_gateway.extensions.agentos.client_lifecycle import (
    DEFAULT_FETCH_TIMEOUT,
    EtcdClientLifecycle,
)
from agent_gateway.extensions.agentos.registry_watcher import registry_prefix
from agent_gateway.extensions.agentos.registry_watcher.decode import decode_record

logger = logging.getLogger(__name__)

# on_change receives the full desired ``{agent_type: port}`` map.
DesiredHandler = Callable[[dict[str, int]], Awaitable[None]]


class RegistryWatcherClient(EtcdClientLifecycle):
    """Range + watch the registry prefix; emit the desired port map."""

    def __init__(
        self,
        *,
        etcd_endpoints: list[str],
        namespace: str | None = None,
        fetch_timeout_seconds: float = DEFAULT_FETCH_TIMEOUT,
        etcd_client_factory: Callable[..., EtcdJsonClient] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(
            etcd_endpoints=etcd_endpoints,
            fetch_timeout_seconds=fetch_timeout_seconds,
            etcd_client_factory=etcd_client_factory,
            ssl_context=ssl_context,
        )
        self._prefix = registry_prefix(namespace).encode("utf-8")

    async def fetch_once(self) -> dict[str, int]:
        """Read the whole prefix once into ``{agent_type: port}``."""
        desired, _revision = await self._fetch_with_revision()
        return desired

    async def _fetch_with_revision(self) -> tuple[dict[str, int], int]:
        """Range the prefix and return ``(desired, snapshot_revision)``."""
        result = await self._ensure_client().range(
            self._prefix, range_end=prefix_range_end(self._prefix)
        )
        desired: dict[str, int] = {}
        for kv in result.kvs:
            decoded = decode_record(kv.value, kv.key.decode("utf-8", "replace"))
            if decoded is not None:
                desired[decoded[0]] = decoded[1]
        return desired, int(result.revision or 0)

    async def watch_loop(self, on_change: DesiredHandler) -> None:
        """Emit the desired map, then on every change; reconnect with backoff.

        The etcd key is an opaque ``image_<sid>`` (one per version), so a delta
        cannot be mapped back to a ``name``. Every event therefore re-ranges the
        whole prefix and emits the rebuilt map; a reconnect re-ranges too, so
        events missed while the stream was down are reconciled.
        """
        async def refresh() -> tuple[bytes, int]:
            desired, revision = await self._fetch_with_revision()
            await on_change(dict(desired))
            return self._prefix, revision

        await self._watch_with_retry(
            refresh=refresh,
            on_batch=lambda _prefix, _events: refresh(),
            logger=logger,
            tag="RegistryWatcher",
        )


__all__ = ["RegistryWatcherClient", "DesiredHandler"]
