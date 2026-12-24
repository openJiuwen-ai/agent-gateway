# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise fixed-target dispatch and expert bindings over a loopback WebSocket."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from e2a.models import E2AEnvelope
from websockets.legacy.server import serve

from agent_gateway.common.expert_packages import METADATA_KEY
from agent_gateway.southbound import client as client_module
from agent_gateway.southbound.data.websocket import mock_agent_server_handler
from agent_gateway.southbound.orchestration.assembly import assemble_client
from agent_gateway.startup.deployment_profile import DeploymentProfile


def _request(request_id, method, bot_id):
    return E2AEnvelope(
        request_id=request_id, channel="web", method=method, params={},
        channel_context={
            "routing": {"bot_id": bot_id},
            METADATA_KEY: [{"kind": "agent_template", "id": "untrusted"}],
        },
    )


async def test_enterprise_fixed_target_dispatches_and_refreshes_bindings_per_request(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    profile = DeploymentProfile(
        edition="enterprise", runtime_profile="", client_mode="websocket", agent_client_type="websocket",
    )
    dispatch = AsyncMock(wraps=client_module.invoke_business)
    monkeypatch.setattr(client_module, "invoke_business", dispatch)
    lookups = []

    async def list_records(table, *, filters):
        if table == "instance_agent_resource":
            lookups.append(filters["resource_id"])
            return [{"ref_template_id": "agent"}] if filters["resource_id"] == "bot-1" else []
        if table == "agent_template" and filters["template_id"] == "agent":
            return [{"template_ref": {"expert_package": ["expert"]}}]
        if table == "expert_package_template":
            return [{"template_id": "expert", "packages": [{"kind": "agent_template", "asset_id": "bound"}]}]
        return []

    monkeypatch.setattr("agent_gateway.enterprise.config.effective.db_queries.list_records", list_records)
    connections = []

    async def server(ws):
        requests = []
        connections.append(requests)

        async def receive():
            raw = await ws.recv()
            requests.append(json.loads(raw))
            return raw

        await ws.send(json.dumps({
            "type": "event", "event": "connection.ack",
            "payload": {"status": "ready", "readiness": "AGENT_READY"},
        }))
        await mock_agent_server_handler(SimpleNamespace(recv=receive, send=ws.send))

    async with serve(server, "127.0.0.1", 0) as listener:
        uri = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}"
        client = assemble_client(None, profile=profile, uri=uri)
        try:
            async with asyncio.timeout(5):
                await client.connect(uri)
                assert client.server_ready and client.agent_ready
                assert not lookups
                assert (await client.send_request(_request("first", "session.list", "bot-1"))).ok
                stream = client.send_request_stream(_request("second", "chat.send", "bot-2"))
                chunks = [chunk async for chunk in stream]
                assert len(chunks) == 3 and chunks[-1].is_complete
        finally:
            await client.disconnect()

    assert len(connections) == 1
    assert [(r["request_id"], r["is_stream"]) for r in connections[0]] == [("first", False), ("second", True)]
    assert [r["channel_context"][METADATA_KEY] for r in connections[0]] == [
        [{"kind": "agent_template", "id": "bound"}], [],
    ]
    assert lookups == ["bot-1", "bot-2"]
    assert [(call.args[0], call.args[1].mode) for call in dispatch.await_args_list] == [
        ("gateway.southbound_dispatch", "unary"), ("gateway.southbound_dispatch", "stream"),
    ]
