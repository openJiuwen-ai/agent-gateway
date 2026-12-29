# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Local caches for replaceable values. No I/O under the shared metadata lock."""

from __future__ import annotations

import asyncio
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

from .budget import MemoryBudget, Usage

_INLINE_EVICTIONS = 16
_SWEEP_BATCH = 128

K = TypeVar("K")
V = TypeVar("V")


@dataclass(frozen=True, slots=True)
class CachePolicy:
    max_entries: int
    max_bytes: int
    idle_ttl_seconds: float | None = None

    def __post_init__(self) -> None:
        ttl = self.idle_ttl_seconds
        if ttl is not None and (not math.isfinite(ttl) or ttl <= 0):
            raise ValueError("idle TTL must be finite and positive")


@dataclass(slots=True)
class _Entry(Generic[V]):
    value: V
    size: int
    accessed: float


@dataclass(frozen=True, slots=True)
class CacheStats:
    usage: Usage
    hits: int
    misses: int
    evictions: int
    rejected: int


class ManagedCache(Generic[K, V]):
    """Synchronous clean-value LRU. A miss is None; values must not mutate in place."""

    def __init__(self, owner: CacheManager, policy: CachePolicy, weigh: Callable[[K, V], int]):
        self._owner = owner
        self._lock = owner._lock
        self._closed = False
        self._clock = owner._clock
        self._budget = MemoryBudget(policy.max_bytes, policy.max_entries, parent=owner._budget)
        self._ttl = policy.idle_ttl_seconds
        self._weigh = weigh
        self._data: OrderedDict[K, _Entry[V]] = OrderedDict()
        self._hits = self._misses = self._evictions = self._rejected = 0

    def stats(self) -> CacheStats:
        with self._lock:
            return CacheStats(self._budget.usage(), self._hits, self._misses, self._evictions, self._rejected)

    def _expired(self, entry: _Entry[V], now: float) -> bool:
        return self._ttl is not None and now - entry.accessed >= self._ttl

    def get(self, key: K, *, touch: bool = True) -> V | None:
        with self._lock:
            now = self._clock()
            entry = self._data.get(key)
            if entry is None or self._expired(entry, now):
                if entry is not None:
                    self._drop(key)
                self._misses += 1
                return None
            if touch:
                entry.accessed = now
                self._data.move_to_end(key)
            self._hits += 1
            return entry.value

    def _measure(self, key: K, value: V) -> int:
        if value is None:
            raise ValueError("None is reserved for misses")
        size = self._weigh(key, value)
        if type(size) is not int or size <= 0:
            raise ValueError("entry weight must be a positive integer")
        return size

    def put(self, key: K, value: V, *, touch: bool = True) -> bool:
        """Return False to bypass caching; callers must retain a recoverable source."""
        size = self._measure(key, value)
        with self._lock:
            return self._put_locked(key, value, size, touch=touch)

    def _put_locked(self, key: K, value: V, size: int, *, touch: bool) -> bool:
        if self._closed:
            raise RuntimeError("Cache domain is closed")
        old = self._data.get(key)
        if not touch and old is not None:
            delta = size - old.size
            if self._expired(old, self._clock()) or (delta > 0 and not self._budget.try_reserve(delta, 0)):
                self.delete(key)
                self._rejected += 1
                return False
            if delta < 0:
                self._budget.release(-delta, 0)
            self._data[key] = _Entry(value, size, old.accessed)
            return True
        # A refused replacement must never expose a stale clean copy.
        self.delete(key)
        if size > min(self._budget.max_bytes, self._owner._budget.max_bytes):
            self._rejected += 1
            return False
        # A large miss must not drain thousands of entries on the request thread.
        remaining = _INLINE_EVICTIONS
        while not self._budget.try_reserve(size):
            if not remaining:
                self._rejected += 1
                self._owner._request_sweep()
                return False
            remaining -= 1
            usage = self._budget.usage()
            if usage.entries >= self._budget.max_entries or usage.bytes + size > self._budget.max_bytes:
                self._drop(next(iter(self._data)))
            elif not self._owner._evict_one():
                self._rejected += 1
                return False
        self._data[key] = _Entry(value, size, self._clock())
        return True

    def replace_if_same(self, key: K, expected: V, value: V) -> bool:
        """Refresh a still-current object without renewing its idle lifetime."""
        with self._lock:
            old = self._data.get(key)
            if old is None or old.value is not expected:
                return False
        # Weigh outside the lock. The same value may have been reinserted
        # in a different entry while the refresh was in flight.
        size = self._measure(key, value)
        with self._lock:
            if self._data.get(key) is not old:
                return False
            return self._put_locked(key, value, size, touch=False)

    def _drop(self, key: K) -> None:
        self.delete(key)
        self._evictions += 1

    def delete(self, key: K) -> bool:
        with self._lock:
            entry = self._data.pop(key, None)
            if entry is None:
                return False
            self._budget.release(entry.size)
            return True

    def clear(self) -> None:
        with self._lock:
            usage = self._budget.usage()
            self._data.clear()
            self._budget.release(usage.bytes, usage.entries)

    def expire(self) -> list[K]:
        with self._lock:
            now = self._clock()
            removed = []
            while self._data:
                key, entry = next(iter(self._data.items()))
                if not self._expired(entry, now):
                    break
                self._drop(key)
                removed.append(key)
            return removed

    def items(self) -> list[tuple[K, V]]:
        with self._lock:
            self.expire()
            return [(key, entry.value) for key, entry in self._data.items()]


class CacheManager:
    """Coordinates domains using a monotonic clock. Sweep in bounded maintenance batches."""

    def __init__(self, max_bytes: int = 512 * 1024**2, max_entries: int = 100_000, *,
                 clock: Callable[[], float] = time.monotonic, high: float = .8, low: float = .6):
        if not 0 < low < high <= 1:
            raise ValueError("expected 0 < low < high <= 1")
        self._budget = MemoryBudget(max_bytes, max_entries)
        self._clock = clock
        # Domains and their budget tree share one reentrant metadata lock.
        self._lock = self._budget._lock
        self._domains: dict[str, ManagedCache] = {}
        self._high = high
        self._low = low
        self._loop: asyncio.AbstractEventLoop | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._wake: asyncio.Handle | None = None
        self._reclaiming = False

    def start(self) -> None:
        """Schedule bounded maintenance on the owning event loop, once."""
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._loop is loop and self._timer is not None and not self._timer.cancelled():
                return
            if self._loop is not None and self._loop is not loop and not self._loop.is_closed():
                raise RuntimeError("Cache manager is active on another event loop")
            self._cancel_callbacks()
            self._loop = loop
            self._timer = loop.call_later(30, self._tick)

    def _request_sweep(self) -> None:
        # Called under the manager lock, potentially from a non-loop thread.
        if self._loop is not None and self._wake is None and not self._loop.is_closed():
            self._wake = self._loop.call_soon_threadsafe(self._tick)

    def _tick(self) -> None:
        with self._lock:
            if self._loop is None:
                return
            self._cancel_callbacks()
            removed = self.sweep()
            delay = 0.05 if removed == _SWEEP_BATCH else 30
            self._timer = self._loop.call_later(delay, self._tick)

    def _cancel_callbacks(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._wake is not None:
            self._wake.cancel()
            self._wake = None

    def stop(self) -> None:
        """Cancel maintenance and retire all handles. Register fresh domains on restart."""
        with self._lock:
            self._loop = None
            self._cancel_callbacks()
            for cache in self._domains.values():
                cache._closed = True
                cache.clear()
            self._domains.clear()
            self._reclaiming = False

    def register(self, name: str, policy: CachePolicy, weigh: Callable[[K, V], int]) -> ManagedCache[K, V]:
        with self._lock:
            if not name.strip() or name in self._domains:
                raise ValueError("cache domain must be unique and non-empty")
            cache = ManagedCache(self, policy, weigh)
            self._domains[name] = cache
            return cache

    def usage(self) -> Usage:
        return self._budget.usage()

    def stats(self) -> dict[str, CacheStats]:
        with self._lock:
            return {name: cache.stats() for name, cache in self._domains.items()}

    def _evict_one(self, *, expired_only: bool = False) -> bool:
        now = self._clock()
        victim = None
        for cache in self._domains.values():
            if not cache._data:
                continue
            key, entry = next(iter(cache._data.items()))
            if cache._expired(entry, now):
                cache._drop(key)
                return True
            if victim is None or entry.accessed < victim[0]:
                victim = (entry.accessed, cache, key)
        if expired_only or victim is None:
            return False
        victim[1]._drop(victim[2])
        return True

    def sweep(self, limit: int = _SWEEP_BATCH) -> int:
        with self._lock:
            removed = 0
            while removed < limit:
                usage = self.usage()
                ratio = max(usage.bytes / self._budget.max_bytes, usage.entries / self._budget.max_entries)
                if ratio >= self._high:
                    self._reclaiming = True
                elif ratio <= self._low:
                    self._reclaiming = False
                if not self._evict_one(expired_only=not self._reclaiming):
                    break
                removed += 1
            return removed
