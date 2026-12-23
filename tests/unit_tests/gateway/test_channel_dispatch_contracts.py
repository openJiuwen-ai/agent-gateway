"""Regression checks for channel dispatch and authenticated TUI requests."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.application.tui_acp import _build_route_config_map
from agent_gateway.channel_manager.base import BaseChannel
from agent_gateway.channel_manager.tui.tui_connect import CliRouteBindParams, build_cli_route_binding
from agent_gateway.routing.protocol_runtime import ProtocolRuntime, ProtocolRuntimeConfig


@pytest.mark.asyncio
async def test_missing_send_is_reported_as_unsupported():
    with pytest.raises(NotImplementedError):
        await BaseChannel.send(SimpleNamespace(channel_id="test"), SimpleNamespace())


async def _dispatch_tui(method, connection_user, **services):
    binding = build_cli_route_binding(CliRouteBindParams(**services))
    routes = _build_route_config_map([binding])
    server = ProtocolRuntime(ProtocolRuntimeConfig(routes=routes), object())
    binding.install(server)
    route = routes[binding.path]
    ws = SimpleNamespace(_gateway_user_id=connection_user, send=AsyncMock())
    if method == "tui.disconnect":
        await server._bind_request_session(route, "session", ws)
    frame = {
        "type": "req", "id": "req", "method": method,
        "params": {"session_id": "session", "user_id": "param-user"},
    }
    await server._handle_raw_message(ws, json.dumps(frame), binding.path, route)
    ws.send.assert_awaited_once()
    assert json.loads(ws.send.await_args.args[0])["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("connection_user", "expected"), [(" owner ", "owner"), (None, "param-user")])
async def test_tui_cron_lookup_prefers_dispatched_owner(connection_user, expected):
    cron = SimpleNamespace(list_jobs=AsyncMock(return_value=[]))
    await _dispatch_tui("cron.job.list", connection_user, cron_controller=cron)
    assert cron.list_jobs.await_args.kwargs["user_id"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("connection_user", "expected"), [(" owner ", "owner"), ("   ", "")])
async def test_tui_heartbeat_create_uses_dispatched_user(connection_user, expected):
    heartbeat = SimpleNamespace(create_job=AsyncMock(return_value={}))
    await _dispatch_tui("heartbeat.job.create", connection_user, heartbeat_controller=heartbeat)
    assert heartbeat.create_job.await_args.kwargs["user_id"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup", ["schedule_cancel_agent_sessions_on_disconnect", "cancel_agent_sessions_on_disconnect"])
async def test_tui_disconnect_uses_dispatched_user_for_cleanup(cleanup):
    cancel = AsyncMock(return_value=True)
    await _dispatch_tui("tui.disconnect", " owner ", message_handler=SimpleNamespace(**{cleanup: cancel}))
    cancel.assert_awaited_once()
    assert cancel.await_args.kwargs["user_id"] == "owner"


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup", ["schedule_cancel_agent_sessions_on_disconnect", "cancel_agent_sessions_on_disconnect"])
@pytest.mark.parametrize(("connection_user", "expected"), [(" owner ", "owner"), ("   ", None)])
async def test_tui_transport_close_normalizes_cleanup_user(cleanup, connection_user, expected):
    class Socket:
        _gateway_user_id = connection_user

    cancel = AsyncMock(return_value=True)
    handler = SimpleNamespace(**{cleanup: cancel})
    binding = build_cli_route_binding(CliRouteBindParams(message_handler=handler))
    routes = _build_route_config_map([binding])
    server = ProtocolRuntime(ProtocolRuntimeConfig(routes=routes), object())
    binding.install(server)
    route = routes[binding.path]
    ws = Socket()
    await server._bind_request_session(route, "session", ws)

    await server._teardown_connection(route, ws, binding.path, normal_close=False)

    cancel.assert_awaited_once_with([("tui", "session")], stale_request_keys=[], user_id=expected)
