# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Budget conservation and deterministic expiry under a shared clock."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_gateway.storage.cache import CacheManager, CachePolicy, MemoryBudget, Usage, get_cache_manager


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


def test_optional_process_manager(monkeypatch):
    monkeypatch.delenv('GATEWAY_CACHE_ENABLED', raising=False)
    assert get_cache_manager() is None
    monkeypatch.setenv('GATEWAY_CACHE_ENABLED', '1')
    manager = get_cache_manager()
    assert manager is not None and get_cache_manager() is manager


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
