# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Verify the E2A envelopes emitted by AG-UI, including indirect metadata reads."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope
from e2a.provider_domains import PROVIDER_DOMAIN_SESSION_METADATA

from agent_gateway.channel_manager.protocol.ag_ui.backend import E2ABackend
from agent_gateway.common import external_providers, model_selection_store
from agent_gateway.extensions.auth.authorization import AuthorizationDecision
from agent_gateway.extensions.runtime_management_extension import agent_authorization
from agent_gateway.extensions.runtime_management_extension.invoke_ids import apply_invoke_ids_to_envelope
from agent_gateway.message_handler import MessageHandler
from agent_gateway.routing import session_metadata_remote
from agent_gateway.southbound.data.rest_map import assemble_rest_request
from agent_gateway.southbound.orchestration.delegated.router import identity_from_envelope

ROUTING = {"group_id": "group", "bot_id": "bot"}
GROUPS = {"group": "Operations", "other": "Sales"}
CONTEXT = {"user_id": "alice", "routing": ROUTING, "user_groups": GROUPS}


@pytest.mark.parametrize("channel_id", ["web", "gateway"])
async def test_non_ag_ui_admission_preserves_original_errors(monkeypatch, channel_id):
    from agent_gateway.southbound.control.runtime import FatalRouteError

    env = E2AEnvelope(channel=channel_id, user_id="alice", channel_context=CONTEXT, method="chat.send")
    deny = AuthorizationDecision.deny("disabled", ("Agent access denied", "FORBIDDEN"))
    failure = OSError("repository unavailable")
    evaluate = AsyncMock(side_effect=[deny, failure])
    monkeypatch.setattr(agent_authorization, "evaluate_agent_admission", evaluate)
    with pytest.raises(FatalRouteError) as denied:
        await agent_authorization.authorize_agent(env)
    assert denied.type is FatalRouteError and denied.value.code == "FORBIDDEN"
    with pytest.raises(OSError) as caught:
        await agent_authorization.authorize_agent(env)
    assert caught.value is failure


class RecordingClient:
    def __init__(self):
        self.envelopes = []

    async def send_request(self, env):
        self.envelopes.append(env)
        if env.method == "session.create":
            payload = {"session_id": "host-session"}
        elif env.method == "session.delete":
            payload = {"success": True}
        elif env.method == "history.get":
            payload = {"messages": [{"page": env.params["page_idx"]}], "total_pages": 2}
        elif env.method == "chat.interrupt":
            payload = {"success": True, "target_request_id": env.params["target_request_id"]}
        else:
            assert env.method == "session.get_metadata"
            payload = {"model": "local"}
        return AgentResponse(env.request_id, env.channel, payload=payload)

    async def send_request_stream(self, env):
        self.envelopes.append(env)
        yield AgentResponseChunk("interaction-id", env.channel, payload={"event_type": "keepalive"})


@pytest.fixture
def channel(monkeypatch):
    client = RecordingClient()
    monkeypatch.setattr(session_metadata_remote, "_agent_client", client)
    monkeypatch.setitem(
        external_providers._providers, PROVIDER_DOMAIN_SESSION_METADATA,
        session_metadata_remote.SessionMetadataRemoteProvider(),
    )
    monkeypatch.setattr(model_selection_store, "get_session_model_selection", lambda sid: None)
    # Exercise the real login-owner lookup without changing the shared singleton.
    handler = object.__new__(MessageHandler)
    handler.agent_client = client
    handler._session_login_bindings = SimpleNamespace(lookup=AsyncMock(return_value=None))
    return SimpleNamespace(ag_ui_message_handler=handler, ag_ui_agent_client=client)


@pytest.mark.parametrize("edition", ["personal", "enterprise"])
async def test_all_ag_ui_operations_share_the_verified_identity(channel, monkeypatch, edition):
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime" if edition == "enterprise" else "websocket")
    principal = "alice"
    if edition == "enterprise":
        from agent_gateway.channel_manager.protocol.ag_ui.identity import AgUIIdentity

        principal = AgUIIdentity(user_id="alice", **ROUTING, user_groups=GROUPS)
        web = apply_invoke_ids_to_envelope(E2AEnvelope(channel="web", user_id="alice", channel_context=CONTEXT))
        repo = SimpleNamespace(get=AsyncMock(return_value={"enabled": True}))
        monkeypatch.setattr(
            agent_authorization, "_enterprise_checkers",
            lambda: (lambda name: repo, lambda rule, scope: scope == {**ROUTING, "user_id": "alice"}),
        )

    backend = E2ABackend(channel)
    sid = await backend.create(principal, "stable-create-token")
    assert sid == "host-session"
    assert await backend.history(principal, sid) == [{"page": 1}, {"page": 2}]
    params = {
        "source": "client_tool_interrupt",
        "answers": [{"request_id": "tool-call", "interrupt_id": "interrupt", "result": {}}],
        "run_context": {"metadata": {"user_id": "mallory", "bot_id": "forged"}},
    }
    chunks = [chunk async for chunk in backend.stream(principal, sid, "execution-id", params)]
    assert chunks == [{"event_type": "keepalive"}]
    assert await backend.cancel(principal, sid, "execution-id")
    await backend.delete(principal, sid)

    envelopes = channel.ag_ui_agent_client.envelopes
    assert [e.method for e in envelopes] == [
        "session.create", "history.get", "history.get", "session.get_metadata", "chat.send", "chat.interrupt",
        "session.delete",
    ]
    create, _, _, lookup, stream, cancel, delete = envelopes
    assert delete.params == {"session_id": sid}
    assert create.session_id is None and create.params == {"create_token": "stable-create-token"}
    assert all(e.session_id == sid and "create_token" not in e.params for e in envelopes[1:])
    assert lookup.channel == "gateway" and lookup.params == {"session_id": sid, "enable_writeback": False}
    assert all(e.channel == "ag-ui" for e in envelopes if e is not lookup)
    assert len({e.request_id for e in envelopes}) == len(envelopes)
    assert stream.request_id == "execution-id" and stream.params["answers"] == params["answers"]
    assert cancel.params == {"intent": "cancel", "target_request_id": stream.request_id, "wait_for_stop": True}
    for env in envelopes:
        assert env.user_id == "alice" and env.auth is None
        assert env.is_stream == (env is stream)
        if edition == "personal":
            assert env.channel_context == {}
            continue
        assert env.channel_context == CONTEXT
        assert await agent_authorization.authorize_agent(env) == ("group", "bot", "alice")
        assert identity_from_envelope(env) == (
            env.session_id or "group:bot:alice", "group", "bot", env.request_id, "alice",
        )
        apply_invoke_ids_to_envelope(env)
        headers = assemble_rest_request(env, base_url="http://127.0.0.1").headers
        assert headers["X-Request-Id"] == env.request_id
        assert headers.get("X-Session-Id") == env.session_id
        assert (headers["X-Group-Id"], headers["X-Bot-Id"], headers["X-User-Id"]) == ("group", "bot", "alice")
        assert headers["X-Service-Id"] == env.service_id == web.service_id
        assert headers["X-Agent-Id"] == env.agent_id == web.agent_id
        assert headers["X-Workspace-Key"] == env.workspace_key == web.workspace_key
        assert "Authorization" not in headers and "Cookie" not in headers


@pytest.mark.parametrize(("edition", "mode", "source", "expected"), [
    ("enterprise", "runtime", "ag-ui", CONTEXT),
    ("enterprise", "websocket", "ag-ui", {}),
    ("enterprise", "runtime", "feishu", {}),
    ("personal", "websocket", "ag-ui", {}),
])
async def test_model_lookup_only_forwards_ag_ui_routing_fields(channel, monkeypatch, edition, mode, source, expected):
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", mode)
    env = E2AEnvelope(
        method="chat.send", user_id="alice", session_id="host-session", channel=source,
        channel_context={
            **CONTEXT, "routing": {**ROUTING, "gateway_id": "gw", "agent_id": "untrusted"},
            "auth_session": "secret", "session_credential": "Bearer secret", "app_id": "private",
        },
        params={"run_context": {"state": "private"}},
    )
    await channel.ag_ui_message_handler._apply_session_login_owner(env)
    lookup, = channel.ag_ui_agent_client.envelopes
    assert lookup.user_id == "alice" and lookup.channel_context == expected
    assert "secret" not in str(lookup.to_dict()) and "private" not in str(lookup.to_dict())
