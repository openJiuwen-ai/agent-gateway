# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from unittest.mock import AsyncMock

import pytest

from agent_gateway.extensions.runtime_management_extension import runtime_routed_client as runtime
from agent_gateway.extensions.runtime_management_extension.adx import AdxHttpClient, AdxIngress, AdxTargetControl
from agent_gateway.southbound.control.interfaces import TargetRequest
from agent_gateway.southbound.control.runtime import FatalRouteError, RouteResult
from agent_gateway.southbound.data import http_sse


@pytest.fixture
def policy(monkeypatch):
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_ENABLED", "true")
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_INGRESS_URL", "https://ingress")
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_AGENT_PORT", "8766")
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_INGRESS_KEY", "test-only")
    return AdxIngress.from_env()


@pytest.mark.parametrize("base", [
    "http://ingress/a/8766", "https://ingress.evil/a/8766", "https://u@ingress/a/8766",
    "https://ingress/b/8766", "https://ingress/a/65501", "https://ingress/a%2fb/8766",
    "https://ingress/a/8766?token=secret", "https://ingress/a/8766#fragment",
])
@pytest.mark.asyncio
async def test_invalid_route(policy, base):
    route = AsyncMock()
    route.route.return_value = RouteResult(base + "/api/v1/events/stream", "a", "r")
    with pytest.raises(FatalRouteError, match="invalid ADX route"):
        await AdxTargetControl(route, policy).resolve_target(TargetRequest())


@pytest.mark.parametrize(("name", "value"), [
    ("ENABLED", "maybe"), ("INGRESS_URL", "http://ingress"), ("INGRESS_URL", "https://host/path"),
    ("INGRESS_KEY", ""), ("INGRESS_KEY", "test\nkey"), ("AGENT_PORT", "65536"),
])
def test_invalid_config(monkeypatch, policy, name, value):
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_" + name, value)
    with pytest.raises(ValueError):
        AdxIngress.from_env()


@pytest.mark.parametrize("value", ["", "  ", "0", "false"])
def test_disabled_adx_skips_ingress_configuration(monkeypatch, value):
    monkeypatch.setenv("GATEWAY_RUNTIME_ADX_ENABLED", value)
    monkeypatch.delenv("GATEWAY_RUNTIME_ADX_INGRESS_URL", raising=False)
    assert AdxIngress.from_env() is None


def test_adx_rejects_link_mtls(policy, monkeypatch):
    profile = object()
    monkeypatch.setattr(runtime, "load_gateway_link_profile", lambda: profile)
    with pytest.raises(ValueError, match="without link mTLS"):
        runtime.RuntimeRoutedAgentClient()
    # The dedicated factory accepts neither a link profile nor a custom transport.
    with pytest.raises(TypeError):
        AdxHttpClient(policy, link_profile=profile)


def test_runtime_only_and_rpc_token(policy, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN", "ab" * 32)
    extra = {"x-agent-rpc-token": "spoof"}
    direct = http_sse.HttpSseConnection(extra_headers=extra)
    assert direct._request_headers() == {"X-Agent-RPC-Token": "ab" * 32}
    routed = AdxHttpClient(policy)
    root = "https://ingress/a/8766/api/v1"
    assert routed._outbound_headers(extra, "https://ingress/a/8766", root + "/health") == {
        "X-Agent-RPC-Token": "ab" * 32, "X-Auth": "test-only",
    }


def test_guard(policy):
    base = "https://ingress/a/8766"
    root = base + "/api/v1"
    routed = AdxHttpClient(policy)
    assert "test-only" not in repr(policy)
    for header in ("aUtHoRization", "x-AUTH", "Host", "X-ADX-Auth", "Proxy-Authorization"):
        with pytest.raises(ValueError):
            routed._outbound_headers({header: "conflict"}, base, root + "/health")
    for url in ("https://evil/", root.replace("/a/", "/b/") + "/health", root + "/%2e%2e/other"):
        with pytest.raises(ValueError):
            routed._outbound_headers({}, base, url)
    with pytest.raises(ValueError):
        runtime.RuntimeRoutedAgentClient(http_client=AsyncMock())


@pytest.mark.asyncio
async def test_adx_rejects_route_binding(policy):
    route = AsyncMock()
    route.route.return_value = RouteResult(
        "https://ingress/a/8766/api/v1/events/stream", "a", "r", mtls_binding_id="other",
    )
    with pytest.raises(FatalRouteError, match="mTLS"):
        await AdxTargetControl(route, policy).resolve_target(TargetRequest())
