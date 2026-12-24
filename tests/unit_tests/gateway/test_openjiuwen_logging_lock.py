# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway Core logging stays on the console unless the user enables file output."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from agent_gateway.common import openjiuwen_logging, paths


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: tmp_path)
    return tmp_path


def test_builtin_config_uses_no_log_lock_directory(workspace, monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        captured.append,
    )

    assert openjiuwen_logging.configure_openjiuwen_core_logging() is False

    (config,) = captured
    assert config["log_path"] == f"{workspace / 'logs' / 'gateway'}/"
    assert config["lock_on_log_file"] is True
    assert "lock_path" not in config and "log_lock_dir" not in config
    assert config["output"] == ["console"]
    assert config["interface_output"] == [] and config["performance_output"] == []


@pytest.mark.parametrize("custom", [False, True])
def test_core_config_retries_when_the_sdk_rejects_active_file_lock(workspace, monkeypatch, custom):
    from openjiuwen.core.common.exception.codes import StatusCode
    from openjiuwen.core.common.exception.errors import build_error

    log_dir = workspace / "custom" if custom else workspace / "logs" / "gateway"
    if custom:
        config_file = workspace / "config" / "logging.yaml"
        config_file.parent.mkdir()
        config_file.write_text(
            f"logging:\n  log_path: {log_dir.as_posix()}\n  output: [file]\n",
            encoding="utf-8",
        )

    captured = []

    def configure(config):
        captured.append(config)
        if "lock_on_log_file" in config:
            raise build_error(
                StatusCode.COMMON_LOG_CONFIG_INVALID,
                error_msg="default backend config has unsupported keys: ['lock_on_log_file']",
            )

    monkeypatch.setattr("openjiuwen.core.common.logging.log_config.configure_log_config", configure)

    assert openjiuwen_logging.configure_openjiuwen_core_logging() is custom
    first, fallback = captured
    assert first == {**fallback, "lock_on_log_file": True}
    assert fallback["output"] == (["file"] if custom else ["console"])
    assert Path(fallback["log_path"]) == log_dir


def test_custom_core_file_writes_without_creating_lock_files(workspace):
    from openjiuwen.core.common.logging import LogManager

    config = workspace / "config" / "logging.yaml"
    config.parent.mkdir()
    log_dir = workspace / "custom"
    config.write_text(
        f"logging:\n  log_path: {log_dir.as_posix()}\n  output: [file]\n",
        encoding="utf-8",
    )
    try:
        assert openjiuwen_logging.configure_openjiuwen_core_logging() is True
        LogManager.get_logger("workflow").warning("custom Core log")
        assert "custom Core log" in (log_dir / "workflow.log").read_text(encoding="utf-8")
        assert not list((workspace / "log-locks").glob("*.lock"))
        assert not list(log_dir.rglob("*.lock"))
    finally:
        LogManager.reset()


def test_own_logs_of_the_sdk_get_no_file(workspace):
    """The Gateway writes no line through the SDK, so none of the SDK's loggers gets a file handler."""
    from openjiuwen.core.common.logging import LogManager

    try:
        openjiuwen_logging.configure_openjiuwen_core_logging()
        file_handlers = [
            handler
            for core_logger in LogManager.get_all_loggers().values()
            for handler in core_logger.logger().handlers
            if isinstance(handler, logging.FileHandler)
        ]
        assert file_handlers == []
        assert not (workspace / "logs" / "gateway" / "jiuwen.log").exists()
    finally:
        LogManager.reset()
