# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Boundary tests for the shared AgentOS etcd client lifecycle."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from agent_gateway.common.etcd.client import (
    EtcdError,
    EtcdKv,
    EtcdRangeResult,
    EtcdWatchReconciled,
)
from agent_gateway.extensions.agentos.client_lifecycle import (
    EtcdClientLifecycle,
    EtcdWatcherServiceBase,
)
from agent_gateway.extensions.agentos.config_updater.client import ConfigUpdaterClient
from agent_gateway.extensions.agentos.config_updater.service import ConfigUpdaterService
from agent_gateway.extensions.agentos.registry_watcher.client import (
    RegistryWatcherClient,
)
from agent_gateway.extensions.agentos.registry_watcher.service import (
    RegistryWatcherService,
)
from tests.unit_tests.extensions._fake_etcd import FakeEtcd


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


async def test_shared_watch_recovers_from_snapshot_and_resets_only_for_accepted_batches(monkeypatch):
    fake = FakeEtcd()
    client = EtcdClientLifecycle(
        etcd_endpoints=["http://etcd.test"], etcd_client_factory=lambda endpoints, timeout: fake,
    )
    starts = []
    delays = []
    deliveries = []

    async def refresh():
        if len(starts) == 11:
            raise asyncio.CancelledError
        return b"config", len(starts)

    async def watch(prefix, *, start_revision=None):
        starts.append((prefix, start_revision))
        if len(starts) == 8:
            raise EtcdWatchReconciled("scheduled refresh")
        if len(starts) == 10:
            yield [EtcdKv(key=b"config-backup", value=b"ignored")]
        if len(starts) == 11:
            yield [EtcdKv(key=b"config", value=b"accepted")]

    async def deliver(value):
        deliveries.append(value)
        raise EtcdError("delivery failed")

    def on_batch(prefix, events):
        return deliver(events[0].value) if events[0].key == prefix else None

    async def record_sleep(delay):
        delays.append(delay)
        if len(delays) > 10:
            pytest.fail("unexpected extra retry")

    monkeypatch.setattr(fake, "watch_prefix", watch)
    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    with pytest.raises(asyncio.CancelledError):
        await client._watch_with_retry(
            refresh=refresh, on_batch=on_batch, logger=logging.getLogger(__name__), tag="SharedWatch",
        )

    assert starts == [(b"config", rev) for rev in [None, *range(2, 12)]]
    assert delays == [2, 4, 8, 16, 32, 60, 60, 2, 4, 2]
    assert deliveries == [b"accepted"]


@pytest.mark.parametrize(
    ("client_type", "tag"),
    [(ConfigUpdaterClient, "ConfigUpdater"), (RegistryWatcherClient, "RegistryWatcher")],
)
async def test_watch_retries_are_capped_and_reconcile_resets_without_sleep(
    client_type, tag, monkeypatch, caplog,
):
    fake = FakeEtcd()
    fake.revision = 0
    client = client_type(
        etcd_endpoints=["http://etcd.test"], etcd_client_factory=lambda endpoints, timeout: fake,
    )
    watch_prefix = fake.watch_prefix
    delays = []
    snapshots = []

    def watch(prefix, *, start_revision=None):
        fake.revision += 1
        if fake.revision == 8:
            raise EtcdWatchReconciled("periodic refresh")
        if fake.revision > 9:
            raise asyncio.CancelledError
        fake.watch_queue.put_nowait(None)
        return watch_prefix(prefix, start_revision=start_revision)

    async def record_sleep(delay):
        delays.append(delay)
        if len(delays) > 8:
            raise asyncio.CancelledError

    async def receive(value):
        snapshots.append(value)

    monkeypatch.setattr(fake, "watch_prefix", watch)
    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    with pytest.raises(asyncio.CancelledError):
        await client.watch_loop(receive)

    assert delays == [2, 4, 8, 16, 32, 60, 60, 2]
    assert fake.watch_start_revisions == [None, 2, 3, 4, 5, 6, 7, 9]
    assert fake.range_calls == 10
    assert snapshots == ([{}] * 10 if client_type is RegistryWatcherClient else [])
    assert [r.getMessage() for r in caplog.records if r.name == client_type.__module__] == [
        f"[{tag}] watch/connect retry in {delay:.1f}s: etcd watch stream ended"
        for delay in delays
    ]


@pytest.mark.parametrize(
    ("client_type", "expected_delays"),
    [(ConfigUpdaterClient, [2, 4, 2]), (RegistryWatcherClient, [2, 2, 2])],
)
async def test_only_relevant_events_reset_backoff_before_delivery(
    client_type, expected_delays, monkeypatch,
):
    fake = FakeEtcd()
    client = client_type(
        etcd_endpoints=["http://etcd.test"], etcd_client_factory=lambda endpoints, timeout: fake,
    )
    delays = []
    delivered = []

    async def watch(prefix, *, start_revision=None):
        if len(delays) == 1:
            yield [EtcdKv(key=prefix + b"-backup", value=b"")]
        elif len(delays) == 2:
            yield [EtcdKv(key=prefix, value=b"gateway: {}", mod_revision=4)]

    async def receive(value):
        delivered.append(value)
        if fake.range_calls == (3 if client_type is ConfigUpdaterClient else 5):
            raise EtcdError("delivery failed")

    async def record_sleep(delay):
        delays.append(delay)
        if len(delays) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(fake, "watch_prefix", watch)
    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    with pytest.raises(asyncio.CancelledError):
        await client.watch_loop(receive)
    assert delays == expected_delays
    if client_type is ConfigUpdaterClient:
        assert [item.mod_revision for item in delivered] == [4]
    else:
        assert delivered == [{}] * 5  # Three snapshots and two event-driven reads.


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


_watcher_services = pytest.mark.parametrize(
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


@_watcher_services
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


class _ClosingClient(_FakeWatcherClient):
    def __init__(self) -> None:
        super().__init__()
        self.closing = asyncio.Event()
        self.release = asyncio.Event()
        self.starts = 0
        self.closes = 0
        self.finish_watch = False
        self.fail_close = False

    async def watch_loop(self, handler: Any) -> None:
        self.starts += 1
        if not self.finish_watch:
            await super().watch_loop(handler)

    async def aclose(self) -> None:
        self.closes += 1
        self.closing.set()
        await self.release.wait()
        if self.fail_close:
            raise RuntimeError("close failed")
        self.closed = True


@_watcher_services
@pytest.mark.parametrize("interruptions", [0, 1, 2])
async def test_watcher_stop_joins_cleanup_before_return_or_cancellation(factory: Any, interruptions: int) -> None:
    client = _ClosingClient()
    service = factory(["http://etcd.test:2379"], client)
    await service.start()
    await asyncio.wait_for(client.watch_called.wait(), 2)
    first = asyncio.create_task(service.stop())
    waiters = [first]
    try:
        await asyncio.wait_for(client.closing.wait(), 2)
        second = asyncio.create_task(service.stop())
        waiters.append(second)
        await asyncio.sleep(0)
        for _ in range(interruptions):
            first.cancel()
            await asyncio.sleep(0)
        await service.start()
        await asyncio.sleep(0)
        assert not first.done() and not second.done()
        assert client.starts == 1 and not client.closed
    finally:
        client.release.set()
        await asyncio.gather(*waiters, return_exceptions=True)
        await service.stop()
    assert first.cancelled() == bool(interruptions)
    assert second.result() is None
    assert client.closed and client.closes == 1

    client.watch_called.clear()
    await service.start()
    await asyncio.wait_for(client.watch_called.wait(), 2)
    await service.stop()
    assert client.starts == client.closes == 2


@_watcher_services
@pytest.mark.parametrize("fail_close", [False, True])
async def test_watcher_stop_during_natural_exit_observes_close(factory: Any, fail_close: bool) -> None:
    client = _ClosingClient()
    client.finish_watch = True
    client.fail_close = fail_close
    service = factory(["http://etcd.test:2379"], client)
    await service.start()
    await asyncio.wait_for(client.closing.wait(), 2)
    stop = asyncio.create_task(service.stop())
    await asyncio.sleep(0)
    client.release.set()
    if fail_close:
        with pytest.raises(RuntimeError, match="close failed"):
            await stop
    else:
        await stop
        assert client.closed
    assert client.closes == 1
    client.finish_watch = client.fail_close = False
    await service.start()
    await asyncio.wait_for(client.watch_called.wait(), 2)
    await service.stop()
    assert client.starts == client.closes == 2


@_watcher_services
async def test_watcher_stop_before_first_turn_allows_restart(factory: Any) -> None:
    client = _FakeWatcherClient()
    service = factory(["http://etcd.test:2379"], client)
    await service.start()
    await service.stop()
    assert not client.watch_called.is_set()
    await service.start()
    await asyncio.wait_for(client.watch_called.wait(), 2)
    await service.stop()
    assert client.closed


@pytest.mark.parametrize("kind", ["registry", "config"])
async def test_watcher_stop_from_delivery_does_not_join_itself(kind: str) -> None:
    endpoints = ["http://etcd.test:2379"]
    delivered = asyncio.Event()

    async def stop_from_callback(_value):
        delivered.set()
        await service.stop()

    class DeliveringClient(_ClosingClient):
        async def watch_loop(self, handler: Any) -> None:
            if kind == "registry":
                await handler({"openclaw": 19107})
            else:
                await handler(SimpleNamespace(section={"agent_sandbox": {"idle_timeout": 120}}, mod_revision=1))
            await asyncio.Event().wait()

    client = DeliveringClient()
    if kind == "registry":
        service = RegistryWatcherService(etcd_endpoints=endpoints, client=client, on_desired=stop_from_callback)
    else:
        service = ConfigUpdaterService(
            etcd_endpoints=endpoints, config={}, client=client, refresh_handler=stop_from_callback,
        )
    await service.start()
    await asyncio.wait_for(delivered.wait(), 2)
    await asyncio.wait_for(client.closing.wait(), 2)
    client.release.set()
    await service.stop()
    assert client.closed and client.closes == 1
