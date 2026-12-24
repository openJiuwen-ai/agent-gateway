# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for trusted auth_session forwarding on ``webui.dispatch``."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from e2a.constants import E2A_AUTH_SESSION_PARAM_KEY

from agent_gateway.channel_manager.web import webui_handlers
from agent_gateway.routing import e2a_proxy


class _FakeChannel:
    channel_id = "web"

    def __init__(self) -> None:
        self.methods: dict = {}
        self.responses: list = []

    def register_method(self, name, handler):
        self.methods[name] = handler

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append({"ok": ok, "payload": payload, "error": error, "code": code})


def _capture_channel(monkeypatch):
    sent = []

    async def fake_send(agent_client, env, **kwargs):
        del agent_client, kwargs
        sent.append(env)
        return SimpleNamespace(ok=True, payload={"accepted": True})

    monkeypatch.setattr(e2a_proxy, "send_agent_request_with_timeout", fake_send)
    channel = _FakeChannel()
    webui_handlers.register_webui_handlers(channel, lambda: SimpleNamespace(server_ready=True))
    return channel, sent


@pytest.mark.asyncio
async def test_webui_dispatch_strips_forged_auth_session_and_injects_trusted(monkeypatch):
    channel, sent = _capture_channel(monkeypatch)
    ws = SimpleNamespace(_jiuwen_ws_id="ws-1", _jiuwen_auth_session="  trusted-sess  ")
    original = {
        "event": "ui.ready",
        "target": {"slot_id": "application.sidebar.footer"},
        E2A_AUTH_SESSION_PARAM_KEY: "evil-spoofed",
    }

    await channel.methods["webui.dispatch"](ws, "req-1", original, None)

    assert len(sent) == 1
    assert sent[0].params[E2A_AUTH_SESSION_PARAM_KEY] == "trusted-sess"
    assert sent[0].channel_context == {"ws_id": "ws-1"}
    # Never mutate the caller's dict.
    assert original[E2A_AUTH_SESSION_PARAM_KEY] == "evil-spoofed"


@pytest.mark.asyncio
async def test_webui_dispatch_strips_forged_auth_session_when_ws_unauthenticated(monkeypatch):
    channel, sent = _capture_channel(monkeypatch)
    ws = SimpleNamespace(_jiuwen_ws_id="ws-2", _jiuwen_auth_session="")
    original = {
        "event": "ui.ready",
        "target": {"slot_id": "application.sidebar.footer"},
        E2A_AUTH_SESSION_PARAM_KEY: "evil-spoofed",
    }

    await channel.methods["webui.dispatch"](ws, "req-2", original, None)

    assert len(sent) == 1
    assert E2A_AUTH_SESSION_PARAM_KEY not in sent[0].params
    assert sent[0].params["event"] == "ui.ready"


@pytest.mark.asyncio
async def test_webui_dispatch_handles_non_dict_params_with_trusted_session(monkeypatch):
    channel, sent = _capture_channel(monkeypatch)
    ws = SimpleNamespace(_jiuwen_ws_id="ws-3", _jiuwen_auth_session="trusted-3")

    await channel.methods["webui.dispatch"](ws, "req-3", None, None)

    assert len(sent) == 1
    assert sent[0].params == {E2A_AUTH_SESSION_PARAM_KEY: "trusted-3"}


@pytest.mark.asyncio
async def test_settings_catalog_does_not_inject_auth_session(monkeypatch):
    channel, sent = _capture_channel(monkeypatch)
    ws = SimpleNamespace(_jiuwen_ws_id="ws-4", _jiuwen_auth_session="trusted-4")

    await channel.methods["webui.settings.catalog"](ws, "req-4", {}, None)

    assert len(sent) == 1
    assert E2A_AUTH_SESSION_PARAM_KEY not in (sent[0].params or {})
