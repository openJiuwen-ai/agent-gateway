# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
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


@pytest.mark.parametrize("connected", [False, True])
async def test_router_shutdown_closes_iam_without_disabling_auth(monkeypatch, connected):
    from agent_gateway.extensions.agentos.agentos_router import extension

    monkeypatch.setenv("ADX_TEST_PLATFORM", "test-only")
    monkeypatch.setattr(extension, "get_config", lambda: {"gateway": {
        "agent_client": {"type": "agentos_router"},
        "agentos": {"auth_enabled": True, "auth_service_url": "https://iam.example", "timeout": 5},
        "adx": {"ingress_url": "https://adx.example", "tenant": "appliance", "token_env": "ADX_TEST_PLATFORM"},
    }})
    registered = []
    router, = await extension.register_extensions(SimpleNamespace(
        register_agent_server_client=registered.append, register_third_agent=lambda ext: None,
    ))
    client = registered[0].get_client()
    auth = client._auth_client
    http = auth._auth_client
    post = AsyncMock(side_effect=[
        httpx.Response(200, json={"data": {"valid": True, "user_id": "alice", "username": "alice"}}),
        httpx.Response(200, json={"data": {"access_token": "renewed"}}),
    ])
    monkeypatch.setattr(http, "post", post)
    headers = {"Authorization": "Bearer fixture", "X-User-Id": "alice"}
    try:
        if connected:
            await client.connect("")
            await client.disconnect()
        assert not http.is_closed
        result = await client.authenticate_http(path="/web", channel="web-proxy", headers=headers)
        assert result.success and result.user_id == "alice"
        assert await client.refresh_access_token("fixture") == "renewed"
        await router.shutdown()
        await router.shutdown()
        assert http.is_closed and client._control.http.is_closed
        denied = await client.authenticate_http(path="/web", channel="web-proxy", headers=headers)
        assert not denied.success and not denied.user_id
        assert denied.extensions["error_code"] == "IAM_UNAVAILABLE"
        assert await client.refresh_access_token("fixture") is None
        assert post.await_count == 2
    finally:
        await router.shutdown()
        await auth.aclose()


async def test_iam_close_during_backoff_does_not_retry(monkeypatch):
    from agent_gateway.extensions.agentos.agentos_router import agentos_authenticator as iam
    from agent_gateway.extensions.auth.credential_authenticator import AuthContext

    auth = iam.AgentOSAuthenticator("https://iam.example")
    post = AsyncMock(return_value=httpx.Response(503))
    monkeypatch.setattr(auth._auth_client, "post", post)

    async def close_during_backoff(delay):
        await auth.aclose()

    monkeypatch.setattr(iam, "asyncio", SimpleNamespace(
        get_running_loop=asyncio.get_running_loop, timeout=asyncio.timeout, sleep=close_during_backoff,
    ))
    try:
        result = await auth.authenticate(AuthContext(credentials={"token": "fixture"}))
        assert not result.success and result.extensions["error_code"] == "IAM_UNAVAILABLE"
        post.assert_awaited_once()
    finally:
        await auth.aclose()
