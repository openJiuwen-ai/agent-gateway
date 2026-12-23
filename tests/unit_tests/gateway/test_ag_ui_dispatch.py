# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise AG-UI's distinction between no dispatch and an uncertain host outcome."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from e2a.agent_models import AgentResponse
from fastapi import FastAPI

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.protocol.ag_ui.http import AGUIConfig, attach_ag_ui_routes
from agent_gateway.channel_manager.protocol.ag_ui.store import ThreadKey
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.extensions.runtime_management_extension.runtime_routed_client import RuntimeRoutedAgentClient
from agent_gateway.message_handler import MessageHandler
from agent_gateway.southbound.control.runtime import FatalRouteError, RetryableRouteError, RouteResult
from tests.unit_tests.gateway.test_ag_ui import decode
from tests.unit_tests.gateway.test_ag_ui_identity import sources
from tests.unit_tests.gateway.test_ag_ui_user_plane import _pending_run, _post, gateways


@pytest.fixture(autouse=True)
def isolate_runtime_transport(monkeypatch):
    # No network transport or Runtime mTLS configuration is needed for these adapters.
    monkeypatch.setattr(
        "agent_gateway.extensions.runtime_management_extension.runtime_routed_client.load_gateway_link_profile",
        lambda: None,
    )


async def test_web_session_archive_keeps_legacy_error_when_agent_disabled(monkeypatch):
    from agent_gateway.channel_manager.web.lifecycle_handlers import register_lifecycle_handlers
    from agent_gateway.config.enterprise import access
    from tests.unit_tests.gateway.test_lifecycle_handlers import _FakeChannel

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    repository = SimpleNamespace(get=AsyncMock(return_value={"enabled": False}))
    monkeypatch.setattr(access, "get_enterprise_record_repository", lambda kind: repository)
    manager = AsyncMock()
    router = RuntimeRoutedAgentClient(route_client=manager, http_client=AsyncMock())
    await router.connect("")
    try:
        channel = _FakeChannel()
        register_lifecycle_handlers(channel, lambda: router, lambda: None)
        ws = SimpleNamespace(_web_routing={"group_id": "org", "bot_id": "bot"})
        await channel.methods["session.archive"](ws, "req", {"session_ids": ["sid"]}, "sid", "alice")
        reply = channel.responses[-1]
        assert reply["ok"] is False and reply["code"] == "SERVICE_UNAVAILABLE"
        assert reply["payload"] == {"error": "Agent access denied", "code": "SERVICE_UNAVAILABLE"}
        manager.route.assert_not_awaited()
    finally:
        await router.disconnect()


@pytest.fixture
async def pending(gateways, monkeypatch):
    payload = await _pending_run(gateways)
    identity, sid, _, _ = gateways.host.inputs[0]
    key = ThreadKey(identity.storage_principal(), "thread")
    before, owner = await gateways.stores[0].load(key)
    assert owner is None and len(before["pending"]) == 2
    manager, pod = AsyncMock(), AsyncMock()
    target = RouteResult("http://pod/sse", "pod", "route")

    async def history(env, **kwargs):
        assert env.method == "history.get" and env.session_id == sid
        records = await gateways.host.history(env.user_id, sid)
        return AgentResponse(env.request_id, env.channel, payload={"messages": records, "total_pages": 1})

    pod.send_request.side_effect = history
    router = RuntimeRoutedAgentClient(
        route_client=manager, http_client=pod, touch_interval_seconds=0, route_attempts=1,
    )
    await router.connect("")
    try:
        handler = object.__new__(MessageHandler)
        handler.agent_client = router
        handler._session_login_bindings = SimpleNamespace(lookup=AsyncMock(return_value=None))
        handler._effective_session_model = AsyncMock(return_value=None)
        channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
        channel.ag_ui_agent_client = router
        channel.ag_ui_message_handler = handler
        app = FastAPI()
        config = AGUIConfig(execution_timeout=0.3)
        attach_ag_ui_routes(app, channel, store=gateways.stores[1], config=config)
        yield SimpleNamespace(
            app=app, payload=payload, before=before, key=key, manager=manager, pod=pod, target=target,
        )
    finally:
        await router.disconnect()


@pytest.mark.parametrize("failure", [
    RetryableRouteError("private route detail", code="NO_POD_AVAILABLE"),
    FatalRouteError("private route detail", code="CONFIG_NOT_FOUND"),
    RouteResult("http://[broken/sse", "pod", "route"),
])
async def test_first_route_failure_releases_pending_batch(pending, gateways, failure):
    # History was read successfully. The chat has not reached the Pod.
    pending.manager.route.side_effect = [pending.target, failure]
    at_error = []

    async def observe_error(scope, receive, send):
        async def intercept(message):
            await send(message)
            if b"RUN_ERROR" in message.get("body", b""):
                at_error.append(await gateways.stores[0].load(pending.key))

        await pending.app(scope, receive, intercept)

    response = await _post(observe_error, pending.payload)
    assert at_error == [(pending.before, None)]
    terminal = decode(response)[-1]
    assert (terminal["type"], terminal["code"]) == ("RUN_ERROR", "SERVICE_UNAVAILABLE")
    assert "private route detail" not in response.text
    assert pending.manager.route.await_count == 2  # no subsequent cancel route
    pending.pod.send_request_stream.assert_not_called()
    assert await gateways.stores[0].load(pending.key) == (pending.before, None)

    duplicate = await _post(gateways.first, pending.payload)
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "DUPLICATE_RUN"
    retry = await _post(gateways.first, {**pending.payload, "runId": "r3"})
    assert decode(retry)[-1]["type"] == "RUN_FINISHED"
    assert len(gateways.host.creates) == 1 and len(gateways.host.inputs) == 2
    assert gateways.host.inputs[1][1] == pending.before["session_id"]
    assert len(gateways.host.inputs[1][3]["answers"]) == 2


@pytest.mark.parametrize("phase", ["admission", "route"])
@pytest.mark.parametrize("disconnect", [False, True])
async def test_interrupted_before_dispatch_preserves_pending_tools(pending, gateways, sources, phase, disconnect):
    waiting = asyncio.Event()

    async def resource(**kwargs):
        # On resume the resource is read for preflight, history.get and chat.send.
        if phase == "admission" and sources.get.await_count == 3:
            waiting.set()
            await asyncio.Event().wait()
        return {"enabled": True}

    async def route(**kwargs):
        if pending.manager.route.await_count == 1:
            return pending.target  # history
        if phase == "route" and pending.manager.route.await_count == 2:
            waiting.set()
            await asyncio.Event().wait()
        raise FatalRouteError("unexpected cancellation", code="CONFIG_NOT_FOUND")

    sources.get.reset_mock()
    sources.get.side_effect = resource
    pending.manager.route.side_effect = route
    task = asyncio.create_task(_post(pending.app, pending.payload))
    await asyncio.wait_for(waiting.wait(), timeout=5)
    if disconnect:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert decode(await task)[-1]["code"] == "EXECUTION_TIMEOUT"
    assert pending.manager.route.await_count == (1 if phase == "admission" else 2)
    pending.pod.send_request_stream.assert_not_called()
    assert await gateways.stores[0].load(pending.key) == (pending.before, None)
    retry = await _post(gateways.first, {**pending.payload, "runId": "r3"})
    assert decode(retry)[-1]["type"] == "RUN_FINISHED"
    assert len(gateways.host.inputs) == 2


@pytest.mark.parametrize("reroute", [False, True])
async def test_failure_after_first_dispatch_still_requires_confirmed_stop(pending, gateways, reroute):
    failure = httpx.ConnectError("connect failed") if reroute else httpx.ReadError("lost reply")
    read_chunk = AsyncMock(side_effect=failure)

    async def broken_stream(env, **kwargs):
        yield await read_chunk(env.method)

    pending.pod.send_request_stream = broken_stream
    routes = [pending.target, pending.target]  # history and first chat
    if reroute:
        routes.append(RetryableRouteError("reroute failed", code="NO_POD_AVAILABLE"))
    routes.append(RetryableRouteError("cancel unavailable", code="NO_POD_AVAILABLE"))
    pending.manager.route.side_effect = routes
    assert decode(await _post(pending.app, pending.payload))[-1]["type"] == "RUN_ERROR"
    read_chunk.assert_awaited_once_with("chat.send")
    assert pending.manager.route.await_count == len(routes)
    snapshot, owner = await gateways.stores[0].load(pending.key)
    assert owner and snapshot["blocked"] and snapshot["pending"] == pending.before["pending"]
    retry = await _post(gateways.first, {**pending.payload, "runId": "r3"})
    assert retry.status_code == 409 and retry.json()["code"] == "THREAD_BUSY"
