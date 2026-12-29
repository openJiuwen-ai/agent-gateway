# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Linux 下 faulthandler crash dump 文件权限回归。

gateway 常以 root 运行，crash dump 文件与普通日志一样只允许所有者读写；
升级时需收紧旧版本遗留的 0644 文件。Windows / macOS 不参与本用例。
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from agent_gateway.common import debug_dump

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux permission bits"
)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture(autouse=True)
def _capture_faulthandler(monkeypatch):
    enabled: list[dict] = []
    monkeypatch.setattr(
        debug_dump.faulthandler, "enable", lambda **kwargs: enabled.append(kwargs)
    )
    monkeypatch.setattr(debug_dump.faulthandler, "disable", lambda: None)
    yield enabled
    for fd in list(debug_dump._CRASH_LOG_FDS.values()):
        try:
            os.close(fd)
        except OSError:
            pass
    debug_dump._CRASH_LOG_FDS.clear()


def test_new_faulthandler_log_is_owner_only(tmp_path, monkeypatch):
    log_dir = tmp_path / "logs" / "gateway"
    monkeypatch.setattr(debug_dump, "get_gateway_logs_dir", lambda: log_dir)

    debug_dump._enable_faulthandler("gateway")

    log = log_dir / "faulthandler-gateway.log"
    assert log.exists()
    assert _mode(log) == 0o600


def test_existing_world_readable_faulthandler_log_is_tightened(tmp_path, monkeypatch):
    log_dir = tmp_path / "logs" / "gateway"
    log_dir.mkdir(parents=True)
    log = log_dir / "faulthandler-gateway.log"
    log.write_text("old\n", encoding="utf-8")
    log.chmod(0o644)
    monkeypatch.setattr(debug_dump, "get_gateway_logs_dir", lambda: log_dir)

    debug_dump._enable_faulthandler("gateway")

    assert _mode(log) == 0o600
    assert log.read_text(encoding="utf-8") == "old\n"


def test_async_dump_is_owner_only(tmp_path, monkeypatch):
    monkeypatch.setattr(debug_dump, "get_async_dump_dir", lambda: tmp_path / "logs" / "async_dump")

    dump = debug_dump.dump_async_state("gateway")

    assert dump is not None
    assert _mode(dump) == 0o600


def test_existing_async_dumps_are_tightened_on_startup(tmp_path, monkeypatch):
    dump_dir = tmp_path / "logs" / "async_dump"
    dump_dir.mkdir(parents=True)
    old = dump_dir / "gateway_1_20260101_000000_000.txt"
    old.write_text("old\n", encoding="utf-8")
    old.chmod(0o644)
    monkeypatch.setattr(debug_dump, "get_async_dump_dir", lambda: dump_dir)
    monkeypatch.setattr(debug_dump.signal, "signal", lambda *args: None)

    debug_dump.install_async_dump_handler("gateway")

    assert _mode(old) == 0o600


def test_unavailable_logs_dir_falls_back_to_stderr(monkeypatch, _capture_faulthandler):
    def broken_logs_dir():
        raise OSError("logs dir unavailable")

    monkeypatch.setattr(debug_dump, "get_gateway_logs_dir", broken_logs_dir)

    debug_dump._enable_faulthandler("gateway")

    assert _capture_faulthandler == [{}]
