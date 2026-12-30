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
@pytest.mark.parametrize("kind", ["agent-template", "Agent_Template", "agent-groups"])
async def test_non_canonical_kind_rejected(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    query = AsyncMock(return_value=True)
    monkeypatch.setattr(policy, "query_agent_context_flag", query)
    denial = await upload_guard.enterprise_expert_upload_denial(
        method="assets.import",
        params={"path": "/tmp/x.zip", "kind": kind},
        authorization="Bearer token",
        cluster_id="c1",
        agent_template_id="tpl",
    )
    assert denial is not None
    assert denial[1] == "ASSET_KIND_NOT_ALLOWED"
    query.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "expected"),
    [("agent_templates", "agent_template"), (" agent_groups ", "agent_group")],
)
async def test_allowed_kind_rewritten_to_canonical(
    monkeypatch: pytest.MonkeyPatch, kind: str, expected: str
) -> None:
    monkeypatch.setattr(enterprise_pkg, "is_enterprise", lambda: True)
    monkeypatch.setattr(policy, "query_agent_context_flag", AsyncMock(return_value=True))
    params = {"path": "/tmp/x.zip", "kind": kind}
    denial = await upload_guard.enterprise_expert_upload_denial(
        method="assets.import",
        params=params,
        authorization="Bearer token",
        cluster_id="c1",
        agent_template_id="tpl",
    )
    assert denial is None
    assert params["kind"] == expected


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
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (
            {"cookie": "openjiuwen_user_access_token=cookie-token; cluster_id=c1"},
            "Bearer cookie-token",
        ),
        (
            {
                "authorization": "Bearer header-token",
                "cookie": "openjiuwen_user_access_token=cookie-token; cluster_id=c1",
            },
            "Bearer header-token",
        ),
    ],
)
@pytest.mark.usefixtures("native_web_transport")
async def test_http_entry_uses_platform_credential(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str], expected: str
) -> None:
    from unittest.mock import MagicMock

    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web import web_http_dispatch
    from agent_gateway.channel_manager.web.web_connect import (
        WebChannel,
        WebChannelConfig,
    )

    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    captured = AsyncMock()
    monkeypatch.setattr(web_http_dispatch, "invoke_web_request", captured)
    monkeypatch.setattr(channel, "register_request_outbound", MagicMock())

    await web_http_dispatch.dispatch_http_request(
        channel,
        method="assets.import",
        params={"path": "/tmp/x.zip", "kind": "agent_template"},
        headers=headers,
        request_id="req-http",
    )

    kwargs = captured.await_args.kwargs
    assert kwargs["authorization"] == expected
    assert kwargs["cluster_id"] == "c1"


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
