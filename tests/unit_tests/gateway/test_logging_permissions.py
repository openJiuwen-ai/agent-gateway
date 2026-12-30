# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Linux 日志文件权限收紧回归。

gateway 常以 root 运行，默认 ``open()`` 按 umask 落盘为 0644，本机任意用户都能读取
业务日志。Linux 上当前日志与轮转备份都必须为 0600，且升级时要收紧旧版本遗留的
0644 文件；Windows / macOS 权限语义不同，不参与本用例。
"""

from __future__ import annotations

import logging
import os
import stat
import sys
from pathlib import Path

import pytest

from openjiuwen.core.common.logging import LogManager

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux permission bits"
)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _emit(handler: logging.FileHandler, message: str = "hello") -> None:
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.emit(
        logging.LogRecord("test", logging.INFO, __file__, 1, message, None, None)
    )


def test_current_log_is_owner_only(tmp_path):
    handler = LogManager.create_file_handler(tmp_path / "gateway.log", owner_only=True)
    try:
        _emit(handler)
        assert _mode(tmp_path / "gateway.log") == 0o600
    finally:
        handler.close()


def test_existing_world_readable_log_is_tightened_on_startup(tmp_path):
    log = tmp_path / "gateway.log"
    log.write_text("old\n", encoding="utf-8")
    log.chmod(0o644)

    handler = LogManager.create_file_handler(log, owner_only=True)
    try:
        assert _mode(log) == 0o600
    finally:
        handler.close()


def test_existing_world_readable_backup_is_tightened_on_startup(tmp_path):
    backup = tmp_path / "gateway_20260101_000000.log"
    backup.write_text("old\n", encoding="utf-8")
    backup.chmod(0o644)

    handler = LogManager.create_file_handler(tmp_path / "gateway.log", owner_only=True)
    try:
        assert _mode(backup) == 0o600
    finally:
        handler.close()


def test_rollover_backup_is_owner_only(tmp_path):
    log = tmp_path / "gateway.log"
    handler = LogManager.create_file_handler(log, max_bytes=1, owner_only=True)
    try:
        _emit(handler, "first")
        _emit(handler, "second")
        backups = list(tmp_path.glob("gateway_*.log"))
        assert len(backups) == 1
        assert _mode(backups[0]) == 0o600
        assert _mode(log) == 0o600
    finally:
        handler.close()


def test_chmod_failure_does_not_break_logging(tmp_path, monkeypatch):
    def _deny(*args, **kwargs):
        raise PermissionError("not owner")

    monkeypatch.setattr(os, "chmod", _deny)

    log = tmp_path / "gateway.log"
    log.write_text("", encoding="utf-8")
    handler = LogManager.create_file_handler(log, owner_only=True)
    try:
        _emit(handler, "still logged")
        assert "still logged" in log.read_text(encoding="utf-8")
    finally:
        handler.close()
