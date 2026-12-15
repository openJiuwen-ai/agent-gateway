# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved

"""Switch/validation contracts shared by the enterprise template services."""

from __future__ import annotations

import pytest

pytest.importorskip("e2a")

from agent_gateway.enterprise.config.manager_config.core.template.a2ui_template import (
    _merge_switches_for_create as merge_a2ui,
)
from agent_gateway.enterprise.config.manager_config.core.template.advanced_config_template import (
    _merge_switches_for_create as merge_advanced,
)
from agent_gateway.enterprise.config.manager_config.core.template.recommendation_template import (
    _merge_switches_for_create as merge_recommendation,
)
from agent_gateway.enterprise.config.manager_config.schemas.a2ui_fields import (
    DEFAULT_A2UI_SWITCHES,
    normalize_a2ui_switches,
    validate_a2ui_data,
)
from agent_gateway.enterprise.config.manager_config.schemas.advanced_config_fields import (
    DEFAULT_ADVANCED_CONFIG_SWITCHES,
    normalize_advanced_config_switches,
    validate_advanced_config_data,
)
from agent_gateway.enterprise.config.manager_config.schemas.recommendation_fields import (
    DEFAULT_RECOMMENDATION_SWITCHES,
    normalize_recommendation_switches,
    validate_recommendation_data,
)


TEMPLATE_CASES = [
    pytest.param(
        {
            "merge": merge_a2ui,
            "defaults": DEFAULT_A2UI_SWITCHES,
            "override": {"a2ui_enabled": True},
            "override_checks": {
                "a2ui_enabled": True,
                "stream_validation_enabled": True,
                "dev_smoke_tools_enabled": False,
            },
            "normalize": normalize_a2ui_switches,
            "partial": {"dev_smoke_tools_enabled": True},
            "validate": validate_a2ui_data,
        },
        id="a2ui",
    ),
    pytest.param(
        {
            "merge": merge_advanced,
            "defaults": DEFAULT_ADVANCED_CONFIG_SWITCHES,
            "override": {"a4p_enabled": True},
            "override_checks": {
                "a4p_enabled": True,
                "progressive_tool_enabled": True,
            },
            "normalize": normalize_advanced_config_switches,
            "partial": {"a4p_enabled": False},
            "validate": validate_advanced_config_data,
        },
        id="advanced-config",
    ),
    pytest.param(
        {
            "merge": merge_recommendation,
            "defaults": DEFAULT_RECOMMENDATION_SWITCHES,
            "override": {"topic_enabled": True},
            "override_checks": {
                "topic_enabled": True,
                "prompt_enabled": True,
            },
            "normalize": normalize_recommendation_switches,
            "partial": {"prompt_enabled": False},
            "validate": validate_recommendation_data,
        },
        id="recommendation",
    ),
]


@pytest.mark.parametrize("case", TEMPLATE_CASES)
def test_merge_switches_for_create_defaults(case) -> None:
    assert case["merge"]({}) == case["defaults"]


@pytest.mark.parametrize("case", TEMPLATE_CASES)
def test_merge_switches_for_create_overrides(case) -> None:
    switches = case["merge"](case["override"])

    for key, expected in case["override_checks"].items():
        assert switches[key] is expected


@pytest.mark.parametrize("case", TEMPLATE_CASES)
def test_merge_switches_rejects_non_bool(case) -> None:
    field = next(iter(case["override"]))

    with pytest.raises(ValueError, match=field):
        case["merge"]({field: "yes"})


@pytest.mark.parametrize("case", TEMPLATE_CASES)
def test_normalize_switches_partial_update_only_validates_provided(case) -> None:
    assert case["normalize"](case["partial"]) == case["partial"]


@pytest.mark.parametrize("case", TEMPLATE_CASES)
def test_validate_data_is_null_or_object(case) -> None:
    assert case["validate"](None) is None
    assert case["validate"]({}) == {}
    with pytest.raises(ValueError, match="data must be"):
        case["validate"]([])
