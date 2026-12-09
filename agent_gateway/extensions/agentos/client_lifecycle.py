# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared lazy lifecycle for AgentOS etcd clients."""

from __future__ import annotations

import ssl
from functools import partial
from typing import Callable

from agent_gateway.common.etcd.client import EtcdJsonClient


class EtcdClientLifecycle:
    """Own one lazily-created etcd client and close it idempotently."""

    def __init__(
        self,
        *,
        etcd_endpoints: list[str],
        fetch_timeout_seconds: float = 10.0,
        etcd_client_factory: Callable[..., EtcdJsonClient] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._endpoints = [
            str(item).strip() for item in etcd_endpoints if str(item).strip()
        ]
        self._timeout = float(fetch_timeout_seconds)
        self._factory = etcd_client_factory or partial(
            EtcdJsonClient, ssl_context=ssl_context
        )
        self._client: EtcdJsonClient | None = None

    @property
    def enabled(self) -> bool:
        """False when no endpoint is configured; the caller then skips watching."""
        return bool(self._endpoints)

    def _ensure_client(self) -> EtcdJsonClient:
        if self._client is None:
            self._client = self._factory(self._endpoints, timeout=self._timeout)
        return self._client

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            await client.aclose()


__all__ = ["EtcdClientLifecycle"]
