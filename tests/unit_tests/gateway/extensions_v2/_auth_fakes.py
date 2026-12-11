# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared web channel and outbound fakes for gateway auth extension tests."""


class FakeChannel:
    channel_id = "web"

    def __init__(self, ws_id: str = "ws-auth") -> None:
        self.responses: list[dict] = []
        self.ws_id = ws_id

    async def ensure_ws_id(self, ws) -> str:
        if not getattr(ws, "_jiuwen_ws_id", ""):
            ws._jiuwen_ws_id = self.ws_id
        return ws._jiuwen_ws_id

    def connection_user_id(self, ws):
        return getattr(ws, "_user", None)

    def routing_identity(self, ws):
        return dict(getattr(ws, "_web_routing", {}) or {})

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append(
            {"id": req_id, "ok": ok, "payload": payload or {}, "error": error, "code": code}
        )


class FakeOutbound:
    def __init__(self, http_id: str = "http-1") -> None:
        self.frames: list[dict] = []
        self._jiuwen_ws_id = http_id

    def accept_frame(self, frame: dict) -> None:
        self.frames.append(frame)
