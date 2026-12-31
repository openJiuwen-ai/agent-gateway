# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Enterprise HTTP boundaries and failures between admission and dispatch."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI

from agent_gateway.channel_manager.protocol.ag_ui import http as agui_http
from agent_gateway.channel_manager.protocol.ag_ui.http import RUN_PATH, attach_ag_ui_routes
from agent_gateway.channel_manager.protocol.ag_ui.identity import AgUIIdentity
from agent_gateway.channel_manager.protocol.ag_ui.store import SqliteThreadStore, ThreadKey
from agent_gateway.extensions.runtime_management_extension.agent_authorization import authorize_agent
from agent_gateway.extensions_v2.business_models import Admitted, AnonymousPrincipal, BoundSession, ResolvedPrincipal
from tests.unit_tests.gateway.test_ag_ui import Host, body, business_bus, client, decode
from tests.unit_tests.gateway.test_ag_ui_identity import sources

SCOPE = {"X-Group-Id": "org", "X-Bot-Id": "bot"}
KEY = ThreadKey(AgUIIdentity("user", "org", "bot", {}).storage_principal(), "thread")


@pytest.fixture
def entry(tmp_path):
    store = SqliteThreadStore(tmp_path / "ag-ui.db")
    channel = SimpleNamespace(authenticate_handshake=AsyncMock(return_value=None))
    app = FastAPI()
    host = Host()
    attach_ag_ui_routes(app, channel, store=store, backend=host)
    return SimpleNamespace(app=app, channel=channel, host=host, store=store)


async def test_enterprise_preflight_limits_headers_and_preserves_web_origin_policy(sources, entry, monkeypatch):
    monkeypatch.setenv("AGENT_GATEWAY_ENABLE_ORIGIN_CHECK", "1")
    monkeypatch.setenv("AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS", "erp.test")
    requested = "authorization,content-type,x-group-id,x-bot-id,x-user-id"
    headers = {"Origin": "https://erp.test", "Access-Control-Request-Method": "POST",
               "Access-Control-Request-Headers": requested}
    async with client(entry.app) as http:
        allowed = await http.options(RUN_PATH, headers=headers)
        assert allowed.status_code == 204
        assert allowed.headers["access-control-allow-origin"] == "https://erp.test"
        assert "X-Group-Id" in allowed.headers["access-control-allow-headers"]
        assert "access-control-allow-credentials" not in allowed.headers
        blocked = await http.options(RUN_PATH, headers={
            **headers, "Access-Control-Request-Headers": requested + ",x-gateway-id",
        })
        assert blocked.status_code == 403
        denied = await http.post(RUN_PATH, headers={**SCOPE, "Origin": "https://other.test"}, json=body())
        assert denied.json()["code"] == "ORIGIN_NOT_ALLOWED"
    sources.user_session.assert_not_awaited()
    entry.channel.authenticate_handshake.assert_not_awaited()


@pytest.mark.parametrize("size, status, code", [
    (80_000, 403, "AMBIGUOUS_USER_ID"), (2 * 1024 * 1024, 413, "BODY_TOO_LARGE"),
])
async def test_chunked_post_checks_top_level_declarations_before_claim(entry, sources, size, status, code):
    async def chunks():
        yield b'{"state":{"data":"'
        yield b"x" * size
        yield b'"},"bot_id":"other"}'

    async with client(entry.app) as http:
        response = await http.post(RUN_PATH, headers=SCOPE, content=chunks())
    assert (response.status_code, response.json()["code"]) == (status, code)
    sources.get.assert_not_awaited()
    assert not entry.host.creates


async def test_session_cookie_and_verified_business_context(entry, sources, monkeypatch):
    contexts = []
    calls = []
    invoke = agui_http.invoke_business

    async def observe(name, value, native):
        assert "platform-cookie" not in repr(value)
        if name == "gateway.message_normalize":
            run = value.message.metadata["run"]
            assert {"user_id", "group_id", "bot_id", "gateway_id"}.isdisjoint(run)
            assert run["state"] == {"user_id": "forged"}
            assert run["forwardedProps"] == {"bot_id": "other"}
        calls.append(name)
        contexts.append(value.context)
        return await invoke(name, value, native)

    monkeypatch.setattr(agui_http, "invoke_business", observe)
    async with client(entry.app) as http:
        del http.headers["authorization"]
        unauthorized = await http.post(RUN_PATH, headers={**SCOPE, "X-User-Id": "user"}, json=body())
        assert unauthorized.status_code == 401
        http.cookies.set("openjiuwen_user_access_token", "platform-cookie")
        rejected = await http.post(RUN_PATH, headers={**SCOPE, "Content-Type": "text/plain"},
                                   content=json.dumps(body()))
        assert rejected.status_code == 415
        sources.user_session.assert_not_awaited()
        reply = await http.post(RUN_PATH + "?bot_id=bot", json=body(
            user_id="user", group_id="org", bot_id="bot", gateway_id="untrusted",
            state={"user_id": "forged"}, forwardedProps={"bot_id": "other"},
        ))
        assert decode(reply)[-1]["type"] == "RUN_FINISHED"
    sources.user_session.assert_awaited_once_with("Bearer platform-cookie")
    assert calls[:4] == [
        "gateway.identity_resolve", "gateway.admission_decide",
        "gateway.session_bind_decide", "gateway.message_normalize",
    ]
    assert {ctx.phase for ctx in contexts} == {"http", "run", "message_normalize", "delivery_decide", "event_project"}
    for ctx in contexts:
        assert (ctx.principal_id, ctx.tenant_id, ctx.provenance) == ("user", "org", "authenticated")
        assert ctx.attributes == {"bot_id": "bot"}
    assert "platform-cookie" not in repr(await entry.store.load(KEY))


@pytest.mark.parametrize("boundary, replacement", [
    ("identity_resolve", AnonymousPrincipal()),
    ("identity_resolve", ResolvedPrincipal("other", "org")),
    ("identity_resolve", ResolvedPrincipal("user", "other")),
    ("identity_resolve", ResolvedPrincipal("user", "org", attributes={"bot_id": "other"})),
    ("admission_decide", Admitted({"bot_id": "other"})),
])
async def test_business_extension_cannot_replace_enterprise_scope(
    entry, sources, business_bus, monkeypatch, boundary, replacement,
):
    async def replace_scope(event, ops, next_handler):
        return replacement

    business_bus.register_event_handler("gateway." + boundary, replace_scope, {})
    claim = AsyncMock(wraps=entry.store.claim)
    monkeypatch.setattr(entry.store, "claim", claim)
    async with client(entry.app) as http:
        response = await http.post(RUN_PATH, headers=SCOPE, json=body())
    assert (response.status_code, response.json()["code"]) == (403, "FORBIDDEN")
    sources.get.assert_awaited_once_with(resource_id="bot")
    claim.assert_not_awaited()
    assert not entry.host.creates and not entry.host.inputs


async def test_enterprise_binding_rewrite_discards_only_new_candidate(entry, sources, business_bus):
    async def rewrite(event, ops, next_handler):
        await next_handler(event)
        return BoundSession("foreign")

    business_bus.register_event_handler("gateway.session_bind_decide", rewrite, {})
    async with client(entry.app) as http:
        response = await http.post(RUN_PATH, headers=SCOPE, json=body())
    assert (response.status_code, response.json()["code"]) == (403, "FORBIDDEN")
    principal, token = entry.host.creates[0]
    assert principal.storage_principal() == KEY.principal
    assert entry.host.deletes == [(principal, "internal-1")]
    snapshot, active = await entry.store.load(KEY)
    assert active is None and snapshot["session_id"] is None and snapshot["create_token"] == token
    assert not entry.host.inputs


@pytest.mark.parametrize("hook_user, success, status", [("user", False, 401), ("other", True, 403)])
async def test_handshake_cannot_override_platform_identity(entry, sources, hook_user, success, status):
    entry.channel.authenticate_handshake.return_value = SimpleNamespace(success=success, user_id=hook_user)
    async with client(entry.app) as http:
        response = await http.post(RUN_PATH, headers=SCOPE, json=body())
    assert response.status_code == status
    assert not entry.host.creates


@pytest.mark.parametrize("edition", ["personal", "enterprise"])
async def test_non_runtime_keeps_handshake_and_legacy_thread_key(entry, sources, monkeypatch, edition):
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "websocket")
    entry.channel.authenticate_handshake.return_value = SimpleNamespace(success=True, user_id="legacy")
    async with client(entry.app) as http:
        response = await http.post(RUN_PATH, headers=SCOPE, json=body())
        assert decode(response)[-1]["type"] == "RUN_FINISHED"
    sources.user_session.assert_not_awaited()
    assert entry.host.inputs[0][0] == "legacy"
    snapshot, active = await entry.store.load(ThreadKey("legacy", "thread"))
    assert active is None and snapshot["session_id"]


@pytest.mark.parametrize("failure, status, code", [
    ({"enabled": False}, 403, "FORBIDDEN"), (OSError("private detail"), 503, "SERVICE_UNAVAILABLE"),
])
@pytest.mark.parametrize("phase", ["create", "resume"])
async def test_authorization_change_after_precheck_does_not_cancel_or_consume(
    sources, entry, phase, failure, status, code,
):
    # Exercise the real E2A unary proxy and stream adapter. The second resource
    # lookup happens after claim, but before the host has received the request.
    sources.get.side_effect = [{"enabled": True}, failure]
    calls = []

    async def guarded(env):
        calls.append(env.method)
        await authorize_agent(env)
        pytest.fail("the authorization change should stop dispatch")

    async def stream(env):
        yield await guarded(env)

    channel = entry.channel
    channel.ag_ui_agent_client = SimpleNamespace(send_request=guarded)
    channel.ag_ui_message_handler = SimpleNamespace(stream_application_request=stream)
    app = FastAPI()
    attach_ag_ui_routes(app, channel, store=entry.store)
    payload = body()
    if phase == "resume":
        claim = await entry.store.claim(KEY, "old")
        claim.snapshot.update(session_id="sid", pending=[{"id": "tool", "interrupt_id": "interrupt"}])
        await entry.store.save(claim, claim.snapshot, release=True)
        payload = body([{"id": "result", "role": "tool", "toolCallId": "tool", "content": "ok"}], state={})

    async with client(app) as http:
        response = await http.post(RUN_PATH, headers=SCOPE, json=payload)
    if phase == "create":
        assert (response.status_code, response.json()["code"]) == (status, code)
        assert calls == ["session.create"]
    else:
        terminal = decode(response)[-1]
        assert (terminal["type"], terminal["code"]) == ("RUN_ERROR", code)
        assert calls == ["chat.send"]
    snapshot, active = await entry.store.load(KEY)
    assert active is None and not snapshot["blocked"] and not snapshot["messages"]
    assert snapshot["pending"] == ([{"id": "tool", "interrupt_id": "interrupt"}] if phase == "resume" else [])
    assert "private detail" not in response.text
