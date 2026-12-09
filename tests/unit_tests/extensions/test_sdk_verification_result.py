# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from types import MappingProxyType

import pytest

from agent_gateway.extensions.sdk.connector_source import ConnectorVerificationResult
from agent_gateway.extensions.sdk.skill_source import SkillVerificationResult


@pytest.mark.parametrize(
    "result_type",
    (ConnectorVerificationResult, SkillVerificationResult),
)
def test_verification_result_to_dict_omits_unset_optional_fields(result_type):
    result = result_type(verified=False, content_sha256="")

    assert result.to_dict() == {
        "verified": False,
        "content_sha256": "",
    }


@pytest.mark.parametrize(
    "result_type",
    (ConnectorVerificationResult, SkillVerificationResult),
)
def test_verification_result_to_dict_preserves_values_and_copies_metadata(result_type):
    metadata = MappingProxyType({"request_id": "request-1"})
    result = result_type(
        verified=True,
        content_sha256="a" * 64,
        algorithm="sha256",
        scope="",
        key_id="key-1",
        verified_at="2026-12-09T15:01:00+08:00",
        metadata=metadata,
    )

    serialized = result.to_dict()

    assert serialized == {
        "verified": True,
        "content_sha256": "a" * 64,
        "algorithm": "sha256",
        "scope": "",
        "key_id": "key-1",
        "verified_at": "2026-12-09T15:01:00+08:00",
        "metadata": {"request_id": "request-1"},
    }
    assert list(serialized) == [
        "verified",
        "content_sha256",
        "algorithm",
        "scope",
        "key_id",
        "verified_at",
        "metadata",
    ]
    assert isinstance(serialized["metadata"], dict)
    assert serialized["metadata"] is not metadata
