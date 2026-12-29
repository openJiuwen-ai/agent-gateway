# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Monotonic admission for versioned downlink frames.

The gateway forwards several families of frames that carry a *committed
revision*: the upstream session projection version (``runtime_state_revision``
plus the ``revision`` alias on Supervisor recovery frames) and other
independent counters. Consumers that assign state (the Web client) dedupe them
with their own monotonic gate, but append-only consumers - IM channels that
render every frame as one visible message - do not. This primitive lets the
gateway drop frames that are not newer than what it already published.

Two rules make it safe to apply broadly:

* A frame without a usable revision is always admitted, and never advances a
  watermark. Most status frames (team, expert-org, auto-harness, heartbeat,
  mailbox, cron) carry no revision at all, and a fabricated watermark would
  block the genuine frames that follow.
* The key is chosen by the caller, so unrelated revision spaces (trace
  watermarks, git-diff fingerprints, configuration optimistic locks) stay
  isolated even though they reuse the same field name.

The primitive holds no locks and performs no I/O: all callers run inside one
event loop and must keep their calls on that loop.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

#: Default number of independently tracked keys. One key per (event, session,
#: destination scope) keeps a busy deployment well below this bound.
DEFAULT_CAPACITY = 1024


class RevisionWatermark:
    """Track the highest admitted revision per key and drop anything not newer.

    Instances are not thread-safe. Create one per consumer and use it from a
    single event loop.
    """

    __slots__ = ("_capacity", "_marks")

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        if capacity < 1:
            raise ValueError("capacity must be greater than zero")
        self._capacity = capacity
        self._marks: OrderedDict[tuple[str, ...], int] = OrderedDict()

    def admit(self, key: tuple[str, ...], revision: object) -> bool:
        """Return whether a frame for *key* is new enough to publish.

        Args:
            key: Opaque partition chosen by the caller. Frames are only
                comparable when their keys are equal.
            revision: Raw revision field read from the frame. Accepts an int or
                an integral float; anything else (missing, ``bool``, negative,
                non-numeric) is treated as absent.

        Returns:
            ``True`` when the frame should be published, ``False`` when it
            repeats or predates an already admitted revision. An admitted frame
            advances the watermark; an absent revision is admitted without
            advancing it.
        """
        normalized = normalize_revision(revision)
        if normalized is None:
            return True
        previous = self._marks.get(key)
        if previous is not None and normalized <= previous:
            return False
        self._marks[key] = normalized
        self._marks.move_to_end(key)
        while len(self._marks) > self._capacity:
            self._marks.popitem(last=False)
        return True

    def peek(self, key: tuple[str, ...]) -> int | None:
        """Return the admitted watermark for *key*, or ``None`` when unset."""
        return self._marks.get(key)

    def clear(self) -> None:
        """Forget every watermark."""
        self._marks.clear()

    def __len__(self) -> int:
        return len(self._marks)


def normalize_revision(value: Any) -> int | None:
    """Coerce a revision field to a non-negative ``int``.

    ``bool`` is rejected even though it subclasses ``int``: ``True`` in a
    revision field is a malformed frame, not revision 1. Integral floats are
    accepted because some producers serialize the counter through JSON floats.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if not value.is_integer() or value < 0:
            return None
        return int(value)
    return None


def read_revision(payload: dict[str, Any], metadata: dict[str, Any] | None = None) -> int | None:
    """Read the session projection revision carried by one decoded frame.

    The upstream ``chat.processing_status`` wire shape puts the business fields
    in ``body.delta`` and keeps a copy of the revision in ``metadata``; the
    gateway decodes the former into ``payload`` and merges the latter into
    ``metadata``. Read order matters:

    1. ``payload["runtime_state_revision"]`` - the canonical field.
    2. ``payload["revision"]`` - alias emitted only by the Supervisor recovery
       frame, where it carries the same value. It is the last resort because
       unrelated producers reuse the bare name for git-diff strings,
       configuration optimistic locks and schema versions.
    3. ``metadata["runtime_state_revision"]`` - the wire copy.

    ``goal_revision`` is deliberately not read: it is a Goal generation token
    that starts at 0 and does not advance for most Goal updates, so using it as
    a session watermark would permanently suppress later state frames.
    """
    candidates: list[Any] = []
    if isinstance(payload, dict):
        candidates.append(payload.get("runtime_state_revision"))
        candidates.append(payload.get("revision"))
    if isinstance(metadata, dict):
        candidates.append(metadata.get("runtime_state_revision"))
    for candidate in candidates:
        normalized = normalize_revision(candidate)
        if normalized is not None:
            return normalized
    return None


__all__ = ["DEFAULT_CAPACITY", "RevisionWatermark", "normalize_revision", "read_revision"]
