# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared GatewayRuntime test doubles for extensions_v2 unit tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any


class FakeChannel:
    """Minimal WebChannel stand-in used by GatewayRuntime tests."""

    channel_id = "web"

    def __init__(self, routing: dict[str, str] | None = None, ws_id: str | None = None) -> None:
        self.responses: list[dict[str, Any]] = []
        self._ids: dict[int, str] = {}
        self._routing = None if routing is None else dict(routing)
        self._ws_id = ws_id

    async def ensure_ws_id(self, ws: Any) -> str:
        if self._ws_id is not None:
            if not getattr(ws, "_jiuwen_ws_id", ""):
                setattr(ws, "_jiuwen_ws_id", self._ws_id)
            return getattr(ws, "_jiuwen_ws_id", self._ws_id)
        key = id(ws)
        if key not in self._ids:
            self._ids[key] = f"ws-{len(self._ids) + 1}"
            setattr(ws, "_jiuwen_ws_id", self._ids[key])
        return self._ids[key]

    def connection_user_id(self, ws: Any) -> str | None:
        return getattr(ws, "_user", None)

    def routing_identity(self, ws: Any) -> dict[str, str]:
        if self._routing is not None:
            return dict(self._routing)
        return dict(getattr(ws, "_web_routing", {}) or {})

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append(
            {"id": req_id, "ok": ok, "payload": payload or {}, "error": error, "code": code}
        )


class FakeOutbound:
    """Captures synthetic frames injected through an HTTP trigger point."""

    def __init__(self, ws_id: str = "http-1") -> None:
        self.frames: list[dict[str, Any]] = []
        self._jiuwen_ws_id = ws_id

    def accept_frame(self, frame: dict[str, Any]) -> None:
        self.frames.append(frame)


def make_ws(user: str | None = None, web_routing: dict[str, str] | None = None) -> SimpleNamespace:
    """Return a minimal websocket stand-in, optionally carrying a user/routing."""
    ws = SimpleNamespace(closed=False)
    if user is not None:
        ws._user = user
    if web_routing is not None:
        ws._web_routing = dict(web_routing)
    return ws
