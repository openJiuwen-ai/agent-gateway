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


# ---------------------------------------------------------------------------
# swarmflow 欢迎页门禁：按连接身份命中条件策略（issue #8769）
#
# 企业版 config.get 走 Gateway 本地 handler（不到 AgentServer 的 ConfigAdapter
# overlay），门禁必须用握手核对的连接身份（ws._web_routing scope，含
# user_id/group_id/bot_id 全三元组，对应管理面匹配维度）解析
# team_swarmflow_policy——空身份只命中无条件策略，条件策略（如
# user_id in ('test')）会把命名主体（用户/群组/集群 agent）的开关
# fail-closed 藏掉。带 bot_id 的用例须桩掉模板槽位查库（a2ui/recommendation
# overlay 会按 bot_id 查库）。
# ---------------------------------------------------------------------------


def _stub_resolve_swarmflow(monkeypatch, *, match=None):
    """桩到解析入口：记录传入身份三元组，match(identity)->bool 命中时回 allowed 策略。"""
    import agent_gateway.enterprise.team.swarmflow_policy as policy_module

    seen = []

    def _resolve(identity):
        triple = (
            str(getattr(identity, "user_id", "") or ""),
            str(getattr(identity, "group_id", "") or ""),
            str(getattr(identity, "bot_id", "") or ""),
        )
        seen.append(triple)
        if match is not None and match(triple):
            return {"allowed": True, "default_enabled": True}
        return None

    monkeypatch.setattr(policy_module, "resolve_swarmflow", _resolve)
    return seen


def _stub_slot_template_rows(monkeypatch) -> None:
    """槽位模板查库桩成空集：a2ui/recommendation overlay fail-closed 短路，不碰真库。"""
    from agent_gateway.enterprise.config.effective import db_queries

    monkeypatch.setattr(db_queries, "list_records", AsyncMock(return_value=[]))


@pytest.mark.asyncio
async def test_enterprise_swarmflow_gate_hits_conditional_policy_for_connection_user(
    monkeypatch,
):
    """连接身份 test 命中 user_id 维度策略：allowed/default 均放行，三元组完整传入。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    seen = _stub_resolve_swarmflow(monkeypatch, match=lambda t: t[0] == "test")
    ws = SimpleNamespace(_web_routing={"user_id": "test", "group_id": "g1"})
    payload = await _read_panel(monkeypatch, {}, ws=ws)
    assert seen == [("test", "g1", "")]
    assert payload["swarmflow_allowed"] == "true"
    assert payload["swarmflow_default_enabled"] == "true"


@pytest.mark.asyncio
async def test_enterprise_swarmflow_gate_matches_group_dimension(monkeypatch):
    """群组维度：策略按 group_id 命中，user_id 不同也放行。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    _stub_resolve_swarmflow(monkeypatch, match=lambda t: t[1] == "org1")
    ws = SimpleNamespace(_web_routing={"user_id": "other", "group_id": "org1"})
    payload = await _read_panel(monkeypatch, {}, ws=ws)
    assert payload["swarmflow_allowed"] == "true"


@pytest.mark.asyncio
async def test_enterprise_swarmflow_gate_matches_bot_dimension(monkeypatch):
    """集群 agent 维度：策略按 bot_id 命中（bot 维度策略只在 bot 维连接上生效）。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    _stub_resolve_swarmflow(monkeypatch, match=lambda t: t[2] == "bot-9")
    _stub_slot_template_rows(monkeypatch)
    ws = SimpleNamespace(_web_routing={"user_id": "u1", "bot_id": "bot-9"})
    payload = await _read_panel(monkeypatch, {}, ws=ws)
    assert payload["swarmflow_allowed"] == "true"


@pytest.mark.asyncio
async def test_enterprise_swarmflow_gate_denies_subject_outside_conditional_policy(monkeypatch):
    """策略未命中的主体 fail-closed：allowed=false 且不下发 default 键。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    _stub_resolve_swarmflow(monkeypatch, match=lambda t: t[0] == "test")
    ws = SimpleNamespace(_web_routing={"user_id": "other"})
    payload = await _read_panel(monkeypatch, {}, ws=ws)
    assert payload["swarmflow_allowed"] == "false"
    assert "swarmflow_default_enabled" not in payload


@pytest.mark.asyncio
async def test_enterprise_swarmflow_gate_degrades_to_empty_identity_without_scope(monkeypatch):
    """连接无 _web_routing（身份未核对）时退回空身份：仅无条件策略语义。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    seen = _stub_resolve_swarmflow(monkeypatch, match=lambda t: t == ("", "", ""))
    payload = await _read_panel(monkeypatch, {}, ws=object())
    assert seen == [("", "", "")]
    assert payload["swarmflow_allowed"] == "true"
