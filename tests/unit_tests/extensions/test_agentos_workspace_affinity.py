from unittest.mock import AsyncMock

import httpx
import pytest

from agent_gateway.extensions.agentos.workspace_affinity import (
    WorkspaceOwnershipUnavailable,
    workspace_ownership_from_env,
)


@pytest.fixture
def affinity(monkeypatch, workspace_node_ips):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setenv("AGENTOS_WORKSPACE_AFFINITY", "true")
    monkeypatch.setenv("AGENTOS_NODE_IP", workspace_node_ips["node_b"])
    monkeypatch.delenv("AGENTOS_WORKSPACE_API_TLS", raising=False)
    monkeypatch.setenv("AGENTOS_WORKSPACE_API_PORT", "18889")


@pytest.mark.asyncio
@pytest.mark.parametrize("status,owner,node,expected", [
    (200, "wang", "node_b", True),
    (200, "wang", "node_a", False),
    (404, None, None, False),
    (503, None, None, None),
    (200, "other", "node_b", None),
])
async def test_lookup_reads_single_workspace(affinity, workspace_node_ips, status, owner, node, expected):
    def respond(request):
        assert str(request.url) == "http://127.0.0.1:18889/v1/workspaces/wang"
        body = {"owner": owner, "state": "ready", "node_ip": workspace_node_ips[node]} if node else {}
        return httpx.Response(status, json=body)

    ownership = workspace_ownership_from_env(transport=httpx.MockTransport(respond))
    if expected is None:
        with pytest.raises(WorkspaceOwnershipUnavailable):
            await ownership.owns("wang")
    else:
        assert await ownership.owns("wang") is expected


@pytest.mark.asyncio
async def test_invalid_owner_skipped_without_network(affinity):
    def unexpected(request):
        pytest.fail(str(request.url))

    ownership = workspace_ownership_from_env(transport=httpx.MockTransport(unexpected))
    for owner in ("", "../wang", "user/other"):
        assert not await ownership.owns(owner)


def test_invalid_deployment_fails_closed(affinity, monkeypatch):
    monkeypatch.delenv("AGENTOS_NODE_IP")
    with pytest.raises(ValueError, match="AGENTOS_NODE_IP"):
        workspace_ownership_from_env()
    monkeypatch.setenv("AGENTOS_WORKSPACE_AFFINITY", "false")
    assert workspace_ownership_from_env() is None


def test_missing_workspace_client_cert_is_rejected(affinity, monkeypatch):
    monkeypatch.setenv("AGENTOS_WORKSPACE_API_TLS", "true")
    monkeypatch.delenv("AGENTOS_WORKSPACE_API_TLS_CERT", raising=False)
    with pytest.raises(ValueError, match="requires CA, CERT and KEY"):
        workspace_ownership_from_env()


@pytest.mark.parametrize("name,value", [("JIUWENSWARM_RUNTIME_PROFILE", "standalone"),
                                        ("JIUWENSWARM_EDITION", "enterprise")])
def test_explicit_affinity_rejects_incompatible_runtime(affinity, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match="AgentOS appliance runtime"):
        workspace_ownership_from_env()


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_global_auto_job_is_preserved_in_affinity_mode(affinity, enabled):
    from agent_gateway.cron.proactive_cron_sync import sync_proactive_tick_job

    controller = AsyncMock()
    await sync_proactive_tick_job(controller, {"proactive_recommendation": {"enabled": enabled}})
    assert not controller.mock_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("cron", [{}, {"store_backend": "etcd", "etcd_endpoints": []}])
async def test_affinity_requires_shared_store(affinity, cron):
    from agent_gateway.cron.factory import create_gateway_cron_store

    with pytest.raises(ValueError, match="etcd"):
        await create_gateway_cron_store({"gateway": {"cron": cron}})
