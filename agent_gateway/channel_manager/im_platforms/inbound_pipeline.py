# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared IM inbound pipeline: admission order and request field contract.

Platform SDK parsing, signature verification, group/attachment edge handling and
content shape stay in each channel. This module centralizes only what the IM
platform families must agree on:

- admission order: deduplication runs before the allowlist gate;
- bounded deduplication keyed by an explicit per-platform identifier;
- the common ``Message`` request fields (id/type/channel/session/params/
  timestamp/ok/req_method/is_stream), with platform-specific fields passed
  through unchanged.
"""

from __future__ import annotations

import time
from typing import Any

from e2a.message import Message, ReqMethod

from agent_gateway.channel_manager.im_platforms.message_dedup import MessageDeduplicator


class InboundAdmission:
    """Per-channel inbound admission state: bounded dedup plus optional allowlist."""

    def __init__(self, deduplicator: MessageDeduplicator | None = None) -> None:
        self._deduplicator = deduplicator or MessageDeduplicator()

    def reject_duplicate(self, dedup_key: str) -> bool:
        """Record the key and report whether this event is a replay.

        An empty key means the platform gave no stable identifier; such events
        are admitted and never recorded, matching the pre-existing per-platform
        fallbacks.
        """
        if not dedup_key:
            return False
        return self._deduplicator.is_duplicate(dedup_key)


def build_inbound_message(
    *,
    channel_id: str,
    message_id: str,
    session_id: str | None,
    content: str,
    params: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    is_stream: bool = False,
    **fields: Any,
) -> Message:
    """Assemble a northbound inbound request with the shared field contract.

    ``params`` defaults to ``{"content": content, "query": content}``; platforms
    that carry files or additional parameters pass their final ``params``.
    Extra platform fields (provider/chat_id/user_id/...) are forwarded as-is, so
    migrating a platform here does not change its observable message shape.
    """
    return Message(
        id=message_id,
        type="req",
        channel_id=channel_id,
        session_id=session_id,
        params=params if params is not None else {"content": content, "query": content},
        timestamp=time.time(),
        ok=True,
        req_method=ReqMethod.CHAT_SEND,
        is_stream=is_stream,
        metadata=metadata,
        **fields,
    )


__all__ = ["InboundAdmission", "build_inbound_message"]
