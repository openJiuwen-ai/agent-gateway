# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway Core logging stays on the console unless the user enables file output."""

from __future__ import annotations

import logging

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


def test_core_config_omits_active_file_lock_with_older_sdk(workspace, monkeypatch):
    from openjiuwen.core.common.logging import LogManager

    captured: list[dict] = []
    monkeypatch.delattr(LogManager, "create_file_handler")
    monkeypatch.setattr("openjiuwen.core.common.logging.log_config.configure_log_config", captured.append)

    assert openjiuwen_logging.configure_openjiuwen_core_logging() is False
    (config,) = captured
    assert "lock_on_log_file" not in config
    assert config["output"] == ["console"]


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
