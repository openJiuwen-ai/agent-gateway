# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deleting an internal Session must release the ACP/a2a alias entries for it."""

import asyncio
from types import SimpleNamespace

import pytest
from e2a.message import Message

from agent_gateway.channel_manager.tui.tui_connect import (
    CliRouteBindParams,
    build_cli_route_binding,
)
from agent_gateway.channel_manager.web import lifecycle_handlers
from agent_gateway.channel_manager.web.lifecycle_handlers import (
    register_lifecycle_handlers,
    release_session_context_hook,
)
from agent_gateway.message_handler.message_handler import MessageHandler
from agent_gateway.app_gateway import (
    GatewayServer,
    GatewayServerConfig,
    RouteConfig,
)


class _AliasOnlyHandler:
    """The alias maps and release path, without MessageHandler's dependencies."""

    forget_session_context = MessageHandler.forget_session_context
    _resolve_acp_internal_session_id = MessageHandler._resolve_acp_internal_session_id
    _resolve_acp_external_session_id = MessageHandler._resolve_acp_external_session_id
    _resolve_external_channel_session = MessageHandler._resolve_external_channel_session

    def __init__(self) -> None:
        self._session_last_user_query: dict[str, str] = {}
        self._session_last_originator: dict[str, tuple[str, str]] = {}
        self._acp_session_aliases: dict[str, str] = {}
        self._acp_alias_by_internal: dict[str, str] = {}
        self._acp_session_alias_lock = asyncio.Lock()
        self._external_session_aliases: dict[tuple[str, str], str] = {}
        self._external_alias_by_internal: dict[str, tuple[str, str]] = {}
        self._external_session_alias_lock = asyncio.Lock()
        self._created = 0

    async def _ensure_acp_agent_session(self) -> str:
        self._created += 1
        return f"internal-{self._created}"

    async def _allocate_channel_session(self, msg, state) -> str:
        self._created += 1
        return f"internal-{self._created}"


def _a2a_message(external_id: str) -> Message:
    return Message(
        id=f"msg-{external_id}",
        type="req",
        channel_id="a2a",
        session_id=external_id,
        params={"mode": "agent"},
        timestamp=0.0,
        ok=True,
    )


@pytest.mark.asyncio
async def test_forget_session_context_drops_acp_alias() -> None:
    handler = _AliasOnlyHandler()

    internal, aliased = await handler._resolve_acp_internal_session_id("ide-session-1")
    assert (internal, aliased) == ("internal-1", True)
    assert handler._acp_session_aliases == {"ide-session-1": "internal-1"}
    handler._session_last_user_query["internal-1"] = "hello"
    handler._session_last_originator["internal-1"] = ("web", "alice")

    handler.forget_session_context("internal-1")

    assert handler._session_last_user_query == {}
    assert handler._session_last_originator == {}
    assert handler._acp_session_aliases == {}
    assert handler._acp_alias_by_internal == {}
    # No alias left: the caller's id is passed through unchanged.
    assert handler._resolve_acp_external_session_id("internal-1") == "internal-1"


@pytest.mark.asyncio
async def test_forget_session_context_drops_a2a_alias() -> None:
    handler = _AliasOnlyHandler()
    msg = _a2a_message("context-1")

    await handler._resolve_external_channel_session(msg)
    assert msg.session_id == "internal-1"
    assert handler._external_session_aliases == {("a2a", "context-1"): "internal-1"}

    handler.forget_session_context("internal-1")

    assert handler._external_session_aliases == {}
    assert handler._external_alias_by_internal == {}


@pytest.mark.asyncio
async def test_forget_session_context_keeps_aliases_of_other_sessions() -> None:
    handler = _AliasOnlyHandler()
    await handler._resolve_acp_internal_session_id("ide-a")
    await handler._resolve_acp_internal_session_id("ide-b")
    a2a = _a2a_message("context-b")
    await handler._resolve_external_channel_session(a2a)

    handler.forget_session_context("internal-1")

    assert handler._acp_session_aliases == {"ide-b": "internal-2"}
    assert handler._external_session_aliases == {("a2a", "context-b"): "internal-3"}
    assert handler._resolve_acp_external_session_id("internal-2") == "ide-b"


def test_forget_session_context_ignores_blank_ids_for_aliases() -> None:
    handler = _AliasOnlyHandler()
    handler._acp_session_aliases["ide-a"] = "internal-1"
    handler._acp_alias_by_internal["internal-1"] = "ide-a"

    handler.forget_session_context("")
    handler.forget_session_context("   ")
    handler.forget_session_context(None)

    assert handler._acp_session_aliases == {"ide-a": "internal-1"}
    assert handler._acp_alias_by_internal == {"internal-1": "ide-a"}


@pytest.mark.asyncio
async def test_alias_maps_enforce_one_to_one_inverse_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _AliasOnlyHandler()

    async def shared_session() -> str:
        return "shared-internal"

    monkeypatch.setattr(handler, "_ensure_acp_agent_session", shared_session)
    monkeypatch.setattr(handler, "_allocate_channel_session", lambda _msg, _state: shared_session())
    await handler._resolve_acp_internal_session_id("ide-first")
    await handler._resolve_acp_internal_session_id("ide-second")
    await handler._resolve_external_channel_session(_a2a_message("ctx-first"))
    await handler._resolve_external_channel_session(_a2a_message("ctx-second"))

    assert handler._acp_session_aliases == {"ide-second": "shared-internal"}
    assert handler._acp_alias_by_internal == {"shared-internal": "ide-second"}
    assert handler._resolve_acp_external_session_id("shared-internal") == "ide-second"
    assert handler._external_session_aliases == {("a2a", "ctx-second"): "shared-internal"}
    assert handler._external_alias_by_internal == {"shared-internal": ("a2a", "ctx-second")}

    handler.forget_session_context("shared-internal")

    assert handler._acp_session_aliases == {}
    assert handler._acp_alias_by_internal == {}
    assert handler._external_session_aliases == {}
    assert handler._external_alias_by_internal == {}


@pytest.mark.asyncio
async def test_original_session_metadata_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = _AliasOnlyHandler()
    await handler._resolve_acp_internal_session_id("ide-session-1")

    resolved = handler._resolve_acp_external_session_id(
        "internal-1", {"acp_original_session_id": "ide-session-1"}
    )

    assert resolved == "ide-session-1"


class _FakeChannel:
    def __init__(self) -> None:
        self.channel_id = "web"
        self.clients = []
        self.methods = {}
        self.responses = []
        self.ensure_lifecycle_watch = None

    def register_method(self, method, handler) -> None:
        self.methods[method] = handler

    async def send_response(self, ws, req_id, ok, payload=None, error=None, code=None) -> None:
        self.responses.append({"req_id": req_id, "ok": ok, "payload": payload})

    def connection_user_id(self, ws):
        return ""


@pytest.mark.asyncio
async def test_session_delete_releases_aliases_after_agent_confirms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _AliasOnlyHandler()
    await handler._resolve_acp_internal_session_id("ide-session-1")

    async def fake_fetch_agent_unary(**kwargs):
        return True, {"session_id": kwargs["params"].get("session_id") or "batch"}

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_fetch_agent_unary)

    channel = _FakeChannel()
    register_lifecycle_handlers(
        channel,
        resolve_client=lambda: None,
        resolve_cron=lambda: None,
        on_session_deleted=release_session_context_hook(lambda: handler),
    )

    await channel.methods["session.delete"](
        object(), "delete-1", {"session_id": "internal-1"}, "current"
    )

    assert channel.responses[-1]["ok"] is True
    assert handler._acp_session_aliases == {}
    assert handler._external_session_aliases == {}


@pytest.mark.asyncio
async def test_session_delete_batch_skips_failed_and_pending_until_poll_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _AliasOnlyHandler()
    await handler._resolve_acp_internal_session_id("ide-completed")
    await handler._resolve_acp_internal_session_id("ide-pending")
    await handler._resolve_acp_internal_session_id("ide-failed")

    ws = object()
    channel = _FakeChannel()
    channel.clients.append(ws)
    polls = 0
    original_sleep = asyncio.sleep

    async def fake_fetch_agent_unary(**kwargs):
        nonlocal polls
        if kwargs["req_method"].value == "project.lifecycle":
            polls += 1
            if polls == 1:
                return True, {
                    "events": [
                        {
                            "event": "session.lifecycle",
                            "kind": "delete",
                            "completed": True,
                            "payload": {"resource_id": "internal-2", "project_id": "p1", "revision": 1},
                            "result": {"session_id": "internal-2", "ok": True, "accepted": True, "finalizing": True},
                        }
                    ]
                }
            assert channel.clients == []
            return True, {
                "events": [
                    {
                        "event": "session.lifecycle",
                        "kind": "delete",
                        "completed": True,
                        "payload": {"resource_id": "internal-2", "project_id": "p1", "revision": 2},
                        "result": {
                            "session_id": "internal-2",
                            "ok": True,
                            "accepted": True,
                            "finalizing": False,
                            "stop_pending": False,
                        },
                    }
                ]
            }
        return True, {
            "results": [
                {"session_id": "internal-1", "ok": True},
                {"session_id": "internal-2", "ok": True, "accepted": True, "finalizing": True},
                {"session_id": "internal-3", "ok": False, "code": "SESSION_BUSY"},
            ]
        }

    async def poll_again(_delay):
        if polls == 1:
            assert handler._acp_session_aliases == {
                "ide-pending": "internal-2",
                "ide-failed": "internal-3",
            }
        elif polls >= 2:
            channel.clients.clear()
        await original_sleep(0)

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_fetch_agent_unary)
    monkeypatch.setattr(lifecycle_handlers.asyncio, "sleep", poll_again)

    register_lifecycle_handlers(
        channel,
        resolve_client=lambda: None,
        resolve_cron=lambda: None,
        on_session_deleted=release_session_context_hook(lambda: handler),
    )

    await channel.methods["session.delete"](
        ws,
        "delete-batch",
        {"session_ids": ["internal-1", "internal-2", "internal-3"]},
        "current",
    )
    assert handler._acp_session_aliases == {
        "ide-pending": "internal-2",
        "ide-failed": "internal-3",
    }

    watcher = next(task for task in asyncio.all_tasks() if task.get_name() == "web-lifecycle-events")
    await asyncio.wait_for(watcher, 1)
    assert handler._acp_session_aliases == {"ide-failed": "internal-3"}


@pytest.mark.asyncio
async def test_pending_delete_completes_after_last_client_disconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _AliasOnlyHandler()
    await handler._resolve_acp_internal_session_id("ide-pending")

    ws = object()
    channel = _FakeChannel()
    channel.clients.append(ws)
    allow_lifecycle = asyncio.Event()
    polls = 0
    original_sleep = asyncio.sleep

    async def fake_call(**kwargs) -> tuple[bool, dict]:
        nonlocal polls
        if kwargs["req_method"].value == "project.lifecycle":
            await allow_lifecycle.wait()
            polls += 1
            if polls == 1:
                return True, {
                    "events": [
                        {
                            "event": "session.lifecycle",
                            "kind": "delete",
                            "completed": True,
                            "payload": {
                                "resource_id": "internal-1",
                                "project_id": "p1",
                                "revision": 1,
                            },
                            "result": {
                                "session_id": "internal-1",
                                "ok": True,
                                "accepted": True,
                                "finalizing": True,
                            },
                        }
                    ]
                }
            return True, {
                "events": [
                    {
                        "event": "session.lifecycle",
                        "kind": "delete",
                        "completed": True,
                        "payload": {
                            "resource_id": "internal-1",
                            "project_id": "p1",
                            "revision": 2,
                        },
                        "result": {
                            "session_id": "internal-1",
                            "ok": True,
                            "accepted": True,
                            "finalizing": False,
                            "stop_pending": False,
                        },
                    }
                ]
            }
        return True, {
            "results": [
                {
                    "session_id": "internal-1",
                    "ok": True,
                    "accepted": True,
                    "finalizing": True,
                }
            ]
        }

    async def poll_immediately(_delay):
        await original_sleep(0)

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    monkeypatch.setattr(lifecycle_handlers.asyncio, "sleep", poll_immediately)

    register_lifecycle_handlers(
        channel,
        resolve_client=lambda: None,
        resolve_cron=lambda: None,
        on_session_deleted=release_session_context_hook(lambda: handler),
    )

    await channel.methods["session.delete"](
        ws,
        "delete-pending",
        {"session_id": "internal-1"},
        "current",
    )
    assert handler._acp_session_aliases == {"ide-pending": "internal-1"}

    channel.clients.clear()
    allow_lifecycle.set()

    watcher = next(task for task in asyncio.all_tasks() if task.get_name() == "web-lifecycle-events")
    await asyncio.wait_for(watcher, 1)

    assert polls == 2
    assert handler._acp_session_aliases == {}
    assert handler._acp_alias_by_internal == {}


@pytest.mark.asyncio
async def test_pending_delete_timeout_releases_alias_and_stops_watcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _AliasOnlyHandler()
    await handler._resolve_acp_internal_session_id("ide-pending")

    ws = object()
    channel = _FakeChannel()
    channel.clients.append(ws)
    polls = 0
    original_sleep = asyncio.sleep

    async def fake_call(**kwargs) -> tuple[bool, dict]:
        nonlocal polls
        if kwargs["req_method"].value == "project.lifecycle":
            polls += 1
            channel.clients.clear()
            return True, {"events": []}
        return True, {
            "results": [
                {
                    "session_id": "internal-1",
                    "project_id": "p1",
                    "ok": True,
                    "accepted": True,
                    "finalizing": True,
                }
            ]
        }

    async def poll_immediately(_delay):
        await original_sleep(0)

    monkeypatch.setattr(lifecycle_handlers, "_PENDING_DELETE_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    monkeypatch.setattr(lifecycle_handlers.asyncio, "sleep", poll_immediately)

    register_lifecycle_handlers(
        channel,
        resolve_client=lambda: None,
        resolve_cron=lambda: None,
        on_session_deleted=release_session_context_hook(lambda: handler),
    )

    await channel.methods["session.delete"](
        ws,
        "delete-pending",
        {"session_id": "internal-1"},
        "current",
    )

    watcher = next(task for task in asyncio.all_tasks() if task.get_name() == "web-lifecycle-events")
    await asyncio.wait_for(watcher, 1)

    assert polls == 1
    assert handler._acp_session_aliases == {}
    assert handler._acp_alias_by_internal == {}


def test_forget_session_context_preserves_rebound_forward_entry() -> None:
    handler = _AliasOnlyHandler()
    handler._acp_session_aliases["ide-rebound"] = "internal-new"
    handler._acp_alias_by_internal["internal-old"] = "ide-rebound"
    handler._external_session_aliases[("a2a", "ctx-rebound")] = "internal-new"
    handler._external_alias_by_internal["internal-old"] = ("a2a", "ctx-rebound")

    handler.forget_session_context("internal-old")

    assert handler._acp_session_aliases == {"ide-rebound": "internal-new"}
    assert handler._external_session_aliases == {("a2a", "ctx-rebound"): "internal-new"}


@pytest.mark.asyncio
async def test_tui_session_delete_releases_aliases_and_runs_project_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _AliasOnlyHandler()
    await handler._resolve_acp_internal_session_id("ide-tui")
    handler._session_last_user_query["internal-1"] = "from tui"
    handler._session_last_originator["internal-1"] = ("tui", "alice")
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
    route = RouteConfig(path="/tui", channel_id="tui", session_bind_handler=binding.session_bind_handler)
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
        assert handler._acp_session_aliases == {}
        assert handler._session_last_user_query == {}
        assert handler._session_last_originator == {}
    finally:
        watchers = [task for task in asyncio.all_tasks() if task.get_name() == "web-lifecycle-events"]
        for task in watchers:
            task.cancel()
        await asyncio.gather(*watchers, return_exceptions=True)
