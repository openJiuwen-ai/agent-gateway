# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Install state keeps the last snapshot when replacing the target file fails."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.core.extension import install_state as core_state

from agent_gateway.extensions_v2.management.install_state import (
    ExtensionInstallRecord,
    ExtensionInstallState,
)


class _BusyError(PermissionError):
    winerror = 32


def _record(package_id: str) -> ExtensionInstallRecord:
    return ExtensionInstallRecord(package_id=package_id, version="1.0.0", origin="hub")


def _fail_replaces(monkeypatch, failures: int) -> list[tuple[Path, Path]]:
    calls: list[tuple[Path, Path]] = []
    real_replace = core_state.os.replace

    def replace(source, target):
        calls.append((Path(source), Path(target)))
        if len(calls) <= failures:
            raise _BusyError("destination is temporarily busy")
        real_replace(source, target)

    monkeypatch.setattr(core_state, "os", SimpleNamespace(replace=replace, fsync=core_state.os.fsync))
    return calls


def test_transient_replace_failure_retries_and_saves(tmp_path, monkeypatch) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(_record("demo.first"))
    calls = _fail_replaces(monkeypatch, failures=2)

    store.upsert(_record("demo.second"))

    assert len(calls) == 3
    reopened = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    assert reopened.get("demo.first", "1.0.0") is not None
    assert reopened.get("demo.second", "1.0.0") is not None
    assert not [item for item in store.path.parent.iterdir() if item.suffix == ".tmp"]


def test_persistent_replace_failure_propagates_and_keeps_original(tmp_path, monkeypatch) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(_record("demo.first"))
    before = store.path.read_bytes()
    calls = _fail_replaces(monkeypatch, failures=10)

    with pytest.raises(PermissionError):
        store.upsert(_record("demo.second"))

    assert len(calls) == 5
    assert store.path.read_bytes() == before
    assert not [item for item in store.path.parent.iterdir() if item.suffix == ".tmp"]
    reopened = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    assert reopened.get("demo.first", "1.0.0") is not None
    assert reopened.get("demo.second", "1.0.0") is None


def test_delete_succeeds_after_releasing_failed_replace(tmp_path, monkeypatch) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(_record("demo.first"))
    original_os = core_state.os
    _fail_replaces(monkeypatch, failures=10)
    with pytest.raises(PermissionError):
        store.mark("demo.first", enabled=False, status="disabled")

    monkeypatch.setattr(core_state, "os", original_os)
    store.remove("demo.first")

    reopened = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    assert reopened.get("demo.first", "1.0.0") is None
