# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AG-UI user-plane checks with real admission logic and in-memory data sources."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from agent_gateway.channel_manager.protocol.ag_ui.identity import (
    AgUIIdentity,
    resolve_enterprise_identity,
)
from agent_gateway.channel_manager.protocol.ag_ui.store import AGUIError
from agent_gateway.config.enterprise import access
from agent_gateway.enterprise.user_plane_auth import (
    GrantRow,
    InstanceAdmissionAuthorizer,
    PlatformSessionAuthenticator,
    UserPlaneGate,
    user_plane_gate,
)
from agent_gateway.enterprise.user_plane_auth.identity_center import IdentityCenterUser

_TOKEN = (b"authorization", b"Bearer private-token")
_GROUP = (b"x-group-id", b"org")
_BOT = (b"x-bot-id", b"bot")


def _request(*headers, query: bytes = b"") -> Request:
    return Request({
        "type": "http", "path": "/api/ag-ui/run", "headers": list(headers), "query_string": query,
    })


@pytest.fixture
def sources(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    deps = SimpleNamespace(
        user_session=AsyncMock(return_value=IdentityCenterUser("user", {"org": "Team"})),
        active_grants=AsyncMock(return_value=[GrantRow("user", "user", "allow", True, None)]),
        get=AsyncMock(return_value={"enabled": True, "match_expr": 'user_id == "user" and bot_id == "bot"'}),
    )
    gate = UserPlaneGate(PlatformSessionAuthenticator(deps), InstanceAdmissionAuthorizer(deps))
    monkeypatch.setattr(user_plane_gate, "get_user_plane_gate", lambda: gate)
    monkeypatch.setattr(
        access, "get_enterprise_record_repository",
        lambda kind: deps if kind == "instance_agent_resource" else None,
    )
    return deps


async def test_identity_whitelists_verified_fields_and_copies_groups(sources):
    request = _request(
        _TOKEN, _GROUP, (b"x-gateway-id", b"unverified"), (b"x-agent-name", b"display"),
        (b"x-auth-session", b"private-session"), query=b"user_id=user",
    )
    identity = await resolve_enterprise_identity(request, {
        "bot_id": "bot", "user_groups": {"other": "Fake"}, "state": {"group_id": "other"},
    })
    sources.user_session.assert_awaited_once_with("Bearer private-token")
    sources.active_grants.assert_awaited_once_with("user", {"org": "Team"})
    sources.get.assert_awaited_once_with(resource_id="bot")
    assert identity.storage_principal() == '["ag-ui:v1","org","bot","user"]'
    metadata = identity.e2a_metadata()
    assert metadata == {
        "user_id": "user", "routing": {"group_id": "org", "bot_id": "bot"},
        "user_groups": {"org": "Team"},
    }
    metadata["user_groups"].clear()
    assert identity.e2a_metadata()["user_groups"] == {"org": "Team"}
    with pytest.raises(TypeError):
        identity.user_groups["org"] = "Changed"


async def test_no_organization_uses_explicit_placeholder_and_individual_grants(sources):
    sources.user_session.return_value = IdentityCenterUser("user")
    request = _request((b"cookie", b"openjiuwen_user_access_token=token"), _BOT)
    identity = await resolve_enterprise_identity(request, {"group_id": "__none__"})
    sources.user_session.assert_awaited_once_with("Bearer token")
    sources.active_grants.assert_awaited_once_with("user", {})
    assert identity.group_id == "__none__"
    assert set(identity.user_groups) == {"__none__"}


@pytest.mark.parametrize(("headers", "query", "body", "status", "code"), [
    ([_GROUP, _BOT], b"token=ignored", {}, 401, "UNAUTHORIZED"),
    ([], b"", {}, 401, "UNAUTHORIZED"),
    ([_TOKEN, _GROUP, _BOT, (b"x-bot-id", b"other")], b"", {}, 403, "AMBIGUOUS_USER_ID"),
    ([_TOKEN, _BOT], b"group_id=org&group_id=other", {}, 403, "AMBIGUOUS_USER_ID"),
    ([_TOKEN, _GROUP, _BOT], b"", {"bot_id": "other"}, 403, "AMBIGUOUS_USER_ID"),
    ([_TOKEN, _GROUP, _BOT], b"", {"user_id": "other"}, 403, "USER_MISMATCH"),
    ([_TOKEN, _BOT], b"group_id=other", {}, 403, "GROUP_NOT_MEMBER"),
])
async def test_rejection_precedes_grant_lookups(sources, headers, query, body, status, code):
    with pytest.raises(AGUIError) as caught:
        await resolve_enterprise_identity(_request(*headers, query=query), body)
    assert (caught.value.status, caught.value.code) == (status, code)
    sources.active_grants.assert_not_awaited()
    sources.get.assert_not_awaited()


@pytest.mark.parametrize(("headers", "body"), [
    ([_TOKEN, _GROUP], {}),
    ([_TOKEN, _GROUP], {"bot_id": "  "}),
    ([_TOKEN, _BOT], {"state": {"group_id": "org"}}),
])
async def test_ag_ui_requires_complete_scope_after_instance_admission(sources, headers, body):
    with pytest.raises(AGUIError) as caught:
        await resolve_enterprise_identity(_request(*headers), body)
    assert (caught.value.status, caught.value.code) == (403, "AGENT_SCOPE_REQUIRED")
    sources.active_grants.assert_awaited_once_with("user", {"org": "Team"})
    sources.get.assert_not_awaited()


@pytest.mark.parametrize("path, websocket", [
    ("/api/v1/chat/send", False), ("/api/v1/sessions", False), ("/ws", True),
])
async def test_web_gate_still_accepts_bot_without_group(sources, path, websocket):
    facts = user_plane_gate.RequestFacts(
        path=path, headers={"Authorization": "Bearer token", "X-Bot-Id": "bot"},
    )
    verdict = await user_plane_gate.get_user_plane_gate().decide(facts, websocket=websocket)
    assert verdict.allowed and verdict.identity.scope["bot_id"] == "bot"
    assert not verdict.identity.scope.get("group_id")


@pytest.mark.parametrize("headers", [(_TOKEN, _GROUP, _BOT), (_TOKEN, _BOT)])
async def test_instance_denial_precedes_agent_lookup(sources, headers):
    sources.active_grants.return_value = []
    with pytest.raises(AGUIError) as caught:
        await resolve_enterprise_identity(_request(*headers), {})
    assert (caught.value.status, caught.value.code) == (403, "INSTANCE_NOT_ADMITTED")
    sources.get.assert_not_awaited()


@pytest.mark.parametrize("resource", [
    {"enabled": False}, {"enabled": True, "expires_at": "2000-01-01T00:00:00Z"},
    {"enabled": True, "match_expr": 'group_id == "other"'},
])
async def test_run_requires_write_access(sources, resource):
    sources.get.return_value = resource
    with pytest.raises(AGUIError) as caught:
        await resolve_enterprise_identity(_request(_TOKEN, _GROUP, _BOT), {})
    assert (caught.value.status, caught.value.code) == (403, "FORBIDDEN")


@pytest.mark.parametrize("lookup", ["user_session", "active_grants", "get"])
async def test_lookup_failure_is_unavailable_without_details(sources, caplog, lookup):
    getattr(sources, lookup).side_effect = OSError("private-token")
    with pytest.raises(AGUIError) as caught:
        await resolve_enterprise_identity(_request(_TOKEN, _GROUP, _BOT), {})
    assert (caught.value.status, caught.value.code) == (503, "SERVICE_UNAVAILABLE")
    assert "private-token" not in str(caught.value) + caplog.text


async def test_missing_agent_repository_is_unavailable_not_an_access_denial(sources, monkeypatch):
    monkeypatch.setattr(access, "get_enterprise_record_repository", lambda kind: None)
    with pytest.raises(AGUIError) as caught:
        await resolve_enterprise_identity(_request(_TOKEN, _GROUP, _BOT), {})
    assert (caught.value.status, caught.value.code) == (503, "SERVICE_UNAVAILABLE")


@pytest.mark.parametrize("user", [
    IdentityCenterUser(" user ", {"org": "Team"}),
    IdentityCenterUser("user", {"org": {"unexpected": "private-token"}}),
])
async def test_malformed_session_fields_cannot_change_identity_during_projection(sources, user):
    sources.user_session.return_value = user
    with pytest.raises(AGUIError) as caught:
        await resolve_enterprise_identity(_request(_TOKEN, _GROUP, _BOT), {})
    assert (caught.value.status, caught.value.code) == (503, "SERVICE_UNAVAILABLE")
    sources.get.assert_not_awaited()


def test_storage_principal_is_unambiguous_and_stable_when_memberships_change():
    original = AgUIIdentity("user", "a:b", "c", {"a:b": "Team"})
    renamed = AgUIIdentity("user", "a:b", "c", {"a:b": "New"})
    other = AgUIIdentity("user", "a", "b:c", {"a": "Team"})
    assert original.storage_principal() == renamed.storage_principal()
    assert original.storage_principal() != other.storage_principal()
