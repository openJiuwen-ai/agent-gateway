# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared outbound plain-text extraction for IM platform channels."""

from __future__ import annotations

from e2a.message import EventType, Message


def extract_im_outgoing_text(
    msg: Message,
    *,
    strip: bool = True,
    include_payload_error: bool = False,
) -> str:
    """Extract outbound plain text from an E2A ``Message``.

    Supports ``HEALTH_CHECK_RELAY`` payloads, ``payload.content`` (string or
    dict with ``output``), optional ``payload.error`` fallback, ``params.content``,
    and bare string ``payload`` values.
    """
    raw_payload = getattr(msg, "payload", None)
    payload = raw_payload if isinstance(raw_payload, dict) else None
    text = ""

    if msg.event_type == EventType.HEALTH_CHECK_RELAY and payload is not None:
        health_check = payload.get("health_check")
        if health_check:
            text = str(health_check)
            return text.strip() if strip else text

    if payload is not None:
        if "content" in payload:
            content = payload.get("content")
            if isinstance(content, dict):
                text = str(content.get("output", content))
            else:
                text = str(content or "")
            return text.strip() if strip else text
        if include_payload_error and payload.get("error"):
            text = str(payload.get("error"))
            return text.strip() if strip else text

    if msg.params and "content" in msg.params:
        text = str(msg.params.get("content") or "")
        return text.strip() if strip else text

    if isinstance(raw_payload, str):
        return raw_payload.strip() if strip else raw_payload

    return ""


__all__ = ["extract_im_outgoing_text"]
