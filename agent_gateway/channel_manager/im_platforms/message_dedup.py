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
        self._seen: OrderedDict[str, bool] = OrderedDict()

    def is_duplicate(self, message_id: str, *, provisional: bool = False) -> bool:
        """Record an ID in FIFO order, allowing a provisional entry to be confirmed once.

        A confirmation keeps the original FIFO position. Once confirmed, even
        a late provisional message is a duplicate.
        """
        was_provisional = self._seen.get(message_id)
        if was_provisional is not None and (provisional or not was_provisional):
            return True

        self._seen[message_id] = provisional
        while len(self._seen) > self._capacity:
            self._seen.popitem(last=False)
        return False

    def forget(self, message_id: str) -> None:
        """Drop one recorded ID so it can be admitted again.

        Needed by callers whose fact is reversible: an outbound terminal mark
        must not survive the same request becoming busy again.
        """
        self._seen.pop(message_id, None)

    def clear(self) -> None:
        """Forget every recorded ID."""
        self._seen.clear()
