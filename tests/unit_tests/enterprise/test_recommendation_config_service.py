# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved

"""recommendation_template 开关校验与建模默认值。"""

from __future__ import annotations

import pytest

pytest.importorskip("e2a")

from agent_gateway.enterprise.config.manager_config.core.template.recommendation_template import (
    _build_row_from_template,
    _merge_switches_for_create,
    update_recommendation_template,
)
from agent_gateway.enterprise.config.manager_config.schemas.recommendation_fields import (
    DEFAULT_RECOMMENDATION_SWITCHES,
    normalize_recommendation_model,
    normalize_recommendation_switches,
    validate_recommendation_data,
)
from agent_gateway.enterprise.config.manager_config.schemas.template_schemas import (
    RecommendationTemplateUpdateRequest,
)


def test_merge_switches_for_create_defaults() -> None:
    switches = _merge_switches_for_create({})
    assert switches == DEFAULT_RECOMMENDATION_SWITCHES


def test_merge_switches_for_create_overrides() -> None:
    switches = _merge_switches_for_create({"topic_enabled": True})
    assert switches["topic_enabled"] is True
    assert switches["prompt_enabled"] is True


def test_merge_switches_rejects_non_bool() -> None:
    with pytest.raises(ValueError, match="topic_enabled"):
        _merge_switches_for_create({"topic_enabled": "yes"})


def test_normalize_switches_partial_update_only_validates_provided() -> None:
    out = normalize_recommendation_switches({"prompt_enabled": False})
    assert out == {"prompt_enabled": False}


def test_normalize_recommendation_model() -> None:
    assert normalize_recommendation_model(None) == ""
    assert normalize_recommendation_model("  model-a ") == "model-a"
    with pytest.raises(ValueError, match="model must be a string"):
        normalize_recommendation_model({"model_id": "gpt", "api_key": "sk-secret"})
    with pytest.raises(ValueError, match="model must be a string"):
        normalize_recommendation_model(1)
    with pytest.raises(ValueError, match="model must be at most"):
        normalize_recommendation_model("x" * 129)


def test_validate_recommendation_data() -> None:
    assert validate_recommendation_data(None) is None
    assert validate_recommendation_data({}) == {}
    with pytest.raises(ValueError, match="data must be"):
        validate_recommendation_data([])


def test_build_row_from_template_applies_defaults_and_data() -> None:
    row = _build_row_from_template(
        {
            "template_id": " rec-1 ",
            "template_name": " 推荐配方 ",
            "topic_enabled": True,
            "model": " llm-small ",
            "data": {"extra": True},
        },
        now="2026-01-01T00:00:00Z",
    )
    assert row["template_id"] == "rec-1"
    assert row["template_name"] == "推荐配方"
    assert row["enabled"] is True
    assert row["topic_enabled"] is True
    assert row["prompt_enabled"] is True
    assert row["model"] == "llm-small"
    assert row["data"] == {"extra": True}


@pytest.mark.asyncio
async def test_update_rejects_blank_template_name() -> None:
    """update 与 create 一致：template_name 去空白后不能为空。"""
    existing = {"template_id": "rec-1", "template_name": "旧名"}
    blank = RecommendationTemplateUpdateRequest.model_validate(
        {"template_name": "   "}
    )
    with pytest.raises(ValueError, match="non-empty template_name"):
        await update_recommendation_template(
            repo=None,  # type: ignore[arg-type]
            template_id="rec-1",
            request=blank,
            existing=existing,
        )

    class _NullNameRequest:
        def model_dump(self, *, exclude_unset: bool = True) -> dict:
            return {"template_name": None}

    with pytest.raises(ValueError, match="non-empty template_name"):
        await update_recommendation_template(
            repo=None,  # type: ignore[arg-type]
            template_id="rec-1",
            request=_NullNameRequest(),  # type: ignore[arg-type]
            existing=existing,
        )