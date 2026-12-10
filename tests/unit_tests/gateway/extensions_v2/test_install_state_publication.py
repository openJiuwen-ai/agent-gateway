# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from pathlib import Path

import pytest

from agent_gateway.extensions_v2.management.install_state import ExtensionInstallRecord, ExtensionInstallState


def test_transient_publication_error_retries_without_exposing_partial_state(tmp_path, monkeypatch):
    state = ExtensionInstallState.for_install_dir(tmp_path)
    old = ExtensionInstallRecord(package_id="demo.old", version="1", origin="hub")
    new = ExtensionInstallRecord(package_id="demo.new", version="1", origin="hub")
    state.upsert(old)
    before = state.path.read_bytes()
    original_replace = Path.replace
    failed = []

    def fail_once(source, target):
        if target == state.path and not failed:
            failed.append(source)
            assert target.read_bytes() == before
            raise PermissionError("state file temporarily busy")
        return original_replace(source, target)

    monkeypatch.setattr(Path, "replace", fail_once)
    state.upsert(new)
    reopened = ExtensionInstallState.for_install_dir(tmp_path)
    assert failed and not failed[0].exists()
    assert {record.package_id for record in reopened.packages()} == {"demo.old", "demo.new"}


def test_permanent_publication_error_preserves_record_and_releases_transaction(tmp_path, monkeypatch):
    state = ExtensionInstallState.for_install_dir(tmp_path)
    record = ExtensionInstallRecord(package_id="demo.pkg", version="1", origin="hub")
    state.upsert(record)
    before = state.path.read_bytes()
    original_replace = Path.replace
    staged = set()

    def deny_replace(source, target):
        if target == state.path:
            staged.add(source)
            raise PermissionError("state file remains busy")
        return original_replace(source, target)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "replace", deny_replace)
        with pytest.raises(PermissionError, match="remains busy"):
            state.remove("demo.pkg", "1")

    assert state.path.read_bytes() == before
    assert staged and all(not path.exists() for path in staged)
    reopened = ExtensionInstallState.for_install_dir(tmp_path)
    assert reopened.get("demo.pkg", "1") is not None
    reopened.remove("demo.pkg", "1")
    assert state.get("demo.pkg", "1") is None
