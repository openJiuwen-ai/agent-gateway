# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for AgentOS config updater client; uses fake etcd, no network."""

from __future__ import annotations

import asyncio

import pytest

from agent_gateway.extensions.agentos.config_updater.client import ConfigUpdaterClient
from agent_gateway.common.etcd.client import EtcdError, EtcdKv
from tests.unit_tests.extensions._fake_etcd import FakeEtcd

KEY = "/agentos/config/data-plane"


def _client(fake: FakeEtcd, **kwargs) -> ConfigUpdaterClient:
    return ConfigUpdaterClient(
        etcd_endpoints=["http://etcd.test:2379"],
        etcd_client_factory=lambda endpoints, timeout=10.0: fake,
        **kwargs,
    )


# --------------------------------------------------------------------------
# enabled / factory
# --------------------------------------------------------------------------

def test_enabled_false_without_endpoints():
    client = ConfigUpdaterClient(etcd_endpoints=[])
    assert client.enabled is False


def test_enabled_true_with_endpoints():
    assert _client(FakeEtcd()).enabled is True


# --------------------------------------------------------------------------
# fetch_once
# --------------------------------------------------------------------------

async def test_fetch_once_returns_none_when_key_absent():
    fake = FakeEtcd()
    assert await _client(fake).fetch_once() is None


async def test_fetch_once_decodes_section_and_metadata():
    fake = FakeEtcd()
    fake.set(
        KEY,
        "gateway:\n  agent_sandbox:\n    idle_timeout: 120\n    cpu: 2000\n    memory: 4096\n  tool_sandbox:\n    idle_timeout: 300\n    cpu: 1000\n    memory: 2048\n_version: 1\n_revision: 3\n",
        7,
    )
    fetched = await _client(fake).fetch_once()

    assert fetched is not None
    assert fetched.section == {
        "agent_sandbox": {"idle_timeout": 120, "cpu": 2000, "memory": 4096},
        "tool_sandbox": {"idle_timeout": 300, "cpu": 1000, "memory": 2048},
    }
    assert fetched.metadata == {"_version": 1, "_revision": 3}
    assert fetched.mod_revision == 7


async def test_fetch_once_ignores_neighbouring_prefix_key():
    # A prefix-range read would also match this; the exact-key filter must not.
    fake = FakeEtcd()
    fake.set(KEY + "-backup", "gateway:\n  agent_sandbox:\n    cpu: 1\n", 9)
    assert await _client(fake).fetch_once() is None


async def test_fetch_once_propagates_transport_error():
    fake = FakeEtcd()
    fake.range_error = EtcdError("boom")
    with pytest.raises(EtcdError):
        await _client(fake).fetch_once()


async def test_fetch_once_parse_error_yields_empty_section():
    fake = FakeEtcd()
    fake.set(KEY, "gateway: [unclosed\n", 2)
    fetched = await _client(fake).fetch_once()

    assert fetched is not None
    assert fetched.section == {}
    assert fetched.mod_revision == 2


# --------------------------------------------------------------------------
# watch_loop
# --------------------------------------------------------------------------

async def test_watch_loop_pulls_once_before_watching():
    fake = FakeEtcd()
    fake.set(KEY, "gateway:\n  agent_sandbox:\n    cpu: 2000\n", 5)
    seen: list[int] = []

    async def on_event(fetched):
        seen.append(fetched.mod_revision)

    client = _client(fake)
    task = asyncio.create_task(client.watch_loop(on_event))
    await asyncio.wait_for(fake.watch_started.wait(), timeout=2)

    assert seen == [5]  # initial full pull
    assert fake.watch_start_revisions == [fake.revision + 1]

    fake.set(KEY, "gateway:\n  agent_sandbox:\n    cpu: 4000\n", 6)
    await fake.watch_queue.put(
        [EtcdKv(key=KEY.encode(), value=fake.kvs[KEY.encode()][0], mod_revision=6)]
    )
    await asyncio.sleep(0.05)

    assert seen == [5, 6]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_watch_loop_filters_neighbour_key_events():
    fake = FakeEtcd()
    seen: list[int] = []

    async def on_event(fetched):
        seen.append(fetched.mod_revision)

    client = _client(fake)
    task = asyncio.create_task(client.watch_loop(on_event))
    await asyncio.wait_for(fake.watch_started.wait(), timeout=2)

    # Only a neighbouring key changed -> must be ignored.
    await fake.watch_queue.put(
        [
            EtcdKv(
                key=(KEY + "-backup").encode(),
                value=b"gateway:\n  agent_sandbox:\n    cpu: 1\n",
                mod_revision=9,
            )
        ]
    )
    await asyncio.sleep(0.05)

    assert seen == []
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_watch_loop_repulls_after_stream_ends(monkeypatch):
    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.client_lifecycle._CONNECT_INITIAL_DELAY", 0,
    )
    fake = FakeEtcd()
    fake.set(KEY, "gateway:\n  agent_sandbox:\n    cpu: 2000\n", 5)
    seen: list[int] = []

    async def on_event(fetched):
        seen.append(fetched.mod_revision)

    client = _client(fake)
    task = asyncio.create_task(client.watch_loop(on_event))
    await asyncio.wait_for(fake.watch_started.wait(), timeout=2)
    assert seen == [5]

    # A change made while the stream is down is also picked up by the fresh
    # full pull performed before the replacement watch is established.
    fake.set(KEY, "gateway:\n  agent_sandbox:\n    cpu: 8000\n", 8)
    fake.watch_started.clear()
    await fake.watch_queue.put(None)  # end the stream -> loop reconnects

    await asyncio.wait_for(fake.watch_started.wait(), timeout=2)
    assert seen == [5, 8]
    assert fake.watch_start_revisions == [6, 9]

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_watch_loop_catches_change_between_range_and_watch():
    fake = FakeEtcd()
    fake.revision = 5
    fake.set(KEY, "gateway:\n  agent_sandbox:\n    cpu: 2000\n", 5)
    seen: list[int] = []

    async def on_event(fetched):
        seen.append(fetched.mod_revision)
        if fetched.mod_revision == 5:
            fake.revision = 6
            fake.set(KEY, "gateway:\n  agent_sandbox:\n    cpu: 4000\n", 6)
            await fake.watch_queue.put(
                [EtcdKv(key=KEY.encode(), value=fake.kvs[KEY.encode()][0], mod_revision=6)]
            )

    client = _client(fake)
    task = asyncio.create_task(client.watch_loop(on_event))
    await asyncio.wait_for(fake.watch_started.wait(), timeout=2)
    await asyncio.sleep(0.05)

    assert fake.watch_start_revisions == [6]
    assert seen == [5, 6]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_watch_loop_uses_latest_exact_event_in_batch():
    fake = FakeEtcd()
    seen: list[int] = []

    async def on_event(fetched):
        seen.append(fetched.mod_revision)

    task = asyncio.create_task(_client(fake).watch_loop(on_event))
    await asyncio.wait_for(fake.watch_started.wait(), timeout=2)
    await fake.watch_queue.put(
        [
            EtcdKv(key=KEY.encode(), value=b"gateway: {}\n", mod_revision=2),
            EtcdKv(key=KEY.encode(), value=b"gateway: {}\n", mod_revision=3),
        ]
    )
    await asyncio.sleep(0.05)

    assert seen == [3]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_watch_loop_retries_config_key_encoding_errors(monkeypatch):
    fake = FakeEtcd()
    delays = []

    async def stop_at_retry(delay):
        delays.append(delay)
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop_at_retry)
    with pytest.raises(asyncio.CancelledError):
        await _client(fake, key="\ud800").watch_loop(lambda _: asyncio.sleep(0))

    assert delays == [2]
    assert fake.range_calls == 0
