# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""平台会话认证器：门禁结论、身份来源，以及依赖故障原样向上抛。"""

from __future__ import annotations

import httpx
import pytest
from starlette.datastructures import Headers

from agent_gateway.enterprise import user_plane_auth
from agent_gateway.enterprise.user_plane_auth.identity_center import (
    IdentityCenterClient,
    IdentityCenterUnavailable,
    NO_ORGANIZATION,
)
from agent_gateway.enterprise.user_plane_auth.platform_session_authenticator import (
    GROUPS_KEY,
    NOT_AUTHENTICATED,
    SESSION_DENIED,
    STATUS_KEY,
    PlatformSessionAuthenticator,
)
from agent_gateway.extensions.auth.gate import GateEntry, GateOutcome, GateRequest, UnifiedGate
from agent_gateway.extensions.auth.identity import AuthMethod, IdentitySource

_BODY = {"user_id": "u-alice", "orgs": [{"group_id": "org-a"}]}


class _Recorder:
    """记录收到的凭据，并按预设回应。"""

    def __init__(self, response: httpx.Response | Exception) -> None:
        self.response = response
        self.authorizations: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.authorizations.append(request.headers["Authorization"])
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _authenticator(response=httpx.Response(200, json=_BODY)) -> tuple[PlatformSessionAuthenticator, _Recorder]:
    recorder = _Recorder(response)
    client = IdentityCenterClient("https://identity.example", transport=httpx.MockTransport(recorder))
    return PlatformSessionAuthenticator(client), recorder


def _request(headers=None, entry=GateEntry.HTTP_REQUEST) -> GateRequest:
    return GateRequest(entry=entry, channel="web", headers=headers if headers is not None else {})


class TestContract:

    def test_scenario_name_and_gate_accepts_it(self):
        authenticator, _ = _authenticator()
        assert authenticator.scenario == "enterprise-user-plane"
        assert UnifiedGate(authenticator).scenario == "enterprise-user-plane"


class TestCredential:

    @pytest.mark.asyncio
    async def test_no_credential_is_denied_without_calling_the_identity_center(self):
        authenticator, recorder = _authenticator()
        decision = await UnifiedGate(authenticator).decide(_request())
        assert decision.outcome is GateOutcome.DENY
        assert decision.code == NOT_AUTHENTICATED
        assert recorder.authorizations == []

    @pytest.mark.asyncio
    async def test_credential_is_taken_from_the_header_then_the_cookie(self):
        authenticator, recorder = _authenticator()
        gate = UnifiedGate(authenticator)
        await gate.decide(_request(Headers({"authorization": "Bearer from-header"})))
        await gate.decide(_request(Headers({"cookie": "openjiuwen_user_access_token=from-cookie"})))
        await gate.decide(
            _request(Headers({"authorization": "Bearer h", "cookie": "openjiuwen_user_access_token=c"}))
        )
        assert recorder.authorizations == ["Bearer from-header", "Bearer from-cookie", "Bearer h"]


class TestDecision:

    @pytest.mark.asyncio
    async def test_success_yields_a_verified_identity_with_orgs(self):
        authenticator, _ = _authenticator()
        decision = await UnifiedGate(authenticator).decide(
            _request(Headers({"authorization": "Bearer abc"}))
        )
        identity = decision.identity
        assert decision.outcome is GateOutcome.ALLOW
        assert identity.user_id == "u-alice"
        assert identity.identity_source is IdentitySource.VERIFIED
        assert identity.auth_method == AuthMethod.PLATFORM_SESSION
        assert identity.extensions[GROUPS_KEY] == {"org-a": "org-a"}

    @pytest.mark.asyncio
    async def test_a_user_without_organizations_gets_the_placeholder_organization(self):
        body = {"user_id": "u-alice", "orgs": [{"group_id": "__none__", "display_name": "无组织"}]}
        authenticator, _ = _authenticator(httpx.Response(200, json=body))

        decision = await UnifiedGate(authenticator).decide(
            _request(Headers({"authorization": "Bearer abc"}))
        )

        assert decision.identity.extensions[GROUPS_KEY] == {NO_ORGANIZATION: "无组织"}

    @pytest.mark.asyncio
    async def test_legacy_result_shape_is_preserved(self):
        """调用方拿到的 AuthResult 与其他认证器一致，只多一个 identity_source"""
        authenticator, _ = _authenticator()
        decision = await authenticator.authenticate_http(_request(Headers({"authorization": "Bearer abc"})))
        result = decision.to_auth_result()
        assert result.success is True
        assert result.user_id == "u-alice"
        assert result.extensions["identity_source"] == "verified"
        assert result.extensions[GROUPS_KEY] == {"org-a": "org-a"}

    @pytest.mark.parametrize("status", [401, 403])
    @pytest.mark.asyncio
    async def test_denial_carries_the_identity_center_status(self, status):
        authenticator, _ = _authenticator(httpx.Response(status, json={"detail": "denied"}))
        decision = await authenticator.authenticate_http(_request(Headers({"authorization": "Bearer abc"})))
        assert decision.outcome is GateOutcome.DENY
        assert decision.code == SESSION_DENIED
        assert decision.extensions[STATUS_KEY] == status
        assert decision.identity is None
        # 接入处拿到的是 AuthResult，状态码在同一个键下。
        assert decision.to_auth_result().extensions == {STATUS_KEY: status}

    @pytest.mark.asyncio
    async def test_unavailable_is_raised_not_denied(self):
        """依赖故障不能变成拒绝，否则会被当成会话无效"""
        authenticator, _ = _authenticator(httpx.Response(503, text="down"))
        with pytest.raises(IdentityCenterUnavailable):
            await UnifiedGate(authenticator).decide(_request(Headers({"authorization": "Bearer abc"})))


class TestPublicContract:

    def test_denial_keeps_the_status_under_the_documented_key(self):
        """设计文档约定拒绝结论用 extensions["status"] 带回状态码"""
        assert STATUS_KEY == "status"

    @pytest.mark.asyncio
    async def test_credential_headers_wrap_a_stored_credential(self):
        """上行复核用包导出的 credential_headers 包装已经保存的凭据"""
        headers = user_plane_auth.credential_headers("Bearer stored")
        authenticator, recorder = _authenticator()
        decision = await authenticator.authenticate_frame(_request(headers, GateEntry.WS_FRAME))
        assert decision.outcome is GateOutcome.ALLOW
        assert recorder.authorizations == ["Bearer stored"]
        assert "credential_headers" in user_plane_auth.__all__


class TestEntries:

    @pytest.mark.asyncio
    async def test_handshake_shares_the_http_decision(self):
        authenticator, _ = _authenticator()
        headers = Headers({"authorization": "Bearer abc"})
        by_http = await authenticator.authenticate_http(_request(headers))
        by_handshake = await authenticator.authenticate_handshake(_request(headers, GateEntry.WS_HANDSHAKE))
        assert by_handshake == by_http

    @pytest.mark.asyncio
    async def test_frame_reads_the_credential_from_headers(self):
        authenticator, recorder = _authenticator()
        decision = await authenticator.authenticate_frame(
            _request({"authorization": "Bearer stored"}, GateEntry.WS_FRAME)
        )
        assert decision.outcome is GateOutcome.ALLOW
        assert recorder.authorizations == ["Bearer stored"]

    @pytest.mark.asyncio
    async def test_credential_entry_point_skips_extraction(self):
        authenticator, recorder = _authenticator()
        decision = await authenticator.authenticate_credential("Bearer stored")
        assert decision.identity.user_id == "u-alice"
        assert recorder.authorizations == ["Bearer stored"]
