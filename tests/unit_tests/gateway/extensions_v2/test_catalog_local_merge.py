# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Catalog responses must expose this host's Gateway packages for scope=mine."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager.web import extension_package_handlers as handlers
from agent_gateway.extensions_v2.management.install_state import ExtensionInstallRecord

DISPLAYS = {"demo.pkg": {"zh": "示例", "en": "Demo"}}


def _record(
    package_id: str,
    version: str = "1.0.0",
    *,
    enabled: bool = True,
    status: str = "active",
    error: str = "",
) -> ExtensionInstallRecord:
    return ExtensionInstallRecord(
        package_id=package_id,
        version=version,
        origin="user",
        enabled=enabled,
        status=status,
        error=error,
    )


def _state(
    installed: list[dict],
    active: list[dict] | None = None,
) -> dict:
    return {"installed_packages": installed, "active": active or []}


def _snapshot(
    state: dict,
    records: dict | None = None,
    member_roots: set | None = None,
    meta: dict | None = None,
) -> tuple:
    return state, records or {}, DISPLAYS, member_roots or set(), meta or {}


def test_localized_text_renders_every_manifest_shape() -> None:
    assert handlers._localized_text("名称", "fallback") == {"zh": "名称", "en": "名称"}
    assert handlers._localized_text({"zh": "中", "en": "EN"}, "fallback") == {"zh": "中", "en": "EN"}
    assert handlers._localized_text({"en": "EN"}, "fallback") == {"zh": "EN", "en": "EN"}
    assert handlers._localized_text(None, "fallback") == {"zh": "fallback", "en": "fallback"}


def test_update_time_value_rejects_non_finite_floats() -> None:
    # json.load accepts NaN/Infinity; one bad manifest must not fail the catalogue.
    assert handlers._update_time_value(float("nan")) == 0
    assert handlers._update_time_value(float("inf")) == 0
    assert handlers._update_time_value(float("-inf")) == 0
    assert handlers._update_time_value(1.7e18) == 1_700_000_000_000


def test_update_time_value_parses_numeric_and_iso_strings() -> None:
    # Numeric strings use the numeric magnitude rules, not the mtime fallback.
    assert handlers._update_time_value("1734000000") == 1_734_000_000_000
    assert handlers._update_time_value("1734000000000") == 1_734_000_000_000
    assert handlers._update_time_value("1734000000000000000") == 1_734_000_000_000
    assert handlers._update_time_value("2024-01-01T00:00:00Z") == 1_704_067_200_000
    assert handlers._update_time_value("2024-01-01T08:00:00+08:00") == 1_704_067_200_000
    assert handlers._update_time_value("not-a-time") == 0


def test_catalog_cards_project_installed_rows_with_record_state() -> None:
    state = _state([{"package_id": "demo.pkg", "version": "1.0.0"}])

    cards = handlers._gateway_catalog_cards(
        state,
        {"demo.pkg": _record("demo.pkg", enabled=False, status="disabled")},
        DISPLAYS,
    )

    assert [card["id"] for card in cards] == ["demo.pkg"]
    assert cards[0]["displayName"] == {"zh": "示例", "en": "Demo"}
    assert cards[0]["enabled"] is False
    assert cards[0]["overallStatus"] == "disabled"


def test_catalog_cards_prefer_active_rows_and_deduplicate_versions() -> None:
    state = _state(
        [
            {"package_id": "demo.pkg", "version": "1.0.0"},
            {"package_id": "demo.pkg", "version": "2.0.0"},
        ],
        active=[{"package_id": "demo.pkg", "version": "2.0.0"}],
    )

    cards = handlers._gateway_catalog_cards(state, {}, DISPLAYS)

    assert len(cards) == 1
    assert cards[0]["version"] == "2.0.0"
    assert cards[0]["active"] is True
    assert cards[0]["enabled"] is True


def test_catalog_cards_include_active_only_packages() -> None:
    state = _state([], active=[{"package_id": "demo.active", "version": "3.0.0"}])

    cards = handlers._gateway_catalog_cards(state, {}, {})

    assert [card["id"] for card in cards] == ["demo.active"]
    assert cards[0]["enabled"] is True


def test_catalog_cards_treat_failed_records_as_disabled() -> None:
    state = _state([{"package_id": "demo.pkg", "version": "1.0.0"}])

    cards = handlers._gateway_catalog_cards(
        state,
        {"demo.pkg": _record("demo.pkg", enabled=True, status="failed", error="boom")},
        DISPLAYS,
    )

    assert cards[0]["enabled"] is False


def test_catalog_cards_skip_installed_bundle_members(tmp_path) -> None:
    member_root = tmp_path / "demo.bundle" / "1.0.0" / "plugins" / "demo.pkg"
    state = _state([{
        "package_id": "demo.pkg", "version": "1.0.0", "install_path": str(member_root),
    }])

    cards = handlers._gateway_catalog_cards(state, {}, DISPLAYS, {member_root.resolve()})

    assert cards == []


def test_catalog_cards_skip_active_bundle_members(tmp_path) -> None:
    member_root = tmp_path / "demo.bundle" / "1.0.0" / "plugins" / "demo.pkg"
    state = _state([], active=[{
        "package_id": "demo.pkg", "version": "1.0.0", "root": str(member_root),
    }])

    cards = handlers._gateway_catalog_cards(state, {}, DISPLAYS, {member_root.resolve()})

    assert cards == []


def test_catalog_cards_keep_a_standalone_copy_of_a_member_id(tmp_path) -> None:
    member_root = tmp_path / "demo.bundle" / "1.0.0" / "plugins" / "demo.pkg"
    standalone = tmp_path / "demo.pkg" / "1.0.0"
    state = _state([{
        "package_id": "demo.pkg", "version": "1.0.0", "install_path": str(standalone),
    }])

    cards = handlers._gateway_catalog_cards(state, {}, DISPLAYS, {member_root.resolve()})

    assert [card["id"] for card in cards] == ["demo.pkg"]


def test_catalog_cards_prefer_a_standalone_copy_over_a_member_row(tmp_path) -> None:
    member_root = tmp_path / "demo.bundle" / "1.0.0" / "plugins" / "demo.pkg"
    standalone = tmp_path / "demo.pkg" / "2.0.0"
    state = _state(
        [{"package_id": "demo.pkg", "version": "2.0.0", "install_path": str(standalone)}],
        active=[{"package_id": "demo.pkg", "version": "1.0.0", "root": str(member_root)}],
    )

    cards = handlers._gateway_catalog_cards(state, {}, DISPLAYS, {member_root.resolve()})

    assert [card["id"] for card in cards] == ["demo.pkg"]
    assert cards[0]["version"] == "2.0.0"
    assert cards[0]["active"] is False
    assert cards[0]["enabled"] is False


def test_merge_accepts_a_null_packages_member() -> None:
    merge = handlers._merge_remote_catalog(
        _snapshot(_state([{"package_id": "demo.pkg", "version": "1.0.0"}]))
    )

    merged = merge({"packages": None})

    assert [card["id"] for card in merged["packages"]] == ["demo.pkg"]


def test_merge_appends_to_an_empty_catalog() -> None:
    merge = handlers._merge_remote_catalog(
        _snapshot(_state([{"package_id": "demo.pkg", "version": "1.0.0"}]))
    )

    merged = merge({"packages": []})

    assert [card["id"] for card in merged["packages"]] == ["demo.pkg"]


def test_merge_keeps_an_unexpected_payload_untouched() -> None:
    merge = handlers._merge_remote_catalog(
        _snapshot(_state([{"package_id": "demo.pkg", "version": "1.0.0"}]))
    )

    payload = {"packages": {"broken": True}}

    assert merge(payload) is payload


def test_merge_skips_ids_the_agent_server_already_reports() -> None:
    merge = handlers._merge_remote_catalog(
        _snapshot(_state([{"package_id": "demo.pkg", "version": "1.0.0"}]))
    )

    payload = {"packages": [{"id": "demo.pkg", "packageId": "demo.pkg"}]}

    assert merge(payload) is payload


def test_merge_skips_bundle_member_cards(tmp_path) -> None:
    member_root = tmp_path / "demo.bundle" / "1.0.0" / "plugins" / "demo.pkg"
    state = _state([{
        "package_id": "demo.pkg", "version": "1.0.0", "install_path": str(member_root),
    }])
    merge = handlers._merge_remote_catalog(
        _snapshot(state, member_roots={member_root.resolve()})
    )

    payload = {"packages": [{"id": "demo.bundle"}]}

    assert merge(payload)["packages"] == [{"id": "demo.bundle"}]


def test_merge_returns_the_original_payload_when_nothing_is_added() -> None:
    merge = handlers._merge_remote_catalog(_snapshot(_state([])))

    payload = {"packages": []}

    assert merge(payload) is payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params, merges",
    [
        ({"scope": "mine"}, True),
        ({"filter": "mine"}, True),
        ({"filter": "local"}, True),
        ({"scope": "catalog"}, False),
        ({"filter": "plaza"}, False),
        ({}, False),
    ],
)
async def test_catalog_forward_merges_only_for_the_mine_scope(
    monkeypatch,
    tmp_path,
    params: dict,
    merges: bool,
) -> None:
    from agent_gateway.extensions_v2 import assembly

    captured: dict = {}

    async def fake_proxy(**kwargs):
        captured.update(kwargs)
        return True

    manager = SimpleNamespace(query=lambda package_id: {"installed_packages": [], "active": []})
    runtime = SimpleNamespace(
        config=SimpleNamespace(enabled=True, install_dir=str(tmp_path), dependency_timeout=300),
        packages=manager,
    )
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    monkeypatch.setattr(handlers, "proxy_unary_request", fake_proxy)

    await handlers._forward_catalog_with_local_state(
        channel=object(),
        resolve_client=lambda: object(),
        ws=object(),
        req_id="req-1",
        params=params,
        session_id=None,
        user_id=None,
    )

    assert (captured["transform_payload"] is not None) is merges


@pytest.mark.asyncio
async def test_catalog_forward_omits_bundle_member_cards(monkeypatch, tmp_path) -> None:
    from agent_gateway.extensions_v2 import assembly

    install_dir = tmp_path / "extension_pkgs"
    member_root = install_dir / "demo.bundle" / "1.0.0" / "plugins" / "demo.pkg"
    member_root.mkdir(parents=True)
    (member_root / "manifest.json").write_text(json.dumps({
        "package_type": "extension",
        "schemaVersion": 1,
        "package": {"id": "demo.pkg", "version": "1.0.0", "domain": "gateway"},
        "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
    }), encoding="utf-8")
    (member_root / "extension.py").write_text("", encoding="utf-8")
    state_path = tmp_path / "extension" / "system_plugin_install_state.json"
    state_path.parent.mkdir()
    state_path.write_text(json.dumps({
        "packages": [],
        "bundles": [{
            "bundle_id": "demo.bundle",
            "version": "1.0.0",
            "origin": "hub",
            "members": [{"package_id": "demo.pkg", "version": "1.0.0", "domain": "gateway"}],
            "member_records": [{
                "package_id": "demo.pkg",
                "version": "1.0.0",
                "domain": "gateway",
                "root": str(member_root),
                "status": "active",
            }],
            "status": "active",
            "active": True,
        }],
    }), encoding="utf-8")

    captured: dict = {}

    async def fake_proxy(**kwargs):
        captured.update(kwargs)
        return True

    manager = SimpleNamespace(query=lambda package_id: {
        "installed_packages": [{
            "package_id": "demo.pkg", "version": "1.0.0", "install_path": str(member_root),
        }],
        "active": [],
    })
    runtime = SimpleNamespace(
        config=SimpleNamespace(enabled=True, install_dir=str(install_dir), dependency_timeout=300),
        packages=manager,
    )
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    monkeypatch.setattr(handlers, "proxy_unary_request", fake_proxy)

    await handlers._forward_catalog_with_local_state(
        channel=object(),
        resolve_client=lambda: object(),
        ws=object(),
        req_id="req-1",
        params={"scope": "mine"},
        session_id=None,
        user_id=None,
    )

    merged = captured["transform_payload"]({"packages": []})

    assert merged["packages"] == []


def test_catalog_cards_map_the_shared_install_origin() -> None:
    state = _state([
        {"package_id": "demo.preset", "version": "1.0.0"},
        {"package_id": "demo.hub", "version": "1.0.0"},
        {"package_id": "demo.local", "version": "1.0.0"},
    ])
    records = {
        "demo.preset": ExtensionInstallRecord(
            package_id="demo.preset", version="1.0.0", origin="preset",
            asset_id="asset-1", update_time=1234,
        ),
        "demo.hub": ExtensionInstallRecord(package_id="demo.hub", version="1.0.0", origin="hub"),
        "demo.local": ExtensionInstallRecord(package_id="demo.local", version="1.0.0", origin="user"),
    }

    cards = handlers._gateway_catalog_cards(
        state,
        records,
        {},
        meta={"demo.preset": {"category": "Tools", "update_time": 99}},
    )
    by_id = {card["id"]: card for card in cards}

    assert by_id["demo.preset"]["source"] == "builtin"
    assert by_id["demo.preset"]["origin"] == "preset"
    assert by_id["demo.preset"]["assetId"] == "asset-1"
    assert by_id["demo.preset"]["update_time"] == 1234
    assert by_id["demo.preset"]["category"] == "Tools"
    assert by_id["demo.hub"]["source"] == "hub"
    assert by_id["demo.local"]["source"] == "local"


@pytest.mark.parametrize(
    ("active_version", "expected_category", "expected_update_time"),
    [("2.0.0", "New", 1_700_000_002_000), ("1.0.0", "Old", 1_700_000_001_000)],
)
def test_catalog_snapshot_reads_meta_and_records_for_the_active_version(
    tmp_path, active_version, expected_category, expected_update_time,
) -> None:
    # An in-place upgrade or rollback leaves both version directories behind;
    # category and the update_time fallback must come from the loaded version.
    install_dir = tmp_path / "pkgs"
    roots = {}
    for version, category, update_time in (("1.0.0", "Old", 1_700_000_001_000), ("2.0.0", "New", 1_700_000_002_000)):
        root = install_dir / "demo.pkg" / version
        root.mkdir(parents=True)
        (root / "manifest.json").write_text(json.dumps({
            "package_type": "extension",
            "schemaVersion": 1,
            "package": {"id": "demo.pkg", "version": version, "domain": "gateway"},
            "display": {"name": version, "category": category},
            "update_time": update_time,
            "extensions": [{"id": "demo", "runtime": "backend", "module": "extension.py"}],
        }), encoding="utf-8")
        (root / "extension.py").write_text("", encoding="utf-8")
        roots[version] = str(root)
    state_path = tmp_path / "extension" / "system_plugin_install_state.json"
    state_path.parent.mkdir()
    state_path.write_text(json.dumps({"packages": [
        {
            "package_id": "demo.pkg", "version": version, "origin": "hub",
            "active": version == active_version,
            "update_time": 0 if version == active_version else 999,
        }
        for version in ("1.0.0", "2.0.0")
    ]}), encoding="utf-8")
    state = {
        "installed_packages": [
            {"package_id": "demo.pkg", "version": version, "install_path": roots[version]}
            for version in ("1.0.0", "2.0.0")
        ],
        "active": [{"package_id": "demo.pkg", "version": active_version, "root": roots[active_version]}],
    }
    manager = SimpleNamespace(query=lambda _package_id: state)

    _, records, displays, member_roots, meta = handlers._read_local_catalog_snapshot(
        manager, install_dir,
    )

    assert records["demo.pkg"].version == active_version
    assert records["demo.pkg"].active is True
    assert meta["demo.pkg"] == {"category": expected_category, "update_time": expected_update_time}
    cards = handlers._gateway_catalog_cards(state, records, displays, member_roots, meta)
    card = next(item for item in cards if item["id"] == "demo.pkg")
    assert card["version"] == active_version
    assert card["update_time"] == expected_update_time


def test_merge_skips_filtered_or_paged_requests() -> None:
    # The AgentServer answers filtered/paged catalogues from the shared install
    # records; merging here could not preserve its global sort or page window.
    state = _state([{"package_id": "demo.pkg", "version": "1.0.0"}])

    for params in (
        {"scope": "mine", "source": ["local"]},
        {"scope": "mine", "page": 1, "page_size": 20},
        {"scope": "mine", "sort_by": "update_time"},
        {"scope": "mine", "installed": False},
    ):
        merge = handlers._merge_remote_catalog(_snapshot(state), params)
        payload = {"packages": [], "items": [], "total": 0}
        assert merge(payload) is payload


def test_merge_updates_items_and_total() -> None:
    state = _state([{"package_id": "demo.pkg", "version": "1.0.0"}])
    merge = handlers._merge_remote_catalog(_snapshot(state), {"scope": "mine"})

    merged = merge({"packages": [], "items": [], "total": 0})

    assert [card["id"] for card in merged["items"]] == ["demo.pkg"]
    assert [card["id"] for card in merged["packages"]] == ["demo.pkg"]
    assert merged["total"] == 1


def test_snapshot_stays_five_parts_when_the_local_query_fails() -> None:
    def fail(_package_id: str) -> dict:
        raise RuntimeError("boom")

    snapshot = handlers._read_local_catalog_snapshot(SimpleNamespace(query=fail), None)

    assert snapshot == ({}, {}, {}, set(), {})
