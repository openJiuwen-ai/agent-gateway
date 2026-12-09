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
