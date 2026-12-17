# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""场景基线：当前场景判定、支持矩阵与负向门禁的确定性覆盖。

与被测脚本同目录，随工具一起维护；``testpaths = tests``，流水线默认不收集本文件。
"""

import sys
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from agent_gateway.channel_manager.catalog import ScenarioState, iter_descriptors

sys.path.insert(0, str(Path(__file__).resolve().parent))
import northbound_support_matrix as matrix_tool  # noqa: E402

Normalization = matrix_tool.Normalization
current_scenario = matrix_tool.current_scenario
restricted_families = matrix_tool.restricted_families
support_matrix = matrix_tool.support_matrix
support_of = matrix_tool.support_of

_IM_FAMILIES = {
    "feishu", "feishu_enterprise", "xiaoyi", "dingtalk", "welink",
    "telegram", "discord", "slack", "whatsapp", "wecom", "wechat",
}


def test_current_scenario_prefers_agentos_then_enterprise(monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    assert current_scenario() == "personal"

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    assert current_scenario() == "enterprise"

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    assert current_scenario() == "agentos"


def test_support_matrix_covers_catalog_for_every_scenario():
    families = [d.family for d in iter_descriptors()]
    for scenario in ("personal", "enterprise", "agentos"):
        matrix = support_matrix(scenario)
        assert [entry.family for entry in matrix] == families
        assert all(entry.scenario == scenario for entry in matrix)


def test_normalization_progress_matches_first_round_scope():
    for entry in support_matrix("personal"):
        if entry.family in {"web", "tui", "acp"}:
            assert entry.normalization is Normalization.NORMALIZED, entry.family
        elif entry.family in {"a2a", "ssh", "web_proxy"}:
            assert entry.normalization is Normalization.COMPAT, entry.family
        else:
            assert entry.normalization is Normalization.MANAGEMENT_ONLY, entry.family


def test_restricted_families_are_explicit_per_scenario():
    # AgentOS 多用户 IM 路由未完整实现；代理通道在个人/企业不启动；企业禁用普通 A2A。
    assert set(restricted_families("agentos")) == _IM_FAMILIES
    assert set(restricted_families("personal")) == {"ssh", "web_proxy"}
    assert set(restricted_families("enterprise")) == {"a2a", "ssh", "web_proxy"}
    assert all(entry.state is ScenarioState.RESTRICTED for entry in support_matrix("agentos")
               if entry.family in _IM_FAMILIES)


def test_support_view_is_read_only_and_unknown_inputs_are_rejected():
    entry = support_of("feishu_enterprise:cli_abc", "personal")
    assert entry is not None and entry.family == "feishu_enterprise"
    assert entry.supported is True
    with pytest.raises(FrozenInstanceError):
        entry.state = ScenarioState.CORE

    assert support_of("not_a_channel") is None
    with pytest.raises(ValueError):
        support_matrix("unknown-scenario")
