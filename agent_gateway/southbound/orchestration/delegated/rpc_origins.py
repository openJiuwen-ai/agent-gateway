# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Remember which Pod must receive each reverse RPC reply."""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass

_RpcKey = tuple[str, str]  # (session_id, jsonrpc_id)


@dataclass(frozen=True)
class _RpcOrigin:
    base_url: str
    expires_at: float


class RpcOriginTable:
    """Per-client, single-use reply destinations for pending Pod requests."""

    TTL_SECONDS = 30 * 60
    MAX_ENTRIES = 8192

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger
        self._entries: OrderedDict[_RpcKey, _RpcOrigin] = OrderedDict()

    def remember(self, key: _RpcKey, base_url: str) -> _RpcOrigin:
        now = time.monotonic()
        self._prune(now)
        origin = _RpcOrigin(base_url, now + self.TTL_SECONDS)
        self._entries[key] = origin
        self._entries.move_to_end(key)
        if len(self._entries) > self.MAX_ENTRIES:
            self._entries.popitem(last=False)
        return origin

    def rollback(self, key: _RpcKey, origin: _RpcOrigin) -> None:
        """A failed push must not undo a newer registration for the same key."""
        if self._entries.get(key) is origin:
            del self._entries[key]

    def consume(self, key: _RpcKey) -> _RpcOrigin:
        """Take the destination before sending. Never retry a reply on another Pod."""
        now = time.monotonic()
        # An expired exact match must fail, even if another session has the same ID.
        origin = self._entries.pop(key, None)
        self._prune(now)
        if origin is None and key[1]:
            origin = self._consume_unique_fallback(key)
        if origin is None or origin.expires_at <= now:
            raise RuntimeError("Reverse RPC origin Pod is unavailable")
        return origin

    def _consume_unique_fallback(self, key: _RpcKey) -> _RpcOrigin | None:
        session_id, rpc_id = key
        matches = [candidate for candidate in self._entries if candidate[1] == rpc_id]
        if len(matches) > 1:
            self._logger.error(
                "[RuntimeRouted] reverse RPC origin ambiguous: jsonrpc_id=%s candidates=%s",
                rpc_id,
                sorted(self._entries[c].base_url for c in matches),
            )
            raise RuntimeError(
                f"Reverse RPC origin Pod is ambiguous: jsonrpc_id={rpc_id} candidates={len(matches)}"
            )
        # Legacy pushes or replies may omit the session ID. Never cross two explicit sessions.
        if matches and not (session_id and matches[0][0]):
            return self._entries.pop(matches[0])
        return None

    def active_base_urls(self) -> Iterator[str]:
        self._prune(time.monotonic())
        for origin in self._entries.values():
            yield origin.base_url

    def clear(self) -> None:
        self._entries.clear()

    def _prune(self, now: float) -> None:
        while self._entries:
            oldest = next(iter(self._entries.values()))
            if oldest.expires_at > now:
                break
            self._entries.popitem(last=False)
