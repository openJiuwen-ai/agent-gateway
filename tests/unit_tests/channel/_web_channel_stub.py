# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared WebChannel test doubles used by multiple unit tests."""

from __future__ import annotations

import json
from typing import Any


class RecordingWebSocket:
    """Fake WebSocket that decodes and records frames sent by a channel."""

    def __init__(self) -> None:
        self.sent_frames: list[dict[str, Any]] = []
        self.remote_address = ("127.0.0.1", 12345)

    async def send(self, data: str) -> None:
        self.sent_frames.append(json.loads(data))


def build_web_request(
    *,
    req_id: str,
    method: str,
    params: dict[str, Any] | None = None,
) -> str:
    """Build a WebChannel JSON-RPC ``req`` frame."""
    return json.dumps(
        {
            "type": "req",
            "id": req_id,
            "method": method,
            "params": params or {},
        },
        ensure_ascii=False,
    )
