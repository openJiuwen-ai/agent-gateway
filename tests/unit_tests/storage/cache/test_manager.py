# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Budget conservation and deterministic expiry under a shared clock."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from agent_gateway.storage.cache import CacheManager, CachePolicy, CacheStats, MemoryBudget, Usage


def test_budget_rejects_without_partial_charge():
    root = MemoryBudget(10, 2)
    child = MemoryBudget(8, 2, parent=root)
    assert child.try_reserve(8)
    assert not child.try_reserve(1)
    assert not root.try_reserve(3)
    assert root.try_reserve(2)
    assert not child.try_reserve(0)
    with pytest.raises(ValueError):
        root.release(10, 2)
    assert root.usage() == Usage(10, 2)
    child.release(8)
    root.release(2)
    assert root.usage() == Usage(0, 0)


def test_parallel_admission():
    root = MemoryBudget(51, 20)
    children = [MemoryBudget(40, 10, parent=root) for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        accepted = list(pool.map(lambda i: children[i % 4].try_reserve(3), range(100)))
    assert sum(accepted) == 17
    assert sum(child.usage().bytes for child in children) == 51


@pytest.mark.parametrize('invalid', [-1, float('inf'), 0.5, True])
def test_invalid_units(invalid):
    with pytest.raises(ValueError):
        MemoryBudget(100, 5).try_reserve(invalid)


def test_lru_and_cross_domain_byte_limit():
    ticks = iter(range(100))
    manager = CacheManager(6, 4, clock=lambda: next(ticks))
    a, b = [manager.register(name, CachePolicy(2, 6), lambda k, v: len(v)) for name in ('a', 'b')]
    a.put(1, '1')
    a.put(2, '2')
    assert a.get(1) == '1'
    a.put(3, '3')
    assert a.get(2) is None
    b.put(1, 'abcd')
    a.get(1)
    b.put(2, 'b')
    assert a.items() == [(1, '1')]
    assert a.stats().evictions == 2
    assert not b.put(1, 'too big')
    assert b.get(1) is None
    assert b.stats().rejected == 1
    assert manager.usage() == Usage(2, 2)
    a.clear()
    b.clear()
    assert manager.usage() == Usage(0, 0)


def test_refresh_respects_identity_and_original_expiry():
    now = 0
    manager = CacheManager(clock=lambda: now)
    cache = manager.register('test', CachePolicy(3, 10, 5), lambda k, v: len(v))
    cache.put(1, 'a')
    previous = cache.get(1)
    now = 4
    assert cache.replace_if_same(1, previous, 'long')
    assert not cache.replace_if_same(1, previous, 'stale')
    assert manager.usage() == Usage(4, 1)
    assert cache.get(1, touch=False) == 'long'
    now = 5
    assert manager.sweep() == 1
    assert manager.usage() == Usage(0, 0)


def test_batched_watermarks():
    manager = CacheManager(100, 10)
    cache = manager.register('small', CachePolicy(10, 100), lambda k, v: 1)
    for i in range(8):
        cache.put(i, i)
    assert manager.sweep(1) == 1
    assert manager.sweep() == 1
    assert manager.sweep() == 0
    assert manager.stats()['small'].usage == Usage(6, 6)
    with pytest.raises(ValueError):
        manager.register('small', CachePolicy(1, 1), lambda k, v: 1)


@pytest.mark.parametrize('cross_domain', [False, True])
def test_large_admission_bounds_inline_eviction_and_invalidates_old_value(cross_domain):
    manager = CacheManager(100, 100)
    a = manager.register('a', CachePolicy(100, 100), lambda k, v: v)
    b = manager.register('b', CachePolicy(100, 100), lambda k, v: v) if cross_domain else a
    for key in range(99):
        a.put(key, 1)
    b.put('target', 1)
    assert not b.put('target', 50)
    assert b.get('target') is None
    assert a.stats().evictions == 16
    assert b.stats().rejected == 1
    assert manager.usage() == Usage(83, 83)


async def test_saturated_put_wakes_background_once_and_stop_cancels_it():
    manager = CacheManager(1000, 1000)
    cache = manager.register('test', CachePolicy(1000, 1000), lambda k, v: v)
    for key in range(1000):
        cache.put(key, 1)
    manager.start()
    try:
        assert not cache.put('big', 500)
        wake = manager._wake
        assert wake is not None
        assert not cache.put('big', 500)
        assert manager._wake is wake
        await asyncio.sleep(0)
        assert manager.usage() == Usage(840, 840)
        assert not cache.put('big', 500)
        pending = manager._wake
    finally:
        manager.stop()
    assert pending.cancelled()
    assert manager.usage() == Usage(0, 0)


async def test_restart_drops_clean_copies_and_cancels_timer():
    manager = CacheManager()
    cache = manager.register('a', CachePolicy(2, 2), lambda k, v: 1)
    cache.put(1, 'old')
    manager.start()
    handle = manager._timer
    manager.start()
    assert manager._timer is handle
    manager.stop()
    assert handle.cancelled() and manager.usage() == Usage(0, 0)
    manager.start()
    assert manager._timer is not handle and cache.get(1) is None
    manager.stop()


def test_refresh_rechecks_entry_after_unlocked_weigh():
    started, resume = Event(), Event()
    manager = CacheManager()
    policy = CachePolicy(3, 10)
    old, refreshed = object(), object()

    def weigh(key, value):
        if value is refreshed:
            started.set()
            assert resume.wait(5)
        return 1

    a = manager.register('a', policy, weigh)
    b = manager.register('b', policy, weigh)
    a.put(1, old)
    b.put(2, old)
    with ThreadPoolExecutor(2) as pool:
        refresh = pool.submit(a.replace_if_same, 1, old, refreshed)
        try:
            assert started.wait(2)
            assert pool.submit(b.get, 2).result(timeout=2) is old
            # Reinsert the very same value under a new entry identity.
            assert pool.submit(a.put, 1, old).result(timeout=2)
        finally:
            resume.set()
        assert not refresh.result(timeout=2)
    assert a.get(1) is old
    assert manager.usage() == Usage(2, 2)


def test_stop_retires_old_handles_and_allows_name_reuse():
    manager = CacheManager(2, 1)
    policy = CachePolicy(1, 2)
    old = manager.register('a', policy, lambda k, v: 1)
    assert old.put(1, 'old')
    manager.stop()
    manager.stop()
    assert manager.stats() == {}
    new = manager.register('a', policy, lambda k, v: 2)
    assert new.put(1, 'new')
    with pytest.raises(RuntimeError, match='closed'):
        old.put(2, 'stale')
    assert not old.replace_if_same(1, 'old', 'stale')
    assert new.get(1) == 'new'
    assert manager.usage() == Usage(2, 1)
    assert isinstance(new.stats(), CacheStats)


def test_domains_and_budget_tree_share_lock_under_concurrent_eviction():
    manager = CacheManager(8, 8)
    domains = [manager.register(str(i), CachePolicy(4, 4), lambda k, v: 1) for i in range(4)]
    assert all(c._budget._lock is manager._lock is manager._budget._lock for c in domains)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: domains[i % 4].put(i, i), range(200)))
    assert manager.usage() == Usage(8, 8)
    assert sum(c.stats().usage.entries for c in domains) == 8
    manager.stop()
    assert manager.usage() == Usage(0, 0)


def test_start_replaces_timer_from_closed_loop():
    manager = CacheManager()

    async def start():
        manager.start()
        return manager._timer

    first = asyncio.run(start())
    second = asyncio.run(start())
    assert first.cancelled() and first is not second
    manager.stop()
    assert second.cancelled()
