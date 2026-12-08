# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
async def test_extension_registers_only_when_adx_backend_is_selected(monkeypatch):
    from agent_gateway.extensions.agentos.agentos_router import extension

    # The selected case runs through the real loader in
    # tests/unit_tests/extensions/test_adx_router.py::test_loader_registers_one_canonical_router_for_adx_backend.
    registered = []
    third_agents = []
    registry = SimpleNamespace(register_agent_server_client=registered.append,register_third_agent=third_agents.append)
    monkeypatch.setattr(extension, "get_config", lambda: {"gateway": {"agent_client": {"type": "websocket"}}})
    assert await extension.register_extensions(registry) == []
    assert registered == [] and third_agents == []




@pytest.mark.asyncio
async def test_extension_reuses_agentos_business_authenticator(monkeypatch):
    from agent_gateway.extensions.agentos.agentos_router import extension

    monkeypatch.setenv("ADX_TEST_PLATFORM", "platform-key")
    created = []

    class FakeAuthenticator:
        def __init__(self, url, timeout, *, ssl_context=None):
            assert ssl_context is None
            created.append((url, timeout, self))

    monkeypatch.setattr(extension, "AgentOSAuthenticator", FakeAuthenticator)
    monkeypatch.setattr(extension, "get_config", lambda: {"gateway": {
        "agent_client": {"type": "agentos_router"},
        "agentos": {"auth_enabled": "true", "auth_service_url": "http://agentos-iam", "timeout": 7},
        "adx": {"ingress_url": "https://adx.example", "tenant": "appliance",
                "token_env": "ADX_TEST_PLATFORM"},
    }})
    registered = []
    extensions = await extension.register_extensions(SimpleNamespace(
        register_agent_server_client=registered.append,
        register_third_agent=lambda extension: None,
    ))
    try:
        assert created[:1] == [("http://agentos-iam", 7.0, created[0][2])]
        assert extensions[0].get_client()._auth_client is created[0][2]
    finally:
        await extensions[0].shutdown()
