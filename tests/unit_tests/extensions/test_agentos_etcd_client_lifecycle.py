# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Boundary tests for the shared AgentOS etcd client lifecycle."""

from __future__ import annotations

from typing import Any

import pytest

from agent_gateway.common.etcd.client import EtcdRangeResult
from agent_gateway.extensions.agentos.config_updater.client import ConfigUpdaterClient
from agent_gateway.extensions.agentos.registry_watcher.client import RegistryWatcherClient


class _FakeEtcd:
    def __init__(self) -> None:
        self.closed = False

    async def range(self, key: bytes, *, range_end: bytes | None = None) -> EtcdRangeResult:
        return EtcdRangeResult()

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("client_type", [ConfigUpdaterClient, RegistryWatcherClient])
async def test_agentos_etcd_clients_share_lazy_idempotent_lifecycle(
    client_type: type[ConfigUpdaterClient] | type[RegistryWatcherClient],
) -> None:
    clients = [_FakeEtcd(), _FakeEtcd()]
    calls: list[tuple[list[str], float]] = []

    def factory(endpoints: list[str], *, timeout: float) -> Any:
        calls.append((endpoints, timeout))
        return clients[len(calls) - 1]

    client = client_type(
        etcd_endpoints=["  ", " http://etcd.test:2379 "],
        fetch_timeout_seconds=3,
        etcd_client_factory=factory,
    )

    assert calls == []
    assert client.enabled is True

    await client.fetch_once()
    assert calls == [(["http://etcd.test:2379"], 3.0)]

    await client.aclose()
    assert clients[0].closed is True
    await client.aclose()

    await client.fetch_once()
    assert len(calls) == 2
    await client.aclose()
    assert clients[1].closed is True
