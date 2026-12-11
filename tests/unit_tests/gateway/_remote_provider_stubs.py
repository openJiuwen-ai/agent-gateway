# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared unary test double for gateway remote provider unit tests."""

from __future__ import annotations

from typing import Any


class FakeUnary:
    """Captures fetch_agent_unary kwargs and replays a canned (ok, payload)."""

    def __init__(self, result: tuple[bool, dict[str, Any]] = (True, {})) -> None:
        self.captured: dict[str, Any] = {}
        self.result = result

    async def __call__(self, **kwargs: Any) -> tuple[bool, dict[str, Any]]:
        self.captured.update(kwargs)
        return self.result
