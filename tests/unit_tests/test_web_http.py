# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Gateway Web HTTP core-route tests (avoid heavy gateway package import side-effects)."""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import logging
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import agent_gateway

from tests._support.contract_snapshot import assert_contract_baseline

ROOT = Path(agent_gateway.__file__).resolve().parent
OUTBOUND_PATH = ROOT / "channel_manager" / "web" / "outbound.py"
HTTP_PATH = ROOT / "channel_manager" / "web" / "web_http_routes.py"
TIMEOUTS_PATH = ROOT / "channel_manager" / "web" / "web_http_timeouts.py"
ROUTES_PATH = ROOT / "channel_manager" / "web" / "http_routes" / "mapped.py"


def _load_module(mod_name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


outbound_mod = _load_module("jw_outbound_under_test", OUTBOUND_PATH)


class _FakePeer:
    def __init__(self, frames: list[dict[str, Any]]):
        self._frames = list(frames)
        self.closed = False

    async def wait_response(self, req_id: str, *, timeout: float = 60.0, result_event=None) -> dict[str, Any]:
        for f in self._frames:
            if f.get("type") == "res" and f.get("id") == req_id:
                return f
        return {"type": "res", "id": req_id, "ok": False, "error": "missing", "code": "NOT_FOUND", "payload": {}}

    async def iter_sse_frames(self, req_id: str, *, timeout: float = 600.0, **_kwargs):
        for f in self._frames:
            yield f


@pytest.fixture
def app_with_mock(monkeypatch: pytest.MonkeyPatch) -> tuple[FastAPI, AsyncMock]:
    # Stub dispatch module before loading web_http_routes.
    # Use monkeypatch.setitem so xdist workers restore the real module after
    # this fixture (otherwise later file-api tests import the bare stub).
    dispatch_mod = ModuleType("agent_gateway.channel_manager.web.web_http_dispatch")
    dispatch_mock = AsyncMock()
    dispatch_mod.dispatch_http_request = dispatch_mock  # type: ignore[attr-defined]
    monkeypatch.setitem(
        sys.modules,
        "agent_gateway.channel_manager.web.web_http_dispatch",
        dispatch_mod,
    )

    # Minimal package parents so relative imports in web_http_routes resolve if any
    for pkg in (
        "jiuwenswarm",
        "gateway",
        "agent_gateway.channel_manager",
        "agent_gateway.channel_manager.web",
    ):
        if pkg not in sys.modules:
            m = ModuleType(pkg)
            m.__path__ = []  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, pkg, m)

    # http_routes package so the real mapped table can load as a submodule.
    # Package __init__ is replaced by this stub; expose special-route hook used by
    # register_web_http_api_routes (workspace download is covered elsewhere).
    routes_pkg = ModuleType("agent_gateway.channel_manager.web.http_routes")
    routes_pkg.__path__ = [str(ROUTES_PATH.parent)]  # type: ignore[attr-defined]
    routes_pkg.register_special_http_routes = (  # type: ignore[attr-defined]
        lambda app, channel: None
    )
    monkeypatch.setitem(sys.modules, "agent_gateway.channel_manager.web.http_routes", routes_pkg)

    # Real mapped table (no Gateway imports) so routes can be registered.
    _load_module(
        "agent_gateway.channel_manager.web.http_routes.mapped",
        ROUTES_PATH,
    )

    # web_http_routes also mounts trajectory routes; stub to avoid heavy imports.
    trajectory = ModuleType("agent_gateway.channel_manager.web.trajectory_http")
    trajectory.attach_trajectory_routes = lambda app, channel: None  # type: ignore[attr-defined]
    monkeypatch.setitem(
        sys.modules,
        "agent_gateway.channel_manager.web.trajectory_http",
        trajectory,
    )
    diagnosis = ModuleType("agent_gateway.channel_manager.web.diagnose_http")
    diagnosis.attach_diagnose_routes = lambda app, channel, **kwargs: None
    monkeypatch.setitem(
        sys.modules,
        "agent_gateway.channel_manager.web.diagnose_http",
        diagnosis,
    )

    # web_http_routes imports timeout helpers from web_http_timeouts (stdlib-only).
    _load_module(
        "agent_gateway.channel_manager.web.web_http_timeouts",
        TIMEOUTS_PATH,
    )

    monkeypatch.setitem(sys.modules, "agent_gateway.channel_manager.web.outbound", outbound_mod)

    web_http_routes = _load_module("jw_web_http_api_routes_under_test", HTTP_PATH)
    channel = SimpleNamespace(unregister_request_outbound=AsyncMock())
    app = FastAPI()
    app.state.test_channel = channel
    web_http_routes.register_web_http_api_routes(app, channel)
    return app, dispatch_mock


def test_bind_http_session_create_does_not_inject_session_id():
    sid, params = outbound_mod.bind_http_session("session.create", {})
    assert "session_id" not in params
    assert sid.startswith("webhttp_")
    assert params.get("create_token")


def test_bind_http_session_create_keeps_client_create_token():
    _, params = outbound_mod.bind_http_session(
        "session.create", {"create_token": "client-token-1"},
    )
    assert params["create_token"] == "client-token-1"


def test_bind_http_session_create_strips_client_session_id():
    sid, params = outbound_mod.bind_http_session(
        "session.create", {"session_id": "web_should_not_go_to_agent"},
    )
    assert "session_id" not in params
    assert sid.startswith("webhttp_")
    assert sid != "web_should_not_go_to_agent"


def test_bind_http_session_shared_user_reuses_one_session():
    first, first_params = outbound_mod.bind_http_session(
        "agent_templates.list", {"user_id": "user1", "filter": "mine"}, bind_param=False,
    )
    second, second_params = outbound_mod.bind_http_session(
        "agent_templates.list", {"user_id": "user1"}, bind_param=False,
    )
    assert first == second == "shared_user_user1"
    assert "session_id" not in first_params
    assert "session_id" not in second_params


def test_bind_http_session_bind_param_false_does_not_invent_session_id():
    sid, params = outbound_mod.bind_http_session(
        "permissions.tools.get", {}, bind_param=False,
    )
    assert "session_id" not in params
    assert sid == "shared_user_default"


def test_bind_http_session_sessionless_reads_share_one_route():
    user = {"user_id": "user1"}
    catalog, catalog_params = outbound_mod.bind_http_session(
        "agent_templates.list", user, bind_param=False,
    )
    projects, project_params = outbound_mod.bind_http_session(
        "project.list", {**user, "filter": "all"}, bind_param=False,
    )
    locale, locale_params = outbound_mod.bind_http_session(
        "locale.get_conf", user, bind_param=False,
    )
    assert catalog == projects == locale == "shared_user_user1"
    assert "session_id" not in catalog_params
    assert "session_id" not in project_params
    assert "session_id" not in locale_params
    created, created_params = outbound_mod.bind_http_session(
        "session.create", user,
    )
    assert created.startswith("webhttp_")
    assert created != catalog
    assert "session_id" not in created_params


def test_bind_http_session_sessionless_default_reads_share_one_route():
    user = {"user_id": "user1"}
    sessions, sessions_params = outbound_mod.bind_http_session("session.list", user)
    archived, archived_params = outbound_mod.bind_http_session("session.archived.list", user)
    info, info_params = outbound_mod.bind_http_session("project.info", {**user, "project_id": "p1"})
    config, config_params = outbound_mod.bind_http_session("config.get", user)
    models, models_params = outbound_mod.bind_http_session("models.list", user)
    assert sessions == archived == info == config == models == "shared_user_user1"
    for params in (sessions_params, archived_params, info_params, config_params, models_params):
        assert "session_id" not in params
    # A read carrying an explicit client session still routes to that session.
    explicit, explicit_params = outbound_mod.bind_http_session(
        "session.list", {**user, "session_id": "web_sess"},
    )
    assert explicit == "web_sess"
    assert explicit_params["session_id"] == "web_sess"


def test_bind_http_session_bind_param_false_keeps_client_session_id():
    sid, params = outbound_mod.bind_http_session(
        "skills.list",
        {"session_id": "web_sess"},
        bind_param=False,
    )
    assert params["session_id"] == "web_sess"
    assert sid == "web_sess"


def test_bind_http_session_chat_keeps_session_id():
    sid, params = outbound_mod.bind_http_session("chat.send", {"query": "hi"})
    assert params["session_id"] == sid
    assert sid.startswith("webhttp_")


def test_is_sse_end_frame_enterprise_ignores_foreign_processing_false(monkeypatch):
    monkeypatch.setattr(outbound_mod, "is_enterprise", lambda: True)
    foreign = {
        "type": "event",
        "event": "chat.processing_status",
        "payload": {"is_processing": False, "request_id": "chat-old"},
    }
    own = {
        "type": "event",
        "event": "chat.processing_status",
        "payload": {"is_processing": False, "request_id": "chat-new"},
    }
    assert outbound_mod._is_sse_end_frame(foreign, "chat-new") is False
    assert outbound_mod._is_sse_end_frame(own, "chat-new") is True


def test_http_sse_outbound_enterprise_keeps_open_on_foreign_processing_false(monkeypatch):
    monkeypatch.setattr(outbound_mod, "is_enterprise", lambda: True)

    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        await peer.send(json.dumps({
            "type": "res", "id": "chat-new", "ok": True, "payload": {"accepted": True},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False, "request_id": "chat-old"},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "hi", "request_id": "chat-new"},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.final",
            "payload": {"content": "hi", "request_id": "chat-new"},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False, "request_id": "chat-new"},
        }))
        events = []
        async for f in peer.iter_sse_frames("chat-new", timeout=2):
            events.append(f)
        assert any(e.get("event") == "chat.delta" for e in events)
        assert any(e.get("event") == "chat.final" for e in events)
        assert events[-1].get("event") == "chat.processing_status"
        assert events[-1]["payload"]["request_id"] == "chat-new"

    asyncio.run(_run())


async def test_release_skips_a_missing_outbound():
    channel = SimpleNamespace(unregister_request_outbound=AsyncMock())
    logger = Mock(spec=logging.Logger)
    await outbound_mod.release_request_outbound(channel, None, caller_logger=logger)
    channel.unregister_request_outbound.assert_not_awaited()
    logger.debug.assert_not_called()


async def test_release_propagates_cancellation():
    channel = SimpleNamespace(unregister_request_outbound=AsyncMock(side_effect=asyncio.CancelledError))
    peer = outbound_mod.HttpJsonOutbound()
    logger = Mock(spec=logging.Logger)
    with pytest.raises(asyncio.CancelledError):
        await outbound_mod.release_request_outbound(channel, peer, caller_logger=logger)
    channel.unregister_request_outbound.assert_awaited_once_with(peer)
    logger.debug.assert_not_called()


def test_http_sse_outbound_enterprise_holds_early_status_until_final(monkeypatch):
    monkeypatch.setattr(outbound_mod, "is_enterprise", lambda: True)

    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        await peer.send(json.dumps({
            "type": "res", "id": "chat-9263", "ok": True, "payload": {"accepted": True},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "你好", "request_id": "chat-9263"},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {
                "is_processing": False,
                "request_id": "chat-9263",
                "runtime_state_revision": 4,
            },
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.final",
            "payload": {"content": "你好", "request_id": "chat-9263"},
        }))
        events = []
        async for frame in peer.iter_sse_frames("chat-9263", timeout=2):
            events.append(frame)
        names = [frame.get("event") for frame in events if frame.get("type") == "event"]
        assert names == ["chat.delta", "chat.final", "chat.processing_status"]

    asyncio.run(_run())


def test_http_sse_outbound_enterprise_releases_held_status_when_stream_ends(monkeypatch):
    monkeypatch.setattr(outbound_mod, "is_enterprise", lambda: True)

    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        await peer.send(json.dumps({
            "type": "res", "id": "chat-pause", "ok": True, "payload": {"accepted": True},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "partial", "request_id": "chat-pause"},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False, "request_id": "chat-pause"},
        }))
        peer.note_request_stream_ended()
        events = []
        async for frame in peer.iter_sse_frames("chat-pause", timeout=2):
            events.append(frame)
        names = [frame.get("event") for frame in events if frame.get("type") == "event"]
        assert names == ["chat.delta", "chat.processing_status"]

        # A late chat.final after the stream-end marker must not be required
        # for pause/cancel, but a success-path final must still be accepted
        # before the marker is observed.
        peer2 = outbound_mod.HttpSseOutbound()
        await peer2.send(json.dumps({
            "type": "res", "id": "chat-late", "ok": True, "payload": {"accepted": True},
        }))
        await peer2.send(json.dumps({
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "你好", "request_id": "chat-late"},
        }))
        await peer2.send(json.dumps({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False, "request_id": "chat-late"},
        }))
        await peer2.send(json.dumps({
            "type": "event",
            "event": "chat.final",
            "payload": {"content": "你好", "request_id": "chat-late"},
        }))
        peer2.note_request_stream_ended()
        events2 = []
        async for frame in peer2.iter_sse_frames("chat-late", timeout=2):
            events2.append(frame)
        names2 = [frame.get("event") for frame in events2 if frame.get("type") == "event"]
        assert names2 == ["chat.delta", "chat.final", "chat.processing_status"]

    asyncio.run(_run())


def test_http_sse_outbound_enterprise_idle_status_is_not_held(monkeypatch):
    monkeypatch.setattr(outbound_mod, "is_enterprise", lambda: True)

    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        await peer.send(json.dumps({
            "type": "res", "id": "team-1", "ok": True, "payload": {"accepted": True},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "round", "request_id": "team-1"},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {
                "is_processing": False,
                "idle": True,
                "request_id": "team-1",
            },
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "next", "request_id": "team-1"},
        }))
        events = []
        async for frame in peer.iter_sse_frames("team-1", timeout=2, keepalive=0.05):
            events.append(frame)
            if frame.get("event") == "chat.delta" and frame.get("payload", {}).get("content") == "next":
                break
        names = [frame.get("event") for frame in events if frame.get("type") == "event"]
        assert names[:3] == ["chat.delta", "chat.processing_status", "chat.delta"]
        await peer.close()

    asyncio.run(_run())


def test_http_sse_outbound_enterprise_status_without_content_still_ends(monkeypatch):
    monkeypatch.setattr(outbound_mod, "is_enterprise", lambda: True)

    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        await peer.send(json.dumps({
            "type": "res", "id": "chat-empty", "ok": True, "payload": {"accepted": True},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False, "request_id": "chat-empty"},
        }))
        events = []
        async for frame in peer.iter_sse_frames("chat-empty", timeout=2):
            events.append(frame)
        assert events[-1].get("event") == "chat.processing_status"

    asyncio.run(_run())


def test_http_sse_outbound_enterprise_awaiting_user_input_is_not_held(monkeypatch):
    monkeypatch.setattr(outbound_mod, "is_enterprise", lambda: True)

    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        await peer.send(json.dumps({
            "type": "res", "id": "chat-ask", "ok": True, "payload": {"accepted": True},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "need auth", "request_id": "chat-ask"},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {
                "is_processing": False,
                "awaiting_user_input": True,
                "request_id": "chat-ask",
            },
        }))
        events = []
        async for frame in peer.iter_sse_frames("chat-ask", timeout=2):
            events.append(frame)
        names = [frame.get("event") for frame in events if frame.get("type") == "event"]
        assert names == ["chat.delta", "chat.processing_status"]

    asyncio.run(_run())


def test_http_sse_outbound_session_live_does_not_hold_status(monkeypatch):
    monkeypatch.setattr(outbound_mod, "is_enterprise", lambda: True)

    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        peer.session_live = True
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "live", "request_id": "chat-live"},
        }))
        await peer.send(json.dumps({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False, "request_id": "chat-live"},
        }))
        received = []
        async for frame in peer.iter_open_frames(keepalive=0.05):
            received.append(frame)
            if frame.get("event") == "chat.processing_status":
                break
        assert [frame.get("event") for frame in received] == [
            "chat.delta", "chat.processing_status",
        ]
        await peer.close()

    asyncio.run(_run())


def test_http_json_outbound_wait_response():
    async def _run():
        peer = outbound_mod.HttpJsonOutbound()
        await peer.send(json.dumps({"type": "res", "id": "r1", "ok": True, "payload": {"a": 1}}))
        frame = await peer.wait_response("r1", timeout=2)
        assert frame["ok"] is True
        assert frame["payload"]["a"] == 1

    asyncio.run(_run())


def test_http_json_outbound_wait_response_accepts_chat_error_event():
    async def _run():
        peer = outbound_mod.HttpJsonOutbound()
        peer.accept_frame({
            "type": "event",
            "event": "chat.error",
            "payload": {
                "request_id": "r-quota",
                "error": "WORKSPACE_QUOTA_EXCEEDED",
                "code": "WORKSPACE_QUOTA_EXCEEDED",
            },
        })
        frame = await peer.wait_response("r-quota", timeout=2)
        assert frame["ok"] is False
        assert frame["code"] == "WORKSPACE_QUOTA_EXCEEDED"
        assert frame["error"] == "WORKSPACE_QUOTA_EXCEEDED"

    asyncio.run(_run())


def test_http_sse_outbound_iter_ends_on_final():
    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        await peer.send(json.dumps({"type": "res", "id": "r1", "ok": True, "payload": {"accepted": True}}))
        await peer.send(json.dumps({"type": "event", "event": "chat.delta", "payload": {"content": "x"}}))
        await peer.send(json.dumps({"type": "event", "event": "chat.final", "payload": {"content": "x"}}))
        events = []
        async for f in peer.iter_sse_frames("r1", timeout=2):
            events.append(f)
        assert any(e.get("event") == "chat.delta" for e in events)
        assert events[-1].get("event") == "chat.final"

    asyncio.run(_run())


def _sse_delta(content: str, **payload: object) -> dict:
    body = {"content": content, **payload}
    return {"type": "event", "event": "chat.delta", "payload": body}


def test_http_sse_outbound_overflow_ends_with_error():
    async def _run():
        peer = outbound_mod.HttpSseOutbound(maxsize=2, session_id="s-overflow")
        # Distinct request_id keeps these deltas from merging, so the queue can still fill.
        assert peer.accept_frame(_sse_delta("a", request_id="r-a")) is True
        assert peer.accept_frame(_sse_delta("b", request_id="r-b")) is True
        assert peer.accept_frame(_sse_delta("c", request_id="r-c")) is True
        assert peer.accept_frame(_sse_delta("d", request_id="r-d")) is False
        assert peer.accept_frame({
            "type": "event", "event": "chat.final", "payload": {"content": "abc"},
        }) is False
        events = []
        async for frame in peer.iter_sse_frames("r1", timeout=2):
            events.append(frame)
        event_frames = [frame for frame in events if frame.get("type") == "event"]
        assert [frame.get("event") for frame in event_frames] == [
            "chat.delta", "chat.delta", "chat.delta", "chat.error",
        ]
        assert event_frames[2]["payload"]["content"] == "c"
        assert event_frames[3]["payload"]["code"] == outbound_mod.SSE_OUTBOUND_OVERFLOW
        assert event_frames[3]["payload"]["session_id"] == "s-overflow"
        assert all(frame.get("event") != "chat.processing_status" for frame in event_frames)

    asyncio.run(_run())


def test_http_sse_outbound_waiting_consumer_accepts_sync_burst():
    async def _run():
        peer = outbound_mod.HttpSseOutbound(maxsize=2, session_id="s-burst")
        received: list[dict] = []

        async def _consume() -> None:
            async for frame in peer.iter_open_frames(keepalive=1):
                received.append(frame)

        task = asyncio.create_task(_consume())
        await asyncio.sleep(0)
        for content in ("a", "b", "c"):
            assert peer.accept_frame(_sse_delta(content, session_id="s-burst")) is True
        await peer.close()
        await asyncio.wait_for(task, timeout=1)
        assert "".join(
            frame["payload"]["content"]
            for frame in received
            if frame.get("event") == "chat.delta"
        ) == "abc"
        assert all(frame.get("event") != "chat.error" for frame in received)

    asyncio.run(_run())


def test_http_sse_outbound_overflow_survives_close_while_queue_full():
    async def _run():
        peer = outbound_mod.HttpSseOutbound(maxsize=2, session_id="s-overflow-close")
        for index, content in enumerate(("a", "b", "c")):
            assert peer.accept_frame(_sse_delta(content, request_id=f"r-{index}")) is True
        assert peer.accept_frame(_sse_delta("d", request_id="r-3")) is False
        await peer.close()
        events = []
        async for frame in peer.iter_sse_frames("r1", timeout=2):
            events.append(frame)
        event_frames = [frame for frame in events if frame.get("type") == "event"]
        assert [frame.get("event") for frame in event_frames] == [
            "chat.delta", "chat.delta", "chat.delta", "chat.error",
        ]
        assert [frame["payload"]["content"] for frame in event_frames[:3]] == ["a", "b", "c"]
        assert event_frames[3]["payload"]["code"] == outbound_mod.SSE_OUTBOUND_OVERFLOW
        assert event_frames[3]["payload"]["session_id"] == "s-overflow-close"
        assert all(frame.get("event") != "chat.processing_status" for frame in event_frames)

    asyncio.run(_run())


def test_http_sse_outbound_coalesces_contiguous_deltas_before_queue_fills():
    async def _run():
        peer = outbound_mod.HttpSseOutbound(maxsize=2, session_id="s-coalesce")
        for index in range(40):
            assert peer.accept_frame(_sse_delta("x", session_id="s-coalesce", request_id="r1")) is True
        assert peer._frames.qsize() == 2
        assert peer.accept_frame({
            "type": "event",
            "event": "chat.final",
            "payload": {"content": "x" * 40, "session_id": "s-coalesce", "request_id": "r1"},
        }) is True
        events = []
        async for frame in peer.iter_sse_frames("r1", timeout=2):
            events.append(frame)
        event_frames = [frame for frame in events if frame.get("type") == "event"]
        assert [frame.get("event") for frame in event_frames] == [
            "chat.delta", "chat.delta", "chat.final",
        ]
        assert event_frames[0]["payload"]["content"] == "x" * 32
        assert event_frames[1]["payload"]["content"] == "x" * 8
        assert event_frames[2]["payload"]["content"] == "x" * 40

    asyncio.run(_run())


def test_http_sse_outbound_coalesce_preserves_whitespace_and_stops_at_final():
    async def _run():
        peer = outbound_mod.HttpSseOutbound(session_id="s-space")
        assert peer.accept_frame(_sse_delta("A", session_id="s-space")) is True
        assert peer.accept_frame(_sse_delta(" ", session_id="s-space")) is True
        assert peer.accept_frame(_sse_delta("\n", session_id="s-space")) is True
        assert peer.accept_frame({
            "type": "event", "event": "chat.final", "payload": {"content": "A \n", "session_id": "s-space"},
        }) is True
        events = []
        async for frame in peer.iter_sse_frames("r1", timeout=2):
            events.append(frame)
        event_frames = [frame for frame in events if frame.get("type") == "event"]
        assert event_frames[0]["payload"]["content"] == "A \n"
        assert event_frames[1]["event"] == "chat.final"

    asyncio.run(_run())


def test_http_sse_outbound_full_queue_still_merges_tail_delta():
    async def _run():
        peer = outbound_mod.HttpSseOutbound(maxsize=2, session_id="s-full-merge")
        assert peer.accept_frame(_sse_delta("a", request_id="r-a")) is True
        assert peer.accept_frame(_sse_delta("b", request_id="r-b")) is True
        assert peer.accept_frame(_sse_delta("c", request_id="r-c")) is True
        assert peer._frames.qsize() == 3
        assert peer.accept_frame(_sse_delta("d", request_id="r-c")) is True
        events = []
        await peer.close()
        async for frame in peer.iter_sse_frames("r1", timeout=2):
            events.append(frame)
        contents = [
            frame["payload"]["content"]
            for frame in events
            if frame.get("event") == "chat.delta"
        ]
        assert contents == ["a", "b", "cd"]

    asyncio.run(_run())


def test_http_sse_outbound_coalesce_does_not_mutate_shared_frame():
    shared = _sse_delta("a", session_id="s-share", request_id="r1")
    first = outbound_mod.HttpSseOutbound(maxsize=2, session_id="s-share")
    second = outbound_mod.HttpSseOutbound(maxsize=2, session_id="s-share")
    assert first.accept_frame(shared) is True
    assert second.accept_frame(shared) is True
    incoming = _sse_delta("b", session_id="s-share", request_id="r1")
    assert first.accept_frame(incoming) is True
    assert shared["payload"]["content"] == "a"
    assert second._frames.peek_tail()["payload"]["content"] == "a"
    assert first._frames.peek_tail()["payload"]["content"] == "ab"


def test_http_sse_outbound_enterprise_overflow_ends_on_chat_error(monkeypatch):
    monkeypatch.setattr(outbound_mod, "is_enterprise", lambda: True)

    async def _run():
        peer = outbound_mod.HttpSseOutbound(maxsize=2, session_id="s-overflow-ee")
        assert peer.accept_frame(_sse_delta("a", request_id="r-a")) is True
        assert peer.accept_frame(_sse_delta("b", request_id="r-b")) is True
        assert peer.accept_frame(_sse_delta("c", request_id="r-c")) is True
        assert peer.accept_frame(_sse_delta("d", request_id="r-d")) is False
        events = []
        async for frame in peer.iter_sse_frames("r1", timeout=2):
            events.append(frame)
        event_frames = [frame for frame in events if frame.get("type") == "event"]
        assert [frame.get("event") for frame in event_frames] == [
            "chat.delta", "chat.delta", "chat.delta", "chat.error",
        ]
        assert event_frames[-1]["payload"]["code"] == outbound_mod.SSE_OUTBOUND_OVERFLOW
        assert all(frame.get("payload", {}).get("error") != "stream timeout" for frame in event_frames)

    asyncio.run(_run())


def test_http_sse_outbound_iter_ends_on_history_done():
    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        await peer.send(json.dumps({"type": "res", "id": "r1", "ok": True, "payload": {"accepted": True}}))
        await peer.send(json.dumps({
            "type": "event", "event": "history.message",
            "payload": {"message": {"role": "user", "content": "hi"}},
        }))
        await peer.send(json.dumps({
            "type": "event", "event": "history.message",
            "payload": {"status": "done", "page_idx": 1, "total_pages": 1},
        }))
        events = []
        async for f in peer.iter_sse_frames("r1", timeout=2):
            events.append(f)
        assert events[-1].get("payload", {}).get("status") == "done"

    asyncio.run(_run())


@pytest.mark.parametrize(
    "outbound_type",
    [outbound_mod.HttpJsonOutbound, outbound_mod.HttpSseOutbound],
)
def test_http_outbound_close_signals_queue_once(outbound_type):
    async def _run():
        peer = outbound_type()

        await peer.close()
        await peer.close()

        assert peer.closed is True
        assert await peer._frames.get() is None
        assert peer._frames.empty()

        full = outbound_type()
        full._frames = asyncio.Queue(maxsize=1)
        full._frames.put_nowait({"type": "event"})

        await full.close()

        assert full.closed is True
        assert full._frames.qsize() == 1

    asyncio.run(_run())


@pytest.mark.usefixtures("native_web_transport")
def test_http_dispatch_registers_outbound_not_ws(monkeypatch: pytest.MonkeyPatch):
    """HTTP path must use request Outbound tables, not register_ws."""
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.channel_manager.web import web_http_dispatch as disp

    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    register_calls: list[Any] = []

    async def _no_register(ws, rk, **kwargs):
        register_calls.append((ws, rk))

    monkeypatch.setattr(channel, "register_ws", _no_register)

    async def _handler(ws, req_id, params, session_id, **kwargs):
        await channel.send_response(ws, req_id, ok=True, payload={"pong": True})

    channel.register_method("connection.status", _handler)

    async def _run():
        out, rid, sid = await disp.dispatch_http_request(
            channel,
            method="connection.status",
            params={},
            headers={"X-Request-Id": "req-s3"},
            use_sse=False,
        )
        try:
            assert register_calls == []
            assert out.outbound_id in channel.delivery.request_outbounds
            assert getattr(out, "is_http_outbound", False) is True
            frame = await out.wait_response(rid, timeout=2)
            assert frame["ok"] is True
            assert frame["payload"]["pong"] is True
        finally:
            await channel.unregister_request_outbound(out)
        assert out.outbound_id not in channel.delivery.request_outbounds

    asyncio.run(_run())


def test_http_dispatch_verified_identity_backfills_routing(
    monkeypatch: pytest.MonkeyPatch,
):
    """P4 verified identity must drive both the connection user and routing metadata."""
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import (
        WebChannel,
        WebChannelConfig,
        _WEB_CONNECTION_USER_ID_ATTR,
    )
    from agent_gateway.channel_manager.web import web_http_dispatch as disp

    async def _intercept(**kwargs):
        return False, kwargs["params"], "verified-user"

    monkeypatch.setattr(disp, "_intercept_http_dispatch", _intercept)

    channel = WebChannel(WebChannelConfig(host="localhost", port=0), RobotMessageRouter())

    async def _handler(ws, req_id, params, session_id, **kwargs):
        await channel.send_response(ws, req_id, ok=True, payload={"pong": True})

    channel.register_method("connection.status", _handler)

    async def _run():
        out, _rid, _sid = await disp.dispatch_http_request(
            channel,
            method="connection.status",
            params={},
            headers={"X-Request-Id": "req-verified", "X-User-Id": "client-user"},
            client_host="gateway-test-client",
            use_sse=False,
        )
        try:
            assert getattr(out, _WEB_CONNECTION_USER_ID_ATTR) == "verified-user"
            assert out._web_routing["user_id"] == "verified-user"
        finally:
            await channel.unregister_request_outbound(out)

    asyncio.run(_run())


def test_http_dispatch_sse_consume_finishes_the_stream(monkeypatch: pytest.MonkeyPatch):
    """A synthetic P4 response must not leave the SSE consumer idling to a timeout."""
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.channel_manager.web import web_http_dispatch as disp

    async def _intercept(**kwargs):
        out = kwargs["outbound"]
        assert out.accept_frame(
            {"type": "res", "id": kwargs["req_id"], "ok": True, "payload": {"pong": True}},
        )
        return True, kwargs["params"], None

    monkeypatch.setattr(disp, "_intercept_http_dispatch", _intercept)
    channel = WebChannel(WebChannelConfig(host="localhost", port=0), RobotMessageRouter())

    async def _handler(ws, req_id, params, session_id, **kwargs):
        return None

    channel.register_method("chat.send", _handler)

    async def _run():
        out, req_id, _sid = await disp.dispatch_http_request(
            channel,
            method="chat.send",
            params={},
            headers={"X-Request-Id": "req-sse"},
            use_sse=True,
        )
        try:
            return [frame async for frame in out.iter_sse_frames(req_id, idle_timeout=0.3)]
        finally:
            await channel.unregister_request_outbound(out)

    frames = asyncio.run(_run())

    assert [frame["type"] for frame in frames] == ["res"]
    assert frames[0]["payload"] == {"pong": True}


@pytest.mark.usefixtures("native_web_transport")
def test_http_dispatch_session_create_emits_resolve_identity(
    monkeypatch: pytest.MonkeyPatch,
):
    """session.create + X-User-Id → http_resolve_identity UA。"""
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.channel_manager.web import web_http_dispatch as disp

    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    audit_calls: list[dict[str, Any]] = []

    def _capture_ua(**kwargs: Any) -> None:
        audit_calls.append(kwargs)

    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_emit.emit_audit_ua",
        _capture_ua,
    )
    from agent_gateway.channel_manager.web import client_trust

    monkeypatch.setattr(client_trust, "is_enterprise", lambda: True)

    async def _handler(ws, req_id, params, session_id, **kwargs):
        await channel.send_response(ws, req_id, ok=True, payload={"id": "s1"})

    channel.register_method("session.create", _handler)
    channel.register_method("chat.send", _handler)

    async def _run():
        out, _rid, _sid = await disp.dispatch_http_request(
            channel,
            method="session.create",
            params={"title": "t"},
            headers={
                "X-Request-Id": "req-id-1",
                "X-User-Id": "user-alice",
            },
            client_host="10.0.0.8",
            use_sse=False,
        )
        await channel.unregister_request_outbound(out)

        assert len(audit_calls) == 1
        assert audit_calls[0]["PROC"] == "http_resolve_identity"
        assert audit_calls[0]["SUBMDL"] == "gateway"
        assert audit_calls[0]["UID"] == "user-alice"
        assert audit_calls[0]["request_id"] == "req-id-1"

        audit_calls.clear()
        out2, _rid2, _sid2 = await disp.dispatch_http_request(
            channel,
            method="chat.send",
            params={"content": "hi"},
            headers={
                "X-Request-Id": "req-id-2",
                "X-User-Id": "user-alice",
                "X-Session-Id": "sess-1",
            },
            client_host="10.0.0.8",
            use_sse=False,
        )
        await channel.unregister_request_outbound(out2)
        assert audit_calls == []

        out3, _rid3, _sid3 = await disp.dispatch_http_request(
            channel,
            method="session.create",
            params={},
            headers={"X-Request-Id": "req-id-3"},
            client_host="10.0.0.8",
            use_sse=False,
        )
        await channel.unregister_request_outbound(out3)
        assert audit_calls == []

    asyncio.run(_run())


def test_http_sse_unregister_on_cancel():
    """Client cancel / stop clears request outbound routing tables."""
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.outbound import HttpSseOutbound
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())

    async def _run():
        out = HttpSseOutbound(session_id="sess-cancel")
        oid = channel.register_request_outbound(out)
        assert oid in channel.delivery.request_outbounds
        assert oid in channel.delivery.session_request_outbounds.get("sess-cancel", set())

        # Simulate client disconnect mid-stream: unregister like _stream finally.
        await channel.unregister_request_outbound(out)
        assert oid not in channel.delivery.request_outbounds
        assert not channel.delivery.session_request_outbounds
        assert out.closed is True

        # stop_http / clear_request_outbounds also empties leftovers.
        out2 = HttpSseOutbound(session_id="sess-stop")
        channel.register_request_outbound(out2)
        await channel.delivery.clear()
        assert channel.delivery.request_outbounds == {}
        assert channel.delivery.session_request_outbounds == {}
        assert out2.closed is True

    asyncio.run(_run())


@pytest.mark.asyncio
async def test_pause_drains_full_reply_queue_and_preserves_unrelated_http_peers():
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.outbound import HttpJsonOutbound, HttpSseOutbound
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    original = HttpSseOutbound(session_id="session", maxsize=1)
    live = HttpSseOutbound(session_id="session")
    live.session_live = True
    other = HttpSseOutbound(session_id="other")
    response = HttpJsonOutbound(session_id="session")
    original.emit("chat.delta", {"delta": "queued"})
    try:
        for peer in (original, live, other, response):
            outbound_id = channel.register_request_outbound(peer)
            await channel.finish_chat_sse(outbound_id, "session")
        async with asyncio.timeout(1):
            frames = [frame async for frame in original.iter_sse_frames("old-round")]
        assert [frame["payload"]["delta"] for frame in frames] == ["queued"]
        assert original.closed and not (live.closed or other.closed or response.closed)
    finally:
        await channel.delivery.clear()


@pytest.mark.asyncio
async def test_session_peer_lookup_prunes_closed_http_outbounds():
    from agent_gateway.channel_manager.web.web_delivery_registry import WebDeliveryRegistry

    registry = WebDeliveryRegistry()
    first = outbound_mod.HttpSseOutbound(session_id="session")
    second = outbound_mod.HttpSseOutbound(session_id="session")
    other = outbound_mod.HttpSseOutbound(session_id="other")
    first_id, second_id, other_id = (registry.register(peer) for peer in (first, second, other))

    await first.close()
    assert registry.peers_for_session("session") == {second}
    assert first_id not in registry.request_outbounds
    assert registry.session_request_outbounds["session"] == {second_id}

    await second.close()
    assert registry.peers_for_session("session") == set()
    assert registry.session_request_outbounds == {"other": {other_id}}
    assert registry.request_outbounds == {other_id: other}


def test_sse_idle_timeout_ends_stream():
    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        events = []
        async for f in peer.iter_sse_frames(
            "r1", timeout=5.0, idle_timeout=0.15, keepalive=0.05,
        ):
            events.append(f)
            if f.get("event") == "chat.error":
                break
        assert any(
            e.get("event") == "chat.error"
            and "idle" in str((e.get("payload") or {}).get("error", ""))
            for e in events
        )

    asyncio.run(_run())


def test_sse_zero_timeout_waits_for_final():
    async def _run():
        peer = outbound_mod.HttpSseOutbound()

        async def _emit_final() -> None:
            await asyncio.sleep(0.2)
            await peer.send(json.dumps({"type": "event", "event": "chat.final", "payload": {}}))

        asyncio.create_task(_emit_final())
        events = []
        async for f in peer.iter_sse_frames("r1", timeout=0, keepalive=0.05):
            events.append(f)
        assert events[-1].get("event") == "chat.final"
        assert not any(
            e.get("event") == "chat.error"
            and str((e.get("payload") or {}).get("error", "")) == "stream timeout"
            for e in events
        )

    asyncio.run(_run())


def test_sse_positive_timeout_still_ends_stream():
    async def _run():
        peer = outbound_mod.HttpSseOutbound()
        events = []
        async for f in peer.iter_sse_frames("r1", timeout=0.15, keepalive=0.05):
            events.append(f)
            if f.get("event") == "chat.error":
                break
        assert any(
            e.get("event") == "chat.error"
            and str((e.get("payload") or {}).get("error", "")) == "stream timeout"
            for e in events
        )

    asyncio.run(_run())


@pytest.mark.parametrize("release_error", [None, RuntimeError("release failed")])
@pytest.mark.parametrize("method,path,accept", [
    ("GET", "/api/v1/connection/status", "application/json"),
    ("GET", "/api/v1/sessions/s1/history", "application/json"),
    ("POST", "/api/v1/chat/completions", "text/event-stream"),
])
def test_http_routes_release_outbound_once(app_with_mock, monkeypatch, method, path, accept, release_error):
    app, dispatch = app_with_mock
    peer = _FakePeer([{"type": "res", "id": "r", "ok": True, "payload": {}}])
    dispatch.return_value = peer, "r", "s1"
    release = app.state.test_channel.unregister_request_outbound
    release.side_effect = release_error
    logger = Mock(spec=logging.Logger)
    monkeypatch.setattr(sys.modules["jw_web_http_api_routes_under_test"], "logger", logger)

    body = {"session_id": "s1", "query": "hello"} if method == "POST" else None
    response = TestClient(app).request(method, path, json=body, headers={"Accept": accept})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(accept)
    if accept == "text/event-stream":
        assert "event: web.response" in response.text
    else:
        assert response.json()["ok"] is True
    release.assert_awaited_once_with(peer)
    if release_error is None:
        logger.debug.assert_not_called()
    else:
        logger.debug.assert_called_once_with("[WebHTTP] unregister_request_outbound failed", exc_info=True)


def test_history_json_collects_messages(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}},
            {
                "type": "event",
                "event": "history.message",
                "payload": {"message": {"role": "user", "content": "hi"}, "page_idx": 1, "total_pages": 1},
            },
            {
                "type": "event",
                "event": "history.message",
                "payload": {"status": "done", "page_idx": 1, "total_pages": 1},
            },
        ])
        return peer, rid, "s1"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get("/api/v1/sessions/s1/history")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["messages"][0]["content"] == "hi"
    assert data["page_idx"] == 1
    assert dispatch.await_args.kwargs["params"]["page_idx"] == 1


def test_history_stream_omitted_cursor_forwards_null(app_with_mock):
    """Frontend drops cursor=null from query; gateway must not forward \"\"."""
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}},
            {
                "type": "event",
                "event": "history.message",
                "payload": {
                    "status": "done",
                    "has_more": False,
                    "next_cursor": None,
                    "snapshot_id": "snap",
                },
            },
        ])
        return peer, rid, "web_sid"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get("/api/v1/sessions/web_sid/history", params={"limit": 50})
    assert r.status_code == 200
    params = dispatch.await_args.kwargs["params"]
    assert "cursor" in params
    assert params["cursor"] is None
    assert params["limit"] == 50


def test_openapi_lists_core_routes(app_with_mock):
    app, _dispatch = app_with_mock
    client = TestClient(app, follow_redirects=False)
    spec = client.get("/openapi.json").json()
    assert_contract_baseline("http_openapi", spec)
    assert "/api/v1/health" in spec["paths"]
    assert "/api/v1/chat/completions" in spec["paths"]
    assert "/api/v1/chat/send" not in spec["paths"]
    assert spec["paths"]["/api/v1/sessions"]["post"]["tags"] == ["sessions"]
    post_body = spec["paths"]["/api/v1/sessions"]["post"]["requestBody"]["content"]["application/json"]
    example = post_body.get("example")
    if example is None:
        example = (post_body.get("examples") or {}).get("empty", {}).get("value")
    if example is None:
        example = post_body.get("schema", {}).get("example")
    assert example == {}
    assert not post_body.get("schema", {}).get("required")


def test_health(app_with_mock):
    app, _dispatch = app_with_mock
    client = TestClient(app)
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["data"]["status"] == "ready"


def test_connection_status(app_with_mock):
    app, dispatch = app_with_mock
    peer = _FakePeer([
        {"type": "res", "id": "fixed", "ok": True, "payload": {"agent_ready": True, "protocol_version": "1.0"}},
    ])

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "fixed"
        peer._frames[0]["id"] = rid
        return peer, rid, "sess"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get("/api/v1/connection/status", headers={"X-Request-Id": "fixed"})
    assert r.status_code == 200
    assert r.json()["data"]["agent_ready"] is True
    dispatch.assert_awaited()
    assert dispatch.await_args.kwargs["method"] == "connection.status"


def test_sessions_list_create_delete(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        method = kwargs["method"]
        rid = kwargs.get("request_id") or "r"
        if method == "session.list":
            payload = {"sessions": [{"session_id": "s1"}], "total": 1, "limit": 20, "offset": 0}
        elif method == "session.create":
            payload = {"session_id": (kwargs.get("params") or {}).get("session_id") or "s_new"}
        else:
            payload = {"deleted": True}
        peer = _FakePeer([{"type": "res", "id": rid, "ok": True, "payload": payload}])
        return peer, rid, "s1"

    dispatch.side_effect = _disp
    client = TestClient(app)

    r = client.get("/api/v1/sessions", headers={"X-Request-Id": "session-list"})
    assert r.status_code == 200
    assert r.json()["data"]["total"] == 1
    assert_contract_baseline(
        "http_session_list", {"status": r.status_code, "body": r.json()}
    )

    r = client.post("/api/v1/sessions", json={"session_id": "s_x"})
    assert r.status_code == 201
    assert r.json()["data"]["session_id"] == "s_x"

    r = client.delete("/api/v1/sessions/s_x")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_sessions_list_merges_identity_headers_for_route_affinity(app_with_mock):
    """GET /sessions must carry the caller identity so bind_http_session can pick
    the per-user shared route session instead of the cross-user default key."""
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        peer = _FakePeer([
            {"type": "res", "id": "r", "ok": True, "payload": {"sessions": []}},
        ])
        return peer, kwargs.get("request_id") or "r", "shared_user_user1"

    dispatch.side_effect = _disp
    response = TestClient(app).get(
        "/api/v1/sessions",
        headers={"X-User-Id": "user1", "X-Request-Id": "r"},
    )
    assert response.status_code == 200
    params = dispatch.await_args.kwargs["params"]
    assert params["user_id"] == "user1"


@pytest.mark.parametrize("path", [
    "/api/v1/chat/completions", "/api/v1/chat/send", "/api/v1/chat/resume",
    "/api/v1/chat/sess_1/actions/user_answer", "/api/v1/chat/sess_1/actions/answer",
])
@pytest.mark.parametrize("stream,accept", [(True, "application/json"), (False, "application/json"), (False, "text/event-stream")])
@pytest.mark.parametrize("field", ["user_id", "group_id", "bot_id", "gateway_id"])
def test_chat_rejects_conflicting_identity_before_dispatch(app_with_mock, path, stream, accept, field):
    app, dispatch = app_with_mock
    response = TestClient(app).post(
        path,
        json={"session_id": "sess_1", "query": "probe", "user_id": "A", field: "B", "enable_streaming": stream},
        headers={"X-" + field.replace("_", "-"): "A", "X-Request-Id": "conflict", "Accept": accept},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "IDENTITY_CONFLICT"
    assert response.headers["x-request-id"] == "conflict"
    dispatch.assert_not_called()


@pytest.mark.parametrize("path", [
    "/api/v1/chat/completions", "/api/v1/chat/resume",
    "/api/v1/chat/sess_1/actions/user_answer",
])
@pytest.mark.parametrize("body_identity", [
    {}, {"bot_id": "A"}, {"bot_id": " A "}, {"bot_id": None},
    {"bot_id": ""}, {"bot_id": "  "},
    {"user_id": "A", "user": "B"},  # user is not a routing identity field.
])
def test_chat_accepts_matching_or_header_only_identity(app_with_mock, body_identity, path):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs["request_id"]
        return _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}},
        ]), rid, "sess_1"

    dispatch.side_effect = _disp
    response = TestClient(app).post(
        path,
        json={"session_id": "sess_1", "query": "probe", "enable_streaming": False, **body_identity},
        headers={"X-Bot-Id": "A", "X-User-Id": "A"},
    )
    assert response.status_code == 200
    dispatch.assert_awaited_once()


def test_chat_completions_sse(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}},
            {"type": "event", "event": "chat.delta", "payload": {"content": "hi"}},
            {"type": "event", "event": "chat.final", "payload": {"content": "hi"}},
        ])
        return peer, rid, "sess_1"

    dispatch.side_effect = _disp
    client = TestClient(app)
    with client.stream(
        "POST",
        "/api/v1/chat/completions",
        json={"session_id": "sess_1", "query": "hello"},
        headers={"Accept": "text/event-stream", "X-Request-Id": "r"},
    ) as resp:
        assert resp.status_code == 200
        text = "".join(resp.iter_text())
    assert "event: chat.delta" in text
    assert "event: chat.final" in text
    assert_contract_baseline("http_chat_sse", text)
    dispatch.assert_called()
    assert dispatch.await_args.kwargs["method"] == "chat.send"


def test_chat_completions_sse_stays_open_after_dispatch_returns(app_with_mock):
    """Enterprise HTTP chat.send: dispatch returns when the Agent stream is only
    started. The SSE outbound must stay registered so later chat.delta/final
    still reach the browser (old done-callback closed it → accepted then EOF).
    """
    web_http_routes = sys.modules["jw_web_http_api_routes_under_test"]

    class _Channel:
        async def unregister_request_outbound(self, outbound):
            close = getattr(outbound, "close", None)
            if not callable(close):
                return
            result = close()
            if inspect.isawaitable(result):
                await result

    _, dispatch = app_with_mock
    app = FastAPI()
    web_http_routes.register_web_http_api_routes(app, _Channel())

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = outbound_mod.HttpSseOutbound(session_id="sess_1")
        peer.accept_frame({
            "type": "res",
            "id": rid,
            "ok": True,
            "payload": {"accepted": True},
        })

        async def _emit_after_dispatch_returns() -> None:
            await asyncio.sleep(0.05)
            if peer.closed:
                return
            peer.accept_frame({
                "type": "event",
                "event": "chat.delta",
                "payload": {"content": "hi"},
            })
            peer.accept_frame({
                "type": "event",
                "event": "chat.final",
                "payload": {"content": "hi"},
            })

        asyncio.create_task(_emit_after_dispatch_returns())
        return peer, rid, "sess_1"

    dispatch.side_effect = _disp
    client = TestClient(app)
    with client.stream(
        "POST",
        "/api/v1/chat/completions",
        json={"session_id": "sess_1", "query": "hello"},
        headers={"Accept": "text/event-stream", "X-Request-Id": "r"},
    ) as resp:
        assert resp.status_code == 200
        text = "".join(resp.iter_text())
    assert "event: web.response" in text
    assert "event: chat.delta" in text
    assert "event: chat.final" in text


def test_chat_send_compat_path(app_with_mock):
    """Compat path /chat/send still works; OpenAPI only exposes /chat/completions."""
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}},
            {"type": "event", "event": "chat.final", "payload": {}},
        ])
        return peer, rid, "sess_1"

    dispatch.side_effect = _disp
    client = TestClient(app)
    with client.stream(
        "POST",
        "/api/v1/chat/send",
        json={"session_id": "sess_1", "query": "hello"},
        headers={"Accept": "text/event-stream", "X-Request-Id": "r"},
    ) as resp:
        assert resp.status_code == 200
        text = "".join(resp.iter_text())
    assert "event: chat.final" in text
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/v1/chat/send" not in paths
    assert "/api/v1/chat/completions" in paths
    assert dispatch.await_args.kwargs["method"] == "chat.send"


def test_chat_completions_accepts_structured_a2ui_query(app_with_mock):
    """A2UI form.submit 走结构化 query/content，不能在 HTTP 入口被 422 掉。"""
    app, dispatch = app_with_mock
    captured: dict = {}

    async def _disp(*args, **kwargs):
        captured["params"] = kwargs.get("params")
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}},
            {"type": "event", "event": "chat.final", "payload": {}},
        ])
        return peer, rid, "sess_1"

    dispatch.side_effect = _disp
    a2ui_event = {
        "type": "a2ui.client_event",
        "protocolVersion": "0.8",
        "event": {
            "userAction": {
                "name": "form.submit",
                "surfaceId": "s1",
                "sourceComponentId": "btn",
                "context": {"name": "张三"},
            }
        },
    }
    client = TestClient(app)
    with client.stream(
        "POST",
        "/api/v1/chat/completions",
        json={
            "session_id": "sess_1",
            "query": a2ui_event,
            "content": a2ui_event,
            "enable_streaming": True,
        },
        headers={"Accept": "text/event-stream", "X-Request-Id": "r-a2ui"},
    ) as resp:
        assert resp.status_code == 200, resp.read()
        "".join(resp.iter_text())
    assert dispatch.await_args.kwargs["method"] == "chat.send"
    assert captured["params"]["query"]["type"] == "a2ui.client_event"
    assert captured["params"]["content"]["type"] == "a2ui.client_event"


def test_resolve_web_http_timeouts_defaults_and_env(monkeypatch: pytest.MonkeyPatch):
    for key in (
        "GATEWAY_WEB_HTTP_SSE_TIMEOUT",
        "GATEWAY_WEB_HTTP_SSE_IDLE_TIMEOUT",
        "GATEWAY_WEB_HTTP_SSE_KEEPALIVE",
        "GATEWAY_WEB_HTTP_UNARY_TIMEOUT",
        "GATEWAY_WEB_HTTP_HISTORY_TIMEOUT",
    ):
        monkeypatch.delenv(key, raising=False)
    mod = _load_module("jw_web_http_timeouts_default", TIMEOUTS_PATH)
    assert mod.resolve_web_http_sse_timeout() == 0.0
    assert mod.resolve_web_http_sse_idle_timeout() == 0.0
    assert mod.resolve_web_http_sse_keepalive() == 30.0
    assert mod.resolve_web_http_unary_timeout() == 120.0
    assert mod.resolve_web_http_history_timeout() == 60.0

    monkeypatch.setenv("GATEWAY_WEB_HTTP_SSE_TIMEOUT", "0")
    mod_zero = _load_module("jw_web_http_timeouts_zero", TIMEOUTS_PATH)
    assert mod_zero.resolve_web_http_sse_timeout() == 0.0

    monkeypatch.setenv("GATEWAY_WEB_HTTP_SSE_TIMEOUT", "90")
    monkeypatch.setenv("GATEWAY_WEB_HTTP_SSE_IDLE_TIMEOUT", "45")
    monkeypatch.setenv("GATEWAY_WEB_HTTP_UNARY_TIMEOUT", "15")
    mod2 = _load_module("jw_web_http_timeouts_env", TIMEOUTS_PATH)
    assert mod2.resolve_web_http_sse_timeout() == 90.0
    assert mod2.resolve_web_http_sse_idle_timeout() == 45.0
    assert mod2.resolve_web_http_unary_timeout() == 15.0


@pytest.mark.parametrize("success", [True, False])
def test_chat_interrupt(app_with_mock, success):
    app, dispatch = app_with_mock
    todos = [
        {"id": "done", "content": "done", "status": "completed"},
        {"id": "running", "content": "running", "status": "cancelled"},
    ]

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = outbound_mod.HttpJsonOutbound(session_id="sess_1")
        peer.accept_frame({"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}})

        async def finish_interrupt():
            await asyncio.sleep(0.01)
            peer.accept_frame({
                "type": "event", "event": "chat.interrupt_result",
                "payload": {
                    "request_id": "internal_interrupt_id", "session_id": "sess_1",
                    "intent": "cancel", "success": success, "todos": todos,
                },
            })

        asyncio.create_task(finish_interrupt())
        return peer, rid, "sess_1"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.post("/api/v1/chat/sess_1/actions/interrupt", json={})
    assert r.status_code == 200
    assert dispatch.await_args.kwargs["method"] == "chat.interrupt"
    assert r.json()["data"]["event_type"] == "chat.interrupt_result"
    assert r.json()["data"]["accepted"] is True
    assert r.json()["data"]["success"] is success
    assert r.json()["data"]["todos"] == todos


@pytest.mark.parametrize("mismatched_session", [False, True])
@pytest.mark.parametrize("final_result", [False, True])
def test_interrupt_result_session_validation(caplog, mismatched_session, final_result):
    async def run():
        peer = outbound_mod.HttpJsonOutbound(session_id="s1")
        peer.accept_frame({"type": "res", "id": "r1", "ok": True, "payload": {"accepted": True}})
        if mismatched_session:
            peer.accept_frame({
                "type": "event", "event": "chat.interrupt_result",
                "payload": {
                    "request_id": "wrong-event", "session_id": "another-session",
                    "success": True, "todos": [{"id": "private-todo", "status": "cancelled"}],
                },
            })
        if final_result:
            peer.accept_frame({
                "type": "event", "event": "chat.interrupt_result",
                "payload": {
                    "request_id": "correct-event", "session_id": "s1", "success": True,
                    "todos": [],
                },
            })
        timeout = 1.0 if final_result else 0.01
        result = await peer.wait_response("r1", timeout=timeout, result_event="chat.interrupt_result")
        if final_result:
            assert result["ok"] is True
            assert result["payload"]["request_id"] == "correct-event"
            assert result["payload"]["todos"] == []
        else:
            assert result["ok"] is False
            assert result["code"] == "TIMEOUT"

    # outbound 在本文件里是以 jw_outbound_under_test 加载的，不在 agent_gateway.* 树下；
    # CI/xdist 下若根 logger 级别偏高，caplog 可能收不到 WARNING，这里显式打开。
    with caplog.at_level(logging.WARNING, logger=outbound_mod.logger.name):
        asyncio.run(run())
    warnings = [record for record in caplog.records if "mismatched session" in record.getMessage()]
    assert len(warnings) == int(mismatched_session)
    if mismatched_session:
        assert warnings[0].levelname == "WARNING"
        message = warnings[0].getMessage()
        for field in (
            "request_id=r1", "event=chat.interrupt_result", "event_id=wrong-event",
            "expected_session_id=s1", "actual_session_id=another-session",
        ):
            assert field in message
        assert "private-todo" not in message


def test_interrupt_rejection_does_not_wait_for_result():
    async def run():
        peer = outbound_mod.HttpJsonOutbound(session_id="s1")
        rejected = {"type": "res", "id": "r1", "ok": False, "error": "rejected"}
        peer.accept_frame(rejected)
        assert await peer.wait_response("r1", timeout=0.01, result_event="chat.interrupt_result") == rejected

    asyncio.run(run())


@pytest.mark.parametrize("payload", [None, [], ["unexpected"], "unexpected", 1])
def test_interrupt_non_object_response_payload(payload):
    async def run():
        peer = outbound_mod.HttpJsonOutbound(session_id="s1")
        response = {"type": "res", "id": "r1", "ok": True, "payload": payload}
        peer.accept_frame(response)
        assert await peer.wait_response("r1", result_event="chat.interrupt_result") == response

    asyncio.run(run())


@pytest.mark.parametrize("payload", ["unexpected", ["unexpected"]])
def test_interrupt_logging_handles_non_object_payload(app_with_mock, payload):
    app, dispatch = app_with_mock
    dispatch.return_value = (
        _FakePeer([{"type": "res", "id": "r1", "ok": True, "payload": payload}]), "r1", "s1",
    )
    response = TestClient(app).post("/api/v1/chat/s1/actions/interrupt", json={})
    assert response.status_code == 200
    assert response.json()["data"] == payload


def test_interrupt_repeated_ack_does_not_extend_deadline():
    async def run():
        peer = outbound_mod.HttpJsonOutbound(session_id="s1")

        async def repeat_ack():
            while True:
                peer.accept_frame({"type": "res", "id": "r1", "ok": True, "payload": {"accepted": True}})
                await asyncio.sleep(0.005)

        producer = asyncio.create_task(repeat_ack())
        try:
            result = await asyncio.wait_for(
                peer.wait_response("r1", timeout=0.03, result_event="chat.interrupt_result"),
                timeout=0.5,
            )
            assert result["ok"] is False
            assert result["code"] == "TIMEOUT"
        finally:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize("targeted", [False, True])
@pytest.mark.parametrize("success", [False, True])
def test_interrupt_channel_routes_only_to_origin_and_backfills_session(targeted, success):
    from e2a.message import EventType, Message

    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.outbound import HttpJsonOutbound, HttpSseOutbound
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.routing.keys import WebDeliveryTarget
    from agent_gateway.routing.session_sharing import RoutingTarget

    async def run():
        channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
        first = HttpJsonOutbound(session_id="s1")
        second = HttpJsonOutbound(session_id="s1")
        stream = HttpSseOutbound(session_id="s1")
        for peer in (first, second, stream):
            channel.register_request_outbound(peer)
        tasks = []
        try:
            for peer, rid in ((first, "r1"), (second, "r2")):
                await peer.reply(rid, ok=True, payload={"accepted": True, "session_id": "s1"})
                tasks.append(asyncio.create_task(peer.wait_response(
                    rid, timeout=1, result_event="chat.interrupt_result",
                )))

            def message(origin, intent="cancel", todos=None):
                return Message(
                    id="internal_interrupt_id", type="event", channel_id="web", session_id="s1",
                    params={}, timestamp=0, ok=True, event_type=EventType.CHAT_INTERRUPT_RESULT,
                    payload={"intent": intent, "success": success, "todos": todos},
                    metadata={"ws_id": origin} if origin else {},
                )

            # Generic stream cancellation, a stale origin, and unrelated pause
            # still reach session streams, but cannot settle either HTTP waiter.
            for origin, intent in ((None, "cancel"), ("closed-origin", "cancel"), (None, "pause")):
                await channel.send(message(origin, intent))
            await asyncio.sleep(0.01)
            assert all(not task.done() for task in tasks)
            assert not stream._frames.empty()

            for index, peer in enumerate((first, second)):
                todos = [{"id": str(index), "status": "cancelled"}]
                target = (
                    RoutingTarget(intent="godview", delivery=WebDeliveryTarget(ws_id=peer.outbound_id))
                    if targeted else None
                )
                await channel.send(message(peer.outbound_id, todos=todos), routing_target=target)
                result = await tasks[index]
                assert result["id"] == f"r{index + 1}"
                assert result["payload"]["session_id"] == "s1"
                assert result["payload"]["accepted"] is True
                assert result["payload"]["success"] is success
                assert result["payload"]["todos"] == todos
                if index == 0:
                    assert not tasks[1].done()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for peer in (first, second, stream):
                await channel.unregister_request_outbound(peer)
        assert not channel.delivery.request_outbounds

    asyncio.run(run())


web_http_routes = _load_module(
    "jw_web_http_routes_under_test",
    ROUTES_PATH,
)


def test_mapped_route_table_unique_http_surfaces():
    web_http_routes.validate_mapped_routes()
    keys = {
        (r.http_method, r.path) for r in web_http_routes.MAPPED_ROUTES
    }
    assert len(keys) == len(web_http_routes.MAPPED_ROUTES)
    rpc_methods = {r.rpc_method for r in web_http_routes.MAPPED_ROUTES}
    assert "config.get" in rpc_methods
    assert "models.list" in rpc_methods
    assert "locale.get_conf" in rpc_methods
    assert "locale.set_conf" in rpc_methods
    assert "cron.job.list" in rpc_methods
    assert "cron.job.run_now" in rpc_methods
    assert "permissions.tools.get" in rpc_methods
    assert "skills.source.providers" in rpc_methods
    assert "harness.export" in rpc_methods


def test_web_http_catalog_lists_settings_and_workspace(app_with_mock):
    app, _dispatch = app_with_mock
    client = TestClient(app)
    r = client.get("/api/v1/catalog")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    methods = {row["rpc_method"] for row in body["data"]["routes"]}
    assert "config.get" in methods
    assert "models.list" in methods
    assert "locale.set_conf" in methods
    assert "cron.job.preview" in methods
    assert "permissions.owner_scopes.get" in methods
    assert "skills.list" in methods
    assert "harness.packages" in methods
    assert "chat.send" in methods
    paths = {row["path"] for row in body["data"]["routes"]}
    assert "/api/v1/chat/{session_id}/actions/steer" not in paths
    assert "/api/v1/chat/{session_id}/actions/steer/status" not in paths
    assert "/api/v1/workspace/download" not in paths


def test_workspace_tree_http_forwards_deletable_paging_query(app_with_mock):
    """HTTP query whitelist must keep deletable_only/offset/limit and coerce types."""
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"relative_path": "agent/sessions", "entries": []}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    response = client.get(
        "/api/v1/workspace/tree",
        params={
            "relative_path": "agent/sessions",
            "deletable_only": "true",
            "offset": "5",
            "limit": "10",
        },
    )
    assert response.status_code == 200
    assert dispatch.await_args.kwargs["method"] == "workspace.tree"
    params = dispatch.await_args.kwargs["params"]
    assert params["relative_path"] == "agent/sessions"
    assert params["deletable_only"] is True
    assert params["offset"] == 5
    assert params["limit"] == 10


def test_permissions_tools_get(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"tools": {"bash": "ask"}}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get("/api/v1/permissions/tools")
    assert r.status_code == 200
    assert r.json()["data"]["tools"]["bash"] == "ask"
    assert r.headers["x-web-rpc-method"] == "permissions.tools.get"
    assert dispatch.await_args.kwargs["method"] == "permissions.tools.get"
    assert dispatch.await_args.kwargs["bind_session_param"] is False
    assert "session_id" not in (dispatch.await_args.kwargs.get("params") or {})


def test_permissions_tools_patch_path_param(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"tools": {"bash": "deny"}}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.patch("/api/v1/permissions/tools/bash", json={"level": "deny"})
    assert r.status_code == 200
    kwargs = dispatch.await_args.kwargs
    assert kwargs["method"] == "permissions.tools.update"
    assert kwargs["params"]["tool"] == "bash"
    assert kwargs["params"]["level"] == "deny"


def test_harness_packages_get(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {
                "type": "res",
                "id": rid,
                "ok": True,
                "payload": {"packages": [], "active_package_ids": []},
            },
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get("/api/v1/harness/packages", headers={"X-Session-Id": "web_1"})
    assert r.status_code == 200
    assert dispatch.await_args.kwargs["method"] == "harness.packages"
    assert r.json()["metadata"]["rpc_method"] == "harness.packages"


def test_skills_evolution_get_forwards_name_query(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"exists": False, "entries": []}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get(
        "/api/v1/skills/evolution?name=demo-skill&session_id=web_1",
        headers={"X-Session-Id": "web_1"},
    )
    assert r.status_code == 200
    params = dispatch.await_args.kwargs["params"]
    assert dispatch.await_args.kwargs["method"] == "skills.evolution.get"
    assert params["name"] == "demo-skill"
    assert params["session_id"] == "web_1"


def test_skills_skillnet_install_status_forwards_install_id(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"success": True, "status": "pending"}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get(
        "/api/v1/skills/skillnet/install-status?install_id=job-abc&session_id=web_1",
        headers={"X-Session-Id": "web_1"},
    )
    assert r.status_code == 200
    params = dispatch.await_args.kwargs["params"]
    assert dispatch.await_args.kwargs["method"] == "skills.skillnet.install_status"
    assert params["install_id"] == "job-abc"
    assert params["session_id"] == "web_1"


def test_config_get(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"app_version": "1.0"}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get("/api/v1/config")
    assert r.status_code == 200
    assert r.json()["data"]["app_version"] == "1.0"
    assert r.headers["x-web-rpc-method"] == "config.get"
    assert dispatch.await_args.kwargs["method"] == "config.get"
    assert dispatch.await_args.kwargs["bind_session_param"] is False


def test_models_list(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {
                "type": "res",
                "id": rid,
                "ok": True,
                "payload": {"models": [{"model_name": "m1"}], "active_model": "m1"},
            },
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get("/api/v1/models")
    assert r.status_code == 200
    assert r.json()["data"]["active_model"] == "m1"
    assert dispatch.await_args.kwargs["method"] == "models.list"


def test_locale_put(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"preferred_language": "en"}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.put("/api/v1/locale", json={"preferred_language": "en"})
    assert r.status_code == 200
    assert dispatch.await_args.kwargs["method"] == "locale.set_conf"
    assert dispatch.await_args.kwargs["params"]["preferred_language"] == "en"


def test_cron_job_list_and_toggle(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"jobs": []}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.get(
        "/api/v1/cron/jobs",
        params={"project_id": "default"},
        headers={"X-Group-Id": "g1", "X-User-Id": "u1"},
    )
    assert r.status_code == 200
    assert dispatch.await_args.kwargs["method"] == "cron.job.list"
    params = dispatch.await_args.kwargs["params"]
    assert params["project_id"] == "default"
    assert params["group_id"] == "g1"
    assert params["user_id"] == "u1"

    async def _disp_toggle(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"job": {"id": "job-1"}}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp_toggle
    r2 = client.post(
        "/api/v1/cron/jobs/job-1/actions/toggle",
        json={"enabled": True},
        headers={"X-Group-Id": "g1"},
    )
    assert r2.status_code == 200
    tparams = dispatch.await_args.kwargs["params"]
    assert dispatch.await_args.kwargs["method"] == "cron.job.toggle"
    assert tparams["id"] == "job-1"
    assert tparams["enabled"] is True
    assert tparams["group_id"] == "g1"


def test_cron_job_update_patch_body(app_with_mock):
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([
            {"type": "res", "id": rid, "ok": True, "payload": {"job": {"id": "job-1"}}},
        ])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    client = TestClient(app)
    r = client.patch(
        "/api/v1/cron/jobs/job-1",
        json={"patch": {"name": "n2"}},
    )
    assert r.status_code == 200
    assert dispatch.await_args.kwargs["method"] == "cron.job.update"
    assert dispatch.await_args.kwargs["params"]["id"] == "job-1"
    assert dispatch.await_args.kwargs["params"]["patch"]["name"] == "n2"


def test_openapi_includes_settings_and_workspace(app_with_mock):
    app, _dispatch = app_with_mock
    spec = TestClient(app).get("/openapi.json").json()
    paths = spec["paths"]
    assert "/api/v1/config" in paths
    assert "/api/v1/models" in paths
    assert "/api/v1/locale" in paths
    assert "/api/v1/cron/jobs" in paths
    assert "/api/v1/cron/jobs/{id}/actions/run-now" in paths
    assert "/api/v1/permissions/tools" in paths
    assert "/api/v1/skills/sources" in paths
    assert "/api/v1/harness/packages" in paths
    assert "/api/v1/catalog" in paths


def _fill_mapped_path(path: str) -> str:
    return (
        path.replace("{tool}", "bash")
        .replace("{id}", "rule-1")
        .replace("{name}", "demo-skill")
        .replace("{package_id}", "native")
    )


@pytest.mark.parametrize("enterprise", [False, True])
def test_mapped_routes_dispatch_rpc_method(app_with_mock, enterprise, monkeypatch):
    """Every table-driven HTTP surface reaches dispatch with the declared rpc_method."""
    app, dispatch = app_with_mock

    async def _disp(*args, **kwargs):
        rid = kwargs.get("request_id") or "r"
        peer = _FakePeer([{"type": "res", "id": rid, "ok": True, "payload": {"ok": True}}])
        return peer, rid, "s"

    dispatch.side_effect = _disp
    # Register and inspect the same edition-specific surface, including expert routes.
    http_module = sys.modules["jw_web_http_api_routes_under_test"]
    monkeypatch.setattr(http_module, "is_enterprise", lambda: enterprise)
    app = FastAPI()
    http_module.register_web_http_api_routes(app, object(), enterprise=enterprise)
    client = TestClient(app)
    failures: list[str] = []
    for route in web_http_routes.mapped_routes_for_edition(enterprise=enterprise):
        url = "/api/v1" + _fill_mapped_path(route.path)
        req_kwargs: dict[str, Any] = {}
        if route.accept_body:
            req_kwargs["json"] = {}
        resp = client.request(route.http_method, url, **req_kwargs)
        expect = 201 if route.created else 200
        got_method = (
            dispatch.await_args.kwargs.get("method") if dispatch.await_args else None
        )
        if resp.status_code != expect or got_method != route.rpc_method:
            failures.append(
                f"{route.http_method} {url} -> {resp.status_code} "
                f"method={got_method!r} want {expect}/{route.rpc_method} body={resp.text[:200]}"
            )
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("alias", ["user_answer", "answer"])
@pytest.mark.parametrize("receipt", [
    {"accepted": False, "resolved": False, "installed": False, "reason": "skill_already_exists"},
    {"accepted": True, "resolved": True, "installed": True},
    {"accepted": True, "resolved": True, "deferred": True},
])
def test_user_answer_waits_for_matching_final_result(app_with_mock, alias, receipt):
    app, dispatch = app_with_mock
    peers = []

    async def _dispatch(*args, **kwargs):
        peer = outbound_mod.HttpJsonOutbound()
        peers.append(peer)
        rid = kwargs["request_id"]
        for frame in [
            {"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}},
            {"type": "res", "id": "other-rpc", "ok": True, "payload": {"resolved": True}},
            {"type": "event", "event": "chat.error", "payload": {"request_id": "other-rpc", "error": "unrelated"}},
            {"type": "res", "id": rid, "ok": True, "payload": receipt},
        ]:
            peer.accept_frame(frame)
        return peer, rid, "session-result"

    dispatch.side_effect = _dispatch
    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/chat/session-result/actions/{alias}?wait_for_result=true",
            json={"request_id": "symphony_experience_recipe_1", "answers": []},
        )
    assert response.status_code == 200
    assert response.json()["data"] == receipt
    assert "wait_for_result" not in dispatch.await_args.kwargs["params"]
    app.state.test_channel.unregister_request_outbound.assert_awaited_once_with(peers[0])


@pytest.mark.parametrize("query", ["", "?wait_for_result=false"])
def test_user_answer_default_returns_acceptance_ack(app_with_mock, query):
    app, dispatch = app_with_mock

    async def _dispatch(*args, **kwargs):
        peer = outbound_mod.HttpJsonOutbound()
        rid = kwargs["request_id"]
        peer.accept_frame({"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}})
        return peer, rid, "session-result"

    dispatch.side_effect = _dispatch
    with TestClient(app) as client:
        response = client.post(f"/api/v1/chat/session-result/actions/user_answer{query}", json={})
    assert response.status_code == 200
    assert response.json()["data"] == {"accepted": True}
    app.state.test_channel.unregister_request_outbound.assert_awaited_once()


@pytest.mark.parametrize("error_kind", ["response", "event"])
def test_user_answer_final_wait_ends_on_matching_error(app_with_mock, error_kind):
    app, dispatch = app_with_mock

    async def _dispatch(*args, **kwargs):
        peer = outbound_mod.HttpJsonOutbound()
        rid = kwargs["request_id"]
        peer.accept_frame({"type": "res", "id": rid, "ok": True, "payload": {"accepted": True}})
        if error_kind == "response":
            peer.accept_frame({"type": "res", "id": rid, "ok": False, "code": "BAD_REQUEST", "error": "failed"})
        else:
            peer.accept_frame({"type": "event", "event": "chat.error", "payload": {"request_id": rid, "code": "BAD_REQUEST", "error": "failed"}})
        return peer, rid, "session-result"

    dispatch.side_effect = _dispatch
    with TestClient(app) as client:
        response = client.post("/api/v1/chat/session-result/actions/answer?wait_for_result=true", json={})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "BAD_REQUEST"
    app.state.test_channel.unregister_request_outbound.assert_awaited_once()


@pytest.mark.parametrize("configured, expected", [("15", 15.0), ("180", 120.0)])
def test_user_answer_result_wait_caps_existing_timeout(app_with_mock, monkeypatch, configured, expected):
    app, dispatch = app_with_mock
    monkeypatch.setenv("GATEWAY_WEB_HTTP_UNARY_TIMEOUT", configured)
    peer = SimpleNamespace(wait_response=AsyncMock(return_value={
        "type": "res", "id": "fixed-result", "ok": False, "code": "TIMEOUT", "error": "request timeout",
    }))
    dispatch.return_value = peer, "fixed-result", "session-result"
    with TestClient(app) as client:
        response = client.post("/api/v1/chat/session-result/actions/answer?wait_for_result=true", json={})
    assert response.status_code == 504
    peer.wait_response.assert_awaited_once_with("fixed-result", timeout=expected, await_user_answer_result=True)
    app.state.test_channel.unregister_request_outbound.assert_awaited_once_with(peer)


@pytest.mark.parametrize("query", ["", "?wait_for_result=false", "?wait_for_result=true"])
def test_user_answer_wait_option_does_not_change_other_actions(app_with_mock, monkeypatch, query):
    app, dispatch = app_with_mock
    monkeypatch.setenv("GATEWAY_WEB_HTTP_UNARY_TIMEOUT", "180")
    peer = SimpleNamespace(wait_response=AsyncMock(return_value={
        "type": "res", "id": "fixed-result", "ok": True, "payload": {"accepted": True},
    }))
    dispatch.return_value = peer, "fixed-result", "session-result"
    with TestClient(app) as client:
        response = client.post(f"/api/v1/chat/session-result/actions/interrupt{query}", json={})
    assert response.status_code == 200
    peer.wait_response.assert_awaited_once_with(
        "fixed-result", timeout=180.0, result_event="chat.interrupt_result",
    )


def test_user_answer_final_wait_has_one_deadline_and_handles_close():
    async def _run():
        peer = outbound_mod.HttpJsonOutbound()
        async def acknowledgements():
            while not peer.closed:
                peer.accept_frame({"type": "res", "id": "r1", "ok": True, "payload": {"accepted": True}})
                await asyncio.sleep(0.005)
        sender = asyncio.create_task(acknowledgements())
        try:
            result = await asyncio.wait_for(peer.wait_response("r1", timeout=0.05, await_user_answer_result=True), timeout=0.5)
            assert result["code"] == "TIMEOUT"
        finally:
            await peer.close()
            await sender
        closed = outbound_mod.HttpJsonOutbound()
        await closed.close()
        result = await closed.wait_response("r1", timeout=1, await_user_answer_result=True)
        assert result["error"] == "connection closed"
    asyncio.run(_run())


def test_user_answer_result_wait_unregisters_after_cancellation(app_with_mock):
    import httpx
    app, dispatch = app_with_mock
    peers = []

    async def _run():
        started = asyncio.Event()
        async def _dispatch(*args, **kwargs):
            peer = outbound_mod.HttpJsonOutbound()
            peers.append(peer)
            started.set()
            return peer, kwargs["request_id"], "session-result"
        dispatch.side_effect = _dispatch
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            request = asyncio.create_task(client.post("/api/v1/chat/session-result/actions/answer?wait_for_result=true", json={}))
            await started.wait()
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        app.state.test_channel.unregister_request_outbound.assert_awaited_once_with(peers[0])
    asyncio.run(_run())


@pytest.mark.usefixtures("native_web_transport")
def test_user_answer_result_route_uses_real_dispatch_and_releases_outbound():
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    # Other route tests cache the canonical module with a stub dispatcher.
    # Load the production routes afresh so this test uses the real dispatcher.
    web_http = _load_module("jw_web_http_real_dispatch_under_test", HTTP_PATH)

    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    seen = []
    receipt = {"accepted": False, "resolved": False, "installed": False, "reason": "skill_already_exists"}

    async def _handler(outbound, req_id, params, session_id, **kwargs):
        seen.append(outbound)
        assert outbound.outbound_id in channel.delivery.request_outbounds
        await channel.send_response(outbound, req_id, ok=True, payload={"accepted": True})
        await channel.send_response(outbound, req_id, ok=True, payload=receipt)

    channel.register_method("chat.user_answer", _handler)
    app = FastAPI()
    web_http.register_web_http_api_routes(app, channel)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/chat/session-result/actions/user_answer?wait_for_result=true",
            json={"request_id": "symphony_experience_recipe_1", "answers": []},
        )
    assert response.status_code == 200
    assert response.json()["data"] == receipt
    assert len(seen) == 1
    assert seen[0].closed
    assert seen[0].outbound_id not in channel.delivery.request_outbounds
