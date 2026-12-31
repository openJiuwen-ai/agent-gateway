"""Unit tests verifying agent-gateway enforces the E12/E13 control-plane boundary."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.web import invoke as web_invoke


@pytest.mark.parametrize(
    "method",
    [
        "skills.import_upload",
        "skills.upload.stage",
        "skills.upload.finalize",
        "skills.marketplace.list",
        "skills.marketplace.add",
        "skills.list_page",
        "skills.source.providers",
        "skills.source.search",
        "skills.source.install",
        "skills.online_search.search",
        "skills.online_search.install",
        "skills.install",
        "skills.uninstall",
        "skills.uninstall_batch",
        "skills.update",
        "skills.updates.check",
        "agent_templates.install",
        "agent_templates.uninstall",
        "agent_groups.install",
        "agent_groups.uninstall",
        "mcp.sources.providers",
        "mcp.install",
        "mcp.uninstall",
        "plugin_packages.install",
        "plugin_packages.uninstall",
        "assets.publish.submit",
    ],
)
def test_gateway_blocks_asset_marketplace_rpcs_when_control_plane_enforced(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    monkeypatch.setattr(web_invoke, "is_enterprise", lambda: True)
    monkeypatch.setenv("GATEWAY_WORKSPACE_ASSETS_CONTROL_PLANE", "true")

    denial = web_invoke.enterprise_workspace_assets_control_plane_denial(method)
    assert denial is not None
    message, code = denial
    assert code == "CONTROL_PLANE_REQUIRED"
    assert "/manager-api/v1/workspace-assets/" in message


@pytest.mark.parametrize("method", ["chat.send", "session.list", "mcp.connect", "skills.files.get"])
def test_gateway_allows_execution_plane_rpcs_when_control_plane_enforced(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    monkeypatch.setattr(web_invoke, "is_enterprise", lambda: True)
    monkeypatch.setenv("GATEWAY_WORKSPACE_ASSETS_CONTROL_PLANE", "true")

    assert web_invoke.enterprise_workspace_assets_control_plane_denial(method) is None


def test_gateway_does_not_block_in_personal_edition(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web_invoke, "is_enterprise", lambda: False)
    monkeypatch.setenv("GATEWAY_WORKSPACE_ASSETS_CONTROL_PLANE", "true")

    assert web_invoke.enterprise_workspace_assets_control_plane_denial("skills.import_upload") is None


@pytest.mark.asyncio
async def test_dispatch_web_request_short_circuits_with_control_plane_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(web_invoke, "is_enterprise", lambda: True)
    monkeypatch.setenv("GATEWAY_WORKSPACE_ASSETS_CONTROL_PLANE", "true")

    channel = SimpleNamespace(
        _revocation_gate=None,
        send_response=AsyncMock(),
        _method_handlers={},
        _local_only_methods=(),
        _on_message_cb=AsyncMock(),
    )
    msg = SimpleNamespace(metadata={})

    await web_invoke.dispatch_web_request(
        channel,
        method="skills.import_upload",
        params={"path": "uploads/a.zip"},
        request_id="req-1",
        outbound=SimpleNamespace(),
        session_id="sess-1",
        user_message=msg,
    )

    channel.send_response.assert_awaited_once()
    args, kwargs = channel.send_response.await_args
    assert kwargs["ok"] is False
    assert kwargs["code"] == "CONTROL_PLANE_REQUIRED"
    channel._on_message_cb.assert_not_awaited()
