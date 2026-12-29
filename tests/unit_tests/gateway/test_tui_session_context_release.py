# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A TUI Session deletion must release the per-session context too."""

import asyncio
from types import SimpleNamespace

import pytest

from agent_gateway.app_gateway import (
    GatewayServer,
    GatewayServerConfig,
    RouteConfig,
)
from agent_gateway.channel_manager.tui.tui_connect import (
    CliRouteBindParams,
    build_cli_route_binding,
)
from agent_gateway.channel_manager.web import lifecycle_handlers
from agent_gateway.channel_manager.web.lifecycle_handlers import (
    compose_session_deleted_hooks,
)
from agent_gateway.message_handler.message_handler import MessageHandler


class _CacheOnlyHandler:
    """The per-session dicts MessageHandler owns, without its dependencies."""

    forget_session_context = MessageHandler.forget_session_context

    def __init__(self) -> None:
        self._session_last_user_query = {"internal-1": "from tui"}
        self._session_last_originator = {"internal-1": ("tui", "alice")}
        self._acp_session_aliases: dict[str, str] = {}
        self._acp_alias_by_internal: dict[str, str] = {}
        self._external_session_aliases: dict[tuple[str, str], str] = {}
        self._external_alias_by_internal: dict[str, tuple[str, str]] = {}


def test_compose_session_deleted_hooks() -> None:
    assert compose_session_deleted_hooks() is None
    assert compose_session_deleted_hooks(None) is None

    async def hook(_project_id, _session_id) -> None:
        return None

    assert compose_session_deleted_hooks(hook) is hook


@pytest.mark.asyncio
async def test_composed_hooks_run_every_hook_and_isolate_failures() -> None:
    calls: list[str] = []

    async def failing(_project_id, _session_id) -> None:
        calls.append("failing")
        raise RuntimeError("boom")

    async def working(_project_id, _session_id) -> None:
        calls.append("working")

    combined = compose_session_deleted_hooks(failing, working)
    await combined("p1", "s1")

    assert calls == ["failing", "working"]


@pytest.mark.asyncio
async def test_tui_session_delete_releases_context_and_runs_project_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _CacheOnlyHandler()
    left_events: list[tuple[str, str]] = []

    async def on_left(project_id: str, session_id: str) -> None:
        left_events.append((project_id, session_id))

    async def fake_call(**kwargs):
        name = kwargs["req_method"].value
        if name == "project.lifecycle":
            await asyncio.Event().wait()
        if name == "session.get_metadata":
            return False, {"code": "NOT_FOUND"}
        return True, {"results": [{"session_id": "internal-1", "project_id": "p1", "ok": True}]}

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    monkeypatch.setattr("agent_gateway.routing.e2a_proxy.fetch_agent_unary", fake_call)

    binding = build_cli_route_binding(
        CliRouteBindParams(
            agent_client=object(),
            message_handler=handler,
            on_session_left_project=on_left,
        )
    )
    route = RouteConfig(
        path="/tui", channel_id="tui", session_bind_handler=binding.session_bind_handler
    )
    server = GatewayServer(GatewayServerConfig(routes={"/tui": route}), SimpleNamespace())
    binding.install(server)

    class _Socket:
        closed = False
        _gateway_user_id = "u1"

        async def send(self, _frame: str) -> None:
            return None

    try:
        await route.local_handlers["session.delete"](
            _Socket(), "req-tui-del", {"session_id": "internal-1"}, "internal-1", "u1"
        )

        assert left_events == [("p1", "internal-1")]
        assert handler._session_last_user_query == {}
        assert handler._session_last_originator == {}
    finally:
        watchers = [
            task for task in asyncio.all_tasks() if task.get_name() == "web-lifecycle-events"
        ]
        for task in watchers:
            task.cancel()
        await asyncio.gather(*watchers, return_exceptions=True)
