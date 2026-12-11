# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Boundary tests for the shared AgentOS etcd client lifecycle."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_gateway.common.etcd.client import EtcdRangeResult
from agent_gateway.extensions.agentos.client_lifecycle import EtcdWatcherServiceBase
from agent_gateway.extensions.agentos.config_updater.client import ConfigUpdaterClient
from agent_gateway.extensions.agentos.config_updater.service import ConfigUpdaterService
from agent_gateway.extensions.agentos.registry_watcher.client import (
    RegistryWatcherClient,
)
from agent_gateway.extensions.agentos.registry_watcher.service import (
    RegistryWatcherService,
)


class _FakeEtcd:
    def __init__(self) -> None:
        self.closed = False

    async def range(self, key: bytes, *, range_end: bytes | None = None) -> EtcdRangeResult:
        return EtcdRangeResult()

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("client_type", [ConfigUpdaterClient, RegistryWatcherClient])
async def test_agentos_etcd_clients_share_lazy_idempotent_lifecycle(
    client_type: type[ConfigUpdaterClient | RegistryWatcherClient],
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


class _FakeWatcherClient:
    def __init__(self) -> None:
        self.watch_called = asyncio.Event()
        self.cancelled = False
        self.closed = False

    async def watch_loop(self, _handler: Any) -> None:
        self.watch_called.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    "factory",
    [
        lambda endpoints, client: ConfigUpdaterService(
            etcd_endpoints=endpoints,
            config={},
            client=client,
        ),
        lambda endpoints, client: RegistryWatcherService(
            etcd_endpoints=endpoints,
            on_desired=lambda _desired: asyncio.sleep(0),
            client=client,
        ),
    ],
)
async def test_agentos_watcher_services_share_task_lifecycle(factory: Any) -> None:
    disabled = factory(["  ", ""], None)
    assert isinstance(disabled, EtcdWatcherServiceBase)
    assert disabled.enabled is False
    await disabled.start()
    await disabled.stop()

    fake_client = _FakeWatcherClient()
    service = factory([" http://etcd.test:2379 "], fake_client)
    assert service.enabled is True

    await service.start()
    await asyncio.wait_for(fake_client.watch_called.wait(), timeout=2)
    await service.start()

    await service.stop()
    assert fake_client.cancelled is True
    assert fake_client.closed is True
    await service.stop()
