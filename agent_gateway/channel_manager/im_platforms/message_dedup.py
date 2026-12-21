"""Bounded FIFO deduplication for message identifiers and render markers.

Inbound IM delivery uses it to drop repeated platform message ids; the
gateway outbound path and the Feishu channel use it for "this terminal was
already published / rendered" marks, which are the same shape of question.
"""

from collections import OrderedDict


class MessageDeduplicator:
    """Track recently seen IDs and answer whether one is a repeat.

    Instances are not thread-safe. Use each instance within one thread's event
    loop, or synchronize calls externally when sharing it across threads.
    """

    def __init__(self, capacity: int = 1000) -> None:
        if capacity < 1:
            raise ValueError("capacity must be greater than zero")
        self._capacity = capacity
        self._seen: OrderedDict[str, None] = OrderedDict()

    def is_duplicate(self, message_id: str) -> bool:
        """Return whether an ID has been seen, recording new IDs in FIFO order."""
        if message_id in self._seen:
            return True

        self.remember(message_id)
        return False

    def remember(self, message_id: str) -> None:
        """Record an ID as seen without reporting whether it was already present."""
        if message_id in self._seen:
            return
        self._seen[message_id] = None
        while len(self._seen) > self._capacity:
            self._seen.popitem(last=False)

    def contains(self, message_id: str) -> bool:
        """Return whether an ID has been recorded, without recording it."""
        return message_id in self._seen

    def forget(self, message_id: str) -> None:
        """Drop one recorded ID so it can be admitted again.

        Needed by callers whose fact is reversible: an outbound terminal mark
        must not survive the same request becoming busy again.
        """
        self._seen.pop(message_id, None)

    def clear(self) -> None:
        """Forget every recorded ID."""
        self._seen.clear()
