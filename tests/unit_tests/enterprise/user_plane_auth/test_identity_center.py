# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""身份中心会话接口的客户端：响应归类和凭据提取。"""

from __future__ import annotations

import httpx
import pytest
from starlette.datastructures import Headers

from agent_gateway.enterprise.user_plane_auth.identity_center import (
    IdentityCenterClient,
    IdentityCenterDenied,
    IdentityCenterUnavailable,
    NO_ORGANIZATION,
    membership_groups,
    platform_credential,
)

_BASE = "https://identity.example"
_BODY = {
    "user_id": "u-alice",
    "orgs": [
        {"group_id": "org-a", "display_name": "Team A"},
        {"group_id": "org-b"},
        {"group_id": "__none__", "display_name": "无组织"},
    ],
}


def _client(handler, **kwargs) -> IdentityCenterClient:
    return IdentityCenterClient(_BASE, transport=httpx.MockTransport(handler), **kwargs)


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=_BODY)


class TestUserSession:

    @pytest.mark.asyncio
    async def test_success_returns_the_user_and_orgs(self):
        user = await _client(_ok).user_session("Bearer abc")
        assert user.user_id == "u-alice"
        assert user.groups == {"org-a": "Team A", "org-b": "org-b"}

    @pytest.mark.asyncio
    async def test_a_user_in_no_organization_has_no_organizations(self):
        body = {"user_id": "u-alice", "orgs": [{"group_id": "__none__", "display_name": "无组织"}]}
        user = await _client(lambda request: httpx.Response(200, json=body)).user_session("Bearer abc")

        assert user.groups == {}

    @pytest.mark.asyncio
    async def test_request_uses_bearer_without_an_entry_header(self):
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json=_BODY)

        await _client(handler).user_session("Bearer abc")
        request = seen[0]
        assert str(request.url) == f"{_BASE}/v1/auth/user-session"
        assert request.headers["Authorization"] == "Bearer abc"
        assert "X-Jiuwen-Web-Surface" not in request.headers

    @pytest.mark.asyncio
    async def test_trailing_slash_in_base_url_is_tolerated(self):
        client = IdentityCenterClient(f"{_BASE}/", transport=httpx.MockTransport(_ok))
        user = await client.user_session("Bearer abc")
        assert user.user_id == "u-alice"

    @pytest.mark.parametrize("status", [401, 403])
    @pytest.mark.asyncio
    async def test_denied_keeps_the_identity_center_status(self, status):
        client = _client(lambda request: httpx.Response(status, json={"detail": "denied"}))
        with pytest.raises(IdentityCenterDenied) as caught:
            await client.user_session("Bearer abc")
        assert caught.value.status == status

    @pytest.mark.parametrize("status", [404, 429, 500, 503])
    @pytest.mark.asyncio
    async def test_other_error_statuses_are_unavailable(self, status):
        client = _client(lambda request: httpx.Response(status, text="oops"))
        with pytest.raises(IdentityCenterUnavailable):
            await client.user_session("Bearer abc")

    @pytest.mark.asyncio
    async def test_non_json_body_is_unavailable(self):
        client = _client(lambda request: httpx.Response(200, text="<html>login</html>"))
        with pytest.raises(IdentityCenterUnavailable):
            await client.user_session("Bearer abc")

    @pytest.mark.parametrize(
        "body",
        [
            {"orgs": []},
            {"user_id": "", "orgs": []},
            {"user_id": 42, "orgs": []},
            {"user_id": "u-alice"},
            {"user_id": "u-alice", "orgs": "org-a"},
            {"user_id": "u-alice", "orgs": [{"display_name": "x"}]},
        ],
    )
    @pytest.mark.asyncio
    async def test_malformed_body_is_unavailable(self, body):
        client = _client(lambda request: httpx.Response(200, json=body))
        with pytest.raises(IdentityCenterUnavailable):
            await client.user_session("Bearer abc")

    @pytest.mark.parametrize("error", [httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ConnectError])
    @pytest.mark.asyncio
    async def test_transport_errors_are_unavailable(self, error):
        def handler(request: httpx.Request) -> httpx.Response:
            raise error("unreachable", request=request)

        with pytest.raises(IdentityCenterUnavailable):
            await _client(handler).user_session("Bearer abc")


class TestMembershipGroups:
    def test_a_user_without_organizations_belongs_to_the_placeholder_organization(self):
        assert membership_groups({}) == {NO_ORGANIZATION: "无组织"}

    def test_organizations_are_kept_as_they_are(self):
        assert membership_groups({"org-a": "Team A"}) == {"org-a": "Team A"}


class TestConnectionPool:
    """连接池随实例复用：每次调用仍然发起一次请求，但不重新建立连接。"""

    @pytest.mark.asyncio
    async def test_calls_share_one_client(self):
        client = _client(_ok)

        await client.user_session("Bearer abc")
        pool = client._client
        await client.user_session("Bearer abc")

        assert pool is not None
        assert client._client is pool
        assert pool.is_closed is False

    @pytest.mark.asyncio
    async def test_the_client_is_created_on_first_use(self):
        assert _client(_ok)._client is None

    @pytest.mark.asyncio
    async def test_aclose_closes_the_pool_and_the_next_call_opens_a_new_one(self):
        client = _client(_ok)
        await client.user_session("Bearer abc")
        pool = client._client

        await client.aclose()

        assert client._client is None
        assert pool.is_closed is True
        await client.user_session("Bearer abc")
        assert client._client is not pool

    @pytest.mark.asyncio
    async def test_aclose_without_a_call_does_nothing(self):
        await _client(_ok).aclose()

        assert _client(_ok)._client is None


class TestPlatformCredential:

    def test_authorization_header_wins(self):
        headers = Headers({"authorization": "Bearer from-header", "cookie": "openjiuwen_user_access_token=from-cookie"})
        assert platform_credential(headers) == "Bearer from-header"

    def test_cookie_is_url_decoded_and_prefixed_with_bearer(self):
        headers = Headers({"cookie": "a=1; openjiuwen_user_access_token=tok%2Fen%3D; b=2"})
        assert platform_credential(headers) == "Bearer tok/en="

    def test_all_cookie_headers_are_considered(self):
        headers = Headers(scope={"type": "http", "headers": [
            (b"cookie", b"a=1"), (b"cookie", b"openjiuwen_user_access_token=from-second"),
        ]})
        assert platform_credential(headers) == "Bearer from-second"

    def test_neighbor_cookie_value_with_spaces_does_not_drop_the_token(self):
        headers = Headers({"cookie": "cluster_id=abc; ui_state=dark theme v2; openjiuwen_user_access_token=tok"})
        assert platform_credential(headers) == "Bearer tok"

    def test_token_before_a_polluted_neighbor_is_still_found(self):
        headers = Headers({"cookie": "openjiuwen_user_access_token=tok; ui_state=dark theme"})
        assert platform_credential(headers) == "Bearer tok"

    def test_quoted_token_value_is_unwrapped_and_decoded(self):
        headers = Headers({"cookie": 'openjiuwen_user_access_token="tok%2Fen"'})
        assert platform_credential(headers) == "Bearer tok/en"

    @pytest.mark.parametrize(
        "headers",
        [
            Headers({}),
            Headers({"cookie": "a=1"}),
            Headers({"cookie": "openjiuwen_user_access_token="}),
            Headers({"cookie": "not a cookie at all;;"}),
            Headers({"authorization": ""}),
        ],
    )
    def test_no_credential(self, headers):
        assert platform_credential(headers) == ""

    def test_plain_mapping_headers(self):
        assert platform_credential({"Authorization": "Bearer x"}) == "Bearer x"


class TestTimeouts:

    def test_the_request_timeout_does_not_cover_connecting(self):
        """第一个超时参数只约束读、写和连接池阶段，建立连接由另一个参数限制"""
        client = IdentityCenterClient(_BASE, timeout=12.5, connect_timeout=3.25)
        assert client._timeout.read == 12.5
        assert client._timeout.write == 12.5
        assert client._timeout.pool == 12.5
        assert client._timeout.connect == 3.25
