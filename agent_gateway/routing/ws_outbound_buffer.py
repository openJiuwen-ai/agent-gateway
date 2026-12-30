# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded outbound buffer for one WebSocket connection.

The ChannelManager dispatch loop serves every connection. Waiting there for a
slow peer holds back healthy connections, and skipping a frame lets the
client's resume cursor move past it, so the skipped frame is never replayed.
This buffer therefore decides synchronously whether a frame fits. The first
frame that does not fit overloads only its own connection: the connection
stops taking frames, drains what it already accepted and is closed with an
explicit reason.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from agent_gateway.config.websocket import WebSocketLimits

logger = logging.getLogger(__name__)

# "Try Again Later": the client reconnects and resumes from its cursor.
WS_OVERLOAD_CLOSE_CODE = 1013
# The stop reason is appended, so the browser can tell overload from a stalled write.
WS_OVERLOAD_CLOSE_REASON = "Outbound queue"


class OutboundEncodeError(ValueError):
    """A frame cannot be serialized, so the connection cannot continue its stream."""


class AdmitResult(str, Enum):
    ADMITTED = "admitted"
    NOTICES_EVICTION = "notices_evicted"
    NOTICE_DROPPED = "notice_dropped"
    OVERLOADED = "overloaded"
    CLOSED = "closed"


@dataclass(frozen=True)
class OutboundBudget:
    """Count and byte limits of one connection.

    One non-optional message larger than normal_bytes may use a separate
    slot through write completion. Smaller critical frames can use reserve.
    """

    normal_events: int = WebSocketLimits.outbound_queue_max_events
    normal_bytes: int = WebSocketLimits.outbound_queue_max_bytes
    reserve_events: int = 64
    reserve_bytes: int = 512 * 1024
    message_bytes: int = WebSocketLimits.agent_max_message_bytes


class _Item:
    __slots__ = ("data", "wire", "size", "replaceable", "from_reserve")

    def __init__(
        self, data: Any, wire: str, size: int, *, replaceable: bool, from_reserve: bool,
    ) -> None:
        self.data = data
        self.wire = wire
        self.size = size
        self.replaceable = replaceable
        self.from_reserve = from_reserve


class WsOutboundBuffer:
    """Queue-like FIFO that admits frames against :class:`OutboundBudget`.

    The writer consumes it like an ``asyncio.Queue``: ``get`` and ``get_nowait``
    hand out frames, ``finish_round`` returns the frames of one write round to
    the budget, and ``put_nowait(None)`` asks the writer to exit once drained.
    That request needs no free slot, so a full buffer can still be shut down,
    and it also ends admission: later frames get ``AdmitResult.CLOSED``.
    A frame counts against the budget until its write round finishes.

    ``on_evicted`` receives the data of every optional notice that a critical
    frame displaces, so the caller can settle what it attached to that frame.
    """

    def __init__(
        self,
        budget: OutboundBudget | None = None,
        on_evicted: Callable[[Any], None] | None = None,
    ) -> None:
        self.budget = budget or OutboundBudget()
        self._on_evicted = on_evicted
        self._queued: deque[_Item] = deque()
        self._inflight: list[_Item] = []
        self._normal_events = 0
        self._normal_bytes = 0
        self._reserve_events = 0
        self._reserve_bytes = 0
        self._large: _Item | None = None
        self._queued_notices = 0
        self._wakeup = asyncio.Event()
        self._close_requested = False
        self._stop_reason = ""
        self._stopped_at = 0.0
        self.admitted_events = 0
        self.rejected_events = 0
        self.dropped_notices = 0
        self.taken_events = 0
        self.unsent_events = 0
        self.peak_events = 0
        self.peak_bytes = 0

    @property
    def stop_reason(self) -> str:
        """Why the connection stopped taking frames; empty while it is healthy."""
        return self._stop_reason

    @property
    def stopped_at(self) -> float:
        """Monotonic time at which the connection stopped taking frames."""
        return self._stopped_at

    @property
    def close_requested(self) -> bool:
        """Whether the connection is being unregistered and the writer should just exit."""
        return self._close_requested

    @property
    def pending_events(self) -> int:
        return self._normal_events + self._reserve_events + int(self._large is not None)

    @property
    def pending_bytes(self) -> int:
        return self._normal_bytes + self._reserve_bytes + (self._large.size if self._large else 0)

    @staticmethod
    def encode(data: Any) -> tuple[str, int]:
        """Return the wire text of ``data`` and its size in UTF-8 bytes."""
        if isinstance(data, bytes):
            return data.decode("utf-8"), len(data)
        wire = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        return wire, len(wire.encode("utf-8"))

    def admit(self, data: Any, *, critical: bool = False, replaceable: bool = False) -> AdmitResult:
        """Append one frame if it fits the budget; never waits for space.

        ``replaceable`` frames are optional notices: they are dropped when the
        ordinary budget is full and make room for a critical frame first.
        """
        if self._close_requested:
            # 注销后到达的帧不再接纳，即使这条连接没有过载。
            self.rejected_events += 1
            return AdmitResult.CLOSED
        if self._stop_reason:
            self.rejected_events += 1
            return AdmitResult.OVERLOADED
        try:
            wire, size = self.encode(data)
        except (TypeError, ValueError) as exc:
            raise OutboundEncodeError(str(exc)) from exc
        from_reserve = False
        evicted = False
        if replaceable and size > min(self.budget.message_bytes, self.budget.normal_bytes):
            self.dropped_notices += 1
            return AdmitResult.NOTICE_DROPPED
        if size > self.budget.message_bytes:
            return self._overload("event_exceeds_budget")
        if size > self.budget.normal_bytes:
            if self._large is not None:
                return self._overload("large_message_pending")
        elif critical:
            if self._fits_normal(size):
                pass
            elif self._fits_reserve(size):
                from_reserve = True
            elif self._evict_notices() and (self._fits_normal(size) or self._fits_reserve(size)):
                from_reserve = not self._fits_normal(size)
                evicted = True
            else:
                return self._overload("critical_budget_exhausted")
        elif not self._fits_normal(size):
            if replaceable:
                self.dropped_notices += 1
                return AdmitResult.NOTICE_DROPPED
            return self._overload("normal_budget_exhausted")
        item = _Item(data, wire, size, replaceable=replaceable, from_reserve=from_reserve)
        self._charge(item)
        self._queued.append(item)
        self._queued_notices += int(item.replaceable)
        self.admitted_events += 1
        self.peak_events = max(self.peak_events, self.pending_events)
        self.peak_bytes = max(self.peak_bytes, self.pending_bytes)
        self._wakeup.set()
        return AdmitResult.NOTICES_EVICTION if evicted else AdmitResult.ADMITTED

    def mark_stopped(self, reason: str) -> None:
        """Stop taking frames for ``reason``; the writer drains and closes the socket."""
        if not self._stop_reason:
            self._stop_reason = reason
            self._stopped_at = time.monotonic()
            self._wakeup.set()

    async def get(self) -> Any:
        """Wait for the next frame, or ``None`` once nothing more will be delivered."""
        while not self._queued:
            if self._stop_reason or self._close_requested:
                return None
            self._wakeup.clear()
            await self._wakeup.wait()
        return self._pop()

    def get_nowait(self) -> Any:
        """Return the next frame or raise ``asyncio.QueueEmpty``."""
        if not self._queued:
            raise asyncio.QueueEmpty
        return self._pop()

    def wire_of(self, data: Any) -> str | None:
        """Return the text encoded at admission for ``data`` when it is in the current round."""
        for item in reversed(self._inflight):
            if item.data is data:
                return item.wire
        return None

    def finish_round(self, unsent: int = 0) -> None:
        """Give the frames of the finished write round back to the budget.

        ``unsent`` is the number of frames at the end of the round that the
        writer stopped before sending. They count as unsent, not as taken.
        """
        self.taken_events += len(self._inflight) - unsent
        self.unsent_events += unsent
        for item in self._inflight:
            self._release(item)
        self._inflight.clear()

    def put_nowait(self, item: Any) -> None:
        """Accept the ``None`` exit request regardless of the remaining budget.

        Frames already queued are still handed to the writer; frames that
        arrive afterwards are refused with ``AdmitResult.CLOSED``.
        """
        if item is not None:
            raise OutboundEncodeError("frames enter through admit()")
        self._close_requested = True
        self._wakeup.set()

    def empty(self) -> bool:
        return not self._queued

    def qsize(self) -> int:
        return len(self._queued)

    def _pop(self) -> Any:
        item = self._queued.popleft()
        if item.replaceable:
            self._queued_notices -= 1
        self._inflight.append(item)
        return item.data

    def can_coalesce_next(self) -> bool:
        """Keep the large slot out of merged stream messages in either order."""
        if not self._queued:
            return False
        if self._large is not None and (self._queued[0] is self._large or self._large in self._inflight):
            return False
        # A configurable backlog may now exceed the single-message limit.
        if self.budget.normal_bytes > self.budget.message_bytes:
            return sum(item.size for item in self._inflight) + self._queued[0].size <= self.budget.message_bytes
        return True

    def _charge(self, item: _Item) -> None:
        if item.size > self.budget.normal_bytes:
            self._large = item
        elif item.from_reserve:
            self._reserve_events += 1
            self._reserve_bytes += item.size
        else:
            self._normal_events += 1
            self._normal_bytes += item.size

    def _release(self, item: _Item) -> None:
        if item is self._large:
            self._large = None
        elif item.from_reserve:
            self._reserve_events -= 1
            self._reserve_bytes -= item.size
        else:
            self._normal_events -= 1
            self._normal_bytes -= item.size

    def _fits_normal(self, size: int) -> bool:
        return (
            self._normal_events + 1 <= self.budget.normal_events
            and self._normal_bytes + size <= self.budget.normal_bytes
        )

    def _fits_reserve(self, size: int) -> bool:
        return (
            self._reserve_events + 1 <= self.budget.reserve_events
            and self._reserve_bytes + size <= self.budget.reserve_bytes
        )

    def _evict_notices(self) -> bool:
        """Drop the queued optional notices and return whether any was dropped."""
        if not self._queued_notices:
            return False
        retained: deque[_Item] = deque()
        evicted: list[Any] = []
        for item in self._queued:
            if item.replaceable:
                self._release(item)
                self.dropped_notices += 1
                evicted.append(item.data)
            else:
                retained.append(item)
        self._queued = retained
        self._queued_notices = 0
        if self._on_evicted is not None:
            for data in evicted:
                self._on_evicted(data)
        return True

    def _overload(self, reason: str) -> AdmitResult:
        self.rejected_events += 1
        self.mark_stopped(reason)
        return AdmitResult.OVERLOADED
