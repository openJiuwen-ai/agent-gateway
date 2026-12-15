# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared fake etcd client for AgentOS extension unit tests."""

from __future__ import annotations

import asyncio

from agent_gateway.common.etcd.client import EtcdKv, EtcdRangeResult


class FakeEtcd:
    """Minimal stand-in for EtcdJsonClient: range, prefix watch and close."""

    def __init__(self) -> None:
        self.kvs: dict[bytes, tuple[bytes, int]] = {}
        self.revision = 1
        self.watch_queue: asyncio.Queue[list[EtcdKv] | None] = asyncio.Queue()
        self.watch_started = asyncio.Event()
        self.watch_start_revisions: list[int | None] = []
        self.range_calls = 0
        self.closed = False
        self.range_error: Exception | None = None

    def _matches(self, key: bytes, range_end: bytes | None) -> list[bytes]:
        if range_end is None:
            return [key] if key in self.kvs else []
        return sorted(item for item in self.kvs if key <= item < range_end)

    async def range(
        self,
        key: bytes,
        *,
        range_end: bytes | None = None,
    ) -> EtcdRangeResult:
        self.range_calls += 1
        if self.range_error is not None:
            raise self.range_error
        found: list[EtcdKv] = []
        for item in self._matches(key, range_end):
            value, mod_rev = self.kvs[item]
            found.append(EtcdKv(key=item, value=value, mod_revision=mod_rev))
        return EtcdRangeResult(kvs=found, revision=self.revision)

    async def watch_prefix(
        self,
        prefix: bytes,
        *,
        start_revision: int | None = None,
    ):
        self.watch_start_revisions.append(start_revision)
        self.watch_started.set()
        while True:
            batch = await self.watch_queue.get()
            if batch is None:
                return
            yield batch

    async def aclose(self) -> None:
        self.closed = True

    def set(self, key: str, value: str, mod_rev: int | None = None) -> None:
        mod_rev = self.revision if mod_rev is None else mod_rev
        self.kvs[key.encode()] = (value.encode(), mod_rev)
        self.revision = max(self.revision, mod_rev)

    def forget(self, key: str) -> None:
        self.kvs.pop(key.encode(), None)
