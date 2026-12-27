# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for enterprise STS principal assertion client."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from agent_gateway.enterprise.user_plane_auth.sts_principal import PrincipalAssertionClient


def _make_fake_async_client(calls: list[dict[str, Any]], responses: list[Any]):
    class _FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            del args, kwargs

        async def __aenter__(self) -> "_FakeAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            del args

        async def post(self, url: str, *, json: dict[str, Any], headers: dict[str, str]):
            calls.append({"url": url, "json": json, "headers": headers})
            nxt = responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

    return _FakeAsyncClient


class _FakeResp:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


@pytest.mark.asyncio
async def test_mint_principal_forwards_caller_authorization_and_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SWARM_TRUST_STS_URL", raising=False)
    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "http://identity-center:8000/")
    monkeypatch.delenv("SWARM_TRUST_PRINCIPAL_KEY", raising=False)

    calls: list[dict[str, Any]] = []
    responses = [
        _FakeResp(200, {"principal": "jwt-alice-1"}),
        _FakeResp(200, {"principal": "jwt-alice-2"}),
    ]
    monkeypatch.setattr(httpx, "AsyncClient", _make_fake_async_client(calls, responses))

    client = PrincipalAssertionClient()
    first = await client.mint_principal(
        user_id="alice",
        org_id="org-1",
        tenant_id="org-1",
        authorization="Bearer session-tok-a",
    )
    second = await client.mint_principal(
        user_id="alice",
        org_id="org-1",
        tenant_id="org-1",
        authorization="Bearer session-tok-a",
    )
    third = await client.mint_principal(
        user_id="alice",
        org_id="org-1",
        tenant_id="org-1",
        authorization="Bearer session-tok-b",
    )

    assert first == "jwt-alice-1"
    assert second == "jwt-alice-1"
    assert third == "jwt-alice-2"
    assert len(calls) == 2
    assert calls[0]["url"] == "http://identity-center:8000/trust/v1/principal"
    assert calls[0]["headers"] == {"Authorization": "Bearer session-tok-a"}
    assert calls[0]["json"] == {"tenant": "org-1"}
    assert calls[1]["headers"] == {"Authorization": "Bearer session-tok-b"}


@pytest.mark.asyncio
async def test_mint_principal_service_key_fallback_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SWARM_TRUST_STS_URL", "http://sts.internal")
    monkeypatch.setenv("SWARM_TRUST_PRINCIPAL_KEY", "svc-secret")

    calls: list[dict[str, Any]] = []
    responses = [
        _FakeResp(200, {"token": "jwt-svc"}),
        _FakeResp(403, {"detail": "denied"}),
        httpx.ConnectError("boom"),
    ]
    monkeypatch.setattr(httpx, "AsyncClient", _make_fake_async_client(calls, responses))

    client = PrincipalAssertionClient()
    assert await client.mint_principal(user_id="bob", org_id="g1", tenant_id="t1") == "jwt-svc"
    assert calls[0]["headers"] == {"Authorization": "Bearer svc-secret"}
    assert calls[0]["json"] == {"sub": "bob", "org_id": "g1", "tenant_id": "t1"}

    assert await client.mint_principal(user_id="carol", org_id="g1") == ""
    assert await client.mint_principal(user_id="dave", org_id="g1") == ""


@pytest.mark.asyncio
async def test_mint_principal_returns_empty_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "SWARM_TRUST_STS_URL",
        "GATEWAY_IDENTITY_CENTER_URL",
        "IDENTITY_CENTER_URL",
        "SWARM_TRUST_PRINCIPAL_KEY",
        "TRUST_PROXY_PRINCIPAL_KEY",
    ):
        monkeypatch.delenv(var, raising=False)

    client = PrincipalAssertionClient()
    assert await client.mint_principal(user_id="alice", authorization="Bearer tok") == ""
