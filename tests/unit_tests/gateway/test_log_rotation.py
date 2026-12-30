# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import builtins
import datetime
import logging
import os
import shutil
from pathlib import Path

import pytest

from openjiuwen.core.common.logging import LogManager
from openjiuwen.core.common.logging.default import default_impl


def _write(handler, text):
    handler.handle(logging.LogRecord("gateway", logging.INFO, __file__, 1, text, (), None))


def test_rotation_keeps_latest_timestamped_archives_and_preserves_existing_files(tmp_path, monkeypatch):
    rotation_second = 0

    class FixedTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 22, 9, 0, rotation_second).astimezone(tz)

    monkeypatch.setattr(default_impl, "datetime", FixedTime)
    copy2 = shutil.copy2

    def copy_with_coarse_mtime(source, target):
        result = copy2(source, target)
        os.utime(target, (1797933600, 1797933600))
        return result

    monkeypatch.setattr(shutil, "copy2", copy_with_coarse_mtime)
    active = tmp_path / "gateway.log"
    legacy = tmp_path / "gateway_20261201_090000.log"
    legacy.write_text("legacy\n", encoding="utf-8")
    os.utime(legacy, (1797933600, 1797933600))
    numbered = tmp_path / "gateway.log.1"
    numbered.write_text("numbered archive\n", encoding="utf-8")
    manual = tmp_path / "gateway_manual.log"
    manual.write_text("manually saved log\n", encoding="utf-8")
    handler = LogManager.create_file_handler(active, max_bytes=25, backup_count=3, owner_only=True)
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        for index in range(7):
            rotation_second = index
            _write(handler, f"{index} " + "日志" * 3)
        # Keep the same second so the next record cannot overwrite the latest archive.
        _write(handler, "7 " + "日志" * 3)
        archives = sorted(tmp_path.glob("gateway_20261222_*.log"))
        assert [path.name for path in archives] == [
            "gateway_20261222_090004.log",
            "gateway_20261222_090005.log",
            "gateway_20261222_090006.log",
        ]
        assert [p.read_text(encoding="utf-8") for p in archives] == [
            f"{index} " + "日志" * 3 + "\n" for index in (3, 4, 5)
        ]
        assert active.read_text(encoding="utf-8").splitlines() == [f"{index} " + "日志" * 3 for index in (6, 7)]
        assert not legacy.exists()
        assert numbered.read_text(encoding="utf-8") == "numbered archive\n"
        assert manual.read_text(encoding="utf-8") == "manually saved log\n"
    finally:
        handler.close()


@pytest.mark.parametrize("fault", ["copy", "truncate"])
def test_failed_gateway_rotation_preserves_lines_and_retries(tmp_path, monkeypatch, fault):
    active = tmp_path / "gateway.log"
    legacy = tmp_path / "gateway_20261201_090000.log"
    legacy.write_text("legacy\n", encoding="utf-8")
    handler = LogManager.create_file_handler(active, max_bytes=16, backup_count=2, owner_only=True)
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        _write(handler, "old record")
        with monkeypatch.context() as patcher:
            if fault == "copy":
                def failed_copy(source, target):
                    Path(target).write_bytes(b"partial")
                    raise OSError("copy failed")

                patcher.setattr(shutil, "copy2", failed_copy)
            else:
                class TruncateFailure:
                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return None

                    def truncate(self, size):
                        raise OSError("truncate failed")

                real_open = builtins.open

                def open_file(path, mode="r", *args, **kwargs):
                    if path == str(active) and mode == "r+b":
                        return TruncateFailure()
                    return real_open(path, mode, *args, **kwargs)

                patcher.setattr(default_impl, "open", open_file, raising=False)
            _write(handler, "new record")
        assert active.read_text(encoding="utf-8") == "old record\nnew record\n"
        assert list(tmp_path.glob("gateway_*.log")) == [legacy]
        assert not list(tmp_path.glob(".*"))
        _write(handler, "growth after error")
        _write(handler, "after successful retry")
        archives = [item for item in tmp_path.glob("gateway_*.log") if item != legacy]
        assert len(archives) == 1
        assert archives[0].read_text(encoding="utf-8") == "old record\nnew record\ngrowth after error\n"
        assert active.read_text(encoding="utf-8") == "after successful retry\n"
    finally:
        handler.close()
