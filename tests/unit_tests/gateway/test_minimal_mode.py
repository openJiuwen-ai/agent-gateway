# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Minimal routing is independent of legacy modes and Web composition."""

from __future__ import annotations

import pytest

from agent_gateway.common.mode_matrix import (
    resolve_new_canonical_mode,
    resolve_request_mode,
    supports_single_agent_permission_profile,
)


def _legacy_resolver(mode, *, work_mode=None):
    pytest.fail(f"minimal must not be remapped by the legacy resolver: {mode}, {work_mode}")


@pytest.mark.parametrize("work_mode", [None, "work", "code"])
@pytest.mark.parametrize("plan_mode", [False, True])
def test_minimal_request_keeps_its_profile(work_mode, plan_mode):
    resolved = resolve_request_mode(
        {"mode": "minimal", "work_mode": work_mode, "plan_mode": plan_mode},
        _legacy_resolver,
    )

    assert resolved.manager_mode == "minimal"
    assert resolved.canonical_mode == "minimal"
    assert resolved.normal_mode == "minimal"
    assert resolved.sub_mode is None
    assert resolved.profile == "minimal"
    assert resolved.work_mode == work_mode
    assert resolved.is_plan is False
    assert resolved.is_team is False
    assert resolved.is_code_profile is False
    assert resolved.from_web_composition is False


def test_minimal_request_keeps_mode_with_session_work_mode_override():
    resolved = resolve_request_mode(
        {"mode": "minimal", "work_mode": "work", "plan_mode": True},
        _legacy_resolver,
        work_mode="code",
    )

    assert resolved.work_mode == "code"
    assert resolved.canonical_mode == "minimal"
    assert resolved.profile == "minimal"
    assert resolved.is_plan is False
    assert resolved.is_code_profile is False


@pytest.mark.parametrize("mode", ["minimal", " MINIMAL "])
def test_minimal_canonical_mode_resolves_without_a_sub_mode(mode):
    assert resolve_new_canonical_mode(mode) == ("minimal", None, "minimal")


@pytest.mark.parametrize("work_mode", [None, "work", "code"])
def test_minimal_supports_single_agent_permission_profile(work_mode):
    for sub_mode in (None, ""):
        assert supports_single_agent_permission_profile("minimal", sub_mode, work_mode=work_mode)


@pytest.mark.parametrize("sub_mode", ["normal", "plan", "team"])
def test_minimal_permission_profile_rejects_sub_modes(sub_mode):
    assert not supports_single_agent_permission_profile("minimal", sub_mode)


def test_minimal_permission_profile_rejects_unknown_work_mode():
    assert not supports_single_agent_permission_profile("minimal", work_mode="unknown")
