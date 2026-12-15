# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared web channel test double for Gateway extensions_v2 unit tests."""

from types import SimpleNamespace


def channel() -> SimpleNamespace:
    """A recording web channel with one browser connection keyed by ``browser-1``."""
    responses, events, sockets = [], [], {}

    async def ensure_ws_id(ws):
        ws._jiuwen_ws_id = getattr(ws, "name", "browser-1")
        sockets[ws._jiuwen_ws_id] = ws
        return ws._jiuwen_ws_id

    async def send_event(ws, event, payload):
        events.append((ws._jiuwen_ws_id, event, payload))

    async def send_response(ws, req_id, *, ok, payload=None, error=None, code=None):
        responses.append({"ok": ok, "payload": payload, "error": error, "code": code})

    return SimpleNamespace(channel_id="web", responses=responses, events=events, ensure_ws_id=ensure_ws_id,
                           connection_user_id=lambda ws: None, ws_by_id=sockets.get,
                           send_event=send_event, send_response=send_response)
