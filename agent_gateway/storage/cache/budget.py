# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Atomic byte and entry limits shared by independently owned consumers."""

from dataclasses import dataclass
from threading import RLock


@dataclass(frozen=True, slots=True)
class Usage:
    bytes: int
    entries: int


def _validate(size: int, entries: int) -> None:
    if type(size) is not int or type(entries) is not int or min(size, entries) < 0:
        raise ValueError("size and entries must be non-negative integers")


class MemoryBudget:
    """A child charges its ancestors atomically. Only release locally acquired units."""

    def __init__(self, max_bytes: int, max_entries: int, *, parent: 'MemoryBudget | None' = None):
        _validate(max_bytes, max_entries)
        if not max_bytes or not max_entries:
            raise ValueError("budget limits must be positive")
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self._lock = parent._lock if parent else RLock()
        self._path = (self, *parent._path) if parent else (self,)
        self._bytes = self._entries = 0
        self._own_bytes = self._own_entries = 0

    def usage(self) -> Usage:
        with self._lock:
            return Usage(self._bytes, self._entries)

    def try_reserve(self, size: int, entries: int = 1) -> bool:
        _validate(size, entries)
        with self._lock:
            for node in self._path:
                if node._bytes + size > node.max_bytes or node._entries + entries > node.max_entries:
                    return False
            for node in self._path:
                node._bytes += size
                node._entries += entries
            self._own_bytes += size
            self._own_entries += entries
            return True

    def release(self, size: int, entries: int = 1) -> None:
        _validate(size, entries)
        with self._lock:
            if size > self._own_bytes or entries > self._own_entries:
                raise ValueError("release exceeds locally reserved units")
            for node in self._path:
                node._bytes -= size
                node._entries -= entries
            self._own_bytes -= size
            self._own_entries -= entries
