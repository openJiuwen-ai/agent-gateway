"""A copied user workspace preserves installed plugins without parent paths."""

import json
from concurrent.futures import ThreadPoolExecutor

import portalocker
import pytest
import yaml

from agent_gateway.common.extension_workspace import prepare_copied_extension_workspace


def test_copy_relocates_package_and_bundle_records_and_preserves_history(tmp_path):
    old = tmp_path / "parent" / "extension_pkgs"
    new = tmp_path / "child" / "extension_pkgs"
    data = tmp_path / "child" / "extension"
    data.mkdir(parents=True)
    report = data / "extension_install_report.yaml"
    report.write_text(yaml.safe_dump({"install_dir": str(old)}), encoding="utf-8")
    state = data / "system_plugin_install_state.json"
    state.write_text(json.dumps({
        "packages": [{"install_path": str(old / "a" / "1.0"), "enabled": False}],
        "bundles": [{"member_records": [{"root": str(old / "bundle" / "b"), "active": True}]}],
    }), encoding="utf-8")
    history = data / "system_plugin_recovery.json"
    history.write_text(json.dumps({"records": [{"manifest_path": str(old / "a" / "1.0" / "manifest.json")}]}),
                       encoding="utf-8")
    snapshot = data / "extension_install_report-conflicts.json"
    snapshot.write_text(json.dumps({"domains": {"gateway": ["old"]}, "startup_pending": {"gateway": True}}),
                        encoding="utf-8")

    assert prepare_copied_extension_workspace(new, report)
    result = json.loads(state.read_text(encoding="utf-8"))
    assert result["packages"][0] == {"install_path": str(new / "a" / "1.0"), "enabled": False}
    assert result["bundles"][0]["member_records"][0]["root"] == str(new / "bundle" / "b")
    assert json.loads(history.read_text(encoding="utf-8"))["records"][0]["manifest_path"] == str(
        new / "a" / "1.0" / "manifest.json"
    )
    assert json.loads(snapshot.read_text(encoding="utf-8"))["domains"] == {}
    assert not prepare_copied_extension_workspace(new, report)


def test_two_hosts_prepare_copied_workspace_only_once(tmp_path):
    data = tmp_path / "child" / "extension"
    data.mkdir(parents=True)
    report = data / "extension_install_report.yaml"
    report.write_text(yaml.safe_dump({"install_dir": str(tmp_path / "old")}), encoding="utf-8")
    state = data / "system_plugin_install_state.json"
    state.write_text(json.dumps({"packages": [{"install_path": str(tmp_path / "old" / "a")}] }),
                     encoding="utf-8")
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: prepare_copied_extension_workspace(tmp_path / "new", report), range(2)))
    assert sorted(results) == [False, True]
    assert json.loads(state.read_text(encoding="utf-8"))["packages"][0]["install_path"] == str(tmp_path / "new" / "a")


def test_copy_uses_workspace_marker_when_sdk_report_not_copied(tmp_path):
    old = tmp_path / "parent" / "extension_pkgs"
    new = tmp_path / "child" / "extension_pkgs"
    data = tmp_path / "child" / "custom-data"
    report = data / "extension_install_report.yaml"
    assert not prepare_copied_extension_workspace(new, report)
    assert not data.exists()
    data.mkdir(parents=True)
    snapshot = data / "extension_install_report-conflicts.json"
    snapshot.write_text(json.dumps({"workspace_install_dir": str(old), "domains": {"gateway": ["old"]}}))
    ledger = new.parent / "extension" / "system_plugin_install_state.json"
    ledger.parent.mkdir()
    ledger.write_text(json.dumps({"packages": [{"install_path": str(old / "a" / "1.0.0")}]}))
    endpoint = data / "system_plugin_recovery_endpoint.json"
    endpoint.write_text("{}")
    assert prepare_copied_extension_workspace(new, report)
    assert not endpoint.exists()
    assert json.loads(ledger.read_text())["packages"][0]["install_path"] == str(new / "a" / "1.0.0")
    assert json.loads(snapshot.read_text()) == {"workspace_install_dir": str(new), "domains": {}}
    assert not prepare_copied_extension_workspace(new, report)


@pytest.mark.parametrize("bad_json", [b"{", b"\xff", b"[]"])
def test_copy_uses_report_when_snapshot_and_history_are_invalid(tmp_path, bad_json):
    report = tmp_path / "extension_install_report.yaml"
    report.write_text(yaml.safe_dump({"install_dir": str(tmp_path / "old")}), encoding="utf-8")
    snapshot = tmp_path / "extension_install_report-conflicts.json"
    snapshot.write_bytes(bad_json)
    history = tmp_path / "system_plugin_recovery.json"
    history.write_bytes(bad_json)
    ledger = tmp_path / "system_plugin_install_state.json"
    ledger.write_text(json.dumps({"packages": [{"install_path": str(tmp_path / "old" / "pkg")}]}))

    assert prepare_copied_extension_workspace(tmp_path / "new", report)
    assert json.loads(snapshot.read_text()) == {"workspace_install_dir": str(tmp_path / "new"), "domains": {}}
    assert json.loads(ledger.read_text())["packages"][0]["install_path"] == str(tmp_path / "new" / "pkg")
    assert history.read_bytes() == bad_json


def test_invalid_snapshot_alone_is_not_evidence_of_a_copied_workspace(tmp_path):
    snapshot = tmp_path / "extension_install_report-conflicts.json"
    snapshot.write_bytes(b"{")
    assert not prepare_copied_extension_workspace(tmp_path / "new", tmp_path / "extension_install_report.yaml")
    assert snapshot.read_bytes() == b"{"


def test_copy_does_not_change_records_owned_by_a_running_host(tmp_path):
    data = tmp_path / "child" / "extension"
    data.mkdir(parents=True)
    report = data / "extension_install_report.yaml"
    report.write_text(yaml.safe_dump({"install_dir": str(tmp_path / "old")}), encoding="utf-8")
    lock_dir = report.with_suffix(".locks")
    lock_dir.mkdir()
    with portalocker.Lock(str(lock_dir / "host.lock"), mode="a+b", timeout=1):
        with pytest.raises(portalocker.exceptions.LockException):
            prepare_copied_extension_workspace(tmp_path / "new", report)


async def test_copied_workspace_rebuilds_report_and_both_hosts_can_open(tmp_path):
    from openjiuwen.core.extension.install_report import PackageInstallReport

    old = tmp_path / "parent" / "extension_pkgs"
    new = tmp_path / "child" / "extension_pkgs"
    new.mkdir(parents=True)
    data = tmp_path / "child" / "extension"
    data.mkdir()
    report = data / "extension_install_report.yaml"
    report.write_text(yaml.safe_dump({"schema_version": 1, "run_id": "old-run", "install_dir": str(old),
                                      "startup_order": None, "processes": {}, "packages": {}}), encoding="utf-8")
    prepare_copied_extension_workspace(new, report)
    swarm = PackageInstallReport(report)
    gateway = PackageInstallReport(report)
    try:
        await swarm.open(new, domain="agentserver")
        await gateway.open(new, domain="gateway")
        assert yaml.safe_load(report.read_text(encoding="utf-8"))["install_dir"] == str(new)
        assert len(list(data.glob("extension_install_report.yaml.bak-*"))) == 1
    finally:
        await gateway.close()
        await swarm.close()
