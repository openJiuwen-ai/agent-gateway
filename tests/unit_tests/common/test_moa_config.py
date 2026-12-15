# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import pytest

from agent_gateway.common.moa_config import (
    DEFAULT_MOA_INTERVAL,
    build_moa_config_from_frontend,
    flatten_moa_for_config_panel,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", "1"),
        ("0007", "0007"),
        (" 12 ", "12"),
        (7, "7"),
    ],
)
def test_flatten_moa_accepts_positive_integer_text(value, expected) -> None:
    raw = {"experimental": {"multi_model_collaboration": {"verifier_interval": value}}}

    assert flatten_moa_for_config_panel(raw)["moa_verifier_interval"] == expected


@pytest.mark.parametrize("value", ["0", "00", "", "-1", "1.0", True, None, {}])
def test_flatten_moa_defaults_invalid_interval(value) -> None:
    raw = {"experimental": {"multi_model_collaboration": {"verifier_interval": value}}}

    assert flatten_moa_for_config_panel(raw)["moa_verifier_interval"] == str(
        DEFAULT_MOA_INTERVAL
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", 1),
        ("0007", 7),
        (" 12 ", 12),
        (7, 7),
    ],
)
def test_build_moa_accepts_positive_integer_text(value, expected) -> None:
    candidate = build_moa_config_from_frontend(
        {"moa_verifier_interval": value},
        {"experimental": {}},
    )

    assert candidate["multi_model_collaboration"]["verifier_interval"] == expected


@pytest.mark.parametrize("value", ["0", "00", "", "-1", "1.0", True, None, {}])
def test_build_moa_rejects_invalid_interval(value) -> None:
    with pytest.raises(ValueError, match="moa_verifier_interval must be a positive integer"):
        build_moa_config_from_frontend(
            {"moa_verifier_interval": value},
            {"experimental": {}},
        )
