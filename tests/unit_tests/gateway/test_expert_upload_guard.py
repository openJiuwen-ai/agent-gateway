# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版专家包上传守卫。"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

import agent_gateway.enterprise as enterprise_pkg
from agent_gateway.enterprise.capabilities.experts import upload_guard
from agent_gateway.enterprise.capabilities.skill_upload import policy


@pytest.mark.asyncio
async def test_non_enterprise_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: False)
    denial = await upload_guard.enterprise_expert_upload_denial(
        method="assets.import",
        params={},
        authorization=None,
        cluster_id=None,
    )
    assert denial is None


@pytest.mark.asyncio
async def test_missing_kind_rejected_without_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    query = AsyncMock(return_value=True)
    monkeypatch.setattr(policy, "query_agent_context_flag", query)
    denial = await upload_guard.enterprise_expert_upload_denial(
        method="assets.import",
        params={"path": "/tmp/x.zip"},
        authorization="Bearer token",
        cluster_id="c1",
        agent_template_id="tpl",
    )
    assert denial is not None
    assert denial[1] == "ASSET_KIND_REQUIRED"
    query.assert_not_called()


@pytest.mark.asyncio
async def test_skill_kind_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    denial = await upload_guard.enterprise_expert_upload_denial(
        method="assets.import",
        params={"path": "/tmp/x.zip", "kind": "skill"},
        authorization="Bearer token",
        cluster_id="c1",
        agent_template_id="tpl",
    )
    assert denial is not None
    assert denial[1] == "ASSET_KIND_NOT_ALLOWED"


@pytest.mark.asyncio
async def test_flag_off_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    monkeypatch.setattr(policy, "query_agent_context_flag", AsyncMock(return_value=False))
    denial = await upload_guard.enterprise_expert_upload_denial(
        method="assets.stage_url",
        params={"url": "https://obs/x", "name": "a.zip"},
        authorization="Bearer token",
        cluster_id="c1",
        agent_template_id="tpl",
    )
    assert denial is not None
    assert denial[1] == "ASSET_UPLOAD_DISABLED"


@pytest.mark.asyncio
async def test_flag_on_allows_import(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    monkeypatch.setattr(policy, "query_agent_context_flag", AsyncMock(return_value=True))
    denial = await upload_guard.enterprise_expert_upload_denial(
        method="assets.import",
        params={"path": "/tmp/x.zip", "kind": "agent_template"},
        authorization="Bearer token",
        cluster_id="c1",
        agent_template_id="tpl",
    )
    assert denial is None


@pytest.mark.asyncio
async def test_missing_credentials_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    denial = await upload_guard.enterprise_expert_upload_denial(
        method="assets.stage_url",
        params={"url": "https://obs/x", "name": "a.zip"},
        authorization=None,
        cluster_id="c1",
        agent_template_id="tpl",
    )
    assert denial is not None
    assert denial[1] == "ASSET_UPLOAD_POLICY_UNAVAILABLE"


@pytest.mark.asyncio
async def test_manager_unauthorized_maps_to_asset_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)

    async def _boom(**kwargs):
        raise policy.SkillUploadPolicyError(policy.UNAUTHORIZED, "nope")

    monkeypatch.setattr(policy, "query_agent_context_flag", _boom)
    denial = await upload_guard.enterprise_expert_upload_denial(
        method="assets.import",
        params={"kind": "agent_group", "path": "/tmp/x.zip"},
        authorization="Bearer token",
        cluster_id="c1",
        agent_template_id="tpl",
    )
    assert denial is not None
    assert denial[1] == "ASSET_UPLOAD_UNAUTHORIZED"


async def _inject(metadata: dict | None, *, method: str = "assets.import") -> dict | None:
    return await upload_guard.inject_expert_upload_skill_flag(
        metadata,
        method=method,
        authorization="Bearer token",
        cluster_id="c1",
        agent_template_id="tpl",
    )


@pytest.mark.asyncio
async def test_skill_flag_overrides_client_value_when_query_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    query = AsyncMock(return_value=False)
    monkeypatch.setattr(policy, "query_agent_context_flag", query)
    metadata = await _inject({"allow_local_skill_upload": True, "keep": 1})
    assert metadata == {"allow_local_skill_upload": False, "keep": 1}
    assert query.await_args.kwargs["field"] == "allow_local_skill_upload"


@pytest.mark.asyncio
async def test_skill_flag_true_only_when_query_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    monkeypatch.setattr(policy, "query_agent_context_flag", AsyncMock(return_value=True))
    assert (await _inject(None))["allow_local_skill_upload"] is True

    monkeypatch.setattr(policy, "query_agent_context_flag", AsyncMock(return_value="yes"))
    assert (await _inject({}))["allow_local_skill_upload"] is False


@pytest.mark.asyncio
async def test_skill_flag_query_failure_stays_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)

    async def _boom(**kwargs):
        raise policy.SkillUploadPolicyError(policy.UNAUTHORIZED, "nope")

    monkeypatch.setattr(policy, "query_agent_context_flag", _boom)
    metadata = await _inject({"allow_local_skill_upload": True})
    assert metadata == {"allow_local_skill_upload": False}


@pytest.mark.asyncio
async def test_skill_flag_missing_credentials_stays_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    query = AsyncMock(return_value=True)
    monkeypatch.setattr(policy, "query_agent_context_flag", query)
    metadata = await upload_guard.inject_expert_upload_skill_flag(
        {"allow_local_skill_upload": True},
        method="assets.import",
        authorization=None,
        cluster_id="c1",
        agent_template_id="tpl",
    )
    assert metadata == {"allow_local_skill_upload": False}
    query.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enterprise", "method"),
    [(False, "assets.import"), (True, "assets.stage_url"), (True, "chat.send")],
)
async def test_skill_flag_untouched_outside_enterprise_import(
    monkeypatch: pytest.MonkeyPatch,
    enterprise: bool,
    method: str,
) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: enterprise)
    query = AsyncMock(return_value=True)
    monkeypatch.setattr(policy, "query_agent_context_flag", query)
    original = {"allow_local_skill_upload": True}
    metadata = await _inject(original, method=method)
    assert metadata is original
    assert metadata == {"allow_local_skill_upload": True}
    query.assert_not_called()
