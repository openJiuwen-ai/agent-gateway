# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AG-UI HTTP requests through WebChannel's enterprise user and Agent admission."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
from fastapi import FastAPI

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.protocol.ag_ui import http as agui_http
from agent_gateway.channel_manager.protocol.ag_ui.http import RUN_PATH, attach_ag_ui_routes
from agent_gateway.channel_manager.protocol.ag_ui.store import SqliteThreadStore, ThreadKey
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.enterprise.user_plane_auth.grants import GrantRow, GrantsUnavailable
from agent_gateway.enterprise.user_plane_auth.identity_center import (
    IdentityCenterDenied,
    IdentityCenterUnavailable,
    IdentityCenterUser,
)
from agent_gateway.extensions_v2.business_models import BoundSession
from tests.unit_tests.gateway.test_ag_ui import Host, body, business_bus, client, decode, user
from tests.unit_tests.gateway.test_ag_ui_identity import sources

pytestmark = pytest.mark.asyncio


@pytest.fixture
def gateways(tmp_path, sources):
    host = Host()
    stores = [SqliteThreadStore(tmp_path / "shared.sqlite3") for _ in range(2)]
    apps = []
    for store in stores:
        app = FastAPI()
        channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
        attach_ag_ui_routes(app, channel, backend=host, store=store)
        apps.append(app)
    return SimpleNamespace(first=apps[0], second=apps[1], stores=stores, host=host)


async def _post(app, payload, *, token="original-token", group="org", bot="bot"):
    async with client(app, token) as http:
        return await http.post(RUN_PATH, json=payload, headers={"X-Group-Id": group, "X-Bot-Id": bot})


async def _pending_run(gateways):
    gateways.host.behavior = "tools"
    tools = [{"name": "set_value", "description": "Set value", "parameters": {"type": "object"}}]
    events = decode(await _post(gateways.first, body(tools=tools, state={})))
    assert events[-1]["outcome"]["pendingToolCallIds"] == ["call1", "call2"]
    assistant = next(e["parentMessageId"] for e in events if e["type"] == "TOOL_CALL_START")
    calls = [{"id": f"call{i}", "type": "function", "function": {
        "name": "set_value", "arguments": json.dumps({"value": i}),
    }} for i in (1, 2)]
    history = [user(), {"id": assistant, "role": "assistant", "toolCalls": calls}]
    results = [{"id": f"result{i}", "role": "tool", "toolCallId": f"call{i}", "content": "approved"}
               for i in (1, 2)]
    gateways.host.behavior = "text"
    return body(history + results, "r2", state={"value": 2})


async def test_binding_takeover_cannot_move_pending_tools_to_another_session(gateways, business_bus):
    payload = await _pending_run(gateways)
    principal, sid, _, _ = gateways.host.inputs[0]
    key = ThreadKey(principal.storage_principal(), "thread")
    before = await gateways.stores[0].load(key)
    normalized = []

    async def bind(event, ops, next_handler):
        if event.event_input.metadata["run_id"] == "r2":
            return BoundSession("foreign")
        return await next_handler(event)

    async def normalize(event, ops, next_handler):
        normalized.append(event.event_input)
        return await next_handler(event)

    business_bus.register_event_handler("gateway.session_bind_decide", bind, {})
    business_bus.register_event_handler("gateway.message_normalize", normalize, {})
    denied = await _post(gateways.second, payload)
    assert (denied.status_code, denied.json()["code"]) == (403, "FORBIDDEN")
    assert await gateways.stores[1].load(key) == before
    assert not normalized and not gateways.host.deletes and len(gateways.host.inputs) == 1
    resumed = await _post(gateways.first, {**payload, "runId": "r3"})
    assert decode(resumed)[-1]["type"] == "RUN_FINISHED"
    assert len(normalized) == 1
    assert gateways.host.inputs[-1][1] == sid


async def test_refreshed_session_resumes_tools_on_another_gateway_with_current_groups(gateways, sources):
    payload = await _pending_run(gateways)
    first, sid, _, _ = gateways.host.inputs[0]
    assert (first.user_id, first.group_id, first.bot_id) == ("user", "org", "bot")
    assert first.user_groups == {"org": "Team"}
    groups = {"org": "renamed", "org-c": "C"}
    sources.user_session.return_value = IdentityCenterUser("user", groups)
    reply = decode(await _post(gateways.second, payload, token="refreshed-token"))
    assert reply[-1]["outcome"]["type"] == "success"
    second, resumed_sid, _, params = gateways.host.inputs[1]
    assert second.user_groups == groups
    assert second.storage_principal() == first.storage_principal()
    assert resumed_sid == sid and len(gateways.host.creates) == 1
    assert [(a["request_id"], a["interrupt_id"]) for a in params["answers"]] == [
        ("call1", "interrupt1"), ("call2", "interrupt2"),
    ]
    assert params["run_context"]["state"] == {"value": 2}
    sources.active_grants.assert_awaited_with("user", groups)
    assert sources.user_session.await_args_list == [call("Bearer original-token"), call("Bearer refreshed-token")]
    assert sources.get.await_args_list == [call(resource_id="bot")] * 2
    snapshot, active = await gateways.stores[0].load(ThreadKey(first.storage_principal(), "thread"))
    assert active is None and snapshot["pending"] == []
    stored = json.dumps([first.storage_principal(), snapshot, params])
    assert "original-token" not in stored and "refreshed-token" not in stored


@pytest.mark.parametrize("missing", ["group", "bot"])
async def test_missing_scope_cannot_consume_pending_tools_or_run_id(gateways, sources, monkeypatch, missing):
    payload = await _pending_run(gateways)
    principal, sid, _, _ = gateways.host.inputs[0]
    key = ThreadKey(principal.storage_principal(), "thread")
    before = await gateways.stores[0].load(key)
    sources.get.reset_mock()
    with monkeypatch.context() as patch:
        patch.setattr(gateways.stores[1], "claim", AsyncMock())
        denied = await _post(gateways.second, payload, **{missing: ""})
        assert (denied.status_code, denied.json()["code"]) == (403, "AGENT_SCOPE_REQUIRED")
        gateways.stores[1].claim.assert_not_awaited()
        sources.get.assert_not_awaited()
    assert await gateways.stores[0].load(key) == before
    assert decode(await _post(gateways.second, payload))[-1]["outcome"]["type"] == "success"
    assert gateways.host.inputs[-1][1] == sid


@pytest.mark.parametrize(("dependency", "result", "status", "code"), [
    ("user_session", IdentityCenterDenied(401), 401, "UNAUTHORIZED"),
    ("user_session", IdentityCenterUnavailable(), 503, "SERVICE_UNAVAILABLE"),
    ("user_session", IdentityCenterUser("user", {"other": "B"}), 403, "GROUP_NOT_MEMBER"),
    ("active_grants", [], 403, "INSTANCE_NOT_ADMITTED"),
    ("active_grants", GrantsUnavailable(), 503, "SERVICE_UNAVAILABLE"),
    ("get", {"enabled": False}, 403, "FORBIDDEN"),
    ("get", {"enabled": True, "expires_at": "2000-01-01T00:00:00Z"}, 403, "FORBIDDEN"),
    ("get", {"enabled": True, "match_expr": "user_id == 'bob'"}, 403, "FORBIDDEN"),
    ("get", OSError("private details"), 503, "SERVICE_UNAVAILABLE"),
])
async def test_denied_tool_resume_preserves_pending_batch_and_run_id(
    gateways, sources, monkeypatch, dependency, result, status, code,
):
    payload = await _pending_run(gateways)
    first, second = gateways.stores
    key = ThreadKey(gateways.host.inputs[0][0].storage_principal(), "thread")
    pending = await first.load(key)
    with monkeypatch.context() as patch:
        patch.setattr(getattr(sources, dependency), "side_effect", [result])
        patch.setattr(second, "claim", AsyncMock(wraps=second.claim))
        patch.setattr(gateways.host, "history", AsyncMock(wraps=gateways.host.history))
        patch.setattr(agui_http, "invoke_business", AsyncMock(wraps=agui_http.invoke_business))
        denied = await _post(gateways.second, payload)
        assert (denied.status_code, denied.json()["code"]) == (status, code)
        assert "private details" not in denied.text
        second.claim.assert_not_awaited()
        gateways.host.history.assert_not_awaited()
        agui_http.invoke_business.assert_not_awaited()
    assert len(gateways.host.creates) == len(gateways.host.inputs) == 1
    assert await first.load(key) == pending
    reply = decode(await _post(gateways.second, payload))
    assert reply[-1]["outcome"]["type"] == "success"


@pytest.mark.parametrize(("uid", "group", "bot"), [
    ("other-user", "org", "bot"),
    ("user", "other-org", "bot"),
    ("user", "org", "other-bot"),
])
async def test_authorized_other_scope_cannot_resume_tools_even_with_full_history(
    gateways, sources, monkeypatch, uid, group, bot,
):
    payload = await _pending_run(gateways)
    key = ThreadKey(gateways.host.inputs[0][0].storage_principal(), "thread")
    pending = await gateways.stores[0].load(key)
    with monkeypatch.context() as patch:
        patch.setattr(sources.user_session, "return_value", IdentityCenterUser(uid, {group: "Team"}))
        patch.setattr(sources.active_grants, "return_value", [GrantRow("user", uid, "allow", True, None)])
        patch.setattr(sources.get, "return_value", {"enabled": True})
        patch.setattr(agui_http, "invoke_business", AsyncMock(wraps=agui_http.invoke_business))
        response = await _post(gateways.second, payload, group=group, bot=bot)
        assert (response.status_code, response.json()["code"]) == (409, "TOOL_RESULTS_MISMATCH")
        agui_http.invoke_business.assert_not_awaited()
    assert len(gateways.host.creates) == len(gateways.host.inputs) == 1
    assert await gateways.stores[1].load(key) == pending
    assert decode(await _post(gateways.second, payload))[-1]["outcome"]["type"] == "success"


async def test_same_thread_and_run_are_isolated_by_user_group_and_bot(gateways, sources):
    scopes = [
        ("alice", "org-a", "bot-1"),
        ("alice", "org-b", "bot-1"),
        ("alice", "org-a", "bot-2"),
        ("bob", "org-a", "bot-1"),
    ]
    principals = set()
    sources.get.return_value = {"enabled": True}
    sources.active_grants.return_value = [GrantRow("org", "org-a", "allow", True, None)]
    for uid, group, bot in scopes:
        sources.user_session.return_value = IdentityCenterUser(uid, {"org-a": "A", "org-b": "B"})
        reply = decode(await _post(gateways.first, body(), group=group, bot=bot))
        assert reply[-1]["outcome"]["type"] == "success"
        identity, sid, _, _ = gateways.host.inputs[-1]
        assert (identity.user_id, identity.group_id, identity.bot_id) == (uid, group, bot)
        principals.add(identity.storage_principal())
        snapshot, active = await gateways.stores[1].load(ThreadKey(identity.storage_principal(), "thread"))
        assert active is None and snapshot["session_id"] == sid
    assert len(principals) == len(gateways.host.creates) == len(scopes)
