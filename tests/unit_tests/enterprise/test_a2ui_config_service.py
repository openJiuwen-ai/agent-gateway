# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved

"""a2ui_template 开关校验与建模默认值。"""

from __future__ import annotations

import pytest

pytest.importorskip("e2a")

from agent_gateway.enterprise.config.manager_config.core.template.a2ui_template import (
    _build_row_from_template,
    _merge_switches_for_create,
)
from agent_gateway.enterprise.config.manager_config.schemas.a2ui_fields import (
    DEFAULT_A2UI_SWITCHES,
    normalize_a2ui_protocol_version,
    normalize_a2ui_switches,
    validate_a2ui_data,
)


def test_merge_switches_for_create_defaults() -> None:
    switches = _merge_switches_for_create({})
    assert switches == DEFAULT_A2UI_SWITCHES


def test_merge_switches_for_create_overrides() -> None:
    switches = _merge_switches_for_create({"a2ui_enabled": True})
    assert switches["a2ui_enabled"] is True
    assert switches["stream_validation_enabled"] is True
    assert switches["dev_smoke_tools_enabled"] is False


def test_merge_switches_rejects_non_bool() -> None:
    with pytest.raises(ValueError, match="a2ui_enabled"):
        _merge_switches_for_create({"a2ui_enabled": "yes"})


def test_normalize_switches_partial_update_only_validates_provided() -> None:
    out = normalize_a2ui_switches({"dev_smoke_tools_enabled": True})
    assert out == {"dev_smoke_tools_enabled": True}


def test_protocol_version_defaults_and_rejects_unknown() -> None:
    assert normalize_a2ui_protocol_version(None) == "0.8"
    assert normalize_a2ui_protocol_version(" 0.8 ") == "0.8"
    with pytest.raises(ValueError, match="protocol_version"):
        normalize_a2ui_protocol_version("0.9")


def test_validate_a2ui_data() -> None:
    assert validate_a2ui_data(None) is None
    assert validate_a2ui_data({}) == {}
    with pytest.raises(ValueError, match="data must be"):
        validate_a2ui_data([])


def test_build_row_from_template_applies_defaults_and_data() -> None:
    row = _build_row_from_template(
        {
            "template_id": " a2ui-1 ",
            "template_name": " 界面配方 ",
            "a2ui_enabled": True,
            "data": {"extra_flag": True},
        },
        now="2026-01-01T00:00:00Z",
    )
    assert row["template_id"] == "a2ui-1"
    assert row["template_name"] == "界面配方"
    assert row["enabled"] is True
    assert row["a2ui_enabled"] is True
    assert row["protocol_version"] == "0.8"
    assert row["stream_validation_enabled"] is True
    assert row["dev_smoke_tools_enabled"] is False
    assert row["data"] == {"extra_flag": True}
