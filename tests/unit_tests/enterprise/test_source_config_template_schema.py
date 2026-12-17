# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""source_entry 校验：allow_insecure_http / verify_ssl 边界。"""

from __future__ import annotations

import pytest

from agent_gateway.enterprise.config.manager_config.schemas.template_schemas import (
    validate_source_entry,
)


def _entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "source_id": "src-1",
        "provider_type": "swarmskillhub",
    }
    entry.update(overrides)
    return entry


@pytest.mark.parametrize("value", [True, False])
def test_validate_source_entry_accepts_bool_allow_insecure_http(value: bool) -> None:
    normalized = validate_source_entry(_entry(allow_insecure_http=value))
    assert normalized["allow_insecure_http"] is value


@pytest.mark.parametrize("value", ["true", "false", 0, 1, "0", "1"])
def test_validate_source_entry_rejects_non_bool_allow_insecure_http(value: object) -> None:
    with pytest.raises(ValueError, match="allow_insecure_http must be a boolean"):
        validate_source_entry(_entry(allow_insecure_http=value))


def test_validate_source_entry_skips_missing_allow_insecure_http() -> None:
    normalized = validate_source_entry(_entry())
    assert "allow_insecure_http" not in normalized


def test_validate_source_entry_skips_none_allow_insecure_http() -> None:
    normalized = validate_source_entry(_entry(allow_insecure_http=None))
    assert normalized["allow_insecure_http"] is None


def test_validate_source_entry_coerces_verify_ssl() -> None:
    normalized = validate_source_entry(_entry(verify_ssl=1))
    assert normalized["verify_ssl"] is True
    normalized = validate_source_entry(_entry(verify_ssl=0))
    assert normalized["verify_ssl"] is False
