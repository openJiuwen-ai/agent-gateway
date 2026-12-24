# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved

"""a2ui_template 开关校验与建模默认值。"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

pytest.importorskip("e2a")

from agent_gateway.enterprise.config.manager_config.core.template.a2ui_template import (
    _build_row_from_template,
    update_a2ui_template,
)
from agent_gateway.enterprise.config.manager_config.schemas.a2ui_fields import (
    normalize_a2ui_protocol_version,
)
from agent_gateway.enterprise.config.manager_config.schemas.template_schemas import (
    A2UITemplateUpdateRequest,
)


def test_protocol_version_defaults_and_rejects_unknown() -> None:
    assert normalize_a2ui_protocol_version(None) == "0.8"
    assert normalize_a2ui_protocol_version(" 0.8 ") == "0.8"
    with pytest.raises(ValueError, match="protocol_version"):
        normalize_a2ui_protocol_version("0.9")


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


def test_build_row_from_template_pins_internal_switches() -> None:
    row = _build_row_from_template(
        {
            "template_id": "a2ui-2",
            "template_name": "覆盖内部开关",
            "a2ui_enabled": True,
            "stream_validation_enabled": False,
            "dev_smoke_tools_enabled": True,
        },
        now="2026-01-01T00:00:00Z",
    )
    assert row["a2ui_enabled"] is True
    assert row["stream_validation_enabled"] is True
    assert row["dev_smoke_tools_enabled"] is False


@pytest.mark.asyncio
async def test_update_name_does_not_inject_internal_switches() -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "a2ui-1"}
    repo.update.return_value = {"template_id": "a2ui-1"}
    request = A2UITemplateUpdateRequest.model_validate({"template_name": "  renamed  "})

    await update_a2ui_template(repo, "a2ui-1", request)

    _match, updates = repo.update.await_args.args
    assert updates["template_name"] == "renamed"
    assert "stream_validation_enabled" not in updates
    assert "dev_smoke_tools_enabled" not in updates


@pytest.mark.asyncio
async def test_update_pins_internal_switches_when_present() -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "a2ui-1"}
    repo.update.return_value = {"template_id": "a2ui-1"}
    request = A2UITemplateUpdateRequest.model_validate(
        {
            "stream_validation_enabled": False,
            "dev_smoke_tools_enabled": True,
        }
    )

    await update_a2ui_template(repo, "a2ui-1", request)

    _match, updates = repo.update.await_args.args
    assert updates["stream_validation_enabled"] is True
    assert updates["dev_smoke_tools_enabled"] is False
