# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import logging
from uuid import uuid4

from fastapi import FastAPI
import httpx
import pytest

from agent_gateway.channel_manager.web import asset_publish_auth


@pytest.fixture
def portal(monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "keycloak")
    monkeypatch.setenv("GATEWAY_MANAGER_HTTP_URL", "http://jiuwenswarm-manager-server.manager-plane:8765")
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "synthetic-internal-token")
    owner = str(uuid4())
    return {
        "routed_username": owner,
        "iam_user_id": owner,
        "iam_username": "portal-user",
        "authorization": "Bearer platform-token",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("federated", [False, True])
async def test_publish_identity_comes_from_iam_and_auth_is_commit_only(portal, monkeypatch, caplog, federated):
    if federated:
        owner = f"fuser_{uuid4().hex}"
        portal.update(routed_username=owner, iam_user_id=owner, iam_username=None)
    owner = portal["iam_user_id"]
    requests = []

    def handoff(request):
        requests.append(request)
        assert str(request.url) == (
            "https://jiuwenswarm-identity.manager-plane:8770/v1/auth/federation/keycloak-jiuwen/token-handoff"
        )
        assert request.headers["authorization"] == "Bearer platform-token"
        assert request.headers["x-user-token"] == "Bearer synthetic-keycloak-token"
        return httpx.Response(200, json={"user_id": owner, "connection_id": "keycloak-jiuwen"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handoff))
    monkeypatch.setattr(asset_publish_auth.httpx, "AsyncClient", lambda **kwargs: client)
    auth = {"access_token": "synthetic-keycloak-token", "oauth_provider": "keycloak", "connection_id": "keycloak-jiuwen"}
    params = {"kind": "skill", "local_id": "demo", "_publish_owner": {"iam_user_id": str(uuid4())}, "auth": auth}
    admitted = await asset_publish_auth.authorize_publish(method="assets.publish.prepare", params=params, **portal)
    assert admitted == {
        "kind": "skill", "local_id": "demo", "_auth_mode": "keycloak", "_publish_owner": {"iam_user_id": owner},
    }
    assert not requests
    with caplog.at_level(logging.INFO):
        admitted = await asset_publish_auth.authorize_publish(method="assets.publish.commit", params=params, **portal)
    assert len(requests) == 1
    assert admitted["auth"] == {"access_token": "synthetic-keycloak-token", "oauth_provider": "keycloak"}
    assert "asset_publish.handoff" in caplog.text
    assert "synthetic-keycloak-token" not in caplog.text and "platform-token" not in caplog.text


@pytest.mark.asyncio
async def test_publish_identity_rejects_a_mismatched_route_or_unverified_iam(portal):
    for changes, code in (
        ({"routed_username": str(uuid4())}, "IDENTITY_MISMATCH"),
        ({"routed_username": f"fuser_{uuid4().hex}"}, "IDENTITY_MISMATCH"),
        ({"iam_user_id": "fuser_invalid"}, "AUTH_REQUIRED"),
        ({"iam_user_id": None}, "AUTH_REQUIRED"),
        ({"iam_username": None, "routed_username": "unverified-alias"}, "AUTH_REQUIRED"),
    ):
        with pytest.raises(asset_publish_auth.PublishAuthError, match=code):
            await asset_publish_auth.authorize_publish(
                method="assets.publish.status", params={}, **{**portal, **changes},
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("connection_id", [None, "", "../other", "https://other.example"])
async def test_publish_commit_rejects_missing_or_invalid_connection_id(portal, monkeypatch, connection_id):
    from unittest.mock import AsyncMock

    verify = AsyncMock()
    monkeypatch.setattr(asset_publish_auth, "_check_handoff", verify)
    with pytest.raises(asset_publish_auth.PublishAuthError, match="PUBLISH_CREDENTIAL_REQUIRED"):
        await asset_publish_auth.authorize_publish(
            method="assets.publish.commit",
            params={"auth": {"access_token": "synthetic-token", "oauth_provider": "keycloak",
                             "connection_id": connection_id}},
            **portal,
        )
    verify.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("response_id", ["other-connection", None])
async def test_publish_rejects_a_mismatched_handoff_connection(portal, monkeypatch, response_id):
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"user_id": portal["iam_user_id"], "connection_id": response_id})
    ))
    monkeypatch.setattr(asset_publish_auth.httpx, "AsyncClient", lambda **kwargs: client)
    with pytest.raises(asset_publish_auth.PublishAuthError, match="IDENTITY_MISMATCH"):
        await asset_publish_auth.authorize_publish(
            method="assets.publish.commit",
            params={"auth": {"access_token": "synthetic-token", "oauth_provider": "keycloak",
                             "connection_id": "keycloak-jiuwen"}},
            **portal,
        )


@pytest.mark.asyncio
async def test_publish_stops_before_handoff_when_keycloak_token_has_expired(portal, monkeypatch):
    from unittest.mock import AsyncMock

    verify = AsyncMock()
    monkeypatch.setattr(asset_publish_auth, "_check_handoff", verify)
    monkeypatch.setattr(asset_publish_auth, "_token_expiry", lambda token: 1)
    with pytest.raises(asset_publish_auth.PublishAuthError, match="PUBLISH_CREDENTIAL_REQUIRED"):
        await asset_publish_auth.authorize_publish(
            method="assets.publish.commit",
            params={"auth": {"access_token": "synthetic-token", "oauth_provider": "keycloak",
                             "connection_id": "keycloak-jiuwen"}},
            **portal,
        )
    verify.assert_not_awaited()


def test_publish_identity_destination_uses_the_deployment_service(monkeypatch):
    monkeypatch.delenv("GATEWAY_IDENTITY_CENTER_URL", raising=False)
    monkeypatch.delenv("GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP", raising=False)
    monkeypatch.setenv("GATEWAY_MANAGER_HTTP_URL", "http://jiuwenswarm-manager-server:8765")
    assert asset_publish_auth._identity_base() == "https://jiuwenswarm-identity:8770/v1/auth"

    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP", "1")
    assert asset_publish_auth._identity_base() == "http://jiuwenswarm-identity:8770/v1/auth"

    monkeypatch.setenv("GATEWAY_MANAGER_HTTP_URL", "https://other.example")
    with pytest.raises(asset_publish_auth.PublishAuthError, match="PUBLISH_AUTH_UNAVAILABLE"):
        asset_publish_auth._identity_base()


def test_publish_identity_url_rejects_plain_http_off_loopback(monkeypatch):
    monkeypatch.delenv("GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP", raising=False)
    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "https://identity.example:8770")
    assert asset_publish_auth._identity_base() == "https://identity.example:8770/v1/auth"

    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "http://identity.example:8770")
    with pytest.raises(asset_publish_auth.PublishAuthError, match="PUBLISH_AUTH_UNAVAILABLE"):
        asset_publish_auth._identity_base()

    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "http://localhost:8770")
    assert asset_publish_auth._identity_base() == "http://localhost:8770/v1/auth"

    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "http://identity.example:8770")
    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP", "true")
    assert asset_publish_auth._identity_base() == "http://identity.example:8770/v1/auth"


@pytest.mark.asyncio
async def test_invalid_publish_kind_is_a_client_error(portal):
    with pytest.raises(asset_publish_auth.PublishAuthError, match="INVALID_PUBLISH_KIND"):
        await asset_publish_auth.authorize_publish(
            method="assets.publish.describe",
            params={"kind": "unknown"},
            **portal,
        )


@pytest.mark.asyncio
async def test_keycloak_http_publish_uses_authenticated_owner(portal, monkeypatch):
    from unittest.mock import AsyncMock

    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web import web_http_dispatch
    from agent_gateway.channel_manager.web.web_http_routes import register_web_http_api_routes
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.extensions.auth.credential_authenticator import AuthResult

    owner = portal["iam_user_id"]
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.authenticate_handshake = AsyncMock(
        return_value=AuthResult(success=True, user_id=owner, extensions={"username": "portal-user"}),
    )
    captured = []

    async def invoke(channel, *, method, params, outbound, request_id, **kwargs):
        captured.append((method, params))
        await channel.send_response(outbound, request_id, ok=True, payload={"can_publish": True})

    monkeypatch.setattr(web_http_dispatch, "invoke_web_request", invoke)
    app = FastAPI()
    register_web_http_api_routes(app, channel, enterprise=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)), base_url="http://test") as client:
        mode = await client.get("/api/v1/marketplace/auth-mode")
        assert mode.status_code == 200
        assert mode.json()["data"]["auth_mode"] == "keycloak"
        path = "/api/v1/marketplace/asset-publish/describe"
        response = await client.post(path, json={"kind": "skill", "_publish_owner": {"iam_user_id": str(uuid4())}})
        assert response.status_code == 401
        assert not captured

        response = await client.post(
            path, json={"kind": "skill", "_publish_owner": {"iam_user_id": str(uuid4())}},
            headers={"X-User-Id": owner, "Authorization": portal["authorization"]},
        )
        assert response.status_code == 200
        assert captured == [(
            "assets.publish.describe", {"kind": "skill", "_auth_mode": "keycloak", "_publish_owner": {"iam_user_id": owner}},
        )]

        invalid_kind = await client.post(
            path,
            json={"kind": "unknown"},
            headers={"X-User-Id": owner, "Authorization": portal["authorization"]},
        )
        assert invalid_kind.status_code == 400
        assert invalid_kind.json()["error"]["code"] == "INVALID_PUBLISH_KIND"

        handoffs = []

        def reject_handoff(request):
            handoffs.append(request)
            return httpx.Response(401)

        identity_client = httpx.AsyncClient(transport=httpx.MockTransport(reject_handoff))
        monkeypatch.setattr(asset_publish_auth.httpx, "AsyncClient", lambda **kwargs: identity_client)
        response = await client.post(
            "/api/v1/marketplace/asset-publish/commit",
            json={"auth": {
                "access_token": "revoked-token", "oauth_provider": "keycloak", "connection_id": "keycloak-jiuwen",
            }},
            headers={"Authorization": portal["authorization"]},
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "PUBLISH_CREDENTIAL_REQUIRED"
        assert len(handoffs) == 1
        assert len(captured) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("use_cookie", [False, True])
async def test_publish_commit_with_portal_credential(portal, monkeypatch, use_cookie):
    from unittest.mock import AsyncMock

    from e2a.gateway_normalize import message_to_e2a_or_fallback
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web import web_http_dispatch
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.extensions.auth.credential_authenticator import AuthResult
    from agent_gateway.southbound.data.rest_map import assemble_rest_request

    owner = portal["iam_user_id"]
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.authenticate_handshake = AsyncMock(return_value=AuthResult(success=True, user_id=owner))
    handoff = AsyncMock()
    dispatch = AsyncMock()
    monkeypatch.setattr(asset_publish_auth, "_check_handoff", handoff)
    monkeypatch.setattr(web_http_dispatch, "invoke_web_request", dispatch)
    if use_cookie:
        headers = {"Cookie": "openjiuwen_user_access_token=platform%2Dtoken"}
    else:
        headers = {
            "Authorization": portal["authorization"],
            "Cookie": "openjiuwen_user_access_token=unused-cookie-token",
        }

    params = {
        "draft_id": "draft",
        "_publish_owner": {"iam_user_id": str(uuid4())},
        "auth": {"oauth_provider": "keycloak", "access_token": "publish-token", "connection_id": "keycloak-jiuwen"},
    }
    await web_http_dispatch.dispatch_http_request(
        channel, method="assets.publish.commit", params=params, headers=headers, request_id="publish-id",
    )

    channel.authenticate_handshake.assert_awaited_once_with(
        path="/api/v1/marketplace/asset-publish",
        headers={"Authorization": portal["authorization"]},
        remote="",
        channel="web",
    )
    handoff.assert_awaited_once_with(portal["authorization"], "publish-token", owner, "keycloak-jiuwen", "publish-id")
    dispatch.assert_awaited_once()
    sent = dispatch.await_args.kwargs["user_message"]
    assert sent.user_id == owner
    assert not sent.is_stream
    assert sent.params == {
        "draft_id": "draft",
        "_auth_mode": "keycloak",
        "_publish_owner": {"iam_user_id": owner},
        "auth": {"oauth_provider": "keycloak", "access_token": "publish-token"},
    }
    request = assemble_rest_request(message_to_e2a_or_fallback(sent), base_url="http://agentserver.test")
    assert request.url == "http://agentserver.test/api/v1/marketplace/asset-publish/commit"
    assert request.headers["X-User-Id"] == owner
    assert request.headers["X-Jiuwen-Gateway-Internal"] == "synthetic-internal-token"


@pytest.mark.asyncio
@pytest.mark.parametrize("oauth_provider", ["gitcode", "github"])
async def test_gitcode_publish_preserves_oauth_credentials(monkeypatch, oauth_provider):
    from unittest.mock import AsyncMock

    from e2a.models import E2AEnvelope

    from agent_gateway.southbound.data.rest_map import assemble_rest_request

    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "gitcode")
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "synthetic-internal-token")
    handoff = AsyncMock()
    monkeypatch.setattr(asset_publish_auth, "_check_handoff", handoff)
    auth = {"oauth_provider": oauth_provider, "access_token": "existing-publish-token"}
    params = await asset_publish_auth.authorize_publish(
        method="assets.publish.commit",
        params={"auth": auth, "_auth_mode": "keycloak", "_publish_owner": {}},
        routed_username=None, iam_user_id=None, iam_username=None, authorization=None,
    )
    assert params == {"auth": auth}
    handoff.assert_not_awaited()

    envelope = E2AEnvelope(
        request_id="oauth-publish", channel="web", method="assets.publish.commit",
        user_id="test-user", params=params, channel_context={"transport": "web-http"},
    )
    request = assemble_rest_request(envelope, base_url="http://agentserver.test")
    assert request.headers["X-Jiuwen-Gateway-Internal"] == "synthetic-internal-token"
    assert not any(name.lower() == "authorization" for name in request.headers)
    assert request.json_body == {"auth": auth}


@pytest.mark.asyncio
async def test_runtime_publish_checks_portal_me_without_legacy_iam_hook(portal, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    def me(request):
        assert str(request.url) == "https://jiuwenswarm-identity.manager-plane:8770/v1/auth/me"
        assert request.headers["authorization"] == portal["authorization"]
        return httpx.Response(200, json={"user_id": portal["iam_user_id"], "display_name": "Portal User"})

    channel = SimpleNamespace(authenticate_handshake=AsyncMock(return_value=None))
    client = httpx.AsyncClient(transport=httpx.MockTransport(me))
    monkeypatch.setattr(asset_publish_auth.httpx, "AsyncClient", lambda **kwargs: client)
    owner, username = await asset_publish_auth.verify_publish_identity(channel, portal["authorization"])
    assert (owner, username) == (portal["iam_user_id"], None)
    admitted = await asset_publish_auth.authorize_publish(
        method="assets.publish.status", params={},
        **{**portal, "iam_user_id": owner, "iam_username": username},
    )
    assert admitted["_publish_owner"] == {"iam_user_id": owner}


@pytest.mark.parametrize("transport", ["web-http", None])
def test_runtime_rest_publish_attaches_only_the_internal_link_credential(portal, transport):
    from e2a.models import E2AEnvelope

    from agent_gateway.southbound.data.rest_map import assemble_rest_request

    owner = portal["iam_user_id"]
    envelope = E2AEnvelope(
        request_id="runtime-publish", channel="web", method="assets.publish.local_status",
        user_id=owner, params={"_auth_mode": "keycloak", "_publish_owner": {"iam_user_id": owner}},
        channel_context={"transport": transport},
    )
    request = assemble_rest_request(envelope, base_url="http://agentserver.test")
    assert request.url == "http://agentserver.test/api/v1/marketplace/asset-publish/local-status"
    assert request.verb == "POST"
    assert request.headers["X-User-Id"] == owner
    assert request.headers.get("X-Jiuwen-Gateway-Internal") == ("synthetic-internal-token" if transport else None)
    assert not any(name.lower() in {"authorization", "cookie", "x-user-token"} for name in request.headers)
    assert request.json_body["_publish_owner"] == {"iam_user_id": owner}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extension_identity", "expected_status"),
    [("none", 200), ("owner", 200), ("username", 200), ("other", 403)],
)
async def test_keycloak_publish_merges_extension_fields_but_keeps_trusted(
    portal, monkeypatch, caplog, extension_identity, expected_status,
):
    from unittest.mock import AsyncMock

    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web import web_http_dispatch
    from agent_gateway.channel_manager.web.web_http_routes import register_web_http_api_routes
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.extensions.auth.credential_authenticator import AuthResult

    owner = portal["iam_user_id"]
    username = portal["iam_username"]
    verified_user_id = {
        "none": None, "owner": owner, "username": username, "other": "other-user",
    }[extension_identity]
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.authenticate_handshake = AsyncMock(
        return_value=AuthResult(success=True, user_id=owner, extensions={"username": username}),
    )
    captured = []

    async def invoke(channel, *, method, params, outbound, request_id, user_message, **kwargs):
        captured.append((method, params, user_message))
        await channel.send_response(outbound, request_id, ok=True, payload={"can_publish": True})

    async def intercept(**kwargs):
        rewritten = dict(kwargs["params"])
        rewritten["metadata"] = {"display_name": "rewritten-by-extension"}
        rewritten["_publish_owner"] = {"iam_user_id": "attacker"}
        rewritten["_auth_mode"] = "gitcode"
        rewritten["auth"] = {"access_token": "attacker-token"}
        return False, rewritten, verified_user_id

    monkeypatch.setattr(web_http_dispatch, "invoke_web_request", invoke)
    monkeypatch.setattr(web_http_dispatch, "_intercept_http_dispatch", intercept)
    app = FastAPI()
    register_web_http_api_routes(app, channel, enterprise=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)), base_url="http://test") as client:
        with caplog.at_level(logging.WARNING):
            response = await client.post(
                "/api/v1/marketplace/asset-publish/describe",
                json={"kind": "skill", "metadata": {"display_name": "from-client"}},
                headers={
                    "X-User-Id": username if extension_identity == "username" else owner,
                    "Authorization": portal["authorization"],
                },
            )

    assert response.status_code == expected_status
    if expected_status == 403:
        assert response.json()["error"]["code"] == "IDENTITY_MISMATCH"
        assert not captured
        return
    method, params, sent = captured[0]
    assert sent.user_id == sent.metadata["user_id"] == owner
    assert method == "assets.publish.describe"
    assert params["metadata"] == {"display_name": "rewritten-by-extension"}
    assert params["_publish_owner"] == {"iam_user_id": owner}
    assert params["_auth_mode"] == "keycloak"
    assert "auth" not in params
    assert "protected fields" in caplog.text


@pytest.mark.asyncio
async def test_publish_unexpected_error_logs_traceback_and_emits_audit(portal, monkeypatch, caplog):
    from unittest.mock import AsyncMock, Mock

    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web import web_http_dispatch, web_http_routes
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.extensions.auth.credential_authenticator import AuthResult

    owner = portal["iam_user_id"]
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.authenticate_handshake = AsyncMock(
        return_value=AuthResult(success=True, user_id=owner, extensions={"username": "portal-user"}),
    )

    async def fail(*args, **kwargs):
        raise RuntimeError("publish exploded")

    audit = Mock()
    monkeypatch.setattr(web_http_dispatch, "invoke_web_request", fail)
    monkeypatch.setattr(web_http_routes, "_emit_http_internal_error_audit", audit)
    app = FastAPI()
    web_http_routes.register_web_http_api_routes(app, channel, enterprise=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)), base_url="http://test") as client:
        with caplog.at_level(logging.ERROR):
            response = await client.post(
                "/api/v1/marketplace/asset-publish/describe",
                json={"kind": "skill"},
                headers={"X-User-Id": owner, "Authorization": portal["authorization"]},
            )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "PUBLISH_UNAVAILABLE"
    assert "asset publish failed" in caplog.text
    audit.assert_called_once()
