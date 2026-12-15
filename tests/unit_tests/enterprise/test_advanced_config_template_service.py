# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved

"""advanced_config_template 开关校验与建模默认值。"""

from __future__ import annotations

import pytest

pytest.importorskip("e2a")

from agent_gateway.enterprise.config.manager_config.core.template.advanced_config_template import (
    _build_row_from_template,
)


def test_build_row_from_template_applies_defaults_and_data() -> None:
    row = _build_row_from_template(
        {
            "template_id": " ac-1 ",
            "template_name": " 高级配置 ",
            "a4p_enabled": True,
            "data": {"k": 1},
        },
        now="2026-01-01T00:00:00Z",
    )
    assert row["template_id"] == "ac-1"
    assert row["template_name"] == "高级配置"
    assert row["a4p_enabled"] is True
    assert row["progressive_tool_optimize"] is False
    assert row["data"] == {"k": 1}
