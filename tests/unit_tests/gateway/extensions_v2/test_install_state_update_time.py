# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared install records keep the Hub content time across every rewrite."""

from __future__ import annotations

from agent_gateway.extensions_v2.management.install_state import (
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
)


def _record(**overrides) -> ExtensionInstallRecord:
    values = dict(package_id="demo.pkg", version="1.0.0", origin="hub", update_time=1234)
    values.update(overrides)
    return ExtensionInstallRecord(**values)


def test_record_round_trips_update_time(tmp_path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(_record())

    loaded = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs").get("demo.pkg", "1.0.0")

    assert loaded is not None
    assert loaded.update_time == 1234


def test_status_rewrites_keep_update_time(tmp_path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(_record())

    store.mark("demo.pkg", enabled=False, status="disabled")
    store.activate(_record(active=True, enabled=True))

    loaded = store.get("demo.pkg", "1.0.0")
    assert loaded is not None
    assert loaded.update_time == 1234


def test_newer_record_without_time_keeps_the_previous_value(tmp_path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(_record())

    store.upsert(_record(update_time=0))

    loaded = store.get("demo.pkg", "1.0.0")
    assert loaded is not None
    assert loaded.update_time == 1234


def test_activation_preserves_metadata_and_retires_only_the_other_version(tmp_path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    old = _record(asset_id="old", installed_at="first", digest="v1")
    new = _record(version="2", domain="gateway", installed_at="second", digest="v2")
    store.upsert_many([old, new])
    store.mark("demo.pkg", version="1.0.0", status="failed", error="load failed")
    store.activate(_record(version="2", installed_at="third", update_time=0, error="stale"))

    assert store.get("demo.pkg", "1.0.0") == _record(
        asset_id="old", installed_at="first", digest="v1", active=False, enabled=False,
        status="failed", error="load failed",
    )
    assert store.get("demo.pkg", "2") == _record(
        version="2", domain="gateway", installed_at="third", digest="v2",
    )


def test_bundle_round_trips_update_time(tmp_path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert_bundle(
        ExtensionBundleRecord(bundle_id="demo.bundle", version="1.0.0", origin="hub", update_time=5678)
    )

    loaded = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs").get_bundle(
        "demo.bundle", "1.0.0"
    )

    assert loaded is not None
    assert loaded.update_time == 5678
