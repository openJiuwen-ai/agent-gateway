# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-binding RPC correlation. Link objects are unique for each socket generation."""
import asyncio


class PendingTable:
    def __init__(self, limit: int):
        self.limit = limit
        self.items = {}

    def reserve(self, link, request_id, local, remote) -> asyncio.Future:
        key = (link, request_id)
        if len(self.items) >= self.limit or key in self.items:
            raise BufferError("No free request slot")
        future = asyncio.get_running_loop().create_future()
        self.items[key] = local, remote, future
        return future

    def complete(self, link, request_id, local, remote, value) -> bool:
        entry = self.items.get((link, request_id))
        if not entry or entry[:2] != (local, remote) or entry[2].done():
            return False
        entry[2].set_result(value)
        return True

    def discard(self, link, request_id) -> None:
        entry = self.items.pop((link, request_id), None)
        if entry:
            if entry[2].done() and not entry[2].cancelled():
                entry[2].exception()
            else:
                entry[2].cancel()

    def lost(self, link) -> None:
        for (current, key), (_, _, future) in list(self.items.items()):
            if current is link:
                del self.items[current, key]
                if not future.done():
                    future.set_exception(ConnectionError("Link lost, delivery unknown"))
