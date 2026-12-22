# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""HarmonyOS launcher contract at the Gateway startup and login boundaries."""

import errno
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_gateway import gateway_lock
from agent_gateway.common import paths
from agent_gateway.gateway_lock import GatewayLock
from agent_gateway.startup.lifecycle import gateway_workspace_lock


@pytest.fixture
def harmony(monkeypatch, tmp_path):
    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PLATFORM", raising=False)
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_GATEWAY_CONFIG_DIR", raising=False)
    monkeypatch.setenv("AGENT_GATEWAY_CONFIG_DIR", str(tmp_path / "config"))
    return paths.get_config_file()


@pytest.mark.parametrize("code", sorted({errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP}))
def test_harmony_installs_only_missing_gateway_config(harmony, monkeypatch, code):
    target = harmony
    target.parent.mkdir()
    server_config = target.with_name("config.yaml")
    server_config.write_bytes(b"server: custom\n")
    link = Mock(side_effect=OSError(code, "hard links unavailable"))
    monkeypatch.setattr(os, "link", link)

    paths.prepare_runtime_workspace(cleanup_stale_descs=False)
    assert target.read_bytes() == (paths.get_bundled_resources_dir() / "config.yaml").read_bytes()
    target.write_bytes(b"gateway: custom\n")
    paths.prepare_runtime_workspace(cleanup_stale_descs=False)

    link.assert_called_once()
    assert target.read_bytes() == b"gateway: custom\n"
    assert server_config.read_bytes() == b"server: custom\n"
    assert set(target.parent.iterdir()) == {target, server_config}


@pytest.mark.parametrize("code", [errno.EEXIST, errno.EPERM])
def test_harmony_keeps_config_created_while_linking(harmony, monkeypatch, code):
    def another_writer(staged, target):
        target.write_bytes(b"custom: true\n")
        raise OSError(code, "link failed")

    monkeypatch.setattr(os, "link", another_writer)
    paths.prepare_runtime_workspace(cleanup_stale_descs=False)
    assert harmony.read_bytes() == b"custom: true\n"
    assert list(harmony.parent.iterdir()) == [harmony]


@pytest.mark.parametrize("step", ["link", "replace"])
def test_harmony_reports_io_failure_and_cleans_staging(harmony, monkeypatch, step):
    monkeypatch.setattr(os, "link", Mock(side_effect=OSError(errno.EPERM, "no links")))
    monkeypatch.setattr(os, step, Mock(side_effect=OSError(errno.ENOSPC, "full")))
    with pytest.raises(OSError) as error:
        paths.prepare_runtime_workspace(cleanup_stale_descs=False)
    assert error.value.errno == errno.ENOSPC
    assert not list(harmony.parent.iterdir())


def test_platform_name_alone_does_not_enable_managed_startup(harmony, monkeypatch, tmp_path):
    monkeypatch.delenv("JIUWEN_HARMONY_RUNTIME")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PLATFORM", "harmony")
    monkeypatch.setattr(os, "link", Mock(side_effect=OSError(errno.EPERM, "denied")))
    with pytest.raises(PermissionError):
        paths.prepare_runtime_workspace(cleanup_stale_descs=False)
    assert not harmony.exists()

    with gateway_workspace_lock(tmp_path):
        assert (tmp_path / ".gateway.lock.lock").exists()


def test_harmony_lock_lifecycle_without_os_lock(harmony, monkeypatch, tmp_path):
    monkeypatch.setattr(gateway_lock.portalocker, "Lock", Mock(side_effect=AssertionError("OS lock")))
    monkeypatch.setattr(gateway_lock, "_is_process_alive", lambda pid: pid == os.getpid())
    marker = tmp_path / ".gateway.lock"
    marker.write_text('{"pid": -1}', encoding="utf-8")

    with pytest.raises(RuntimeError, match="startup failed"):
        with gateway_workspace_lock(tmp_path) as lock:
            holder = json.loads(marker.read_text(encoding="utf-8"))
            assert holder["pid"] == os.getpid()
            assert holder["started_at"] > 0
            assert holder["workspace"] == str(tmp_path)
            assert GatewayLock.find_holder(tmp_path) == holder
            monkeypatch.delenv("JIUWEN_HARMONY_RUNTIME")
            raise RuntimeError("startup failed")
    assert json.loads(marker.read_text(encoding="utf-8")) == {
        "pid": 0, "started_at": 0, "workspace": str(tmp_path),
    }
    marker.write_text('{"pid": 123}', encoding="utf-8")
    lock.release()
    assert json.loads(marker.read_text(encoding="utf-8")) == {"pid": 123}


def test_harmony_release_preserves_newer_marker(harmony, tmp_path):
    with gateway_workspace_lock(tmp_path) as lock:
        newer = {"pid": os.getpid(), "started_at": 1, "workspace": str(tmp_path)}
        lock.lock_path.write_text(json.dumps(newer), encoding="utf-8")
    assert json.loads(lock.lock_path.read_text(encoding="utf-8")) == newer


def test_harmony_marker_write_failure_does_not_claim_workspace(harmony, tmp_path, monkeypatch):
    lock = GatewayLock(tmp_path)
    lock.lock_path.write_text('{"pid": 123}', encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(lock, "_write_holder", Mock(side_effect=OSError(errno.ENOSPC, "full")))
        with pytest.raises(OSError) as error:
            lock.acquire(timeout=0)
        assert error.value.errno == errno.ENOSPC
    lock.release()
    assert json.loads(lock.lock_path.read_text(encoding="utf-8")) == {"pid": 123}


@pytest.mark.parametrize("injected,stored", [("0", "1"), ("1", "0")])
def test_dotenv_cannot_change_lock_ownership(injected, stored, tmp_path, monkeypatch):
    from agent_gateway.dotenv_early import load_dotenv_runtime

    key = "JIUWEN_HARMONY_RUNTIME"
    monkeypatch.setenv(key, injected)
    env = tmp_path / ".env"
    env.write_text(f"{key}={stored}\n", encoding="utf-8")
    load_dotenv_runtime(env)
    assert os.getenv(key) == injected


@pytest.mark.parametrize("legacy", [True, False])
def test_harmony_login_creates_and_reuses_key_without_link(harmony, legacy, monkeypatch, tmp_path):
    from agent_gateway.auth import session_store

    if legacy:
        monkeypatch.delenv("JIUWEN_HARMONY_RUNTIME")
        monkeypatch.setenv("JIUWENSWARM_RUNTIME_PLATFORM", "harmony")
    monkeypatch.setattr(session_store, "auth_dir", lambda: tmp_path)
    # Model POSIX only in the module under test. Changing os.name globally breaks pathlib on Windows.
    sandbox = SimpleNamespace(**vars(os))
    sandbox.name = "posix"
    sandbox.link = Mock(side_effect=AssertionError("hard link"))
    monkeypatch.setattr(session_store, "os", sandbox)
    key = session_store._install_key(create=True)
    assert key is not None
    assert session_store._install_key(create=True) == key
    assert list(tmp_path.glob(".install_key*")) == [tmp_path / ".install_key"]
