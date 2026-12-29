# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Skill / Connector 目录卡片与详情的 ``to_dict`` 裁剪规则。"""

from __future__ import annotations

import pytest

from agent_gateway.extensions.sdk import base as sdk_base
from agent_gateway.extensions.sdk import connector_source, skill_source
from agent_gateway.extensions.sdk.connector_source import ConnectorCandidate, ConnectorDetail
from agent_gateway.extensions.sdk.skill_source import SkillCandidate, SkillDetail


def _full_skill_candidate() -> SkillCandidate:
    return SkillCandidate(
        source_id="src", skill_id="sk", version_id="v1", name="pkg", display_name="Skill",
        short_description="desc", version="1.0", icon_uri="icon", tags=("a", "b"),
        category_name="cat", all_versions=("1.0", "0.9"), metadata={"k": "v"},
    )


def _full_skill_detail() -> SkillDetail:
    return SkillDetail(
        source_id="src", skill_id="sk", name="pkg", display_name="Skill", version_id="v1",
        short_description="desc", detail_description="long", changelog="notes", icon_uri="icon",
        tags=("a", "b"), category_name="cat", metadata={"k": "v"},
    )


def _full_connector_candidate() -> ConnectorCandidate:
    return ConnectorCandidate(
        source_id="src", asset_id="asset", package_name="pkg", display_name="Connector",
        version_id="v1", version="1.0", short_description="desc", icon_uri="icon",
        tags=("a", "b"), category_name="cat", all_versions=("1.0", "0.9"), metadata={"k": "v"},
    )


def _full_connector_detail() -> ConnectorDetail:
    return ConnectorDetail(
        source_id="src", asset_id="asset", package_name="pkg", display_name="Connector",
        version_id="v1", short_description="desc", detail_description="long", changelog="notes",
        icon_uri="icon", tags=("a", "b"), category_name="cat", metadata={"k": "v"},
    )


FULL_CASES = (
    (
        _full_skill_candidate,
        [
            "source_id", "skill_id", "version_id", "name", "display_name", "short_description",
            "version", "icon_uri", "tags", "category_name", "all_versions", "metadata",
        ],
    ),
    (
        _full_skill_detail,
        [
            "source_id", "skill_id", "name", "display_name", "version_id", "short_description",
            "detail_description", "changelog", "icon_uri", "tags", "category_name", "metadata",
        ],
    ),
    (
        _full_connector_candidate,
        [
            "source_id", "asset_id", "package_name", "display_name", "version_id", "version",
            "short_description", "icon_uri", "tags", "category_name", "all_versions", "metadata",
        ],
    ),
    (
        _full_connector_detail,
        [
            "source_id", "asset_id", "package_name", "display_name", "version_id",
            "short_description", "detail_description", "changelog", "icon_uri", "tags",
            "category_name", "metadata",
        ],
    ),
)


@pytest.mark.parametrize(("factory", "expected_keys"), FULL_CASES)
def test_full_payload_keeps_every_key_in_declared_order(factory, expected_keys) -> None:
    result = factory().to_dict()

    assert list(result) == expected_keys


MINIMAL_CASES = (
    (
        lambda: SkillCandidate(
            source_id="src", skill_id="sk", version_id="v1", name="pkg", display_name="Skill",
        ),
        ["source_id", "skill_id", "version_id", "name", "display_name", "icon_uri", "category_name"],
    ),
    (
        lambda: SkillDetail(source_id="src", skill_id="sk", name="pkg", display_name="Skill"),
        [
            "source_id", "skill_id", "name", "display_name", "version_id", "detail_description",
            "changelog", "icon_uri", "category_name",
        ],
    ),
    (
        lambda: ConnectorCandidate(
            source_id="src", asset_id="asset", package_name="pkg", display_name="Connector",
            version_id="v1",
        ),
        [
            "source_id", "asset_id", "package_name", "display_name", "version_id", "icon_uri",
            "category_name",
        ],
    ),
    (
        lambda: ConnectorDetail(
            source_id="src", asset_id="asset", package_name="pkg", display_name="Connector",
        ),
        [
            "source_id", "asset_id", "package_name", "display_name", "version_id",
            "detail_description", "changelog", "icon_uri", "category_name",
        ],
    ),
)


@pytest.mark.parametrize(("factory", "expected_keys"), MINIMAL_CASES)
def test_none_and_empty_containers_are_dropped_but_empty_strings_stay(factory, expected_keys) -> None:
    result = factory().to_dict()

    assert list(result) == expected_keys
    assert result["icon_uri"] == ""
    assert result["category_name"] == ""


def test_sequences_and_metadata_are_copied_not_aliased() -> None:
    item = _full_skill_candidate()

    result = item.to_dict()
    result["metadata"]["k"] = "changed"
    result["tags"].append("c")
    result["all_versions"].append("2.0")

    assert result["tags"] == ["a", "b", "c"]
    assert item.metadata == {"k": "v"}
    assert item.tags == ("a", "b")
    assert item.all_versions == ("1.0", "0.9")


def test_catalogue_dicts_delegate_to_the_shared_rule(monkeypatch) -> None:
    calls: list = []

    def _fake(raw):
        calls.append(dict(raw))
        return {"delegated": True}

    monkeypatch.setattr(skill_source, "_prune_empty_fields", _fake)
    monkeypatch.setattr(connector_source, "_prune_empty_fields", _fake)

    for factory, _ in FULL_CASES:
        assert factory().to_dict() == {"delegated": True}

    assert [call["source_id"] for call in calls] == ["src", "src", "src", "src"]


def test_prune_keeps_falsy_scalars_and_drops_empty_containers() -> None:
    raw = {
        "none": None,
        "empty_tuple": (),
        "empty_list": [],
        "empty_dict": {},
        "zero": 0,
        "false": False,
        "blank": "",
        "nested": {"a": 1},
    }

    result = sdk_base._prune_empty_fields(raw)

    assert result == {"zero": 0, "false": False, "blank": "", "nested": {"a": 1}}
    assert list(result) == ["zero", "false", "blank", "nested"]
    assert raw == {
        "none": None,
        "empty_tuple": (),
        "empty_list": [],
        "empty_dict": {},
        "zero": 0,
        "false": False,
        "blank": "",
        "nested": {"a": 1},
    }


def test_prune_compares_values_with_equality() -> None:
    class _EmptyLike:
        def __eq__(self, other: object) -> bool:
            return other == ()

        def __hash__(self) -> int:
            return 0

    result = sdk_base._prune_empty_fields({"custom": _EmptyLike(), "kept": "x"})

    assert list(result) == ["kept"]


def test_verification_result_rule_stays_different() -> None:
    result = sdk_base._verification_result_to_dict(
        verified=False,
        content_sha256="sha",
        algorithm=None,
        scope=(),
        key_id=[],
        verified_at={},
        metadata={},
    )

    assert result == {"verified": False, "content_sha256": "sha", "scope": (), "key_id": []}
