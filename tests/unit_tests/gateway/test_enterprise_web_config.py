"""The standalone Gateway serves a public, read-only enterprise config view."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.common.config_panel import config_set_handlers


async def _read_panel(monkeypatch, config, *, ws=None):
    monkeypatch.setattr(config_set_handlers, "get_config_raw", lambda: config)
    channel = AsyncMock()
    outbound = ws if ws is not None else object()
    await config_set_handlers.config_get_handler(channel, outbound, "config-id")
    channel.send_response.assert_awaited_once()
    args = channel.send_response.await_args
    assert args.args == (outbound, "config-id")
    assert args.kwargs["ok"] is True
    return args.kwargs["payload"]


@pytest.mark.parametrize(
    "managed,platform,expected",
    [("1", "", "harmony"), ("0", " Harmony ", "harmony"), ("0", "Linux", "linux"), ("0", "", "default")],
)
async def test_panel_runtime_platform(monkeypatch, managed, platform, expected):
    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", managed)
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PLATFORM", platform)
    assert (await _read_panel(monkeypatch, {}))["runtime_platform"] == expected


@pytest.mark.asyncio
async def test_enterprise_config_disables_setup_guide_and_keeps_web_flags(monkeypatch):
    monkeypatch.setenv("API_KEY", "fixture-model-key")
    payload = await _read_panel(monkeypatch, {
        "setup_guide": {"enabled": True},
        "a2ui": {"enabled": True},
        "recommendation": {"topic_enabled": True, "prompt_enabled": False},
        "modes": {"team": {"jiuwen_team": {"dispatch_mode": " SCHEDULED "}}},
        "experimental": {
            "comfyui_workflow_enabled": "false",
            "multi_model_collaboration_enabled": True,
            "multi_model_collaboration": {
                "jev_enabled": True,
                "verifier_interval": 7,
                "jev_api_key": "fixture-moa-key",
            },
        },
    })
    assert payload["setup_guide_enabled"] == "false"
    assert payload["a2ui_enabled"] == "true"
    assert payload["topic_recommendation_enabled"] == "true"
    assert payload["prompt_suggestion_enabled"] == "false"
    assert payload["comfyui_workflow_enabled"] == "false"
    assert payload["team_scheduled_dispatch_enabled"] == "true"
    assert payload["multi_model_collaboration_enabled"] == "true"
    assert payload["moa_jev_enabled"] == "true"
    assert payload["moa_verifier_interval"] == "7"
    assert "api_key" not in payload
    assert "fixture-model-key" not in str(payload)
    assert "fixture-moa-key" not in str(payload)


@pytest.mark.asyncio
async def test_enterprise_recommendation_overlay_follows_template(monkeypatch):
    """有 bot 时推荐开关跟 recommendation_template，不跟 yaml。"""
    pytest.importorskip("e2a")

    monkeypatch.setattr(
        "agent_gateway.enterprise.is_enterprise",
        lambda: True,
        raising=False,
    )

    async def fake_list_records(table, filters=None):
        filters = filters or {}
        if table == "instance_agent_resource":
            return [{"resource_id": "bot-1", "ref_template_id": "agent-tpl", "enabled": True}]
        if table == "agent_template":
            return [{
                "template_id": "agent-tpl",
                "enabled": True,
                "template_ref": {"recommendation": ["rec-1"]},
            }]
        if table == "recommendation_template":
            return [{
                "template_id": "rec-1",
                "enabled": True,
                "topic_enabled": True,
                "prompt_enabled": False,
            }]
        if table == "a2ui_template":
            return []
        return []

    monkeypatch.setattr(
        "agent_gateway.enterprise.config.effective.db_queries.list_records",
        fake_list_records,
        raising=False,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.config.effective.schemas.normalize_template_ref",
        lambda raw: raw if isinstance(raw, dict) else {},
        raising=False,
    )

    ws = SimpleNamespace(_web_routing={"bot_id": "bot-1"})
    payload = await _read_panel(
        monkeypatch,
        {
            "recommendation": {"topic_enabled": False, "prompt_enabled": True},
            "a2ui": {"enabled": False},
        },
        ws=ws,
    )
    assert payload["topic_recommendation_enabled"] == "true"
    assert payload["prompt_suggestion_enabled"] == "false"


@pytest.mark.asyncio
async def test_enterprise_recommendation_overlay_fail_closed_without_template(
    monkeypatch,
):
    pytest.importorskip("e2a")

    monkeypatch.setattr(
        "agent_gateway.enterprise.is_enterprise",
        lambda: True,
        raising=False,
    )

    async def fake_list_records(table, filters=None):
        if table == "instance_agent_resource":
            return [{"resource_id": "bot-1", "ref_template_id": "agent-tpl", "enabled": True}]
        if table == "agent_template":
            return [{"template_id": "agent-tpl", "enabled": True, "template_ref": {}}]
        return []

    monkeypatch.setattr(
        "agent_gateway.enterprise.config.effective.db_queries.list_records",
        fake_list_records,
        raising=False,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.config.effective.schemas.normalize_template_ref",
        lambda raw: raw if isinstance(raw, dict) else {},
        raising=False,
    )

    ws = SimpleNamespace(_web_routing={"bot_id": "bot-1"})
    payload = await _read_panel(
        monkeypatch,
        {"recommendation": {"topic_enabled": True, "prompt_enabled": True}},
        ws=ws,
    )
    assert payload["topic_recommendation_enabled"] == "false"
    assert payload["prompt_suggestion_enabled"] == "false"


@pytest.mark.asyncio
@pytest.mark.parametrize("config", [None, [], {}])
async def test_enterprise_config_defaults_for_empty_or_non_mapping_config(monkeypatch, config):
    payload = await _read_panel(monkeypatch, config)
    assert payload["setup_guide_enabled"] == "false"
    assert payload["team_scheduled_dispatch_enabled"] == "false"
    assert payload["multi_model_collaboration_enabled"] == "false"
    assert payload["moa_verifier_interval"] == "3"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [{"api_key": "fixture-moa-key"}, "fixture-moa-key", 0])
async def test_enterprise_config_ignores_invalid_moa_interval(monkeypatch, value):
    payload = await _read_panel(monkeypatch, {
        "experimental": {"multi_model_collaboration": {"verifier_interval": value}},
    })
    assert payload["moa_verifier_interval"] == "3"
