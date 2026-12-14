# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from dataclasses import asdict
from types import SimpleNamespace

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

from agent_gateway.extensions_v2 import business_models as bm
from agent_gateway.extensions_v2.handler_ops import gateway_ops
from agent_gateway.extensions_v2.runtime import GatewayRuntime


async def _fixture(monkeypatch):
    sockets = [SimpleNamespace(
        _jiuwen_ws_id=f"c{i}", verified_user_id="owner", verified_claims={"secret": "hidden"},
        _jiuwen_initial_sid=f"s{i}", closed=False,
    ) for i in range(3)]
    channel = SimpleNamespace(clients=sockets, channel_id="web", connection_user_id=lambda ws: ws.verified_user_id)
    runtime = object.__new__(GatewayRuntime)
    runtime.channel = channel
    caller = SimpleNamespace(connection_id="c0", current=lambda: True)
    runtime.caller_for = lambda ops: caller
    monkeypatch.setattr(gateway_ops, "_current_runtime", lambda: runtime)
    bus = ExtensionEventBus()
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, gateway_ops.build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    saved = []

    async def handler(event, ops, next_handler):
        saved.append(ops.gateway)
        return None

    bus.register_event_type("resource.test", lambda *args: True, handler)
    await bus.trigger(Event("resource.test", None))
    return saved[0], runtime, caller


async def test_connection_pagination_and_redaction(monkeypatch):
    ops, runtime, caller = await _fixture(monkeypatch)
    query = bm.ConnectionQuery(limit=1)
    assert isinstance(await ops.connections(), list)
    assert await ops.connections("another-owner") == []
    assert isinstance(await ops.query_connections(), bm.ConnectionPage)
    assert (await ops.query_connections("another-owner")).code == "INVALID_ARGUMENT"
    first = await ops.query_connections(query)
    assert isinstance(first, bm.ConnectionPage)
    second = await ops.query_connections(query, first.next_cursor)
    third = await ops.query_connections(query, second.next_cursor)
    assert [page.items[0].connection_id for page in (first, second, third)] == ["c0", "c1", "c2"]
    assert third.next_cursor is None
    assert set(asdict(first.items[0])) == {"connection_id", "session_id", "app_id", "agent_mode", "agent_id"}
    assert "hidden" not in repr(first)
    assert (await ops.query_connections(query, "unknown")).code == "INVALID_CURSOR"
    runtime.channel.clients.pop()
    assert (await ops.query_connections(query, first.next_cursor)).code == "INVALID_CURSOR"
    caller.current = lambda: False
    assert (await ops.query_connections()).code == "INACTIVE_PACKAGE"


async def test_sessions_and_recipients_use_real_binding_facts(monkeypatch):
    ops, runtime, _ = await _fixture(monkeypatch)
    runtime.channel.routing_keys_for = lambda ws: [SimpleNamespace(session_id="extra")]
    sessions = await ops.sessions(bm.SessionQuery(session_id="extra"))
    assert sessions.items == (bm.SessionResourceView("extra", ("c0", "c1", "c2")),)
    recipients = await ops.recipients(bm.RecipientQuery(session_id="s1"))
    assert recipients.items == (bm.RecipientResourceView("web", "c1", "s1"),)
    assert (await ops.recipients(bm.RecipientQuery(protocol="other"))).items == ()
    assert (await ops.sessions(bm.SessionQuery(session_id="missing"))).items == ()


@pytest.mark.parametrize("query", [bm.ResourceQuery(limit=0), bm.ResourceQuery(limit=True), {}, bm.ResourceQuery(session_id=3)])
async def test_invalid_queries_are_explicit(monkeypatch, query):
    ops, _, _ = await _fixture(monkeypatch)
    assert (await ops.query_connections(query)).code == "INVALID_ARGUMENT"


async def test_missing_catalog_and_unsupported_filters(monkeypatch):
    ops, runtime, _ = await _fixture(monkeypatch)
    assert (await ops.targets()).code == "NOT_SUPPORTED"
    assert (await ops.targets(bm.TargetQuery(session_id="s"))).code == "NOT_SUPPORTED"
    runtime.channel.channel_id = None
    assert (await ops.recipients()).code == "NOT_SUPPORTED"
    monkeypatch.setattr(gateway_ops, "_current_runtime", lambda: None)
    assert (await ops.sessions()).code == "UNAVAILABLE"


async def test_target_catalog_does_not_create_or_expose_resources(monkeypatch):
    from agent_gateway.southbound.orchestration.managed.router import ManagedRouter
    from agent_gateway.southbound.orchestration.managed.agent_manager import AgentManager

    ops, runtime, _ = await _fixture(monkeypatch)
    manager = AgentManager()
    client = object.__new__(ManagedRouter)
    client._agent_manager = manager
    runtime.channel.agent_client = client
    assert await ops.targets() == bm.TargetPage(())
    assert await manager.list_all_agents() == []
    from agent_gateway.southbound.orchestration.managed.agent_manager import AgentRuntime
    from agent_gateway.extensions.agentos.agentos_router.models import AgentInfo, AgentStatus

    info = AgentInfo(
        agent_id="internal-agent", user_id="owner", agent_type="main", status=AgentStatus.READY,
        sandbox_id="instance-1", public_key="private",
        metadata={"agent_url": "ws://secret", "relay_server_url": "ws://relay", "Authorization": "secret"},
    )
    manager._runtimes[("owner", "main")] = AgentRuntime(info=info, key=("owner", "main"))
    page = await ops.targets(bm.TargetQuery(instance_id="instance-1"))
    assert page == bm.TargetPage((bm.TargetResourceView("instance-1", "main", "ready"),))
    assert "secret" not in repr(page) and "relay" not in repr(page)
    info.user_id = "another-owner"
    assert await ops.targets() == bm.TargetPage(())


async def test_cursor_cannot_cross_resource_kind_or_filter(monkeypatch):
    ops, _, _ = await _fixture(monkeypatch)
    first = await ops.query_connections(bm.ConnectionQuery(limit=1))
    assert (await ops.sessions(bm.SessionQuery(limit=1), first.next_cursor)).code == "INVALID_CURSOR"
    assert (await ops.query_connections(bm.ConnectionQuery(limit=2), first.next_cursor)).code == "INVALID_CURSOR"
