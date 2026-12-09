# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""实例准入判定：固定输入与 user-backend 的规则逐项对应，并带一份参照实现做全量比对。"""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from agent_gateway.enterprise.user_plane_auth.grants import (
    GrantRow,
    GrantsUnavailable,
)
from agent_gateway.enterprise.user_plane_auth.instance_admission import (
    InstanceAdmissionAuthorizer,
    admitted,
    enabled_flag,
    grant_is_active,
)
from agent_gateway.enterprise.user_plane_auth.identity_center import NO_ORGANIZATION
from agent_gateway.enterprise.user_plane_auth.platform_session_authenticator import GROUPS_KEY
from agent_gateway.extensions.auth.authorization import AuthorizationRequest, Outcome
from agent_gateway.extensions.auth.identity import IdentityContract, IdentitySource

_NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
_LATER = _NOW + timedelta(days=1)
_EARLIER = _NOW - timedelta(days=1)


def _row(policy="allow", enabled=True, expires_at=None, subject=("user", "u-alice")):
    return GrantRow(
        subject_type=subject[0], subject_id=subject[1], login_policy=policy, enabled=enabled, expires_at=expires_at
    )


class TestAdmitted:

    def test_no_grant_is_not_admitted(self):
        assert admitted([], _NOW) is False

    def test_one_active_allow_grant_is_admitted(self):
        assert admitted([_row()], _NOW) is True

    def test_org_grant_admits_the_member(self):
        assert admitted([_row(subject=("org", "org-a"))], _NOW) is True

    @pytest.mark.parametrize("row", [_row(expires_at=_EARLIER), _row(enabled=False), _row(enabled=0)])
    def test_inactive_rows_do_not_admit(self, row):
        assert admitted([row], _NOW) is False

    def test_expiring_later_still_admits(self):
        assert admitted([_row(expires_at=_LATER)], _NOW) is True

    def test_deny_wins_over_allow_even_across_subjects(self):
        """用户的允许行不能抵消其组织的拒绝行：拒绝优先"""
        rows = [_row(subject=("user", "u-alice")), _row(policy="deny", subject=("org", "org-a"))]
        assert admitted(rows, _NOW) is False

    def test_expired_deny_row_no_longer_denies(self):
        rows = [_row(subject=("user", "u-alice")), _row(policy="deny", expires_at=_EARLIER)]
        assert admitted(rows, _NOW) is True

    def test_policy_is_case_insensitive_and_trimmed(self):
        assert admitted([_row(policy=" DENY ")], _NOW) is False
        assert admitted([_row(policy="Allow")], _NOW) is True

    def test_disabled_deny_row_is_ignored(self):
        rows = [_row(), _row(policy="deny", enabled=False)]
        assert admitted(rows, _NOW) is True


class TestActiveRow:

    @pytest.mark.parametrize("enabled", [1, True, "1"])
    def test_enabled_as_stored_by_each_database(self, enabled):
        assert grant_is_active(_row(enabled=enabled), _NOW) is True

    @pytest.mark.parametrize("enabled", [0, False, None])
    def test_disabled_as_stored_by_each_database(self, enabled):
        assert grant_is_active(_row(enabled=enabled), _NOW) is False

    def test_expiry_string_without_zone_is_utc(self):
        naive_utc = _LATER.replace(tzinfo=None).isoformat()
        assert grant_is_active(_row(expires_at=naive_utc), _NOW) is True
        assert grant_is_active(_row(expires_at=_EARLIER.replace(tzinfo=None).isoformat()), _NOW) is False

    def test_expiry_string_with_z_suffix(self):
        assert grant_is_active(_row(expires_at=_LATER.isoformat().replace("+00:00", "Z")), _NOW) is True

    def test_unreadable_expiry_is_not_active(self):
        assert grant_is_active(_row(expires_at="tomorrow"), _NOW) is False

    def test_naive_datetime_is_treated_as_utc(self):
        assert grant_is_active(_row(expires_at=_LATER.replace(tzinfo=None)), _NOW) is True


def _reference(rows, now):
    """user-backend ``_active`` 加 ``resolve`` 的算法：允许集合减去拒绝集合。"""
    allowed: set[str] = set()
    denied: set[str] = set()
    for row in rows:
        if not row.enabled:
            continue
        expires = row.expires_at
        if expires is not None:
            if isinstance(expires, str):
                expires = datetime.fromisoformat(expires.replace("Z", "+00:00"))
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires <= now:
                continue
        policy = (row.login_policy or "allow").strip().lower()
        (denied if policy == "deny" else allowed).add("instance")
    return bool(allowed - denied)


class TestAgainstReference:

    @pytest.mark.parametrize(
        "policy,enabled,expires_at",
        itertools.product(
            ["allow", "deny", None],
            [True, False],
            [None, _EARLIER, _LATER],
        ),
    )
    def test_single_row(self, policy, enabled, expires_at):
        row = SimpleNamespace(login_policy=policy, enabled=enabled, expires_at=expires_at)
        grant = GrantRow("user", "u-alice", policy, enabled, expires_at)
        assert admitted([grant], _NOW) is _reference([row], _NOW)

    def test_two_rows_all_combinations(self):
        rows = [
            SimpleNamespace(login_policy=policy, enabled=True, expires_at=None)
            for policy in ("allow", "deny")
        ]
        for first, second in itertools.product(rows, repeat=2):
            grants = [GrantRow("user", "u-a", r.login_policy, r.enabled, r.expires_at) for r in (first, second)]
            assert admitted(grants, _NOW) is _reference([first, second], _NOW)


class _Source:
    def __init__(self, rows=None, error=None) -> None:
        self.rows = rows or []
        self.error = error
        self.calls: list[tuple[str, list[str]]] = []

    async def active_grants(self, user_id, org_ids):
        self.calls.append((user_id, list(org_ids)))
        if self.error is not None:
            raise self.error
        return self.rows


def _request(groups=None):
    return AuthorizationRequest(
        principal=IdentityContract(
            user_id="u-alice",
            identity_source=IdentitySource.VERIFIED,
            extensions={GROUPS_KEY: groups if groups is not None else {"org-a": "A"}},
        ),
        operation="instance.access",
    )


class TestAuthorizer:

    @pytest.mark.asyncio
    async def test_admitted(self):
        source = _Source([_row()])
        decision = await InstanceAdmissionAuthorizer(source).evaluate(_request())
        assert decision.outcome is Outcome.ALLOW
        assert source.calls == [("u-alice", ["org-a"])]

    @pytest.mark.asyncio
    async def test_the_placeholder_organization_is_not_used_for_grants(self):
        """无组织用户的组织列表只有占位组织；实例授权不按它查询。"""
        source = _Source([_row()])
        decision = await InstanceAdmissionAuthorizer(source).evaluate(
            _request(groups={NO_ORGANIZATION: "无组织"})
        )

        assert decision.outcome is Outcome.ALLOW
        assert source.calls == [("u-alice", [])]

    @pytest.mark.asyncio
    async def test_non_mapping_organizations_are_not_iterated(self):
        """组织元数据不是映射时按空组织列表处理，不能逐字符查询。"""
        source = _Source([_row()])
        decision = await InstanceAdmissionAuthorizer(source).evaluate(_request(groups="org-a"))

        assert decision.outcome is Outcome.ALLOW
        assert source.calls == [("u-alice", [])]

    @pytest.mark.asyncio
    async def test_not_admitted_keeps_the_user_backend_message(self):
        decision = await InstanceAdmissionAuthorizer(_Source([])).evaluate(_request())
        assert decision.outcome is Outcome.DENY
        assert decision.legacy == ("Agent or instance not admitted", "FORBIDDEN")

    @pytest.mark.asyncio
    async def test_unavailable_data_is_an_error_not_a_denial(self):
        source = _Source(error=GrantsUnavailable("timeout"))
        decision = await InstanceAdmissionAuthorizer(source).evaluate(_request())
        assert decision.outcome is Outcome.ERROR
        assert decision.legacy == ("User access data unavailable", "SERVICE_UNAVAILABLE")

    @pytest.mark.asyncio
    async def test_missing_principal_is_denied_without_querying(self):
        source = _Source([_row()])
        decision = await InstanceAdmissionAuthorizer(source).evaluate(AuthorizationRequest())
        assert decision.outcome is Outcome.DENY
        assert source.calls == []


class TestEnabledFlag:
    """启用标记只认明确的启用值；其余取值不能让一行授权生效。"""

    @pytest.mark.parametrize("value", [1, True, "1"])
    def test_explicit_enabled_values(self, value):
        assert enabled_flag(value) is True

    @pytest.mark.parametrize("value", [0, False, "0", "false", "False", "", None, b"\x00", b"1", "yes", 2])
    def test_every_other_value_means_disabled(self, value):
        assert enabled_flag(value) is False

    @pytest.mark.parametrize("value", ["0", "false", b"\x00"])
    def test_a_disabled_grant_in_text_or_bytes_form_does_not_admit(self, value):
        assert grant_is_active(_row(enabled=value), _NOW) is False
        assert admitted([_row(enabled=value)], _NOW) is False
