# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""用户面门禁：认证、对账、入口要求、实例准入的判定顺序和每种结论，以及上行消息的复核。"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from starlette.datastructures import Headers, QueryParams

from agent_gateway.enterprise.user_plane_auth import user_plane_gate as gate_module
from agent_gateway.enterprise.user_plane_auth.grants import GrantsUnavailable, GrantRow
from agent_gateway.enterprise.user_plane_auth.identity_center import IdentityCenterClient
from agent_gateway.enterprise.user_plane_auth.instance_admission import InstanceAdmissionAuthorizer
from agent_gateway.enterprise.user_plane_auth.platform_session_authenticator import (
    GROUPS_KEY,
    PlatformSessionAuthenticator,
)
from agent_gateway.enterprise.user_plane_auth.user_plane_gate import (
    CREDENTIAL_KEY,
    RecheckVerdict,
    RequestFacts,
    close_user_plane_gate,
    UserPlaneGate,
    UserPlaneUnavailable,
    UserPlaneVerdict,
    get_user_plane_gate,
    multi_values,
    reset_user_plane_gate,
)
from agent_gateway.extensions.auth.identity import AuthMethod, IdentityContract, IdentitySource

_SESSION = {"user_id": "u-alice", "orgs": [{"group_id": "org-a"}, {"group_id": "org-b"}]}
_GRANTED = [GrantRow("user", "u-alice", "allow", True, None)]
_BOT = {"X-Bot-Id": "bot-1"}
# 身份中心对不属于任何组织的用户的答复。
_NO_ORGANIZATION = {"user_id": "u-alice", "orgs": [{"group_id": "__none__", "display_name": "无组织"}]}


class _SessionService:
    """身份中心的替身：记录收到的凭据，按预设回应。"""

    def __init__(self, response: httpx.Response | Exception | None = None) -> None:
        self.response = httpx.Response(200, json=_SESSION) if response is None else response
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.headers["Authorization"])
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class _GrantSource:
    """授权数据的替身：记录查询参数，按预设回应。"""

    def __init__(self, rows=None, error: Exception | None = None) -> None:
        self.rows = _GRANTED if rows is None else rows
        self.error = error
        self.calls: list[tuple[str, list[str]]] = []

    async def active_grants(self, user_id, org_ids):
        self.calls.append((user_id, sorted(org_ids)))
        if self.error is not None:
            raise self.error
        return list(self.rows)


def _gate(
    session: _SessionService | None = None,
    grants: _GrantSource | None = None,
) -> tuple[UserPlaneGate, _SessionService, _GrantSource]:
    session = session if session is not None else _SessionService()
    grants = grants if grants is not None else _GrantSource()
    client = IdentityCenterClient("https://identity.example", transport=httpx.MockTransport(session))
    gate = UserPlaneGate(PlatformSessionAuthenticator(client), InstanceAdmissionAuthorizer(grants))
    return gate, session, grants


def _facts(
    headers=None,
    query=None,
    body=None,
    path="/api/v1/chat/",
) -> RequestFacts:
    return RequestFacts(
        path=path,
        headers=Headers(headers if headers is not None else {"Authorization": "Bearer t", **_BOT}),
        query=QueryParams(query) if isinstance(query, dict) else query,
        body=body,
    )


class TestCredential:
    @pytest.mark.asyncio
    async def test_request_without_a_credential_is_unauthorized(self) -> None:
        gate, session, grants = _gate()

        verdict = await gate.decide(_facts(headers=_BOT))

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 401, "UNAUTHORIZED")
        assert session.calls == []
        assert grants.calls == []

    @pytest.mark.asyncio
    async def test_the_cookie_credential_is_used(self) -> None:
        gate, session, _ = _gate()

        verdict = await gate.decide(
            _facts(headers={"Cookie": "openjiuwen_user_access_token=t", **_BOT})
        )

        assert verdict.allowed is True
        assert session.calls == ["Bearer t"]


class TestSession:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403])
    async def test_a_denied_session_keeps_the_status_of_the_identity_center(self, status: int) -> None:
        gate, _, grants = _gate(_SessionService(httpx.Response(status, json={})))

        verdict = await gate.decide(_facts())

        assert (verdict.allowed, verdict.status) == (False, status)
        assert verdict.code == ("UNAUTHORIZED" if status == 401 else "FORBIDDEN")
        assert verdict.message == "user session denied"
        assert grants.calls == []

    @pytest.mark.asyncio
    async def test_an_unavailable_identity_center_is_not_a_rejection(self) -> None:
        gate, _, _ = _gate(_SessionService(httpx.ConnectError("down")))

        with pytest.raises(UserPlaneUnavailable):
            await gate.decide(_facts())


class TestDeclaredScope:
    @pytest.mark.asyncio
    async def test_declaring_another_user_is_forbidden(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(_facts(headers={"Authorization": "Bearer t", "X-User-Id": "u-bob", **_BOT}))

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 403, "USER_MISMATCH")

    @pytest.mark.asyncio
    async def test_declaring_the_authenticated_user_is_accepted(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(_facts(headers={"Authorization": "Bearer t", "X-User-Id": "u-alice", **_BOT}))

        assert verdict.allowed is True

    @pytest.mark.asyncio
    async def test_declaring_an_organization_outside_the_session_is_forbidden(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(
            _facts(headers={"Authorization": "Bearer t", "X-Group-Id": "org-zz", **_BOT})
        )

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 403, "GROUP_NOT_MEMBER")

    @pytest.mark.asyncio
    async def test_a_user_without_organizations_may_declare_the_placeholder_organization(self) -> None:
        gate, _, grants = _gate(_SessionService(httpx.Response(200, json=_NO_ORGANIZATION)))

        verdict = await gate.decide(
            _facts(headers={"Authorization": "Bearer t", "X-Group-Id": "__none__", **_BOT})
        )

        assert verdict.allowed is True
        assert grants.calls == [("u-alice", [])]

    @pytest.mark.asyncio
    async def test_a_user_without_organizations_may_not_declare_an_organization(self) -> None:
        gate, _, _ = _gate(_SessionService(httpx.Response(200, json=_NO_ORGANIZATION)))

        verdict = await gate.decide(_facts(headers={"Authorization": "Bearer t", "X-Group-Id": "org-a", **_BOT}))

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 403, "GROUP_NOT_MEMBER")

    @pytest.mark.asyncio
    async def test_conflicting_values_in_the_query_and_the_body_are_ambiguous(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(
            _facts(headers={"Authorization": "Bearer t"}, query={"bot_id": "bot-1"}, body={"bot_id": "bot-2"})
        )

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 403, "AMBIGUOUS_USER_ID")

    @pytest.mark.asyncio
    async def test_the_same_value_in_several_places_is_not_a_conflict(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(
            _facts(
                headers={"Authorization": "Bearer t", "X-User-Id": "u-alice"},
                query={"user_id": "u-alice", "bot_id": "bot-1"},
                body={"user_id": "u-alice"},
            )
        )

        assert verdict.allowed is True

    @pytest.mark.asyncio
    async def test_non_string_body_values_are_not_declarations(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(_facts(body={"bot_id": ["bot-1"]}))

        assert verdict.allowed is True
        assert verdict.identity.scope["bot_id"] == "bot-1"


class TestAgentScopeRequirement:
    @pytest.mark.asyncio
    async def test_chat_without_a_bot_id_is_rejected_before_admission(self) -> None:
        gate, _, grants = _gate()

        verdict = await gate.decide(_facts(headers={"Authorization": "Bearer t"}))

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 403, "AGENT_SCOPE_REQUIRED")
        assert grants.calls == []

    @pytest.mark.asyncio
    async def test_a_path_without_the_requirement_passes_without_a_bot_id(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(_facts(path="/api/v1/models", headers={"Authorization": "Bearer t"}))

        assert verdict.allowed is True

    @pytest.mark.asyncio
    async def test_a_websocket_handshake_requires_a_bot_id(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(_facts(path="/ws", headers={"Authorization": "Bearer t"}), websocket=True)

        assert verdict.code == "AGENT_SCOPE_REQUIRED"

    @pytest.mark.asyncio
    async def test_the_git_websocket_path_does_not(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(_facts(path="/ws/git", headers={"Authorization": "Bearer t"}), websocket=True)

        assert verdict.allowed is True


class TestInstanceAdmission:
    @pytest.mark.asyncio
    async def test_a_user_without_a_grant_is_not_admitted(self) -> None:
        gate, _, _ = _gate(grants=_GrantSource(rows=[]))

        verdict = await gate.decide(_facts())

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 403, "INSTANCE_NOT_ADMITTED")

    @pytest.mark.asyncio
    async def test_grants_are_looked_up_by_the_session_user_and_organizations(self) -> None:
        gate, _, grants = _gate()

        verdict = await gate.decide(_facts())

        assert verdict.allowed is True
        assert grants.calls == [("u-alice", ["org-a", "org-b"])]

    @pytest.mark.asyncio
    async def test_a_declared_user_is_never_used_for_the_lookup(self) -> None:
        gate, _, grants = _gate()

        verdict = await gate.decide(
            _facts(headers={"Authorization": "Bearer t", "X-User-Id": "u-bob", **_BOT})
        )

        assert verdict.allowed is False
        assert grants.calls == []

    @pytest.mark.asyncio
    async def test_unavailable_grant_data_is_not_a_rejection(self) -> None:
        gate, _, _ = _gate(grants=_GrantSource(error=GrantsUnavailable("OperationalError")))

        with pytest.raises(UserPlaneUnavailable):
            await gate.decide(_facts())


class TestAllowedIdentity:
    @pytest.mark.asyncio
    async def test_the_user_comes_from_the_session_and_the_scope_from_the_declaration(self) -> None:
        gate, _, grants = _gate()

        verdict = await gate.decide(
            _facts(
                headers={
                    "Authorization": "Bearer t",
                    "X-Group-Id": "org-b",
                    "X-Bot-Id": "bot-1",
                    "X-Gateway-Id": "gw-1",
                    "X-Runtime-Template-Id": "rt-a",
                    "X-Agent-Template-Id": "agent-a",
                },
            )
        )

        identity = verdict.identity
        assert identity.user_id == "u-alice"
        # 请求头里的 gateway_id 没有可供核对的依据，不进入身份。
        assert identity.scope == {"user_id": "u-alice", "group_id": "org-b", "bot_id": "bot-1"}
        assert identity.auth_method is AuthMethod.PLATFORM_SESSION
        assert identity.identity_source is IdentitySource.VERIFIED
        assert identity.extensions["trusted"] is True
        assert identity.extensions["display_trusted"] is True
        assert identity.extensions[GROUPS_KEY] == {"org-a": "org-a", "org-b": "org-b"}
        assert identity.extensions["agent_identity"] == {"runtime_template_id": "rt-a", "agent_template_id": "agent-a"}
        assert identity.extensions[CREDENTIAL_KEY] == "Bearer t"

    @pytest.mark.asyncio
    async def test_without_a_declaration_the_scope_carries_only_the_user(self) -> None:
        gate, _, _ = _gate()

        verdict = await gate.decide(_facts(path="/api/v1/models", headers={"Authorization": "Bearer t"}))

        assert verdict.identity.scope == {"user_id": "u-alice"}
        assert verdict.identity.extensions[CREDENTIAL_KEY] == "Bearer t"

    def test_the_verdict_never_carries_the_credential_in_its_frame_or_message(self) -> None:
        rejected = UserPlaneVerdict.reject((403, "INSTANCE_NOT_ADMITTED", "Agent or instance not admitted"))

        assert rejected.frame("req-1") == {
            "type": "res",
            "id": "req-1",
            "ok": False,
            "error": "Agent or instance not admitted",
            "code": "INSTANCE_NOT_ADMITTED",
            "payload": {},
        }
        assert UserPlaneVerdict.unavailable().status == 503


class TestSharedInstance:
    def test_the_gate_is_built_once_and_rebuilt_after_a_reset(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "https://identity.example")
        monkeypatch.setenv("GATEWAY_MANAGER_DB_TYPE", "sqlite")
        monkeypatch.setenv("GATEWAY_MANAGER_DB_SQLITE_PATH", ":memory:")
        reset_user_plane_gate()
        try:
            assert get_user_plane_gate() is get_user_plane_gate()
            first = get_user_plane_gate()
            reset_user_plane_gate()
            assert get_user_plane_gate() is not first
        finally:
            reset_user_plane_gate()

    @pytest.mark.asyncio
    async def test_closing_the_shared_gate_discards_it_and_the_next_use_builds_a_new_one(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "https://identity.example")
        monkeypatch.setenv("GATEWAY_MANAGER_DB_TYPE", "sqlite")
        monkeypatch.setenv("GATEWAY_MANAGER_DB_SQLITE_PATH", ":memory:")
        reset_user_plane_gate()
        try:
            first = get_user_plane_gate()

            await close_user_plane_gate()

            assert gate_module._gate is None
            assert get_user_plane_gate() is not first
        finally:
            reset_user_plane_gate()


class TestClosing:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("client_error", "grants_error", "expected"),
        [
            (httpx.CloseError, None, httpx.CloseError),
            (asyncio.CancelledError, OSError, asyncio.CancelledError),
            (httpx.CloseError, OSError, httpx.CloseError),
            (httpx.CloseError, asyncio.CancelledError, asyncio.CancelledError),
            (None, OSError, OSError),
        ],
    )
    async def test_shared_close_attempts_both_dependencies_before_propagating_failure(
        self, monkeypatch, caplog, client_error, grants_error, expected,
    ) -> None:
        gate, _, grants = _gate()
        monkeypatch.setattr(gate_module, "_gate", gate)
        attempts = []

        async def close_session():
            attempts.append("client")
            if client_error:
                raise client_error("private client detail")

        async def close_grants():
            attempts.append("grants")
            if grants_error:
                raise grants_error("private database detail")

        gate._authenticator._client.aclose = close_session
        grants.aclose = close_grants
        with pytest.raises(expected) as caught:
            await close_user_plane_gate()

        assert type(caught.value) is expected
        await close_user_plane_gate()
        assert attempts == ["client", "grants"]
        assert "private" not in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("grants_fail", [False, True])
    async def test_repeated_cancellation_waits_for_the_detached_gate_only(self, monkeypatch, grants_fail) -> None:
        gate, _, grants = _gate()
        replacement, _, _ = _gate()
        monkeypatch.setattr(gate_module, "_gate", gate)
        client_started, client_release = asyncio.Event(), asyncio.Event()
        grants_started, grants_release = asyncio.Event(), asyncio.Event()
        closed = []

        async def close_session():
            client_started.set()
            await client_release.wait()
            closed.append("client")

        async def close_grants():
            grants_started.set()
            await grants_release.wait()
            closed.append("grants")
            if grants_fail:
                raise OSError("database close failed")

        gate._authenticator._client.aclose = close_session
        grants.aclose = close_grants
        task = asyncio.create_task(close_user_plane_gate())
        try:
            async with asyncio.timeout(3):
                await client_started.wait()
                assert gate_module._gate is None
                gate_module._gate = replacement
                task.cancel("first")
                await asyncio.sleep(0)
                assert not task.done() and not grants_started.is_set()
                client_release.set()
                await grants_started.wait()
                task.cancel("second")
                await asyncio.sleep(0)
                assert not task.done()
                grants_release.set()
                with pytest.raises(asyncio.CancelledError, match="first"):
                    await task
        finally:
            client_release.set()
            grants_release.set()
            await asyncio.gather(task, return_exceptions=True)
        assert closed == ["client", "grants"]
        assert get_user_plane_gate() is replacement

    @pytest.mark.asyncio
    async def test_closing_the_gate_closes_the_session_client_and_the_grant_source(self) -> None:
        gate, _, grants = _gate()
        closed: list[str] = []
        client = gate._authenticator._client
        close_client = client.aclose

        async def close_session():
            closed.append("client")
            await close_client()

        async def close_grants():
            closed.append("grants")

        client.aclose = close_session
        grants.aclose = close_grants

        await gate.aclose()

        assert closed == ["client", "grants"]

    @pytest.mark.asyncio
    async def test_a_grant_source_without_a_close_method_is_accepted(self) -> None:
        gate, _, _ = _gate()

        await gate.aclose()


class TestRecheck:
    """WS 上行消息的复核：会话、握手时的组织、实例准入。"""

    async def _bound(self, gate: UserPlaneGate, headers=None) -> IdentityContract:
        verdict = await gate.decide(_facts(headers=headers))
        assert verdict.allowed is True
        return verdict.identity

    @pytest.mark.asyncio
    async def test_a_valid_connection_passes(self) -> None:
        gate, session, grants = _gate()

        verdict = await gate.recheck(await self._bound(gate))

        assert verdict.allowed is True
        assert len(session.calls) == 2
        assert grants.calls == [("u-alice", ["org-a", "org-b"])] * 2

    @pytest.mark.asyncio
    async def test_a_session_revoked_after_the_handshake_is_refused(self) -> None:
        gate, session, grants = _gate()
        bound = await self._bound(gate)
        session.response = httpx.Response(401, json={})

        verdict = await gate.recheck(bound)

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 401, "UNAUTHORIZED")
        # 会话没有通过，不再查询实例授权；列表里只有握手时的那一次。
        assert len(grants.calls) == 1

    @pytest.mark.asyncio
    async def test_an_organization_left_after_the_handshake_is_refused(self) -> None:
        gate, session, _ = _gate()
        bound = await self._bound(gate, headers={"Authorization": "Bearer t", "X-Group-Id": "org-b", **_BOT})
        session.response = httpx.Response(200, json={"user_id": "u-alice", "orgs": [{"group_id": "org-a"}]})

        verdict = await gate.recheck(bound)

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 403, "GROUP_NOT_MEMBER")

    @pytest.mark.asyncio
    async def test_no_organization_at_the_handshake_means_nothing_to_confirm(self) -> None:
        gate, session, _ = _gate()
        bound = await self._bound(gate)
        session.response = httpx.Response(200, json={"user_id": "u-alice", "orgs": []})

        assert (await gate.recheck(bound)).allowed is True

    @pytest.mark.asyncio
    async def test_the_placeholder_organization_is_confirmed_like_any_other(self) -> None:
        gate, _, _ = _gate(_SessionService(httpx.Response(200, json=_NO_ORGANIZATION)))
        bound = await self._bound(gate, headers={"Authorization": "Bearer t", "X-Group-Id": "__none__", **_BOT})

        assert (await gate.recheck(bound)).allowed is True

    @pytest.mark.asyncio
    async def test_the_placeholder_organization_is_refused_once_the_user_joins_one(self) -> None:
        gate, session, _ = _gate(_SessionService(httpx.Response(200, json=_NO_ORGANIZATION)))
        bound = await self._bound(gate, headers={"Authorization": "Bearer t", "X-Group-Id": "__none__", **_BOT})
        session.response = httpx.Response(200, json={"user_id": "u-alice", "orgs": [{"group_id": "org-a"}]})

        verdict = await gate.recheck(bound)

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 403, "GROUP_NOT_MEMBER")

    @pytest.mark.asyncio
    async def test_a_different_user_for_the_same_credential_is_refused(self) -> None:
        gate, session, _ = _gate()
        bound = await self._bound(gate)
        session.response = httpx.Response(200, json={"user_id": "u-bob", "orgs": []})

        verdict = await gate.recheck(bound)

        assert (verdict.allowed, verdict.status) == (False, 401)

    @pytest.mark.asyncio
    async def test_instance_admission_removed_after_the_handshake_is_refused(self) -> None:
        gate, _, grants = _gate()
        bound = await self._bound(gate)
        grants.rows = []

        verdict = await gate.recheck(bound)

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 403, "INSTANCE_NOT_ADMITTED")

    @pytest.mark.asyncio
    async def test_the_bot_of_the_handshake_is_not_checked_again(self) -> None:
        gate, _, _ = _gate()
        bound = await self._bound(gate)

        # 握手时带了 bot_id，复核时没有可以再核对它的输入；连接照常通过。
        assert bound.scope["bot_id"] == "bot-1"
        assert (await gate.recheck(bound)).allowed is True

    @pytest.mark.asyncio
    async def test_an_unavailable_identity_center_is_not_a_rejection(self) -> None:
        gate, session, _ = _gate()
        bound = await self._bound(gate)
        session.response = httpx.ConnectError("down")

        verdict = await gate.recheck(bound)

        assert (verdict.allowed, verdict.status, verdict.code) == (False, 503, "SERVICE_UNAVAILABLE")

    @pytest.mark.asyncio
    async def test_unavailable_grant_data_is_not_a_rejection(self) -> None:
        gate, _, grants = _gate()
        bound = await self._bound(gate)
        grants.error = GrantsUnavailable("OperationalError")

        verdict = await gate.recheck(bound)

        assert (verdict.allowed, verdict.status) == (False, 503)

    @pytest.mark.asyncio
    async def test_an_unexpected_failure_never_passes_the_message(self) -> None:
        gate, _, grants = _gate()
        bound = await self._bound(gate)

        async def _crash(user_id, org_ids):
            raise RuntimeError("unexpected")

        grants.active_grants = _crash
        verdict = await gate.recheck(bound)

        assert (verdict.allowed, verdict.status) == (False, 503)

    @pytest.mark.asyncio
    async def test_a_connection_without_a_stored_credential_is_refused(self) -> None:
        gate, session, _ = _gate()
        bound = await self._bound(gate)
        extensions = dict(bound.extensions)
        extensions.pop(CREDENTIAL_KEY)

        verdict = await gate.recheck(IdentityContract(user_id=bound.user_id, scope=bound.scope, extensions=extensions))

        assert (verdict.allowed, verdict.status) == (False, 401)
        assert len(session.calls) == 1


class TestMultiValues:
    def test_mapping_and_multi_value_containers(self) -> None:
        assert multi_values({"bot_id": ["a", "b"]}, "bot_id") == ["a", "b"]
        assert multi_values({"bot_id": "a"}, "bot_id") == ["a"]
        assert multi_values(QueryParams("bot_id=a&bot_id=b"), "bot_id") == ["a", "b"]
        assert multi_values(None, "bot_id") == []
        assert multi_values("bot_id=a", "bot_id") == []


class TestLogLines:
    """决策日志不写凭据和用户标识，全局脱敏不会抹掉整行。"""

    def test_field_names_avoid_the_masked_keys(self) -> None:
        import inspect

        source = inspect.getsource(gate_module.UserPlaneGate._finish)
        for word in ("token", "authorization", "user_id"):
            assert word not in source.lower()
