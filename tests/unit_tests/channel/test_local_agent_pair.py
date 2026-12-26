# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.models import E2AEnvelope

from agent_gateway.southbound.orchestration.assembly import assemble_client
from agent_gateway.southbound.orchestration.local_pair import LocalAgentPair


def test_local_pair_is_opt_in_and_incompatible_extensions_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = SimpleNamespace(is_enterprise=True, client_mode="", shared_directory_layout=False)
    monkeypatch.delenv("AGENT_GATEWAY_LOCAL_AGENTSERVER_INSTANCES", raising=False)
    assert not isinstance(assemble_client(None, profile=profile, uri="ws://localhost:18092"), LocalAgentPair)

    monkeypatch.setenv("AGENT_GATEWAY_LOCAL_AGENTSERVER_INSTANCES", "2")
    client = assemble_client(None, profile=profile, uri="ws://localhost:18092")
    assert isinstance(client, LocalAgentPair)

    with pytest.raises(ValueError, match="direct WebSocket"):
        assemble_client(Mock(), profile=profile, uri="ws://localhost:18092")


@pytest.mark.asyncio
async def test_user_routes_are_deterministic_and_never_failover_to_peer() -> None:
    clients = [Mock(disconnect=AsyncMock(), connect=AsyncMock(), send_request=AsyncMock()) for _ in range(2)]
    pair = LocalAgentPair(*clients)
    await pair.connect("ws://localhost:18092")
    clients[0].connect.assert_awaited_once_with("ws://localhost:18092")
    clients[1].connect.assert_awaited_once_with("ws://localhost:18093")

    observed = set()
    for index in range(20):
        user = f"operator_{index:04d}"
        request = E2AEnvelope(channel="web", user_id=user, method="session.create")
        owner = pair._owner(request)
        observed.add(owner)
        for method in ("chat.send", "chat.interrupt", "session.get"):
            followup = E2AEnvelope(
                channel="web",
                channel_context={"user_id": user},
                session_id="sample-session",
                method=method,
            )
            assert LocalAgentPair(*clients)._owner(followup) is owner
    assert observed == set(clients)

    owner.send_request.side_effect = ConnectionError
    with pytest.raises(ConnectionError):
        await pair.send_request(request)
    assert sum(client.send_request.await_count for client in clients) == 1
    await pair.disconnect()
