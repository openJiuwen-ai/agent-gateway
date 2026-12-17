# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import json
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from agent_gateway.enterprise.capabilities.a2a_manager.outbound import (
    dispatcher as dispatcher_module,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.discovery import (
    A2AOutboundDiscoveryService,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.errors import (
    A2AOutboundError,
    A2AOutboundErrorCode,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.registry import (
    A2AOutboundRegistry,
)


CARD_URL = "https://example.test/.well-known/agent-card.json"
RPC_URL = "https://example.test/rpc"
# Packed IPv4 test inputs for the mocked resolver; neither is contacted.
PUBLIC_DNS_ANSWER = str(IPv4Address(bytes((93, 184, 216, 34))))
PRIVATE_DNS_ANSWER = str(IPv4Address(bytes((10, 0, 0, 1))))


def card(*, rpc_url=RPC_URL, description="Version one"):
    return {
        "name": "Sample Agent",
        "description": description,
        "version": "1.0",
        "supportedInterfaces": [{
            "url": rpc_url,
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }],
        "capabilities": {},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [{
            "id": "summarize",
            "name": "Summarize",
            "description": "Summarize sample text",
            "tags": ["text"],
        }],
    }


@pytest.fixture
def discovery():
    def make_service(handler):
        transport = Mock(side_effect=lambda _: httpx.MockTransport(handler))
        resolver = AsyncMock(return_value=[PUBLIC_DNS_ANSWER])
        service = A2AOutboundDiscoveryService(
            address_resolver=resolver, transport_factory=transport,
        )
        return service, transport, resolver

    return make_service


async def test_discovery_fetches_card_with_validated_address(discovery):
    def respond(request):
        assert request.method == "GET"
        assert str(request.url) == CARD_URL
        assert request.headers["accept"] == "application/json"
        return httpx.Response(200, json=card())

    service, transport, resolver = discovery(respond)
    found = await service.discover("https://example.test")
    transport.assert_called_once_with({"example.test": PUBLIC_DNS_ANSWER})
    assert resolver.await_count == 2
    assert found.agent.name == "Sample Agent"
    assert found.agent.skills[0]["id"] == "summarize"
    assert found.agent.compatible_interfaces[0].url == RPC_URL
    assert found.card_fingerprint.startswith("sha256:")


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(404), A2AOutboundErrorCode.CARD_FETCH_FAILED),
        (httpx.Response(200, content=b"{"), A2AOutboundErrorCode.CARD_INVALID),
        (httpx.Response(200, json=[]), A2AOutboundErrorCode.CARD_INVALID),
        (httpx.Response(200, json={}), A2AOutboundErrorCode.CARD_INVALID),
    ],
)
async def test_discovery_reports_http_and_card_errors(discovery, response, code):
    service, _, _ = discovery(lambda _: response)
    with pytest.raises(A2AOutboundError) as error:
        await service.discover(CARD_URL)
    assert error.value.code is code


async def test_same_host_redirect_is_revalidated(discovery):
    seen = []

    def respond(request):
        seen.append(request.url.path)
        if len(seen) == 1:
            return httpx.Response(307, headers={"Location": "/cards/current"})
        return httpx.Response(200, json=card())

    service, transport, _ = discovery(respond)
    result = await service.discover(CARD_URL)
    assert seen == ["/.well-known/agent-card.json", "/cards/current"]
    assert result.card_url == "https://example.test/cards/current"
    assert transport.call_count == 2


async def test_cross_host_redirect_is_rejected_before_another_request(discovery):
    service, transport, resolver = discovery(lambda _: httpx.Response(
        302, headers={"Location": "https://redirect.example.test/card"},
    ))
    with pytest.raises(A2AOutboundError) as error:
        await service.discover(CARD_URL)
    assert error.value.code is A2AOutboundErrorCode.DISCOVERY_BLOCKED
    transport.assert_called_once()
    resolver.assert_awaited_once()


@pytest.mark.parametrize(
    "addresses",
    [["127.0.0.1"], [PRIVATE_DNS_ANSWER], ["::1"]],
    ids=["ipv4-loopback", "ipv4-private", "ipv6-loopback"],
)
async def test_default_discovery_blocks_nonpublic_destinations(discovery, addresses):
    service, transport, resolver = discovery(lambda _: pytest.fail("unexpected request"))
    resolver.return_value = addresses
    with pytest.raises(A2AOutboundError) as error:
        await service.discover(CARD_URL)
    assert error.value.code is A2AOutboundErrorCode.DISCOVERY_BLOCKED
    transport.assert_not_called()


@pytest.mark.parametrize("answer", [[], OSError("resolver unavailable")])
async def test_discovery_never_builds_transport_on_resolution_failure(discovery, answer):
    service, transport, resolver = discovery(lambda _: pytest.fail("unexpected request"))
    if isinstance(answer, Exception):
        resolver.side_effect = answer
    else:
        resolver.return_value = answer
    with pytest.raises(A2AOutboundError) as error:
        await service.discover(CARD_URL)
    assert error.value.code is A2AOutboundErrorCode.CARD_FETCH_FAILED
    transport.assert_not_called()


@pytest.mark.parametrize("accept", [True, False])
async def test_registry_requires_review_before_switching_rpc_endpoint(
    discovery, repository, accept,
):
    current = card()
    service, _, _ = discovery(lambda _: httpx.Response(200, json=current))
    registry = A2AOutboundRegistry(repository, discovery_service=service)

    preview = await registry.discover(CARD_URL)
    assert await repository.list_agents() == []
    saved = await registry.register({"discovery_id": preview["discovery_id"]})
    agent_id = saved["agent_id"]

    updated_rpc = "https://example.test/new-rpc"
    current = card(rpc_url=updated_rpc)
    refreshed = await registry.refresh_agent(agent_id)
    assert refreshed["availability"] == "review_required"
    before = await repository.get_agent(agent_id)
    assert before.selected_interface.url == RPC_URL
    assert before.card_revision == 1

    decided = await registry.confirm_revision(agent_id, accept=accept)
    assert decided["availability"] == "available"
    after = await repository.get_agent(agent_id)
    assert after.pending_revision is None
    assert after.selected_interface.url == (updated_rpc if accept else RPC_URL)
    assert after.card_revision == (2 if accept else 1)


async def test_refresh_increments_revision_only_when_card_changes(discovery, repository):
    current = card()
    service, _, _ = discovery(lambda _: httpx.Response(200, json=current))
    registry = A2AOutboundRegistry(repository, discovery_service=service)
    preview = await registry.discover(CARD_URL)
    registered = await registry.register({"discovery_id": preview["discovery_id"]})
    agent_id = registered["agent_id"]
    current = card(description="Version two")
    assert (await registry.refresh_agent(agent_id))["availability"] == "available"
    after_update = await repository.get_agent(agent_id)
    assert after_update.card_revision == 2
    assert after_update.agent_card["description"] == "Version two"
    await registry.refresh_agent(agent_id)
    assert (await repository.get_agent(agent_id)).card_revision == 2


async def test_expired_discovery_cannot_create_registration(discovery, repository):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    service, _, _ = discovery(lambda _: httpx.Response(200, json=card()))
    registry = A2AOutboundRegistry(
        repository, discovery_service=service, discovery_ttl_seconds=5, now_factory=lambda: now,
    )
    preview = await registry.discover(CARD_URL)
    now += timedelta(seconds=6)
    with pytest.raises(A2AOutboundError) as error:
        await registry.register({"discovery_id": preview["discovery_id"]})
    assert error.value.code is A2AOutboundErrorCode.DISCOVERY_EXPIRED
    assert await repository.list_agents() == []


async def test_consumed_discovery_cannot_register_twice(discovery, repository):
    service, _, _ = discovery(lambda _: httpx.Response(200, json=card()))
    registry = A2AOutboundRegistry(repository, discovery_service=service)
    preview = await registry.discover(CARD_URL)
    params = {"discovery_id": preview["discovery_id"]}
    registered = await registry.register(params)
    with pytest.raises(A2AOutboundError) as error:
        await registry.register(params)
    assert error.value.code is A2AOutboundErrorCode.DISCOVERY_NOT_FOUND
    assert [item.agent_id for item in await repository.list_agents()] == [registered["agent_id"]]


@pytest.mark.parametrize(
    ("response", "availability"),
    [(httpx.Response(503), "unreachable"), (httpx.Response(200, content=b"bad"), "incompatible")],
)
async def test_refresh_failure_preserves_existing_revision(
    discovery, repository, response, availability,
):
    current = httpx.Response(200, json=card())
    service, _, _ = discovery(lambda _: current)
    registry = A2AOutboundRegistry(repository, discovery_service=service)
    preview = await registry.discover(CARD_URL)
    saved = await registry.register({"discovery_id": preview["discovery_id"]})
    original = await repository.get_agent(saved["agent_id"])
    current = response
    refreshed = await registry.refresh_agent(original.agent_id)
    assert refreshed["availability"] == availability
    after = await repository.get_agent(original.agent_id)
    assert after.card_fingerprint == original.card_fingerprint
    assert after.card_revision == original.card_revision
    assert after.selected_interface == original.selected_interface


@pytest.mark.parametrize(
    ("followup", "remote_method", "remote_state", "final_status"),
    [
        ("query_dispatch", "GetTask", "TASK_STATE_COMPLETED", "completed"),
        ("cancel_dispatch", "CancelTask", "TASK_STATE_CANCELED", "canceled"),
    ],
)
async def test_registered_agent_round_trip_through_sdk_jsonrpc(
    discovery, repository, monkeypatch, followup, remote_method, remote_state, final_status,
):
    calls = []

    def handle_rpc(request):
        assert request.method == "POST"
        assert str(request.url) == RPC_URL
        rpc = json.loads(request.content)
        calls.append(rpc)
        is_send = rpc["method"] == "SendMessage"
        task = {
            "id": "external-task",
            "contextId": "external-context",
            "status": {"state": "TASK_STATE_WORKING" if is_send else remote_state},
        }
        result = {"task": task} if is_send else task
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": rpc["id"], "result": result})

    service, _, _ = discovery(lambda _: httpx.Response(200, json=card()))
    monkeypatch.setattr(
        dispatcher_module, "create_pinned_transport",
        lambda _: httpx.MockTransport(handle_rpc),
    )
    registry = A2AOutboundRegistry(repository, discovery_service=service)
    preview = await registry.discover(CARD_URL)
    agent = await registry.register({"discovery_id": preview["discovery_id"]})

    dispatcher = dispatcher_module.A2AOutboundDispatcher(repository, discovery_service=service)
    sent = await dispatcher.dispatch(
        agent_id=agent["agent_id"], task="Prepare the summary",
        mode="async", source_session_id="session-1",
    )
    assert sent["status"] == "working"
    result = await getattr(dispatcher, followup)(
        sent["dispatch_id"], source_session_id="session-1",
    )
    assert result["status"] == final_status
    assert [call["method"] for call in calls] == ["SendMessage", remote_method]
    assert calls[0]["params"]["message"]["parts"] == [{"text": "Prepare the summary"}]
    assert calls[0]["params"]["configuration"]["returnImmediately"] is True
    assert calls[1]["params"]["id"] == "external-task"
    record = await repository.get_dispatch(sent["dispatch_id"])
    assert record.status.value == final_status
    assert record.finished_at is not None
