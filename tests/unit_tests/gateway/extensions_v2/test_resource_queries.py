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


@pytest.mark.parametrize(
    "query",
    [bm.ResourceQuery(limit=0), bm.ResourceQuery(limit=True), {}, bm.ConnectionQuery(session_id=3)],
)
async def test_invalid_queries_are_explicit(monkeypatch, query):
    ops, _, _ = await _fixture(monkeypatch)
    assert (await ops.query_connections(query)).code == "INVALID_ARGUMENT"


async def test_missing_catalog_and_unsupported_filters(monkeypatch):
    ops, runtime, _ = await _fixture(monkeypatch)
    assert (await ops.targets()).code == "NOT_SUPPORTED"
    assert (await ops.targets(bm.RecipientQuery(session_id="s"))).code == "NOT_SUPPORTED"
    runtime.channel.channel_id = None
    assert (await ops.recipients()).code == "NOT_SUPPORTED"
    monkeypatch.setattr(gateway_ops, "_current_runtime", lambda: None)
    assert (await ops.sessions()).code == "UNAVAILABLE"


@pytest.fixture(params=["managed", "adx"])
async def target_client(request, monkeypatch):
    from agent_gateway.southbound.orchestration.managed.agent_manager import AgentManager
    from agent_gateway.southbound.orchestration.managed.client import ManagedAgentClient

    if request.param == "managed":
        client = object.__new__(ManagedAgentClient)
        client._agent_manager = AgentManager()
        yield client
        return

    from agent_gateway.extensions.agentos.agentos_router.extension import AgentOSRouter
    from tests.unit_tests.extensions.test_adx_router import _config

    extension = AgentOSRouter(_config(monkeypatch))
    try:
        yield extension.get_client()
    finally:
        await extension.shutdown()


async def test_target_catalog_does_not_create_or_expose_resources(monkeypatch, target_client):
    from agent_gateway.extensions.agentos.agentos_router.models import AgentInfo, AgentStatus
    from agent_gateway.southbound.orchestration.managed.agent_manager import AgentRuntime

    ops, runtime, _ = await _fixture(monkeypatch)
    runtime.channel.agent_client = target_client
    manager = target_client._agent_manager
    assert await ops.targets() == bm.TargetPage(())
    assert await manager.list_all_agents() == []

    for user_id, instance_id in [("owner", "instance-1"), ("another-owner", "instance-2")]:
        info = AgentInfo(
            user_id=user_id, agent_type="main", status=AgentStatus.READY,
            sandbox_id=instance_id, public_key="private",
            metadata={"agent_url": "ws://secret", "relay_server_url": "ws://relay", "Authorization": "secret"},
        )
        key = (user_id, "main")
        manager._runtimes[key] = AgentRuntime(info=info, key=key)

    page = await ops.targets()
    assert page == bm.TargetPage((bm.TargetResourceView("instance-1", "main", "ready"),))
    assert set(asdict(page.items[0])) == {"instance_id", "agent_type", "status"}
    assert await ops.targets(bm.TargetQuery(instance_id="instance-1")) == page
    assert await ops.targets(bm.TargetQuery(instance_id="instance-2")) == bm.TargetPage(())

    # A stale manager key cannot grant access after the record's owner changes.
    manager._runtimes[("owner", "main")].info.user_id = "another-owner"
    assert await ops.targets() == bm.TargetPage(())

    runtime.channel.clients[0].verified_user_id = None
    assert (await ops.targets()).code == "FORBIDDEN"
    # A declared user name alone cannot grant access to that user's instances.
    runtime.channel.connection_user_id = lambda ws: "owner"
    assert (await ops.targets()).code == "FORBIDDEN"
    assert len(await manager.list_all_agents()) == 2


async def test_cursor_cannot_cross_resource_kind_or_filter(monkeypatch):
    ops, _, _ = await _fixture(monkeypatch)
    first = await ops.query_connections(bm.ConnectionQuery(limit=1))
    assert (await ops.sessions(bm.SessionQuery(limit=1), first.next_cursor)).code == "INVALID_CURSOR"
    assert (await ops.query_connections(
        bm.ConnectionQuery(connection_id="c0", limit=1), first.next_cursor,
    )).code == "INVALID_CURSOR"


async def test_cursor_survives_page_size_change(monkeypatch):
    ops, _, _ = await _fixture(monkeypatch)
    first = await ops.query_connections(bm.ConnectionQuery(limit=1))
    second = await ops.query_connections(bm.ConnectionQuery(limit=2), first.next_cursor)
    assert [item.connection_id for item in second.items] == ["c1", "c2"]


async def test_cursor_survives_new_business_invocation(monkeypatch):
    from agent_gateway.extensions_v2 import business_runtime

    ops, _, _ = await _fixture(monkeypatch)
    root = ops._ops
    activation = SimpleNamespace(_released=False)
    current = [None]
    monkeypatch.setattr(business_runtime, "current_invocation", lambda: current[0])

    def install_invocation():
        invocation = SimpleNamespace(
            active=True,
            bindings={},
            trusted_context=None,
            event_type="gateway.message_normalize",
        )
        invocation.bindings[root] = (activation, SimpleNamespace(context=invocation.trusted_context))
        current[0] = invocation

    token = business_runtime._HANDLER_OWNER.set((activation, root))
    try:
        install_invocation()
        first = await ops.query_connections(bm.ConnectionQuery(limit=1))
        install_invocation()
        second = await ops.query_connections(bm.ConnectionQuery(limit=1), first.next_cursor)
    finally:
        business_runtime._HANDLER_OWNER.reset(token)
    assert first.next_cursor is not None
    assert [item.connection_id for item in second.items] == ["c1"]


@pytest.mark.parametrize("scenario", ["inactive", "unbound", "released", "owner", "identity"])
async def test_business_invocation_guards(monkeypatch, scenario):
    from agent_gateway.extensions_v2 import business_runtime

    ops, _, _ = await _fixture(monkeypatch)
    root = ops._ops
    activation = SimpleNamespace(_released=scenario == "released")
    invocation = SimpleNamespace(
        active=scenario != "inactive",
        bindings={},
        trusted_context=None,
        event_type="gateway.identity_resolve" if scenario == "identity" else "gateway.message_normalize",
    )
    if scenario != "unbound":
        invocation.bindings[root] = (activation, SimpleNamespace(context=None))
    owner = SimpleNamespace() if scenario == "owner" else root
    monkeypatch.setattr(business_runtime, "current_invocation", lambda: invocation)
    token = business_runtime._HANDLER_OWNER.set((activation, owner))
    try:
        result = await ops.query_connections()
    finally:
        business_runtime._HANDLER_OWNER.reset(token)
    expected = {"inactive": "FORBIDDEN", "unbound": "FORBIDDEN", "released": "INACTIVE_PACKAGE",
                "owner": "FORBIDDEN", "identity": "FORBIDDEN"}[scenario]
    assert result.code == expected


async def test_catalog_read_failure_is_logged(monkeypatch, caplog):
    ops, runtime, _ = await _fixture(monkeypatch)

    def boom(user_id):
        raise RuntimeError("catalog broken")

    runtime.connection_views = boom
    with caplog.at_level("WARNING"):
        result = await ops.query_connections()
    assert result.code == "UNAVAILABLE"
    assert "failed to read gateway resource catalog" in caplog.text


async def test_connection_read_failure_skips_only_that_connection(monkeypatch, caplog):
    ops, runtime, _ = await _fixture(monkeypatch)
    original = runtime._connection_by_id

    def partial(cid):
        if cid == "c1":
            raise RuntimeError("connection broken")
        return original(cid)

    runtime._connection_by_id = partial
    with caplog.at_level("WARNING"):
        page = await ops.query_connections()
    assert [item.connection_id for item in page.items] == ["c0", "c2"]
    assert "failed to read gateway connection c1" in caplog.text
