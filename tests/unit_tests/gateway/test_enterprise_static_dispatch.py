# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Business dispatch owns the request before enterprise fixed-target preparation."""

import asyncio
from contextlib import aclosing
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponse
from e2a.models import E2AEnvelope

from agent_gateway.common.expert_packages import METADATA_KEY
from agent_gateway.extensions_v2.business_models import Rejected, UnaryResult
from agent_gateway.extensions_v2.business_runtime import execute_operation, invoke_business, run_business_handler
from agent_gateway.southbound import client as client_module
from agent_gateway.southbound.orchestration.assembly import assemble_client
from agent_gateway.startup.deployment_profile import DeploymentProfile
from tests.unit_tests.gateway.test_static_southbound_client import URL, Socket

REWRITTEN = {"text": "after", "bot_id": "untrusted"}


def _install_dispatch(monkeypatch, action, lookup, socket):
    async def handler(event, ops, next_handler):
        if action == "reject":
            return Rejected("FORBIDDEN", "blocked")
        if action == "takeover":
            return UnaryResult(AgentResponse(request_id="r", channel_id="web", payload={"taken": True}))
        if action == "rewrite":
            return await execute_operation(ops, event.event_type, {"method": "history.get", "params": REWRITTEN})
        return await next_handler()

    async def trigger(event, session, *, trigger_context):
        lookup.assert_not_awaited()
        assert not socket.sent
        return await run_business_handler(
            handler, object(), event, object(), partial(trigger_context.execute, event.event_input),
        )

    bus = SimpleNamespace(trigger=AsyncMock(side_effect=trigger))
    runtime = SimpleNamespace(config=SimpleNamespace(enabled=action != "disabled"), _started=True, bus=bus)
    dispatch = AsyncMock(wraps=partial(invoke_business, runtime=runtime))
    monkeypatch.setattr(client_module, "invoke_business", dispatch)
    return dispatch, bus


@pytest.mark.parametrize("mode", ["unary", "stream"])
@pytest.mark.parametrize("action", ["disabled", "allow", "rewrite", "takeover", "reject"])
async def test_enterprise_fixed_dispatch_controls_lookup_and_delivery(monkeypatch, mode, action):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    socket = Socket()
    monkeypatch.setattr("websockets.legacy.client.connect", AsyncMock(return_value=socket))
    packages = [{"kind": "agent_template", "id": "bound"}]
    lookup = AsyncMock(return_value=packages)
    monkeypatch.setattr("agent_gateway.enterprise.capabilities.experts.bound_packages.packages_for_bot", lookup)
    dispatch, bus = _install_dispatch(monkeypatch, action, lookup, socket)
    profile = DeploymentProfile(
        edition="enterprise", runtime_profile="", client_mode="", agent_client_type="websocket",
    )
    client = assemble_client(None, profile=profile, uri=URL)
    request = E2AEnvelope(
        method="chat.send", request_id="r", channel="web", session_id="s", params={"text": "before"},
        channel_context={
            "routing": {"bot_id": "trusted"}, METADATA_KEY: [{"kind": "agent_template", "id": "fake"}],
        },
    )
    try:
        await client.connect(URL)
        async with asyncio.timeout(5):
            if mode == "stream":
                async with aclosing(client.send_request_stream(request)) as stream:
                    result = await anext(stream)
            else:
                result = await client.send_request(request)
                assert result.ok is (action != "reject")
    finally:
        await client.disconnect()

    dispatch.assert_awaited_once()
    assert dispatch.await_args.args[0] == "gateway.southbound_dispatch"
    assert dispatch.await_args.args[1].mode == mode
    assert bus.trigger.await_count == (0 if action == "disabled" else 1)
    if action in ("takeover", "reject"):
        if mode == "stream":
            assert result.is_complete
        expected = {"taken": True} if action == "takeover" else {"code": "FORBIDDEN", "error": "blocked"}
        assert result.payload == expected
        lookup.assert_not_awaited()
        assert not socket.sent
        return

    lookup.assert_awaited_once_with("trusted")
    sent, = socket.sent
    assert sent["channel_context"][METADATA_KEY] == packages
    assert sent["method"] == ("history.get" if action == "rewrite" else "chat.send")
    assert sent["params"] == (REWRITTEN if action == "rewrite" else {"text": "before"})
    assert sent["is_stream"] is (mode == "stream")
    assert result.payload == {"value": 2 if mode == "stream" else 1}
